"""M1-9：高吞吐浸泡（模擬驗證）。

以已知序列 bytes 灌入 fake transport（约 2 MB、带 rotation），验证：
1) index/raw CRC 完整性（verify ok）；
2) 落盘内容与预期序列逐 record 完全一致（无缺失、无重复、顺序正确）。
这是「模拟验证」栏；实机 loopback 栏需 COM10 TX-RX 短路后经 MCP/API 重跑
同样的已知序列比对。断线 gap 标记与重连由 test_capture.py 覆盖。
"""

from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core import analysis, uart  # noqa: E402
from bios_automation.core.service import Service  # noqa: E402

RECORD = 64


def make_records(start: int, count: int) -> bytes:
    out = bytearray()
    for n in range(start, start + count):
        body = f"{n:08d}".encode()
        out += body + b"x" * (RECORD - len(body) - 1) + b"\n"
    return bytes(out)


class PipePort:
    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()

    def feed(self, b):
        with self._lock:
            self._buf += b

    def pending(self):
        with self._lock:
            return len(self._buf)

    def read(self, n):
        with self._lock:
            out = bytes(self._buf[:n])
            del self._buf[:n]
        return out

    def write(self, b):
        return len(b)

    def close(self):
        pass


class SoakTest(unittest.TestCase):
    def test_soak_known_sequence_2mb(self):
        root = tempfile.mkdtemp(prefix="ba-soak-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        port = PipePort()

        def fake_list(owned=()):
            return [{"device": "COM9", "key": "vid:0403-pid:6001-sn:SOAK",
                     "open_by_us": "COM9" in set(owned)}]

        patch = (uart.list_ports_info, uart.resolve_device, uart.open_port)
        uart.list_ports_info = fake_list
        uart.resolve_device = lambda key, ports=None: "COM9"
        uart.open_port = lambda cfg: port
        self.addCleanup(self._restore, patch)

        svc = Service(root)
        svc.register_dut("dut-soak", "Soak", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:SOAK"}})
        meta = svc.start_capture("dut-soak", "log", "soak", {"rotation_bytes": 256 * 1024})
        sid = meta["session_id"]
        deadline = time.time() + 5.0
        while time.time() < deadline and svc.capture_status(sid).get("state") != "running":
            time.sleep(0.02)
        self.assertEqual(svc.capture_status(sid).get("state"), "running")

        total = 2 * 1024 * 1024 // RECORD
        chunk = 512
        seq = 0
        pushed = bytearray()
        while seq < total:
            n = min(chunk, total - seq)
            blob = make_records(seq, n)
            port.feed(blob)
            pushed += blob
            seq += n
            # backpressure: don't let the fake wire buffer grow beyond 512 KB
            while port.pending() > 512 * 1024:
                time.sleep(0.005)

        # Wait until the capture thread drained everything (or 30 s safety net).
        expected_bytes = len(pushed)
        deadline = time.time() + 30.0
        while time.time() < deadline:
            if svc.capture_status(sid)["bytes_captured"] >= expected_bytes:
                break
            time.sleep(0.05)
        svc.stop_capture(sid)
        snap = svc.capture_status(sid)
        self.assertEqual(snap["bytes_captured"], expected_bytes,
                         "captured byte count != fed byte count")
        self.assertEqual(snap["gaps"], 0)

        verify = svc.verify(sid)
        self.assertTrue(verify["ok"], verify["problems"][:5])
        self.assertGreater(snap["raw_files"], 1)  # rotation actually happened

        log = analysis.SessionLog(svc.storage, sid)
        try:
            data = log.read_bytes(0, log.total)
        finally:
            log.close()
        self.assertEqual(data, bytes(pushed), "captured stream differs from known sequence")

    def _restore(self, patch):
        uart.list_ports_info, uart.resolve_device, uart.open_port = patch


if __name__ == "__main__":
    unittest.main()
