"""Text on the captured screen, read by RapidOCR in a child process.

RapidOCR needs numpy, OpenCV and onnxruntime, which the service itself must not
depend on. They live in a package of their own under the data folder
(ocr_setup.py installs it) and are only loaded when somebody asks for text;
the child is closed again after a while without work.
"""

from __future__ import annotations

import json
import re
import struct
import subprocess
import threading
import time

from .errors import ToolError
from .framediff import FrameDiff
from .ocr_setup import WORKER, find

START_TIMEOUT = 60.0         # first start loads the models from disk
READ_TIMEOUT = 30.0
IDLE_CLOSE_SEC = 600.0
MAX_WAIT_MS = 25_000


def mark_highlights(lines):
    """Flag lines whose background clearly differs from the usual one on this screen.

    In a menu that is the selected row. It is a hint: tabs and buttons differ too."""
    if len(lines) < 3:
        return
    def near(a, b):
        return sum(abs(x - y) for x, y in zip(a, b)) < 90
    usual = max((line["bg"] for line in lines),
                key=lambda c: sum(near(c, other["bg"]) for other in lines))
    for line in lines:
        if not near(line["bg"], usual):
            line["highlight"] = True


def as_text(lines):
    """Lines in reading order; pieces of one row are joined, gaps become spaces."""
    rows = []
    for line in sorted(lines, key=lambda n: n["y"] + n["h"] / 2):
        middle = line["y"] + line["h"] / 2
        if rows and abs(middle - rows[-1]["middle"]) < min(line["h"], rows[-1]["h"]) / 2:
            rows[-1]["parts"].append(line)
        else:
            rows.append({"middle": middle, "h": line["h"], "parts": [line]})
    out = []
    for row in rows:
        text, end = "", None
        for part in sorted(row["parts"], key=lambda n: n["x"]):
            char = max(1.0, part["w"] / max(1, len(part["text"])))
            if end is not None:
                text += " " * max(1, round((part["x"] - end) / char))
            text, end = text + part["text"], part["x"] + part["w"]
        out.append(text)
    return "\n".join(out)


def squash(text):
    """OCR may drop or add spaces, so they do not count when looking for text."""
    return re.sub(r"\s+", "", text).lower()


class OcrReader:
    def __init__(self, root, command=None, keep=None):
        self._root = root
        self._command = command
        # keep() True: stay loaded however long it has been idle (the video is
        # open, so another read is coming and a reload costs seconds).
        self._keep = keep or (lambda: False)
        self._lock = threading.Lock()       # one picture at a time
        self._child = None
        self._last_use = 0.0

    def available(self):
        return bool(self._command) or bool((find(self._root) or {}).get("usable"))

    # ------------------------------------------------------------- child process
    def _receive(self, timeout):
        child = self._child
        timer = threading.Timer(timeout, child.kill)     # a stuck child must not hold the caller
        timer.daemon = True
        timer.start()
        try:
            head = child.stdout.read(4)
            data = child.stdout.read(struct.unpack("<I", head)[0]) if len(head) == 4 else b""
        finally:
            timer.cancel()
        try:
            return json.loads(data)
        except ValueError:
            self._close()
            raise ToolError("OCR_FAILED", "文字辨識程式沒有回應就結束了，請再試一次。", 502) from None

    def _start(self):
        if self._child is not None and self._child.poll() is None:
            return
        self._close()
        command = self._command
        if not command:
            found = find(self._root)
            if not found or not found["usable"]:
                raise ToolError("OCR_NOT_INSTALLED", ("OCR 套件需要更新" if found else "還沒安裝文字辨識（OCR）")
                                + "。請到「設定 › 模組狀態」安裝。", 409)
            command = [str(found["python"]), "-I", str(WORKER)]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._child = subprocess.Popen(
                command, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        except OSError as exc:
            raise ToolError("OCR_FAILED", f"文字辨識程式開不起來：{exc}", 502) from exc
        hello = self._receive(START_TIMEOUT)
        if "error" in hello:
            self._close()
            raise ToolError("OCR_FAILED", f"文字辨識載入失敗：{hello['error']}", 502)
        threading.Thread(target=self._close_when_idle, args=(self._child,), daemon=True,
                         name="ocr-idle").start()

    def _close(self):
        child, self._child = self._child, None
        if child is None:
            return
        for pipe in (child.stdin, child.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            child.wait(2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

    def _close_when_idle(self, child):
        while True:
            time.sleep(min(15.0, IDLE_CLOSE_SEC))
            with self._lock:
                if self._child is not child:
                    return
                if time.monotonic() - self._last_use < IDLE_CLOSE_SEC:
                    continue
                try:
                    keep = bool(self._keep())
                except Exception:  # noqa: BLE001 - cannot tell: close as before
                    keep = False
                if not keep:
                    self._close()
                    return

    def close(self):
        with self._lock:
            self._close()

    def warm(self):
        """Load the engine in the background (the video was just opened), so the
        first read does not pay for it. Quietly does nothing without OCR."""
        def run():
            try:
                with self._lock:
                    self._start()
                    self._last_use = time.monotonic()
            except Exception:  # noqa: BLE001 - the first real read reports the problem
                pass
        if self.available():
            threading.Thread(target=run, daemon=True, name="ocr-warm").start()

    # ------------------------------------------------------------------ reading
    def read(self, jpeg, region=None, layout=False):
        """{"width", "height", "lines": [{text,x,y,w,h,score,highlight?}], "text", "ms"}

        layout: also text and background colours per line, focus frames and
        switches, and small or doubtful lines read again enlarged (screen.py)."""
        head = json.dumps({"region": list(region) if region else None, "layout": bool(layout)}).encode()
        with self._lock:
            self._start()
            self._last_use = began = time.monotonic()
            try:
                self._child.stdin.write(struct.pack("<II", len(head), len(jpeg)) + head + jpeg)
                self._child.stdin.flush()
            except OSError as exc:
                self._close()
                raise ToolError("OCR_FAILED", f"文字辨識程式中斷：{exc}", 502) from exc
            out = self._receive(READ_TIMEOUT)
            self._last_use = time.monotonic()
        if "error" in out:
            raise ToolError("OCR_FAILED", f"文字辨識失敗：{out['error']}", 422)
        mark_highlights(out["lines"])
        if not layout:
            for line in out["lines"]:
                line.pop("bg", None)
        out["text"] = as_text(out["lines"])
        out["ms"] = round((self._last_use - began) * 1000)
        return out

    def wait(self, frame, text, gone=False, region=None, timeout_ms=10_000, diff=None):
        """Read until `text` is on the screen (or no longer is). `frame()` -> (meta, jpeg).

        A screen that did not change is not read again."""
        wanted = squash(text)
        if not wanted:
            raise ToolError("INVALID_REQUEST", "要等的文字不能是空白。", 400)
        diff = diff or FrameDiff()
        began = time.monotonic()
        deadline = began + min(max(0, timeout_ms), MAX_WAIT_MS) / 1000.0
        seq, out, reads = None, None, 0
        while True:
            meta, jpeg = frame()
            if out is None or (meta["seq"] != seq and diff.check(meta["seq"], jpeg, seq)["changed"]):
                if out is None:
                    diff.check(meta["seq"], jpeg)
                out, seq, reads = self.read(jpeg, region), meta["seq"], reads + 1
                hits = [n for n in out["lines"] if wanted in squash(n["text"])]
                if not hits and wanted in squash(out["text"]):
                    hits = [None]                     # spread over several pieces of a row
                if bool(hits) != bool(gone):
                    return {"found": not gone, "matched": True, "reads": reads, **meta_of(meta),
                            "lines": [n for n in hits if n],
                            "waited_ms": round((time.monotonic() - began) * 1000)}
            if time.monotonic() >= deadline:
                return {"found": bool(gone), "matched": False, "reads": reads, **meta_of(meta),
                        "text": out["text"],
                        "waited_ms": round((time.monotonic() - began) * 1000)}
            time.sleep(0.15)


def meta_of(meta):
    return {"seq": meta["seq"], "captured_utc_ms": meta["captured_utc_ms"]}
