"""Did the screen change since a frame the caller already has?

An agent that drives a test machine asks for a picture after every step, and
most of those pictures are the same as the last one. Each frame it receives
leaves a small grey copy here; the next request names that frame and gets
"unchanged" instead of another full JPEG.

"Unchanged" is the answer that can mislead, so every doubt goes the other way:
an unknown frame, another resolution or a decoder that fails all count as
changed, and the caller gets the picture.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from . import mf, wic

SCALE = 4            # one grey pixel stands for 4x4 screen pixels
THRESHOLD = 12       # grey levels; repeated JPEGs of a still screen stay below this
CELL = 16            # grey pixels per side of a cell (64 screen pixels)
KEEP = 16            # frames remembered
MAX_BOXES = 12


def shrink(jpeg):
    """(width, height, small_width, small_height, grey bytes) of one JPEG."""
    mf.ensure_thread_com()
    return wic.decode_gray(jpeg, SCALE)


def changed_cells(old, new, width, height, ignore=()):
    """Cells with at least one clearly different pixel; `ignore` is in screen pixels."""
    cells = set()
    for y in range(height):
        a, b = old[y * width:(y + 1) * width], new[y * width:(y + 1) * width]
        if a == b:
            continue
        for x in range(width):
            if abs(a[x] - b[x]) <= THRESHOLD or (x // CELL, y // CELL) in cells:
                continue
            # A grey pixel is ignored only when all of it lies inside the rectangle.
            sx, sy = x * SCALE, y * SCALE
            if any(l <= sx and t <= sy and sx + SCALE <= l + w and sy + SCALE <= t + h
                   for l, t, w, h in ignore):
                continue
            cells.add((x // CELL, y // CELL))
    return cells


def boxes(cells, width, height):
    """Touching cells merged into [x, y, w, h] rectangles in screen pixels, largest first."""
    left, out, side = set(cells), [], CELL * SCALE
    while left:
        todo, group = [left.pop()], []
        while todo:
            cx, cy = todo.pop()
            group.append((cx, cy))
            for near in ((cx + dx, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                if near in left:
                    left.remove(near)
                    todo.append(near)
        x0, y0 = min(c[0] for c in group) * side, min(c[1] for c in group) * side
        x1 = min(width, (max(c[0] for c in group) + 1) * side)
        y1 = min(height, (max(c[1] for c in group) + 1) * side)
        out.append([x0, y0, x1 - x0, y1 - y0])
    return sorted(out, key=lambda b: -b[2] * b[3])


class FrameDiff:
    def __init__(self, shrink=shrink):
        self._shrink = shrink
        self._lock = threading.Lock()
        self._seen = OrderedDict()      # seq -> shrunk frame

    def check(self, seq, jpeg, since=None, ignore=()):
        """Remember frame `seq` and compare it with frame `since`.

        Returns {"changed": bool, "boxes": [...], "reason": str or None}."""
        try:
            new = self._shrink(jpeg)
        except Exception as exc:  # noqa: BLE001 - no comparison means "send the picture"
            return {"changed": True, "boxes": [], "reason": f"compare_failed: {exc}"}
        with self._lock:
            old = self._seen.get(since)
            self._seen[seq] = new
            self._seen.move_to_end(seq)
            if old is not None and since in self._seen:
                self._seen.move_to_end(since)
            while len(self._seen) > KEEP:
                self._seen.popitem(last=False)
        if since is None:
            return {"changed": True, "boxes": [], "reason": None}
        if old is None:
            return {"changed": True, "boxes": [], "reason": "unknown_frame"}
        if old[:4] != new[:4]:
            return {"changed": True, "boxes": [], "reason": "size_changed"}
        found = boxes(changed_cells(old[4], new[4], new[2], new[3], ignore), new[0], new[1])
        return {"changed": bool(found), "boxes": found[:MAX_BOXES], "reason": None}
