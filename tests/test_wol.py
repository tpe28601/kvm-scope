"""網路喚醒：MAC 檢查、封包內容、每張網卡都送。"""

import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import wol  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class WolTests(unittest.TestCase):
    def test_mac_forms(self):
        for text in ("00-11-22-aa-bb-cc", "0011.22aa.bbcc", " 001122AABBCC "):
            self.assertEqual(wol.parse_mac(text), "00:11:22:AA:BB:CC")
        self.assertEqual(wol.parse_mac(""), "")
        for bad in ("00:11:22", "zz:11:22:33:44:55", "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            with self.assertRaises(ToolError):
                wol.parse_mac(bad)

    def test_packet(self):
        data = wol.packet("00:11:22:AA:BB:CC")
        self.assertEqual((len(data), data[:6], data[6:12], data[-6:]),
                         (102, b"\xff" * 6, bytes.fromhex("001122aabbcc"), bytes.fromhex("001122aabbcc")))

    def test_one_dead_network_does_not_stop_the_others(self):
        sent = []

        class Sock:
            def __init__(self, *_):
                self.address = None

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def setsockopt(self, *_):
                pass

            def bind(self, address):
                if address[0] == "10.0.0.1":
                    raise OSError("gone")
                self.address = address[0]

            def sendto(self, data, to):
                sent.append((self.address, len(data), to))

        with mock.patch.object(wol.socket, "socket", Sock):
            self.assertEqual(wol.send("00:11:22:AA:BB:CC", ["10.0.0.1", "10.0.0.2"]), ["10.0.0.2"])
            self.assertEqual(sent, [("10.0.0.2", 102, ("255.255.255.255", 9))] * wol.REPEAT)
            with self.assertRaises(ToolError):
                wol.send("00:11:22:AA:BB:CC", [])


if __name__ == "__main__":
    unittest.main()
