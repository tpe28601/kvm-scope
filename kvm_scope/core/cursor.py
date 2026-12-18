"""Find the mouse pointer by moving it and comparing two frames.

BIOS Setup takes only relative mouse reports and never says where its pointer
is, so a click "at x, y" has to look: grab a frame, move, grab another. The
pixels that changed are the pointer's old place and its new one; the new
one's top-left corner is the arrow's tip (the hot spot of an arrow pointer).

Frames are compared as grey pictures at half size (SCALE), which keeps the
tip within about 2 pixels. Everything here works on grey bytes, so it can be
tested without a capture card.
"""

from __future__ import annotations

from . import mf, wic

SCALE = 2             # one grey pixel stands for 2x2 screen pixels
THRESHOLD = 40        # grey levels; JPEG noise of a still screen stays below this
MIN_PIXELS = 3        # smaller changes are noise
MAX_SIDE = 160        # screen pixels: a bigger change is the screen redrawing, not the pointer


def blobs(old, new, width, height):
    """Groups of changed grey pixels as [x0, y0, x1, y1, pixels] in screen pixels
    (x1, y1 exclusive), biggest first."""
    hit = set()
    for y in range(height):
        a, b = old[y * width:(y + 1) * width], new[y * width:(y + 1) * width]
        if a == b:
            continue
        for x in range(width):
            if abs(a[x] - b[x]) > THRESHOLD:
                hit.add((x, y))
    out = []
    while hit:
        todo, group = [hit.pop()], []
        while todo:
            x, y = todo.pop()
            group.append((x, y))
            for near in ((x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                if near in hit:
                    hit.remove(near)
                    todo.append(near)
        xs, ys = [p[0] for p in group], [p[1] for p in group]
        out.append([min(xs) * SCALE, min(ys) * SCALE, (max(xs) + 1) * SCALE,
                    (max(ys) + 1) * SCALE, len(group)])
    return sorted(out, key=lambda b: -b[4])


def locate(found, moved, before=None, icon=None):
    """Where the pointer is after a move of ``moved`` (dx, dy in screen pixels,
    the expected shift). ``before`` is its last known tip, ``icon`` its size
    (w, h). Returns (tip, icon) or raises LookupError saying why not."""
    found = [b for b in found if b[4] >= MIN_PIXELS]
    if not found:
        raise LookupError("畫面上沒有任何變化：游標可能沒動（已經在邊上）、被藏起來，或鍵鼠沒連上。")
    if any(b[2] - b[0] > MAX_SIDE + abs(moved[0]) or b[3] - b[1] > MAX_SIDE + abs(moved[1])
           for b in found[:1]) or len(found) > 4:
        raise LookupError("畫面正在變動，分不出哪一塊是游標；等畫面停下來再試。")
    if len(found) >= 2:
        a, b = found[0], found[1]
        if len(found) > 2:
            # Something else changed too: keep the two that look most alike.
            pairs = [(abs((p[2] - p[0]) - (q[2] - q[0])) + abs((p[3] - p[1]) - (q[3] - q[1])), p, q)
                     for i, p in enumerate(found) for q in found[i + 1:]]
            _d, a, b = min(pairs, key=lambda t: t[0])
        shift = (b[0] - a[0], b[1] - a[1])
        new = b if shift[0] * moved[0] + shift[1] * moved[1] > 0 else a
        return (new[0], new[1]), (new[2] - new[0], new[3] - new[1])
    # One group: the old and the new pointer overlap (a short move).
    x0, y0, x1, y1, _n = found[0]
    if icon is None:
        if before is None:
            raise LookupError("移動太短，新舊游標疊在一起，還不知道游標多大；先移遠一點再試。")
        return (before[0] + moved[0], before[1] + moved[1]), None
    tx = x1 - icon[0] if moved[0] > 0 else x0
    ty = y1 - icon[1] if moved[1] > 0 else y0
    return (tx, ty), icon


def grey(jpeg):
    """(width, height, small_width, small_height, grey bytes) at SCALE."""
    mf.ensure_thread_com()
    return wic.decode_gray(jpeg, SCALE)
