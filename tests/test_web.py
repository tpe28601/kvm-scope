"""M1-6：Web daemon HTTP 层（安全中介、路由、错误映射）。不起真实收集。"""

from http.client import HTTPConnection
from pathlib import Path
import json
import shutil
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation import web  # noqa: E402
from bios_automation.core.capture import _RawWriter  # noqa: E402
from bios_automation.core.service import Service  # noqa: E402
from bios_automation.web_api import Api  # noqa: E402

MANIFEST = {"id": "bios-automation", "version": "0.1.0"}


class WebCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-web-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.service.recover()
        self.server = web.bind_server(0, 8770)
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
    def register_dut(self, dut_id="dut-a", topology="log_only", extra_headers=None):
        return self.request("POST", "/api/duts", {
            "dut_id": dut_id, "name": "A", "topology": topology,
            "ports": {"log": {"device_hint": "COM-NOPE"}}}, headers=extra_headers)


class HealthAndStaticTests(WebCase):
    def test_health(self):
        status, body = self.request("GET", "/api/health", headers={})
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], "bios-automation")
        self.assertEqual(body["port"], self.port)
        self.assertIn("uptimeSec", body)

    def test_info_and_state(self):
        status, body = self.request("GET", "/api/info", headers={})
        self.assertEqual(status, 200)
        self.assertEqual(Path(body["dataDir"]).name, Path(self.root).name)
        status, body = self.request("GET", "/api/state", headers={})
        self.assertEqual(body["result"]["service"]["state"], "ok")

    def test_unknown_route(self):
        status, body = self.request("GET", "/api/nope", headers={})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "ROUTE_NOT_FOUND")

    def test_security_headers_on_static(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/", headers={})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("frame-ancestors", resp.getheader("Content-Security-Policy"))


class SecurityMiddlewareTests(WebCase):
    def test_post_requires_toolbox_header(self):
        status, body = self.register_dut(extra_headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "MISSING_TOOLBOX_HEADER")

    def test_post_rejects_bad_content_type(self):
        status, body = self.request(
            "POST", "/api/duts", {"dut_id": "dut-a"},
            headers={"X-Toolbox-Request": "1", "Content-Type": "text/plain"})
        self.assertEqual(status, 415)

    def test_post_rejects_foreign_origin(self):
        status, body = self.register_dut(
            extra_headers={"X-Toolbox-Request": "1", "Content-Type": "application/json",
                           "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ORIGIN")

    def test_rejects_spoofed_host(self):
        status, body = self.request("GET", "/api/health", headers={}, raw_host="example.com")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_HOST")

    def test_rejects_oversized_body(self):
        status, body = self.request("POST", "/api/duts", "x" * (web.MAX_BODY + 10))
        self.assertEqual(status, 413)

    def test_rejects_nan_in_json(self):
        status, body = self.request("POST", "/api/duts", '{"dut_id": NaN}')
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "BAD_JSON")


class ApiFlowTests(WebCase):
    def test_register_and_list(self):
        status, body = self.register_dut()
        self.assertEqual(status, 201, body)
        self.assertEqual(body["result"]["dut_id"], "dut-a")
        status, body = self.request("GET", "/api/duts", headers={})
        self.assertEqual(len(body["result"]), 1)
        # PermissionStore is the single truth after register.
        self.assertEqual(self.service.permissions.level("dut-a"), "readonly")

    def test_register_duplicate_and_bad_id(self):
        self.register_dut()
        status, body = self.register_dut()
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "DUT_EXISTS")
        status, body = self.register_dut(dut_id="CON")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "DUT_ID_INVALID")

    def test_start_capture_missing_port_maps_404(self):
        self.register_dut()
        status, body = self.request("POST", "/api/captures/start", {"dut_id": "dut-a"})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "PORT_NOT_FOUND")

    def test_permission_grant_then_console_routes(self):
        self.register_dut(topology="shared_uart")
        status, body = self.request("POST", "/api/console/send",
                                    {"dut_id": "dut-a", "text": "ver"})
        self.assertEqual(status, 403)  # readonly
        self.assertEqual(body["error"]["code"], "PERMISSION_DENIED")
        status, body = self.request("POST", "/api/permission",
                                    {"dut_id": "dut-a", "level": "console_hid"})
        self.assertEqual(status, 200)
        status, body = self.request("POST", "/api/console/send",
                                    {"dut_id": "dut-a", "text": "ver"})
        self.assertEqual(status, 409)  # now allowed, but no running session
        self.assertEqual(body["error"]["code"], "CONSOLE_NOT_CONNECTED")
        status, body = self.request("GET", "/api/console/target?dut_id=dut-a", headers={})
        self.assertEqual(body["result"]["channel_kind"], "log")

    def test_tail_and_search_over_http(self):
        meta = self.service.storage.create_session("dut-a", "log", "t", {"device": "FAKE"})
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
        meta = self.service.storage.create_session("dut-a", "log", "t", {"device": "FAKE"})
        status, body = self.request("POST", "/api/wait",
                                    {"session_id": meta["session_id"], "pattern": "X",
                                     "timeout_ms": 300})
        self.assertEqual(status, 202)
        task_id = body["result"]["task_id"]
        status, body = self.request("GET", f"/api/tasks/{task_id}", headers={})
        self.assertIn(status, (200,))
        status, body = self.request("GET", "/api/tasks/" + "0" * 32, headers={})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "TASK_NOT_FOUND")

    def test_exports_guard(self):
        status, body = self.request("GET", "/api/exports/..%5C..%5Cwindows.txt", headers={})
        self.assertIn(status, (400, 404))
        status, body = self.request("GET", "/api/exports", headers={})
        self.assertEqual(status, 200)

    def test_events_timeline(self):
        self.register_dut()
        status, body = self.request("GET", "/api/events?dut_id=dut-a", headers={})
        self.assertEqual(status, 200)
        types = [e["type"] for e in body["result"]["events"]]
        self.assertIn("dut.registered", types)


if __name__ == "__main__":
    unittest.main()
