"""OCR child process. Runs on the OCR package's own Python (see
ocr_setup.py), so it must not import anything from kvm_scope.

Parent -> child (stdin):  <II json_len, jpeg_len> + JSON {"region": [x,y,w,h] or null,
                          "layout": bool} + JPEG
Child -> parent (stdout): <I json_len> + JSON {"width", "height", "lines": [...]} or {"error": text}
The first message from the child is {"ready": true, "engine": ...} or {"error": text}.
EOF on stdin ends the child.
"""

import json
import os
import struct
import sys


def read_exact(pipe, size):
    data = b""
    while len(data) < size:
        part = pipe.read(size - len(data))
        if not part:
            raise EOFError
        data += part
    return data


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


def reread(engine, image, line, bg, fg):
    """Small or doubtful text: enlarge 2x, dark-on-light, and read again."""
    import cv2
    pad = max(4, line["h"] // 3)
    x0, y0 = max(0, line["x"] - pad), max(0, line["y"] - pad)
    crop = image[y0:line["y"] + line["h"] + pad, x0:line["x"] + line["w"] + pad]
    if crop.size == 0:
        return
    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    if fg is not None and sum(fg) > sum(bg):          # light text: make it dark on light
        crop = 255 - crop
    out = engine(crop)
    if not out.txts:
        return
    text = " ".join(out.txts)
    score = float(min(out.scores))
    if score > line["score"]:
        line["text"], line["score"], line["reread"] = text, round(score, 3), True


def shapes(image, top, left):
    """Outlined boxes in an accent colour (the focus frame of a graphical setup)
    and pill switches, with whether each switch is on."""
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
    grey = ((sat < 50) & (val > 120) & (val < 225)).astype(np.uint8)
    for mask, on in ((accent, True), (grey, False)):
        # RETR_LIST: a switch sits inside the focus frame, which has the same colour.
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            if any(abs(x - o["x"] + left) < 6 and abs(y - o["y"] + top) < 6 for o in switches):
                continue
            if not (12 <= h <= 60 and 1.5 <= w / h <= 3.0):
                continue
            fill = cv2.contourArea(c) / float(w * h)
            if 0.65 <= fill <= 0.92:
                switches.append({"x": x + left, "y": y + top, "w": w, "h": h, "on": on})
    return frames, switches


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
    for line in out["lines"]:
        lx, ly = line["x"] - left, line["y"] - top
        line["fg"] = text_colour(image, lx, ly, line["w"], line["h"], line["bg"])
        if line["score"] < 0.9 or line["h"] < 16:
            probe = dict(line, x=lx, y=ly)
            reread(engine, image, probe, line["bg"], line["fg"])
            if probe.get("reread"):
                line.update(text=probe["text"], score=probe["score"], reread=True)
    out["frames"], out["switches"] = shapes(image, top, left)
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
        from rapidocr import RapidOCR
        threads = max(2, (os.cpu_count() or 4) // 2)      # leave room for the capture
        engine = RapidOCR(params={"Global.log_level": "error", "Global.use_cls": False,
                                  # Never enlarge: the default blows a thin selection up to 736 px high.
                                  "Det.limit_type": "max", "Det.limit_side_len": 2560,
                                  "EngineConfig.onnxruntime.intra_op_num_threads": threads})
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        send({"error": f"{type(exc).__name__}: {exc}"})
        return 1
    send({"ready": True, "engine": "rapidocr"})
    while True:
        try:
            head_len, jpeg_len = struct.unpack("<II", read_exact(source, 8))
            head = json.loads(read_exact(source, head_len))
            jpeg = read_exact(source, jpeg_len)
        except EOFError:
            return 0
        try:
            read = layout if head.get("layout") else recognise
            send(read(engine, jpeg, head.get("region")))
        except Exception as exc:  # noqa: BLE001
            send({"error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    sys.exit(main())
