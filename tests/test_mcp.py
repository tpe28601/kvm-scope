"""M1-7：MCP stdio server 端到端（握手、daemon 自動拉起、錯誤映射、非同步 wait）。

MCP server 以子程序執行，daemon 會被自動拉起並共用同一資料夾；測試結束前
用 /api/shutdown 收掉 daemon，避免殘留程序。全程不碰實體 COM 埠。
"""

from pathlib import Path
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from kvm_scope.core.capture import _RawWriter  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402


def http_json(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"X-Toolbox-Request": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


class McpSession:
    """Line-delimited JSON-RPC conversation with the MCP server subprocess."""

    def __init__(self, data_dir):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, str(REPO / "mcp_server.py"), "--data-dir", str(data_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=str(REPO), env=env)
        self._q = queue.Queue()

        def reader():
            for raw in iter(self.proc.stdout.readline, b""):
                self._q.put(raw)
        threading.Thread(target=reader, daemon=True).start()
        self._next_id = 0
        # The daemon is started lazily by the first hardware-facing tool call,
        # so trigger one here before waiting for the listener to appear.
        init = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "0"}})
        if "error" in init:
            raise RuntimeError(f"initialize failed: {init['error']}")
        self.notify("notifications/initialized")
        self.rpc("tools/call", {"name": "list_ports", "arguments": {}})
        self.daemon_url = self._wait_daemon(data_dir)

    @staticmethod
    def _wait_daemon(data_dir, timeout=25):
        deadline = time.time() + timeout
        listener = Path(data_dir) / "listener.json"
        while time.time() < deadline:
            try:
                info = json.loads(listener.read_text(encoding="utf-8"))
                if http_json(info["url"] + "/api/health").get("ok"):
                    return info["url"]
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("daemon 未在自動拉起時間內上線")

    def _recv(self, timeout=90):
        raw = self._q.get(timeout=timeout)
        return json.loads(raw.decode("utf-8"))

    def rpc(self, method, params=None):
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        return self._recv()

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def call(self, name, arguments=None):
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if "error" in resp:
            raise AssertionError(f"protocol error: {resp['error']}")
        payload = json.loads(resp["result"]["content"][0]["text"])
        return resp["result"].get("isError", False), payload

    def close(self):
        try:
            http_json(self.daemon_url + "/api/shutdown", "POST", {})
        except Exception:
            pass
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                http_json(self.daemon_url + "/api/health")
                time.sleep(0.2)
            except Exception:
                return True
        return False


class McpProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="ba-mcp-")
        cls.mcp = McpSession(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_01_initialize_and_handshake(self):
        resp = self.mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "0"}})
        self.assertEqual(resp["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "kvm-scope")
        self.assertIn("search_memory", resp["result"]["instructions"])
        self.mcp.notify("notifications/initialized")
        self.assertEqual(self.mcp.rpc("ping")["result"], {})

    def test_02_tools_list(self):
        resp = self.mcp.rpc("tools/list")
        names = {t["name"] for t in resp["result"]["tools"]}
        for required in ("list_ports", "register_sut", "start_log_capture", "search_log",
                         "wait_for_log", "get_task", "cancel_task", "console_send", "get_events",
                         "list_video_devices", "open_video_device", "close_video_device",
                         "video_status", "capture_frame",
                         "get_session_state", "update_session_state", "search_memory", "memory_brief",
                         "get_device_profile", "get_ui_map", "save_observation",
                         "save_verified_procedure", "list_procedures", "invalidate_memory", "get_memory", "boot_key",
                          "get_current_project", "list_projects", "hid_actions",
                          "find_howto", "read_howto", "record_screen", "wake_sut", "read_screen", "bios_read_page", "bios_goto", "bios_set", "bios_map_build", "click_at"):
            self.assertIn(required, names)
        # No tool may grant permission or shut the service down.
        for forbidden in ("set_permission", "grant", "shutdown"):
            self.assertFalse(any(forbidden in n for n in names), forbidden)
        for spec in resp["result"]["tools"]:
            self.assertEqual(spec["inputSchema"]["type"], "object")

    def test_03_service_status_and_ports(self):
        is_err, payload = self.mcp.call("service_status")
        self.assertFalse(is_err)
        self.assertEqual(payload["service"]["state"], "ok")
        is_err, payload = self.mcp.call("list_ports")
        self.assertFalse(is_err)
        self.assertIsInstance(payload, list)

    def test_03b_old_dut_tool_names(self):
        is_err, meta = self.mcp.call("register_dut", {
            "dut_id": "old-m", "name": "M", "topology": "kvm_only", "ports": {}})
        self.assertFalse(is_err, meta)
        is_err, meta = self.mcp.call("get_dut", {"dut_id": "old-m"})
        self.assertFalse(is_err, meta)
        self.assertEqual(meta["sut_id"], "old-m")
        self.assertFalse(self.mcp.call("remove_dut", {"dut_id": "old-m"})[0])

    def test_04_sut_crud_and_error_mapping(self):
        is_err, meta = self.mcp.call("register_sut", {
            "sut_id": "sut-m", "name": "M", "topology": "shared_uart",
            "ports": {"log": {"device_hint": "COM-NOPE"}}})
        self.assertFalse(is_err, meta)
        self.assertEqual(meta["permission"], "readonly")
        is_err, payload = self.mcp.call("start_log_capture", {"sut_id": "sut-m"})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "PORT_NOT_FOUND")
        # readonly SUT: console TX refused by the Core Service.
        is_err, payload = self.mcp.call("console_send", {"sut_id": "sut-m", "text": "ver"})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "PERMISSION_DENIED")
        is_err, payload = self.mcp.call("hid_actions", {
            "sut_id": "sut-m", "actions": [{"type": "key", "keys": "Enter"}], "return_frame": True})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "PERMISSION_DENIED")

    def test_05_argument_validation(self):
        resp = self.mcp.rpc("tools/call", {"name": "console_send",
                                           "arguments": {"sut_id": "x", "text": {"nope": 1}}})
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(json.loads(resp["result"]["content"][0]["text"])["code"], "INVALID_ARGUMENTS")
        resp = self.mcp.rpc("tools/call", {"name": "no_such_tool", "arguments": {}})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_06_audit_lands_in_timeline(self):
        is_err, payload = self.mcp.call("get_events", {"sut_id": "sut-m"})
        self.assertFalse(is_err)
        audits = [e for e in payload["events"] if e["type"] == "mcp.tool_call"]
        self.assertTrue(any(a["data"]["tool"] == "console_send" and a["data"]["outcome"] == "PERMISSION_DENIED"
                            for a in audits), payload["events"])

    def test_07_unknown_method_and_bad_json(self):
        resp = self.mcp.rpc("resources/list")
        self.assertEqual(resp["error"]["code"], -32601)
        self.mcp.proc.stdin.write(b"{not json}\n")
        self.mcp.proc.stdin.flush()
        resp = self.mcp._recv()
        self.assertEqual(resp["error"]["code"], -32700)

    def test_08_memory_session_checkpoint_roundtrip(self):
        is_err, cp = self.mcp.call("update_session_state", {
            "sut_id": "sut-m", "goal": "memory e2e", "progress": ["step1 done"],
            "next": ["step2"], "last_verified": "tools/list ok"})
        self.assertFalse(is_err, cp)
        is_err, got = self.mcp.call("get_session_state", {"sut_id": "sut-m"})
        self.assertFalse(is_err, got)
        self.assertEqual(got["task_id"], cp["task_id"])
        self.assertEqual(got["state"]["next"], ["step2"])
        self.assertEqual(got["state"]["progress"], ["step1 done"])
        is_err, lst = self.mcp.call("get_session_state", {})
        self.assertFalse(is_err)
        self.assertEqual(lst["state"], "list")

    def test_09_memory_learning_rules_end_to_end(self):
        # A flow without proof must never enter memory (§12.3).
        is_err, payload = self.mcp.call("save_verified_procedure", {
            "name": "no proof", "steps": [{"action": "press F2", "expected": "menu"}],
            "evidence": [], "validation_method": "retried"})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "EVIDENCE_REQUIRED")
        is_err, obs = self.mcp.call("save_observation", {
            "kind": "session_note", "summary": "MCP e2e note", "verified": "candidate"})
        self.assertFalse(is_err, obs)
        is_err, r = self.mcp.call("search_memory", {"query": "MCP e2e note", "verified_only": False})
        self.assertFalse(is_err, r)
        self.assertGreaterEqual(r["count"], 1)
        is_err, r = self.mcp.call("search_memory", {"query": "MCP e2e note"})
        self.assertFalse(is_err, r)
        self.assertEqual(r["count"], 0)  # candidate hidden by verified_only default
        is_err, r = self.mcp.call("search_memory", {"verified_only": False})  # 不帶 query＝瀏覽
        self.assertFalse(is_err, r)
        self.assertTrue(r["browse"])
        self.assertTrue(any("MCP e2e note" in (h.get("preview") or "") for h in r["hits"]))
        is_err, r = self.mcp.call("get_memory", {"id": obs["id"]})
        self.assertFalse(is_err, r)
        self.assertEqual((r["summary"], r["payload"]), ("MCP e2e note", {}))
        is_err, r = self.mcp.call("invalidate_memory",
                                  {"id": obs["id"], "reason": "e2e cleanup"})
        self.assertFalse(is_err, r)
        is_err, r = self.mcp.call("get_memory", {"id": obs["id"]})
        self.assertTrue(is_err)
        self.assertEqual(r["code"], "MEMORY_INVALIDATED")

    def test_10_memory_argument_validation(self):
        resp = self.mcp.rpc("tools/call", {"name": "update_session_state", "arguments":
                                           {"sut_id": "sut-m", "progress": "not-a-list"}})
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(json.loads(resp["result"]["content"][0]["text"])["code"],
                         "INVALID_ARGUMENTS")
        resp = self.mcp.rpc("tools/call", {"name": "get_session_state", "arguments":
                                           {"task_id": "bad id/../x"}})
        self.assertTrue(resp["result"]["isError"])

    def test_11_memory_projects_read_only_for_agents(self):
        is_err, res = self.mcp.call("get_current_project")
        self.assertFalse(is_err, res)
        self.assertEqual(res["project"]["id"], "default")
        is_err, res = self.mcp.call("list_projects")
        self.assertFalse(is_err, res)
        self.assertTrue(any(p["id"] == "default" and p["is_current"]
                            for p in res["projects"]))
        # 切換／匯入匯出不是 MCP 工具（§12.10：本機操作者動作）
        names = {t["name"] for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        self.assertFalse(names & {"set_current_project", "create_project",
                                  "memory_export", "memory_import", "import_package"})
        # project_id 過 schema；不存在的專案由 daemon 明確拒絕
        resp = self.mcp.rpc("tools/call", {"name": "search_memory", "arguments":
                                           {"query": "x", "project_id": "bad id!"}})
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(json.loads(resp["result"]["content"][0]["text"])["code"],
                         "INVALID_ARGUMENTS")
        is_err, payload = self.mcp.call("get_session_state", {"project_id": "ghost"})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "PROJECT_NOT_FOUND")


class McpWaitTaskTests(unittest.TestCase):
    """wait_for_log 跨程序：資料由測試直接落盤，daemon 的 task 輪詢讀到。"""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="ba-mcp-w-")
        cls.mcp = McpSession(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_wait_finds_cross_process(self):
        store = Storage(self.root)
        # session 不需要 SUT 已註冊；直接建 session meta。
        meta = store.create_session("sut-w", "log", "cross", {"device": "FAKE"})
        sid = meta["session_id"]

        def feed_later():
            time.sleep(0.6)
            w = _RawWriter(store, sid, 1 << 20)
            w.append(b"POST starts\nREADY_TO_BOOT seen\n", time.time_ns() // 1_000_000)
            w.close()
        threading.Thread(target=feed_later, daemon=True).start()

        is_err, payload = self.mcp.call("wait_for_log",
                                        {"session_id": sid, "pattern": "READY_TO_BOOT", "timeout_ms": 8000})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["state"], "done")
        self.assertTrue(payload["result"]["found"])
        self.assertIn("READY_TO_BOOT", payload["result"]["match"]["text"])

    def test_wait_timeout_is_reported(self):
        store = Storage(self.root)
        meta = store.create_session("sut-w", "log", "t", {"device": "FAKE"})
        w = _RawWriter(store, meta["session_id"], 1 << 20)
        w.append(b"nothing here\n", time.time_ns() // 1_000_000)
        w.close()
        is_err, payload = self.mcp.call("wait_for_log", {"session_id": meta["session_id"],
                                                         "pattern": "NEVER", "timeout_ms": 600})
        self.assertFalse(is_err)
        self.assertFalse(payload["result"]["found"])
        self.assertTrue(payload["result"]["timed_out"])


if __name__ == "__main__":
    unittest.main()
