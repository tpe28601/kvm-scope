"""Wait until the picture has stopped changing, and read it meanwhile.

A menu that is still drawing reads as nonsense, so a read waits for a still
picture. Two things made that wait longer than needed: the read only began once
the wait was over, and one animated advertisement or loading placeholder kept
the whole screen from ever counting as still (4 s lost on every read of a news
page). So the read starts early and is thrown away if the screen changed under
it, and a spot that keeps changing is left out: the rest has to be still.

Only new frames prove that a screen is still. When none arrive (the signal is
gone, the SUT changes its video mode, the capture hangs) the last picture says
nothing about now, so it never counts as stable.
"""

from __future__ import annotations

import time

from . import framediff
from .storage import now_ms

STALLED_MS = 1000       # capture sends a still screen again and again: this long without one, it hangs
EARLY_SEC = 0.12        # this long without a change: likely done, start reading
EARLY_READS = 2         # a picture that keeps changing is not read over and over
MOVING_TIMES = 3        # a cell that changed this often ...
MOVING_SEC = 0.6        # ... over at least this long is an animation, not drawing
MOVING_SHARE = 0.35     # more of the screen than this: a video or a scroll, wait for it
MOVING_KEEP_SEC = 15.0  # the next read of the same page need not find the spots again


def _around(cells):
    """An animation spills over its edges now and then. A single cell (a caret) stays as it is."""
    if len(cells) < 4:
        return set(cells)
    return {(x + dx, y + dy) for x, y in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1)}


def frame_age_ms(meta):
    return max(0, now_ms() - meta["captured_utc_ms"])


class Settler:
    def __init__(self, video):
        self._video = video
        self._last = None       # (time, grey, moving cells) of the previous wait

    def _known(self, grey):
        """Moving cells of the previous wait, if everything else still looks the same."""
        if self._last is None:
            return set()
        when, old, moving = self._last
        if time.monotonic() - when > MOVING_KEEP_SEC or old[:4] != grey[:4]:
            return set()
        if set(framediff.changed_cells(old[4], grey[4], grey[2], grey[3])) - moving:
            return set()
        return moving

    def wait(self, settle_ms, timeout_ms, early=None):
        """{"meta", "jpeg", "stable", "read", "moving", "frame_age_ms",
        "stalled"}: the newest frame once the
        picture has been still for ``settle_ms`` (at most ``timeout_ms``).

        ``early(jpeg)`` reads the picture during the wait. "read" is its result
        when the screen was still the same afterwards ("meta" and "jpeg" are then
        the frame it belongs to), else None. "moving": [x, y, w, h] of spots that
        kept changing and were not waited for. "frame_age_ms": how old the newest
        frame is; "stalled": no new one for STALLED_MS."""
        deadline = time.monotonic() + max(0, min(int(timeout_ms), 15_000)) / 1000.0
        settle = max(0, min(int(settle_ms), 5000)) / 1000.0
        meta, jpeg = self._video.frame(wait_ms=2000)
        last = framediff.shrink(jpeg)
        began = still_since = time.monotonic()
        known = self._known(last) if settle else set()
        moving, seen = known, {}            # cell -> [first change, last change, changes]
        done, tries, stable = None, 0, settle == 0 and frame_age_ms(meta) < STALLED_MS
        while not stable and time.monotonic() < deadline:
            if (early is not None and tries < EARLY_READS and EARLY_SEC < settle
                    and (done is None or done[3] < still_since)
                    and time.monotonic() - still_since >= EARLY_SEC):
                tries += 1
                at = time.monotonic()
                done = (meta, jpeg, early(jpeg), at)
            got = self._video.wait_frame(meta["seq"], min(1.0, max(0.05, deadline - time.monotonic())))
            now = time.monotonic()
            if got is None:                 # no new frame: nothing is known about the screen now
                time.sleep(0.02)            # a lost capture answers at once
            else:
                meta, jpeg = got
                grey = framediff.shrink(jpeg)
                if grey[:4] != last[:4]:
                    began, known, seen, moving, done = now, set(), {}, set(), None
                else:
                    cells = set(framediff.changed_cells(last[4], grey[4], grey[2], grey[3]))
                    if cells - known:       # another page may be coming: trust nothing old
                        known = set()
                    for cell in cells:
                        entry = seen.setdefault(cell, [now, now, 0])
                        entry[1], entry[2] = now, entry[2] + 1
                    moving = known | _around({c for c, (first, latest, times) in seen.items()
                                              if times >= MOVING_TIMES and latest - first >= MOVING_SEC})
                    side = framediff.CELL
                    if len(moving) > MOVING_SHARE * (-(-grey[2] // side)) * (-(-grey[3] // side)):
                        moving = set()
                last = grey
                still_since = max([began] + [e[1] for c, e in seen.items() if c not in moving])
            if got is not None and now - still_since >= settle:
                stable = True
        self._last = (time.monotonic(), last, moving) if stable and moving else None
        age = frame_age_ms(meta)
        out = {"frame_age_ms": age, "stalled": age >= STALLED_MS, "meta": meta, "jpeg": jpeg, "stable": stable, "read": None,
               "moving": framediff.boxes(moving, last[0], last[1])[:framediff.MAX_BOXES] if moving else []}
        if done is not None and done[3] >= still_since:
            out.update(meta=done[0], jpeg=done[1], read=done[2])
        return out
