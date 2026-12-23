"""Press a boot key (F2, F12, ...) while the SUT restarts, until it worked.

The firmware takes the key for only a few seconds, less than an AI needs to look
at a screen and answer. So the AI asks once, before the restart, and this loop
watches the picture and presses:

    before the restart   nothing is pressed: keys sent into the running system
                         or its "Restarting" screen do no good, and F2 or
                         Delete can do harm. It counts as restarted when the
                         screen goes black after "Restarting" or Setup, stays
                         black for OFF_SEC, or the capture shows "no signal". A
                         short black flash, or a black screen that ends with the
                         same picture as before, was no restart. After a short
                         black or a gap without frames nothing is sure yet: the
                         new picture is read first, and only a bare list of boot
                         keys ("F2 BIOS Setup") counts, pressed at only while it
                         stays on the screen. Sentences about boot keys can be a
                         page on the running system, and get no key.
    black, no picture    one press a second (the firmware may be listening)
    a picture            quick presses, for GRACE_SEC until the text on it has
                         been read; then on, unless it says to stop. Once a boot
                         screen was read, the next picture may be the menu:
                         nothing is pressed until it has been read
    Setup / boot menu    stop. Nothing is sent any more.

Firmware may keep keys it had no time for and hand them over later, to the menu
or to what comes after it. That is why presses stop while a new picture is still
unread, why both kinds are limited in number, and why the result comes SETTLE_SEC
after the last press, with a second look at the screen.

Everything it touches is passed in, so the tests run it on a simulated machine.
"""

from __future__ import annotations

import re
import threading
import time

from . import framediff, screen
from .errors import ToolError

KEYS = tuple(f"F{n}" for n in range(1, 13)) + ("Delete", "Escape")    # never Enter: it boots the default
DARK_EVERY, LIT_EVERY = 1.0, 0.25       # seconds between presses
DARK_MAX, LIT_MAX = 30, 24              # presses in one run
GRACE_SEC = 0.7                         # presses on a picture nobody has read yet
SETTLE_SEC = 3.0                        # kept quiet after the target appeared
DARK_SEC = 0.3                          # black this long: not just a redraw
BLACK_SEC = 0.2                         # black this long, then a boot screen: a fast restart
FRESH_SEC = 15.0                        # how long after it the boot screen may take to say so
OFF_SEC = 2.0                           # black this long: off, also when nothing announced a restart
GAP_SEC = 1.0                           # no new frame this long: no picture
NEW_PAGE = 0.04                         # share of cells; a spinner or progress bar changes less
READ_EVERY, IDLE_READ_EVERY = 0.4, 2.0  # seconds between reads after / before the restart
LATE_SEC = 0.5                          # a press that waited this long for its turn is not sent
DARK_LEVEL, DARK_DOTS = 48, 0.0005      # a cursor on a black screen is still black
_DARK = bytes(range(DARK_LEVEL + 1))
TAKEN_SEC = 20.0                        # the firmware said it took the key: press no more for this long

NO_SIGNAL = re.compile(r"no\s*(video\s*)?(signal|input)|[无無]\s*[信訊][号號]", re.I)
LEAVING = re.compile(r"restarting|shutting\s*down|(正在|重新)\s*(重新)?\s*(啟動|启动|開機|关机|關機)|再起動", re.I)
# The firmware says it took the key: the target is on its way.
ACCEPTED = re.compile(r"(entering|preparing|loading|starting)\b.{0,24}(setup|boot\s*menu|one.?time)", re.I)
# Also printed on the logo screen ("F2 BIOS Setup"), so they need a full page around them.
SETUP_NAMES = ("system setup", "bios setup", "setup utility", "aptio setup", "insydeh2o setup",
               "boot configuration")
# Words of a sentence or a window, not of the bare list of keys on a logo screen.
PROSE = re.compile(r"\b(press|hit|to|for|how|help|the|if|you|your|when|guide|manual|click|use|open|page|file|edit|view|"
                   r"search|support|www|https?)\b|[.?!。？！]\s*$|說明|说明|如何|教學|按|請|请", re.I)
LOGO_ROWS, LOGO_WORDS, BRAND_ROWS, BRAND_WORDS = 6, 6, 2, 3
OFFER = re.compile(r"\b(setup|boot|boot\s*menu|bios|diagnostics?|recovery)\b", re.I)
BOOT_SCREENS = {"dark", "no_signal", "post", "accepted"}
RESTARTS = {"leaving", "setup", "boot_menu", "unclear"}        # a black screen after these is a restart
MIN_ROWS = 6
MAX_BOOT_ROWS = 12      # more text than this is not a logo screen (a web page may well say "press F12")


def check_key(text):
    """The key by its code name, or an error: one key that firmware listens for."""
    from .hid import parse_combo
    codes = parse_combo(text)
    if len(codes) != 1 or codes[0] not in KEYS:
        raise ToolError("INVALID_REQUEST", "開機熱鍵只能是一個鍵：F1 到 F12、Delete 或 Esc。")
    return codes[0]


def is_dark(grey):
    pixels = bytes(grey[4])
    return len(pixels.translate(None, _DARK)) <= len(pixels) * DARK_DOTS


def _text_rows(lines):
    return [" ".join(n["text"] for n in r["parts"]) for r in screen._rows(
        [n for n in lines if n.get("text", "").strip()])]


def only_keys(lines):
    """A bare list of boot keys, with no more than a name beside it. Nothing else is
    sure to be a logo screen when no restart was seen."""
    rows = _text_rows(lines)
    keys = [r for r in rows if screen.KEY_NAME.search(r) and OFFER.search(r)]
    rest = [r for r in rows if r not in keys]
    return (0 < len(rows) <= LOGO_ROWS and bool(keys) and not any(PROSE.search(r) for r in rows)
            and all(len(r.split()) <= LOGO_WORDS for r in keys) and _brand(rest))


def _brand(rows):
    return len(rows) <= BRAND_ROWS and all(len(r.split()) <= BRAND_WORDS for r in rows)


def judge(lines):
    """What a read screen means: setup / boot_menu / unclear (one of the two) / accepted / leaving /
    no_signal / booted (a system or a shell runs) / post (a boot screen that
    says what its keys open) / busy (more text than a boot screen) / other."""
    rows = _text_rows(lines)
    text = "\n".join(rows)
    plain = [r for r in rows if not screen.KEY_NAME.search(r) and not ACCEPTED.search(r)]
    body = "\n".join(plain).lower()
    if len(rows) <= MIN_ROWS and NO_SIGNAL.search(text):
        return "no_signal"
    known = "\n".join(r for r in rows if not ACCEPTED.search(r))
    if screen.is_boot_menu(known):
        return "boot_menu"
    if screen.may_be_boot_menu(known):
        return "unclear"
    if screen.edits_settings(text) or (
            len(rows) >= MIN_ROWS and any(w in body for w in SETUP_NAMES)):
        menu = any(screen.BOOT_DEVICE.search(r) for r in plain) and not screen.edits_settings(text)
        return "unclear" if menu else "setup"
    if len(rows) <= MAX_BOOT_ROWS and ACCEPTED.search(text):
        return "accepted"
    # A system's own hints ("Press F2 to rename") are no boot screen.
    if screen.SHELL.search(text) or any(w in text.lower() for w in screen.OS_WORDS):
        return "booted"
    if len(rows) <= MAX_BOOT_ROWS and LEAVING.search(text):
        return "leaving"
    if any(screen.KEY_NAME.search(r) and OFFER.search(r) for r in rows):
        return "post"
    return "busy" if len(rows) > MAX_BOOT_ROWS else "other"


class BootKey:
    def __init__(self, next_frame, read, press, shrink=framediff.shrink, clock=time.monotonic):
        """``next_frame(after_seq, timeout)`` -> (seq, jpeg) or None; ``read(jpeg)`` ->
        text lines; ``press()`` presses once and returns False when the key
        did not get out (the module is away while the SUT restarts), None when it
        was too late to send it."""
        self._next, self._read, self._press = next_frame, read, press
        self._shrink, self._clock = shrink, clock
        self.presses = {"dark": 0, "lit": 0}
        self.failed = 0
        self.armed = False              # the restart was seen
        self._guess = False             # ... but only by a logo screen after a short black or a gap
        self.seen = []                  # what the screens were, in order
        self._job = None                # the read in progress
        self._booting = False           # a boot screen was read since the restart
        self._due = False               # the last picture read is one a restart follows

    def total(self):
        return sum(self.presses.values())

    # ----- reading beside the pressing ----------------------------------------
    def _start_read(self, jpeg, page, grey):
        job = {"page": page, "grey": grey, "armed": self.armed, "done": threading.Event(), "lines": None, "error": None}

        def work():
            try:
                job["lines"] = self._read(jpeg)
            except Exception as exc:  # noqa: BLE001 - handed to the loop
                job["error"] = exc
            job["done"].set()
        self._job = job
        threading.Thread(target=work, daemon=True, name="boot-key-read").start()

    def _finished(self):
        job = self._job
        if job is None or not job["done"].is_set():
            return None
        self._job = None
        if job["error"] is not None:
            raise job["error"]
        return job

    def _note(self, what):
        if not self.seen or self.seen[-1] != what:
            self.seen.append(what)

    @staticmethod
    def _share(a, b):
        if a[:4] != b[:4]:
            return 1.0
        side = framediff.CELL
        return len(framediff.changed_cells(a[4], b[4], a[2], a[3])) / ((-(-a[2] // side)) * (-(-a[3] // side)))

    # ----- the loop -------------------------------------------------------------
    def run(self, cancelled, timeout_sec):
        clock = self._clock
        deadline = clock() + timeout_sec
        seq, frame_at, taken_until = 0, clock(), float("-inf")
        grey = jpeg = page_grey = read_grey = None
        page, verdict, unread_since = 0, None, None
        came_page, came_at = None, float("-inf")     # the first picture after black or a gap
        off_only = False                # black for long after a running system: the screen may just have been off
        dark_since, gap, last_press, last_read = None, False, float("-inf"), float("-inf")
        before = None                   # the picture before the screen went black
        while not cancelled():
            now = clock()
            if now >= deadline:
                return self._result("timeout")
            got = self._next(seq, 0.05)
            now = clock()
            if got is None:
                gap = gap or now - frame_at >= GAP_SEC
            else:
                seq, jpeg = got
                grey = self._shrink(jpeg)
                frame_at = now
                if is_dark(grey):
                    dark_since = now if dark_since is None else dark_since
                    if now - dark_since >= (DARK_SEC if self._due else OFF_SEC):
                        off_only = (not self._due and bool(set(self.seen) - BOOT_SCREENS)
                                    and (off_only or self._guess or not self.armed))
                        self.armed, self._guess = True, False
                        self._note("dark")
                    before = page_grey or before
                    page_grey = verdict = None
                elif page_grey is None or self._share(page_grey, grey) > NEW_PAGE:
                    if dark_since is not None and before is not None and not self._due \
                            and self._share(before, grey) <= NEW_PAGE:
                        self.armed = self._booting = self._guess = False    # only the display was off
                    elif gap or dark_since is not None and now - dark_since >= BLACK_SEC:
                        came_page, came_at, last_read = page + 1, now, float("-inf")
                    # A picture that keeps changing gets the grace time once.
                    if unread_since is None or dark_since is not None or verdict is not None:
                        unread_since = now
                    page, page_grey, verdict, dark_since, before = page + 1, grey, None, None, None
                    if gap:                     # it went away and came back as something else
                        if self._due:
                            self.armed, self._guess = True, False
                gap = False
            job = self._finished()
            if job is not None:
                what = judge(job["lines"])
                self._note(what)
                here = job["page"] == page and page_grey is not None
                # The first pictures after it, still on the screen, and nothing else read since.
                fresh = came_page is not None and here and now - came_at < FRESH_SEC
                logo = what == "accepted" or what == "post" and only_keys(job["lines"])
                if came_page is not None and job["page"] >= came_page and not logo \
                        and not (what == "other" and _brand(_text_rows(job["lines"]))):
                    came_page = None                            # that was no boot
                if job["armed"] and what in ("setup", "boot_menu", "unclear"):
                    return self._arrived(what, cancelled, seq)
                if job["armed"] and what == "booted" and self._booting:
                    return self._result("booted")
                if what in ("leaving", "booted") and here:
                    self.armed = self._booting = self._guess = False    # still (or again) the system from before the restart
                elif what == "no_signal":
                    self.armed, self._guess = True, False
                elif logo and fresh and not self.armed:
                    self.armed = self._guess = True
                if what == "accepted" and self.armed:
                    taken_until = now + TAKEN_SEC
                self._due = self._due if not here and what not in RESTARTS else what in RESTARTS or self.armed and not self._guess and what != "booted"
                if self.armed and what in ("post", "accepted", "other"):
                    self._booting = True
                if here:
                    verdict = "other page" if self._guess and not logo else what
            lit = page_grey is not None and not gap
            if lit and self._job is None and (
                    read_grey is None or read_grey is not grey and (verdict is None or self._share(read_grey, grey))) \
                    and now - last_read >= (READ_EVERY if self.armed else IDLE_READ_EVERY):
                self._start_read(jpeg, page, grey)
                read_grey, last_read = grey, now
            if not self.armed or now < taken_until:
                continue
            blind = not lit or verdict == "no_signal"
            if self._guess and verdict != "post":
                continue                            # only at the list of keys itself
            if blind:
                may = self.presses["dark"] < DARK_MAX and now - last_press >= DARK_EVERY
            else:
                may = (self.presses["lit"] < LIT_MAX and now - last_press >= LIT_EVERY
                       and (verdict in ("post", "other")
                            or verdict is None and not self._booting and not off_only and now - unread_since < GRACE_SEC))
            if may and not cancelled():
                last_press = now
                sent = self._press()
                if sent is False:
                    self.failed += 1
                elif sent is not None:
                    self.presses["dark" if blind else "lit"] += 1
        return self._result("cancelled")

    def _arrived(self, what, cancelled, seq):
        """No more keys. Wait for those the firmware may still hold, and look again."""
        end = self._clock() + SETTLE_SEC
        jpeg = None
        while self._clock() < end and not cancelled():
            got = self._next(seq, 0.1)
            if got is not None:
                seq, jpeg = got
        out = self._result("unclear" if what == "unclear" else "reached", screen=what)
        try:
            now = judge(self._read(jpeg)) if jpeg is not None else None
        except ToolError:
            now = None
        out["still_there"] = now == what
        if now not in (None, what):
            out["screen_now"] = now
        return out

    def _result(self, reason, **more):
        return {"found": reason == "reached", "reason": reason, **more, "presses": self.total(),
                "restart_seen": self.armed, "screens": self.seen[-12:],
                **({"keys_not_sent": self.failed} if self.failed else {})}
