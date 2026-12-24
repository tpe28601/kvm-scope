"""While the BIOS map is built: keep every page as a test case to be confirmed.

Off unless the operator switches it on. The map comes first. While it is built
only references to screens already read are collected here; joining, writing
and looking for earlier cases happen in a thread of their own, no method
raises, and nothing is written when the disk is nearly full (the map itself
still has to be saved).

The answers are what the tool read, marked ``pending``: they count in no score
until the operator has looked at them. Building the map again does not pile
up pages: a case nobody worked on is replaced, and a page that reads the same
as one the operator has worked on is not kept again.
"""

from __future__ import annotations

import functools
import hashlib
import json
import queue
import shutil
import threading
from pathlib import Path

from . import replay
from .bios_nav import PageRows, groups_of, page_names, same_page, squash
from .cases import MAX_ANSWERS, MAX_FRAMES, MAX_TEXT, code_version
from .errors import ToolError
from .storage import _atomic_write

FILE = "case_settings.json"
MIN_FREE = 1024 ** 3
MAX_SEEN = 130               # screens held for one page
MAX_WAITING = 6              # pages not written yet; more means the disk does not keep up


class Switch:
    """The operator's setting, and what the last map build kept."""

    def __init__(self, root):
        self.path = Path(root) / FILE
        self.last = None

    def on(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8")).get("keep_map_pages") is True
        except (OSError, ValueError, AttributeError):
            return False

    def set(self, on):
        try:
            _atomic_write(self.path, {"keep_map_pages": bool(on)})
        except OSError as exc:
            raise ToolError("CONFIG_SAVE_FAILED", f"設定沒有存成：{exc}", 500) from exc

    def status(self):
        return {"on": self.on(), "last": self.last.report() if self.last else None}


def _quiet(fn):
    """The map must not notice any trouble in here."""
    @functools.wraps(fn)
    def inner(self, *args):
        try:
            return fn(self, *args)
        except Exception as exc:                # noqa: BLE001
            self._trouble(exc)
    return inner


def useful(shots, options):
    """(screens, whole): those that show rows the ones before do not, until together
    they are the page as the map has it (``options``). What comes after that is the way
    back up. whole: they are; else only the pictures are worth keeping."""
    def text(some):
        return [(g or None, o.get("kind"), o["label"], o.get("value")) for o, g in zip(some, groups_of(some))]
    want = [(o.get("group") or None, o.get("kind"), o["label"], o.get("value")) for o in options]
    rows, out = PageRows(), []
    for shot in [s for s in shots if s[0].get("stable", True)] or shots:
        before = text(rows.rows)
        rows.add(shot[0].get("options") or [], shot[0].get("spots"))
        if not out or text(rows.rows) != before:
            out.append(shot)
        if text(rows.rows) == want:
            break
    else:
        return out[:MAX_FRAMES], False
    return out[:MAX_FRAMES], len(out) <= MAX_FRAMES


NOT_ASKED = "not_asked：讀到了、但沒有做成題目的選項數（同名分不清楚、這頁沒接完整或題數已滿），不是漏讀的數量。這頁有沒有讀完看地圖的 complete。"


def questions(shots, whole=True):
    """(answers, not asked): the page and every option as the tool reads them now. Not
    asked are options that were read but cannot be asked for (twice under one heading),
    and too many. It says nothing about rows that were not read."""
    screens = [s[0] for s in shots]
    page = replay.answer(screens, {"ask": "page"})
    if page["decision"] != "read":
        return [], 0
    out, left, asked = [{"ask": "page", "decision": "read", "page": page["page"]}], 0, set()
    rows, _focused, _doubt = replay._joined(screens)
    mouse = bool(screens[0].get("pointer"))
    for row, group in zip(rows, groups_of(rows)):
        if row.get("kind") == "section":
            continue
        if not whole:
            left += 1
            continue
        key = (group, row["label"])
        got = None if key in asked else replay.answer(screens, {"ask": "option", "label": row["label"], "group": group})
        asked.add(key)
        texts = [str(t or "") for t in (page["page"], group, row["label"], row.get("value"))]
        if (got is None or got["decision"] != "read" or len(out) >= MAX_ANSWERS or not texts[2].strip()
                or max(map(len, texts)) > MAX_TEXT):
            left += 1
            continue
        out.append({"ask": "option", "decision": "read", "page": page["page"], "group": got["group"], "label": got["label"],
                    "value": got["value"], "focus": "na" if mouse else got["focus"]})
    return out, left


def signature(shots):
    """What the page says, apart from where the focus is."""
    rows, _focused, _doubt = replay._joined([s[0] for s in shots])
    text = [[squash(g or ""), squash(r["label"]), squash(r.get("value") or "")] for r, g in zip(rows, groups_of(rows))]
    return hashlib.sha256(json.dumps(text, ensure_ascii=False).encode()).hexdigest()[:16]


class Keeper:
    """Looks on while one map is built. see(), page(), failed() and close() are called
    by the map; the rest runs in the writing thread."""

    def __init__(self, store, platform, sut_id, entry_of):
        self._store, self._platform, self._sut, self._entry_of = store, platform, sut_id, entry_of
        self._seen, self._closed = [], False
        self._queue = queue.Queue()
        self.saved = self.same = self.not_saved = 0
        self.error = None
        self._thread = threading.Thread(target=self._write_all, daemon=True, name="page-cases")
        self._thread.start()

    def _trouble(self, exc):
        self.not_saved += 1
        self.error = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"

    # ----- called while the map is built: no work, no waiting -----
    @_quiet
    def see(self, screen):
        entry = self._entry_of(screen)
        if entry is not None:
            self._seen.append((screen, entry[1], entry[2]))
            del self._seen[:-MAX_SEEN]

    @_quiet
    def page(self, page):
        seen, self._seen = self._seen, []
        self._put(("page", page["name"], page.get("page"), seen, page["options"]))

    @_quiet
    def failed(self, name, exc):
        seen, self._seen = self._seen, []
        if exc.code != "CANCELLED" and seen:
            self._put(("failed", name, None, seen[-1:], {"code": exc.code, "message": exc.message}))

    @_quiet
    def close(self):
        if not self._closed:
            self._closed, self._seen = True, []
            self._queue.put(None)

    def _put(self, job):
        if self._queue.qsize() >= MAX_WAITING:
            raise ToolError("CASE_NOT_SAVED", "寫入太慢，這一頁沒有存。")
        self._queue.put(job)

    def report(self):
        return {"saved": self.saved, "same": self.same, "not_saved": self.not_saved, "error": self.error,
                "running": self._thread.is_alive()}

    def wait(self, timeout=None):
        self._thread.join(timeout)

    # ----- the writing thread -----
    def _write_all(self):
        while True:
            job = self._queue.get()
            if job is None:
                return
            self._write(*job)

    @_quiet
    def _write(self, what, name, title, seen, more):
        error = more if what == "failed" else None
        whole = True
        if what == "page":
            # Screens passed on the way here show other pages.
            names = next((page_names(s[0]) for s in reversed(seen) if page_names(s[0])), [])
            first = len(seen)
            while first and title and seen[first - 1][0].get("page") and same_page(
                    seen[first - 1][0]["page"], title, page_names(seen[first - 1][0]) or names):
                first -= 1
            shots, whole = useful(seen[first:], more)
        else:
            shots = seen
        if not shots:
            raise ToolError("CASE_NOT_SAVED", f"「{name}」沒有可以存的畫面。")
        key = {"sut_id": self._sut, "platform": self._platform, "page": name, "failed": what == "failed"}
        sign = signature(shots)
        with self._store.auto_lock:
            # Read fresh under the lock so overlapping map builds never leave duplicates.
            known = self._store.auto_cases()
            mine = []
            for i, a in known:
                if all(a.get(k) == v for k, v in key.items()) and (self._store.dir / i / "case.json").is_file():
                    full = self._store.full(i)
                    mine.append((i, {"sut_id": full.get("sut_id", "")} | full["auto"]))
            if any(a.get("touched") and a["signature"] == sign for _i, a in mine):
                self.same += 1
                return
            probe = self._store.dir
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            if shutil.disk_usage(probe).free < MIN_FREE:
                raise ToolError("CASE_NOT_SAVED", "磁碟剩不到 1 GB，沒有存測試案例。")
            answers, left = ([], 0) if error else questions(shots, whole)
            auto = key | {"signature": sign, "touched": False, "not_asked": left, "about": NOT_ASKED, "error": error}
            self._store.save_page(shots, code_version(), f"{name}（建地圖時停在這裡）" if error else name,
                                  self._sut, auto, answers)
            for old, _a in mine:
                self._store.drop_untouched(old)
            self.saved += 1
