"""M1-6：Web daemon HTTP 層（安全中介、路由、錯誤映射）。不起真實收集。"""

from http.client import HTTPConnection
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from kvm_scope import web  # noqa: E402
from kvm_scope.core.capture import _RawWriter  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from kvm_scope.web_api import Api  # noqa: E402

MANIFEST = {"id": "kvm-scope", "version": "0.1.0"}


class WebCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-web-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.service.recover()
        self.server = web.bind_server(0, 8820)
        self.server.hub_origins = web.loopback_origins(8700)
        self.server.api = Api(self.service, MANIFEST, self.server)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.port = self.server.server_port

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_ocr_package_routes(self):
        status, body = self.request("GET", "/api/ocr/status")[:2]
        self.assertEqual((status, body["result"]["state"]), (200, "none"))
        zipped = {"X-Toolbox-Request": "1", "Content-Type": "application/zip"}
        status, body = self.request("POST", "/api/ocr/upload", body=b"abc", headers=dict(zipped))[:2]
        self.assertEqual((status, body["error"]["code"]), (422, "OCR_WRONG_PACKAGE"))
        status, body = self.request("POST", "/api/ocr/upload", body=b"abc",      # curl asks first
                                    headers={**zipped, "Expect": "100-continue"})[:2]
        self.assertEqual((status, body["error"]["code"]), (422, "OCR_WRONG_PACKAGE"))
        status, body = self.request("POST", "/api/ocr/upload", body=b"abc",
                                    headers={"Content-Type": "application/zip"})[:2]
        self.assertEqual((status, body["error"]["code"]), (403, "MISSING_TOOLBOX_HEADER"))
        status, body = self.request("POST", "/api/usb_driver/install", body=b"abc")[:2]
        self.assertEqual((status, body["error"]["code"]), (415, "UNSUPPORTED_MEDIA_TYPE"))

    def request(self, method, path, body=None, headers=None, raw_host=None):
        hdrs = {"X-Toolbox-Request": "1"}
        if headers is not None:
            hdrs = headers
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = None
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) else json.dumps(body)
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if raw_host:
            hdrs["Host"] = raw_host
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            parsed = json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            parsed = data
        return resp.status, parsed

    # ----- helpers -----
    def register_sut(self, sut_id="sut-a", topology="log_only", extra_headers=None):
        return self.request("POST", "/api/suts", {
            "sut_id": sut_id, "name": "A", "topology": topology,
            "ports": {"log": {"device_hint": "COM-NOPE"}}}, headers=extra_headers)


class WakeTests(WebCase):
    def test_wake_needs_permission_and_a_mac(self):
        self.register_sut()
        self.assertEqual(self.request("POST", "/api/suts/sut-a/wake", {})[0], 403)
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        status, body = self.request("POST", "/api/suts/sut-a/wake", {})
        self.assertEqual((status, body["error"]["code"]), (409, "WAKE_NO_MAC"))
        self.assertEqual(self.request("POST", "/api/suts/sut-a/update", {"mac": "12"})[0], 400)
        status, body = self.request("POST", "/api/suts/sut-a/update", {"mac": "00-11-22-33-44-55"})
        self.assertEqual(body["result"]["mac"], "00:11:22:33:44:55")


class HealthAndStaticTests(WebCase):
    def test_old_dut_path_and_parameter(self):
        status, body = self.request("POST", "/api/duts", body={
            "dut_id": "old-a", "name": "A", "topology": "kvm_only", "ports": {}})[:2]
        self.assertEqual(status, 201, body)
        self.assertEqual(body["result"]["sut_id"], "old-a")
        status, body = self.request("GET", "/api/duts")[:2]
        self.assertEqual([m["sut_id"] for m in body["result"]], ["old-a"])
        status, body = self.request("GET", "/api/events?dut_id=old-a")[:2]
        self.assertEqual(status, 200, body)

    def test_health(self):
        status, body = self.request("GET", "/api/health", headers={})
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], "kvm-scope")
        self.assertEqual(body["port"], self.port)
        self.assertIn("uptimeSec", body)

    def test_info_and_state(self):
        status, body = self.request("GET", "/api/info", headers={})
        self.assertEqual(status, 200)
        self.assertEqual(Path(body["dataDir"]).name, Path(self.root).name)
        status, body = self.request("GET", "/api/state", headers={})
        self.assertEqual(body["result"]["service"]["state"], "ok")

    def test_diag_memory(self):
        # 恢復路徑：診斷讀數永不被 guard 擋住
        status, body = self.request("GET", "/api/diag/memory", headers={})
        self.assertEqual(status, 200)
        res = body["result"]
        for key in ("alert", "latest", "recent", "thresholds", "ring",
                    "context", "sampler_running"):
            self.assertIn(key, res)
        self.assertIn("alert_commit", res["thresholds"])

    def test_unknown_route(self):
        status, body = self.request("GET", "/api/nope", headers={})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "ROUTE_NOT_FOUND")

    def test_wait_bad_timeout_is_400(self):
        # body_int validation: bad types must map to 400, not HTTP 500.
        for bad in ("abc", [1], {"n": 1}, 4):  # 4 < minimum 500
            status, body = self.request("POST", "/api/wait", {"session_id": "s", "pattern": "p",
                                                              "timeout_ms": bad})
            self.assertEqual(status, 400, bad)
            self.assertEqual(body["error"]["code"], "INVALID_REQUEST")

    def test_audit_type_and_size_guards(self):
        status, body = self.request("POST", "/api/audit", {"sut_id": "sut-a", "type": "evil.type"})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/api/audit", {"type": "mcp.tool_call",
                                                           "data": {"x": "y" * 5000}})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/api/audit", {"sut_id": "sut-a", "type": "mcp.tool_call",
                                                           "data": {"tool": "ok"}})
        self.assertEqual(status, 200)
        events = self.service.storage.read_events("sut-a", 0, 10)["events"]
        self.assertTrue(any(e["type"] == "mcp.tool_call" for e in events))
        # No sut_id (or an invalid one) audits to the pseudo-SUT "mcp".
        status, body = self.request("POST", "/api/audit", {"type": "mcp.tool_call",
                                                           "data": {"tool": "list_ports"}})
        self.assertEqual(status, 200)
        mcp_events = self.service.storage.read_events("mcp", 0, 10)["events"]
        self.assertTrue(any(e["type"] == "mcp.tool_call" for e in mcp_events))

    def test_captures_status_route_shape(self):
        # Arbitrary trailing segments must not reach capture_status.
        for sneaky in ("/api/captures/start", "/api/captures/", "/api/captures/x"):
            status, body = self.request("GET", sneaky, headers={})
            self.assertEqual(status, 404, sneaky)
            self.assertEqual(body["error"]["code"], "ROUTE_NOT_FOUND")

    def test_update_sut_type_checks_and_mcp_reserved(self):
        # Reviewer round 2: update passed untyped ports/topology straight into
        # sut.py (TypeError -> HTTP 500); "mcp" must stay reserved for the
        # global audit timeline.
        status, body = self.request("POST", "/api/suts", {
            "sut_id": "sut-upd", "topology": "log_only",
            "ports": {"log": {"device_hint": "COM-X"}}})
        self.assertEqual(status, 201)
        for bad in ({"ports": 5}, {"topology": 7}, {"topology": ["log_only"]}):
            status, body = self.request("POST", "/api/suts/sut-upd/update", bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(body["error"]["code"], "INVALID_REQUEST")
        status, body = self.request("POST", "/api/suts", {
            "sut_id": "mcp", "topology": "log_only", "ports": {}})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "INVALID_REQUEST")

    def test_events_tail_via_api(self):
        for i in range(3):
            self.service.storage.append_event("sut-tail", "ui.ping", {"i": i})
        status, body = self.request("GET", "/api/events?sut_id=sut-tail&limit=2&tail=1",
                                    headers={})
        self.assertEqual(status, 200)
        self.assertEqual([e["data"]["i"] for e in body["result"]["events"]], [1, 2])
        self.assertEqual(body["result"]["total"], 3)

    def test_security_headers_on_static(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/", headers={})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("frame-ancestors", resp.getheader("Content-Security-Policy"))
        csp = resp.getheader("Content-Security-Policy")
        # Hub 嵌入時 tb-theme.js 會跨源載入 tool-theme.css（玻璃等背景樣式的來源）。
        self.assertIn("http://127.0.0.1:8700/tool-theme.css", csp)


class SecurityMiddlewareTests(WebCase):
    def test_post_requires_toolbox_header(self):
        status, body = self.register_sut(extra_headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "MISSING_TOOLBOX_HEADER")

    def test_post_rejects_bad_content_type(self):
        status, body = self.request(
            "POST", "/api/suts", {"sut_id": "sut-a"},
            headers={"X-Toolbox-Request": "1", "Content-Type": "text/plain"})
        self.assertEqual(status, 415)

    def test_post_rejects_foreign_origin(self):
        status, body = self.register_sut(
            extra_headers={"X-Toolbox-Request": "1", "Content-Type": "application/json",
                           "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ORIGIN")

    def test_rejects_spoofed_host(self):
        status, body = self.request("GET", "/api/health", headers={}, raw_host="example.com")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_HOST")

    def test_rejects_oversized_body(self):
        status, body = self.request("POST", "/api/suts", "x" * (web.MAX_BODY + 10))
        self.assertEqual(status, 413)

    def test_rejects_nan_in_json(self):
        status, body = self.request("POST", "/api/suts", '{"sut_id": NaN}')
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "BAD_JSON")


class ApiFlowTests(WebCase):
    def test_register_and_list(self):
        status, body = self.register_sut()
        self.assertEqual(status, 201, body)
        self.assertEqual(body["result"]["sut_id"], "sut-a")
        status, body = self.request("GET", "/api/suts", headers={})
        self.assertEqual(len(body["result"]), 1)
        # PermissionStore is the single truth after register.
        self.assertEqual(self.service.permissions.level("sut-a"), "readonly")

    def test_register_duplicate_and_bad_id(self):
        self.register_sut()
        status, body = self.register_sut()
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "SUT_EXISTS")
        status, body = self.register_sut(sut_id="CON")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "SUT_ID_INVALID")

    def test_start_capture_missing_port_maps_404(self):
        self.register_sut()
        status, body = self.request("POST", "/api/captures/start", {"sut_id": "sut-a"})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "PORT_NOT_FOUND")

    def test_permission_grant_then_console_routes(self):
        self.register_sut(topology="shared_uart")
        status, body = self.request("POST", "/api/console/send",
                                    {"sut_id": "sut-a", "text": "ver"})
        self.assertEqual(status, 403)  # readonly
        self.assertEqual(body["error"]["code"], "PERMISSION_DENIED")
        status, body = self.request("POST", "/api/permission",
                                    {"sut_id": "sut-a", "level": "console_hid"})
        self.assertEqual(status, 200)
        status, body = self.request("POST", "/api/console/send",
                                    {"sut_id": "sut-a", "text": "ver"})
        self.assertEqual(status, 409)  # now allowed, but no running session
        self.assertEqual(body["error"]["code"], "CONSOLE_NOT_CONNECTED")
        status, body = self.request("GET", "/api/console/target?sut_id=sut-a", headers={})
        self.assertEqual(body["result"]["channel_kind"], "log")

    def test_the_switch_for_map_pages(self):
        auto = lambda: self.request("GET", "/api/cases")[1]["result"]["auto"]           # noqa: E731
        self.assertEqual(auto(), {"on": False, "last": None})
        self.assertEqual(self.request("POST", "/api/cases/auto", {"on": "yes"})[0], 400)
        self.assertEqual(self.request("POST", "/api/cases/auto", {"on": True})[1]["result"]["on"], True)
        self.assertTrue(auto()["on"])

    def test_screen_routes_without_video(self):
        self.assertEqual(self.request("GET", "/api/screen/last")[1]["result"], None)
        status, body = self.request("POST", "/api/screen/read", {})
        self.assertEqual((status, body["error"]["code"]), (409, "VIDEO_NOT_OPEN"))
        self.assertEqual(self.request("POST", "/api/screen/read", {"settle_ms": -1})[0], 400)

    def test_bios_actions_run_as_tasks_and_save_the_map(self):
        import time as _time
        from tests.test_bios_nav import setup
        self.register_sut()
        status, body = self.request("POST", "/api/bios/goto", {"sut_id": "sut-a", "page": "Boot"})
        self.assertEqual((status, body["error"]["code"]), (403, "PERMISSION_DENIED"))
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        self.assertEqual(self.request("POST", "/api/bios/goto", {"sut_id": "sut-a"})[0], 400)
        self.assertEqual(self.request("POST", "/api/bios/fly", {"sut_id": "sut-a"})[0], 404)
        fake = setup()
        self.service.read_screen = lambda **kw: fake.read()
        self.service.kvm.key = lambda sut_id, keys, repeat=1, interval_ms=0: fake.press(keys, repeat)

        def run(action, **args):
            status, body = self.request("POST", f"/api/bios/{action}", {"sut_id": "sut-a", **args})
            self.assertEqual(status, 200, body)
            task = body["result"]
            for _ in range(200):
                task = self.request("GET", f"/api/tasks/{task['task_id']}")[1]["result"]
                if task["state"] != "running":
                    return task
                _time.sleep(0.02)
            self.fail("task did not finish")

        built = run("map_build")["result"]
        self.assertEqual((built["platform"], built["bios_version"], len(built["pages"])), ("A", "1.4.2", 4))
        self.assertEqual(self.service.memory.bios_map(built["platform"])[0], "1.4.2")
        # Turbo Mode is not on the Main page: the map says Advanced.
        done = run("set", option="Turbo Mode", value="Disabled")["result"]
        self.assertEqual((done["page"], done["after"]), ("Advanced", "Disabled"))
        failed = run("goto", page="Chipset")
        self.assertEqual(failed["error"]["code"], "PAGE_NOT_FOUND")
        self.assertIn("已按", failed["error"]["message"])
        # A map that stops half-way is kept, with the other pages of the old one.
        real, seen = fake.read, []

        def dies():
            s = real()
            seen.append(s["page"])
            return dict(s, kind="os") if s["page"] == "Boot" else s
        fake.page = 0
        fake.read = dies
        stopped = run("map_build")
        self.assertEqual(stopped["error"]["code"], "SCREEN_NOT_BIOS")
        self.assertIn("2 頁已存進地圖", stopped["error"]["message"])
        self.assertEqual(sorted(p["name"] for p in self.service.memory.bios_map("A")[1]),
                         ["Advanced", "Boot", "Exit", "Main"])
        fake.read = real
        fake.kind = "os"
        self.assertEqual(run("read_page")["error"]["code"], "SCREEN_NOT_BIOS")

    def test_key_combos_route(self):
        status, body = self.request("GET", "/api/kvm/combos")
        self.assertEqual((status, body["result"]["combos"]), (200, []))
        status, body = self.request("POST", "/api/kvm/combos", {"combos": [
            {"keys": "ControlLeft+AltLeft+F1", "label": "Ctrl+Alt+F1"},
            {"keys": "F2", "press": "repeat", "seconds": 10}]})
        self.assertEqual(status, 200)
        self.assertEqual([c["label"] for c in body["result"]["combos"]], ["Ctrl+Alt+F1", "F2"])
        status, body = self.request("POST", "/api/kvm/combos", {"combos": [{"keys": "Nope"}]})
        self.assertEqual(status, 400)
        self.assertEqual(len(self.request("GET", "/api/kvm/combos")[1]["result"]["combos"]), 2)

    def test_boot_key_runs_until_setup_and_can_be_stopped(self):
        import functools
        import time as _time
        from unittest import mock
        from kvm_scope.core import boot_key
        from kvm_scope.core.errors import ToolError
        from tests.test_boot_key import DESKTOP, SETUP
        self.register_sut()

        def start(**body):
            status, out = self.request("POST", "/api/hid/boot_key", {"sut_id": "sut-a", "key": "F2", **body})
            return status, out.get("result") or out["error"]["code"]
        self.assertEqual(start(), (403, "PERMISSION_DENIED"))
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        self.assertEqual(start(key="Enter")[0], 400)
        self.assertEqual(start(key="F10"), (403, "BIOS_KEY_BLOCKED"))
        self.assertEqual(start(), (409, "VIDEO_NOT_OPEN"))

        service, keys = self.service, []
        shown = {"now": (120, DESKTOP), "seq": 0}

        def wait_frame(after, timeout):
            _time.sleep(0.01)
            shown["seq"] += 1
            return {"seq": shown["seq"]}, shown["now"]

        def press(sut_id, code, log=True, still=None):
            if not still():
                return None
            keys.append((code, log))
            if len(keys) == 2:
                shown["now"] = (90, SETUP)
            return {}
        service.video.wait_frame, service.kvm.key = wait_frame, press
        service.video.status = lambda: {"state": "streaming"}
        service.ocr.ensure, service.ocr.read = lambda: None, lambda jpeg: {"lines": jpeg[1]}
        fast = functools.partial(boot_key.BootKey, shrink=lambda s: (480, 270, 480, 270, bytes([s[0]]) * 129600))

        def finish(task):
            for _ in range(500):
                task = self.request("GET", f"/api/tasks/{task['task_id']}")[1]["result"]
                if task["state"] != "running":
                    return task
                _time.sleep(0.02)
            self.fail("task did not finish")
        with mock.patch.object(boot_key, "BootKey", fast), mock.patch.multiple(
                boot_key, SETTLE_SEC=0.1, OFF_SEC=0.3, DARK_EVERY=0.1, IDLE_READ_EVERY=0.1):
            status, task = start()
            self.assertEqual(status, 200, task)
            self.assertEqual(start(), (409, "BIOS_BUSY"))
            row = self.request("GET", "/api/suts")[1]["result"][0]["boot_key"]
            self.assertEqual((row["key"], row["task_id"], row["presses"]), ("F2", task["task_id"], 0))
            _time.sleep(0.3)
            self.assertEqual(keys, [])
            shown["now"] = (0, [])                      # the restart
            done = finish(task)["result"]
            self.assertEqual((done["found"], done["screen"], done["still_there"]), (True, "setup", True))
            self.assertEqual(done["presses"], len(keys))
            self.assertEqual(keys[0], ("F2", False))
            self.assertEqual(service.guard.status("sut-a")["same_inputs"], 0)
            self.assertIsNone(self.request("GET", "/api/suts")[1]["result"][0]["boot_key"])
            # Stopped by a person: nothing more is sent, and the next run may start.
            shown["now"] = (0, [])
            task = start()[1]
            _time.sleep(0.6)
            self.request("POST", f"/api/tasks/{task['task_id']}/cancel", {})
            self.assertEqual(finish(task)["state"], "cancelled")
            sent = len(keys)
            _time.sleep(0.3)
            self.assertEqual(len(keys), sent)
            # Taking the permission away stops it too.
            task = start()[1]
            _time.sleep(0.5)
            service.kvm.key = mock.Mock(side_effect=ToolError("PERMISSION_DENIED", "no", 403))
            self.assertEqual(finish(task)["error"]["code"], "PERMISSION_DENIED")
        events = [e for e in service.events("sut-a")["events"] if e["type"] == "boot.key"]
        self.assertEqual([e["data"]["reason"] for e in events], ["reached", "cancelled", "PERMISSION_DENIED"])

    def test_a_boot_key_that_waited_for_the_keyboard_is_not_sent_after_cancel(self):
        import functools
        import time as _time
        from unittest import mock
        from kvm_scope.core import boot_key
        self.register_sut()
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        service, taps, asked = self.service, [], threading.Event()
        count = iter(range(1, 10 ** 6))
        service.video.wait_frame = lambda after, timeout: (_time.sleep(0.01), ({"seq": next(count)}, b""))[1]
        service.video.status = lambda: {"state": "streaming"}
        service.ocr.ensure, service.ocr.read = lambda: None, lambda jpeg: {"lines": []}
        real = service.kvm.key

        def key(*args, **kw):
            asked.set()
            return real(*args, **kw)
        service.kvm.key = key
        service.kvm.state.tap_combo = lambda codes, hold: taps.append(codes)
        dark = functools.partial(boot_key.BootKey, shrink=lambda j: (480, 270, 96, 54, bytes(96 * 54)))
        for late in (False, True):
            asked.clear()
            with mock.patch.object(boot_key, "BootKey", dark), mock.patch.multiple(
                    boot_key, OFF_SEC=0.1, LATE_SEC=0.2 if late else 9):
                with service.kvm._lock:                     # other input is being sent
                    task = service.boot_key("sut-a", "F2", 10)["task_id"]
                    self.assertTrue(asked.wait(5))
                    if late:
                        _time.sleep(0.3)
                        service.kvm.state.tap_combo = lambda codes, hold: (taps.append(codes), service.cancel_task(task))
                    else:
                        service.cancel_task(task)
                waited = service.tasks._tasks[task]
                if not late:
                    while waited.state == "running":
                        _time.sleep(0.01)
                    self.assertEqual((waited.state, taps), ("cancelled", []))
                else:                                       # the late press is dropped, the next one goes out
                    self.assertEqual(taps, [])
                    while waited.state == "running":
                        _time.sleep(0.01)
                    self.assertEqual(taps, [["F2"]])

    def test_hid_recover_needs_ch9329(self):
        status, body = self.request("POST", "/api/hid/recover", {"action": "reset"})
        self.assertEqual((status, body["error"]["code"]), (400, "INVALID_REQUEST"))

    def test_bios_guard_routes(self):
        self.register_sut()
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        # No picture: the screen may be BIOS Setup, so Esc is refused, also inside actions.
        status, body = self.request("POST", "/api/hid/key", {"sut_id": "sut-a", "keys": "Esc"})
        self.assertEqual((status, body["error"]["code"]), (403, "BIOS_KEY_BLOCKED"))
        status, body = self.request("POST", "/api/hid/actions", {"sut_id": "sut-a", "actions": [
            {"type": "key", "keys": "Down"}, {"type": "key", "keys": "F10"}]})
        self.assertEqual((status, body["error"]["code"]), (403, "BIOS_KEY_BLOCKED"))
        status, body = self.request("POST", "/api/suts/sut-a/update", {"bios_guard": {"enabled": False}})
        self.assertEqual(status, 200, body)
        status, body = self.request("POST", "/api/hid/key", {"sut_id": "sut-a", "keys": "Esc"})
        self.assertEqual(status, 200, body)
        status, body = self.request("POST", "/api/suts/sut-a/update", {"bios_guard": {"stuck_after": 1}})
        self.assertEqual((status, body["error"]["code"]), (400, "INVALID_REQUEST"))
        status, body = self.request("GET", "/api/suts", headers={})
        self.assertEqual(body["result"][0]["guard"]["enabled"], False)
        self.assertEqual(self.request("POST", "/api/suts/sut-a/guard", {})[0], 200)
        self.assertEqual(self.request("GET", "/api/suts/nope/guard", headers={})[0], 404)

    def test_kvm_routes_end_to_end(self):
        self.register_sut()
        status, body = self.request("POST", "/api/kvm/start", {"sut_id": "sut-a"})
        self.assertEqual(status, 403)  # readonly
        self.request("POST", "/api/permission", {"sut_id": "sut-a", "level": "console_hid"})
        status, body = self.request("POST", "/api/kvm/start", {"sut_id": "sut-a"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["result"]["active"])
        status, body = self.request("POST", "/api/kvm/input", {"events": [
            {"t": "kd", "code": "KeyA"}, {"t": "ku", "code": "KeyA"},
            {"t": "mm", "x": 2048, "y": 1024}, {"t": "sp", "name": "ctrl_alt_del"}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["applied"], 4)
        status, body = self.request("GET", "/api/kvm/receipts?after=0", headers={})
        kinds = [r["kind"] for r in body["result"]["receipts"]]
        self.assertEqual(kinds.count("mouse"), 1)
        self.assertEqual(body["result"]["receipts"][0]["frame"][:5], "57 ab")
        status, body = self.request("POST", "/api/hid/key", {"sut_id": "sut-a", "keys": "F2", "repeat": 2})
        self.assertEqual(status, 200, body)
        status, body = self.request("POST", "/api/hid/mouse",
                                    {"sut_id": "sut-a", "x": 10, "y": 20, "action": "move"})
        self.assertEqual(body["result"]["x"], 10)
        status, body = self.request("POST", "/api/hid/actions", {"sut_id": "sut-a", "actions": [
            {"type": "text", "text": "A"}, {"type": "key", "keys": "Enter"}]})
        self.assertEqual((status, body["result"]), (200, {"done": 2}))
        status, body = self.request("POST", "/api/hid/actions", {"sut_id": "sut-a", "actions": "x"})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/api/kvm/stop", {})
        self.assertFalse(body["result"]["active"])
        types = [e["type"] for e in self.service.events("sut-a")["events"]]
        for t in ("kvm.start", "kvm.special", "hid.key", "hid.mouse", "kvm.stop"):
            self.assertIn(t, types)
        status, body = self.request("POST", "/api/kvm/input", {"events": [{"t": "hb"}]})
        self.assertEqual(body["error"]["code"], "KVM_NOT_ACTIVE")

    def test_tail_and_search_over_http(self):
        meta = self.service.storage.create_session("sut-a", "log", "t", {"device": "FAKE"})
        writer = _RawWriter(self.service.storage, meta["session_id"], 1 << 20)
        writer.append(b"boot start\nERROR: something\nboot done\n", 1_000)
        writer.close()
        sid = meta["session_id"]
        status, body = self.request("GET", f"/api/log/tail?session_id={sid}&max_bytes=200", headers={})
        self.assertIn("ERROR: something", body["result"]["text"])
        status, body = self.request("GET",
                                    f"/api/log/search?session_id={sid}&pattern=ERROR", headers={})
        self.assertEqual(body["result"]["match_count"], 1)
        status, body = self.request("GET", f"/api/log/verify?session_id={sid}", headers={})
        self.assertTrue(body["result"]["ok"])

    def test_wait_task_lifecycle_and_404(self):
        meta = self.service.storage.create_session("sut-a", "log", "t", {"device": "FAKE"})
        status, body = self.request("POST", "/api/wait",
                                    {"session_id": meta["session_id"], "pattern": "X",
                                     "timeout_ms": 600})
        self.assertEqual(status, 202)
        task_id = body["result"]["task_id"]
        status, body = self.request("GET", f"/api/tasks/{task_id}", headers={})
        self.assertIn(status, (200,))
        status, body = self.request("GET", "/api/tasks/" + "0" * 32, headers={})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "TASK_NOT_FOUND")

    def test_log_compare_route(self):
        store = self.service.storage
        meta_a = store.create_session("sut-a", "log", "a", {"device": "FAKE"})
        meta_b = store.create_session("sut-a", "log", "b", {"device": "FAKE"})
        w = _RawWriter(store, meta_a["session_id"], 1 << 20)
        w.append(b"boot\nREADY\n", 1)
        w.close()
        w = _RawWriter(store, meta_b["session_id"], 1 << 20)
        w.append(b"boot\nFAIL\n", 1)
        w.close()
        status, body = self.request("GET", f"/api/log/compare?session_a={meta_a['session_id']}"
                                           f"&session_b={meta_b['session_id']}", headers={})
        self.assertEqual(status, 200)
        self.assertFalse(body["result"]["identical"])
        self.assertIn("FAIL", "\n".join(body["result"]["diff"]))

    def test_exports_guard(self):
        status, body = self.request("GET", "/api/exports/..%5C..%5Cwindows.txt", headers={})
        self.assertIn(status, (400, 404))
        status, body = self.request("GET", "/api/exports", headers={})
        self.assertEqual(status, 200)

    def test_events_timeline(self):
        self.register_sut()
        status, body = self.request("GET", "/api/events?sut_id=sut-a", headers={})
        self.assertEqual(status, 200)
        types = [e["type"] for e in body["result"]["events"]]
        self.assertIn("sut.registered", types)


class ParentAliveTests(unittest.TestCase):
    """Regression (reviewer round 2): WaitForSingleObject needs SYNCHRONIZE on
    the handle; without it every live parent looked dead and the Hub's
    `web.py --parent-pid ...` startup died with PARENT_NOT_FOUND. GetExitCodeProcess
    (the pre-fix approach) likewise misjudged a parent that exited with code 259."""

    def test_live_process_is_alive(self):
        self.assertTrue(web.parent_alive(os.getpid()))

    def test_exited_child_is_not_alive(self):
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(0)"])
        child.wait()
        self.assertFalse(web.parent_alive(child.pid))

    def test_child_exited_with_259_is_not_alive(self):
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(259)"])
        child.wait()
        self.assertFalse(web.parent_alive(child.pid))


class HidConfigApiTests(WebCase):
    """K2: GET/POST /api/hid/config write hid.json and report restart_required."""

    def saved_config(self):
        return json.loads((Path(self.root) / "hid.json").read_text(encoding="utf-8"))

    def test_get_defaults_fake(self):
        status, body = self.request("GET", "/api/hid/config")
        self.assertEqual(status, 200)
        res = body["result"]
        self.assertEqual(res["requested"]["backend"], "fake")
        self.assertEqual(res["effective"]["backend"], "fake")
        self.assertFalse(res["restart_required"])
        self.assertIn("ch9329", res["backends"])

    def test_post_persists_and_applies_at_once(self):
        status, body = self.request("POST", "/api/hid/config",
                                    {"backend": "ch9329", "port": "COM9", "baud": 115200})
        self.assertEqual(status, 200)
        self.assertFalse(body["result"]["restart_required"])
        self.assertEqual(self.saved_config(),
                         {"backend": "ch9329", "port": "COM9", "baud": 115200})
        # 2026-12-17: the operator saved COM5, pressed "start" and typed into the
        # fake backend for ten minutes. The save has to swap the live backend,
        # and an absent port must read as "not connected", never as fake.
        _, body = self.request("GET", "/api/hid/config")
        res = body["result"]
        self.assertEqual(res["effective"]["backend"], "ch9329")
        self.assertFalse(res["restart_required"])
        _, body = self.request("GET", "/api/kvm/status")
        self.assertFalse(body["result"]["hid"]["ready"])
        self.assertTrue(body["result"]["hid"]["reason"])

    def test_post_rejects_bad_values(self):
        status, body = self.request("POST", "/api/hid/config", {"backend": "vnc"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "HID_BACKEND_UNKNOWN")
        status, body = self.request("POST", "/api/hid/config",
                                    {"backend": "ch9329", "port": ""})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "HID_PORT_REQUIRED")
        status, body = self.request("POST", "/api/hid/config",
                                    {"backend": "ch9329", "port": "COM9", "baud": 60})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "HID_BAUD_INVALID")

    def test_post_same_value_as_running_needs_no_restart(self):
        # Boot here is fake; saving fake back equals what is already running --
        # a restart would change nothing, so neither POST nor GET may nag.
        # (Live 2026-12-17: save() used to hardcode restart_required: True.)
        status, body = self.request("POST", "/api/hid/config", {"backend": "fake"})
        self.assertEqual(status, 200)
        self.assertFalse(body["result"]["restart_required"])
        _, body = self.request("GET", "/api/hid/config")
        self.assertFalse(body["result"]["restart_required"])


if __name__ == "__main__":
    unittest.main()
