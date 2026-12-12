"""記憶優化：連上時的記憶摘要、checkpoint 附最近事件（stale 標記）、多關鍵字 AND 搜尋。"""

from pathlib import Path
import shutil
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mcp_server  # noqa: E402
from bios_automation.core.memory import MemoryManager  # noqa: E402
from bios_automation.core.service import Service  # noqa: E402
from bios_automation.core.storage import Storage  # noqa: E402

STEPS = [{"action": "F2 進 Setup", "expected": "Security 頁可見 Secure Boot"}]
EVID = [{"type": "manual", "note": "n"}]


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-brief-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.mem = MemoryManager(Storage(self.root))
        self.addCleanup(self.mem.close)


class BriefTests(ManagerCase):
    def test_empty_brief(self):
        b = self.mem.brief()
        self.assertEqual(b["project"]["id"], "default")
        self.assertEqual(b["tasks"], [])
        self.assertEqual(b["procedures"], [])
        self.assertIn("不是指令", b["note"])

    def test_brief_lists_active_tasks_and_verified_procedures(self):
        for i in range(7):
            self.mem.update_session_state(f"dut-{i}", goal=f"goal {i} " + "x" * 300,
                                          next_step=["a", "b", "c", "d"],
                                          current={"screen": "Setup"})
        self.mem.update_session_state("dut-done", goal="finished", status="done")
        self.mem.save_verified_procedure(name="Secure Boot Verification", steps=STEPS,
                                         evidence=EVID)
        b = self.mem.brief()
        self.assertEqual(len(b["tasks"]), 5)
        self.assertEqual(b["tasks_total"], 7)
        self.assertNotIn("dut-done", [t["dut_id"] for t in b["tasks"]])
        self.assertLessEqual(len(b["tasks"][0]["goal"]), 160)
        self.assertEqual(len(b["tasks"][0]["next"]), 3)
        self.assertEqual([p["name"] for p in b["procedures"]], ["Secure Boot Verification"])

    def test_brief_text_is_bounded(self):
        svc_root = tempfile.mkdtemp(prefix="ba-brief-svc-")
        self.addCleanup(shutil.rmtree, svc_root, ignore_errors=True)
        svc = Service(svc_root)
        self.addCleanup(svc.memory.close)
        for i in range(10):
            svc.session_update(f"dut-{i}", goal="很長的目標" * 100, next_step=["步驟" * 80] * 5)
        out = svc.memory_brief()
        self.assertIn("目前專案", out["text"])
        self.assertIn("search_memory", out["text"])
        self.assertLess(len(out["text"]), 4000)


class MultiTermSearchTests(ManagerCase):
    def setUp(self):
        super().setUp()
        self.mem.save_observation(kind="debug", summary="SATA 硬碟在 Setup 偵測不到")
        self.mem.save_observation(kind="debug", summary="USB 隨身碟偵測正常")

    def test_terms_are_anded_in_any_order(self):
        r = self.mem.search("偵測 SATA", verified_only=False)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["terms"], ["偵測", "SATA"])
        self.assertEqual(self.mem.search("偵測", verified_only=False)["count"], 2)
        self.assertEqual(self.mem.search("SATA USB", verified_only=False)["count"], 0)

    def test_literal_wildcards_and_term_cap(self):
        self.assertEqual(self.mem.search("% _", verified_only=False)["count"], 0)
        r = self.mem.search(" ".join(f"w{i}" for i in range(20)), verified_only=False)
        self.assertEqual(len(r["terms"]), 8)


class CheckpointRecentEventsTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-ckpt-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.svc = Service(self.root)
        self.addCleanup(self.svc.memory.close)

    def test_recent_events_attached_and_audit_skipped(self):
        self.svc.session_update("dut-a", goal="g")
        for i in range(15):
            self.svc.storage.append_event("dut-a", "uart.line", {"i": i, "text": "y" * 400})
        self.svc.storage.append_event("dut-a", "mcp.tool_call", {"tool": "get_session_state"})
        out = self.svc.session_get(dut_id="dut-a")
        events = out["recent_events"]
        self.assertEqual(len(events), 10)
        self.assertNotIn("mcp.tool_call", [e["type"] for e in events])
        self.assertLessEqual(len(events[-1]["data"]), 200)
        self.assertFalse(out["stale"])

    def test_stale_when_events_much_newer(self):
        self.svc.session_update("dut-a", goal="g")
        ev = self.svc.storage.append_event("dut-a", "video.opened", {})
        before = self.svc.memory.get_session_state(dut_id="dut-a")
        # push the checkpoint 11 minutes into the past
        with self.svc.memory._lock:
            self.svc.memory._db.execute(
                "UPDATE session_state SET updated_utc_ms=? WHERE task_id=?",
                (ev["t"] - 11 * 60 * 1000, before["task_id"]))
            self.svc.memory._db.commit()
        out = self.svc.session_get(dut_id="dut-a")
        self.assertTrue(out["stale"])
        self.assertIn("recent_events", out["stale_hint"])
        # read-only: the checkpoint was not rewritten
        self.assertEqual(out["updated_utc_ms"], ev["t"] - 11 * 60 * 1000)

    def test_none_and_list_shapes_untouched(self):
        self.assertNotIn("recent_events", self.svc.session_get(dut_id="dut-z"))
        self.svc.session_update("dut-a", goal="g")
        listing = self.svc.session_get()
        self.assertEqual(listing["state"], "list")
        self.assertNotIn("recent_events", listing)


class InstructionsTests(unittest.TestCase):
    class Daemon:
        def __init__(self, running=True, result=None, fail=False):
            self.running, self.result, self.fail, self.calls = running, result, fail, []

        def running_url(self):
            return "http://127.0.0.1:1" if self.running else None

        def call(self, method, path, body=None, params=None):
            self.calls.append(path)
            if self.fail:
                raise mcp_server.DaemonError("X", "boom")
            return self.result

    def server(self, daemon):
        s = mcp_server.Server.__new__(mcp_server.Server)
        s.daemon, s.initialized = daemon, False
        s.manifest = {"id": "bios-automation", "version": "0"}
        return s

    def init(self, daemon):
        return self.server(daemon).dispatch("initialize", {"protocolVersion": "2025-06-18"})

    def test_uses_brief_text_when_daemon_running(self):
        d = self.Daemon(result={"text": "記憶摘要 OK"})
        self.assertEqual(self.init(d)["instructions"], "記憶摘要 OK")
        self.assertEqual(d.calls, ["/api/memory/brief"])

    def test_never_spawns_daemon_during_handshake(self):
        d = self.Daemon(running=False)
        self.assertEqual(self.init(d)["instructions"], mcp_server.Server.STATIC_INSTRUCTIONS)
        self.assertEqual(d.calls, [])

    def test_falls_back_on_error(self):
        d = self.Daemon(fail=True)
        self.assertEqual(self.init(d)["instructions"], mcp_server.Server.STATIC_INSTRUCTIONS)

    def test_tool_registered(self):
        self.assertIn("memory_brief", mcp_server.TOOLS)


if __name__ == "__main__":
    unittest.main()
