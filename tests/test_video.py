"""M2-1：Video 擷取（core/video.py 狀態機、HTTP 路由、MCP 參數驗證）。

Media Foundation 以假模組（FakeMf）取代，不碰實體擷取卡；路由測試用注入的
FakeVideo 驗證 HTTP 契約（fourcc 驗證、X-Frame-* headers、二進位回應）。
"""

from http.client import HTTPConnection
from pathlib import Path
import json
import queue
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(REPO))

from bios_automation import web  # noqa: E402
from bios_automation.core import mf, video  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402
from bios_automation.core.service import Service  # noqa: E402
from bios_automation.web_api import Api  # noqa: E402
import mcp_server  # noqa: E402

MfError = mf.MfError

# 近似 UGREEN HDMI Capture 的格式表（探測實測 159 種，取代表性子集合）
FORMATS_0 = [
    {"index": 0, "fourcc": "YUY2", "width": 1920, "height": 1080, "fps": 60.0},
    {"index": 1, "fourcc": "NV12", "width": 1920, "height": 1080, "fps": 60.0},
    {"index": 2, "fourcc": "MJPG", "width": 2560, "height": 1440, "fps": 30.0},
    {"index": 3, "fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 60.0},
    {"index": 4, "fourcc": "MJPG", "width": 1280, "height": 720, "fps": 30.0},
]
FORMATS_1 = [{"index": 0, "fourcc": "YUY2", "width": 640, "height": 480, "fps": 30.0}]
DEVICES = [{"index": 0, "name": "UGREEN HDMI Capture", "link": "\\\\?\\usb#vid_345f"},
           {"index": 1, "name": "Logitech Webcam C270", "link": "\\\\?\\usb#vid_046d"}]


class FakeStream:
    def __init__(self, fmt, frames=None, fail_after=None):
        self.format = dict(fmt)
        self.q = queue.Queue()
        for frame in (frames or []):
            self.q.put(frame)
        self.fail_after = fail_after
        self.reads = 0
        self.closed = False

    def push(self, frame):
        self.q.put(frame)

    def read(self):
        if self.fail_after is not None and self.reads >= self.fail_after:
            raise MfError("simulated device failure")
        self.reads += 1
        try:
            item = self.q.get(timeout=0.02)
        except queue.Empty:
            return b""
        return b"" if item is None else item

    def close(self):
        self.closed = True
        self.q.put(None)  # wake a blocked read; grab loop exits via stop flag


class FakeMf:
    MfError = MfError

    def __init__(self, available=True, reason="", fail_on_list=False, stream_factory=None):
        self._available = available
        self.reason = reason
        self.fail_on_list = fail_on_list
        self.stream_factory = stream_factory or (lambda index, fmt: FakeStream(fmt))
        self.open_calls = []
        self.format_calls = []
        self.streams = []

    def available(self):
        return self._available

    def unavailable_reason(self):
        return self.reason

    def init_process(self):
        pass

    def ensure_thread_com(self):
        pass

    def uninit_thread_com(self):
        pass

    def list_capture_devices(self):
        if self.fail_on_list:
            raise MfError("enum boom")
        return [dict(d) for d in DEVICES]

    def list_native_formats(self, index):
        self.format_calls.append(index)
        table = {0: FORMATS_0, 1: FORMATS_1}
        if index not in table:
            raise MfError(f"no device {index}")
        return [dict(t) for t in table[index]]

    def open_capture(self, index, fmt):
        self.open_calls.append((index, dict(fmt)))
        stream = self.stream_factory(index, fmt)
        self.streams.append(stream)
        return stream


def frames_payload(count, payload=b"\xff\xd8abc"):
    """Enough frames to clear STARTUP_SKIP_FRAMES: first `count` serve, rest idle."""
    return [payload] * count


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMf()
        patcher = mock.patch.object(video, "mf", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_for(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False


class PickFormatTests(unittest.TestCase):
    def test_prefers_mjpg_capped_at_1080p(self):
        chosen = video.pick_format(FORMATS_0)
        self.assertEqual((chosen["fourcc"], chosen["width"], chosen["height"]),
                         ("MJPG", 1920, 1080))

    def test_requested_size_and_fps_win(self):
        chosen = video.pick_format(FORMATS_0, fourcc="MJPG", width=1280, height=720, fps=30)
        self.assertEqual(chosen["index"], 4)

    def test_requested_fourcc_missing(self):
        with self.assertRaises(ToolError) as ctx:
            video.pick_format(FORMATS_1, fourcc="MJPG")
        self.assertEqual(ctx.exception.code, "VIDEO_FORMAT_UNAVAILABLE")

    def test_any_fourcc_when_not_restricted(self):
        chosen = video.pick_format(FORMATS_1, fourcc="")
        self.assertEqual(chosen["fourcc"], "YUY2")


class UnsupportedTests(ManagerCase):
    def test_unavailable_reports_503(self):
        self.fake._available = False
        self.fake.reason = "no mfplat"
        status = video.VideoManager().status()
        self.assertFalse(status["available"])
        self.assertEqual(status["state"], "closed")
        self.assertEqual(video.VideoManager().devices(), [])
        with self.assertRaises(ToolError) as ctx:
            video.VideoManager().open(index=0)
        self.assertEqual(ctx.exception.code, "VIDEO_UNSUPPORTED")
        self.assertEqual(ctx.exception.http, 503)


class DeviceSelectionTests(ManagerCase):
    def test_no_index_with_two_devices_asks(self):
        mgr = video.VideoManager()
        with self.assertRaises(ToolError) as ctx:
            mgr.open()
        self.assertEqual(ctx.exception.code, "VIDEO_NO_DEVICE")
        self.assertIn("UGREEN", ctx.exception.message)

    def test_name_substring_match(self):
        mgr = video.VideoManager()
        mgr.open(name="ugreen")
        self.addCleanup(mgr.close)
        self.assertEqual(self.fake.open_calls[0][0], 0)

    def test_ambiguous_name(self):
        mgr = video.VideoManager()
        with self.assertRaises(ToolError) as ctx:
            mgr.open(name="a")
        self.assertEqual(ctx.exception.code, "VIDEO_NO_DEVICE")

    def test_bad_index(self):
        mgr = video.VideoManager()
        with self.assertRaises(ToolError) as ctx:
            mgr.open(index=9)
        self.assertEqual(ctx.exception.code, "VIDEO_NO_DEVICE")
        self.assertEqual(ctx.exception.http, 404)

    def test_enum_failure(self):
        self.fake.fail_on_list = True
        with self.assertRaises(ToolError) as ctx:
            video.VideoManager().devices()
        self.assertEqual(ctx.exception.code, "VIDEO_ENUM_FAILED")


class OpenCloseFrameTests(ManagerCase):
    def test_open_then_frame_returns_latest_jpeg(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(5))
        mgr = video.VideoManager()
        status = mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertEqual(status["format"]["fourcc"], "MJPG")
        meta, data = mgr.frame(wait_ms=3000)
        self.assertEqual(data, b"\xff\xd8abc")
        self.assertEqual(meta["format"]["fourcc"], "MJPG")
        # the first STARTUP_SKIP_FRAMES artifacts must not be served
        self.wait_for(lambda: mgr.status()["frames"] >= 2)
        self.assertGreaterEqual(meta["seq"], 1)

    def test_busy_until_closed_and_stream_released(self):
        mgr = video.VideoManager()
        mgr.open(index=0)
        with self.assertRaises(ToolError) as ctx:
            mgr.open(index=1)
        self.assertEqual(ctx.exception.code, "VIDEO_BUSY")
        result = mgr.close()
        self.assertEqual(result["state"], "closed")
        self.assertTrue(self.fake.streams[0].closed)
        mgr.open(index=1, fourcc="YUY2")  # reopen another device now works
        self.addCleanup(mgr.close)

    def test_close_idempotent(self):
        self.assertEqual(video.VideoManager().close()["state"], "closed")

    def test_no_frame_within_wait(self):
        mgr = video.VideoManager()
        mgr.open(index=0)  # FakeStream idle: never produces frames
        self.addCleanup(mgr.close)
        start = time.monotonic()
        with self.assertRaises(ToolError) as ctx:
            mgr.frame(wait_ms=300)
        self.assertEqual(ctx.exception.code, "FRAME_NOT_READY")
        self.assertGreaterEqual(time.monotonic() - start, 0.25)

    def test_frame_before_open(self):
        with self.assertRaises(ToolError) as ctx:
            video.VideoManager().frame()
        self.assertEqual(ctx.exception.code, "VIDEO_NOT_OPEN")

    def test_non_mjpg_rejects_jpeg_request_immediately(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames=frames_payload(4))
        mgr = video.VideoManager()
        mgr.open(index=1, fourcc="YUY2")
        self.addCleanup(mgr.close)
        with self.assertRaises(ToolError) as ctx:
            mgr.frame()
        self.assertEqual(ctx.exception.code, "FRAME_NOT_JPEG")

    def test_device_lost_marks_state(self):
        self.fake.stream_factory = (
            lambda index, fmt: FakeStream(fmt, frames_payload(6), fail_after=4))
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertTrue(self.wait_for(lambda: mgr.status()["state"] == "lost"))
        with self.assertRaises(ToolError) as ctx:
            mgr.frame()
        self.assertEqual(ctx.exception.code, "VIDEO_DEVICE_LOST")
        self.assertIn("simulated", mgr.status()["last_error"])

    def test_ring_caps(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(9))
        mgr = video.VideoManager(ring_frames=2)
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertTrue(self.wait_for(lambda: mgr.status()["frames"] >= 6))
        self.assertTrue(self.wait_for(lambda: mgr.status()["ring_frames"] <= 2))
        self.assertEqual(mgr.status()["frames"], 6)  # 9 minus 3 skipped artifacts

    def test_formats_cached_while_open(self):
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        calls_before = len(self.fake.format_calls)
        rows = mgr.formats(0)
        self.assertEqual(len(self.fake.format_calls), calls_before)
        self.assertTrue(any(r["chosen"] for r in rows))
        self.assertEqual(sum(1 for r in rows if r["chosen"]), 1)


class RouteCase(unittest.TestCase):
    """HTTP 契約測試：以 FakeVideo 注入 Service，不觸碰真實 mf。"""

    class FakeVideo:
        def __init__(self):
            self.state = {"available": True, "state": "closed"}
            self.open_calls = []
            self.format_calls = []

        def status(self):
            return dict(self.state)

        def devices(self):
            return [{"index": 0, "name": "FakeCap", "link": "",
                     "is_open": self.state["state"] != "closed"}]

        def formats(self, index):
            self.format_calls.append(index)
            return [{"index": 0, "fourcc": "MJPG", "width": 1920, "height": 1080,
                     "fps": 60.0, "chosen": False}]

        def open(self, **kw):
            self.open_calls.append(kw)
            self.state = {"available": True, "state": "running", "device_index": 0,
                          "device_name": "FakeCap",
                          "format": {"fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 60.0},
                          "frames": 7, "bytes": 3, "ring_frames": 7, "measured_fps": 59.9,
                          "opened_utc_ms": 0, "first_frame_utc_ms": 0,
                          "last_frame_utc_ms": 0, "last_error": ""}
            return self.status()

        def close(self):
            self.state = {"available": True, "state": "closed"}
            return {"state": "closed"}

        def frame(self, wait_ms=0):
            if self.state["state"] != "running":
                raise ToolError("VIDEO_NOT_OPEN", "尚未開啟擷取裝置。", 409)
            return ({"seq": 7, "captured_utc_ms": 1234, "bytes": 3,
                     "format": {"fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 60.0},
                     "device_index": 0, "device_name": "FakeCap",
                     "frames": 7, "measured_fps": 59.9}, b"\xff\xd8x")

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-video-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.fake = RouteCase.FakeVideo()
        self.service.video = self.fake
        self.server = web.bind_server(0, 8820)
        self.server.hub_origins = web.loopback_origins(8700)
        self.server.api = Api(self.service, {"id": "bios-automation", "version": "0.2.0"}, self.server)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.port = self.server.server_port

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None):
        headers = {"X-Toolbox-Request": "1"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def json_request(self, method, path, body=None):
        resp, data = self.request(method, path, body)
        try:
            return resp.status, json.loads(data.decode("utf-8"))
        except ValueError:
            return resp.status, data

    def test_status_and_devices(self):
        status, body = self.json_request("GET", "/api/video/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["state"], "closed")
        status, body = self.json_request("GET", "/api/video/devices")
        self.assertEqual(body["result"][0]["name"], "FakeCap")
        self.assertFalse(body["result"][0]["is_open"])

    def test_formats(self):
        status, body = self.json_request("GET", "/api/video/formats?index=0")
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.format_calls, [0])
        self.assertEqual(body["result"][0]["fourcc"], "MJPG")

    def test_open_uppercases_fourcc(self):
        status, body = self.json_request("POST", "/api/video/open", {"index": 0, "fourcc": "mjpg"})
        self.assertEqual(status, 201)
        self.assertEqual(self.fake.open_calls[0]["fourcc"], "MJPG")
        self.assertEqual(self.fake.open_calls[0]["index"], 0)
        status, body = self.json_request("GET", "/api/state")
        self.assertTrue(body["result"]["service"]["video_opened"])

    def test_open_rejects_bad_fourcc(self):
        status, body = self.json_request("POST", "/api/video/open", {"fourcc": "jpeg!"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "INVALID_REQUEST")
        self.assertEqual(self.fake.open_calls, [])

    def test_frame_binary_with_provenance_headers(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        resp, data = self.request("GET", "/api/video/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Content-Type"], "image/jpeg")
        self.assertEqual(resp.headers["X-Frame-Seq"], "7")
        self.assertEqual(resp.headers["X-Frame-Captured-Utc-Ms"], "1234")
        self.assertEqual(resp.headers["X-Frame-Format"], "MJPG 1920x1080@60.0")
        self.assertEqual(data, b"\xff\xd8x")

    def test_frame_when_closed_maps_409(self):
        resp, data = self.request("GET", "/api/video/frame")
        self.assertEqual(resp.status, 409)
        self.assertEqual(json.loads(data.decode("utf-8"))["error"]["code"], "VIDEO_NOT_OPEN")

    def test_close(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        status, body = self.json_request("POST", "/api/video/close", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["state"], "closed")
        status, body = self.json_request("GET", "/api/state")
        self.assertFalse(body["result"]["service"]["video_opened"])


class McpSchemaTests(unittest.TestCase):
    def test_new_tools_registered(self):
        names = set(mcp_server.TOOLS)
        for required in ("list_video_devices", "open_video_device", "close_video_device",
                         "video_status", "capture_frame"):
            self.assertIn(required, names)

    def test_validate_open_video_device(self):
        mcp_server.validate_arguments("open_video_device",
                                      {"index": 0, "fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 60})
        with self.assertRaises(mcp_server.DaemonError):
            mcp_server.validate_arguments("open_video_device", {"fps": 29.97})  # 需整數
        with self.assertRaises(mcp_server.DaemonError):
            mcp_server.validate_arguments("open_video_device", {"fourcc": "MJPEG"})
        with self.assertRaises(mcp_server.DaemonError):
            mcp_server.validate_arguments("capture_frame", {"wait_ms": 20000})

    def test_frame_payload_shape(self):
        frame = mcp_server.FrameResult({"seq": "7"}, b"\xff\xd8abc", "image/jpeg")
        payload = mcp_server.frame_payload(frame)
        self.assertEqual(payload["content"][0]["type"], "image")
        self.assertEqual(payload["content"][0]["mimeType"], "image/jpeg")
        import base64
        self.assertEqual(base64.b64decode(payload["content"][0]["data"]), b"\xff\xd8abc")
        self.assertEqual(json.loads(payload["content"][1]["text"])["seq"], "7")


class ReadSampleFlagTests(unittest.TestCase):
    """回歸：ReadSample 的 flags 是 ctypes c_ulong，位運算必須取 .value。
    實機 grab 執行緒曾在 `flags & READERF_ERROR` 拋 TypeError（c_ulong & int），
    FakeMf 走 video 層模擬蓋不到這裡，故直接打桩 mf._call。"""

    def _read_with_flags(self, flag_value):
        class Ref:
            """Stand-in for ctypes byref(): read back the caller's c_* object."""
            def __init__(self, obj):
                self.contents = obj

        def fake_call(this, index, argtypes=(), restype=None):
            self.assertEqual(index, 9)  # IMFSourceReader.ReadSample 槽位

            def read_sample(reader, stream, ctrl, p_actual, p_flags, p_ts, p_sample):
                p_actual.contents.value = 0
                p_flags.contents.value = flag_value
                return 0  # S_OK；p_sample 保持 NULL
            return read_sample

        stream = mf.CaptureStream(dlls={}, reader=None, source=None, fmt={})
        with mock.patch.object(mf, "_call", fake_call), \
                mock.patch.object(mf, "byref", Ref):
            return stream.read()

    def test_error_flag_raises_mferror(self):
        with self.assertRaises(mf.MfError):
            self._read_with_flags(mf.READERF_ERROR)

    def test_endofstream_flag_raises_mferror(self):
        with self.assertRaises(mf.MfError):
            self._read_with_flags(mf.READERF_ENDOFSTREAM)

    def test_plain_flag_without_sample_returns_empty(self):
        self.assertEqual(self._read_with_flags(0), b"")


if __name__ == "__main__":
    unittest.main()
