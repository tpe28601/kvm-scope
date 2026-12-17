"""聽測試機的聲音：認出擷取卡、開始、停止、斷線（不碰真的音效裝置）。"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import audio  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class FakeSystem:
    def __init__(self, fail=False):
        self.fail, self.used = fail, []

    def inputs(self):
        return [(0, "麥克風 (Some Headset)"), (1, "數位音效介面 (2- ACME HDMI Captu")]

    def relay(self, device, stop, heard):
        self.used.append(device)
        heard(3)
        if self.fail:
            raise OSError("no data")
        heard(12000)
        stop.wait(5)


class AudioTests(unittest.TestCase):
    def test_names(self):
        self.assertTrue(audio.matches("數位音效介面 (2- ACME HDMI Captu", "ACME HDMI Capture"))
        self.assertTrue(audio.matches("Digital Audio Interface (ACME HDMI Capture)", "ACME HDMI Capture"))
        for other in ("麥克風 (Some Headset)", "", "()", "麥克風"):
            self.assertFalse(audio.matches(other, "ACME HDMI Capture"), other)

    def test_start_uses_the_card_and_stop_ends_it(self):
        system = FakeSystem()
        mon = audio.AudioMonitor(system)
        self.addCleanup(mon.stop)
        mon.start("ACME HDMI Capture")
        time.sleep(0.1)
        self.assertEqual(system.used, [1])
        self.assertTrue(mon.status()["listening"] and mon.status()["heard"])
        self.assertFalse(mon.stop()["listening"])

    def test_never_falls_back_to_another_microphone(self):
        mon = audio.AudioMonitor(FakeSystem())
        with self.assertRaises(ToolError) as ctx:
            mon.start("Other Card")
        self.assertEqual(ctx.exception.code, "AUDIO_NO_INPUT")
        with self.assertRaises(ToolError):
            mon.start(None)

    def test_a_lost_card_is_reported(self):
        mon = audio.AudioMonitor(FakeSystem(fail=True))
        mon.start("ACME HDMI Capture")
        time.sleep(0.1)
        self.assertFalse(mon.status()["listening"])
        self.assertIn("no data", mon.status()["error"])


if __name__ == "__main__":
    unittest.main()
