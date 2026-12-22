"""文字辨識：子程序協定、排版、等待文字。真的模型只在裝了 OCR 環境時才跑。"""

import sys
import time
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_server  # noqa: E402
from kvm_scope.core import ocr  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.framediff import FrameDiff  # noqa: E402


def line(text, x, y, w=None, h=20, bg=(0, 0, 0), score=0.99):
    return {"text": text, "x": x, "y": y, "w": w or len(text) * 10, "h": h,
            "score": score, "bg": list(bg)}


# 假的子程序：把收到的圖當成要回的文字；"die"＝直接結束。
FAKE = textwrap.dedent("""
    import json, struct, sys
    i, o = sys.stdin.buffer, sys.stdout.buffer
    def send(v):
        d = json.dumps(v).encode(); o.write(struct.pack("<I", len(d)) + d); o.flush()
    send({"ready": True})
    while True:
        h = i.read(8)
        if len(h) < 8: break
        a, b = struct.unpack("<II", h); head = json.loads(i.read(a)); t = i.read(b).decode()
        if t == "die": sys.exit(3)
        if t == "bad": send({"error": "壞圖"}); continue
        send({"width": 100, "height": 50, "lines": [{"text": t, "x": (head["region"] or [0])[0],
              "y": 0, "w": 50, "h": 10, "score": 0.9, "bg": [0, 0, 0]}]})
""")


def reader():
    return ocr.OcrReader(".", command=[sys.executable, "-c", FAKE])


class LayoutTests(unittest.TestCase):
    def test_rows_are_joined_left_to_right_with_gaps(self):
        text = ocr.as_text([line("[Enabled]", 300, 52), line("VT-d", 0, 50), line("Boot", 0, 10)])
        self.assertEqual(text, "Boot\nVT-d" + " " * 26 + "[Enabled]")

    def test_the_odd_background_is_the_highlight(self):
        rows = [line("a", 0, 0), line("b", 0, 30, bg=(250, 250, 250)), line("c", 0, 60, bg=(9, 4, 0))]
        ocr.mark_highlights(rows)
        self.assertEqual([r.get("highlight", False) for r in rows], [False, True, False])


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader = reader()
        self.addCleanup(self.reader.close)

    def test_reads_and_keeps_the_child(self):
        out = self.reader.read(b"Boot", [7, 0, 40, 40])
        self.assertEqual((out["text"], out["lines"][0]["x"]), ("Boot", 7))
        self.assertNotIn("bg", out["lines"][0])
        child = self.reader._child
        self.reader.read(b"again")
        self.assertIs(self.reader._child, child)

    def test_idle_child_closes_unless_kept(self):
        from unittest import mock
        keep = [True]
        r = ocr.OcrReader(".", command=[sys.executable, "-c", FAKE], keep=lambda: keep[0])
        self.addCleanup(r.close)
        with mock.patch.object(ocr, "IDLE_CLOSE_SEC", 0.05):
            r.read(b"Boot")
            child = r._child
            time.sleep(0.3)
            self.assertIs(r._child, child)          # the video is open: stays loaded
            keep[0] = False
            for _ in range(60):
                if r._child is None:
                    break
                time.sleep(0.05)
            self.assertIsNone(r._child)

    def test_warm_loads_before_the_first_read(self):
        self.reader.warm()
        for _ in range(100):
            if self.reader._child is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(self.reader._child)
        self.assertEqual(self.reader.read(b"Boot")["lines"][0]["text"], "Boot")

    def test_a_dead_child_is_reported_then_replaced(self):
        with self.assertRaises(ToolError) as caught:
            self.reader.read(b"die")
        self.assertEqual(caught.exception.code, "OCR_FAILED")
        self.assertEqual(self.reader.read(b"back")["text"], "back")

    def test_a_bad_picture_does_not_end_the_child(self):
        with self.assertRaises(ToolError):
            self.reader.read(b"bad")
        self.assertEqual(self.reader.read(b"ok")["text"], "ok")

    def test_accel_choice_reaches_the_child_and_its_answer_is_shown(self):
        # 假子程序把收到的 KVM_OCR_ACCEL 原樣回報，並說自己沒有 DirectML。
        echo = FAKE.replace('send({"ready": True})', 'import os; m = os.environ.get("KVM_OCR_ACCEL"); '
                            'send({"ready": True, "accel": "cpu" if m == "cpu" else "gpu", '
                            '"accel_note": "", "providers": ["DmlExecutionProvider", "CPUExecutionProvider"]})')
        with tempfile.TemporaryDirectory() as tmp:
            r = ocr.OcrReader(tmp, command=[sys.executable, "-c", echo])
            self.addCleanup(r.close)
            self.assertEqual(r.accel_status(), {"wanted": "cpu", "used": None, "note": "", "gpu_package": None})
            self.assertEqual(r.read(b"a")["accel"], "cpu")
            first = r._child
            status = r.set_accel("gpu")
            self.assertIsNone(r._child)                   # restarted for the next read
            self.assertEqual(status["wanted"], "gpu")
            self.assertIsNone(status["used"])             # nothing has run the new way yet
            self.assertEqual(r.read(b"b")["accel"], "gpu")
            self.assertIsNot(r._child, first)
            self.assertEqual(r.accel_status()["used"], "gpu")
            self.assertTrue(r.accel_status()["gpu_package"])
            self.assertEqual(ocr.OcrReader(tmp).accel_wanted(), "gpu")    # kept on disk
            with self.assertRaises(ToolError):
                r.set_accel("tpu")
            r.close()                                     # a new package was installed
            self.assertIsNone(r.accel_status()["gpu_package"])

    def test_a_broken_accel_file_means_cpu(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "ocr").mkdir()
            (Path(tmp) / "ocr" / "accel.json").write_text("{nope", encoding="utf-8")
            self.assertEqual(ocr.OcrReader(tmp).accel_wanted(), "cpu")

    def test_not_installed_says_how_to_install(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ToolError) as caught:
            ocr.OcrReader(tmp).read(b"x")
        self.assertEqual(caught.exception.code, "OCR_NOT_INSTALLED")
        self.assertIn("模組狀態", caught.exception.message)

    def wait(self, screens, text, **kwargs):
        shots = list(enumerate(screens, 1))

        def frame():
            seq, jpeg = shots.pop(0) if len(shots) > 1 else shots[0]
            return {"seq": seq, "captured_utc_ms": seq}, jpeg
        diff = FrameDiff(lambda j: (16, 4, 4, 1, (j + b"    ")[:4]))
        return self.reader.wait(frame, text, diff=diff, **kwargs)

    def test_wait_finds_text_and_reads_only_changed_screens(self):
        out = self.wait([b"POST", b"POST", b"POST", b"Press F2 "], "pressf2", timeout_ms=5000)
        self.assertEqual((out["matched"], out["found"], out["reads"], out["seq"]), (True, True, 2, 4))

    def test_wait_gone_and_timeout(self):
        out = self.wait([b"Busy", b"Done"], "busy", gone=True, timeout_ms=5000)
        self.assertEqual((out["matched"], out["found"]), (True, False))
        out = self.wait([b"Busy"], "done", timeout_ms=200)
        self.assertEqual((out["matched"], out["found"], out["text"]), (False, False, "Busy"))


class McpTextTests(unittest.TestCase):
    def test_lines_are_short_and_marked(self):
        self.assertEqual(mcp_server.text_line({**line("Boot", 1, 2), "highlight": True}), "1,2,40,20* Boot")
        self.assertEqual(mcp_server.text_line(line("B0ot", 1, 2, score=0.6)), "1,2,40,20? B0ot")

    def test_region_is_validated(self):
        mcp_server.validate_arguments("read_screen_text", {"region": [0, 0, 100, 40]})
        for bad in ([0, 0, 100], [0, 0, 100, 40, 1], ["0", 0, 1, 1]):
            with self.assertRaises(mcp_server.DaemonError):
                mcp_server.validate_arguments("read_screen_text", {"region": bad})


if __name__ == "__main__":
    unittest.main()
