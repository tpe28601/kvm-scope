"""M1-1 驗證：vendored pyserial 完整性與 tool.json 合規。"""

from pathlib import Path
import json
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "vendor"))

import serial  # noqa: E402  （vendored，路徑先插入）


class VendorPyserialTests(unittest.TestCase):
    def test_package_imports_and_version(self):
        import serial
        self.assertEqual(serial.VERSION, "3.5")
        self.assertTrue(serial.Serial)
        self.assertTrue(serial.serialutil.SerialException)

    def test_rfc2217_removed(self):
        # 網路串口後端必須不存在（純本機政策，見 VENDOR-LICENSES.md）
        with self.assertRaises(ImportError):
            import serial.rfc2217  # noqa: F401
        self.assertFalse((REPO / "vendor" / "serial" / "rfc2217.py").exists())

    def test_network_urlhandlers_removed(self):
        # urlhandler 層的網路後端一併移除（socket/rfc2217/cp2110 都走 TCP）
        for name in ("protocol_socket", "protocol_rfc2217", "protocol_cp2110"):
            with self.assertRaises(ImportError):
                __import__(f"serial.urlhandler.{name}")
            self.assertFalse((REPO / "vendor" / "serial" / "urlhandler" / f"{name}.py").exists())
        # 本機測試用的 loop:// 後端要留且能用
        port = serial.serial_for_url("loop://", timeout=1)
        port.write(b"roundtrip-123")
        self.assertEqual(port.read(13), b"roundtrip-123")
        port.close()

    def test_list_ports_available(self):
        from serial.tools import list_ports
        ports = list(list_ports.comports())
        self.assertIsInstance(ports, list)  # 空清單也合法；只求可呼叫
        for item in ports:
            self.assertTrue(item.device)

    @unittest.skipUnless(sys.platform == "win32", "pyserial win32 backend")
    def test_win32_backend_imports(self):
        import serial.serialwin32
        import serial.win32
        self.assertTrue(serial.serialwin32.Serial)


class ToolManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((REPO / "tool.json").read_text(encoding="utf-8"))

    def test_required_fields(self):
        self.assertEqual(self.manifest["specVersion"], 1)
        self.assertEqual(self.manifest["kind"], "tool")
        self.assertEqual(self.manifest["id"], "bios-automation")
        self.assertEqual(self.manifest["web"]["defaultPort"], 8770)
        self.assertEqual(self.manifest["web"]["health"], "/api/health")

    def test_entries_are_repo_relative_and_slash(self):
        for section in ("web", "cli"):
            entry = self.manifest[section]["entry"]
            self.assertFalse(Path(entry).is_absolute())
            self.assertNotIn("\\", entry)
            # 路徑不得逃逸出 repo（. 與 .. 不允許）
            self.assertFalse(any(part in (".", "..") for part in entry.split("/")))


if __name__ == "__main__":
    unittest.main()
