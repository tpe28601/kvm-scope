"""K2 CH9329 後端：封包、回應解析、共態規則、卡鍵釋放（假埠，不需硬體）。"""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# tools/ch9329_baud.py is a standalone script; load it the same way an operator runs it.
_spec = importlib.util.spec_from_file_location("ch9329_baud", ROOT / "tools" / "ch9329_baud.py")
ch9329_baud = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ch9329_baud)

from kvm_scope.core import ch9329, hid, kvm  # noqa: E402
from kvm_scope.core.ch9329 import (CMD_GET_INFO, CMD_RESET, CMD_KB, CMD_MS_ABS, CMD_MS_REL,
                                         Ch9329, MIN_FRAME_GAP_SEC,
                                         build_response, parse_response)  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


def wait_until(predicate, timeout=2.0, what="條件成立"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    raise AssertionError(f" waited out: {what}")


class EchoPort:
    """A fake CH9329 on a serial port: answers every request it can parse."""

    def __init__(self, answers=True, usb_connected=True, version=0x31):
        self.requests = []           # (cmd, payload) in wire order
        self.frames = []             # raw request bytes
        self._out = bytearray()      # waiting for the driver to read
        self._host = bytearray()     # written by the driver
        self._lock = threading.Lock()
        self.answers = answers
        self.usb_connected = usb_connected
        self.version = version
        self.closed = False

    # --- serial-like surface -------------------------------------------
    def write(self, data):
        with self._lock:
            self._host.extend(data)
            while True:
                parsed = parse_response(self._host)  # request framing is identical
                if parsed is None:
                    break
                cmd, payload, consumed = parsed
                del self._host[:consumed]
                self._answer(cmd, payload)
        return len(data)

    def _answer(self, cmd, payload):
        self.requests.append((cmd, bytes(payload)))
        self.frames.append(build_request(cmd, payload))
        if not self.answers:
            return
        if cmd == CMD_GET_INFO:
            self._out += build_response(CMD_GET_INFO, bytes(
                [self.version, 0x01 if self.usb_connected else 0x00, 0x00]))
        else:
            self._out += build_response(cmd)

    @property
    def in_waiting(self):
        with self._lock:
            return len(self._out)

    def read(self, size=1):
        with self._lock:
            chunk = bytes(self._out[:size])
            del self._out[:size]
            return chunk

    def close(self):
        self.closed = True


def build_request(cmd, payload=b""):
    body = bytes([0x57, 0xAB, 0x00, cmd, len(payload)]) + bytes(payload)
    return body + bytes([sum(body) & 0xFF])


class SilentPort(EchoPort):
    """Never answers: used for the timeout path. Answers are queued by hand."""

    def __init__(self):
        super().__init__(answers=False)


class ErrorPort(EchoPort):
    """Answers one specific command with a firmware error, once."""

    def __init__(self, fail_cmd, code=0xE5):
        super().__init__()
        # Armed only after probing: opening already sends a keyboard release,
        # which would otherwise swallow the injected error.
        self.fail_cmd, self.code, self.armed = fail_cmd, code, False

    def _answer(self, cmd, payload):
        self.requests.append((cmd, bytes(payload)))
        self.frames.append(build_request(cmd, payload))
        if cmd == self.fail_cmd and self.armed:
            self.armed = False
            self._out += build_response(cmd, bytes([self.code]), error=True)
        elif cmd == CMD_GET_INFO:
            self._out += build_response(CMD_GET_INFO, bytes([0x31, 0x01, 0x00]))
        else:
            self._out += build_response(cmd)


class BlockingPort(EchoPort):
    """pyserial's read() semantics: it waits until the count is filled.

    EchoPort.read() hands back whatever is buffered, which hid a real bug: asking
    the port for a fixed 64 bytes costs the whole read timeout when the chip only
    answers 11, so every key stayed down long enough for Windows to auto-repeat.
    """

    def __init__(self):
        super().__init__()
        self.oversize_reads = 0

    def read(self, size=1):
        # read(1) on an empty port is fine: pyserial blocks only until the first
        # byte arrives. Asking for more than is buffered is what costs the timeout.
        if size > max(1, self.in_waiting):
            self.oversize_reads += 1
        return super().read(size)


class ParseResponseTests(unittest.TestCase):
    def test_accepts_a_clean_frame(self):
        frame = build_response(CMD_KB)
        self.assertEqual(parse_response(frame), (0x82, b"", 6))

    def test_carries_payload_and_consumed_length(self):
        frame = build_response(CMD_GET_INFO, bytes([0x31, 0x01, 0x02]))
        cmd, payload, consumed = parse_response(frame)
        self.assertEqual((cmd, payload, consumed), (0x81, bytes([0x31, 0x01, 0x02]), 9))

    def test_skips_leading_garbage(self):
        frame = bytes([0x00, 0xFF]) + build_response(CMD_KB)
        cmd, _payload, consumed = parse_response(frame)
        self.assertEqual((cmd, consumed), (0x82, 2 + 6))

    def test_reports_incomplete_as_none(self):
        self.assertIsNone(parse_response(build_response(CMD_KB)[:5]))

    def test_bad_checksum_resyncs_to_nothing(self):
        frame = bytearray(build_response(CMD_KB, bytes([0x11])))
        frame[-1] ^= 0xFF
        self.assertIsNone(parse_response(frame))

    def test_flags_firmware_error(self):
        frame = build_response(CMD_KB, bytes([0xE5]), error=True)
        cmd, payload, _consumed = parse_response(frame)
        self.assertTrue(ch9329.is_error(cmd))
        self.assertEqual(payload, bytes([0xE5]))
        self.assertIn("參數錯誤", ch9329.error_text(payload[0]))

    def test_adjacent_frames_are_read_in_order(self):
        stream = build_response(CMD_KB) + build_response(CMD_MS_ABS)
        _cmd, _payload, consumed = parse_response(stream)
        self.assertEqual(consumed, 6)
        self.assertEqual(parse_response(stream[consumed:])[0], 0x84)


class OpenAndProbeTests(unittest.TestCase):
    def test_probe_reads_chip_info_and_releases_reports(self):
        port = EchoPort(version=0x32, usb_connected=True)
        backend = Ch9329("COM9", port=port)
        try:
            wait_until(lambda: backend.chip is not None, what="GET_INFO 回應")
            self.assertEqual(backend.chip.version, "V3.2")
            self.assertTrue(backend.chip.usb_connected)
            cmds = [c for c, _ in port.requests]
            self.assertEqual(cmds[:4], [CMD_GET_INFO, CMD_KB, CMD_MS_ABS, CMD_MS_REL])
        finally:
            backend.close()

    def test_keyboard_release_is_eight_zero_bytes(self):
        port = EchoPort()
        backend = Ch9329("COM9", port=port)
        try:
            wait_until(lambda: len(port.requests) >= 2, what="release 指令")
            release = [p for c, p in port.requests if c == CMD_KB][0]
            self.assertEqual(release, bytes(8))
        finally:
            backend.close()

    def test_unplugged_usb_side_is_reported_as_a_warning(self):
        port = EchoPort(usb_connected=False)
        backend = Ch9329("COM9", port=port)
        try:
            wait_until(lambda: backend.chip is not None, what="GET_INFO 回應")
            self.assertFalse(backend.info()["chip"]["usb_connected"])
            self.assertIn("USB", backend.info()["warning"])
        finally:
            backend.close()

    def test_close_releases_and_closes_the_port(self):
        port = EchoPort()
        backend = Ch9329("COM9", port=port)
        wait_until(lambda: backend.chip is not None, what="GET_INFO 回應")
        backend.close()
        self.assertTrue(port.closed)
        self.assertFalse(backend.connected)
        self.assertEqual([p for c, p in port.requests if c == CMD_KB][-1], bytes(8))


class KeyboardPathTests(unittest.TestCase):
    def setUp(self):
        self.port = EchoPort()
        self.backend = Ch9329("COM9", port=self.port)
        wait_until(lambda: self.backend.chip is not None, what="GET_INFO 回應")
        self.start = len(self.port.requests)

    def tearDown(self):
        self.backend.close()

    def test_send_keyboard_waits_for_the_answer(self):
        self.backend.send_keyboard(0, [0x04])  # 'a'
        frame = [f for c, f in zip([c for c, _ in self.port.requests], self.port.frames)
                 if c == CMD_KB][-1]
        self.assertEqual(frame[:5], bytes([0x57, 0xAB, 0x00, 0x02, 0x08]))
        self.assertEqual(frame[-1], sum(frame[:-1]) & 0xFF)

    def test_release_frame_reaches_the_wire_after_release_all(self):
        state = hid.HidState(self.backend)
        state.key_down("KeyA")
        state.key_up("KeyA")
        releases = [p for c, p in self.port.requests[self.start:] if c == CMD_KB]
        self.assertEqual(releases[0][2], 0x04)   # 'a' down
        self.assertEqual(releases[-1], bytes(8))  # all up

    def test_firmware_error_is_raised_to_the_caller(self):
        port = ErrorPort(CMD_KB, code=0xE5)
        backend = Ch9329("COM9", port=port)
        try:
            wait_until(lambda: backend.chip is not None, what="GET_INFO 回應")
            port.armed = True
            with self.assertRaises(ToolError) as ctx:
                backend.send_keyboard(0, [0x04])
            self.assertEqual(ctx.exception.code, "HID_CHIP_ERROR")
            self.assertIn("參數錯誤", ctx.exception.message)
            self.assertGreaterEqual(backend.errors, 1)
        finally:
            backend.close()

    def test_no_answer_times_out(self):
        port = SilentPort()
        backend = Ch9329("COM9", port=port, probe=False)
        try:
            with self.assertRaises(ToolError) as ctx:
                backend.send_keyboard(0, [0x04])
            self.assertEqual(ctx.exception.code, "HID_NO_RESPONSE")
        finally:
            backend.close()

    def test_reads_only_what_the_chip_already_buffered(self):
        # Asking for a fixed 64 bytes is not free: pyserial waits for the whole
        # count, so against an 11-byte answer it costs the full read timeout and
        # the key stays physically down long enough for Windows to auto-repeat.
        port = BlockingPort()
        backend = Ch9329("COM9", port=port)
        try:
            wait_until(lambda: backend.chip is not None, what="GET_INFO 回應")
            backend.send_keyboard(0, [0x04])
            self.assertEqual(port.oversize_reads, 0)
        finally:
            backend.close()


class PointerCoalescingTests(unittest.TestCase):
    def setUp(self):
        self.port = EchoPort()
        self.backend = Ch9329("COM9", port=self.port)
        wait_until(lambda: self.backend.chip is not None, what="GET_INFO 回應")

    def tearDown(self):
        self.backend.close()

    def _abs_payloads(self, since):
        return [p for c, p in self.port.requests[since:] if c == CMD_MS_ABS]

    def test_pure_moves_are_coalesced_to_the_newest(self):
        since = len(self.port.requests)
        for x in range(120):
            self.backend.send_mouse(0, x * 4, 200)
        wait_until(lambda: self.backend.dropped_moves > 0, what="共態發生")
        wait_until(lambda: self._abs_payloads(since), what="至少一幀送出")
        time.sleep(0.2)  # let the worker drain whatever it decided to keep
        self.assertGreater(self.backend.dropped_moves, 0)
        self.assertLess(len(self._abs_payloads(since)), 120)

    def test_button_press_and_release_are_never_dropped(self):
        """The click that must survive: press and release share one position."""
        since = len(self.port.requests)
        self.backend.send_mouse(0, 1000, 1000)
        wait_until(lambda: self._abs_payloads(since), what="移動幀")
        since = len(self.port.requests)
        self.backend.send_mouse(1, 1000, 1000)   # left down
        self.backend.send_mouse(0, 1000, 1000)   # left up
        wait_until(lambda: len(self._abs_payloads(since)) >= 2, what="按下與釋放兩幀")
        buttons = [p[1] for p in self._abs_payloads(since)]
        self.assertIn(0x01, buttons)
        self.assertEqual(buttons[-1], 0x00)

    def test_wheel_is_not_overwritten_by_a_later_move(self):
        since = len(self.port.requests)
        self.backend.send_mouse(0, 500, 500, wheel=3)
        wait_until(lambda: any(p[6] == 3 for p in self._abs_payloads(since)),
                   what="滾輪幀")
        self.assertTrue(any(p[6] == 3 for p in self._abs_payloads(since)))

    def test_pointer_position_is_kept_for_the_release_frame(self):
        self.backend.send_mouse(0, 3000, 1500)
        wait_until(lambda: self.backend.info()["pointer"] == [3000, 1500],
                   what="滑鼠位置更新")
        self.backend.close()
        last_abs = [p for c, p in self.port.requests if c == CMD_MS_ABS][-1]
        self.assertEqual(last_abs[1], 0)  # buttons zeroed
        self.assertEqual(int.from_bytes(last_abs[2:4], "little"), 3000)  # not (0,0)

    def _rel_payloads(self, since):
        return [p for c, p in self.port.requests[since:] if c == CMD_MS_REL]

    def test_relative_reports_stream_in_order(self):
        """相對報告是路徑的一部分：不共態、依序送達、int8 原樣上線。"""
        since = len(self.port.requests)
        self.backend.send_mouse_rel(0, 100, -30)
        self.backend.send_mouse_rel(0, 100, -30)
        wait_until(lambda: len(self._rel_payloads(since)) >= 2, what="兩幀相對報告")
        payload = self._rel_payloads(since)[0]
        self.assertEqual(payload[0], 0x00)   # buttons
        self.assertEqual(payload[1], 100)    # dx
        self.assertEqual(payload[2], 0xE2)   # dy = -30


class FramePacingTests(unittest.TestCase):
    """115200 後晶片被餵太快會回 0xE4（2026-12-17 實機掃測）。

    同一顆 V3.4：400/s 連打 0 錯、800/s 約 12% 毀損（UART FIFO 在韌體處理
    上一幀時溢位）。worker 因此對每條寫上線路的影格強制 MIN_FRAME_GAP_SEC
    間距：腳本再怎麼連打，丟的都在共態槽裡，不會發生在線上。"""

    class ClockPort(EchoPort):
        """記錄每次 write() 的時刻，讓測試能量出實際的線上間距。"""

        def __init__(self):
            super().__init__()
            self.stamps = []

        def write(self, data):
            self.stamps.append(time.perf_counter())   # monotonic() is 15.6 ms coarse on Windows
            return super().write(data)

    def setUp(self):
        self.port = self.ClockPort()
        self.backend = Ch9329("COM9", port=self.port)
        wait_until(lambda: self.backend.chip is not None, what="GET_INFO 回應")

    def tearDown(self):
        self.backend.close()

    def test_flooded_moves_never_outrun_the_chip_on_the_wire(self):
        # 以 0.5 ms 間隔連續餵 40 幀（快過 2.5 ms 節拍）：共態槽吸收過剩，
        # 線路上的相鄰寫入必須拉開到節拍間距，最新位置最終必送。
        start = len(self.port.requests)
        t0 = time.perf_counter()
        for x in range(40):
            while time.perf_counter() - t0 < x * 0.0005:
                pass
            self.backend.send_mouse(0, 20 + x * 40, 300)
        time.sleep(0.3)                                    # 讓 worker 把尾巴寫完
        marks = self.port.stamps[start:]
        self.assertGreaterEqual(len(marks), 2)             # 有相鄰兩幀才量得到間距
        self.assertLess(len(marks), 40)                    # 遠比餵進來的慢（共態＋節拍）
        gaps = [b - a for a, b in zip(marks, marks[1:])]
        self.assertGreaterEqual(min(gaps), MIN_FRAME_GAP_SEC * 0.8)  # sleep 可能略早返回
        last = [p for c, p in self.port.requests[start:] if c == CMD_MS_ABS][-1]
        self.assertEqual(int.from_bytes(last[2:4], "little"), 20 + 39 * 40)  # 最新位置必送

    def test_keyboard_frames_overtake_a_paced_pointer_stream(self):
        for x in range(40):
            self.backend.send_mouse(0, x * 50, 100)
        t0 = time.perf_counter()
        self.backend.send_keyboard(0, [0x04])   # 'a'：佇列優先＋最多一個影格間距
        self.assertLess(time.perf_counter() - t0, 0.1)


class HotPlugTests(unittest.TestCase):
    """拔線、晚插、晶片沒電、鮑率不符：後端都要自己恢復，期間輸入要明確被拒。"""

    class Cable:
        """opener：插著就給一個新的 EchoPort，拔掉就找不到埠。"""

        def __init__(self, plugged=True, chip_baud=115200):
            self.plugged, self.chip_baud, self.ports = plugged, chip_baud, []

        def __call__(self, baud):
            if not self.plugged:
                raise ToolError("PORT_NOT_FOUND", "找不到埠", 404)
            port = HotPlugTests.PluggedPort(self, baud)
            self.ports.append(port)
            return port

    class PluggedPort(EchoPort):
        def __init__(self, cable, baud):
            super().__init__()
            self.cable, self.baudrate = cable, baud

        def _check(self):
            if not self.cable.plugged:
                raise OSError("device disconnected")

        def write(self, data):
            self._check()
            if self.baudrate != self.cable.chip_baud:
                return len(data)        # the chip only sees garbage
            return super().write(data)

        @property
        def in_waiting(self):
            self._check()
            return len(self._out)

    def setUp(self):
        for name, value in (("PING_SEC", 0.05), ("RETRY_SEC", 0.02),
                            ("RESPONSE_TIMEOUT_SEC", 0.03)):
            patcher = mock.patch.object(ch9329, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def backend(self, cable, baud=115200):
        backend = Ch9329("COM9", baud=baud, opener=cable)
        self.addCleanup(backend.close)
        return backend

    def test_plugged_in_after_start(self):
        cable = self.Cable(plugged=False)
        with mock.patch.object(ch9329, "FIRST_PROBE_WAIT_SEC", 0.05):
            backend = self.backend(cable)
        self.assertFalse(backend.info()["ready"])
        self.assertIn("找不到埠", backend.info()["reason"])
        with self.assertRaises(ToolError) as ctx:
            backend.send_keyboard(0, [0x04])
        self.assertEqual(ctx.exception.code, "HID_DISCONNECTED")
        cable.plugged = True
        wait_until(lambda: backend.responding, what="晚插也要連上")
        backend.send_keyboard(0, [0x04])

    def test_unplug_while_idle_is_noticed_and_replug_recovers(self):
        cable = self.Cable()
        backend = self.backend(cable)
        self.assertTrue(backend.responding)
        cable.plugged = False
        wait_until(lambda: not backend.connected, what="閒置時也要發現拔線")
        self.assertTrue(cable.ports[0].closed)
        with self.assertRaises(ToolError):
            backend.send_mouse(0, 5, 5)     # 指標也不能默默丟掉
        cable.plugged = True
        wait_until(lambda: backend.responding, what="接回後自動恢復")
        self.assertEqual(cable.ports[-1].requests[1], (CMD_KB, bytes(8)))  # 先全部放開
        backend.send_keyboard(0, [0x04])

    def test_silent_chip_refuses_input_and_explains(self):
        cable = self.Cable(chip_baud=1)     # 沒電：哪個鮑率都不回
        backend = self.backend(cable)
        wait_until(lambda: backend.responding is False, what="判定沒有回應")
        self.assertTrue(backend.connected)
        self.assertFalse(backend.info()["ready"])
        with self.assertRaises(ToolError) as ctx:
            backend.send_mouse(0, 5, 5)
        self.assertEqual(ctx.exception.code, "HID_NO_RESPONSE")
        cable.chip_baud = 115200            # 測試機上電
        wait_until(lambda: backend.responding, what="上電後自動恢復")

    def test_finds_a_chip_at_the_other_usual_rate(self):
        backend = self.backend(self.Cable(chip_baud=9600), baud=115200)
        wait_until(lambda: backend.responding, what="改用 9600 連上")
        self.assertEqual(backend.info()["baud"], 9600)
        self.assertEqual(backend.info()["configured_baud"], 115200)

    def test_one_lost_answer_is_not_an_outage(self):
        cable = self.Cable()
        backend = self.backend(cable)
        port = cable.ports[0]
        port.answers = False
        with self.assertRaises(ToolError):
            backend.send_keyboard(0, [0x04])
        port.answers = True
        since = len(port.requests)
        wait_until(lambda: (CMD_KB, bytes(8)) in port.requests[since:],
                   what="漏掉回應後要重新全部放開")
        self.assertEqual(backend.info()["baud"], 115200)

    def test_held_keys_are_forgotten_and_the_session_can_stop(self):
        cable = self.Cable()
        manager = kvm.KvmManager(KvmIntegrationTests.FakePerms(), lambda *a: None,
                                 backend=self.backend(cable))
        self.addCleanup(manager.close)
        manager.start("sut-1")
        manager.input([{"t": "kd", "code": "ShiftLeft"}])
        cable.plugged = False
        wait_until(lambda: not manager.backend.connected, what="發現拔線")
        with self.assertRaises(ToolError):
            manager.input([{"t": "kd", "code": "KeyA"}])
        self.assertFalse(manager.status()["held"])
        self.assertTrue(manager.status()["active"])   # 操作不結束，等接回
        self.assertFalse(manager.stop()["active"])


class RecoveryTests(unittest.TestCase):
    """SUT 重開機後模組卡住：自動重開序列埠、重設晶片，最後才請人拔插。"""

    class Cable(HotPlugTests.Cable):
        def __init__(self, answer_from_port=0, unseen_until_reset=False):
            super().__init__()
            self.answer_from_port = answer_from_port   # 0: every port answers
            self.unseen = unseen_until_reset
            self.resets = 0

        def __call__(self, baud):
            port = RecoveryTests.Port(self, baud, len(self.ports))
            self.ports.append(port)
            return port

    class Port(HotPlugTests.PluggedPort):
        def __init__(self, cable, baud, index):
            super().__init__(cable, baud)
            self.answers = index >= cable.answer_from_port
            self.usb_connected = not cable.unseen

        def _answer(self, cmd, payload):
            if cmd == CMD_RESET:
                self.cable.resets += 1
                self.cable.unseen = False
                self.usb_connected = True
            super()._answer(cmd, payload)

    def setUp(self):
        for name, value in (("PING_SEC", 0.03), ("RETRY_SEC", 0.02),
                            ("RESPONSE_TIMEOUT_SEC", 0.02), ("SILENT_RECOVER_SEC", 0.1),
                            ("UNSEEN_RESET_SEC", 0.1), ("RECOVER_GAP_SEC", 0.15),
                            ("RESET_SETTLE_SEC", 0.02), ("FIRST_PROBE_WAIT_SEC", 0.1)):
            patcher = mock.patch.object(ch9329, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def backend(self, cable):
        backend = Ch9329("COM9", baud=115200, opener=cable)
        self.addCleanup(backend.close)
        return backend

    def actions(self, backend):
        return [r["action"] for r in backend.info()["recovery"]]

    def test_silent_chip_comes_back_after_reopen(self):
        cable = self.Cable(answer_from_port=1)
        backend = self.backend(cable)
        wait_until(lambda: backend.responding, timeout=3, what="重開序列埠後恢復")
        self.assertEqual(self.actions(backend)[:1], ["reopen"])
        self.assertIn("ok", self.actions(backend))
        backend.send_keyboard(0, [0x04])

    def test_gives_up_and_asks_for_a_replug(self):
        cable = self.Cable(answer_from_port=99)
        backend = self.backend(cable)
        wait_until(lambda: "give_up" in self.actions(backend), timeout=4, what="放棄並請人拔插")
        self.assertEqual(self.actions(backend), ["reopen", "reset", "give_up"])
        self.assertIn("拔下再插回", backend.info()["reason"])
        self.assertTrue(any(f[3] == CMD_RESET for p in cable.ports for f in p.frames))

    def test_reset_when_sut_shows_a_picture_but_has_no_keyboard(self):
        cable = self.Cable(unseen_until_reset=True)
        backend = self.backend(cable)
        backend.target_seen = lambda: True
        wait_until(lambda: cable.resets == 1, timeout=3, what="重設晶片")
        wait_until(lambda: backend.chip and backend.chip.usb_connected, what="測試機認到模組")
        self.assertEqual(self.actions(backend), ["reset", "ok"])

    def test_no_reset_when_the_sut_may_be_off(self):
        for seen in (None, lambda: False, lambda: 1 / 0):
            cable = self.Cable(unseen_until_reset=True)
            backend = self.backend(cable)
            backend.target_seen = seen
            time.sleep(0.5)
            self.assertEqual(cable.resets, 0, seen)
            backend.close()

    def test_person_can_reset_or_reopen(self):
        cable = self.Cable()
        backend = self.backend(cable)
        backend.reset_chip()
        wait_until(lambda: cable.resets == 1, what="手動重設")
        backend.reopen()
        wait_until(lambda: len(cable.ports) == 2 and backend.responding, what="手動重開")


class KvmIntegrationTests(unittest.TestCase):
    """KvmManager driven by the real backend: the whole path, no hardware."""

    class FakePerms:
        def require(self, sut_id, required):
            return required

    def setUp(self):
        self.port = EchoPort()
        self.manager = kvm.KvmManager(self.FakePerms(), lambda *a: None,
                                      backend=Ch9329("COM9", port=self.port))
        wait_until(lambda: self.manager.backend.chip is not None, what="GET_INFO 回應")

    def tearDown(self):
        self.manager.close()

    def test_hid_key_reaches_the_wire_as_a_tap(self):
        since = len(self.port.requests)
        self.manager.key("sut-1", "F2")
        wait_until(lambda: len([p for c, p in self.port.requests[since:] if c == CMD_KB]) >= 2,
                   what="按下與釋放")
        kb = [p for c, p in self.port.requests[since:] if c == CMD_KB]
        self.assertEqual(kb[0][2], 0x3B)   # F2 usage (F1 is 0x3A)
        self.assertEqual(kb[-1], bytes(8))  # released

    def test_type_text_emits_one_report_pair_per_character(self):
        since = len(self.port.requests)
        self.manager.type_text("sut-1", "hi", interval_ms=0)
        wait_until(lambda: len([p for c, p in self.port.requests[since:] if c == CMD_KB]) >= 4,
                   what="兩個字元的按下與釋放")
        keys = [p for c, p in self.port.requests[since:] if c == CMD_KB and p != bytes(8)]
        self.assertEqual([k[2] for k in keys][0], 0x0B)  # 'h'

    def test_status_reports_the_real_backend_not_fake(self):
        info = self.manager.status()["hid"]
        self.assertEqual(info["backend"], "ch9329")
        self.assertTrue(info["connected"])

    def test_stopping_a_session_releases_everything_on_the_wire(self):
        self.manager.start("sut-1")
        since = len(self.port.requests)
        self.manager.input([{"t": "kd", "code": "ShiftLeft"}])
        wait_until(lambda: any(p[0] & 0x02 for c, p in self.port.requests[since:]
                               if c == CMD_KB), what="Shift 按下")
        self.manager.stop()
        wait_until(lambda: [p for c, p in self.port.requests[since:] if c == CMD_KB][-1]
                   == bytes(8), what="全部釋放")


class ReadOnlyChip:
    """A CH9329 that answers only at the listed rates, with a fixed parameter block."""

    def __init__(self, device, baud, table):
        self.device, self.baud, self.table = device, int(baud), table

    def open(self):
        return self

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def info(self, wait=0.8):
        if self.baud not in self.table:
            raise ToolError("CH9329_NO_REPLY", "無回應")
        return ch9329_baud.ChipInfo(bytes([0x34, 0x01, 0x00]))

    def read_params(self):
        if self.baud not in self.table:
            raise ToolError("CH9329_NO_REPLY", "無回應")
        return self.table[self.baud]


class BaudToolCase(unittest.TestCase):
    """鮑率工具的純邏輯，基準是 2026-12-17 從實機（韌體 V3.4）讀到的 50 bytes。"""

    REAL = bytes([0x80, 0x80, 0x00, 0x00, 0x00, 0x25, 0x80, 0x08, 0x00, 0x00, 0x03,
                  0x86, 0x1A, 0x29, 0xE1, 0x00, 0x00, 0x00, 0x01, 0x00, 0x0D]) + bytes(29)

    def test_decodes_the_block_our_chip_returns(self):
        info = ch9329_baud.decode_params(self.REAL)
        self.assertEqual(info["baud"], 9600)              # 0x2580, big endian
        self.assertEqual(info["vendor_id"], 0x1A86)       # WCH, little endian at 11
        self.assertEqual(info["product_id"], 0xE129)
        self.assertEqual((info["work_mode"], info["serial_mode"]), (0x80, 0x80))

    def test_patch_baud_touches_only_the_baud_bytes(self):
        for rate, changed in ((9600, []), (19200, [5, 6]), (115200, [4, 5, 6])):
            patched = ch9329_baud.patch_baud(self.REAL, rate, expect_baud=9600)
            self.assertEqual(len(patched), ch9329_baud.PARAM_LEN)
            self.assertEqual(ch9329_baud.decode_params(patched)["baud"], rate)
            self.assertEqual([offset for offset, _b, _a in ch9329_baud.byte_diff(self.REAL,
                                                                                 patched)],
                             changed, f"{rate} 不該動到其他欄位")

    def test_patch_baud_refuses_unknown_rates_and_surprises(self):
        with self.assertRaises(ToolError):                       # not on the safe list
            ch9329_baud.patch_baud(self.REAL, 100_000)
        with self.assertRaises(ToolError):                       # the chip moved already
            ch9329_baud.patch_baud(self.REAL, 115200, expect_baud=115200)

    def test_decode_rejects_anything_that_is_not_a_parameter_block(self):
        with self.assertRaises(ToolError):
            ch9329_baud.decode_params(self.REAL[:49])
        bogus = bytearray(self.REAL)
        bogus[0] = 0xEE                                          # not a work mode
        with self.assertRaises(ToolError):
            ch9329_baud.decode_params(bytes(bogus))

    def test_write_frame_is_well_formed(self):
        frame = hid.ch9329_frame(ch9329_baud.CMD_SET_PARA_CFG,
                                 ch9329_baud.patch_baud(self.REAL, 115200))
        self.assertEqual(frame[:4], bytes([0x57, 0xAB, 0x00, 0x09]))
        self.assertEqual(frame[4], ch9329_baud.PARAM_LEN)        # one length byte
        self.assertEqual(len(frame), ch9329_baud.PARAM_LEN + 6)
        self.assertEqual(frame[-1], sum(frame[:-1]) & 0xFF)

    def test_saved_block_round_trips_through_the_revert_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"BIOS_AUTOMATION_DATA": tmp}):
                path = ch9329_baud.save_block("COM10", self.REAL, "測試存檔")
                record = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(bytes(int(token, 16) for token in record["block_hex"].split()),
                             self.REAL)
            self.assertEqual(record["baud"], 9600)
            self.assertEqual(record["device"], "COM10")

    def test_replies_are_judged_by_the_error_flag_only(self):
        chip = ch9329_baud.Chip("COM10", 9600)      # no open() needed to judge a reply
        info = chip._checked(CMD_GET_INFO, 0x81, bytes([0x34, 0x01, 0x00, 0, 0, 0, 0, 0]))
        self.assertEqual(info[0], 0x34)             # V3.4 是資料，不是錯誤碼
        with self.assertRaises(ToolError):          # 0xC9：SET_PARA_CFG 被拒
            chip._checked(ch9329_baud.CMD_SET_PARA_CFG, 0xC9, bytes([0xE5]))

    def test_xfer_drives_the_serial_port_it_opened(self):
        # 2026-12-17 實機第一次跑 `show` 就在這裡炸：xfer 寫成 `port = self.open()`，
        # 而 open() 回的是 Chip 自己（鏈式設計），write() 打到錯的物件，
        # 序列埠從未送出任何指令。單測抓不到，因為 ReadOnlyChip 直接覆寫
        # info()/read_params()，整個繞過 xfer。
        class FakeSerial:
            def __init__(self, reply):
                self.written = bytearray()
                self._reply = reply
                self.pending = bytearray()

            def reset_input_buffer(self):
                pass

            def write(self, data):
                self.written.extend(data)
                self.pending.extend(self._reply)

            @property
            def in_waiting(self):
                return len(self.pending)

            def read(self, n=-1):
                out = bytes(self.pending[:n])
                del self.pending[:n]
                return out

        fake = FakeSerial(build_response(ch9329_baud.CMD_GET_PARA_CFG, self.REAL))
        seen = []

        def fake_open(config):
            seen.append((config.device, config.baudrate))
            return fake

        chip = ch9329_baud.Chip("COM10", 9600)
        with mock.patch.object(ch9329_baud, "open_port", fake_open):
            payload = chip.read_params()
        self.assertEqual(seen, [("COM10", 9600)])   # 用呼叫端要的埠與鮑率開啟
        self.assertEqual(bytes(fake.written),
                         hid.ch9329_frame(ch9329_baud.CMD_GET_PARA_CFG, b""))
        self.assertEqual(payload, self.REAL)

    def test_verify_accepts_only_a_block_that_says_the_new_rate(self):
        block = ch9329_baud.patch_baud(self.REAL, 115200)
        table = {115200: block}
        with mock.patch.object(ch9329_baud, "Chip",
                              lambda device, baud: ReadOnlyChip(device, baud, table)):
            self.assertTrue(ch9329_baud.verify_at("COM10", 115200, attempts=1))
            self.assertFalse(ch9329_baud.verify_at("COM10", 9600, attempts=1))


class BusyChipTests(unittest.TestCase):
    """A chip that is busy for a moment must not stop the mouse for longer (2026-12-23)."""

    class Port(EchoPort):
        def __init__(self):
            super().__init__()
            self.baudrate = 115200
            self.rates = []
            self.quiet_until = 0.0
            self.lose_info = 0

        def __setattr__(self, name, value):
            if name == "baudrate" and hasattr(self, "rates"):
                self.rates.append(value)
            super().__setattr__(name, value)

        def _answer(self, cmd, payload):
            if cmd == CMD_GET_INFO and self.lose_info:
                self.lose_info -= 1
                return
            if time.monotonic() >= self.quiet_until:
                super()._answer(cmd, payload)

        def read(self, size=1):
            data = super().read(size)
            if not data:
                time.sleep(0.002)
            return data

        def moved(self):
            return sum((p[-3] ^ 0x80) - 0x80 for cmd, p in self.requests if cmd == CMD_MS_REL)

    def setUp(self):
        self.port = self.Port()
        self.backend = Ch9329("COM9", baud=115200, opener=lambda baud: self.port)
        self.addCleanup(self.backend.close)

    def test_a_lost_status_answer_does_not_hold_the_mouse(self):
        self.port.lose_info = 1
        self.backend._next_ping = 0.0
        wait_until(lambda: not self.port.lose_info, what="GET_INFO sent")
        began = time.monotonic()
        self.backend.send_mouse_rel(0, 7, 0)
        wait_until(lambda: self.port.moved() == 7, what="the move reaches the chip")
        self.assertLess(time.monotonic() - began, 0.3)          # used to wait 0.5 s for the answer
        self.assertTrue(self.backend.info()["ready"])

    def test_a_short_silence_neither_refuses_input_nor_changes_the_rate(self):
        self.backend._next_ping = 0.0
        self.port.quiet_until = time.monotonic() + 0.9
        end = time.monotonic() + 1.4
        while time.monotonic() < end:
            self.backend.send_mouse_rel(0, 1, 0)                # raises when refused
            time.sleep(0.01)
        wait_until(lambda: self.backend.info()["queued"] == 0, what="queue empty")
        self.assertTrue(self.backend.info()["ready"])
        self.assertEqual(self.port.rates, [])

    def test_waiting_moves_are_added_up_not_dropped(self):
        with mock.patch.object(self.backend, "_transact", side_effect=lambda *a, **k: time.sleep(0.3) or b""):
            self.backend.send_mouse_rel(0, 1, 0)
            time.sleep(0.05)                                    # the worker is busy with that one
            for _ in range(200):
                self.backend.send_mouse_rel(0, 1, 1)
            self.backend.send_mouse_rel(0, -5, 0)               # the other way: must stay a move of its own
            self.backend.send_mouse_rel(1, 0, 0)                # a press keeps its place
            self.backend.send_mouse_rel(1, 3, 0)
            with self.backend._lock:
                waiting = [bytes(item[0])[-5:-2] for item in self.backend._work]
        self.assertEqual([tuple((v ^ 0x80) - 0x80 for v in w) for w in waiting],
                         [(0, 127, 127), (0, 73, 73), (0, -5, 0), (1, 0, 0), (1, 3, 0)])


if __name__ == "__main__":
    unittest.main()
