"""read_screen reads only what changed: the merged reading must equal what a
full read would give, and every doubt must fall back to a full read."""

import unittest

from kvm_scope.core import framediff, ocr_cache
from kvm_scope.core.ocr_cache import PartialReader

W, H = 1920, 1080
SW, SH = W // framediff.SCALE, H // framediff.SCALE


class Screen:
    """A picture as text lines; its grey copy lights up where lines are."""

    def __init__(self, lines):
        self.lines = [dict(n) for n in lines]

    def grey(self):
        px = bytearray(SW * SH)
        for n in self.lines:
            shade = 60 + sum(map(ord, n["text"])) % 190
            for y in range(n["y"] // 4, (n["y"] + n["h"]) // 4):
                for x in range(n["x"] // 4, (n["x"] + n["w"]) // 4):
                    px[y * SW + x] = shade
        return (W, H, SW, SH, bytes(px))


def line(text, x, y, w=300, h=24):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "score": 0.99, "bg": [0, 0, 0]}


class Harness:
    def __init__(self):
        self.calls = []
        self.screen = None
        self.reader = PartialReader(self.ocr, shrink=lambda jpeg: self.screen.grey())

    def ocr(self, jpeg, region):
        self.calls.append(region)
        got = [dict(n) for n in self.screen.lines
               if region is None or ocr_cache._hit(n, region)]
        return {"width": W, "height": H, "lines": got, "frames": [], "switches": [], "ms": 100}

    def read(self, lines, full=False):
        self.screen = Screen(lines)
        self.calls = []
        return self.reader.read(b"jpeg", full=full)


PAGE = [line("Boot Mode", 100, 200), line("[UEFI]", 700, 200, 150),
        line("Fast Boot", 100, 260), line("[Disabled]", 700, 260, 150),
        line("Secure Boot", 100, 320), line("[Enabled]", 700, 320, 150),
        line("Help text", 1400, 200, 400)]


def texts(out):
    return sorted(n["text"] for n in out["lines"])


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_first_read_is_full(self):
        out = self.h.read(PAGE)
        self.assertEqual((out["ocr_mode"], self.h.calls), ("full", [None]))

    def test_same_picture_reads_nothing(self):
        self.h.read(PAGE)
        out = self.h.read(PAGE)
        self.assertEqual((out["ocr_mode"], self.h.calls, out["ms"]), ("same", [], 0))
        self.assertEqual(texts(out), texts({"lines": PAGE}))

    def test_one_value_changed_reads_one_block(self):
        self.h.read(PAGE)
        new = [dict(n) for n in PAGE]
        new[3] = line("[Enabled]", 700, 260, 150)
        out = self.h.read(new)
        self.assertEqual(out["ocr_mode"], "partial")
        self.assertEqual(len(self.h.calls), 1)
        self.assertEqual(texts(out), texts({"lines": new}))     # same as a full read
        self.assertNotIn("[Disabled]", out["text"])

    def test_a_block_grows_to_the_whole_line_it_touches(self):
        wide = [line("Boot Mode            [UEFI]", 100, 200, 800)] + PAGE[2:]
        self.h.read(wide)
        new = [line("Boot Mode            [Legacy]", 100, 200, 800)] + PAGE[2:]
        self.h.screen = Screen(new)
        out = self.h.read(new)
        region = self.h.calls[0]
        self.assertLessEqual(region[0], 100)
        self.assertGreaterEqual(region[0] + region[2], 900)
        self.assertEqual(texts(out), texts({"lines": new}))

    def test_new_page_is_a_full_read(self):
        self.h.read(PAGE)
        other = [line(f"Item {k}", 100 + (k % 3) * 600, 100 + k * 40, 500, 30) for k in range(22)]
        out = self.h.read(other)
        self.assertEqual((out["ocr_mode"], self.h.calls), ("full", [None]))

    def test_full_is_forced_and_comes_back_every_so_often(self):
        self.h.read(PAGE)
        self.assertEqual(self.h.read(PAGE, full=True)["ocr_mode"], "full")
        modes = []
        for k in range(1, ocr_cache.FULL_EVERY + 2):
            new = [dict(n) for n in PAGE]
            new[1] = line("[Legacy]" if k % 2 else "[UEFI]", 700, 200, 150)
            modes.append(self.h.read(new)["ocr_mode"])
        self.assertEqual(modes[-1], "full")
        self.assertEqual(modes.count("full"), 1)

    def test_other_resolution_is_a_full_read(self):
        self.h.read(PAGE)
        self.h.reader._base["grey"] = (1280, 720) + self.h.reader._base["grey"][2:]
        self.assertEqual(self.h.read(PAGE)["ocr_mode"], "full")

    def test_regions_merge_and_clamp(self):
        out = ocr_cache.regions([[0, 0, 64, 64], [40, 40, 64, 64]], [], 1920, 1080)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][:2], [0, 0])


if __name__ == "__main__":
    unittest.main()
