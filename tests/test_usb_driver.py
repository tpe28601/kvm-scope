"""USB 轉串口驅動：認出缺驅動的裝置、檢查原廠 ZIP。不會真的安裝。"""

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import usb_driver  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402

CH340 = ("USB\\VID_1A86&PID_7523\\5&1", 28, {})
INF = "[Version]\nCatalogFile=ch341.cat\nDriverVer={date},1.0\n[M.NTamd64]\n%x%=I,USB\\VID_1A86&PID_7523\n"


def archive(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name.replace("__", "/").replace("_dot_", "."), text)
    return out.getvalue()


class ScanTests(unittest.TestCase):
    def test_missing_and_ready(self):
        out = usb_driver.scan([
            CH340, ("USB\\VID_046D&PID_C52B\\1", 28, {}),                     # somebody else's device
            ("USB\\VID_0403&PID_6001\\A", 0, {"version": "2.12"}),            # the bus half has no port
            ("FTDIBUS\\VID_0403+PID_6001+A\\0000", 0, {"port": "COM5", "version": "2.12"})])
        self.assertEqual([(m["maker"], m["chip"], m["id"]) for m in out["missing"]],
                         [("WCH", "CH340", "VID_1A86&PID_7523")])
        self.assertEqual([(r["port"], r["version"]) for r in out["ready"]], [("COM5", "2.12")])

    def test_this_computer_can_be_read(self):
        self.assertEqual(set(usb_driver.scan()), {"missing", "ready"})


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root, self.ran = Path(temp.name), []
        self.devices, self.code, self.trusted = [CH340], 0, True

    def install(self, data):
        def run(inf):
            self.ran.append(inf.read_text())
            self.devices = []
            return self.code
        setup = usb_driver.DriverSetup(self.root, scan=lambda: usb_driver.scan(self.devices), run=run,
                                       signed=lambda inf: self.trusted)
        try:
            return setup.install(io.BytesIO(data), len(data))
        finally:
            self.assertFalse((self.root / "driver-temp").exists())

    def refused(self, data, code):
        with self.assertRaises(ToolError) as caught:
            self.install(data)
        self.assertEqual(caught.exception.code, code)

    def test_installs_the_newest_copy_that_fits(self):
        data = archive(old__ch341_dot_inf=INF.format(date="01/02/2019"), new__CH341_dot_INF=INF.format(date="09/16/2024"),
                       other_dot_inf="[M.NTamd64]\nUSB\\VID_9999&PID_0001")
        self.assertEqual(self.install(data), {"missing": [], "ready": [], "restart": False})
        self.assertEqual(len(self.ran), 1)
        self.assertIn("2024", self.ran[0])

    def test_restart_is_reported(self):
        self.code = 3010
        self.assertTrue(self.install(archive(a_dot_inf=INF.format(date="1/1/2024")))["restart"])

    def test_refusals(self):
        good = archive(a_dot_inf=INF.format(date="1/1/2024"))
        self.refused(b"not a zip", "DRIVER_BAD_ZIP")
        self.refused(archive(readme_dot_txt="x"), "DRIVER_NO_MATCH")
        self.trusted = False
        self.refused(good, "DRIVER_NOT_SIGNED")
        self.assertEqual(self.ran, [])
        self.trusted, self.code = True, 5
        self.refused(good, "DRIVER_FAILED")
        self.devices = []
        self.refused(good, "DRIVER_NOT_NEEDED")

    def test_an_inf_without_its_catalogue_is_not_signed(self):
        path = self.root / "a.inf"
        path.write_text(INF.format(date="1/1/2024"))
        self.assertFalse(usb_driver.signed(path))


if __name__ == "__main__":
    unittest.main()
