"""錄影：AVI 結構、重複畫面、空檔、最近 30 秒、上限。"""

import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import recorder  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402

SIZE = (640, 480)


def chunks(data, at, end):
    while at + 8 <= end:
        tag, size = struct.unpack("<4sI", data[at:at + 8])
        yield tag, at + 8, size
        at += 8 + size + size % 2


def read_avi(path):
    """(frame count from the header, chunk payloads), checking every size on the way."""
    data = Path(path).read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"AVI "
    assert struct.unpack("<I", data[4:8])[0] == len(data) - 8
    top = {}
    for tag, at, size in chunks(data, 12, len(data)):
        top[data[at:at + 4] if tag == b"LIST" else tag] = (at, size)
    at, size = top[b"movi"]
    frames = [data[a:a + n] for _t, a, n in chunks(data, at + 4, at + size)]
    ix, n = top[b"idx1"]
    for k, frame in enumerate(frames):
        tag, _flags, offset, length = struct.unpack("<4sIII", data[ix + 16 * k:ix + 16 * k + 16])
        assert data[at + offset:at + offset + 4] == b"00dc" and length == len(frame)
    assert n == 16 * len(frames)
    hdrl = {t: a for t, a, _ in chunks(data, top[b"hdrl"][0] + 4, top[b"hdrl"][0] + top[b"hdrl"][1])}
    total = struct.unpack("<I", data[hdrl[b"avih"] + 16:hdrl[b"avih"] + 20])[0]
    strl = {t: a for t, a, _ in chunks(data, hdrl[b"LIST"] + 4, top[b"hdrl"][0] + top[b"hdrl"][1])}
    assert struct.unpack("<I", data[strl[b"strh"] + 32:strl[b"strh"] + 36])[0] == total
    return total, frames


class RecorderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 0.0
        self.rec = recorder.Recorder(lambda *_: None, tmp.name, clock=lambda: self.now)
        self.addCleanup(self.rec.stop)
        patcher = mock.patch.object(recorder, "MIN_FREE_BYTES", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def feed(self, slot, jpeg, size=SIZE):
        self.now = (slot + 0.5) / recorder.FPS
        self.rec.take(slot, size, jpeg)

    def file(self, name):
        return self.rec.folder / name

    def test_recording_keeps_time_and_stores_equal_pictures_once(self):
        self.feed(1, b"aaa")
        self.rec.start()
        for slot, jpeg in ((2, b"aaa"), (3, b"aaa"), (4, b"bbbb"), (8, b"cc"), (9, b"bbbb")):
            self.feed(slot, jpeg)
        out = self.rec.stop()
        total, frames = read_avi(self.file(out["files"][0]))
        self.assertEqual(frames, [b"aaa", b"", b"bbbb", b"", b"", b"", b"cc", b"bbbb"])
        self.assertEqual(total, 8)

    def test_no_signal_goes_on_as_empty_slots(self):
        self.feed(1, b"a")
        self.rec.start()
        self.feed(2, b"a")
        self.feed(5, None, None)
        self.assertEqual(read_avi(self.file(self.rec.stop()["files"][0]))[1], [b"a", b"", b"", b""])

    def test_recent_window_is_limited_by_time_and_bytes(self):
        for slot in range(1, 1200):
            self.feed(slot, b"%d" % slot)
        out = self.rec.save_recent()
        self.assertAlmostEqual(out["seconds"], 30, delta=0.2)
        self.assertEqual(read_avi(self.file(out["file"]))[1][-1], b"1199")
        self.assertAlmostEqual(self.rec.save_recent(5)["seconds"], 5, delta=0.2)
        with mock.patch.object(recorder, "RECENT_BYTES", 400):
            self.feed(1200, b"x" * 100)
        self.assertLessEqual(self.rec._recent_bytes, 400)
        self.assertEqual(self.rec._recent_bytes, sum(len(r[2]) for r in self.rec._recent))

    def test_equal_pictures_count_once_in_memory(self):
        for slot in range(1, 100):
            self.feed(slot, b"same" + b"")
        self.assertEqual(self.rec._recent_bytes, 4)
        for slot in range(100, 1100):
            self.feed(slot, b"x")
        self.assertEqual(self.rec._recent_bytes, 1)

    def test_new_size_or_full_file_goes_on_in_a_new_file(self):
        self.feed(1, b"a")
        self.rec.start()
        self.feed(2, b"a")
        self.feed(3, b"b", (800, 600))
        with mock.patch.object(recorder, "FILE_BYTES", 10):
            self.feed(4, b"c", (800, 600))
        files = self.rec.stop()["files"]
        self.assertEqual([read_avi(self.file(f))[1] for f in files], [[b"a"], [b"b"], [b"c"]])

    def test_limits_and_empty_states(self):
        with self.assertRaises(ToolError):
            self.rec.start()
        with self.assertRaises(ToolError):
            self.rec.save_recent()
        self.feed(1, b"a")
        with mock.patch.object(recorder, "MIN_FREE_BYTES", 1 << 60), self.assertRaises(ToolError) as e:
            self.rec.start()
        self.assertEqual(e.exception.code, "RECORD_NO_SPACE")
        self.assertFalse(self.rec.status()["recording"])

    def test_unclosed_file_already_has_its_length(self):
        self.feed(1, b"a")
        self.rec.start()
        for slot in range(2, 2 + recorder.PATCH_EVERY):
            self.feed(slot, b"a")
        data = self.file(self.rec.status()["files"][0]).read_bytes()
        self.assertEqual(struct.unpack("<I", data[48:52])[0], recorder.PATCH_EVERY)


class LoopTests(unittest.TestCase):
    def test_the_thread_takes_pictures(self):
        n = [0]

        def frames(_after, _timeout):
            time.sleep(0.01)
            n[0] += 1
            return {"seq": n[0], "format": {"width": 640, "height": 480}}, b"%d" % n[0]

        with tempfile.TemporaryDirectory() as tmp:
            rec = recorder.Recorder(frames, tmp)
            rec.run()
            time.sleep(0.6)
            self.assertTrue(0.3 < rec.status()["recent_sec"] < 1.0, rec.status())
            rec.stop()


if __name__ == "__main__":
    unittest.main()
