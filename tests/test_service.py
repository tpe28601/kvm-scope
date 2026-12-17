"""M1-6：Core Service 行為（capture 串接、Console TX 授權與路由、非同步 wait task）。"""

from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core import uart  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402
from bios_automation.core.service import Service  # noqa: E402

FAKE = [{"device": "COM10", "key": "vid:0403-pid:6001-sn:L1"},
        {"device": "COM11", "key": "vid:1a86-pid:7523-sn:C1"}]


class PipePort:
    """Test transport: feed() injects RX bytes; write() records TX bytes."""

    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.writes = []
        self.closed = False

    def feed(self, b):
        with self._lock:
            self._buf += b

    def read(self, n):
        with self._lock:
            out = bytes(self._buf[:n])
            del self._buf[:n]
        return out

    def write(self, b):
        self.writes.append(bytes(b))
        return len(b)

    def close(self):
        self.closed = True


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-svc-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        global FAKE_PORTS
        FAKE_PORTS = [dict(r) for r in FAKE]
        # Pre-create one transport per fake device so tests can feed RX bytes
        # regardless of when the capture reader thread opens the port.
        self.ports: dict[str, PipePort] = {r["device"]: PipePort() for r in FAKE_PORTS}

        def fake_list(owned=()):
            return [dict(r, open_by_us=r["device"] in set(owned)) for r in FAKE_PORTS]

        def fake_resolve(key, ports=None):
            return next((r["device"] for r in FAKE_PORTS if r["key"] == key), None)

        def fake_open(cfg):
            return self.ports.setdefault(cfg.device, PipePort())

        self._patch = (uart.list_ports_info, uart.resolve_device, uart.open_port)
        uart.list_ports_info = fake_list
        uart.resolve_device = fake_resolve
        uart.open_port = fake_open
        self.addCleanup(self._unpatch)
        self.svc = Service(self.root)
        self.svc.recover()
        # Stop capture threads before the temp dir is removed (cleanup runs LIFO).
        self.addCleanup(self._stop_all)

    def _stop_all(self):
        for snap in self.svc.capture.list_active():
            try:
                self.svc.capture.stop(snap["session_id"], timeout=2.0)
            except Exception:
                pass

    def _unpatch(self):
        uart.list_ports_info, uart.resolve_device, uart.open_port = self._patch

    def _wait_task(self, task_id, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.svc.get_task(task_id)
            if snap["state"] != "running":
                return snap
            time.sleep(0.02)
        self.fail(f"task 未在 {timeout}s 內結束：{self.svc.get_task(task_id)}")

    def _wait_running(self, session_id, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.svc.capture_status(session_id).get("state") == "running":
                return
            time.sleep(0.02)
        self.fail(f"session 未在 {timeout}s 內進入 running：{self.svc.capture_status(session_id)}")


class CaptureThroughService(ServiceCase):
    def test_log_capture_and_tail(self):
        self.svc.register_dut("dut-a", "A", "log_only",
                              {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        meta = self.svc.start_capture("dut-a", "log")
        self.ports["COM10"].feed(b"hello boot\nsecond line\n")
        for _ in range(100):
            if self.svc.capture_status(meta["session_id"])["bytes_captured"] >= 22:
                break
            time.sleep(0.02)
        out = self.svc.tail(meta["session_id"], max_bytes=200)
        self.assertIn("hello boot", out["text"])
        self.svc.stop_capture(meta["session_id"])

    def test_console_send_denied_without_permission(self):
        self.svc.register_dut("dut-a", "A", "separate_uart",
                              {"log": {"key": "vid:0403-pid:6001-sn:L1"},
                               "console": {"key": "vid:1a86-pid:7523-sn:C1"}})
        self.svc.start_capture("dut-a", "log")
        self.svc.start_capture("dut-a", "console")
        with self.assertRaises(ToolError) as ctx:
            self.svc.console_send("dut-a", text="version\n")
        self.assertEqual(ctx.exception.code, "PERMISSION_DENIED")  # default readonly

    def test_console_send_routes_to_console_wire(self):
        self.svc.register_dut("dut-a", "A", "separate_uart",
                              {"log": {"key": "vid:0403-pid:6001-sn:L1"},
                               "console": {"key": "vid:1a86-pid:7523-sn:C1"}})
        self.svc.start_capture("dut-a", "log")
        con = self.svc.start_capture("dut-a", "console")
        self._wait_running(con["session_id"])
        self.svc.set_permission("dut-a", "console_hid")
        res = self.svc.console_send("dut-a", text="help", newline=True)
        self.assertEqual(res["bytes_sent"], 5)
        self.assertEqual(self.ports["COM11"].writes, [b"help\n"])   # console wire
        self.assertEqual(self.ports["COM10"].writes, [])            # log wire untouched
        events = self.svc.events("dut-a")["events"]
        self.assertTrue(any(e["type"] == "console.tx" for e in events))

    def test_console_send_requires_running_session(self):
        self.svc.register_dut("dut-a", "A", "separate_uart",
                              {"log": {"key": "vid:0403-pid:6001-sn:L1"},
                               "console": {"key": "vid:1a86-pid:7523-sn:C1"}})
        self.svc.set_permission("dut-a", "console_hid")
        with self.assertRaises(ToolError) as ctx:
            self.svc.console_send("dut-a", text="x")
        self.assertEqual(ctx.exception.code, "CONSOLE_NOT_CONNECTED")

    def test_console_send_on_kvm_only_points_at_hid(self):
        # No wire at all, so the error must not ask for a capture session.
        self.svc.register_dut("dut-k", "K", "kvm_only", {})
        self.svc.set_permission("dut-k", "console_hid")
        with self.assertRaises(ToolError) as ctx:
            self.svc.console_send("dut-k", text="x")
        self.assertEqual(ctx.exception.code, "TOPOLOGY_NO_CONSOLE")
        self.assertIn("hid_key", ctx.exception.message)

    def test_hid_injection_works_without_any_serial_port(self):
        # The reason kvm_only exists: picture plus keyboard/mouse, no log wire.
        self.svc.register_dut("dut-k", "K", "kvm_only", {})
        self.svc.set_permission("dut-k", "console_hid")
        out = self.svc.kvm.key("dut-k", "F2")
        self.assertEqual(out["keys"], ["F2"])
        pos = self.svc.kvm.mouse("dut-k", x=1000, y=2000, action="click")
        self.assertEqual((pos["x"], pos["y"]), (1000, 2000))
        events = self.svc.events("dut-k")["events"]
        self.assertIn("hid.key", [e["type"] for e in events])
        self.assertIn("hid.mouse", [e["type"] for e in events])

    def test_shared_uart_console_shares_log_wire(self):
        self.svc.register_dut("dut-a", "A", "shared_uart",
                              {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        log = self.svc.start_capture("dut-a", "log")
        self._wait_running(log["session_id"])
        self.svc.set_permission("dut-a", "console_hid")
        target = self.svc.console_target("dut-a")
        self.assertEqual(target["channel_kind"], "log")  # shared → log session owns wire
        self.svc.console_send("dut-a", text="p")
        self.assertEqual(self.ports["COM10"].writes, [b"p"])


class WaitTaskTests(ServiceCase):
    def test_wait_finds_after_data_arrives(self):
        self.svc.register_dut("dut-a", "A", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        meta = self.svc.start_capture("dut-a", "log")
        task = self.svc.wait_for(meta["session_id"], r"READY_TO_BOOT", timeout_ms=4000)
        time.sleep(0.1)
        self.ports["COM10"].feed(b"phase1\nREADY_TO_BOOT\n")
        snap = self._wait_task(task["task_id"])
        self.assertEqual(snap["state"], "done")
        self.assertTrue(snap["result"]["found"])
        self.assertIn("READY_TO_BOOT", snap["result"]["match"]["text"])
        self.svc.stop_capture(meta["session_id"])

    def test_wait_times_out(self):
        self.svc.register_dut("dut-a", "A", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        meta = self.svc.start_capture("dut-a", "log")
        task = self.svc.wait_for(meta["session_id"], r"NEVER", timeout_ms=300)
        snap = self._wait_task(task["task_id"])
        self.assertEqual(snap["state"], "done")
        self.assertFalse(snap["result"]["found"])
        self.assertTrue(snap["result"]["timed_out"])
        self.svc.stop_capture(meta["session_id"])

    def test_wait_cancel(self):
        self.svc.register_dut("dut-a", "A", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        meta = self.svc.start_capture("dut-a", "log")
        task = self.svc.wait_for(meta["session_id"], r"NEVER", timeout_ms=5000)
        self.svc.cancel_task(task["task_id"])
        snap = self._wait_task(task["task_id"])
        self.assertEqual(snap["state"], "cancelled")
        self.svc.stop_capture(meta["session_id"])


class ServiceStatusTests(ServiceCase):
    def test_status_and_ports(self):
        st = self.svc.service_status()
        self.assertEqual(st["state"], "ok")
        ports = self.svc.list_ports()
        self.assertEqual({p["device"] for p in ports}, {"COM10", "COM11"})

    def test_console_send_rejects_oversize(self):
        self.svc.register_dut("dut-a", "A", "shared_uart", {"log": {"key": "vid:0403-pid:6001-sn:L1"}})
        log = self.svc.start_capture("dut-a", "log")
        self._wait_running(log["session_id"])
        self.svc.set_permission("dut-a", "console_hid")
        with self.assertRaises(ToolError) as ctx:
            self.svc.console_send("dut-a", text="x" * 5000)
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")


class MemDiagAlertActionTests(ServiceCase):
    """Review section 4: the action layer auto-stops a capture only when the
    commit alert is ACTIVE (still growing), never for a high-but-flat retention."""

    class Recorder:
        def __init__(self):
            self.closed = 0

        def status(self):
            return {"state": "running"}

        def close(self, reason=None):
            self.closed += 1
            self.reason = reason
            return {"state": "closed"}

    def _wait(self, pred, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def test_stale_alert_does_not_stop_capture(self):
        rec = MemDiagAlertActionTests.Recorder()
        self.svc.video = rec
        self.svc._memdiag_alert_action({"reason": "commit 20 GB", "active": False})
        time.sleep(0.2)
        self.assertEqual(rec.closed, 0)

    def test_active_alert_stops_capture(self):
        rec = MemDiagAlertActionTests.Recorder()
        self.svc.video = rec
        self.svc._memdiag_alert_action({"reason": "commit grew", "active": True})
        self.assertTrue(self._wait(lambda: rec.closed == 1))
        self.assertIn("commit grew", rec.reason)  # UI shows why it stopped

    def test_uart_start_and_wait_not_blocked_by_memdiag_alert(self):
        # 2026-12-12: leaked video commit never returns, so a guard on UART
        # would lock the core feature until restart.
        self.svc.memdiag._alert = {"reason": "commit grew", "active": False,
                                   "since_ms": 0, "kind": "growth"}
        try:
            self.svc.start_capture("no-such-dut")
        except ToolError as exc:
            self.assertNotEqual(exc.code, "MEM_GUARD")
        try:
            self.svc.wait_for("no-such-session", "x", timeout_ms=100)
        except ToolError as exc:
            self.assertNotEqual(exc.code, "MEM_GUARD")


if __name__ == "__main__":
    unittest.main()
