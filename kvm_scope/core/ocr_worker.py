"""OCR child process. Runs inside the separate OCR environment made by
tools/setup_ocr.py, so it must not import anything from kvm_scope.

Parent -> child (stdin):  <II json_len, jpeg_len> + JSON {"region": [x,y,w,h] or null} + JPEG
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
            send(recognise(engine, jpeg, head.get("region")))
        except Exception as exc:  # noqa: BLE001
            send({"error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    sys.exit(main())
