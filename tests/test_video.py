"""M2-1：Video 擷取（core/video.py 狀態機、HTTP 路由、MCP 參數驗證）。

Media Foundation 以假模組（FakeMf）取代，不碰實體擷取卡；路由測試用注入的
FakeVideo 驗證 HTTP 契約（fourcc 驗證、X-Frame-* headers、二進位回應）。
"""

from http.client import HTTPConnection
from pathlib import Path
import json
import queue
import shutil
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(REPO))

from kvm_scope import web  # noqa: E402
from kvm_scope.core import mf, video  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.framediff import FrameDiff  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from kvm_scope.web_api import Api  # noqa: E402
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
    def __init__(self, fmt, frames=None, fail_after=None, hang_after=None):
        self.format = dict(fmt)
        self.q = queue.Queue()
        for frame in (frames or []):
            self.q.put(frame)
        self.fail_after = fail_after
        # hang_after: from that read on, block like a sync ReadSample in a
        # dying UVC driver (HDMI source unplugged) until shutdown() is called.
        self.hang_after = hang_after
        self.hanging = threading.Event()
        self._unblock = threading.Event()
        self.shutdown_calls = 0
        self.reads = 0
        self.closed = False

    def push(self, frame):
        self.q.put(frame)

    def read(self):
        if self.fail_after is not None and self.reads >= self.fail_after:
            raise MfError("simulated device failure")
        if (self.hang_after is not None and self.reads >= self.hang_after
                and not self._unblock.is_set()):
            self.hanging.set()
            self._unblock.wait()  # like ReadSample that never returns
            raise MfError("ReadSample 失敗：HRESULT 0xC00D36B5")
        self.reads += 1
        try:
            item = self.q.get(timeout=0.02)
        except queue.Empty:
            return b""
        return b"" if item is None else item

    def shutdown(self):
        # IMFMediaSource::Shutdown: unblocks the wedged read (MF_E_SHUTDOWN)
        self.shutdown_calls += 1
        self._unblock.set()

    def close(self):
        self.closed = True
        self._unblock.set()  # wake a hanging read so the thread can exit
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

    def open_capture(self, index, fmt=None, picker=None):
        native = self.list_native_formats(index)
        chosen = picker(native) if picker is not None else fmt
        self.open_calls.append((index, dict(chosen)))
        stream = self.stream_factory(index, chosen)
        stream.formats = native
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
        grace = mock.patch.object(video.VideoManager, "TEARDOWN_GRACE_SEC", 0.0)
        grace.start()
        self.addCleanup(grace.stop)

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

    def test_reopen_same_format_is_idempotent(self):
        # UI auto-open ticking while the device already streams the very
        # settings it would pick: no-op, the driver is never touched again.
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        st = mgr.open(index=0)
        self.assertEqual(st["state"], "starting")
        self.assertEqual(len(self.fake.open_calls), 1)

    def test_reopen_different_format_still_busy(self):
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        with self.assertRaises(ToolError) as ctx:
            mgr.open(index=0, width=1280, height=720, fps=30)
        self.assertEqual(ctx.exception.code, "VIDEO_BUSY")
        self.assertEqual(len(self.fake.open_calls), 1)

    def test_open_activates_device_once(self):
        # 2.1: opening must not be a close->open on itself. formats() used to
        # activate the device to list formats, then open_capture() activated it
        # again -> one open = two enumerations (the driver buffer-pile-up
        # trigger). open_capture now enumerates native formats AND picks in a
        # single activation, so a bare open triggers exactly one each.
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertEqual(len(self.fake.open_calls), 1)
        self.assertEqual(len(self.fake.format_calls), 1)

    def test_orphan_released_when_thread_later_unwinds(self):
        # 2.2: a close() forced to ORPHAN (driver stuck, Shutdown ignored) must
        # not leak the pipeline forever. The grab thread owns the COM apartment;
        # once the driver finally unwinds its ReadSample, that thread tears the
        # pipeline down itself.
        class UninterruptibleStream(FakeStream):
            def read(self):
                self.hanging.set()
                self._unblock.wait(5)   # like ReadSample stuck in a dying driver
                raise MfError("ReadSample 失敗：HRESULT 0xC00D36B5")

            def shutdown(self):
                self.shutdown_calls += 1  # driver ignores Shutdown: no unblock

        self.fake.stream_factory = lambda index, fmt: UninterruptibleStream(fmt)
        with mock.patch.object(video, "JOIN_TIMEOUT_SEC", 0.2):
            mgr = video.VideoManager()
            mgr.open(index=0)
            stream = self.fake.streams[0]
            self.assertTrue(self.wait_for(lambda: stream.hanging.is_set()))
            out = mgr.close()
        self.assertEqual(out["state"], "abandoned")
        self.assertFalse(stream.closed)   # close() must not release a live thread
        stream._unblock.set()             # the driver finally frees the device
        self.assertTrue(self.wait_for(lambda: stream.closed, timeout=3.0))

    def test_open_waits_teardown_grace_after_close(self):
        # UVC drivers need quiet time between close and re-open (2026-12
        # driver buffer pile-up): open serializes itself against it.
        mgr = video.VideoManager()
        mgr.TEARDOWN_GRACE_SEC = 0.3
        mgr.open(index=0)
        mgr.close()
        start = time.monotonic()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertGreaterEqual(time.monotonic() - start, 0.25)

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

    def test_worker_error_before_the_first_frame_is_not_stuck_starting(self):
        class Refusing(FakeStream):
            def read(self):
                raise ToolError("VIDEO_FORMAT", "the worker refused the format", 500)
        self.fake.stream_factory = lambda index, fmt: Refusing(fmt, frames_payload(1))
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertTrue(self.wait_for(lambda: mgr.status()["state"] == "lost"))
        self.assertIn("refused", mgr.status()["last_error"])

    def test_a_bug_in_the_grab_thread_is_reported(self):
        class Broken(FakeStream):
            def read(self):
                raise KeyError("oops")
        self.fake.stream_factory = lambda index, fmt: Broken(fmt, frames_payload(1))
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertTrue(self.wait_for(lambda: mgr.status()["state"] == "lost"))
        self.assertIn("KeyError", mgr.status()["last_error"])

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

    def test_closed_formats_come_from_last_open_without_activation(self):
        mgr = video.VideoManager()
        self.assertEqual(mgr.formats(0), [])          # never opened: no activation
        self.assertEqual(self.fake.format_calls, [])
        mgr.open(index=0)
        mgr.close()
        calls = len(self.fake.format_calls)
        rows = mgr.formats(0)
        self.assertTrue(rows)
        self.assertEqual(len(self.fake.format_calls), calls)  # cache, no driver access
        self.assertFalse(any(r["chosen"] for r in rows))

    def test_close_reason_reported_until_next_open(self):
        mgr = video.VideoManager()
        mgr.open(index=0)
        mgr.close(reason="記憶體保護自動關閉：x")
        self.assertEqual(mgr.status()["last_stop"]["reason"], "記憶體保護自動關閉：x")
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertNotIn("last_stop", mgr.status())
        mgr.close()
        self.assertNotIn("last_stop", mgr.status())  # the operator's own close

    def test_wait_frame_streams_then_times_out(self):
        # MJPEG 串流的底層等待：只回「比 after_seq 新」的影格，
        # 沒有新影格／裝置已關 → None（串流端決定續等或收工）。
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(4))
        mgr = video.VideoManager()
        mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertTrue(self.wait_for(lambda: mgr.status()["frames"] >= 1))
        out = mgr.wait_frame(after_seq=0, timeout=2.0)
        self.assertIsNotNone(out)
        meta, jpeg = out
        self.assertEqual(meta["seq"], 1)  # 4 送 3 跳（STARTUP_SKIP_FRAMES）
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertIsNone(mgr.wait_frame(after_seq=meta["seq"], timeout=0.3))
        mgr.close()
        self.assertIsNone(mgr.wait_frame(after_seq=0, timeout=0.3))

    def test_close_unblocks_wedged_readsample(self):
        # HDMI 源被拔掉時 UVC 驅動永不返回：close() 必須下發
        # IMFMediaSource::Shutdown 逼 ReadSample 返回，裝置才真的釋放
        # （修前：卡 closing 只能重啟 daemon）。
        with mock.patch.object(video, "JOIN_TIMEOUT_SEC", 0.3):
            self.fake.stream_factory = (
                lambda index, fmt: FakeStream(fmt, frames_payload(3), hang_after=3))
            mgr = video.VideoManager()
            mgr.open(index=0)
            stream = self.fake.streams[0]
            self.assertTrue(self.wait_for(lambda: stream.hanging.is_set()))
            out = mgr.close()
            self.assertEqual(out, {"state": "closed"})
        self.assertEqual(stream.shutdown_calls, 1)
        self.assertTrue(stream.closed)
        self.assertEqual(mgr.status()["state"], "closed")

    def test_close_survives_hung_shutdown(self):
        # 最壞情況：驅動死到連 Shutdown 都不返回。close() 仍必須返回
        # （best-effort helper 執行緒）並孤離工作讓 daemon 恢復可用，
        # 不能把 daemon 的 shutdown 路徑一起拖死。
        class DeadStream(FakeStream):
            def shutdown(self):
                self.shutdown_calls += 1
                time.sleep(10)  # 驅動鎖被卡死的 ReadSample 持有

        with mock.patch.object(video, "JOIN_TIMEOUT_SEC", 0.2):
            self.fake.stream_factory = lambda index, fmt: DeadStream(fmt, hang_after=0)
            mgr = video.VideoManager()
            mgr.open(index=0)
            stream = self.fake.streams[0]
            self.assertTrue(self.wait_for(lambda: stream.hanging.is_set()))
            start = time.monotonic()
            out = mgr.close()
            elapsed = time.monotonic() - start
        # 放不掉 → 孤離釋放：daemon 立即可用（不可再卡 closing 等重啟）
        self.assertEqual(out["state"], "abandoned")
        self.assertEqual(out["abandoned_sessions"], 1)
        self.assertLess(elapsed, 3.5)  # 0.2 join + min(2, hung shutdown) + 0.2
        self.assertFalse(stream.closed)  # COM 未釋放（執行緒還在用，進程級洩漏）
        self.assertEqual(mgr.status()["state"], "closed")
        self.assertEqual(mgr.status()["abandoned_sessions"], 1)
        # 孤離後可重試開啟（換正常流）：video 功能不再被單次卡死永久鎖死
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(4))
        st = mgr.open(index=0)
        self.addCleanup(mgr.close)
        self.assertIn(st["state"], ("starting", "running"))

    def test_closing_state_during_hung_close(self):
        # 關閉進行中（最長 ~6s）：status 必須報 closing（不是繼續 running），
        # frame() 快速失敗 VIDEO_CLOSING，不供將死 session 的舊影格。
        class DeadStream(FakeStream):
            def shutdown(self):
                self.shutdown_calls += 1
                time.sleep(10)

        with mock.patch.object(video, "JOIN_TIMEOUT_SEC", 0.3):
            self.fake.stream_factory = lambda index, fmt: DeadStream(fmt, hang_after=0)
            mgr = video.VideoManager()
            mgr.open(index=0)
            stream = self.fake.streams[0]
            self.assertTrue(self.wait_for(lambda: stream.hanging.is_set()))
            t = threading.Thread(target=mgr.close)
            t.start()
            self.addCleanup(t.join, 15)
            self.assertTrue(self.wait_for(
                lambda: mgr.status()["state"] == "closing", timeout=2.0))
            with self.assertRaises(ToolError) as ctx:
                mgr.frame()
            self.assertEqual(ctx.exception.code, "VIDEO_CLOSING")
            t.join(15)
        self.assertEqual(mgr.status()["state"], "closed")

    def test_concurrent_close_orphans_only_once(self):
        # 兩個 close 並行（UI 連點＋MCP 各發一次）：只能有一次 abandoned
        # 計數；後完成者發現 session 已不屬於自己時必須不動新狀態。
        class DeadStream(FakeStream):
            def shutdown(self):
                self.shutdown_calls += 1
                time.sleep(10)

        with mock.patch.object(video, "JOIN_TIMEOUT_SEC", 0.2):
            self.fake.stream_factory = lambda index, fmt: DeadStream(fmt, hang_after=0)
            mgr = video.VideoManager()
            mgr.open(index=0)
            stream = self.fake.streams[0]
            self.assertTrue(self.wait_for(lambda: stream.hanging.is_set()))
            outs = []
            threads = [threading.Thread(target=lambda: outs.append(mgr.close()))
                       for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(15)
        self.assertEqual(sorted(o["state"] for o in outs), ["abandoned", "closed"])
        self.assertEqual(mgr.status()["abandoned_sessions"], 1)
        # 2026-12 review: exactly ONE Shutdown helper per wedged session -- the
        # loser must not spawn a second killer that nobody joins before the
        # reap janitor Releases.
        self.assertEqual(stream.shutdown_calls, 1)


class KeepOpenTests(ManagerCase):
    """「開著」就要一直開著：斷了自己接回來，只有按關閉才停（2026-12-17 使用者回報）。"""

    def setUp(self):
        super().setUp()
        for name, value in (("KEEPER_TICK_SEC", 0.02), ("RETRY_SEC", (0.02,)),
                            ("STALL_SEC", (0.3,))):
            p = mock.patch.object(video.VideoManager, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.mgr = video.VideoManager()
        self.addCleanup(self.mgr.close)

    def dies_once(self, index, fmt):
        return FakeStream(fmt, frames_payload(6), fail_after=None if self.fake.streams else 4)

    def test_lost_capture_comes_back_and_numbers_go_on(self):
        self.fake.stream_factory = self.dies_once
        self.mgr.open(index=0)
        self.assertTrue(self.wait_for(lambda: self.mgr.status()["reopens"] == 1))
        self.assertTrue(self.wait_for(lambda: self.mgr.status()["state"] == "running"))
        self.assertTrue(self.fake.streams[0].closed)
        out = self.mgr.wait_frame(after_seq=1, timeout=2.0)   # 舊觀眾手上的編號仍然有效
        self.assertGreater(out[0]["seq"], 1)

    def test_replugged_card_is_found_at_its_new_index(self):
        self.fake.stream_factory = self.dies_once
        rows = [dict(d) for d in DEVICES]
        with mock.patch.object(self.fake, "list_capture_devices", lambda: [dict(r) for r in rows]):
            self.mgr.open(index=0)
            rows[:] = []                                       # 拔掉
            self.assertTrue(self.wait_for(lambda: self.mgr.status()["state"] == "reconnecting"))
            with self.assertRaises(ToolError) as ctx:
                self.mgr.frame()
            self.assertEqual(ctx.exception.code, "VIDEO_DEVICE_LOST")
            rows[:] = [dict(DEVICES[1], index=0), dict(DEVICES[0], index=1)]
            with mock.patch.object(self.fake, "list_native_formats",
                                   lambda index: [dict(t) for t in FORMATS_0]):
                self.assertTrue(self.wait_for(lambda: self.mgr.status()["state"] == "running"))
            self.assertEqual(self.mgr.status()["device_index"], 1)

    def test_close_ends_the_retrying(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, fail_after=0)
        self.mgr.open(index=0)
        self.assertTrue(self.wait_for(lambda: len(self.fake.open_calls) >= 3))
        self.mgr.close()
        self.assertEqual(self.mgr.status()["state"], "closed")
        self.assertTrue(self.wait_for(lambda: self.mgr._keeper is None))
        opened = len(self.fake.open_calls)
        time.sleep(0.2)
        self.assertEqual(len(self.fake.open_calls), opened)

    def test_memory_guard_close_is_final_too(self):
        self.mgr.open(index=0)
        self.mgr.close(reason="記憶體保護")
        time.sleep(0.2)
        self.assertEqual(self.mgr.status()["state"], "closed")
        self.assertEqual(self.mgr.status()["last_stop"]["reason"], "記憶體保護")

    def test_silent_device_is_reopened_only_with_a_worker(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(6))
        self.mgr.open(index=0)
        time.sleep(0.6)
        self.assertEqual(len(self.fake.open_calls), 1)         # 同行程：不碰驅動
        self.mgr.close()
        with mock.patch.object(video, "use_worker", lambda: True), \
                mock.patch.object(video.video_worker, "open_capture",
                                  lambda index, **kw: self.fake.open_capture(
                                      index, picker=lambda native: native[3])):
            self.mgr.open(index=0)
            self.assertTrue(self.wait_for(lambda: self.mgr.status()["reopens"] >= 1))
            self.mgr.close()

    def test_measured_fps_drops_to_zero_when_frames_stop(self):
        with mock.patch.object(video.VideoManager, "FPS_SILENT_SEC", 0.3):
            self.mgr.open(index=0)
            for _ in range(12):
                self.fake.streams[0].push(b"\xff\xd8abc")
                time.sleep(0.03)
            self.assertGreater(self.mgr.status()["measured_fps"], 0)
            self.assertTrue(self.wait_for(lambda: self.mgr.status()["measured_fps"] == 0))


class WorkerModeTests(ManagerCase):
    """V2：串流走子程序時，VideoManager 用 video_worker 開、關時先結束子程序。"""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(video, "use_worker", lambda: True)
        p.start()
        self.addCleanup(p.stop)
        self.worker_calls = []

        def fake_worker_open(index, fourcc="MJPG", width=0, height=0, fps=0, quality=0):
            self.worker_calls.append((index, fourcc, width, height, fps, quality))
            stream = self.fake.open_capture(index, picker=lambda native: video.pick_format(
                native, fourcc=fourcc, width=width, height=height, fps=fps))
            if fourcc in video.video_worker.ENCODE_FOURCCS:  # V3: worker encodes to JPEG
                stream.format = dict(stream.format, jpeg=True, quality=quality or 92)
            stream.pid = 4242
            stream.stats = {"encode_ms": 12.5}
            return stream
        p2 = mock.patch.object(video.video_worker, "open_capture", fake_worker_open)
        p2.start()
        self.addCleanup(p2.stop)
        p3 = mock.patch.object(video.video_worker, "list_native_formats",
                               lambda index: self.fake.list_native_formats(index))
        p3.start()
        self.addCleanup(p3.stop)

    def test_open_uses_worker_and_reports_pid(self):
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(6))
        mgr = video.VideoManager()
        out = mgr.open(index=0)
        self.assertEqual(len(self.worker_calls), 1)
        self.assertEqual(out["worker_pid"], 4242)
        self.assertTrue(self.wait_for(lambda: mgr.status()["frames"] >= 1))
        self.assertEqual(mgr.close(), {"state": "closed"})

    def test_close_ends_worker_first_even_when_read_blocks(self):
        # 子程序沒有影格（HDMI 無訊號）：讀取卡在 pipe 上；關閉要先結束子程序
        # 讓讀取立刻返回，不需要 Shutdown helper，也不會變成 abandoned/lost。
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, hang_after=0)
        mgr = video.VideoManager()
        mgr.open(index=0)
        stream = self.fake.streams[-1]
        self.assertTrue(stream.hanging.wait(2.0))
        t0 = time.monotonic()
        out = mgr.close()
        self.assertEqual(out, {"state": "closed"})
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertTrue(stream.closed)
        self.assertEqual(stream.shutdown_calls, 0)
        self.assertEqual(mgr.status()["abandoned_sessions"], 0)
        self.assertEqual(mgr.status()["state"], "closed")

    def test_nv12_high_quality_mode_serves_jpeg(self):
        nv12 = {"index": 9, "fourcc": "NV12", "width": 1920, "height": 1080, "fps": 60.0}
        self.fake.stream_factory = lambda index, fmt: FakeStream(fmt, frames_payload(6))
        orig = self.fake.list_native_formats
        self.fake.list_native_formats = lambda index: orig(index) + [dict(nv12)]
        mgr = video.VideoManager()
        out = mgr.open(index=0, fourcc="NV12", quality=95)
        self.assertEqual(self.worker_calls[-1][1], "NV12")
        self.assertEqual(self.worker_calls[-1][5], 95)
        self.assertTrue(out["format"]["jpeg"])
        self.assertEqual(out["encoder"], {"encode_ms": 12.5})
        meta, data = mgr.frame(wait_ms=2000)  # NV12 session still serves JPEG frames
        self.assertTrue(data)
        mgr.close()

    def test_nv12_refused_without_worker(self):
        with mock.patch.object(video, "use_worker", lambda: False):
            mgr = video.VideoManager()
            with self.assertRaises(ToolError) as ctx:
                mgr.open(index=0, fourcc="NV12")
        self.assertEqual(ctx.exception.code, "VIDEO_ENCODE_UNAVAILABLE")

    def test_formats_refresh_goes_through_worker(self):
        mgr = video.VideoManager()
        rows = mgr.formats(1, refresh=True)
        self.assertTrue(rows)
        self.assertEqual(self.fake.format_calls, [1])


class PacedVideo:
    """會一口氣不停給影格的假管理元件：只有源源不絕才看得出 fps 有沒有被節流。"""

    FRAME = b"\xff\xd8" + b"p" * 64

    def __init__(self, cadence=0.005):
        self.cadence = cadence          # 5 ms → 約 200 fps，比任何節流目標都快
        self.seq = 0

    def _fmt(self):
        return {"fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 200.0}

    def status(self):
        return {"available": True, "state": "running", "device_index": 0,
                "device_name": "PacedCap", "format": self._fmt(),
                "frames": self.seq, "measured_fps": 200.0, "last_error": ""}

    def wait_frame(self, after_seq=0, timeout=1.0):
        time.sleep(self.cadence)
        self.seq += 1
        return ({"seq": self.seq, "captured_utc_ms": int(time.time() * 1000),
                 "bytes": len(self.FRAME), "format": self._fmt(), "device_index": 0,
                 "device_name": "PacedCap", "frames": self.seq,
                 "measured_fps": 200.0}, self.FRAME)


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

        def formats(self, index, refresh=False):
            self.format_calls.append(index)
            self.refresh_args = getattr(self, "refresh_args", []) + [refresh]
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

        def wait_frame(self, after_seq=0, timeout=1.0):
            if self.state["state"] != "running" or after_seq >= 7:
                # Really wait, like the manager does: returning at once made each
                # stream left open by a test spin a core and starve later tests.
                time.sleep(min(timeout, 0.1))
                return None
            return self.frame(0)

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-video-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.fake = RouteCase.FakeVideo()
        self.service.video = self.fake
        self.server = web.bind_server(0, 8820)
        self.server.hub_origins = web.loopback_origins(8700)
        self.server.api = Api(self.service, {"id": "kvm-scope", "version": "0.2.0"}, self.server)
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
        self.assertIs(body["result"]["ocr_installed"], False)     # scratch data folder has none
        status, body = self.json_request("GET", "/api/video/devices")
        self.assertEqual(body["result"][0]["name"], "FakeCap")
        self.assertFalse(body["result"][0]["is_open"])

    def test_formats(self):
        # Plain GET = cache read; refresh=1 = explicit enumeration (the manager
        # decides whether the driver is touched; see ManagerCase tests).
        status, body = self.json_request("GET", "/api/video/formats?index=0")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"][0]["fourcc"], "MJPG")
        status, body = self.json_request("GET", "/api/video/formats?index=0&refresh=1")
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.format_calls, [0, 0])
        self.assertEqual(self.fake.refresh_args, [False, True])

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

    def test_stream_requires_running(self):
        status, body = self.json_request("GET", "/api/video/stream")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "VIDEO_NOT_RUNNING")

    def test_stream_rejects_non_mjpg(self):
        # 非 MJPG（YUY2/NV12 原始影格）沒有可直通的 JPEG：必須在入口 409，
        # 不能讓 serve_mjpeg 對 wait_frame==None 空轉燒 CPU。
        self.json_request("POST", "/api/video/open", {"index": 0})
        self.fake.state["format"] = {"fourcc": "YUY2", "width": 1280,
                                     "height": 720, "fps": 30.0}
        status, body = self.json_request("GET", "/api/video/stream")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "FRAME_NOT_JPEG")

    def test_stream_accepts_nv12_encoded_to_jpeg(self):
        # V3：NV12 由子程序壓成 JPEG（format.jpeg=True）→ 串流要放行
        self.json_request("POST", "/api/video/open", {"index": 0})
        self.fake.state["format"] = {"fourcc": "NV12", "width": 1920, "height": 1080,
                                     "fps": 60.0, "jpeg": True, "quality": 92}
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(f"GET /api/video/stream HTTP/1.1\r\nHost: 127.0.0.1:{self.port}"
                      f"\r\nConnection: close\r\n\r\n".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                block = s.recv(512)
                if not block:
                    break
                head += block
            self.assertIn(b" 200 ", head.split(b"\r\n\r\n", 1)[0])

    def test_stream_serves_mjpeg_parts(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(f"GET /api/video/stream HTTP/1.1\r\nHost: 127.0.0.1:{self.port}"
                      f"\r\nConnection: close\r\n\r\n".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                block = s.recv(512)
                if not block:
                    break
                head += block
            header_part, body = head.split(b"\r\n\r\n", 1)
            self.assertIn(b" 200 ", header_part)
            self.assertIn(b"multipart/x-mixed-replace; boundary=vbframe", header_part)
            # the first part may already ride along in the same TCP segment
            while b"\xff\xd8x" not in body and len(body) < 8192:
                block = s.recv(256)
                if not block:
                    break
                body += block
            self.assertIn(b"--vbframe\r\n", body)
            self.assertIn(b"Content-Type: image/jpeg\r\n", body)
            self.assertIn(b"Content-Length: 3\r\n\r\n\xff\xd8x", body)

    def stream_window(self, path, seconds):
        """讀串流 seconds 秒，回傳 (回應標頭, 影格本體)。結尾由逾時或關線決定。"""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}"
                      f"\r\nConnection: close\r\n\r\n".encode())
            s.settimeout(seconds)
            head, data = b"", b""
            end = time.perf_counter() + seconds
            while time.perf_counter() < end:
                try:
                    block = s.recv(262144)
                except socket.timeout:
                    break
                if not block:
                    break
                data += block
                if not head and b"\r\n\r\n" in data:
                    head, _, data = data.partition(b"\r\n\r\n")
            return head, data

    def test_stream_parts_carry_timing_headers(self):
        # 頁面要能把延遲報成數字，每張影格就必須帶著自己的擷取時刻出來；
        # 少了它，「看起來很慢」只能靠感覺。
        self.json_request("POST", "/api/video/open", {"index": 0})
        _head, body = self.stream_window("/api/video/stream", 0.5)
        self.assertIn(b"--vbframe\r\n", body)
        self.assertIn(b"X-Frame-Seq: 7\r\n", body)
        self.assertIn(b"X-Captured-Utc-Ms: 1234\r\n", body)

    def test_stream_rejects_bad_fps(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        for bad in ("0", "-1", "999", "abc"):
            status, body = self.json_request("GET", f"/api/video/stream?fps={bad}")
            self.assertEqual(status, 400, bad)
            self.assertEqual(body["error"]["code"], "INVALID_REQUEST")
        # 不節流是「不帶參數」，不是 fps=0
        head, _body = self.stream_window("/api/video/stream", 0.3)
        self.assertIn(b" 200 ", head.split(b"\r\n\r\n", 1)[0])

    def test_stream_fps_paces_the_sender(self):
        # 節流時被丟掉的一定是較舊的影格：下一個 wait_frame 只會給更新的一張，
        # 所以送出端不會變成舊影格堆積的地方。判斷用比值：整套測試在跑的時候
        # 「半秒送得出幾張」本身會抖，但「有節流比沒節流少很多」不會。
        self.service.video = PacedVideo()
        _h, fast = self.stream_window("/api/video/stream", 0.6)
        _h, paced = self.stream_window("/api/video/stream?fps=5", 0.6)
        n_fast, n_paced = fast.count(b"--vbframe"), paced.count(b"--vbframe")
        self.assertGreaterEqual(n_fast, 8, f"不節流時應該盡量送（{n_fast} 張）")
        self.assertLessEqual(n_paced, 6, f"fps=5 在 0.6 秒內不該超過 4 張（{n_paced} 張）")
        self.assertGreater(n_fast, 3 * n_paced, "fps=5 應該明顯比不節流少")

    def test_frame_binary_with_provenance_headers(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        resp, data = self.request("GET", "/api/video/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Content-Type"], "image/jpeg")
        self.assertEqual(resp.headers["X-Frame-Seq"], "7")
        self.assertEqual(resp.headers["X-Frame-Captured-Utc-Ms"], "1234")
        self.assertEqual(resp.headers["X-Frame-Format"], "MJPG 1920x1080@60.0")
        self.assertEqual(data, b"\xff\xd8x")

    def test_frame_since_skips_the_picture_when_nothing_changed(self):
        self.json_request("POST", "/api/video/open", {"index": 0})
        looks = {"now": bytes(160)}
        self.service.framediff = FrameDiff(lambda jpeg: (64, 40, 16, 10, looks["now"]))
        resp, data = self.request("GET", "/api/video/frame?since=0")       # first look
        self.assertEqual((resp.headers["Content-Type"], data), ("image/jpeg", b"\xff\xd8x"))
        status, body = self.json_request("GET", "/api/video/frame?since=7")
        self.assertEqual((status, body["result"]["changed"], body["result"]["seq"]), (200, False, 7))
        looks["now"] = bytes(159) + b"\xff"
        resp, data = self.request("GET", "/api/video/frame?since=7")
        self.assertEqual(data, b"\xff\xd8x")
        self.assertEqual(json.loads(resp.headers["X-Frame-Diff"])["boxes"], [[0, 0, 64, 40]])
        # a frame we never served cannot vouch for anything
        resp, data = self.request("GET", "/api/video/frame?since=999")
        self.assertEqual(json.loads(resp.headers["X-Frame-Diff"])["reason"], "unknown_frame")
        status, _body = self.json_request("GET", "/api/video/frame?since=7&ignore=1,2,3")
        self.assertEqual(status, 400)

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


class FrameDiffTests(unittest.TestCase):
    """灰階小圖 32x32，一點代表畫面 4x4。"""

    def check(self, old, new, ignore=()):
        shots = iter((old, new))
        diff = FrameDiff(lambda _jpeg: next(shots))
        diff.check(1, b"")
        return diff.check(2, b"", 1, ignore)

    @staticmethod
    def shot(**pixels):
        data = bytearray(32 * 32)
        for at, value in pixels.items():
            x, y = (int(n) for n in at[1:].split("_"))
            data[y * 32 + x] = value
        return 128, 128, 32, 32, bytes(data)

    def test_noise_is_not_a_change_but_one_clear_pixel_is(self):
        self.assertFalse(self.check(self.shot(), self.shot(p3_3=12, p20_9=8))["changed"])
        self.assertEqual(self.check(self.shot(), self.shot(p20_3=40))["boxes"], [[64, 0, 64, 64]])

    def test_ignored_rectangle_hides_only_what_is_fully_inside(self):
        self.assertFalse(self.check(self.shot(), self.shot(p20_3=40), [(80, 12, 4, 4)])["changed"])
        self.assertTrue(self.check(self.shot(), self.shot(p20_3=40), [(81, 12, 4, 4)])["changed"])
        self.assertTrue(self.check(self.shot(), self.shot(p20_3=40, p21_3=40), [(80, 12, 4, 4)])["changed"])

    def test_touching_cells_become_one_box(self):
        self.assertEqual(self.check(self.shot(), self.shot(p1_1=99, p30_30=99))["boxes"],
                         [[0, 0, 128, 128]])

    def test_every_doubt_counts_as_changed(self):
        self.assertEqual(self.check(self.shot(), (64, 64, 16, 16, bytes(256)))["reason"], "size_changed")

        def broken(_jpeg):
            raise OSError("no decoder")
        result = FrameDiff(broken).check(1, b"", 1)
        self.assertTrue(result["changed"])
        self.assertIn("no decoder", result["reason"])


class McpFrameSinceTests(unittest.TestCase):
    class Daemon:
        def __init__(self, *answer):
            self.answer, self.params = answer, None

        def get_bytes(self, _path, params=None):
            self.params = params
            return self.answer

    def capture(self, *answer, **kwargs):
        tools = mcp_server.Server.__new__(mcp_server.Server)
        tools.daemon = self.Daemon(*answer)
        return tools.tool_capture_frame(**kwargs), tools.daemon.params

    def test_unchanged_has_no_image(self):
        out, params = self.capture("application/json; charset=utf-8",
                                   b'{"ok":true,"result":{"changed":false,"seq":9}}', {},
                                   since=7, ignore=[[1, 2, 3, 4], [5, 6, 7, 8]])
        self.assertEqual(out, {"changed": False, "seq": 9})
        self.assertEqual(params, {"since": 7, "ignore": "1,2,3,4;5,6,7,8"})

    def test_changed_tells_where(self):
        out, _ = self.capture("image/jpeg", b"x", {"x-frame-seq": "9", "x-frame-diff":
                              '{"changed": true, "boxes": [[0, 0, 64, 64]], "reason": null}'}, since=7)
        self.assertEqual((out.meta["changed"], out.meta["changed_boxes"]), (True, [[0, 0, 64, 64]]))

    def test_older_service_still_returns_the_picture(self):
        out, _ = self.capture("image/jpeg", b"x", {"x-frame-seq": "9"}, since=7)
        self.assertNotIn("changed", out.meta)

    def test_ignore_is_validated(self):
        mcp_server.validate_arguments("capture_frame", {"since": 3, "ignore": [[0, 0, 10, 10]]})
        for bad in ([[0, 0, 10]], [0, 0, 10, 10], [[0, 0, -1, 10]], [["0", 0, 1, 1]]):
            with self.assertRaises(mcp_server.DaemonError):
                mcp_server.validate_arguments("capture_frame", {"ignore": bad})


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


class SourceShutdownTests(unittest.TestCase):
    """CaptureStream.shutdown → IMFMediaSource::Shutdown。vtable 依 mfidl.h：
    IUnknown 0-2 ＋ IMFMediaEventGenerator 3-7 ＋ IMFMediaSource 由 8 起
    （GetCharacteristics 8, CreatePresentationDescriptor 9, Start 10,
    Stop 11, Pause 12, Shutdown 13）；BeginSequence/EndSequence 14/15 是
    Win8 追加在尾部，不是比較新的繼承 → Shutdown 是槽 13。"""

    def test_release_calls_iunknown_release_slot(self):
        # Regression (2026-12-12 commit spike): _release must call vtable
        # index 2 (Release), never 1 (AddRef).
        seen = []
        with mock.patch.object(mf, "_call",
                               lambda obj, index, *a, **k: (lambda this: seen.append(index) or 0)):
            mf._release(0x1234)
            mf._release(None)  # NULL-safe, no call
        self.assertEqual(seen, [2])

    def test_shutdown_calls_media_source_slot(self):
        calls = []

        def fake_call(this, index, argtypes=(), restype=None):
            calls.append((this, index))
            return lambda *a: 0

        stream = mf.CaptureStream(dlls={}, reader=None, source=0x1234, fmt={})
        with mock.patch.object(mf, "_call", fake_call):
            stream.shutdown()
            stream._source = None
            stream.shutdown()  # 已釋放 → 不再打 COM
        self.assertEqual(calls, [(0x1234, 13)])


class CloseTeardownTests(unittest.TestCase):
    """2.3：close() 必須先 IMFMediaSource::Shutdown 再 Release，避免還有
    sample 參考時 reader 未隨最後 Release 關閉 source，讓 UVC source 停在
    started、sample buffer 一直被 commit。"""

    def test_close_shuts_down_then_releases(self):
        calls, releases = [], []

        def fake_call(this, index, argtypes=(), restype=None):
            calls.append((this, index))
            return lambda *a: 0

        stream = mf.CaptureStream(dlls={}, reader=0x100, source=0x1234, fmt={})
        with mock.patch.object(mf, "_call", fake_call), \
                mock.patch.object(mf, "_release", lambda o: releases.append(o)):
            stream.close()
        self.assertEqual(calls, [(0x1234, 13)])           # Shutdown first
        self.assertEqual(releases, [0x100, 0x1234])       # Release reader, source
        self.assertIsNone(stream._reader)
        self.assertIsNone(stream._source)


class ReadSampleReleaseTests(unittest.TestCase):
    """2.4：READERF_ERROR／ENDOFSTREAM 時 reader 仍可能回非 NULL 的 sample，
    每個未釋放的 MJPEG sample = 驅動依 dwMaxVideoFrameBufferSize 配的一顆
    4.15 MB commit buffer。錯誤路徑也必須 Release。"""

    class _Ref:
        def __init__(self, obj):
            self.contents = obj

    def _error_releases_sample(self, flag):
        released = []

        def fake_call(this, index, argtypes=(), restype=None):
            self.assertEqual(index, 9)

            def read_sample(reader, stream, ctrl, p_actual, p_flags, p_ts, p_sample):
                p_flags.contents.value = flag
                p_sample.contents.value = 0xBEEF  # 非 NULL sample
                return 0
            return read_sample

        stream = mf.CaptureStream(dlls={}, reader=0x1, source=None, fmt={})
        with mock.patch.object(mf, "_call", fake_call), \
                mock.patch.object(mf, "byref", ReadSampleReleaseTests._Ref), \
                mock.patch.object(mf, "_release", released.append):
            with self.assertRaises(mf.MfError):
                stream.read()
        self.assertEqual(released, [0xBEEF])

    def test_error_flag_releases_sample(self):
        self._error_releases_sample(mf.READERF_ERROR)

    def test_endofstream_flag_releases_sample(self):
        self._error_releases_sample(mf.READERF_ENDOFSTREAM)


if __name__ == "__main__":
    unittest.main()
