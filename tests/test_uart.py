"""M1-2：UART 層（列舉、識別鍵、開埠、錯誤映射）。"""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core import uart  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402


class FakeInfo:
    def __init__(self, device, hwid, location=None, description="fake"):
        self.device, self.hwid, self.location, self.description = device, hwid, location, description


class EnumerationTests(unittest.TestCase):
    def test_device_key_prefers_vid_pid_serial(self):
        info = FakeInfo("COM9", "USB VID:PID=0403:6001 SER=AJ00B8IKA LOCATION=1-2:x")
        self.assertEqual(uart.device_key(info), "vid:0403-pid:6001-sn:AJ00B8IKA")

    def test_device_key_falls_back_to_location(self):
        info = FakeInfo("COM9", "USB VID:PID=1A86:7523 LOCATION=1-3:x", location="1-3:x")
        self.assertEqual(uart.device_key(info), "vid:1a86-pid:7523-loc:1-3:x")

    def test_device_key_falls_back_to_hwid(self):
        info = FakeInfo("COM1", "")
        self.assertEqual(uart.device_key(info), "hwid:com1")

    def test_resolve_device_round_trip(self):
        ports = uart.list_ports_info()
        for row in ports:
            self.assertEqual(uart.resolve_device(row["key"], ports), row["device"])

    def test_list_ports_shape(self):
        for row in uart.list_ports_info(owned=("COMzz",)):
            for field in ("device", "description", "hwid", "vid", "pid", "serial", "key", "open_by_us"):
                self.assertIn(field, row)


class ValidationTests(unittest.TestCase):
    def test_bad_baud(self):
        with self.assertRaises(ToolError) as ctx:
            uart.PortConfig("COM9", baudrate=99).validate()
        self.assertEqual(ctx.exception.code, "INVALID_SERIAL_CONFIG")

    def test_bad_parity_bits_flow(self):
        for kwargs in ({"parity": "space2"}, {"bytesize": 9}, {"stopbits": 3}, {"flow": ("magic",)}):
            with self.assertRaises(ToolError):
                uart.PortConfig("COM9", **kwargs).validate()


class LoopbackTests(unittest.TestCase):
    def test_round_trip_over_loop_url(self):
        port = uart.open_port(uart.PortConfig(device="LOOP", url="loop://"))
        try:
            payload = b"bios-automation-m1-2"
            port.write(payload)
            self.assertEqual(port.read(len(payload)), payload)
        finally:
            port.close()


def _real_port():
    return next((row["device"] for row in uart.list_ports_info()
                 if row["device"] not in ("COM1",) and (row["vid"] or "").startswith("04")), None) \
        or next((row["device"] for row in uart.list_ports_info() if row["vid"]), None)


@unittest.skipUnless(_real_port(), "需要實體 USB serial 裝置")
class RealPortTests(unittest.TestCase):
    """實機列於驗收報告的「實機測試」欄。"""

    def setUp(self):
        self.device = _real_port()
        # The bench's only USB adapter is often spoken for: a daemon started with a
        # ch9329 backend keeps its port open for the whole session. Take the port
        # briefly to tell "no hardware" apart from "hardware someone else owns".
        try:
            probe = uart.open_port(uart.PortConfig(device=self.device))
        except ToolError as exc:
            self.skipTest(f"{self.device} 無法開啟（可能是 daemon 的 HID 後端占用）：{exc.message}")
        probe.close()

    def test_open_close_keeps_control_lines_low(self):
        port = uart.open_port(uart.PortConfig(device=self.device))
        try:
            self.assertTrue(port.is_open)
            self.assertFalse(bool(port.dtr))
            self.assertFalse(bool(port.rts))
        finally:
            port.close()

    def test_second_open_reports_port_busy(self):
        port = uart.open_port(uart.PortConfig(device=self.device))
        try:
            with self.assertRaises(ToolError) as ctx:
                uart.open_port(uart.PortConfig(device=self.device))
            self.assertEqual(ctx.exception.code, "PORT_BUSY")
        finally:
            port.close()

    def test_missing_port_reports_not_found(self):
        free = next(f"COM{n}" for n in range(200, 250)
                    if not any(row["device"] == f"COM{n}" for row in uart.list_ports_info()))
        self.assertIsNone(uart.resolve_device(f"vid:dead-pid:beef-sn:{free}"))
        with self.assertRaises(ToolError) as ctx:
            uart.open_port(uart.PortConfig(device=free))
        self.assertEqual(ctx.exception.code, "PORT_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
