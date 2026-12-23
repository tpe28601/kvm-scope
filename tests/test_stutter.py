"""Stutter probe: where a pause in the live picture started."""

from pathlib import Path
import json
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvm_scope.core import stutter  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


def rec(frames, sends=(), stalls=()):
    return {"frames": list(frames), "sends": list(sends), "stalls": list(stalls), "gc": [],
            "cpu": [(1000, 12)]}


class AnalyzeTests(unittest.TestCase):
    def frames(self, times):
        return [(i + 1, t, 1.0, 1000) for i, t in enumerate(times)]

    def drawn(self, times, seqs=None):
        seqs = seqs or range(1, len(times) + 1)
        return [[s, t + 5, 3] for s, t in zip(seqs, times)]

    def test_smooth(self):
        times = [i * 33 for i in range(60)]
        out = stutter.analyze(rec(self.frames(times)), {"drawn": self.drawn(times), "received": []})
        self.assertEqual(out["page_gaps"], 0)
        self.assertIn("沒有超過", out["verdict"])
        self.assertEqual(out["capture_gaps"], 0)

    def test_capture_late(self):
        times = [0, 33, 66, 400, 433]
        out = stutter.analyze(rec(self.frames(times)), {"drawn": self.drawn(times), "received": []})
        self.assertEqual(out["page_gaps_by_cause"]["capture"], 1)
        self.assertIn("擷取卡端", out["verdict"])

    def test_service_paused(self):
        times = [0, 33, 66, 400, 433]
        out = stutter.analyze(rec(self.frames(times), stalls=[(100, 280)]),
                              {"drawn": self.drawn(times), "received": []})
        self.assertEqual(out["page_gaps_by_cause"]["service"], 1)

    def test_page_slow(self):
        times = [i * 33 for i in range(20)]
        draw = self.drawn([0, 33, 300, 333], seqs=[1, 2, 10, 11])
        out = stutter.analyze(rec(self.frames(times)), {"drawn": draw, "received": []})
        self.assertEqual(out["page_gaps_by_cause"]["page"], 1)

    def test_network(self):
        times = [i * 33 for i in range(20)]
        draw = self.drawn([0, 33, 300], seqs=[1, 2, 3])
        out = stutter.analyze(rec(self.frames(times), sends=[(1, 1, 1), (2, 34, 1), (3, 67, 1)]),
                              {"drawn": draw, "received": [[1, 2], [2, 35], [3, 290]]})
        self.assertEqual(out["page_gaps_by_cause"]["network"], 1)

    def test_busy_page_is_not_network(self):
        times = [i * 33 for i in range(20)]
        draw = self.drawn([0, 33, 300], seqs=[1, 2, 3])
        page = {"drawn": draw, "received": [[1, 2], [2, 35], [3, 290]], "longtasks": [[40, 250]]}
        out = stutter.analyze(rec(self.frames(times), sends=[(1, 1, 1), (2, 34, 1), (3, 67, 1)]), page)
        self.assertEqual(out["page_gaps_by_cause"]["page"], 1)

    def test_the_same_picture_while_the_mouse_moves(self):
        frames = [(i + 1, i * 17, 1.0, 1000 + i) for i in range(100)]
        for i in range(30, 60):
            frames[i] = (i + 1, i * 17, 1.0, 5000)             # half a second of the same picture
        times = [f[1] for f in frames]
        page = {"drawn": self.drawn(times), "received": []}
        idle = stutter.analyze(rec(frames), page)
        self.assertEqual((idle["frozen"], idle["page_gaps"]), (0, 0))      # nobody moved: that is not a stutter
        moving = {**rec(frames), "inputs": [(t, 1) for t in times]}
        out = stutter.analyze(moving, page)
        self.assertEqual((out["frozen"], out["frozen_hid"], out["frozen_max_ms"]), (1, 0, 493))
        self.assertIn("SUT 的畫面卻完全沒變", out["verdict"])
        out = stutter.analyze({**moving, "hid_base": 4, "hid": [(900, 5, 1)]}, page)
        self.assertEqual((out["frozen_hid"], out["hid_missed"]), (1, 1))
        self.assertIn("1 次鍵鼠模組沒有回應", out["verdict"])

    def test_no_page_half(self):
        out = stutter.analyze(rec(self.frames([0, 33, 500])), None)
        self.assertEqual(out["page"], "missing")
        self.assertIn("1 次", out["verdict"])


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ba-stutter-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.p = stutter.StutterProbe(self.dir, context=lambda: {"video": {"state": "running"}})

    def test_round_trip_writes_report_without_pictures(self):
        self.assertEqual(self.p.status()["state"], "idle")
        with self.assertRaises(ToolError):
            self.p.start(5)
        self.p.start(10)
        with self.assertRaises(ToolError):
            self.p.start(10)
        for seq in range(1, 6):
            self.p.on_frame(seq, 2.0, 5000)
            self.p.on_send(seq, 0.5)
            time.sleep(0.01)
        st = self.p.browser({"drawn": [[1, 10, 2], [2, 20, 2], ["x", 1, 1]], "received": [],
                             "longtasks": [[5, 60]], "path": "canvas", "secret": "no"})
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["summary"]["drawn"], 2)
        data = json.loads(self.p.report_path().read_text(encoding="utf-8"))
        self.assertEqual(len(data["service"]["frames"]), 5)
        self.assertNotIn("secret", data["page"])
        self.assertFalse(self.p.active)
        self.assertNotIn(self.p._on_gc, __import__("gc").callbacks)
        with self.assertRaises(ToolError):
            self.p.browser({})

    def test_hooks_cost_nothing_when_idle(self):
        self.p.on_frame(1, 1.0, 10)
        self.p.on_send(1, 1.0)
        with self.assertRaises(ToolError):
            self.p.report_path()


if __name__ == "__main__":
    unittest.main()
