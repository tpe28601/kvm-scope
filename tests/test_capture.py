"""M1-3：收集核心（rotation、CRC 索引、gap 標記、退避重連、磁碟滿、session 恢復）。"""

from pathlib import Path
import errno
import shutil
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core.capture import CaptureManager, _RawWriter  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402
from bios_automation.core.storage import Storage  # noqa: E402


class FakePort:
    """Hand-fed port: pops queued items; item None means 'no data this tick'."""

    def __init__(self, items, drop_after=None):
        self._items = list(items)
        self._drop_after = drop_after  # raise SerialException after N successful reads
        self._reads = 0
        self.closed = False

    def read(self, n):
        self._reads += 1
        if self._drop_after is not None and self._reads > self._drop_after:
            raise serial_SerialException("device disappeared")
        if not self._items:
            return b""
        item = self._items.pop(0)
        return item if item is not None else b""

    def close(self):
        self.closed = True


def serial_SerialException(msg):
    import serial
    return serial.SerialException(msg)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-store-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = Storage(self.root)

    def test_create_and_list(self):
        meta = self.store.create_session("dut-a", "log", "boot", {"device": "COM9"})
        self.assertEqual(meta["kind"], "log")
        rows = self.store.list_sessions("dut-a")
        self.assertEqual([r["session_id"] for r in rows], [meta["session_id"]])

    def test_bad_dut_id_and_kind(self):
        for bad in ("", "../evil", "a b", "x" * 65, "dut/../.."):
            with self.assertRaises(ToolError):
                self.store.create_session(bad, "log", "n", {})
        with self.assertRaises(ToolError):
            self.store.create_session("dut-a", "tty", "n", {})

    def test_session_path_escape_rejected(self):
        for sneaky in ("../../Windows", "2026x", "../etc"):
            with self.assertRaises(ToolError) as ctx:
                self.store.index_path(sneaky)
            self.assertEqual(ctx.exception.code, "SESSION_NOT_FOUND")

    def test_events_pagination(self):
        for i in range(5):
            self.store.append_event("dut-a", "ping", {"i": i})
        page1 = self.store.read_events("dut-a", after_index=0, limit=2)
        self.assertEqual([e["data"]["i"] for e in page1["events"]], [0, 1])
        page2 = self.store.read_events("dut-a", after_index=page1["next_index"], limit=10)
        self.assertEqual([e["data"]["i"] for e in page2["events"]], [2, 3, 4])

    def test_events_tail_returns_newest(self):
        # Regression (reviewer round 2): the overview panel used after_index=0
        # and got the OLDEST events forever instead of the latest ones.
        for i in range(6):
            self.store.append_event("dut-a", "ping", {"i": i})
        tail = self.store.read_events("dut-a", limit=3, tail=True)
        self.assertEqual([e["data"]["i"] for e in tail["events"]], [3, 4, 5])
        self.assertEqual(tail["next_index"], 6)   # resume point == end of file
        self.assertEqual(tail["total"], 6)

    def test_events_stale_cursor_clamps_after_trim(self):
        # A cursor stranded past a _trim_events() shrink must reset to the real
        # line count, not skip every future event until the file regrows.
        for i in range(4):
            self.store.append_event("dut-a", "ping", {"i": i})
        stranded = self.store.read_events("dut-a", after_index=9999)
        self.assertEqual(stranded["events"], [])
        self.assertEqual(stranded["next_index"], 4)
        self.store.append_event("dut-a", "ping", {"i": 4})
        nxt = self.store.read_events("dut-a", after_index=stranded["next_index"])
        self.assertEqual([e["data"]["i"] for e in nxt["events"]], [4])

    def test_state_update(self):
        meta = self.store.create_session("dut-a", "log", "n", {})
        upd = self.store.set_session_state(meta["session_id"], "stopped")
        self.assertEqual(upd["state"], "stopped")


class _EngineCase(unittest.TestCase):
    """Shared temp storage + capture manager and polling helpers."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-cap-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = Storage(self.root)
        self.mgr = CaptureManager(self.store)

    def _wait_state(self, session_id, states, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.mgr.status(session_id)
            if snap.get("state") in states:
                return snap
            time.sleep(0.02)
        self.fail(f"session 未在 {timeout}s 內進入 {states}，現況 {self.mgr.status(session_id)}")

    def _drain(self, session_id, expect_bytes, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.mgr.status(session_id)
            if snap.get("bytes_captured", 0) >= expect_bytes:
                return snap
            time.sleep(0.02)
        self.fail(f"未在 {timeout}s 內收到 {expect_bytes} bytes：{self.mgr.status(session_id)}")


class CaptureTests(_EngineCase):
    def test_round_trip_known_sequence_and_crc(self):
        payload = bytes(range(256)) * 20  # 5120 bytes, known content
        port = FakePort([payload[i:i + 64] for i in range(0, len(payload), 64)])
        meta = self.mgr.start("dut-a", "log", "seq", lambda: port, {"device": "FAKE"})
        sid = meta["session_id"]
        self._drain(sid, len(payload))
        self.mgr.stop(sid)
        got = b"".join(p.read_bytes() for p in self.store.raw_files(sid))
        self.assertEqual(got, payload)
        result = self.store.verify_session(sid)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["bytes"], len(payload))

    def test_rotation_creates_multiple_files(self):
        payload = b"x" * 1000
        port = FakePort([payload[i:i + 100] for i in range(0, 1000, 100)])
        meta = self.mgr.start("dut-a", "log", "rot", lambda: port, {"device": "FAKE"},
                              {"rotation_bytes": 250})
        sid = meta["session_id"]
        self._drain(sid, 1000)
        self.mgr.stop(sid)
        files = self.store.raw_files(sid)
        self.assertEqual(len(files), 4)  # ceil(1000/250)
        for f in files[:-1]:
            self.assertLessEqual(f.stat().st_size, 250)
        self.assertTrue(self.store.verify_session(sid)["ok"])

    def test_gap_marker_and_reconnect(self):
        seq = {"n": 0}

        def factory():
            seq["n"] += 1
            if seq["n"] == 1:
                return FakePort([b"AAAA"], drop_after=1)  # reads AAAA then drops
            return FakePort([b"BBBB"])

        meta = self.mgr.start("dut-a", "log", "gap", factory, {"device": "FAKE"},
                              {"backoff_max": 0.05})
        sid = meta["session_id"]
        self._drain(sid, 8)
        self.mgr.stop(sid)
        snap = self.mgr.status(sid)
        self.assertGreaterEqual(snap["gaps"], 1)
        got = b"".join(p.read_bytes() for p in self.store.raw_files(sid))
        self.assertEqual(got, b"AAAABBBB")
        index = self.store.index_path(sid).read_text(encoding="utf-8")
        self.assertIn('"gap": true', index)
        self.assertIn('"resume": true', index)
        # gap 不應破壞已收資料的 CRC 完整性
        self.assertTrue(self.store.verify_session(sid)["ok"])


class ResilienceTests(_EngineCase):
    def test_stop_during_port_open_lands_stopped(self):
        # Regression: request_stop() while the thread was still opening the port
        # got overwritten by _set("running"), stranding session meta as "active"
        # forever (zombie run holding the DUT and the physical port).
        def slow_factory():
            time.sleep(0.4)
            return FakePort([b"data"])

        meta = self.mgr.start("dut-a", "log", "race", slow_factory, {"device": "FAKE"})
        sid = meta["session_id"]
        time.sleep(0.05)  # thread is inside slow_factory here
        self.mgr.stop(sid, timeout=5.0)
        self.assertEqual(self.store.session_meta(sid)["state"], "stopped")
        self.assertIsNone(self.mgr.find_active("dut-a", "log"))
        kinds = [e["type"] for e in self.store.read_events("dut-a")["events"]]
        self.assertIn("capture.stopped", kinds)

    def test_stop_after_error_does_not_regress_to_stopping(self):
        # Regression (reviewer severe): request_stop() unconditionally wrote
        # "stopping"; racing a run that had just failed (or already exited)
        # stranded the session forever -- CAPTURE_ACTIVE 409 on the channel and
        # a ghost entry in active_port_devices().
        class DeadPort(FakePort):
            def read(self, n):
                raise OSError("device vanished")

        meta = self.mgr.start("dut-a", "log", "err", lambda: DeadPort([]), {"device": "FAKE"},
                              {"max_reconnects": 1, "backoff_max": 0.01})
        sid = meta["session_id"]
        self._wait_state(sid, ("error",), timeout=5)
        snap = self.mgr.stop(sid)  # stop on a finished errored run
        self.assertEqual(snap["state"], "error")
        run = self.mgr._runs[sid]
        run.request_stop()  # the raw race: must not overwrite the terminal state
        self.assertEqual(run.snapshot()["state"], "error")
        # Channel is immediately reusable again (no CAPTURE_ACTIVE).
        port = FakePort([b"zz"])
        meta2 = self.mgr.start("dut-a", "log", "again", lambda: port, {"device": "FAKE"})
        self.assertNotEqual(meta2["session_id"], sid)

    def test_disk_full_stops_with_marker(self):
        def boom(self_writer, data, ts):
            raise OSError(errno.ENOSPC, "No space left on device")

        original = _RawWriter.append
        _RawWriter.append = boom
        try:
            port = FakePort([b"data"] * 50)
            meta = self.mgr.start("dut-a", "log", "full", lambda: port, {"device": "FAKE"})
            sid = meta["session_id"]
            snap = self._wait_state(sid, {"error"}, timeout=3.0)
            self.assertEqual(snap["error_code"], "DISK_FULL")
        finally:
            _RawWriter.append = original
        self.assertEqual(self.store.session_meta(meta["session_id"])["state"], "error")
        events = self.store.read_events("dut-a", 0, 100)["events"]
        self.assertIn("capture.error", [e["type"] for e in events])

    def test_reconnect_gives_up(self):
        def factory():
            raise ToolError("PORT_NOT_FOUND", "gone")

        meta = self.mgr.start("dut-a", "log", "gone", factory, {"device": "FAKE"},
                              {"max_reconnects": 2, "backoff_max": 0.02})
        sid = meta["session_id"]
        snap = self._wait_state(sid, {"error"}, timeout=3.0)
        self.assertEqual(snap["error_code"], "RECONNECT_GAVE_UP")

    def test_duplicate_capture_rejected(self):
        port = FakePort([None] * 1000)
        meta = self.mgr.start("dut-a", "log", "a", lambda: port, {"device": "FAKE"})
        with self.assertRaises(ToolError) as ctx:
            self.mgr.start("dut-a", "log", "b", lambda: FakePort([]), {"device": "FAKE"})
        self.assertEqual(ctx.exception.code, "CAPTURE_ACTIVE")
        # 不同 kind 不應被擋
        meta2 = self.mgr.start("dut-a", "console", "c", lambda: FakePort([]), {"device": "FAKE2"})
        self.assertNotEqual(meta2["session_id"], meta["session_id"])
        self.mgr.stop(meta["session_id"])
        self.mgr.stop(meta2["session_id"])

    def test_recover_interrupted(self):
        meta = self.store.create_session("dut-a", "log", "orphan", {})
        recovered = self.mgr.recover_interrupted()
        self.assertIn(meta["session_id"], recovered)
        self.assertEqual(self.store.session_meta(meta["session_id"])["state"], "interrupted")
        events = self.store.read_events("dut-a", 0, 100)["events"]
        self.assertIn("capture.interrupted", [e["type"] for e in events])


if __name__ == "__main__":
    unittest.main()
