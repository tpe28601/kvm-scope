"""BIOS guard: keys the AI may not press in Setup, and stopping an AI that guesses."""

from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvm_scope.core import bios_guard  # noqa: E402
from kvm_scope.core.bios_guard import BiosGuard  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class Bench:
    def __init__(self):
        self.meta = {"sut_id": "a"}
        self.text = "System Setup   0 changes were made"
        self.picture = b"one"
        self.events = []
        self.guard = BiosGuard(lambda sut_id: self.meta, self.frame, self.read, self.event)

    def frame(self):
        if self.picture is None:
            raise ToolError("VIDEO_NOT_OPEN", "closed", 409)
        return {}, self.picture

    def read(self, jpeg):
        if self.text is None:
            raise ToolError("OCR_NOT_INSTALLED", "no ocr", 409)
        return self.text

    def event(self, sut_id, kind, data):
        self.events.append(kind)


def fake_shrink(jpeg):
    return (64, 36, 16, 9, jpeg.ljust(144, b"\0"))


class ToolTextTests(unittest.TestCase):
    def test_the_ai_is_told_where_to_see_the_lock(self):
        import mcp_server
        for name in ("list_suts", "hid_key"):
            text = mcp_server.TOOLS[name]["description"]
            self.assertIn("stopped", text)
            self.assertIn("SCREEN_NOT_CHANGING", text)


@mock.patch.object(bios_guard.framediff, "shrink", fake_shrink)
class KeyTests(unittest.TestCase):
    def setUp(self):
        self.b = Bench()

    def assertBlocked(self, keys):
        with self.assertRaises(ToolError) as cm:
            self.b.guard.check("a", keys)
        self.assertEqual(cm.exception.code, "BIOS_KEY_BLOCKED")

    def test_blocked_keys_in_setup(self):
        self.assertBlocked(["Esc"])
        self.assertBlocked(["f10"])
        self.assertBlocked(["Ctrl+Alt+Del"])
        self.assertBlocked(["AltRight+ControlRight+Delete"])   # either side, any order
        self.assertEqual(self.b.events.count("guard.key_blocked"), 4)

    def test_other_keys_pass(self):
        self.b.guard.check("a", ["Down", "Enter", "Alt+F4", "F2"])

    def test_windows_screen_lets_esc_through(self):
        self.b.text = "Recycle Bin  Start  Settings"
        self.b.guard.check("a", ["Esc", "F10"])

    def test_unknown_screen_blocks(self):
        self.b.text = None                       # no OCR
        self.assertBlocked(["Esc"])
        self.b.text, self.b.picture = "x", None  # no picture
        self.assertBlocked(["Esc"])

    def test_turned_off_or_own_list(self):
        self.b.meta["bios_guard"] = {"enabled": False}
        self.b.guard.check("a", ["Esc"])
        self.b.meta["bios_guard"] = {"block_keys": ["F9"]}
        self.b.guard.check("a", ["Esc"])
        self.assertBlocked(["F9"])


@mock.patch.object(bios_guard.framediff, "shrink", fake_shrink)
class StuckTests(unittest.TestCase):
    def setUp(self):
        self.b = Bench()
        self.b.meta["bios_guard"] = {"stuck_after": 3}

    def test_stops_after_unchanged_inputs_until_released(self):
        for _ in range(3):                      # first sight, then 2 unchanged
            self.b.guard.check("a", ["Down"])
        with self.assertRaises(ToolError) as cm:
            self.b.guard.check("a", ["Down"])
        self.assertEqual(cm.exception.code, "SCREEN_NOT_CHANGING")
        with self.assertRaises(ToolError):      # still stopped
            self.b.guard.check("a")
        self.assertTrue(self.b.guard.status("a")["stopped"])
        self.b.guard.release("a")
        self.b.guard.check("a", ["Down"])
        self.assertEqual(self.b.events, ["guard.stuck", "guard.released"])

    def test_changing_screen_resets(self):
        for i in range(10):
            self.b.picture = bytes([i * 20]) * 50
            self.b.guard.check("a", ["Down"])

    def test_picture_change_while_stopped_lets_go(self):
        for _ in range(4):
            try:
                self.b.guard.check("a")
            except ToolError:
                pass
        self.b.picture = b"\xff" * 50
        self.b.guard.check("a")

    def test_no_picture_never_blocks(self):
        self.b.picture = None
        for _ in range(10):
            self.b.guard.check("a", ["Down"])

    def test_zero_turns_it_off(self):
        self.b.meta["bios_guard"] = {"stuck_after": 0}
        for _ in range(10):
            self.b.guard.check("a")


class SettingsTests(unittest.TestCase):
    def test_check_settings(self):
        ok = bios_guard.check_settings({"enabled": False, "block_keys": ["Esc", "Ctrl+Alt+Del"],
                                        "stuck_after": 0})
        self.assertEqual(ok["block_keys"], ["Esc", "Ctrl+Alt+Del"])
        for bad in ({"x": 1}, {"enabled": "yes"}, {"block_keys": ["Nope"]},
                    {"stuck_after": 1}, {"stuck_after": 99}, []):
            with self.assertRaises(ToolError, msg=bad):
                bios_guard.check_settings(bad)

    def test_bios_words(self):
        self.assertTrue(bios_guard.looks_like_bios("Aptio Setup - AMI"))
        self.assertFalse(bios_guard.looks_like_bios("C:\\Windows\\System32>"))


if __name__ == "__main__":
    unittest.main()
