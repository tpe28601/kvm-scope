"""read_screen: the OCR layout read turned into page / menu / options / focus."""

import json
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kvm_scope.core import screen  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def fixture(name):
    return json.loads((FIX / f"screen_{name}.json").read_text(encoding="utf-8"))


def opts(out):
    return {o["label"]: o["value"] for o in out["options"] if o["kind"] != "section"}


class GraphicalSetupTests(unittest.TestCase):
    """A graphical setup: left menu, focus frame, switches, value under each label."""

    def setUp(self):
        self.out = screen.parse(fixture("graphical"))

    def test_page_menu_and_counter(self):
        o = self.out
        self.assertEqual((o["kind"], o["style"], o["title"]), ("bios", "graphical", "System Setup"))
        self.assertEqual(o["page"], "Boot Configuration")
        self.assertEqual(o["changes"], 0)
        self.assertEqual(len(o["menu"]), 10)
        self.assertEqual([m["name"] for m in o["menu"] if m["selected"]], ["Boot Configuration"])
        self.assertEqual(o["buttons"], ["APPLY CHANGES", "EXIT"])

    def test_options_values_and_focus(self):
        self.assertEqual(opts(self.out), {
            "Boot Sequence": "Windows Boot Manager", "Secure Boot": "ON",
            "Secure Boot Mode": "Deployed Mode", "Expert Key Management": "OFF",
            "Enable PXE Boot Priority": "OFF"})
        self.assertEqual(self.out["focus"], "Secure Boot")
        sb = next(o for o in self.out["options"] if o["label"] == "Secure Boot")
        self.assertEqual((sb["kind"], sb["focused"]), ("switch", True))
        self.assertEqual(screen.summary(self.out), "BIOS Setup（圖形化） · 頁 Boot Configuration · 焦點 Secure Boot · 變更 0 項")

    def test_switch_wins_over_the_word(self):
        read = fixture("graphical")
        for s in read["switches"]:
            if s["y"] == 408:
                s["on"] = False         # the picture says off although the text says ON
        self.assertEqual(opts(screen.parse(read))["Secure Boot"], "OFF")

    def test_no_frame_no_focus_but_menu_still_found(self):
        read = fixture("graphical")
        read["frames"] = []
        out = screen.parse(read)
        self.assertEqual(len(out["menu"]), 10)
        self.assertIsNone(out["focus"])


class TextSetupTests(unittest.TestCase):
    """A text-mode setup: tab bar, label and [value] on one row, focus by colour."""

    def setUp(self):
        self.out = screen.parse(fixture("text"))

    def test_tabs_options_focus(self):
        o = self.out
        self.assertEqual((o["kind"], o["style"], o["menu"]), ("bios", "text", []))
        self.assertEqual([t["name"] for t in o["tabs"] if t["selected"]], ["Boot"])
        self.assertEqual(o["page"], "Boot")
        self.assertEqual(o["focus"], "Quiet Boot")
        values = opts(o)
        self.assertEqual(values["Quiet Boot"], "Enabled")
        self.assertEqual(values["Bootup NumLock State"], "ON")
        self.assertEqual(values["Setup Prompt Timeout"], "1")
        self.assertEqual([x["label"] for x in o["options"] if x["kind"] == "section"],
                         ["Boot Configuration", "Boot Option Priorities"])

    def test_help_and_keys(self):
        self.assertEqual(self.out["help"], ["Enables or disables Quiet Boot option"])
        self.assertIn("F10: Save & Exit", self.out["keys"])
        self.assertEqual(len(self.out["keys"]), 8)

    def test_letters_are_not_switches(self):
        self.assertEqual(self.out["style"], "text")


class KindTests(unittest.TestCase):
    def line(self, text, y, x=10):
        return {"text": text, "x": x, "y": y, "w": 300, "h": 30, "score": 0.99}

    def kind(self, *texts):
        return screen.parse({"width": 1920, "height": 1080,
                             "lines": [self.line(t, 200 + 40 * k) for k, t in enumerate(texts)]})

    def test_kinds(self):
        self.assertEqual(self.kind("UEFI Interactive Shell v2.2", "Shell> ")["kind"], "uefi_shell")
        self.assertEqual(self.kind("FS0:\\EFI\\> ls")["kind"], "uefi_shell")
        self.assertEqual(self.kind("Press F2 to enter Setup", "F12 Boot Menu")["kind"], "post")
        self.assertEqual(self.kind("Recycle Bin", "Type here to search")["kind"], "os")
        out = self.kind("hello", "world")
        self.assertEqual((out["kind"], out["options"], out["confidence"]), ("unknown", [], 0.0))
        self.assertEqual(screen.summary(out), "畫面：unknown")

    def test_empty(self):
        out = screen.parse({"width": 0, "height": 0, "lines": []})
        self.assertEqual(out["kind"], "unknown")


class StableReadTests(unittest.TestCase):
    """read_screen waits until the picture stops changing, then reads once."""

    def make(self, frames):
        seq = iter(range(1, 1000))
        pics = iter(frames)
        video = types.SimpleNamespace()
        video.frame = lambda wait_ms=0: ({"seq": 0, "captured_utc_ms": 1}, b"first")
        def wait_frame(after, timeout):
            try:
                return ({"seq": next(seq), "captured_utc_ms": 2}, next(pics))
            except StopIteration:
                return None
        video.wait_frame = wait_frame
        reads = []
        ocr = types.SimpleNamespace(read=lambda jpeg, layout=False: reads.append(jpeg) or dict(
            fixture("text"), ms=5))
        svc = types.SimpleNamespace(video=video, ocr=ocr, last_screen=None,
                                    framediff=types.SimpleNamespace(check=lambda *a, **k: None))
        from kvm_scope.core.settle import Settler
        svc.settler = Settler(video)
        from kvm_scope.core.ocr_cache import PartialReader
        svc.screen_ocr = PartialReader(lambda jpeg, region: ocr.read(jpeg, layout=True),
                                       shrink=lambda jpeg: (1, 1, 1, 1, jpeg))
        return svc, reads

    def run_read(self, frames, **kw):
        svc, reads = self.make(frames)
        shrink = lambda jpeg: (1, 1, 1, 1, jpeg)    # noqa: E731 - the bytes stand for the picture
        cells = lambda a, b, w, h: [] if a == b else [(0, 0)]  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.shrink", shrink), \
                mock.patch("kvm_scope.core.framediff.changed_cells", cells):
            out = Service.read_screen(svc, **kw)
        return out, reads, svc

    def test_reads_the_settled_picture(self):
        out, reads, svc = self.run_read([b"a", b"b", b"c"] + [b"c"] * 50, settle_ms=50, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual(reads, [b"c"])
        self.assertEqual(out["focus"], "Quiet Boot")
        self.assertIs(svc.last_screen, out)

    def test_never_settles_reads_the_last_and_says_so(self):
        frames = [bytes([k % 250]) for k in range(400)]
        out, reads, _ = self.run_read(frames, settle_ms=5000, timeout_ms=100)
        self.assertFalse(out["stable"])
        self.assertEqual(len(reads), 1)

    def run_timed(self, cells_at, read_sec=0.0, times=1, **kw):
        """A 1920x1080 screen that looks like cells_at(seconds since the start),
        {cell: look}; a read takes read_sec. The last of `times` reads counts."""
        svc, _ = self.make([])
        began, seq, reads = time.monotonic(), [0], []

        def now_frame():
            seq[0] += 1
            return {"seq": seq[0], "captured_utc_ms": seq[0]}, cells_at(time.monotonic() - began)

        def wait_frame(after, timeout):
            time.sleep(0.01)
            return now_frame()

        def read(jpeg, full=False):
            reads.append(jpeg)
            time.sleep(read_sec)
            return dict(fixture("text"), ms=round(read_sec * 1000))
        svc.video.frame, svc.video.wait_frame = lambda wait_ms=0: now_frame(), wait_frame
        svc.screen_ocr = types.SimpleNamespace(read=read)
        diff = lambda a, b, w, h: {c for c in {**a, **b} if a.get(c) != b.get(c)}  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.shrink", lambda look: (1920, 1080, 480, 270, look)), \
                mock.patch("kvm_scope.core.framediff.changed_cells", diff):
            for _ in range(times):
                start = time.monotonic()
                out = Service.read_screen(svc, **kw)
        return out, reads, time.monotonic() - start

    @staticmethod
    def advert(t, cells=12):
        return {(x, 5): int(t / 0.1) for x in range(cells)}

    def test_reading_overlaps_the_wait(self):
        out, reads, took = self.run_timed(lambda t: {}, read_sec=0.3, settle_ms=400, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual((len(reads), out["moving"]), (1, []))
        self.assertLess(took, 0.6)          # one after the other would be 0.7

    def test_a_change_during_the_read_is_read_again(self):
        out, reads, _ = self.run_timed(lambda t: {(1, 1): t > 0.25}, read_sec=0.2, settle_ms=400, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual(reads, [{(1, 1): False}, {(1, 1): True}])

    def test_an_animation_is_not_waited_for(self):
        out, _, took = self.run_timed(self.advert, settle_ms=400, timeout_ms=4000)
        self.assertTrue(out["stable"])
        self.assertLess(took, 2.0)
        self.assertEqual(len(out["moving"]), 1)
        _, _, again = self.run_timed(self.advert, times=2, settle_ms=400, timeout_ms=4000)
        self.assertLess(again, 0.7)         # the spot is still known

    def test_the_rest_still_has_to_stop(self):
        # A menu draws a new row every 0.2 s next to the animation.
        def drawing(t):
            return {**self.advert(t), **{(20, y): t > 0.2 * y for y in range(1, 13)}}
        out, reads, took = self.run_timed(drawing, settle_ms=400, timeout_ms=5000)
        self.assertTrue(out["stable"])
        self.assertGreater(took, 2.4)
        self.assertTrue(all(reads[-1][(20, y)] for y in range(1, 13)))

    def test_a_known_animation_does_not_hide_a_page_switch(self):
        from kvm_scope.core.settle import Settler
        look = {(1, 1): "menu"}
        settler = Settler(None)
        settler._last = (time.monotonic(), (1920, 1080, 480, 270, look), {(3, 3)})
        diff = lambda a, b, w, h: {c for c in {**a, **b} if a.get(c) != b.get(c)}  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.changed_cells", diff):
            same = settler._known((1920, 1080, 480, 270, {**look, (3, 3): "next"}))
            other = settler._known((1920, 1080, 480, 270, {(1, 1): "another page"}))
        self.assertEqual((same, other), ({(3, 3)}, set()))

    def test_a_video_over_most_of_the_screen_is_not_still(self):
        def film(t):
            return {(x, y): int(t / 0.05) for x in range(30) for y in range(12)}
        out, _, _ = self.run_timed(film, settle_ms=400, timeout_ms=1500)
        self.assertFalse(out["stable"])


if __name__ == "__main__":
    unittest.main()
