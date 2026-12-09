"""M2-9：記憶體診斷與保護（memdiag，2026-12 commit 異常事件）。

重點：警戒只升起／解除各一次、guard 只在警戒中拒絕新任務、op 量測一定有
一條 JSONL、ring log 有上限、alert dump 是一次性的存證檔。全部不依赖真实
内存状态：Windows API 以 module-level monkeypatch 替代。
"""

from pathlib import Path
import glob
import json
import shutil
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.core import memdiag  # noqa: E402
from bios_automation.core.errors import ToolError  # noqa: E402


class FakeWin:
    """Enable alert rules without real APIs: _win just needs to be truthy."""

    def __enter__(self):
        self._real = (memdiag.proc_counters, memdiag.system_counters,
                      memdiag.child_processes)
        memdiag.proc_counters = lambda win: FakeWin.proc
        memdiag.system_counters = lambda win: (0, 0, 0, 0)
        memdiag.child_processes = lambda win: []
        return self

    def __exit__(self, *exc):
        memdiag.proc_counters, memdiag.system_counters, memdiag.child_processes = self._real
        FakeWin.proc = (0, 0)
        return False


FakeWin.proc = (0, 0)


def make_diag(tmp, **kw):
    kw.setdefault("alert_commit", 100)
    kw.setdefault("alert_growth", 50)
    kw.setdefault("growth_window", 10.0)
    kw.setdefault("warn_op_delta", 40)
    d = memdiag.MemDiag(Path(tmp), **kw)
    d._win = (None, None)  # enable rules; real APIs patched away
    return d


class MemDiagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ba-memdiag-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _lines(self):
        rows = []
        for f in sorted(glob.glob(str(Path(self.tmp) / "mem-*.jsonl"))):
            with open(f, encoding="utf-8") as fh:
                rows += [json.loads(x) for x in fh if x.strip()]
        return rows

    # ---------------- op instrumentation ----------------
    def test_op_writes_line_with_meta_and_extra(self):
        diag = make_diag(self.tmp)
        with FakeWin():
            with diag.op("memory_export", session="s1") as extra:
                extra["bytes"] = 123
        line, = self._lines()
        self.assertEqual(line["kind"], "op")
        self.assertEqual(line["op"], "memory_export")
        self.assertTrue(line["ok"])
        self.assertEqual(line["session"], "s1")
        self.assertEqual(line["bytes"], 123)

    def test_op_failure_records_and_reraises(self):
        diag = make_diag(self.tmp)
        with FakeWin():
            with self.assertRaises(ValueError):
                with diag.op("boom"):
                    raise ValueError("x")
        line, = self._lines()
        self.assertFalse(line["ok"])

    def test_op_warns_on_big_delta(self):
        diag = make_diag(self.tmp)  # warn_op_delta=40
        seq = iter([(1000, 10), (1100, 90)])
        with FakeWin() as f:
            memdiag.proc_counters = lambda win: next(seq)
            with diag.op("heavy"):
                pass
        line, = self._lines()
        self.assertEqual(line["warn"], "op-delta")
        self.assertEqual(line["delta"], 100)

    # ---------------- alert raise / clear ----------------
    def test_sample_raises_alert_once_then_guard_blocks(self):
        events = []
        diag = make_diag(self.tmp, event_sink=lambda n, d: events.append((n, d)))
        with FakeWin() as f:
            memdiag.proc_counters = lambda win: (500, 5)
            e1 = diag.sample()
            e2 = diag.sample()
        self.assertEqual(e1["commit"], 500)
        # exactly one alert dump written, exactly one alert event
        dumps = glob.glob(str(Path(self.tmp) / "alert-*.json"))
        self.assertEqual(len(dumps), 1)
        self.assertEqual([n for n, _ in events], ["memdiag.alert"])
        with open(dumps[0], encoding="utf-8") as fh:
            dump = json.load(fh)
        self.assertIn("thread_frames", dump)
        self.assertIn("alert", dump)
        # guard blocks new tasks but snapshot (recovery read) still works
        with self.assertRaises(ToolError) as cm:
            diag.guard("啟動 UART 收集")
        self.assertEqual(cm.exception.code, "MEM_GUARD")
        self.assertIn("啟動 UART 收集", str(cm.exception))
        snap = diag.snapshot()
        self.assertIsNotNone(snap["alert"])
        self.assertIsNotNone(e2)

    def test_alert_sink_fires_once_with_reason(self):
        seen = []
        diag = make_diag(self.tmp, alert_sink=seen.append)
        with FakeWin():
            memdiag.proc_counters = lambda win: (500, 5)
            diag.sample()
            diag.sample()  # alert already up: sink must fire exactly once
        self.assertEqual(len(seen), 1)
        self.assertIn("reason", seen[0])
        self.assertIn("commit", seen[0])

    def test_alert_sink_failure_does_not_break_sampling(self):
        def boom(alert):
            raise RuntimeError("sink exploded")
        diag = make_diag(self.tmp, alert_sink=boom)
        with FakeWin():
            memdiag.proc_counters = lambda win: (500, 5)
            e = diag.sample()  # sink error must not propagate
        self.assertEqual(e["commit"], 500)
        self.assertIsNotNone(diag.alert)

    def test_growth_alert_clears_when_growth_stops(self):
        # A growth alert must clear once the growth stops even though commit
        # never reaches the ceiling gate (leaked-but-stable heap is tolerated).
        events = []
        diag = make_diag(self.tmp, alert_commit=10 ** 12, alert_growth=50, growth_window=0.001,
                         event_sink=lambda n, d: events.append((n, d)))
        seq = iter([(10, 5), (200, 5), (201, 5), (202, 5)])
        with FakeWin():
            memdiag.proc_counters = lambda win: next(seq)
            diag.sample()
            time.sleep(0.01)
            diag.sample()
            self.assertIsNotNone(diag.alert)
            self.assertEqual(diag.alert["kind"], "growth")
            diag.sample()
            diag.sample()  # two calm steps (< alert_growth/10) → clear
        self.assertIsNone(diag.alert)
        self.assertIn("memdiag.cleared", [n for n, _ in events])

    def test_decommit_free_threshold_is_safe(self):
        # Windows: applies (returns threshold) or no-ops (0) - never raises.
        # Other platforms: always 0.
        result = memdiag.decommit_free_threshold()
        self.assertIn(result, (0, memdiag.DECOMMIT_FREE_BLOCK_THRESHOLD))

    def test_alert_clears_after_two_low_samples(self):
        events = []
        diag = make_diag(self.tmp, event_sink=lambda n, d: events.append((n, d)))
        with FakeWin():
            memdiag.proc_counters = lambda win: (500, 5)
            diag.sample()
            self.assertIsNotNone(diag.alert)
            memdiag.proc_counters = lambda win: (10, 5)
            diag.sample()               # 1st low sample: still alerting
            self.assertIsNotNone(diag.alert)
            diag.sample()               # 2nd low sample: clears
        self.assertIsNone(diag.alert)
        diag.guard("開啟視訊")  # no raise
        self.assertEqual([n for n, _ in events], ["memdiag.alert", "memdiag.cleared"])

    def test_growth_rule_raises(self):
        # absolute rule parked far away so only the growth rule can fire
        diag = make_diag(self.tmp, alert_commit=10 ** 12)
        diag._samples.append({"kind": "sample", "t_ms": 989_000, "commit": 10})
        entry = {"kind": "sample", "t_ms": 1_000_000, "commit": 200}
        diag._samples.append(entry)
        with diag._lock:
            self.assertTrue(diag._eval_alert(entry))  # +190 over >10 s >= 50
        self.assertIn("grew", diag.alert["reason"])

    def test_rules_disabled_off_windows(self):
        diag = make_diag(self.tmp)
        diag._win = None
        entry = {"kind": "sample", "t_ms": 1, "commit": 10 ** 15}
        with diag._lock:
            self.assertFalse(diag._eval_alert(entry))
        self.assertIsNone(diag.alert)

    # ---------------- bounded ring ----------------
    def test_ring_bounded_by_keep_files(self):
        diag = make_diag(self.tmp, keep_files=2, max_file_bytes=64 * 1024)
        for i in range(200):
            diag._write({"kind": "sample", "i": i, "pad": "x" * 512})
        files = glob.glob(str(Path(self.tmp) / "mem-*.jsonl"))
        self.assertLessEqual(len(files), 2)

    # ---------------- sampler lifecycle ----------------
    def test_start_stop_idempotent(self):
        diag = make_diag(self.tmp, interval=1.0)
        with FakeWin():
            diag.start()
            diag.start()
            self.assertTrue(diag.snapshot()["sampler_running"])
            diag.stop(timeout=5)
        self.assertFalse(diag.snapshot()["sampler_running"])


if __name__ == "__main__":
    unittest.main()
