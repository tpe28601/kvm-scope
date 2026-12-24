"""High-level BIOS Setup actions: go to a page, read a whole page, set a value.

Each action presses a few keys, reads the screen again (screen.py, after it
has settled) and checks that the screen moved the way it should. When it did
not, the action stops and says what it saw instead of pressing on: in BIOS
Setup a wrong key can change a setting nobody asked for.

Keys used: the arrow keys, Enter, Space, and + / - (numpad first, then the
main keyboard). Never Esc or F10: Esc may leave Setup or restart the SUT,
F10 saves. So sub-pages that need Esc to come back from are not walked by
build_map(); it maps the pages of the tab bar or the left menu.

A graphical setup whose left menu is marked by a coloured bar (screen.py calls
it ``pointer``) is driven with the mouse only. Its arrow keys also reach the
switches above the menu, and Enter or Space there changes a setting, so no key
is ever sent: pages are opened by clicking the menu, long pages scrolled with
the arrow of the scroll bar, and set() leaves the change to the caller.

``read()`` returns a screen.parse() result, ``press(keys, repeat)`` sends one
key ``repeat`` times. Both come from the service, like ``click(x, y, action)``, which keeps this module free
of hardware and easy to test against a fake setup.
"""

from __future__ import annotations

import difflib
import functools
import contextlib
import itertools
import re

from .errors import ToolError

MAX_STEPS = 60            # key presses per action, a safety stop
MAX_VALUE_TRIES = 16      # +/- presses while looking for a value
CLICK_TRIES = 4           # the first click on a menu entry often only highlights it
MAX_SCROLL = 60           # clicks on the scroll arrow per page
POINTER_LOST = ("POINTER_NOT_FOUND", "POINTER_OFF_TARGET")    # click_at gave up; nothing was clicked
LONG_WORD = 6             # letters; in a shorter word another letter is another word
PUNCTUATION = set(",.:;'\"/_-|()")     # OCR drops and swaps these
TOO_CLOSE = 0.03          # two entries this close in score cannot be told apart
LOOKALIKE = str.maketrans("oilbs", "01185")      # after lower-casing: 0/O, 1/I/l, 8/B, 5/S
READ_AGAIN = 3            # reads before a page title that cannot be made out stops the work
DOUBT = "捲動前後的畫面對不起來，同名的選項可能多列或少列。"
PLUS = ("NumpadAdd", "Shift+Equal")
MINUS = ("NumpadSubtract", "Minus")
TWO_STATE = {"on", "off", "enabled", "disabled", "enable", "disable", "true", "false", "yes", "no"}


def squash(text):
    return re.sub(r"[\s\[\]<>]+", "", str(text or "")).lower()


def _id_letters(text):
    """Positions in squash(text) of letters that tell two entries apart: a word of
    one letter ("Channel A"), or a short one with a digit ("DIMM B1")."""
    out, at = set(), 0
    for word in re.findall(r"[^\W_]+|[\W_]", str(text or "")):
        n = len(squash(word))
        if n == 1 or (n <= 3 and re.search(r"\d", word)):
            out.update(range(at, at + n))
        at += n
    return out


def _words(text):
    """For each character of squash(text): (word number, place in the word, length)."""
    out = []
    for k, word in enumerate(re.findall(r"[^\W_]+|[\W_]", str(text or ""))):
        n = len(squash(word))
        out += [(k, i, n) for i in range(n)]
    return out


def _slip(part, other, at, other_at, words, other_words):
    """May ``part`` be ``other`` misread? One letter inside a long word: a word
    spelled one letter differently is no other setting there. A short word or its
    first letter is (CPU and GPU, Read and Load, Symmetric and Asymmetric)."""
    if len(part) > 1 or len(other) > 1 or not (part + other).isascii():
        return False
    for text, k, spans in ((part, at, words), (other, other_at, other_words)):
        # Where a letter is missing, the word it is missing from is the one before.
        k -= not text
        if not 0 <= k < len(spans) or spans[k][2] < LONG_WORD - (not text) or text and spans[k][1] == 0:
            return False
    return True


def _look(text):
    """Characters OCR takes for one another become the same."""
    return text.replace("rn", "m").replace("vv", "w").translate(LOOKALIKE)


@functools.lru_cache(maxsize=20000)
def score(a, b):
    """How alike two labels are, 0 to 1. One different number or word is another
    entry (Port 0 and Port 1, CPU and GPU), so that is 0 however long the rest is.
    Forgiven is what OCR does: a character read as one it looks like (0/O, 1/l),
    punctuation, and one wrong letter inside a long word."""
    x, y = squash(a), squash(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    match = difflib.SequenceMatcher(None, x, y, autojunk=False)
    marks_x, marks_y = _id_letters(a), _id_letters(b)
    words_x, words_y, slips = _words(a), _words(b), set()
    for op, i0, i1, j0, j1 in match.get_opcodes():
        if op == "equal" or _look(x[i0:i1]) == _look(y[j0:j1]):
            continue
        if re.search(r"\d", x[i0:i1] + y[j0:j1]):
            return 0.0
        if op == "replace" and marks_x & set(range(i0, i1)) and marks_y & set(range(j0, j1)):
            return 0.0
        if set(x[i0:i1] + y[j0:j1]) <= PUNCTUATION:
            continue
        word = words_x[min(i0, len(words_x) - 1)][0]
        if word in slips or not _slip(x[i0:i1], y[j0:j1], i0, j0, words_x, words_y):
            return 0.0
        slips.add(word)
    return match.ratio()


def same(a, b, cutoff=0.86):
    """OCR-tolerant equality: case, spaces and brackets do not count, and small
    misreadings are forgiven, but not another number or word (see score)."""
    return score(a, b) >= cutoff


def page_names(s):
    """Tab bar or left menu entry names from a parsed screen."""
    return [t["name"] for t in s.get("tabs") or s.get("menu") or []]


def same_page(a, b, names=()):
    """Are ``a`` and ``b`` the same page title? "Processor" is not "Processors":
    with the tab bar or menu ``names`` both must mean the same single entry;
    without it only characters OCR takes for one another are forgiven."""
    if not a or not b or not same(a, b):
        return False
    if _look(squash(a)) == _look(squash(b)):
        return True
    if not names:
        return False
    meant = find(a, names)
    return len(meant) == 1 and find(b, names) == meant


def find(name, names, cutoff=0.86):
    """Indexes of the entries ``name`` can mean: the equal ones, else the closest.
    More than one: they cannot be told apart, so the caller must not choose."""
    scored = [(score(name, n), k) for k, n in enumerate(names)]
    top = max(scored, default=(0.0, 0))[0]
    if top < cutoff:
        return []
    return [k for v, k in scored if v == top or (top < 1.0 and v >= max(cutoff, top - TOO_CLOSE))]


def near(name, names, limit=6):
    """Entries that look like ``name`` but are not it, for the caller to choose from."""
    want = squash(name)
    scored = [(difflib.SequenceMatcher(None, want, squash(n)).ratio(), -k) for k, n in enumerate(names)]
    return [names[-k] for v, k in sorted(scored, reverse=True)[:limit] if v >= 0.7]


def focusable(screen):
    return [o for o in screen.get("options", []) if o.get("kind") != "section"]


class Stop(ToolError):
    """The screen did not move as expected; ``detail`` says what was seen."""

    def __init__(self, code, message, screen=None, **detail):
        if screen is not None:
            detail["screen"] = {k: screen.get(k) for k in ("summary", "page", "focus", "changes")
                                if screen.get(k) is not None}
        super().__init__(code, message, 409)
        self.detail = detail

    def to_dict(self):
        return {**super().to_dict(), **self.detail}


def pick(name, names, screen, what, code):
    """The one entry of ``names`` that ``name`` means, or a Stop with the candidates."""
    hits = find(name, names)
    if len(hits) == 1:
        return hits[0]
    if hits:
        found = [names[k] for k in hits]
        raise Stop("AMBIGUOUS_TARGET", f"{what}有 {len(hits)} 個都像「{name}」，分不出是哪一個，沒有選："
                   + "、".join(found), screen, candidates=found)
    close = near(name, names)
    raise Stop(code, f"{what}沒有「{name}」" + (f"，只有相近的：{'、'.join(close)}" if close else "：" + "、".join(names)),
               screen, candidates=close)


def pick_option(name, options, groups, screen, code):
    """Index of the option that ``name`` means: a label, or "group > label" when a
    page has the label more than once. A Stop with the candidates otherwise."""
    hits = find_option(name, options, groups)
    if len(hits) == 1:
        return hits[0]
    if not hits and ">" in str(name):
        # The label is there, under other headings only: say which.
        label = str(name).rsplit(">", 1)[1].strip()
        found = [f"{groups[k]} > {options[k]['label']}" if groups[k] else options[k]["label"]
                 for k in find(label, [o["label"] for o in options])]
        if found:
            raise Stop(code, f"這一頁沒有「{name}」，沒有選；同名的只有：{'、'.join(found)}", screen, candidates=found)
    if not hits:
        return pick(name, [o["label"] for o in options], screen, "這一頁", code)
    names = [f"{groups[k]} > {options[k]['label']}" if groups[k] else options[k]["label"] for k in hits]
    can = len({squash(n) for n in names}) == len(names) and all(groups[k] for k in hits)
    raise Stop("AMBIGUOUS_TARGET", f"這一頁有 {len(hits)} 個都像「{name}」，分不出是哪一個，沒有選："
               + "、".join(names) + ("。請用「群組 > 名稱」指定。" if can else "。"), screen,
               candidates=[{"label": options[k]["label"], "group": groups[k], "value": options[k].get("value")}
                           for k in hits])


def find_option(name, options, groups):
    hits = find(name, [o["label"] for o in options])
    if not hits and ">" in str(name):
        group, label = (t.strip() for t in str(name).rsplit(">", 1))
        headings = list(dict.fromkeys(g for g in groups if g))
        meant = {headings[k] for k in find(group, headings)}
        inside = [k for k, g in enumerate(groups) if g in meant]
        hits = [inside[k] for k in find(label, [options[k]["label"] for k in inside])]
    return hits


def groups_of(options):
    """The heading each option stands under (None for a heading, or without one)."""
    out, group = [], None
    for o in options:
        if o.get("kind") == "section":
            group = o["label"]
            out.append(None)
        else:
            out.append(group)
    return out


class PageRows:
    """The rows of one page put together from several screens of it.

    Two screens of a scrolled page overlap. They are lined up by the order of
    their rows, not by name: a page can have a "Status" under every port, and the
    same row seen twice must still count once.

    Where the screen says where its lines stand (``spots``, a page driven by the
    mouse) they are put in place by that: how far the page moved is where most
    lines fall on the same text. Order alone fails there: a row cut off at the
    top leaves its values behind, and those look like names that repeat."""

    NEAR_X, NEAR_Y = 12, 8      # the same line, read twice

    GAP = 0.75                  # a row only one of the two screens has (a misread, a cut-off line)
    WRONG = 1000                # such a row in the middle when names repeat: that is another port

    def __init__(self):
        self.rows = []
        self.last = 0           # where the last screen began
        self.doubt = False      # a name came again and the screens did not line up
        self.lines = None       # every line of the page by position: [text, x, y from the top of the first screen]
        self.seen = (0, 0)      # from where to where the page was in full sight
        self.shift, self.thumb = 0, None        # of the last screen
        self.bottom = float("inf")              # of the view; the pointer hides the arrow that shows it

    @staticmethod
    def _alike(a, b):
        if not same(a["label"], b["label"]):
            return 0
        if a.get("value") is None and b.get("value") is None or same(a.get("value"), b.get("value")):
            return 3
        return 2 if a.get("value") is None or b.get("value") is None else 1

    def _gaps(self, rows, other, edge, strict):
        """What leaving out each row costs. "Port 1, Status" must not be lined up with
        "Port 2, Status" by leaving out the ports, so when strict only the row at
        the edge may differ, and only if the other screen lacks it."""
        return [self.GAP if not strict or k == edge and not any(same(o["label"], p["label"]) for p in other)
                else self.WRONG for k, o in enumerate(rows)]

    def _line_up(self, old, new, strict):
        """The best overlap, the end of ``old`` against the start of ``new`` or all of
        ``new`` inside ``old``: (steps, rows of old used, rows of new used), or None."""
        n, m = len(old), len(new)
        gap_old, gap_new = self._gaps(old, new, n - 1, strict), self._gaps(new, old, 0, strict)
        # best[i][j]: the first i and j rows lined up.
        best = [[-sum(gap_new[:j]) for j in range(m + 1)]] + [[0.0] * (m + 1) for _ in range(n)]
        how = [[""] * (m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            for j in range(1, m + 1):
                alike = self._alike(old[i - 1], new[j - 1])
                best[i][j], how[i][j] = max((best[i - 1][j] - gap_old[i - 1], "old"),
                                            (best[i][j - 1] - gap_new[j - 1], "new"),
                                            (best[i - 1][j - 1] + alike if alike else float("-inf"), "both"))
        top, i, j = max([(best[n][k], n, k) for k in range(m + 1)] + [(best[k][m], k, m) for k in range(n + 1)])
        if top <= 0:
            return None
        end, steps = (i, j), []
        while i and j:
            step = how[i][j]
            i, j = i - (step != "new"), j - (step != "old")
            steps.append((step, i if step != "new" else None, j if step != "old" else None))
        steps += [("new", None, k) for k in range(j - 1, -1, -1)] + [("old", k, None) for k in range(i - 1, -1, -1)]
        return steps[::-1], end

    def _fit(self, shift, lines, sight):
        """How well the lines, moved by ``shift``, fall on those known: (lines that do minus
        lines that only one side has, moves of those that do). Only where both saw the page."""
        low, high = max(self.seen[0], sight[0] + shift), min(self.seen[1], sight[1] + shift)
        here = [n for n in self.lines if low <= n[2] <= high]
        now = [n for n in lines if low <= n[2] + shift <= high]
        moves = []
        for text, x, y in now:
            hit = next((o for o in here if abs(o[1] - x) <= self.NEAR_X and abs(o[2] - y - shift) <= self.NEAR_Y
                        and same(o[0], text)), None)
            if hit:
                moves.append(hit[2] - y)
        return 3 * len(moves) - len(here) - len(now), moves

    def _moved(self, lines, sight, thumb):
        """How far the page was scrolled since the first screen, or None if it cannot be told."""
        known = {}
        for text, x, y in self.lines:
            known.setdefault(squash(text), []).append((x, y))
        tries = sorted({oy - y for text, x, y in lines for ox, oy in known.get(squash(text), ()) if abs(ox - x) <= self.NEAR_X})
        found = []
        for shift in tries:
            if found and shift - found[-1][1] <= 3:
                continue                    # the same place
            points, moves = self._fit(shift, lines, sight)
            if len(moves) >= 2 and points > 0:
                found.append((points, shift, sorted(moves)[len(moves) // 2]))
        if not found:
            return None
        best = max(found)
        rivals = [f for f in found if f[0] >= best[0] * 0.8 and abs(f[2] - best[2]) > 2 * self.NEAR_Y]
        if not rivals:
            return best[2]
        # The page looks alike in more than one place: the scroll bar has to tell.
        if not thumb or not self.thumb:
            return None
        about = self.shift + (thumb[0] - self.thumb[0]) * (sight[1] - sight[0]) / max(thumb[1], 1)
        order = sorted([best, *rivals], key=lambda f: abs(f[2] - about))
        near, next_ = (abs(f[2] - about) for f in order[:2])
        return order[0][2] if near * 2 < next_ else None

    def _place(self, options, spots):
        """add() by position. A part of the page once in full sight is settled: later
        screens only add what is beyond it, and replace what was cut off at the edge."""
        edge = spots["line"] * 1.2
        self.bottom = min(self.bottom, spots["bottom"])
        sight = (spots["top"] + edge, self.bottom - edge)
        shift = 0
        if self.lines is None:
            self.lines, self.seen = [], (sight[1], sight[0])        # nothing yet
        else:
            shift = self._moved(spots["lines"], sight, spots.get("thumb"))
            if shift is None:
                self.doubt = self.doubt or bool(spots["lines"])
                shift = self.seen[1] + edge - sight[0]              # below all the rest
        (low, high), now = self.seen, (sight[0] + shift, sight[1] + shift)

        def settled(y):
            return low <= y <= high

        def clear(y):
            return now[0] <= y <= now[1]
        mine = [dict(o, _at=[x, y + shift, None if v is None else v + shift]) for o, (x, y, v) in zip(options, spots["rows"])]
        rows, at, last = self.rows, [], None
        for new in mine:
            x, y, value_y = new["_at"]
            k = next((k for k, o in enumerate(rows) if abs(o["_at"][0] - x) <= self.NEAR_X
                      and abs(o["_at"][1] - y) <= self.NEAR_Y and not any(o is p for p in at)), None)
            if k is not None:
                old = rows[k]
                late = (old.get("value") is None and value_y is not None and clear(y)
                        and not any(o["_at"][2] is not None and abs(o["_at"][2] - value_y) <= self.NEAR_Y
                                    and abs(o["_at"][0] - x) <= self.NEAR_X for o in rows))
                was = old["_at"][2]         # its value stood at the edge then, and is in full sight now
                whole = was is not None and value_y is not None and not settled(was) and clear(value_y)
                if late or clear(y) and (whole or not settled(y)):
                    rows[k] = new
            elif settled(y):
                # Nothing new is there: a value whose name has gone off the top, or a misread.
                at.append(None)
                continue
            else:
                k = last + 1 if last is not None else 0 if y < low else len(rows)
                rows.insert(k, new)
            last = k
            at.append(rows[k])
        kept = {id(o) for o in at if o is not None}
        self.rows = [o for o in rows if id(o) in kept or settled(o["_at"][1]) or not clear(o["_at"][1])]
        self.lines = ([n for n in self.lines if settled(n[2]) or not clear(n[2])]
                      + [[t, x, y + shift] for t, x, y in spots["lines"] if not settled(y + shift)])
        self.seen, self.shift, self.thumb = (min(low, now[0]), max(high, now[1])), shift, spots.get("thumb")
        index = {id(o): k for k, o in enumerate(self.rows)}
        near = [min(range(len(self.rows)), key=lambda i: abs(self.rows[i]["_at"][1] - n["_at"][1]), default=0) for n in mine]
        return [index[id(o)] if o is not None else k for o, k in zip(at, near)]

    def add(self, options, spots=None):
        """Take in another screen; returns where each of its options is in ``rows``."""
        if spots and (self.lines is not None or not self.rows):
            return self._place(options, spots)
        self.lines = None
        new, m = options, len(options)
        known = {squash(o["label"]) for o in self.rows}
        repeated = len(known) < len(self.rows) or len({squash(o["label"]) for o in new}) < m
        got, base = None, 0
        # A page is read downwards: first against the last screen, then all of it
        # (the focus went round to the top). Loosely only when no name repeats.
        for base, strict in [(self.last, True), (0, True)] + ([] if repeated else [(0, False)]):
            got = self._line_up(self.rows[base:], new, strict)
            if got:
                break
        old = self.rows[base:]
        n = len(old)
        if got:
            steps, (i, j) = got
        else:
            steps, (i, j) = [("old", k, None) for k in range(n)], (n, 0)
            self.doubt = self.doubt or any(squash(o["label"]) in known for o in new)
        rows, at = self.rows[:base], [0] * m
        for step, a, b in steps + [("old", k, None) for k in range(i, n)] + [("new", None, k) for k in range(j, m)]:
            # A row cut off at the edge reads as something else; the other screen
            # shows it whole, so the misread one is left out.
            if got and step == "new" and b == 0 and rows:
                at[b] = len(rows) - 1
                continue
            if got and step == "old" and a == n - 1 and j < m:
                continue
            row = old[a] if a is not None else dict(new[b])
            if a is not None and b is not None and row.get("value") is None and new[b].get("value") is not None:
                row = dict(new[b])          # the first time it was cut off at the edge
            if b is not None:
                at[b] = len(rows)
            rows.append(row)
        self.rows, self.last = rows, min(at, default=self.last)
        return at

    def options(self):
        return [{k: o[k] for k in ("label", "value", "kind", "choices", "disabled") if k in o} | ({"group": g} if g else {})
                for o, g in zip(self.rows, groups_of(self.rows))]


class BiosNav:
    def __init__(self, read, press, cancelled=lambda: False, max_steps=MAX_STEPS, click=None):
        self._click = click
        self._read, self._press, self._cancelled = read, press, cancelled
        self._on = None        # the page being worked on; another one stops the work
        self._names = []       # the tab bar or menu as last seen, for screens that do not show it
        self.steps = 0
        self.max_steps = max_steps
        self.log = []          # what was pressed and what came of it, for the caller

    # ------------------------------------------------------------------ basics
    def read(self):
        """The screen now. While a page is being worked on it must show that page: a
        title that is missing or cannot be told from another one is read again, without
        any key, and then stops the work. Nothing goes on without knowing the page."""
        for _ in range(READ_AGAIN):
            s = self._look()
            if s.get("kind") == "unclear":
                continue
            if self._on is None or self.is_on(s, self._on):
                return s
            page, names = s.get("page"), self.names_of(s)
            if page and names and find(page, names):
                break                       # clearly another page
        if s.get("kind") == "unclear":
            raise Stop("SCREEN_UNCLEAR", "分不清這是 BIOS Setup 還是開機選單（F12），沒有送任何鍵。在開機選單上選下去會直接開機，"
                       "所以請操作者看截圖確認；確定是 BIOS Setup 的話，換到別頁或等畫面完整再試。", s)
        raise Stop("PAGE_CHANGED", f"應該在「{self._on}」，" + (f"畫面卻是「{page}」" if page else "但現在讀不到頁面標題")
                   + "，不確定是不是同一頁，先停下來。請看截圖確認。", s)

    names_of = staticmethod(page_names)

    def _look(self):
        if self._cancelled():
            raise ToolError("CANCELLED", "已取消。", 409)
        s = self._read()
        if s.get("kind") == "boot_menu":
            raise Stop("BOOT_MENU", "目前是開機選單（F12），不是 BIOS Setup。左邊是開機裝置，選下去會直接開機，"
                       "所以 bios_* 動作在這裡一律不做。要進 BIOS Setup，先看截圖，再選選單上的 BIOS Setup。", s)
        if s.get("kind") not in ("bios", "unclear"):
            raise Stop("SCREEN_NOT_BIOS", "目前畫面不是 BIOS Setup，bios_* 動作不適用。", s)
        if s.get("stalled"):
            raise Stop("VIDEO_STALLED", f"畫面已經 {s['frame_age_ms'] / 1000:.1f} 秒沒有更新，看到的是舊畫面，先停下來。"
                       "確認 SUT 有影像輸出、擷取畫面有在更新，再用 read_screen 看現在在哪裡。", s)
        self._names = self.names_of(s) or self._names
        return s

    @contextlib.contextmanager
    def staying_on(self, page):
        """While inside, every screen read must be ``page`` (None: any page)."""
        before, self._on = self._on, page
        try:
            yield
        finally:
            self._on = before

    def press(self, keys, repeat=1):
        if repeat <= 0:
            return
        if self.steps + repeat > self.max_steps:
            raise ToolError("TOO_MANY_STEPS", f"已經按了 {self.steps} 次鍵，先停下來，請看截圖確認。", 409)
        if self._cancelled():
            raise ToolError("CANCELLED", "已取消。", 409)
        self._press(keys, repeat)
        self.steps += repeat
        self.log.append(f"{keys}×{repeat}" if repeat > 1 else keys)

    def click(self, x, y, action="click"):
        if self._click is None:
            raise ToolError("MOUSE_NEEDED", "這個畫面要用滑鼠操作，但沒有滑鼠可用。", 409)
        if self.steps + 1 > self.max_steps:
            raise ToolError("TOO_MANY_STEPS", f"已經操作了 {self.steps} 次，先停下來，請看截圖確認。", 409)
        if self._cancelled():
            raise ToolError("CANCELLED", "已取消。", 409)
        for tries_left in (2, 1, 0):
            try:
                self._click(x, y, action)
                break
            except ToolError as exc:
                # The screen may still be moving from the last click: let it stop.
                if exc.code not in POINTER_LOST or not tries_left:
                    raise
                self.read()
        self.steps += 1
        self.log.append(f"{'移到' if action == 'move' else '點'}({x},{y})")

    def pressed(self):
        """The log with repeats counted: 點(1,2)×5."""
        out = []
        for what, group in itertools.groupby(self.log):
            n = len(list(group))
            out.append(f"{what}×{n}" if n > 1 else what)
        return out

    @staticmethod
    def unchanged(before, s):
        """Opening or scrolling a page must not change a setting."""
        a, b = before.get("changes"), s.get("changes")
        if a is not None and b is not None and b > a:
            raise Stop("SETTING_CHANGED", f"只是換頁或捲動，變更計數卻從 {a} 變成 {b}，先停下來。"
                       "不要存檔，請操作者確認改到哪一項。", s)
        return s

    def no_keys(self, s, label):
        """Stop before a key press on a setup where keys can reach a switch."""
        if not s.get("pointer"):
            return
        names = [o["label"] for o in s.get("options", [])]
        groups = groups_of(s.get("options", []))
        hits = find_option(label, s.get("options", []), groups) if label else []
        if len(hits) > 1:
            pick_option(label, s["options"], groups, s, "OPTION_NOT_FOUND")
        k = hits[0] if hits else None
        where = f"「{names[k]}」目前是 {s['options'][k].get('value') or '（看截圖）'}，位置 {s['options'][k].get('at')}。" if k is not None else ""
        if label and k is None:
            close = near(label, names)
            where = f"目前畫面上沒有「{label}」" + (f"，只有相近的：{'、'.join(close)}" if close else "") + "。"
        raise Stop("USE_MOUSE", "這種圖形介面按方向鍵可能跑到上方的開關、誤改設定，所以不送按鍵。" + where
                   + "要改值請先 capture_frame 確認，再用 click_at 點，點完用 read_screen 檢查值和變更計數。", s)

    # ------------------------------------------------------------------ focus
    @staticmethod
    def focus_index(s):
        opts = focusable(s)
        return next((k for k, o in enumerate(opts) if o.get("focused")), None)

    def focus_to(self, label, s=None):
        """Move the focus to option ``label`` on this page; returns the screen."""
        s = s or self.read()
        self.no_keys(s, label)
        close, page, known = [], PageRows(), None

        def look():
            """Focusable options on screen, and the one ``label`` means. Headings that
            have scrolled off still count."""
            at, groups = page.add(s.get("options", [])), groups_of(page.rows)
            shown = [(o, groups[k]) for o, k in zip(s.get("options", []), at) if o.get("kind") != "section"]
            opts, groups = [o for o, _g in shown], [g for _o, g in shown]
            hit = find_option(label, opts, groups)
            return [o["label"] for o in opts], pick_option(label, opts, groups, s, "OPTION_NOT_FOUND") if hit else None
        for _round in range(16):
            names, want = look()
            here = groups_of(page.rows)
            full = [f"{g} > {o['label']}" if g and ">" in label else o["label"]
                    for o, g in zip(page.rows, here) if o.get("kind") != "section"]
            close += [n for n in near(label, full) if n not in close]
            if want is None:
                # Not on screen: it may be further down a long page.
                if not names:
                    raise Stop("OPTION_NOT_FOUND", f"這一頁沒有可以選的項目，找不到「{label}」。", s)
                if len(page.rows) == known:
                    break                   # the last keys brought nothing new
                known, cur = len(page.rows), self.focus_index(s)
                # Down to the last one shown and on, but so that the screens overlap.
                self.press("Down", len(names) if cur is None else len(names) - 1 - cur + max(1, len(names) // 2))
                s = self.read()
                continue
            last = None
            for _try in range(4):
                cur = self.focus_index(s)
                if cur is None:
                    s = self.enter_page(s)
                    cur = self.focus_index(s)
                names, want = look()
                if want is None:
                    break
                if want == cur:
                    return s
                if last is not None and (cur, names) == last:
                    break                   # the last keys moved nothing
                last = (cur, names)
                self.press("Down" if want > cur else "Up", abs(want - cur))
                s = self.read()
            if want is None:
                continue                    # scrolled out of sight: look again
            raise Stop("FOCUS_DID_NOT_MOVE", f"按了方向鍵，焦點還是沒有到「{label}」。", s)
        raise Stop("OPTION_NOT_FOUND", f"這一頁找不到「{label}」"
                   + (f"，只有相近的：{'、'.join(close)}" if close else "") + "。", s, candidates=close)

    def enter_page(self, s):
        """Nothing on the page has the focus: with a left menu it is on the menu,
        so Right (then Enter) moves it onto the page; otherwise Down picks the
        first item. The page must stay the same."""
        self.no_keys(s, None)
        page = s.get("page")
        for key in (["Right", "Enter"] if s.get("menu") else ["Down"]):
            self.press(key)
            s = self.read()
            if page and not same(s.get("page"), page):
                raise Stop("PAGE_CHANGED", f"想把焦點移到頁面上，按 {key} 之後卻換了頁。", s)
            if self.focus_index(s) is not None:
                return s
        raise Stop("NO_FOCUS", "看不出焦點在哪一項（沒有框，也沒有顏色不同的那一列）。", s)

    # ------------------------------------------------------------------ pages
    def is_on(self, s, name):
        """Is ``name`` surely the open page? See same_page()."""
        return same_page(s.get("page"), name, self.names_of(s) or self._names)

    def goto(self, page, path=None):
        """Go to a page of the tab bar or the left menu. ``path`` (from the map)
        names the top-level page to go through when ``page`` is not one."""
        s = self.read()
        if self.is_on(s, page):
            return s
        top = path[0] if path else page
        if s.get("pointer"):
            s = self._open(s, top)
        elif s.get("tabs"):
            s = self._walk(s, "tabs", top, "Right", "Left")
        elif s.get("menu"):
            s = self._walk(s, "menu", top, "Down", "Up")
        else:
            raise Stop("NO_PAGE_LIST", "這個畫面沒有分頁列，也沒有左側選單，不知道怎麼換頁。", s)
        for sub in (path or [])[1:]:
            s = self.focus_to(sub, s)
            self.press("Enter")
            s = self.read()
            if not self.is_on(s, sub):
                raise Stop("PAGE_DID_NOT_OPEN", f"在「{sub}」按 Enter 之後，頁面不是「{sub}」。", s)
        if not self.is_on(s, page):
            raise Stop("PAGE_NOT_REACHED", f"沒有到「{page}」。", s)
        return s

    def _open(self, s, name):
        """Click an entry of the left menu until its page is open. Only the page
        title counts: a highlighted entry need not be the open one."""
        start = s
        for k in range(CLICK_TRIES):
            names = [m["name"] for m in s.get("menu", [])]
            want = pick(name, names, s, "左側選單裡", "PAGE_NOT_FOUND")
            x, y = s["menu"][want]["at"]
            # A click where the pointer already is often does nothing: come from
            # a little further left every other time.
            self.click(x - 40 * (k % 2), y)
            s = self.unchanged(start, self.read())
            if self.is_on(s, names[want]):
                return s
        raise Stop("PAGE_DID_NOT_OPEN", f"點了 {CLICK_TRIES} 次「{name}」，頁面標題還是"
                   f"「{s.get('page') or '讀不到'}」。可能有對話框或搜尋頁蓋住，請看截圖。", s)

    def _settled(self, before):
        """The screen once it has stopped: clicks may still be waiting in the setup."""
        for _ in range(3):
            s = self.read()
            if s.get("stable", True):
                break
        self.unchanged(before, s)
        if before.get("page") and s.get("page") and not same(s["page"], before["page"]):
            raise Stop("PAGE_CHANGED", f"只是捲動，頁面卻從「{before['page']}」變成「{s['page']}」。", s)
        return s

    def _read_by_mouse(self, s):
        """The page from here to its end, scrolled with the scroll bar's arrow. The
        thumb says how far each click went; when it no longer moves, or the bar
        is gone, the page is over. Never more than MAX_SCROLL clicks."""
        start, page = s, PageRows()

        def take(screen):
            page.add(screen.get("options", []), screen.get("spots"))
        take(s)
        down = (s.get("scroll") or {}).get("down")     # later the pointer lies on it
        budget, batch, still = MAX_SCROLL, 1, 0
        moved = skipped = lost = False
        end = not s.get("more")
        problem = None
        try:
            while not end and down and budget > 0:
                bar, n = s["scroll"], min(batch, budget)
                for _ in range(n):
                    self.click(*down)
                budget -= n
                now = self._settled(s)
                if not now.get("scroll"):
                    # Some setups draw the bar again only when the mouse moves.
                    take(now)
                    self.click(down[0] - 60, down[1] + 30, "move")
                    now = self._settled(s)
                take(now)
                if not now.get("scroll"):
                    lost, s = True, now
                    break
                step, s = now["scroll"]["top"] - bar["top"], now
                if step <= 1:
                    still += 1
                    if step < -1 or still == 2:         # back to the top, or stuck: that was the end
                        end = moved
                        break
                    self.click(down[0] - 60, down[1] + 30, "move")
                    batch = 1
                    continue
                still, moved, end = 0, True, not now.get("more")
                skipped = skipped or step > bar["height"]
                # The thumb is as long as one screen: go most of a screen at a time.
                batch = max(1, min(int(bar["height"] * 0.8 * n / step), 2 * n, 8))
        except ToolError as exc:
            if exc.code not in POINTER_LOST:
                raise
            problem = exc.message
        out = {"page": start.get("page"), "options": page.options(), "focus": start.get("focus"),
               "changes": s.get("changes"),
               "complete": bool(end and not skipped and not problem and not page.doubt)}
        if not out["complete"]:
            out["note"] = (f"捲動時找不到滑鼠游標，只讀到這裡：{problem}" if problem
                           else "捲動後捲軸不見了，不確定下面還有沒有內容。" if lost
                           else DOUBT if page.doubt and end
                           else "下面可能還有內容，沒有全部讀到。")
        return out

    def _walk(self, s, kind, name, fwd, back):
        names = [t["name"] for t in s[kind]]
        want = pick(name, names, s, "分頁裡" if kind == "tabs" else "左側選單裡", "PAGE_NOT_FOUND")
        if kind == "menu" and self.focus_index(s) is not None:
            # The focus is on the page; Left takes it back to the menu.
            self.press("Left")
            s = self.read()
            if self.focus_index(s) is not None:
                raise Stop("MENU_NOT_REACHED", "按左鍵後焦點還在右邊的選項上，沒有回到左側選單。", s)
        last = None
        for _try in range(4):
            cur = next((k for k, t in enumerate(s[kind]) if t["selected"]), None)
            if cur is None:
                raise Stop("NO_SELECTION", "看不出目前選到哪一個分頁或選單項目。", s)
            if cur == last:
                break                       # the last keys moved nothing
            if cur == want:
                if kind == "menu" and not self.is_on(s, name):
                    self.press("Enter")       # some setups open the page only on Enter
                    s = self.read()
                return s
            last = cur
            self.press(fwd if want > cur else back, abs(want - cur))
            s = self.read()
        raise Stop("PAGE_DID_NOT_MOVE", f"按了方向鍵，還是沒有到「{name}」。", s)

    def read_page(self, page=None):
        """Every option of the current page, scrolling down if the page is long,
        then the focus goes back where it was. Values are not touched. The page
        must be ``page`` (default: the one shown now) from the first screen to the last."""
        with self.staying_on(page):
            s = self.read()
            self._on = page or s.get("page")
            return self._read_whole(s)

    def _read_whole(self, s):
        if s.get("pointer"):
            return self._read_by_mouse(s)
        page = PageRows()

        def take(screen):
            before = len(page.rows)
            page.add(screen.get("options", []))
            return len(page.rows) - before
        take(s)
        start = s
        moved = 0
        for _round in range(16):
            cur, shown = self.focus_index(s), len(focusable(s))
            if cur is None:
                break
            # To the last one shown, then half a screen: the next screen has to
            # overlap this one, or rows between the two would be missed.
            count = shown - 1 - cur + max(1, shown // 2)
            self.press("Down", count)
            moved += count
            s = self.read()
            if not take(s):
                break
        if moved:
            self.press("Up", moved)
            s = self.read()
            back = self.focus_index(start)
            if back is not None and start["focus"] and s.get("focus") != start["focus"]:
                try:
                    s = self.focus_to(focusable(start)[back]["label"], s)
                except Stop as exc:
                    if exc.code != "AMBIGUOUS_TARGET":      # the page is read; the focus is a courtesy
                        raise
        out = {"page": start.get("page"), "options": page.options(),
               "focus": start.get("focus"), "changes": s.get("changes")}
        return dict(out, complete=False, note=DOUBT) if page.doubt else out

    # ------------------------------------------------------------------ values
    def set(self, option, value, page=None):
        """Set ``option`` on the current page to ``value`` and check it took. ``page``:
        the page it must be; no key goes out on another one."""
        with self.staying_on(page):
            s = self.read()
            self._on = page or s.get("page")
            if not self._on:
                raise Stop("PAGE_CHANGED", "讀不到頁面標題，不知道會改到哪一頁的選項，沒有改值。請看截圖確認。", s)
            pressed = self.steps
            try:
                return self._set(option, value, s)
            except Stop as exc:
                if exc.code == "PAGE_CHANGED" and self.steps > pressed:
                    exc.message += "剛才的按鍵可能按到別頁，存檔前請確認有沒有改到其他設定。"
                raise

    def _set(self, option, value, s):
        s = self.focus_to(option, s)
        opt = focusable(s)[self.focus_index(s)]
        before, changes_before = opt.get("value"), s.get("changes")
        if same(before, value, 0.95):
            return {"option": opt["label"], "before": before, "after": before, "changed": False,
                    "changes": [changes_before, changes_before], "note": "已經是這個值，沒有按任何鍵。"}
        two_state = opt.get("kind") == "switch" or squash(before) in TWO_STATE
        tries = (["Space", "Enter"] if opt.get("kind") == "switch" else []) + list(PLUS) + list(MINUS)
        if two_state and opt.get("kind") != "switch":
            tries = list(PLUS) + ["Space"] + list(MINUS)
        seen = [before]
        for key in tries:
            moved = False
            for _ in range(MAX_VALUE_TRIES):
                self.press(key)
                s = self.read()
                cur_idx = self.focus_index(s)
                cur = focusable(s)[cur_idx] if cur_idx is not None else None
                if cur is None or not same(cur["label"], opt["label"]):
                    raise Stop("FOCUS_LOST", f"按 {key} 之後焦點不在「{opt['label']}」上了，先停下來。", s)
                if squash(cur.get("value")) == squash(seen[-1]):
                    break                       # this key does not change the value
                moved = True
                seen.append(cur.get("value"))
                if same(cur.get("value"), value, 0.95):
                    return self._done(opt, before, cur.get("value"), changes_before, s)
                if squash(cur.get("value")) == squash(before):
                    raise Stop("VALUE_NOT_OFFERED", f"「{opt['label']}」可選的值裡沒有「{value}」："
                               + "、".join(str(v) for v in dict.fromkeys(seen)), s)
                if two_state:
                    break
            if moved and not two_state:
                break
        if len(seen) > 1 and not same(seen[-1], value, 0.95):
            raise Stop("VALUE_NOT_OFFERED", f"「{opt['label']}」可選的值裡沒有「{value}」："
                       + "、".join(str(v) for v in dict.fromkeys(seen)), s)
        raise Stop("VALUE_DID_NOT_CHANGE", f"試了 {'、'.join(tries)}，「{opt['label']}」的值都沒有變，"
                   "可能要按 Enter 開清單選；請看截圖。", s)

    def _done(self, opt, before, after, changes_before, s):
        out = {"option": opt["label"], "before": before, "after": after, "changed": True,
               "changes": [changes_before, s.get("changes")]}
        if changes_before is not None and s.get("changes") is not None and s["changes"] <= changes_before:
            out["note"] = "值變了，但變更計數沒有增加；存檔前請確認。"
        return out

    # ------------------------------------------------------------------ map
    def _go_and_read(self, name):
        """Go to a page and read it; once more when the screen went to another page."""
        moved = False
        for last in (False, True):
            self.goto(name)
            before = self.steps
            try:
                page = self.read_page(name)
            except Stop as exc:
                if last or exc.code != "PAGE_CHANGED":
                    raise
                moved = self.steps > before
                continue
            # The first try may have left the page scrolled down: its top is not certain.
            return dict(page, complete=False, note="中途跳到別頁，重讀了一次，開頭可能少了項目。") if moved else page

    def build_map(self, on_page=None, on_failed=None):
        """Visit every page of the tab bar or left menu and read it whole.
        Only arrow keys and Enter, or clicks on the left menu; no value is changed.
        An error carries what was read before it as ``built``. ``on_page(page)`` and
        ``on_failed(name, error)`` only look on: they must not raise."""
        s = self.read()
        kind = "tabs" if s.get("tabs") else "menu" if s.get("menu") else None
        if kind is None:
            raise Stop("NO_PAGE_LIST", "這個畫面沒有分頁列，也沒有左側選單，沒辦法建地圖。", s)
        start = next((t["name"] for t in s[kind] if t["selected"]), None)
        pages, failed = [], []
        for name in [t["name"] for t in s[kind]]:
            try:
                page = self._go_and_read(name)
            except ToolError as exc:
                if on_failed:
                    on_failed(name, exc)
                if s.get("pointer") and exc.code in ("PAGE_DID_NOT_OPEN", "AMBIGUOUS_TARGET") + POINTER_LOST and len(failed) < 2:
                    failed.append(name)     # one page that will not open must not lose the others
                    continue
                exc.built = {"kind": kind, "title": s.get("title"), "pages": pages, "failed": failed + [name]}
                raise
            page["via"] = kind
            page["name"] = name
            pages.append(page)
            if on_page:
                on_page(page)
        if start and start not in failed:
            try:
                self.goto(start)
            except ToolError as exc:
                if not s.get("pointer") or exc.code not in ("PAGE_DID_NOT_OPEN", "AMBIGUOUS_TARGET") + POINTER_LOST:
                    raise
        return {"kind": kind, "title": s.get("title"), "pages": pages, "failed": failed}


def find_page(map_pages, option):
    """The page of the map that has ``option``: (page name, option) or (None, None).
    Stops when several pages have it."""
    rows = [(page["name"], o) for page in map_pages for o in page.get("options", [])]
    hits = [rows[k] for k in find_option(option, [o for _p, o in rows], [o.get("group") for _p, o in rows])]
    if len({name for name, _o in hits}) > 1:
        raise Stop("AMBIGUOUS_TARGET", f"地圖裡有好幾頁都有像「{option}」的選項，請用 page 指定哪一頁："
                   + "、".join(f"{name}（{o['label']}）" for name, o in hits),
                   candidates=[{"page": name, "label": o["label"], "value": o.get("value")} for name, o in hits])
    return hits[0] if hits else (None, None)


def map_version(pages):
    """The BIOS version from a page of the map ("BIOS Version  1.4.2"), or None."""
    for page in pages:
        for o in page.get("options", []):
            if re.search(r"bios\s*(version|revision|ver\b)", o.get("label") or "", re.I) and o.get("value"):
                return str(o["value"]).strip()
    return None


VERSION = re.compile(r"(?:bios|version|ver\.?|revision)\s*[:：]?\s*v?([0-9][\w.\-]{1,30})", re.I)


def bios_version(screen):
    """A version string shown somewhere on the setup screen, or None."""
    for text in [screen.get("title") or ""] + (screen.get("text") or "").split("\n"):
        m = VERSION.search(text)
        if m:
            return m.group(1)
    return None
