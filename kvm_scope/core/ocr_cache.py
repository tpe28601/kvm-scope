"""Read only what changed since the last structured read.

A key press in BIOS Setup changes a row or two and the help text; reading the
whole 1920x1080 screen again costs a second or more, a few changed blocks a
fifth of that each. The last layout read is kept with a small grey copy of its
picture. The next read compares the two (framediff cells), reads only the
changed blocks, and keeps the rest of the old reading.

Every doubt goes to a full read: no earlier read, another resolution, a large
part of the screen changed (a new page), too many blocks, or many partial
reads in a row (so small errors cannot pile up).
"""

from __future__ import annotations

import threading

from . import framediff, ocr

FULL_EVERY = 15          # partial reads in a row before a full one
MAX_AREA = 0.35          # share of the screen; more changed than this is a new page
MAX_BLOCKS = 6
PAD = 12                 # screen pixels around a changed block


def _hit(a, b):
    """Do rectangles [x, y, w, h] (or dicts with x, y, w, h) overlap?"""
    ax, ay, aw, ah = (a["x"], a["y"], a["w"], a["h"]) if isinstance(a, dict) else a
    bx, by, bw, bh = (b["x"], b["y"], b["w"], b["h"]) if isinstance(b, dict) else b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def _union(a, b):
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
    return [x0, y0, x1 - x0, y1 - y0]


def regions(boxes, lines, width, height):
    """Changed blocks grown to whole text lines they touch (a line read in half
    would lose its other half), padded and merged where they meet."""
    out = []
    for box in boxes:
        r = [box[0] - PAD, box[1] - PAD, box[2] + 2 * PAD, box[3] + 2 * PAD]
        grew = True
        while grew:
            grew = False
            for n in lines:
                if _hit(r, n):
                    u = _union(r, [n["x"] - PAD, n["y"] - PAD, n["w"] + 2 * PAD, n["h"] + 2 * PAD])
                    if u != r:
                        r, grew = u, True
        out.append(r)
    merged = True
    while merged:
        merged = False
        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                if _hit(out[i], out[j]):
                    out[i] = _union(out[i], out.pop(j))
                    merged = True
                    break
            if merged:
                break
    clamped = []
    for x, y, w, h in out:
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(width, x + w), min(height, y + h)
        if x1 - x0 >= 4 and y1 - y0 >= 4:
            clamped.append([x0, y0, x1 - x0, y1 - y0])
    return clamped


class PartialReader:
    """``read(jpeg, region)`` is a layout read (OcrReader.read with layout=True),
    ``shrink(jpeg)`` framediff.shrink."""

    def __init__(self, read, shrink=None):
        self._read, self._shrink = read, shrink or framediff.shrink
        self._base = None            # {"grey", "read", "partial"}
        self._lock = threading.Lock()       # the page and an AI may ask at the same time

    def reset(self):
        self._base = None

    def read(self, jpeg, full=False):
        """A layout read with "ocr_mode" full / partial / same and "regions"."""
        with self._lock:
            return self._read_locked(jpeg, full)

    def _read_locked(self, jpeg, full):
        grey = self._shrink(jpeg)
        plan = None if full else self._plan(grey)
        if plan is None:
            out = self._read(jpeg, None)
            self._base = {"grey": grey, "read": out, "partial": 0}
            return dict(out, ocr_mode="full", regions=[])
        base = self._base
        if not plan:
            # The old picture stays the reference: changes too small to see one
            # frame at a time must still add up to a difference.
            return dict(base["read"], ocr_mode="same", regions=[], ms=0)
        lines = [dict(n) for n in base["read"]["lines"] if not any(_hit(n, r) for r in plan)]
        frames = [f for f in base["read"].get("frames") or [] if not any(_hit(f, r) for r in plan)]
        switches = [s for s in base["read"].get("switches") or [] if not any(_hit(s, r) for r in plan)]
        ms = 0
        for r in plan:
            part = self._read(jpeg, r)
            ms += part.get("ms", 0)
            lines += part["lines"]
            frames += part.get("frames") or []
            switches += part.get("switches") or []
        for n in lines:
            n.pop("highlight", None)
        lines.sort(key=lambda n: (n["y"], n["x"]))
        ocr.mark_highlights(lines)
        out = dict(base["read"], lines=lines, frames=frames, switches=switches,
                   text=ocr.as_text(lines), ms=ms)
        self._base = {"grey": grey, "read": out, "partial": base["partial"] + 1}
        return dict(out, ocr_mode="partial", regions=plan)

    def _plan(self, grey):
        """None: read it all. []: nothing changed. Else the regions to read."""
        base = self._base
        if base is None or base["partial"] >= FULL_EVERY or base["grey"][:4] != grey[:4]:
            return None
        width, height, sw, sh = grey[:4]
        cells = framediff.changed_cells(base["grey"][4], grey[4], sw, sh)
        if not cells:
            return []
        plan = regions(framediff.boxes(cells, width, height), base["read"]["lines"], width, height)
        if len(plan) > MAX_BLOCKS or sum(w * h for _x, _y, w, h in plan) > MAX_AREA * width * height:
            return None
        return plan
