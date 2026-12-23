"""K1 Web KVM：HID 報告、CH9329 封包、權限、時間線、卡鍵保護（FakeHid，不需硬體）。"""

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kvm_scope.core import hid, kvm  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class FakePerms:
    def __init__(self, level="console_hid"):
        self.level = level

    def require(self, sut_id, required):
        if self.level != "console_hid":
            raise ToolError("PERMISSION_DENIED", "denied", 403)
        return self.level


class HidEncodingTests(unittest.TestCase):
    def test_ch9329_keyboard_frame_checksum(self):
        # 'a' 按下：57 AB 00 02 08 00 00 04 00 00 00 00 00 + checksum
        frame = hid.ch9329_frame(0x02, hid.keyboard_report(0, [0x04]))
        self.assertEqual(frame[:5], bytes([0x57, 0xAB, 0x00, 0x02, 0x08]))
        self.assertEqual(frame[-1], sum(frame[:-1]) & 0xFF)
        self.assertEqual(len(frame), 14)

    def test_mouse_abs_report_clamps_and_little_endian(self):
        rep = hid.mouse_abs_report(1, 5000, 0x123)
        self.assertEqual(rep, bytes([0x02, 0x01, 0xFF, 0x0F, 0x23, 0x01, 0x00]))

    def test_mouse_rel_report_signed_clamps(self):
        # BIOS Setup 只聽相對報告：[buttons, dx, dy, wheel]，int8 截斷
        rep = hid.mouse_rel_report(1, 300, -300)
        self.assertEqual(rep, bytes([0x01, 127, 0x81, 0x00]))  # -127 -> 0x81

    def test_parse_combo_aliases(self):
        self.assertEqual(hid.parse_combo("Ctrl+Alt+Del"), ["ControlLeft", "AltLeft", "Delete"])
        self.assertEqual(hid.parse_combo("f2"), ["F2"])
        self.assertEqual(hid.parse_combo("Win+R"), ["MetaLeft", "KeyR"])
        with self.assertRaises(ToolError):
            hid.parse_combo("Ctrl+Nope")

    def test_char_to_code_us_layout(self):
        self.assertEqual(hid.char_to_code("A"), ("KeyA", True))
        self.assertEqual(hid.char_to_code("!"), ("Digit1", True))
        self.assertEqual(hid.char_to_code("/"), ("Slash", False))
        with self.assertRaises(ToolError):
            hid.char_to_code("中")


class ReleaseModeTests(unittest.TestCase):
    """按下用哪種滑鼠報告，放開就要用同一種；目標把兩種當成兩隻滑鼠。"""

    def setUp(self):
        self.backend = hid.FakeHid()
        self.state = hid.HidState(self.backend)

    def mouse_rows(self):
        return [(r["kind"], r["buttons"]) for r in self.backend.receipts()["receipts"]]

    def test_release_all_after_a_relative_press(self):
        self.state.mouse_button(0, True, rel=True)
        self.state.release_all()
        self.assertEqual(self.mouse_rows(), [("mouse_rel", 1), ("mouse_rel", 0)])

    def test_release_all_after_an_absolute_press(self):
        self.state.mouse_button(0, True)
        self.state.release_all()
        self.assertEqual(self.mouse_rows(), [("mouse", 1), ("mouse", 0)])

    def test_switching_mode_while_holding(self):
        self.state.mouse_button(0, True, rel=True)
        self.state.mouse_button(0, False, rel=False)
        self.assertEqual(self.mouse_rows(), [("mouse_rel", 1), ("mouse_rel", 0)])

    def test_nudge_is_bounded(self):
        manager = kvm.KvmManager(FakePerms(), lambda *a: None, backend=self.backend)
        self.addCleanup(manager.close)
        manager.start("d")
        manager.input([{"t": "mr", "dx": 10 ** 9, "dy": 0}])
        self.assertLessEqual(len(self.mouse_rows()), 33)


class HidStateTests(unittest.TestCase):
    def setUp(self):
        self.fake = hid.FakeHid()
        self.st = hid.HidState(self.fake)

    def rows(self):
        return self.fake.receipts()["receipts"]

    def test_nudge_splits_into_int8_steps(self):
        self.st.mouse_nudge(300, -260)
        rows = [r for r in self.rows() if r["kind"] == "mouse_rel"]
        self.assertEqual([(r["dx"], r["dy"]) for r in rows],
                         [(127, -127), (127, -127), (46, -6)])
        self.assertFalse(self.st.mouse_nudge(0, 0))
        self.assertEqual(sum(1 for r in self.rows() if r["kind"] == "mouse_rel"), 3)

    def test_button_in_rel_mode_rides_the_relative_report(self):
        # BIOS Setup 不收 0x04：相對模式下按下／放開必須掛在 0x05 的 buttons 欄
        self.st.mouse_button(0, True, rel=True)
        self.st.mouse_button(0, False, rel=True)
        rows = [r for r in self.rows() if r["kind"] == "mouse_rel"]
        self.assertEqual([r["buttons"] for r in rows], [0x01, 0x00])
        self.assertTrue(all(r["dx"] == 0 and r["dy"] == 0 for r in rows))

    def test_combo_reports_and_autorepeat_ignored(self):
        self.st.key_down("ControlLeft")
        self.st.key_down("KeyC")
        self.st.key_down("KeyC")  # browser auto-repeat: no extra report
        self.st.key_up("KeyC")
        self.st.key_up("ControlLeft")
        r = self.rows()
        self.assertEqual(len(r), 4)
        self.assertEqual(r[1]["mods"], ["ControlLeft"])
        self.assertEqual(r[1]["keys"], ["KeyC"])
        self.assertEqual(r[-1]["keys"], [])
        self.assertFalse(self.st.held())

    def test_six_key_rollover(self):
        for c in "ABCDEFG":
            self.st.key_down("Key" + c)
        self.assertEqual(len(self.st.keys), 6)
        self.assertEqual(self.rows()[-1]["keys"][0], "KeyB")

    def test_release_all_clears_keys_and_buttons(self):
        self.st.key_down("ShiftLeft")
        self.st.mouse_button(0, True)
        self.assertTrue(self.st.release_all())
        self.assertFalse(self.st.held())
        self.assertFalse(self.st.release_all())  # nothing held -> no report

    def test_unknown_code_rejected(self):
        with self.assertRaises(ToolError):
            self.st.key_down("NotAKey")


class KvmManagerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.perms = FakePerms()
        self.mgr = kvm.KvmManager(self.perms, lambda d, t, data: self.events.append((d, t, data)))
        self.addCleanup(self.mgr.close)

    def types(self):
        return [t for _, t, _ in self.events]

    def test_start_requires_permission(self):
        self.perms.level = "readonly"
        with self.assertRaises(ToolError) as ctx:
            self.mgr.start("sut1")
        self.assertEqual(ctx.exception.code, "PERMISSION_DENIED")

    def test_input_requires_session(self):
        with self.assertRaises(ToolError) as ctx:
            self.mgr.input([{"t": "kd", "code": "KeyA"}])
        self.assertEqual(ctx.exception.code, "KVM_NOT_ACTIVE")

    def test_typing_logged_as_counts_only(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "kd", "code": "KeyP"}, {"t": "ku", "code": "KeyP"},
                        {"t": "kd", "code": "KeyW"}, {"t": "ku", "code": "KeyW"},
                        {"t": "mm", "x": 100, "y": 200}])
        out = self.mgr.stop()
        self.assertFalse(out["active"])
        self.assertEqual(self.types(), ["kvm.start", "kvm.stop"])
        stop = self.events[-1][2]
        self.assertEqual((stop["keys"], stop["mouse"]), (2, 1))
        self.assertNotIn("KeyP", str(self.events))

    def test_special_key_logged_by_name(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "sp", "name": "ctrl_alt_del"}])
        self.assertIn(("sut1", "kvm.special", {"name": "ctrl_alt_del",
                                               "keys": "ControlLeft+AltLeft+Delete"}), self.events)
        r = self.mgr.receipts()["receipts"]
        self.assertEqual(r[2]["mods"], ["ControlLeft", "AltLeft"])
        self.assertEqual(r[2]["keys"], ["Delete"])
        self.assertFalse(self.mgr.state.held())

    def test_sysrq_holds_alt_then_sysrq_before_the_command(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "sp", "name": "sysrq_s"}])
        pressed = [(r["mods"], r["keys"]) for r in self.mgr.receipts()["receipts"] if r.get("keys")]
        self.assertEqual(pressed[:2], [(["AltLeft"], ["PrintScreen"]),
                                       (["AltLeft"], ["PrintScreen", "KeyS"])])
        self.assertFalse(self.mgr.state.held())

    def test_keep_awake_moves_and_returns_then_ends(self):
        self.mgr._last_input -= 100
        self.mgr.keep_awake("sut1", every_sec=60, hours=1)
        with self.mgr._lock:
            self.mgr._awake_step()
            self.mgr._awake_step()                       # not due again yet
            before = self.mgr.status()["awake"]
            self.mgr._awake["until"] = 0
            self.mgr._awake_step()
        self.assertEqual((before["moves"], before["every_sec"]), (1, 60))
        self.assertNotIn("awake", self.mgr.status())
        self.assertEqual(self.types(), ["kvm.awake_start", "kvm.awake_stop"])

    def test_keep_awake_waits_while_in_use_and_needs_permission(self):
        self.mgr._last_input -= 100
        self.mgr.key("sut1", "F2")
        self.mgr.keep_awake("sut1")
        with self.mgr._lock:
            self.mgr._awake_step()
            self.assertEqual(self.mgr.status()["awake"]["moves"], 0)
        self.perms.level = "readonly"
        with self.mgr._lock:
            self.mgr._awake_step()
        self.assertNotIn("awake", self.mgr.status())
        with self.assertRaises(ToolError):
            self.mgr.keep_awake("sut1")

    def test_permission_revoked_mid_session_stops(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "kd", "code": "ShiftLeft"}])
        self.perms.level = "readonly"
        with self.assertRaises(ToolError):
            self.mgr.input([{"t": "kd", "code": "KeyA"}])
        self.assertFalse(self.mgr.status()["active"])
        self.assertFalse(self.mgr.state.held())
        self.assertEqual(self.events[-1][2]["reason"], "permission_revoked")

    def test_other_sut_busy(self):
        self.mgr.start("sut1")
        with self.assertRaises(ToolError) as ctx:
            self.mgr.start("sut2")
        self.assertEqual(ctx.exception.code, "KVM_BUSY")

    def test_watchdog_releases_stale_keys(self):
        with mock.patch.object(kvm, "STALE_RELEASE_SEC", 0.3):
            self.mgr.start("sut1")
            self.mgr.input([{"t": "kd", "code": "F2"}])
            deadline = time.monotonic() + 3
            while self.mgr.state.held() and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertFalse(self.mgr.state.held())
        self.assertIn("kvm.auto_release", self.types())

    def test_heartbeat_keeps_key_held(self):
        with mock.patch.object(kvm, "STALE_RELEASE_SEC", 0.6):
            self.mgr.start("sut1")
            self.mgr.input([{"t": "kd", "code": "F2"}])
            for _ in range(6):
                time.sleep(0.2)
                self.mgr.input([{"t": "hb"}])
            self.assertTrue(self.mgr.state.held())

    def test_bad_batches_rejected(self):
        self.mgr.start("sut1")
        for bad in ([{"t": "zz"}], [{"t": "mm", "x": "1", "y": 2}], "x",
                    [{"t": "hb"}] * (kvm.MAX_BATCH + 1)):
            with self.assertRaises(ToolError):
                self.mgr.input(bad)

    def test_ai_key_hold(self):
        t0 = time.monotonic()
        out = self.mgr.key("sut1", "Shift+F10", hold_ms=300)
        self.assertGreaterEqual(time.monotonic() - t0, 0.28)
        self.assertEqual(out["hold_ms"], 300)
        self.assertEqual(self.events[-1][2], {"keys": "ShiftLeft+F10", "repeat": 1, "hold_ms": 300})
        with self.assertRaises(ToolError):
            self.mgr.key("sut1", "F2", repeat=3, hold_ms=10_000)

    def test_status_counts_ai_mouse_actions_only(self):
        """The page keeps track of the BIOS pointer and re-aligns when the AI moved it."""
        before = self.mgr.status()["ai_mouse"]
        self.mgr.key("sut1", "Enter")
        self.assertEqual(self.mgr.status()["ai_mouse"], before)
        self.mgr.mouse("sut1", dx=5, dy=5)
        self.assertEqual(self.mgr.status()["ai_mouse"], before + 1)

    def test_ai_key_type_mouse(self):
        self.mgr.key("sut1", "F2", repeat=3, interval_ms=0)
        r = self.mgr.receipts()["receipts"]
        self.assertEqual([x["keys"] for x in r], [["F2"], []] * 3)
        self.mgr.type_text("sut1", "Ab!", interval_ms=0)
        self.assertEqual(self.events[-1], ("sut1", "hid.type", {"chars": 3}))
        pos = self.mgr.mouse("sut1", x=4095, y=0, button="right", action="click")
        self.assertEqual((pos["x"], pos["y"], pos["buttons"]), (4095, 0, 0))
        with self.assertRaises(ToolError):
            self.mgr.type_text("sut1", "密碼")
        self.perms.level = "readonly"
        with self.assertRaises(ToolError):
            self.mgr.key("sut1", "Enter")

    def test_ai_key_does_not_release_human_held_key(self):
        # One-KVM rule: an injection touches only its own keys. The removed
        # release_all() used to lift a human's held F2 silently.
        self.mgr.start("sut1")
        self.mgr.input([{"t": "kd", "code": "F2"}])
        self.mgr.key("sut1", "Enter", interval_ms=0)
        r = self.mgr.receipts()["receipts"]
        self.assertEqual(r[-1]["keys"], ["F2"])     # F2 still down after the tap
        self.assertTrue(self.mgr.state.held())
        self.mgr.input([{"t": "ku", "code": "F2"}])
        self.assertFalse(self.mgr.state.held())

    def test_ai_type_text_keeps_held_modifier_pressed(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "kd", "code": "ShiftLeft"}])
        self.mgr.type_text("sut1", "ab", interval_ms=0)
        r = self.mgr.receipts()["receipts"]
        self.assertEqual(r[-1]["mods"], ["ShiftLeft"])  # human's Shift survives
        self.assertEqual(r[-1]["keys"], [])
        self.assertTrue(self.mgr.state.held())

    def test_shifted_character_is_two_reports(self):
        self.mgr.type_text("sut1", "A", speed="fast")
        r = self.mgr.receipts()["receipts"]
        self.assertEqual([(x["mods"], x["keys"]) for x in r],
                         [(["ShiftLeft"], ["KeyA"]), ([], [])])

    def test_repeated_character_is_released_in_between(self):
        self.mgr.type_text("sut1", "aa", speed="fast")
        self.assertEqual([x["keys"] for x in self.mgr.receipts()["receipts"]],
                         [["KeyA"], [], ["KeyA"], []])

    def test_typing_keeps_reports_apart(self):
        for speed, step in kvm.TYPE_STEP_MS.items():
            t0 = time.perf_counter()
            self.mgr.type_text("sut1", "abcde", speed=speed)
            # ten reports, nine gaps; sleep() never returns early
            self.assertGreaterEqual(time.perf_counter() - t0, 9 * step / 1000 * 0.95, speed)
        with self.assertRaises(ToolError):
            self.mgr.type_text("sut1", "a", speed="warp")

    def test_paste_event_types_and_rejects_before_sending(self):
        self.mgr.start("sut1")
        self.mgr.input([{"t": "tx", "text": "aB"}])
        self.assertEqual(len(self.mgr.receipts()["receipts"]), 4)
        for bad in ("", "x" * 33, "a中", 5):
            with self.assertRaises(ToolError):
                self.mgr.input([{"t": "tx", "text": bad}])
        self.assertEqual(len(self.mgr.receipts()["receipts"]), 4)

    def test_actions_run_in_order(self):
        out = self.mgr.actions("sut1", [
            {"type": "text", "text": "ls", "speed": "fast"}, {"type": "key", "keys": "Enter"},
            {"type": "wait", "ms": 1}, {"type": "mouse", "x": 10, "y": 20}])
        self.assertEqual(out, {"done": 4})
        r = self.mgr.receipts()["receipts"]
        self.assertEqual([x["keys"] for x in r if x["kind"] == "keyboard" and x["keys"]],
                         [["KeyL"], ["KeyS"], ["Enter"]])
        self.assertEqual((r[-1]["kind"], r[-1]["x"]), ("mouse", 10))

    def test_actions_check_everything_before_sending(self):
        good = {"type": "key", "keys": "Enter"}
        for bad in ({"type": "text", "text": "中"}, {"type": "key", "keys": "Nope"},
                    {"type": "key"}, {"type": "text"}, {"type": "wait"}, {"type": "wait", "ms": 9999},
                    {"type": "mouse", "x": -1}, {"type": "mouse", "action": "hug"},
                    {"type": "mouse", "rel": 1}, {"type": "key", "keys": "F2", "repeat": "3"},
                    {"type": "key", "keys": "F2", "speed": "fast"}, {"type": "boom"}, "x"):
            with self.assertRaises(ToolError, msg=str(bad)):
                self.mgr.actions("sut1", [good, bad])
        for batch in ([], "x", [good] * (kvm.MAX_ACTIONS + 1), [{"type": "wait", "ms": 5000}] * 6):
            with self.assertRaises(ToolError):
                self.mgr.actions("sut1", batch)
        self.assertEqual(self.mgr.receipts()["receipts"], [])
        self.perms.level = "readonly"
        with self.assertRaises(ToolError):
            self.mgr.actions("sut1", [good])

    def test_actions_say_how_far_they_got(self):
        with mock.patch.object(self.mgr, "key", side_effect=ToolError("HID_DISCONNECTED", "斷線", 503)):
            with self.assertRaises(ToolError) as cm:
                self.mgr.actions("sut1", [{"type": "text", "text": "a"}, {"type": "key", "keys": "Enter"}])
        self.assertEqual(cm.exception.code, "HID_DISCONNECTED")
        self.assertIn("前面 1 個已經送出", cm.exception.message)


if __name__ == "__main__":
    unittest.main()
