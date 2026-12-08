"""M1-6 fix：識別鍵驗證（reviewer：`$` 錨定繞過、Windows 保留名稱）。"""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core.errors import ToolError  # noqa: E402
from bios_automation.core.names import check_dut_id, is_valid_dut_id  # noqa: E402


class NamesTests(unittest.TestCase):
    def test_valid_ids(self):
        for good in ("dut-a", "A", "d.ut_1-x", "z" * 64):
            self.assertTrue(is_valid_dut_id(good), good)

    def test_rejects_trailing_newline(self):
        # old regex anchored with `$` let "dut-a\n" through
        self.assertFalse(is_valid_dut_id("dut-a\n"))
        self.assertFalse(is_valid_dut_id("dut-a\nb"))

    def test_rejects_windows_reserved(self):
        for bad in ("CON", "con", "NUL.txt", "COM1", "com12", "LPT1", "PRN", "AUX"):
            self.assertFalse(is_valid_dut_id(bad), bad)

    def test_rejects_empty_and_long(self):
        for bad in ("", "-lead", "." + "x" * 10, "x" * 65, None, 123):
            self.assertFalse(is_valid_dut_id(bad), repr(bad))

    def test_check_raises_tool_error(self):
        with self.assertRaises(ToolError):
            check_dut_id("CON")
        self.assertEqual(check_dut_id("dut-ok"), "dut-ok")


class RotationValidationTests(unittest.TestCase):
    def test_rotation_bounds(self):
        from bios_automation.core.capture import validate_rotation
        self.assertEqual(validate_rotation(1024), 1024)
        for bad in (0, -5, True, "1024", None, 8 * 1024 ** 3):
            with self.assertRaises(ToolError, msg=repr(bad)):
                validate_rotation(bad)


if __name__ == "__main__":
    unittest.main()
