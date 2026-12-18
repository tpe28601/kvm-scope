"""M1-4：統一 SUT Manager（三拓撲、裝置重識別、占用保護）＋四級權限。"""

from pathlib import Path
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from kvm_scope.core import uart  # noqa: E402
from kvm_scope.core.capture import CaptureManager  # noqa: E402
from kvm_scope.core.sut import SutManager, has_console  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.permissions import PermissionStore, at_least  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402


class _FakeRow:
    def __init__(self, device, key):
        self.device, self.key = device, key


PRISTINE_PORTS = [{"device": "COM10", "key": "vid:0403-pid:6001-sn:AAA"},
                  {"device": "COM11", "key": "vid:1a86-pid:7523-sn:BBB"}]
FAKE_PORTS = []  # per-test mutable copy, reset in SutTestCase.setUp


def _fresh_ports():
    return [dict(r) for r in PRISTINE_PORTS]


class SutTestCase(unittest.TestCase):
    def setUp(self):
        global FAKE_PORTS
        FAKE_PORTS = _fresh_ports()  # each test starts from a clean, mutable snapshot
        self.root = tempfile.mkdtemp(prefix="ba-sut-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = Storage(self.root)
        self.capture = CaptureManager(self.store)
        self.perms = PermissionStore(self.root)
        self.suts = SutManager(self.store, self.capture, self.perms)
        # Pin enumeration to a fake world so resolution is deterministic.
        self._real_list = uart.list_ports_info
        self._real_resolve = uart.resolve_device
        uart.list_ports_info = lambda owned=(): [dict(r) for r in FAKE_PORTS]
        uart.resolve_device = lambda key, ports=None: next(
            (r["device"] for r in FAKE_PORTS if r["key"] == key), None)
        self.addCleanup(self._restore)

    def _restore(self):
        uart.list_ports_info = self._real_list
        uart.resolve_device = self._real_resolve


class RegisterTests(SutTestCase):
    def test_separate_uart(self):
        meta = self.suts.register("sut-a", "Bench", "separate_uart", {
            "log": {"key": "vid:0403-pid:6001-sn:AAA"},
            "console": {"key": "vid:1a86-pid:7523-sn:BBB"}})
        self.assertEqual(meta["topology"], "separate_uart")
        live = self.suts.get("sut-a")
        self.assertEqual(live["ports"]["log"]["current_device"], "COM10")
        self.assertEqual(live["ports"]["console"]["current_device"], "COM11")

    def test_log_only_has_no_console(self):
        self.suts.register("sut-b", "LogB", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        live = self.suts.get("sut-b")
        self.assertIsNone(live["ports"]["console"])
        with self.assertRaises(ToolError) as ctx:
            self.suts.open_console("sut-b")
        self.assertEqual(ctx.exception.code, "TOPOLOGY_NO_CONSOLE")

    def test_shared_console_reuses_log_port(self):
        self.suts.register("sut-c", "Shared", "shared_uart",
                           {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        factory, info = self.suts.open_console("sut-c")
        self.assertEqual(info["device"], "COM10")  # shared → same wire as log
        self.assertEqual(info["role"], "console")

    def test_separate_requires_console_binding(self):
        with self.assertRaises(ToolError):
            self.suts.register("sut-x", "X", "separate_uart", {"log": {"key": "k"}})

    def test_log_only_rejects_extra_console(self):
        with self.assertRaises(ToolError):
            self.suts.register("sut-x", "X", "log_only",
                               {"log": {"key": "k"}, "console": {"key": "k2"}})

    def test_bad_id_and_duplicate(self):
        for bad in ("", "../x", "a b", "x" * 65):
            with self.assertRaises(ToolError):
                self.suts.register(bad, "n", "log_only", {"log": {"key": "k"}})
        self.suts.register("dup", "n", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        with self.assertRaises(ToolError) as ctx:
            self.suts.register("dup", "n", "log_only", {"log": {"key": "k"}})
        self.assertEqual(ctx.exception.code, "SUT_EXISTS")

    def test_serial_config_validated_at_register(self):
        with self.assertRaises(ToolError) as ctx:
            self.suts.register("bad", "n", "log_only",
                               {"log": {"key": "k", "serial": {"baudrate": 42}}})
        self.assertEqual(ctx.exception.code, "INVALID_SERIAL_CONFIG")


class KvmOnlyTests(SutTestCase):
    """kvm_only: HDMI capture plus CH9329 HID, with no serial wire at all."""

    def test_registers_without_any_port(self):
        meta = self.suts.register("sut-k", "KvmBench", "kvm_only", {})
        self.assertEqual(meta["topology"], "kvm_only")
        self.assertIsNone(meta["ports"]["log"])
        self.assertIsNone(meta["ports"]["console"])
        live = self.suts.get("sut-k")          # live resolution must not crash on nulls
        self.assertIsNone(live["ports"]["log"])
        self.assertIsNone(live["ports"]["console"])
        self.assertEqual([d["sut_id"] for d in self.suts.list()], ["sut-k"])

    def test_no_uart_channels(self):
        self.suts.register("sut-k", "KvmBench", "kvm_only", {})
        with self.assertRaises(ToolError) as ctx:
            self.suts.open_log("sut-k")
        self.assertEqual(ctx.exception.code, "TOPOLOGY_NO_LOG")
        with self.assertRaises(ToolError) as ctx:
            self.suts.open_console("sut-k")
        self.assertEqual(ctx.exception.code, "TOPOLOGY_NO_CONSOLE")

    def test_switching_to_kvm_only_drops_stale_bindings(self):
        self.suts.register("sut-k", "KvmBench", "separate_uart", {
            "log": {"key": "vid:0403-pid:6001-sn:AAA"},
            "console": {"key": "vid:1a86-pid:7523-sn:BBB"}})
        self.suts.update("sut-k", topology="kvm_only")
        meta = self.suts.get("sut-k", live=False)
        self.assertIsNone(meta["ports"]["log"])
        self.assertIsNone(meta["ports"]["console"])

    def test_switching_back_requires_a_log_port_again(self):
        # A kvm_only SUT stores {"log": None}; going back to a UART topology
        # must ask for a port instead of normalizing None into a binding.
        self.suts.register("sut-k", "KvmBench", "kvm_only", {})
        with self.assertRaises(ToolError) as ctx:
            self.suts.update("sut-k", topology="log_only")
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")
        self.assertIn("log", ctx.exception.message)
        self.suts.update("sut-k", topology="log_only",
                         ports={"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        self.assertEqual(self.suts.get("sut-k")["ports"]["log"]["current_device"], "COM10")

    def test_survives_manager_restart(self):
        self.suts.register("sut-k", "KvmBench", "kvm_only", {}, note="HDMI＋CH9329")
        again = SutManager(self.store, self.capture, self.perms)
        meta = again.get("sut-k")
        self.assertEqual(meta["topology"], "kvm_only")
        self.assertEqual(meta["note"], "HDMI＋CH9329")

    def test_has_console(self):
        self.assertFalse(has_console("log_only"))
        self.assertFalse(has_console("kvm_only"))
        self.assertTrue(has_console("shared_uart"))
        self.assertTrue(has_console("separate_uart"))


class LiveTests(SutTestCase):
    def test_replug_resolves_new_com_number(self):
        self.suts.register("sut-a", "Bench", "log_only",
                           {"log": {"key": "vid:0403-pid:6001-sn:AAA", "device_hint": "COM10"}})
        # Simulate a re-plug: Windows renumbers COM10 -> COM30, same USB identity.
        FAKE_PORTS[0]["device"] = "COM30"
        live = self.suts.get("sut-a")
        self.assertEqual(live["ports"]["log"]["current_device"], "COM30")
        self.assertTrue(live["ports"]["log"]["present"])

    def test_unplugged_reports_absent(self):
        self.suts.register("sut-a", "Bench", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        FAKE_PORTS.pop(0)  # adapter removed
        live = self.suts.get("sut-a")
        self.assertFalse(live["ports"]["log"]["present"])
        with self.assertRaises(ToolError) as ctx:
            self.suts.open_log("sut-a")
        self.assertEqual(ctx.exception.code, "PORT_NOT_FOUND")


class PermissionTests(SutTestCase):
    def test_default_readonly_and_escalate_local_only(self):
        self.suts.register("sut-a", "Bench", "shared_uart", {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        live = self.suts.get("sut-a")
        self.assertEqual(live["effective_permission"], "readonly")
        self.perms.set_level("sut-a", "console_hid")
        self.assertEqual(self.suts.get("sut-a")["effective_permission"], "console_hid")

    def test_require_denies_below_level(self):
        self.perms.set_level("sut-a", "readonly")
        with self.assertRaises(ToolError) as ctx:
            self.perms.require("sut-a", "console_hid")
        self.assertEqual(ctx.exception.code, "PERMISSION_DENIED")
        self.perms.set_level("sut-a", "flash")
        self.assertEqual(self.perms.require("sut-a", "power"), "flash")

    def test_ordering(self):
        self.assertTrue(at_least("flash", "readonly"))
        self.assertFalse(at_least("readonly", "console_hid"))
        self.assertTrue(at_least("console_hid", "console_hid"))

    def test_persistence_across_manager_restart(self):
        self.suts.register("sut-a", "Bench", "log_only", {"log": {"key": "vid:0403-pid:6001-sn:AAA"}})
        again = SutManager(Storage(self.root), self.capture, self.perms)  # fresh cache
        self.assertEqual(again.get("sut-a")["sut_id"], "sut-a")


if __name__ == "__main__":
    unittest.main()


class OldDutDataTests(unittest.TestCase):
    """0.7.0 and older called the test machine DUT: duts/ and dut_id on disk."""

    def test_old_folder_moved_with_backup_and_old_key_read(self):
        root = tempfile.mkdtemp(prefix="ba-sut-old-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        os.makedirs(os.path.join(root, "duts"))
        old = {"dut_id": "bench-a", "name": "A", "topology": "kvm_only", "permission": "readonly",
               "ports": {}, "note": ""}
        with open(os.path.join(root, "duts", "bench-a.json"), "w", encoding="utf-8") as fh:
            json.dump(old, fh)
        store = Storage(root)
        suts = SutManager(store, CaptureManager(store), PermissionStore(root))
        self.assertFalse(os.path.exists(os.path.join(root, "duts")))
        backups = os.listdir(os.path.join(root, "backup"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(os.path.exists(os.path.join(root, "backup", backups[0], "bench-a.json")))
        self.assertEqual(suts.get("bench-a", live=False)["sut_id"], "bench-a")
        self.assertEqual([m["sut_id"] for m in suts.list()], ["bench-a"])
