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

from bios_automation.core import ch9329, hid, kvm  # noqa: E402
from bios_automation.core.ch9329 import (CMD_GET_INFO, CMD_KB, CMD_MS_ABS, CMD_MS_REL,
                                         Ch9329, build_response, parse_response)  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402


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


class KvmIntegrationTests(unittest.TestCase):
    """KvmManager driven by the real backend: the whole path, no hardware."""

    class FakePerms:
        def require(self, dut_id, required):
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
        self.manager.key("dut-1", "F2")
        wait_until(lambda: len([p for c, p in self.port.requests[since:] if c == CMD_KB]) >= 2,
                   what="按下與釋放")
        kb = [p for c, p in self.port.requests[since:] if c == CMD_KB]
        self.assertEqual(kb[0][2], 0x3B)   # F2 usage (F1 is 0x3A)
        self.assertEqual(kb[-1], bytes(8))  # released

    def test_type_text_emits_one_report_pair_per_character(self):
        since = len(self.port.requests)
        self.manager.type_text("dut-1", "hi", interval_ms=0)
        wait_until(lambda: len([p for c, p in self.port.requests[since:] if c == CMD_KB]) >= 4,
                   what="兩個字元的按下與釋放")
        keys = [p for c, p in self.port.requests[since:] if c == CMD_KB and p != bytes(8)]
        self.assertEqual([k[2] for k in keys][0], 0x0B)  # 'h'

    def test_status_reports_the_real_backend_not_fake(self):
        info = self.manager.status()["hid"]
        self.assertEqual(info["backend"], "ch9329")
        self.assertTrue(info["connected"])

    def test_stopping_a_session_releases_everything_on_the_wire(self):
        self.manager.start("dut-1")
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

    def test_verify_accepts_only_a_block_that_says_the_new_rate(self):
        block = ch9329_baud.patch_baud(self.REAL, 115200)
        table = {115200: block}
        with mock.patch.object(ch9329_baud, "Chip",
                              lambda device, baud: ReadOnlyChip(device, baud, table)):
            self.assertTrue(ch9329_baud.verify_at("COM10", 115200, attempts=1))
            self.assertFalse(ch9329_baud.verify_at("COM10", 9600, attempts=1))


if __name__ == "__main__":
    unittest.main()
