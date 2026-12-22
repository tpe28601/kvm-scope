"""OCR 子程序的「讀過的行不重認」。要 OpenCV 和 numpy，只在 OCR 套件的 Python 上跑；
沒有就略過（一般測試環境沒有）。"""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    import cv2
    import numpy as np
except ImportError:          # the service's own Python: nothing to test here
    cv2 = np = None

if cv2 is not None:
    spec = importlib.util.spec_from_file_location("ocr_worker", ROOT / "kvm_scope" / "core" / "ocr_worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)


def text_line(text, pad=(4, 4), size=(30, 160)):
    img = np.full((size[0], size[1], 3), 255, np.uint8)
    cv2.putText(img, text, (pad[0], size[0] - pad[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1, cv2.LINE_AA)
    return img


def jpeg(img, quality=85):
    return cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])[1], cv2.IMREAD_COLOR)


@unittest.skipIf(cv2 is None, "needs OpenCV (the OCR package's Python)")
class LineMemoryTests(unittest.TestCase):
    def setUp(self):
        self.mem = worker.LineMemory()

    def remember(self, img, text):
        self.mem.add(img, text, 0.99, (text, 0.99, None))

    def test_same_line_is_found_despite_noise_and_a_shifted_box(self):
        self.remember(text_line("Secure Boot"), "Secure Boot")
        moved = text_line("Secure Boot", pad=(7, 2), size=(33, 165))     # the box drew wider
        self.assertEqual(self.mem.find(jpeg(moved))[0], "Secure Boot")

    def test_a_different_word_is_never_taken_for_a_remembered_one(self):
        for word in ("Enabled", "Disabled", "2026", "2027", "[UEFI]", "[Legacy]"):
            self.remember(text_line(word), word)
        for word, other in (("Enabled", "Enab1ed"), ("2026", "2028"), ("[UEFI]", "[UEF1]")):
            found = self.mem.find(jpeg(text_line(other)))
            self.assertTrue(found is None or found[0] == other, (word, other, found))
        self.assertEqual(self.mem.find(jpeg(text_line("2027")))[0], "2027")

    def test_one_changed_letter_in_a_long_line_is_seen(self):
        long = dict(size=(30, 420))
        self.remember(text_line("System Time  10:23:45  Tue 12/22/2026", **long), "45")
        self.assertIsNone(self.mem.find(jpeg(text_line("System Time  10:23:46  Tue 12/22/2026", **long))))
        self.assertIsNone(self.mem.find(jpeg(text_line("System Time  10:28:45  Tue 12/22/2026", **long))))
        self.assertEqual(self.mem.find(jpeg(text_line("System Time  10:23:45  Tue 12/22/2026", **long)))[0], "45")

    def test_a_doubtful_reading_is_read_again(self):
        self.mem.add(text_line("Boot Mode"), "B0ot Mcde", 0.61, ("", 0.61, None))
        self.assertIsNone(self.mem.find(jpeg(text_line("Boot Mode"))))

    def test_small_lines_are_reread_in_one_batch_and_only_once(self):
        batches = []

        def read(imgs):
            batches.append(len(imgs))
            return type("Out", (), {"txts": ["better", "worse"][:len(imgs)], "scores": [0.95, 0.40][:len(imgs)]})
        self.mem.SURE, self.mem.read = 0.0, read
        image = np.vstack([text_line("Fast Boot"), text_line("TPM 2.0")])

        def lines():
            return [{"text": t, "score": 0.7, "x": 0, "y": y, "w": 160, "h": 28, "bg": [255] * 3, "fg": [0] * 3}
                    for t, y in (("a", 0), ("b", 31))]
        for _ in range(2):              # the second time from memory, the doubtful answer too
            got = lines()
            worker.reread(image, got, self.mem)
            self.assertEqual([(g["text"], g["score"], g.get("reread")) for g in got],
                             [("better", 0.95, True), ("b", 0.7, None)])
        self.assertEqual(batches, [2])

    def test_memory_is_bounded(self):
        self.mem.KEEP = 5
        for k in range(12):
            self.remember(text_line(f"line {k}"), f"line {k}")
        self.assertEqual(len(self.mem.rows), 5)
        self.assertEqual(sum(len(v) for v in self.mem.by_h.values()), 5)
        self.assertIsNone(self.mem.find(text_line("line 0")))

    def test_wrapped_engine_reads_only_new_lines(self):
        calls = []

        class Engine:
            def recognize_txt(self, imgs):
                calls.append(len(imgs))
                from rapidocr.ch_ppocr_rec.typings import TextRecOutput
                return TextRecOutput(imgs=imgs, txts=tuple(f"t{len(calls)}-{k}" for k in range(len(imgs))),
                                     scores=[0.98] * len(imgs), word_results=tuple(("", 1.0, None) for _ in imgs))

        try:
            import rapidocr  # noqa: F401
        except ImportError:
            self.skipTest("needs rapidocr")
        engine = self.mem.wrap(Engine())
        a, b, c = text_line("Boot Mode"), text_line("Fast Boot"), text_line("TPM 2.0")
        first = engine.recognize_txt([a, b])
        second = engine.recognize_txt([jpeg(b), c, jpeg(a)])
        self.assertEqual(calls, [2, 1])
        self.assertEqual(second.txts, (first.txts[1], "t2-0", first.txts[0]))
        self.assertEqual((self.mem.new, self.mem.kept), (3, 2))


if __name__ == "__main__":
    unittest.main()
