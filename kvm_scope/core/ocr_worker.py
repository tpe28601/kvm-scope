"""OCR child process. Runs on the OCR package's own Python (see
ocr_setup.py), so it must not import anything from kvm_scope.

Parent -> child (stdin):  <II json_len, jpeg_len> + JSON {"region": [x,y,w,h] or null,
                          "layout": bool} + JPEG
Child -> parent (stdout): <I json_len> + JSON {"width", "height", "lines": [...]} or {"error": text}
The first message from the child is {"ready": true, "engine": ..., "accel": "cpu"|"gpu",
"providers": [...]} or {"error": text}. EOF on stdin ends the child.

KVM_OCR_ACCEL=gpu in the environment asks for the graphics card (DirectML picks
the adapter); without a DirectML onnxruntime, or when the card does not take
the models or fails its first read, the child says so in "accel_note" and
reads on the CPU.

Each reply also carries "rec_new" and "rec_kept": lines read now and lines whose
picture matched one read before (LineMemory), so their text was reused.
"""

import json
import os
import struct
import sys
from collections import OrderedDict


def read_exact(pipe, size):
    data = b""
    while len(data) < size:
        part = pipe.read(size - len(data))
        if not part:
            raise EOFError
        data += part
    return data


class LineMemory:
    """Lines read before are not read again. Scrolling a web page or moving the
    focus in a menu mostly moves lines that were already read; recognising a
    line costs 15-25 ms on the CPU, comparing two small pictures well under one.

    A line matches only a remembered one whose ink is the same size within two
    pixels and the same apart from JPEG noise: at most 1% of the pixels differ
    by more than 80 grey levels, and no letter-wide strip has more than 4% of
    its pixels differ. One changed letter fills such a strip, so "45" never
    stands in for "46"; a different word has another size anyway."""

    KEEP = 3000
    NOISE = 80          # grey levels
    SHARE = 0.01        # of the whole line
    LETTER = 0.04       # of a letter-wide strip
    SURE = 0.93         # a doubtful reading is not kept: the next frame may read it better

    def __init__(self):
        self.rows = OrderedDict()       # id -> (thumb, text, score, word), oldest first
        self.by_h = {}                  # thumb height -> ids, so a lookup only scans similar lines
        self.next = 0
        self.new = self.kept = 0

    @staticmethod
    def thumb(img):
        """Grey picture of the ink only: the text box the detector draws moves
        by a few pixels between frames, the letters do not."""
        import cv2
        import numpy as np
        grey = (cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img).astype("int16")
        ink = np.abs(grey - int(np.median(grey))) > 80     # faint JPEG ringing is not ink
        rows, cols = np.flatnonzero(ink.any(1)), np.flatnonzero(ink.any(0))
        if len(rows):
            grey = grey[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        return grey

    def find(self, img):
        small = self.thumb(img)
        h = small.shape[0]
        for hh in (h, h - 1, h + 1, h - 2, h + 2):
            for key in reversed(self.by_h.get(hh, ())):
                thumb, text, score, word = self.rows[key]
                if score >= self.SURE and self.same(small, thumb):
                    self.rows.move_to_end(key)
                    return text, score, word
        return None

    def same(self, a, b):
        """Same ink? Allow two pixels of drift and JPEG noise."""
        import numpy as np
        if abs(a.shape[1] - b.shape[1]) > 2 or abs(a.shape[0] - b.shape[0]) > 2:
            return False
        h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
        for dy in (0, -1, 1, -2, 2):
            for dx in (0, -1, 1, -2, 2):
                ya, yb = max(0, dy), max(0, -dy)
                xa, xb = max(0, dx), max(0, -dx)
                hh = min(a.shape[0] - ya, b.shape[0] - yb)
                ww = min(a.shape[1] - xa, b.shape[1] - xb)
                if hh < max(2, h - 2) or ww < max(2, w - 2):
                    continue
                far = np.abs(a[ya:ya + hh, xa:xa + ww] - b[yb:yb + hh, xb:xb + ww]) > self.NOISE
                if np.count_nonzero(far) > self.SHARE * far.size:
                    continue
                # JPEG noise is spread thin; one changed letter (a clock ticking
                # 45 -> 46) piles up inside one letter's width.
                win = max(3, hh // 2)
                cols = np.convolve(far.sum(0), np.ones(win, int), "valid") if ww >= win else far.sum(0)
                if cols.max(initial=0) <= self.LETTER * hh * win:
                    return True
        return False

    def add(self, img, text, score, word):
        thumb = self.thumb(img)
        key, self.next = self.next, self.next + 1
        self.rows[key] = (thumb, text, score, word)
        self.by_h.setdefault(thumb.shape[0], []).append(key)
        while len(self.rows) > self.KEEP:
            old, (old_thumb, *_rest) = self.rows.popitem(last=False)
            self.by_h[old_thumb.shape[0]].remove(old)

    def wrap(self, engine):
        """Put the memory in front of the engine's line recogniser."""
        from rapidocr.ch_ppocr_rec.typings import TextRecOutput
        read = engine.recognize_txt

        def recognize_txt(imgs):
            imgs = list(imgs)
            found = [self.find(img) for img in imgs]
            todo = [k for k, f in enumerate(found) if f is None]
            elapse = 0.0
            if todo:
                out = read([imgs[k] for k in todo])
                elapse = out.elapse or 0.0
                words = list(out.word_results or ()) + [("", 1.0, None)] * len(todo)
                for n, k in enumerate(todo):
                    found[k] = (out.txts[n], float(out.scores[n]), words[n])
                    self.add(imgs[k], *found[k])
            self.new += len(todo)
            self.kept += len(imgs) - len(todo)
            return TextRecOutput(imgs=imgs, txts=tuple(f[0] for f in found),
                                 scores=[f[1] for f in found],
                                 word_results=tuple(f[2] for f in found), elapse=elapse)

        engine.recognize_txt = recognize_txt
        engine.again = LineMemory()          # for reread(): keeps doubtful answers too
        engine.again.SURE = 0.0
        engine.again.read = read
        return engine


def make_engine(accel):
    """(engine, used, note): DirectML when asked and it works, else the CPU."""
    import cv2
    import numpy as np
    import onnxruntime
    from rapidocr import RapidOCR
    threads = max(2, (os.cpu_count() or 4) // 2)      # leave room for the capture
    base = {"Global.log_level": "error", "Global.use_cls": False,
            # Never enlarge: the default blows a thin selection up to 736 px high.
            "Det.limit_type": "max", "Det.limit_side_len": 2560,
            "EngineConfig.onnxruntime.intra_op_num_threads": threads}
    note = ""
    if accel == "gpu":
        if "DmlExecutionProvider" not in onnxruntime.get_available_providers():
            note = "這個 OCR 套件沒有顯示卡（DirectML）版的 onnxruntime，改用 CPU。"
        else:
            try:
                # No dml_ep_cfg: RapidOCR hands a config object to onnxruntime,
                # which rejects it and quietly runs on the CPU.
                engine = RapidOCR(params=dict(base, **{"EngineConfig.onnxruntime.use_dml": True}))
                # A screen with one line: loads and prepares both models for the usual
                # size now, not on the first read. A driver that cannot run it fails here.
                probe = np.full((1080, 1920, 3), 255, np.uint8)
                cv2.putText(probe, "KVM Scope 123", (200, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2, cv2.LINE_AA)
                engine(probe)
                if all("DmlExecutionProvider" in providers for providers in _session_providers(engine)):
                    return engine, "gpu", ""
                note = "顯示卡沒有接下辨識模型，改用 CPU。"
            except Exception as exc:  # noqa: BLE001 - fall back, and say why
                note = f"顯示卡加速無法使用（{type(exc).__name__}: {exc}），改用 CPU。"[:300]
    return RapidOCR(params=base), "cpu", note


def _session_providers(engine):
    """Providers each loaded model really runs on ([] where it cannot be told)."""
    out = []
    for model in (getattr(engine, "text_det", None), getattr(engine, "text_rec", None)):
        try:
            out.append(model.session.session.get_providers())
        except AttributeError:
            pass
    return out


def background(image, x, y, w, h):
    """Most common colour of a text box: text covers less area than what is behind it."""
    import numpy as np
    box = image[max(0, y):y + h, max(0, x):x + w].reshape(-1, 3)
    if not len(box):
        return [0, 0, 0]
    return [int(v) for v in np.median(box, axis=0)][::-1]      # BGR -> RGB


def recognise(engine, jpeg, region):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return {"error": "JPEG 解不開"}
    height, width = image.shape[:2]
    left = top = 0
    if region:
        left, top = min(region[0], width), min(region[1], height)
        image = image[top:min(height, region[1] + region[3]), left:min(width, region[0] + region[2])]
        if image.shape[0] < 4 or image.shape[1] < 4:
            return {"error": "選取範圍在畫面外或太小"}
    out = engine(image)
    lines = []
    for box, text, score in zip(out.boxes if out.boxes is not None else (), out.txts or (), out.scores or ()):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        x, y = int(min(xs)), int(min(ys))
        w, h = int(max(xs)) - x, int(max(ys)) - y
        lines.append({"text": text, "x": x + left, "y": y + top, "w": w, "h": h,
                      "score": round(float(score), 3), "bg": background(image, x, y, w, h)})
    return {"width": width, "height": height, "lines": lines}


def text_colour(image, x, y, w, h, bg):
    """Colour of the strokes: the pixels that clearly differ from the background."""
    import numpy as np
    box = image[max(0, y):y + h, max(0, x):x + w].reshape(-1, 3).astype(int)
    if not len(box):
        return None
    far = box[np.abs(box - np.array(bg[::-1])).sum(axis=1) > 90]
    if len(far) < 5:
        return None
    return [int(v) for v in np.median(far, axis=0)][::-1]


def reread(image, lines, again):
    """Small or doubtful lines: enlarge 2x, dark-on-light, and read once more.

    `lines` have x, y relative to `image`; a better reading replaces the text.
    All go to the recogniser together and skip the search for text (the box is
    known): one search per line cost 30 ms on the CPU and 70 ms on a graphics
    card, which prepares anew for every picture size. `again` remembers the
    answers, good or bad: the same small print reads the same next time."""
    import cv2
    found, crops, enlarged = [], [], []
    for line in lines:
        x0, y0 = max(0, line["x"] - 2), max(0, line["y"] - 2)
        crop = image[y0:line["y"] + line["h"] + 2, x0:line["x"] + line["w"] + 2]
        if crop.size == 0:
            continue
        known = again.find(crop)
        if known:
            found.append((line, known[0], known[1]))
            continue
        big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        if line["fg"] is not None and sum(line["fg"]) > sum(line["bg"]):     # light text: make it dark on light
            big = 255 - big
        crops.append((line, crop))
        enlarged.append(big)
    if enlarged:
        out = again.read(enlarged)
        for (line, crop), text, score in zip(crops, out.txts, out.scores):
            again.add(crop, text, float(score), None)
            found.append((line, text, float(score)))
    for line, text, score in found:
        if text.strip() and score > line["score"]:
            line["text"], line["score"], line["reread"] = text, round(score, 3), True


def shapes(image, top, left):
    """Outlined boxes in an accent colour (the focus frame of a graphical setup),
    pill switches with whether each is on, thin accent bars (they mark the open
    page in a left menu), scroll bar thumbs at the right edge, and dots in an
    accent colour (the chosen one of several circles)."""
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    sat, val = hsv[..., 1], hsv[..., 2]
    frames, switches = [], []
    accent = ((sat > 90) & (val > 90)).astype(np.uint8)
    contours, _ = cv2.findContours(accent, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w < 60 or h < 20 or w * h > image.shape[0] * image.shape[1] * 0.6:
            continue
        inside = accent[y:y + h, x:x + w]
        fill = inside.mean()
        band = 3                            # a focus frame is a thin line all round
        edge = np.concatenate([inside[:band].ravel(), inside[-band:].ravel(),
                               inside[:, :band].ravel(), inside[:, -band:].ravel()]).mean()
        if fill < 0.45 and edge > 0.6:
            colour = [int(v) for v in cv2.mean(image[y:y + h, x:x + w], mask=inside)[:3]][::-1]
            frames.append({"x": x + left, "y": y + top, "w": w, "h": h, "rgb": colour})
    # The inner edge of a frame is a contour of its own: keep the outer one.
    frames = [f for f in frames if not any(
        o is not f and o["x"] <= f["x"] and o["y"] <= f["y"] and o["x"] + o["w"] >= f["x"] + f["w"]
        and o["y"] + o["h"] >= f["y"] + f["h"] and o["w"] - f["w"] < 16 for o in frames)]
    bars, thumbs, circles = [], [], []
    grey = ((sat < 50) & (val > 80) & (val < 225)).astype(np.uint8)
    white = (sat < 60) & (val > 225)
    for mask, on in ((accent, True), (grey, False)):
        # RETR_CCOMP also gives what sits inside a focus frame of the same colour.
        # Holes are left out: the hole a switch cuts in a grey card looks like one.
        contours, tree = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        for k, c in enumerate(contours):
            if tree[0][k][3] >= 0:
                continue
            x, y, w, h = cv2.boundingRect(c)
            if on and 2 <= w <= 10 and 14 <= h <= 70 and h >= 3 * w and mask[y:y + h, x:x + w].mean() > 0.6:
                bars.append({"x": x + left, "y": y + top, "w": w, "h": h})
            if on and 7 <= w <= 18 and abs(w - h) <= 3 and cv2.contourArea(c) > 0.6 * (w - 1) * (h - 1) \
                    and mask[y:y + h, x:x + w].mean() > 0.65:
                circles.append({"x": x + left, "y": y + top, "w": w, "h": h, "on": True})
            if not on and 8 <= w <= 30 and h >= 60 and h >= 4 * w and x > image.shape[1] * 0.9:
                thumbs.append({"x": x + left, "y": y + top, "w": w, "h": h})
            if any(abs(x - o["x"] + left) < 6 and abs(y - o["y"] + top) < 6 for o in switches):
                continue
            if not (12 <= h <= 60 and 1.5 <= w / h <= 3.0):
                continue
            fill = cv2.contourArea(c) / float(w * h)
            if not 0.35 <= fill <= 0.92:
                continue
            found = fill >= 0.65 and (on or val[y:y + h, x:x + w][mask[y:y + h, x:x + w] > 0].mean() > 120)
            if not found and w >= 24:
                # A white knob on the side that fits the colour. It may reach the
                # edge, so that the pill is open on that side (a low fill).
                knob = np.nonzero(white[y + 2:y + h - 2, x:x + w])[1]
                found = 0.12 <= len(knob) / float(w * h) <= 0.5 and (np.median(knob) > w / 2) == on
            if found:
                switches.append({"x": x + left, "y": y + top, "w": w, "h": h, "on": on})
    marks = [cv2.boundingRect(c) for c in cv2.findContours(grey, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]]
    for t in thumbs:                        # the arrow at the lower end of the scroll bar
        cx = t["x"] - left + t["w"] / 2
        below = [(y, x, w, h) for x, y, w, h in marks if 8 <= w <= 24 and 4 <= h <= 16
                 and abs(x + w / 2 - cx) < 5 and y + top > t["y"] + t["h"]]
        if below:
            y, x, w, h = min(below)
            t["down"] = [x + left + w // 2, y + top + h // 2]
    return {"frames": frames, "switches": switches, "bars": bars, "thumbs": thumbs, "circles": circles}


def rings(image, lines):
    """The empty circles of a choice, each just left of its text. They are hardly darker
    than the page (245 on 255), so the shape is measured where one could be: a ring that
    is a little darker all round, and even inside."""
    import cv2
    import numpy as np
    scale = image.shape[0] / 1080
    size = int(round(11 * scale))
    if size < 7:
        return []
    ys, xs = np.mgrid[-size:size + 1, -size:size + 1]
    far, turn = np.hypot(ys, xs) / scale, np.arctan2(ys, xs)
    band, inner = (far >= 7.8) & (far <= 10.8), far <= 5.5
    parts = [band & (turn >= a) & (turn < a + np.pi / 4) for a in np.arange(-np.pi, np.pi - 0.01, np.pi / 4)]
    parts = [p.astype(np.float32) / p.sum() for p in parts]
    inner = inner.astype(np.float32) / inner.sum()
    grey, out = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32), []
    for n in lines:
        y0, x0 = n["y"] + n["h"] // 2 - 4 - size, n["x"] - int(32 * scale) - size
        y1, x1 = y0 + 9 + 2 * size, n["x"] - int(12 * scale) + size
        if y0 < 0 or x0 < 0 or y1 > grey.shape[0] or x1 > grey.shape[1]:
            continue
        near = grey[y0:y1, x0:x1]
        def mean(pixels, where):
            return cv2.filter2D(pixels, -1, where)[size:-size, size:-size]
        page = mean(near, inner)
        darker = np.stack([page - mean(near, p) for p in parts])
        least = np.where((mean(near * near, inner) - page * page < 6) & (darker.max(axis=0) < 60), darker.min(axis=0), 0)
        y, x = np.unravel_index(np.argmax(least), least.shape)
        if least[y, x] > 1.2:
            out.append({"x": int(x0 + x), "y": int(y0 + y), "w": 2 * size, "h": 2 * size, "on": False})
    return out


def layout(engine, jpeg, region):
    """recognise() plus what a settings screen needs: text colour, re-read small
    or doubtful lines, focus frames and switches."""
    import cv2
    import numpy as np
    out = recognise(engine, jpeg, region)
    if "error" in out:
        return out
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    left = top = 0
    if region:
        left, top = min(region[0], image.shape[1]), min(region[1], image.shape[0])
        image = image[top:region[1] + region[3], left:region[0] + region[2]]
    doubtful = []
    for line in out["lines"]:
        lx, ly = line["x"] - left, line["y"] - top
        line["fg"] = text_colour(image, lx, ly, line["w"], line["h"], line["bg"])
        if line["score"] < 0.9 or line["h"] < 16:
            doubtful.append((line, dict(line, x=lx, y=ly)))
    reread(image, [probe for _line, probe in doubtful], engine.again)
    for line, probe in doubtful:
        if probe.get("reread"):
            line.update(text=probe["text"], score=probe["score"], reread=True)
    out.update(shapes(image, top, left))
    out["circles"] += [dict(c, x=c["x"] + left, y=c["y"] + top) for c in rings(
        image, [dict(n, x=n["x"] - left, y=n["y"] - top) for n in out["lines"]])]
    return out


def main():
    source = sys.stdin.buffer
    sink = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    sys.stdout = sys.stderr          # a library that prints must not break the protocol

    def send(value):
        data = json.dumps(value).encode("utf-8")
        sink.write(struct.pack("<I", len(data)) + data)
        sink.flush()

    try:
        import onnxruntime
        engine, used, note = make_engine(os.environ.get("KVM_OCR_ACCEL", "cpu"))
        memory = LineMemory()
        memory.wrap(engine)
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        send({"error": f"{type(exc).__name__}: {exc}"})
        return 1
    send({"ready": True, "engine": "rapidocr", "accel": used, "accel_note": note,
          "providers": list(onnxruntime.get_available_providers())})
    while True:
        try:
            head_len, jpeg_len = struct.unpack("<II", read_exact(source, 8))
            head = json.loads(read_exact(source, head_len))
            jpeg = read_exact(source, jpeg_len)
        except EOFError:
            return 0
        try:
            read = layout if head.get("layout") else recognise
            memory.new = memory.kept = 0
            out = read(engine, jpeg, head.get("region"))
            if "error" not in out:
                out.update(rec_new=memory.new, rec_kept=memory.kept)
            send(out)
        except Exception as exc:  # noqa: BLE001
            send({"error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    sys.exit(main())
