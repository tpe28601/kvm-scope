"""M2-9：記憶體診斷與保護（memdiag，2026-12 commit 異常事件）。

重點：警戒只升起／解除各一次、guard 只在警戒中拒絕新任務、op 量測一定有
一條 JSONL、ring log 有上限、alert dump 是一次性的存證檔。全部不依賴真實
記憶體狀態：Windows API 以 module-level monkeypatch 替代。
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

from kvm_scope.core import memdiag  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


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

    def test_child_commit_counts_toward_alert(self):
        # V2：影像在子程序裡跑，子程序的 commit 也要算進警報判斷
        diag = make_diag(self.tmp)
        with FakeWin():
            memdiag.proc_counters = lambda win: (30, 5)
            memdiag.child_processes = lambda win: [
                {"pid": 9, "name": "python.exe", "commit": 400, "ws": 1}]
            e = diag.sample()
        self.assertEqual(e["commit_self"], 30)
        self.assertEqual(e["commit"], 430)
        self.assertIsNotNone(diag.snapshot()["alert"])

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
        # Driven with explicit t_ms so clearing is deterministic, not tied to
        # wall-clock scheduling between samples.
        events = []
        diag = make_diag(self.tmp, alert_commit=10 ** 12, alert_growth=50,
                         growth_window=10.0, event_sink=lambda n, d: events.append((n, d)))

        def step(t_ms, commit):
            entry = {"kind": "sample", "t_ms": t_ms, "commit": commit}
            diag._samples.append(entry)
            with diag._lock:
                diag._eval_alert(entry)

        step(0, 10)
        step(11_000, 200)   # +190 over 11 s (>= 50) -> growth raises
        self.assertIsNotNone(diag.alert)
        self.assertEqual(diag.alert["kind"], "growth")
        step(22_000, 201)   # growth stopped: 1st calm sample, alert still held
        self.assertIsNotNone(diag.alert)
        step(33_000, 202)   # 2nd calm sample -> clears
        self.assertIsNone(diag.alert)
        self.assertIn("memdiag.cleared", [n for n, _ in events])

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

    def test_active_flag_true_when_slope_high(self):
        # Review section 4: an alert that is climbing (steep slope) is ACTIVE ->
        # the action layer may auto-stop the leaking capture.
        MB = 1024 ** 2
        diag = make_diag(self.tmp, alert_commit=1000, alert_growth=10 ** 12,
                         slope_window=10.0, slope_stall_bps=10 * MB)
        diag._samples.append({"kind": "sample", "t_ms": 0, "commit": 0})
        entry = {"kind": "sample", "t_ms": 30_000, "commit": 400 * MB}  # ~13 MB/s
        diag._samples.append(entry)
        with diag._lock:
            self.assertTrue(diag._eval_alert(entry))
        self.assertTrue(diag.alert["active"])
        self.assertEqual(diag.alert["kind"], "ceiling")
        self.assertGreaterEqual(diag.alert["slope_bps"], 10 * MB)

    def test_stale_flag_when_commit_high_but_flat(self):
        # A high-but-flat commit is historical retention: alert stays (guard
        # still blocks new work) but active=False -> never kills a healthy
        # running capture for a past leak.
        MB = 1024 ** 2
        diag = make_diag(self.tmp, alert_commit=1000, alert_growth=10 ** 12,
                         slope_window=10.0, slope_stall_bps=10 * MB)
        diag._samples.append({"kind": "sample", "t_ms": 0, "commit": 200 * MB})
        entry = {"kind": "sample", "t_ms": 30_000, "commit": 202 * MB}  # ~0.07 MB/s
        diag._samples.append(entry)
        with diag._lock:
            self.assertTrue(diag._eval_alert(entry))  # ceiling crossed
        self.assertFalse(diag.alert["active"])
        self.assertLess(diag.alert["slope_bps"], 10 * MB)

    def test_slope_rule_raises_fast_leak(self):
        # The whole point of the slope gate: a fast leak is caught here even
        # though the ceiling and the slow growth window are both parked far
        # away (this is exactly the 16 GB-ceiling gap the 2026-12 incident hit).
        MB = 1024 ** 2
        diag = make_diag(self.tmp, alert_commit=10 ** 12, alert_growth=10 ** 12,
                         slope_window=60.0, alert_slope_bps=40 * MB)
        diag._samples.append({"kind": "sample", "t_ms": 0, "commit": 20 * MB})
        entry = {"kind": "sample", "t_ms": 60_000, "commit": 2_720 * MB}  # 45 MB/s
        diag._samples.append(entry)
        with diag._lock:
            self.assertTrue(diag._eval_alert(entry))
        self.assertEqual(diag.alert["kind"], "slope")
        self.assertTrue(diag.alert["active"])
        self.assertGreaterEqual(diag.alert["slope_bps"], 40 * MB)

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



class ApartChildTests(unittest.TestCase):
    """辨識程式載入時一次多用 2～3 GB，不能算成影像擷取漏記憶體。"""

    GB = 1024 ** 3

    def run_samples(self, ocr_pid, ocr, video, apart=None):
        alerts, clock = [], [0]
        real_now = memdiag.now_ms
        with tempfile.TemporaryDirectory() as tmp, FakeWin():
            FakeWin.proc = (self.GB // 10, self.GB // 10)
            memdiag.now_ms = lambda: clock[0]
            try:
                d = memdiag.MemDiag(Path(tmp), alert_sink=alerts.append, apart_fn=lambda: ocr_pid, apart_sink=apart)
                d._win = object()
                for a, b in zip(ocr, video):
                    memdiag.child_processes = lambda win, a=a, b=b: [
                        {"pid": 7, "name": "python.exe", "commit": int(a * self.GB), "ws": 0},
                        {"pid": 8, "name": "python.exe", "commit": int(b * self.GB), "ws": 0}]
                    d.sample()
                    clock[0] += 30_000
            finally:
                memdiag.now_ms = real_now
        return alerts

    def test_loading_the_ocr_engine_is_not_a_capture_leak(self):
        flat = [0.01] * 6
        load = [0, 0, 2.5, 2.5, 2.5, 2.5]
        self.assertEqual(self.run_samples(7, load, flat), [])
        self.assertEqual(len(self.run_samples(None, load, flat)), 1)     # what used to happen

    def test_a_capture_leak_is_still_caught_with_ocr_loaded(self):
        alerts = self.run_samples(7, [2.5] * 6, [0, 0, 3, 6, 9, 12])
        self.assertEqual([a["kind"] for a in alerts], ["slope"])

    def test_an_ocr_process_that_grows_too_big_is_reported_on_its_own(self):
        big = []
        self.assertEqual(self.run_samples(7, [2, 5, 9], [0.01] * 3, apart=big.append), [])
        self.assertEqual(big, [9 * self.GB])


class GuardActiveOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ba-guard-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_active_only_skips_retained_alert(self):
        diag = make_diag(self.tmp)
        diag._alert = {"reason": "r", "active": False, "since_ms": 0, "kind": "growth"}
        diag.guard("開啟視訊", active_only=True)  # retained: allowed
        with self.assertRaises(ToolError):
            diag.guard("開啟視訊")                # default still blocks
        diag._alert["active"] = True
        with self.assertRaises(ToolError):
            diag.guard("開啟視訊", active_only=True)

    def test_ring_file_limit_is_megabytes(self):
        self.assertEqual(memdiag.RING_MAX_BYTES, 4 * 1024 ** 2)


if __name__ == "__main__":
    unittest.main()
