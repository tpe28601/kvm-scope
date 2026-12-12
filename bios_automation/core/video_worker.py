"""Video capture subprocess (V2, plan 2026-12-12 section 2.2).

All Media Foundation work for streaming and format listing runs in a child
process; the daemon only reads JPEG frames from a pipe. Closing, changing
format or a memory alert simply ends the child, and the operating system
takes back every byte it held. No COM object, driver buffer or wedged
ReadSample can outlive the child or leak into the daemon (which also runs
UART capture).

Wire format, child -> parent on stdout: 1 byte type + uint32 LE length +
payload.
  H  JSON {"format": {...}, "formats": [...]}  capture opened
  F  JPEG (or raw) frame bytes                  one sample
  L  JSON [formats...]                          answer of the "formats" mode
  E  JSON {"code", "message", "http"}           fatal error, child exits
  S  JSON {"encode_ms", "encoded", ...}         about once a second (V3 encoding)
Parent -> child: stdin is only a lifeline. EOF (the daemon closed it, or the
daemon died) makes the child exit at once with os._exit.

Run as:  python -m bios_automation.core.video_worker capture '<json spec>'
         python -m bios_automation.core.video_worker formats '<json spec>'
         python -m bios_automation.core.video_worker encode_test '<json spec>'

V3 high-quality mode: spec fourcc "NV12" -> the card sends uncompressed
frames and core.wic encodes each one to JPEG (default quality 92) here, so
the daemon and the browser still only ever see JPEG.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import mf
from .errors import ToolError

HEADER = struct.Struct("<cI")
MAX_MESSAGE_BYTES = 64 * 1024 * 1024
# After stdin is closed the child normally exits within milliseconds; past
# this the parent kills it (a driver call that never returns cannot hold us).
EXIT_WAIT_SEC = 1.0
# The worker must answer "opened" (H/E) within this; activating a UVC device
# usually takes < 1 s.
OPEN_TIMEOUT_SEC = 15.0
STDERR_TAIL_BYTES = 4096
PACKAGE_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- child side

def _send(out, kind, payload):
    out.write(HEADER.pack(kind, len(payload)))
    out.write(payload)
    out.flush()


def _send_json(out, kind, obj):
    _send(out, kind, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _lifeline():
    """Exit the moment the parent closes stdin or dies."""
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except Exception:  # noqa: BLE001
        pass
    os._exit(0)


def _error_payload(exc):
    if isinstance(exc, ToolError):
        return {"code": exc.code, "message": exc.message, "http": exc.http}
    return {"code": "VIDEO_WORKER_ERROR", "message": str(exc), "http": 500}


def worker_main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out = sys.stdout.buffer
    mode = argv[0] if argv else ""
    spec = json.loads(argv[1]) if len(argv) > 1 else {}
    threading.Thread(target=_lifeline, daemon=True, name="lifeline").start()
    try:
        if mode == "formats":
            _send_json(out, b"L", mf.list_native_formats(int(spec["index"])))
            return 0
        if mode == "encode_test":
            from . import wic
            mf.ensure_thread_com()  # WIC is COM; capture mode gets this from open_capture
            _send_json(out, b"L", wic.encode_test(int(spec.get("width", 1920)),
                                                  int(spec.get("height", 1080)),
                                                  int(spec.get("quality") or wic.DEFAULT_QUALITY),
                                                  int(spec.get("frames", 20))))
            return 0
        if mode != "capture":
            raise ToolError("VIDEO_WORKER_ERROR", f"未知的模式：{mode!r}", 500)
        from .video import pick_format  # local: video imports this module

        def _picker(native):
            return pick_format(native, fourcc=spec.get("fourcc", "MJPG"),
                               width=spec.get("width", 0), height=spec.get("height", 0),
                               fps=spec.get("fps", 0))
        stream = mf.open_capture(int(spec["index"]), picker=_picker)
        fmt = dict(stream.format)
        encoder = None
        if fmt["fourcc"] in ENCODE_FOURCCS:
            from . import wic
            encoder = wic.JpegEncoder(fmt["width"], fmt["height"],
                                      spec.get("quality") or wic.DEFAULT_QUALITY)
            fmt.update({"jpeg": True, "quality": encoder.quality, "encoder": "wic"})
        _send_json(out, b"H", {"format": fmt, "formats": stream.formats})
        if encoder is None:
            while True:
                data = stream.read()
                if data:
                    _send(out, b"F", data)
        _encode_loop(out, stream, encoder)
    except (BrokenPipeError, OSError) as exc:
        if isinstance(exc, BrokenPipeError):
            return 0  # parent went away
        _report(out, exc)
        return 1
    except Exception as exc:  # noqa: BLE001 - every failure goes back as E
        _report(out, exc)
        return 1


ENCODE_FOURCCS = ("NV12",)


def _encode_loop(out, stream, encoder):
    """NV12 -> JPEG per frame; a stats message about once a second."""
    window = []
    last = time.monotonic()
    while True:
        data = stream.read()
        if not data:
            continue
        jpeg = encoder.encode_nv12(data)
        _send(out, b"F", jpeg)
        window.append(encoder.last_ms)
        now = time.monotonic()
        if now - last >= 1.0:
            window.sort()
            _send_json(out, b"S", {"encoder": "wic", "quality": encoder.quality,
                                   "encoded": encoder.frames,
                                   "encode_ms": round(window[len(window) // 2], 2),
                                   "encode_ms_max": round(window[-1], 2),
                                   "jpeg_bytes": len(jpeg)})
            window = []
            last = now


def _report(out, exc):
    try:
        _send_json(out, b"E", _error_payload(exc))
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- parent side

def _command(mode, spec):
    return [sys.executable, "-m", "bios_automation.core.video_worker", mode,
            json.dumps(spec, ensure_ascii=False)]


def _spawn(mode, spec, command=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PACKAGE_ROOT) + (os.pathsep + env["PYTHONPATH"]
                                             if env.get("PYTHONPATH") else "")
    env["PYTHONUNBUFFERED"] = "1"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.Popen(command or _command(mode, spec), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=str(PACKAGE_ROOT), env=env, creationflags=flags)


class _StderrTail:
    def __init__(self, pipe):
        self._buf = b""
        self._lock = threading.Lock()
        threading.Thread(target=self._drain, args=(pipe,), daemon=True,
                         name="video-worker-stderr").start()

    def _drain(self, pipe):
        try:
            for chunk in iter(lambda: pipe.read(1024), b""):
                with self._lock:
                    self._buf = (self._buf + chunk)[-STDERR_TAIL_BYTES:]
        except Exception:  # noqa: BLE001
            pass

    def text(self):
        with self._lock:
            return self._buf.decode("utf-8", "replace").strip()


def _read_exact(pipe, n):
    chunks, need = [], n
    while need:
        chunk = pipe.read(need)
        if not chunk:
            return None
        chunks.append(chunk)
        need -= len(chunk)
    return b"".join(chunks)


def _read_message(pipe):
    head = _read_exact(pipe, HEADER.size)
    if head is None:
        return None, None
    kind, size = HEADER.unpack(head)
    if size > MAX_MESSAGE_BYTES:
        raise mf.MfError(f"影像子程序送出異常大小的資料（{size} bytes）")
    body = _read_exact(pipe, size)
    if body is None:
        return None, None
    return kind, body


def _raise_error(body):
    err = json.loads(body.decode("utf-8"))
    if err.get("code") and err.get("code") != "VIDEO_WORKER_ERROR":
        raise ToolError(err["code"], err.get("message", ""), err.get("http", 500))
    raise mf.MfError(err.get("message", "影像子程序錯誤"))


class WorkerStream:
    """Same interface as mf.CaptureStream (format, formats, read, close,
    shutdown), backed by a child process."""

    def __init__(self, proc, fmt, formats, stderr):
        self._proc = proc
        self._stderr = stderr
        self.format = dict(fmt)
        self.formats = list(formats)
        self.pid = proc.pid
        self.stats = None  # latest S message (V3 encoder timing)

    def read(self) -> bytes:
        try:
            kind, body = _read_message(self._proc.stdout)
        except (OSError, ValueError) as exc:
            raise mf.MfError(f"影像子程序管線中斷：{exc}") from exc
        if kind == b"F":
            return body
        if kind == b"E":
            _raise_error(body)
        if kind == b"S":
            try:
                self.stats = json.loads(body.decode("utf-8"))
            except ValueError:
                pass
            return b""
        if kind is None:
            raise mf.MfError(self._exit_text())
        return b""  # unknown message type: skip

    def _exit_text(self):
        rc = self._proc.poll()
        if rc is None:
            try:
                rc = self._proc.wait(EXIT_WAIT_SEC)
            except subprocess.TimeoutExpired:
                rc = "?"
        tail = self._stderr.text().splitlines()[-3:] if self._stderr else []
        return f"影像子程序已結束（exit {rc}）" + (f"：{' | '.join(tail)}" if tail else "")

    def shutdown(self):
        """Kill the child: unblocks read() at once (EOF)."""
        try:
            self._proc.kill()
        except OSError:
            pass
        return 0

    def close(self):
        proc = self._proc
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()  # lifeline -> child exits by itself
        except OSError:
            pass
        try:
            proc.wait(EXIT_WAIT_SEC)
        except subprocess.TimeoutExpired:
            self.shutdown()
            try:
                proc.wait(EXIT_WAIT_SEC)
            except subprocess.TimeoutExpired:
                pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass

    def returncode(self):
        return self._proc.poll()


def _first_message(proc, stderr, timeout):
    """Read the first message with a deadline (open/list must not hang the
    HTTP request forever on a wedged driver)."""
    box = {}

    def _reader():
        try:
            box["msg"] = _read_message(proc.stdout)
        except Exception as exc:  # noqa: BLE001
            box["exc"] = exc
    t = threading.Thread(target=_reader, daemon=True, name="video-worker-open")
    t.start()
    t.join(timeout)
    if t.is_alive():
        proc.kill()
        t.join(EXIT_WAIT_SEC)
        raise mf.MfError(f"影像子程序 {int(timeout)} 秒內沒有回應（驅動可能卡住），已結束子程序")
    if "exc" in box:
        raise box["exc"]
    return box["msg"]


def _fail_cleanup(proc):
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(EXIT_WAIT_SEC)
    except subprocess.TimeoutExpired:
        pass
    for pipe in (proc.stdin, proc.stdout):
        try:
            if pipe:
                pipe.close()
        except OSError:
            pass


def open_capture(index, fourcc="MJPG", width=0, height=0, fps=0, quality=0,
                 command=None, timeout=OPEN_TIMEOUT_SEC):
    spec = {"index": int(index), "fourcc": fourcc, "width": int(width or 0),
            "height": int(height or 0), "fps": float(fps or 0), "quality": int(quality or 0)}
    proc = _spawn("capture", spec, command)
    stderr = _StderrTail(proc.stderr)
    try:
        kind, body = _first_message(proc, stderr, timeout)
        if kind == b"H":
            hello = json.loads(body.decode("utf-8"))
            return WorkerStream(proc, hello["format"], hello.get("formats") or [], stderr)
        if kind == b"E":
            _raise_error(body)
        rc = proc.poll()
        tail = stderr.text().splitlines()[-3:]
        raise mf.MfError(f"影像子程序啟動失敗（exit {rc}）" + (f"：{' | '.join(tail)}" if tail else ""))
    except BaseException:
        _fail_cleanup(proc)
        raise


def list_native_formats(index, command=None, timeout=OPEN_TIMEOUT_SEC):
    return run_once("formats", {"index": int(index)}, command, timeout)


def encode_test(width=1920, height=1080, quality=0, frames=20, command=None, timeout=60):
    """V3 self-check in a throw-away child: does WIC planar JPEG work on this
    PC and how many ms does one frame take."""
    return run_once("encode_test", {"width": int(width), "height": int(height),
                                    "quality": int(quality or 0), "frames": int(frames)},
                    command, timeout)


def run_once(mode, spec, command=None, timeout=OPEN_TIMEOUT_SEC):
    proc = _spawn(mode, spec, command)
    stderr = _StderrTail(proc.stderr)
    try:
        kind, body = _first_message(proc, stderr, timeout)
        if kind == b"L":
            return json.loads(body.decode("utf-8"))
        if kind == b"E":
            _raise_error(body)
        raise mf.MfError(f"影像子程序 {mode} 失敗（exit {proc.poll()}）：{stderr.text()[-300:]}")
    finally:
        if proc.poll() is None:
            try:
                proc.wait(EXIT_WAIT_SEC)
            except subprocess.TimeoutExpired:
                _fail_cleanup(proc)
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(worker_main())
