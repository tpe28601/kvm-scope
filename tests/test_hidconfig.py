"""K2 HID 後端設定：hid.json、環境變數覆蓋、開啟失敗必須退回 fake。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kvm_scope.core import hidconfig  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class FakeBackend:
    name = "ch9329"

    def __init__(self, *a, **kw):
        self.args, self.kwargs = a, kw


class ConfigBase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.env = {}

    def tearDown(self):
        self._dir.cleanup()

    def cfg(self):
        return hidconfig.HidConfig(self.root, env=self.env)

    def write_json(self, text):
        (self.root / "hid.json").write_text(text, encoding="utf-8")


class DefaultTests(ConfigBase):
    def test_no_file_means_fake(self):
        backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIsNone(note)

    def test_build_never_raises_on_a_broken_file(self):
        self.write_json("{ this is not json")
        backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("hid.json", note)


class Ch9329SelectionTests(ConfigBase):
    def test_configured_port_is_used_as_is(self):
        self.write_json('{"backend": "ch9329", "port": "COM7", "baud": 115200}')
        with mock.patch.object(hidconfig.ch9329_mod, "Ch9329", FakeBackend):
            backend, note = self.cfg().build()
        self.assertEqual(backend.name, "ch9329")
        self.assertEqual(backend.args, ("COM7",))
        self.assertEqual(backend.kwargs, {"baud": 115200})
        self.assertIsNone(note)

    def test_missing_port_falls_back_with_an_explanation(self):
        self.write_json('{"backend": "ch9329"}')
        backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("序列埠", note)

    def test_a_busy_port_falls_back_instead_of_killing_the_daemon(self):
        def boom(*a, **kw):
            raise ToolError("PORT_BUSY", "COM7 已被其他程式占用", 409)

        self.write_json('{"backend": "ch9329", "port": "COM7"}')
        with mock.patch.object(hidconfig.ch9329_mod, "Ch9329", boom):
            backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("已被其他程式占用", note)

    def test_a_wedged_driver_falls_back_too(self):
        def explode(*a, **kw):
            raise OSError("driver wedged")

        self.write_json('{"backend": "ch9329", "port": "COM7"}')
        with mock.patch.object(hidconfig.ch9329_mod, "Ch9329", explode):
            backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("driver wedged", note)

    def test_an_unknown_backend_falls_back_not_raises(self):
        self.write_json('{"backend": "vmware"}')
        backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("vmware", note)

    def test_a_bad_baud_falls_back_not_raises(self):
        self.write_json('{"backend": "ch9329", "port": "COM7", "baud": "fast"}')
        backend, note = self.cfg().build()
        self.assertEqual(backend.name, "fake")
        self.assertIn("鮑率", note)


class EnvironmentOverrideTests(ConfigBase):
    def test_env_selects_the_backend_without_touching_the_file(self):
        self.env.update({"BIOS_AUTOMATION_HID": "ch9329",
                         "BIOS_AUTOMATION_HID_PORT": "COM9",
                         "BIOS_AUTOMATION_HID_BAUD": "115200"})
        with mock.patch.object(hidconfig.ch9329_mod, "Ch9329", FakeBackend):
            backend, note = self.cfg().build()
        self.assertEqual(backend.name, "ch9329")
        self.assertEqual(backend.kwargs, {"baud": 115200})
        self.assertFalse((self.root / "hid.json").exists())

    def test_env_can_force_fake_over_the_file(self):
        self.write_json('{"backend": "ch9329", "port": "COM7"}')
        self.env["BIOS_AUTOMATION_HID"] = "fake"
        backend, _note = self.cfg().build()
        self.assertEqual(backend.name, "fake")


class SaveTests(ConfigBase):
    def test_a_com_name_is_stored_as_the_adapter_identity(self):
        rows = [{"device": "COM5", "key": "vid:0403-pid:6001-sn:A1"},
                {"device": "COM6", "key": "vid:1a86-pid:7523-loc:1-3"}]
        with mock.patch.object(hidconfig, "list_ports_info", lambda: rows):
            out = self.cfg().save(backend="ch9329", port="com5", baud=9600)
            self.assertEqual(out["config"]["port"], "vid:0403-pid:6001-sn:A1")
            # no serial number: the key follows the USB socket, keep the name
            out = self.cfg().save(backend="ch9329", port="COM6", baud=9600)
            self.assertEqual(out["config"]["port"], "COM6")

    def test_save_persists(self):
        out = self.cfg().save(backend="ch9329", port="COM8", baud=9600)
        self.assertEqual(out["config"]["port"], "COM8")
        self.assertIn('"ch9329"', (self.root / "hid.json").read_text(encoding="utf-8"))

    def test_save_rejects_ch9329_without_a_port(self):
        with self.assertRaises(ToolError) as ctx:
            self.cfg().save(backend="ch9329")
        self.assertEqual(ctx.exception.code, "HID_PORT_REQUIRED")

    def test_save_rejects_an_out_of_range_baud(self):
        with self.assertRaises(ToolError) as ctx:
            self.cfg().save(backend="ch9329", port="COM8", baud=99)
        self.assertEqual(ctx.exception.code, "HID_BAUD_INVALID")

    def test_a_saved_config_is_picked_up_next_start(self):
        self.cfg().save(backend="ch9329", port="COM8", baud=9600)
        with mock.patch.object(hidconfig.ch9329_mod, "Ch9329", FakeBackend):
            backend, note = self.cfg().build()
        self.assertEqual(backend.args, ("COM8",))
        self.assertIsNone(note)


class StatusTests(ConfigBase):
    def test_as_dict_reports_what_was_requested_and_the_note(self):
        cfg = self.cfg()
        cfg.build()
        out = cfg.as_dict()
        self.assertEqual(out["requested"]["backend"], "fake")
        self.assertIsNone(out["note"])


if __name__ == "__main__":
    unittest.main()
