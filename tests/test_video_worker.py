"""V2 影像子程序（video_worker）的管線協定測試：用假的子程序指令，不碰擷取卡。"""

import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bios_automation.core import mf, video_worker  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402

PRELUDE = r"""
import json, struct, sys, threading, os, time
out = sys.stdout.buffer
def send(k, b):
    out.write(struct.pack('<cI', k, len(b))); out.write(b); out.flush()
def life():
    while sys.stdin.buffer.read(4096): pass
    os._exit(0)
threading.Thread(target=life, daemon=True).start()
"""

FMT = {"index": 54, "fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 60}


def fake(body):
    return [sys.executable, "-c", PRELUDE + body]


class WorkerProtocolTests(unittest.TestCase):
    def test_open_read_close(self):
        hello = json.dumps({"format": FMT, "formats": [FMT]})
        cmd = fake(f"send(b'H', {hello!r}.encode())\n"
                   "for i in range(3): send(b'F', b'jpeg%d' % i)\n"
                   "time.sleep(60)\n")
        stream = video_worker.open_capture(1, command=cmd, timeout=10)
        self.assertEqual(stream.format, FMT)
        self.assertEqual(stream.formats, [FMT])
        self.assertEqual([stream.read() for _ in range(3)], [b"jpeg0", b"jpeg1", b"jpeg2"])
        t0 = time.monotonic()
        stream.close()  # stdin EOF -> child exits by itself
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNotNone(stream.returncode())
        with self.assertRaises(mf.MfError):
            stream.read()

    def test_error_message_becomes_tool_error(self):
        err = json.dumps({"code": "VIDEO_FORMAT_UNAVAILABLE", "message": "沒有 YUY2", "http": 409})
        with self.assertRaises(ToolError) as ctx:
            video_worker.open_capture(1, command=fake(f"send(b'E', {err!r}.encode())\n"), timeout=10)
        self.assertEqual(ctx.exception.code, "VIDEO_FORMAT_UNAVAILABLE")
        self.assertEqual(ctx.exception.http, 409)

    def test_generic_error_is_mf_error(self):
        err = json.dumps({"code": "VIDEO_WORKER_ERROR", "message": "ReadSample 失敗", "http": 500})
        hello = json.dumps({"format": FMT, "formats": [FMT]})
        cmd = fake(f"send(b'H', {hello!r}.encode())\nsend(b'E', {err!r}.encode())\n")
        stream = video_worker.open_capture(1, command=cmd, timeout=10)
        with self.assertRaises(mf.MfError) as ctx:
            stream.read()
        self.assertIn("ReadSample", str(ctx.exception))
        stream.close()

    def test_child_dies_before_hello(self):
        cmd = fake("sys.stderr.write('boom\\n'); sys.stderr.flush(); os._exit(3)\n")
        with self.assertRaises(mf.MfError) as ctx:
            video_worker.open_capture(1, command=cmd, timeout=10)
        self.assertIn("exit", str(ctx.exception))

    def test_hung_child_is_killed_on_open_timeout(self):
        t0 = time.monotonic()
        with self.assertRaises(mf.MfError):
            video_worker.open_capture(1, command=fake("time.sleep(60)\n"), timeout=1)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_crash_mid_stream_reports_exit(self):
        hello = json.dumps({"format": FMT, "formats": [FMT]})
        cmd = fake(f"send(b'H', {hello!r}.encode())\nsend(b'F', b'x')\nos._exit(7)\n")
        stream = video_worker.open_capture(1, command=cmd, timeout=10)
        self.assertEqual(stream.read(), b"x")
        with self.assertRaises(mf.MfError) as ctx:
            stream.read()
        self.assertIn("exit 7", str(ctx.exception))
        stream.close()

    def test_oversized_message_rejected(self):
        cmd = fake("out.write(struct.pack('<cI', b'H', 200*1024*1024)); out.flush(); time.sleep(60)\n")
        with self.assertRaises(mf.MfError):
            video_worker.open_capture(1, command=cmd, timeout=10)

    def test_list_formats(self):
        cmd = fake(f"send(b'L', {json.dumps([FMT])!r}.encode())\n")
        self.assertEqual(video_worker.list_native_formats(1, command=cmd, timeout=10), [FMT])

    def test_real_worker_module_starts(self):
        """The real `python -m ...video_worker` entry point runs and answers
        (on Linux Media Foundation is unavailable -> a clean E message)."""
        if sys.platform == "win32":
            self.skipTest("would touch a real capture device")
        with self.assertRaises((mf.MfError, ToolError)) as ctx:
            video_worker.list_native_formats(0, timeout=30)
        self.assertNotIn("exit", str(ctx.exception)[:20])


if __name__ == "__main__":
    unittest.main()
