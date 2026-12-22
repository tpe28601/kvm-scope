"""Memory diagnostics & guard (incident 2026-12: python.exe commit hit 330 GB
with only 6 GB working set - committed-but-untouched memory, invisible to any
heap-level view). This module gives the daemon a permanently-on, bounded paper
trail of commit/working-set over time plus an anomaly gate.

Design rules (from the incident post-mortem requirements):
- Stdlib only (ctypes against psapi/kernel32); costs ~one API call cluster per
  ``interval`` (default 30 s): negligible next to capture/video work.
- Bounded by construction: JSONL ring (keep_files x max_file_bytes), in-RAM
  sample deque, alert dump written once per alert transition.
- The guard PAUSES NEW TASKS at safe points (start capture / open video /
  submit wait task / memory import) with MEM_GUARD while an alert is active.
  It never stops, kills or interrupts anything running - a firmware flash in
  particular must never be terminated mid-write; only *starting* new work is
  refused, and reads/stops/exports stay available for recovery.
- Never raises out of sampling: a broken counter API logs once and continues.
"""

from __future__ import annotations

import contextlib
import ctypes
import glob
import json
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

from .errors import ToolError
from .storage import now_ms

IS_WIN = sys.platform == "win32"

DEFAULT_INTERVAL = 30.0            # seconds between samples
ALERT_COMMIT_BYTES = 16 * 1024 ** 3   # process commit ceiling that is abnormal
ALERT_GROWTH_BYTES = 2 * 1024 ** 3    # growth over GROWTH_WINDOW while idle-ish
ALERT_GROWTH_WINDOW = 300.0
# The OCR engine is judged on its own: on a graphics card it commits 2-3 GB in
# one step when it loads and then stays flat, which looked like a capture leak
# and closed the video (2026-12-22). A real leak there ends the OCR process only.
APART_COMMIT_BYTES = 8 * 1024 ** 3
CLEAR_RATIO = 0.5                  # alert clears after 2 samples < ratio*alert
# Slope is the fast detector the 300 s growth window is too slow to be: the
# 2026-12 UVC leak ran 110-250 MB/s and would sit under BOTH the 16 GB ceiling
# and the 2 GB/300 s growth rule until ~9 GB had piled up. A steep commit slope
# over a short window catches it within ~one minute; a high-but-flat commit is
# historical retention (warn, guard blocks new work) but NOT active, so a stable
# long capture is never auto-stopped for a past leak. 2026-12 review section 4.
SLOPE_WINDOW = 60.0                # ~2 samples: measure commit slope here
ALERT_SLOPE_BPS = 40 * 1024 ** 2   # commit rising >= this over SLOPE_WINDOW -> alert
# "active" = the leak is moving NOW (auto-stop the capture); a high-but-flat
# commit is retention (warn only). Set BELOW the growth rule's implied rate
# (2 GB / 300 s ~= 6.7 MB/s) so a sustained leak in that band is still caught,
# yet above the noise of any legitimate steady state (this daemon idles ~0).
SLOPE_STALL_BPS = 5 * 1024 ** 2    # >= this -> "active" (still leaking), not stale
WARN_OP_DELTA = 64 * 1024 ** 3 // 1024  # 64 MB in one op -> warn line
RING_KEEP_FILES = 4
RING_MAX_BYTES = 4 * 1024 ** 2   # 4 MB per ring file
ALERT_DUMP_KEEP = 20               # most recent alert-*.json kept; older pruned


# --------------------------------------------------------------------------- APIs

class _PMC(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS_EX (PrivateUsage = "Private Bytes")."""
    _fields_ = [
        ("cb", ctypes.c_uint), ("PageFaultCount", ctypes.c_uint),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _PERF(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint), ("CommitTotal", ctypes.c_size_t), ("CommitLimit", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t), ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t), ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t), ("KernelNonPaged", ctypes.c_size_t),
        ("Handles", ctypes.c_size_t), ("Processes", ctypes.c_size_t),
        ("Threads", ctypes.c_size_t), ("BasePriority", ctypes.c_size_t),
        ("PeakCommitTotal", ctypes.c_size_t),
    ]


class _PE32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint), ("cntUsage", ctypes.c_uint), ("th32ProcessID", ctypes.c_uint),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_uint),
        ("cntThreads", ctypes.c_uint), ("th32ParentProcessID", ctypes.c_uint),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_uint),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _load_win():
    if not IS_WIN:
        return None
    try:
        psapi = ctypes.WinDLL("psapi.dll", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        # argtypes/restype are MANDATORY here: the current-process pseudo handle
        # is 0xFFFFFFFFFFFFFFFF on 64-bit and ctypes' default int conversion
        # overflows (the exact crash this caused when first wired in).
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.GetCurrentProcessId.restype = ctypes.c_uint
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint, ctypes.c_uint]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.Process32FirstW.restype = ctypes.c_int
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.Process32NextW.restype = ctypes.c_int
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_uint]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        psapi.GetPerformanceInfo.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        psapi.GetPerformanceInfo.restype = ctypes.c_int
        return psapi, k32
    except OSError:
        return None


def proc_counters(win):
    """(private_bytes, working_set) of this process; zeros off Windows.
    Counter reads must never raise out: a broken API returns zeros (the guard
    then sees no anomaly rather than breaking the request it instruments)."""
    if not win:
        return 0, 0
    psapi, k32 = win
    try:
        m = _PMC()
        m.cb = ctypes.sizeof(m)
        if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(m), m.cb):
            return 0, 0
        return int(m.PrivateUsage), int(m.WorkingSetSize)
    except Exception:  # noqa: BLE001
        return 0, 0


def system_counters(win):
    """(commit_total, commit_limit, phys_total, phys_avail) bytes; zeros off Windows."""
    if not win:
        return 0, 0, 0, 0
    try:
        pi = _PERF()
        pi.cb = ctypes.sizeof(pi)
        if not win[0].GetPerformanceInfo(ctypes.byref(pi), pi.cb):
            return 0, 0, 0, 0
        return (pi.CommitTotal * 4096, pi.CommitLimit * 4096,
                pi.PhysicalTotal * 4096, pi.PhysicalAvailable * 4096)
    except Exception:  # noqa: BLE001
        return 0, 0, 0, 0


def child_processes(win):
    """[{pid,name,commit,ws}] for direct children of this process (top 8)."""
    if not win:
        return []
    _psapi, k32 = win
    snap = None
    rows = []
    try:
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        me = k32.GetCurrentProcessId()
        row = _PE32()
        row.dwSize = ctypes.sizeof(row)
        ok = k32.Process32FirstW(snap, ctypes.byref(row))
        while ok:
            if row.th32ParentProcessID == me:
                h = k32.OpenProcess(0x1000, 0, row.th32ProcessID)  # QUERY_LIMITED
                if h:
                    m = _PMC()
                    m.cb = ctypes.sizeof(m)
                    if _psapi.GetProcessMemoryInfo(h, ctypes.byref(m), m.cb):
                        rows.append({"pid": row.th32ProcessID, "name": row.szExeFile,
                                     "commit": int(m.PrivateUsage), "ws": int(m.WorkingSetSize)})
                    k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(row))
    except Exception:  # noqa: BLE001 - counter sweep is best effort
        pass
    finally:
        if snap:
            try:
                k32.CloseHandle(snap)
            except Exception:  # noqa: BLE001
                pass
    rows.sort(key=lambda r: r["commit"], reverse=True)
    return rows[:8]


# --------------------------------------------------------------------------- MemDiag

class MemDiag:
    """Always-on commit/watch sampler + new-task gate (see module docstring)."""

    def __init__(self, diag_dir, interval=DEFAULT_INTERVAL,
                 alert_commit=ALERT_COMMIT_BYTES, alert_growth=ALERT_GROWTH_BYTES,
                 growth_window=ALERT_GROWTH_WINDOW, warn_op_delta=WARN_OP_DELTA,
                 keep_files=RING_KEEP_FILES, max_file_bytes=RING_MAX_BYTES,
                 slope_window=SLOPE_WINDOW, slope_stall_bps=SLOPE_STALL_BPS,
                 alert_slope_bps=ALERT_SLOPE_BPS,
                 context_fn=None, event_sink=None, alert_sink=None,
                 apart_fn=None, apart_sink=None, apart_commit=APART_COMMIT_BYTES):
        self.dir = Path(diag_dir)
        self.interval = max(1.0, float(interval))
        self.alert_commit = int(alert_commit)
        self.alert_growth = int(alert_growth)
        self.growth_window = float(growth_window)
        self.slope_window = max(self.interval, float(slope_window))
        self.slope_stall_bps = int(slope_stall_bps)
        self.alert_slope_bps = int(alert_slope_bps)
        self.warn_op_delta = int(warn_op_delta)
        self.keep_files = max(2, int(keep_files))
        self.max_file_bytes = max(64 * 1024, int(max_file_bytes))
        self.context_fn = context_fn          # -> dict: what is this daemon doing now
        self.event_sink = event_sink          # -> callable(event_name, dict)
        self.alert_sink = alert_sink          # -> callable(alert dict) once per raise
        self.apart_fn = apart_fn              # -> pid of the child judged on its own, or None
        self.apart_sink = apart_sink          # -> callable(commit bytes) when it is too big
        self.apart_commit = int(apart_commit)
        self._win = _load_win()
        self._lock = threading.Lock()
        self._samples = deque(maxlen=240)     # 240 x 30s = 2 h trend in RAM
        self._alert = None                    # None | {"since_ms", "reason", "commit"}
        self._clear_streak = 0
        self._stop = threading.Event()
        self._thread = None
        self._api_failed_logged = False
        self._dir_failed_logged = False

    # ---------------- lifecycle ----------------
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="memdiag-sampler")
        self._thread.start()

    def stop(self, timeout=2.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self.sample()
            except Exception:  # noqa: BLE001 - sampling must never kill the daemon
                if not self._api_failed_logged:
                    self._api_failed_logged = True
                    try:
                        self._write({"kind": "error", "msg": "sampler failed; suppressed"})
                    except Exception:  # noqa: BLE001
                        pass

    # ---------------- sampling ----------------
    def sample(self):
        private, ws = proc_counters(self._win)
        commit_total, commit_limit, phys_total, phys_avail = system_counters(self._win)
        entry = {"kind": "sample", "t_ms": now_ms(),
                 "commit": private, "ws": ws,
                 "threads": threading.active_count(),
                 "sys_commit": commit_total, "sys_commit_limit": commit_limit,
                 "phys_avail": phys_avail, "phys_total": phys_total}
        if private or ws:
            entry["children"] = child_processes(self._win)
            apart = self._apart_pid()
            if apart is not None:
                entry["apart_commit"] = sum(c.get("commit", 0) for c in entry["children"] if c.get("pid") == apart)
            kids = sum(c.get("commit", 0) for c in entry["children"]) - entry.get("apart_commit", 0)
            if kids:
                # V2: video capture runs in a child process; the alert rules
                # judge daemon + children so a leak there is still caught.
                entry["commit_self"] = private
                entry["commit"] = private + kids
        with self._lock:
            self._samples.append(entry)
            just_raised = self._eval_alert(entry)
        self._write(entry)
        if self.apart_sink is not None and entry.get("apart_commit", 0) >= self.apart_commit:
            try:
                self.apart_sink(entry["apart_commit"])
            except Exception:  # noqa: BLE001 - a sink failure must not kill sampling
                pass
        if just_raised:
            self._write_alert_dump()
            if self.alert_sink is not None:
                try:
                    self.alert_sink(dict(self._alert or {}))
                except Exception:  # noqa: BLE001 - a sink failure must not kill sampling
                    pass
        return entry

    def _apart_pid(self):
        try:
            return self.apart_fn() if self.apart_fn is not None else None
        except Exception:  # noqa: BLE001 - cannot tell: judge it with the rest
            return None

    def _eval_alert(self, entry):
        """Caller holds self._lock. Returns True only on the sample that RAISES
        the alert, so the evidence dump is written exactly once per alert."""
        if self._win is None:
            return False  # no trustworthy commit counters → rules disabled
        commit = entry["commit"]
        if commit == 0 and self._alert is not None:
            # A transient psapi failure returns commit 0. Reading that as
            # "flat/low" would falsely clear a live alert, so skip judgement.
            return False
        slope = self._slope_bps(entry)
        reason, kind = None, None
        if commit >= self.alert_commit:
            reason = f"commit {commit / 1024 ** 3:.1f} GB >= {self.alert_commit / 1024 ** 3:.0f} GB"
            kind = "ceiling"
        elif slope >= self.alert_slope_bps:
            # Fast leak: caught here long before the 16 GB ceiling or the slow
            # growth window fill (the 2026-12 UVC leak ran 110-250 MB/s).
            reason = (f"commit rising {slope / 1024 ** 2:.0f} MB/s over "
                      f"{int(self.slope_window)} s (>= {self.alert_slope_bps / 1024 ** 2:.0f} MB/s)")
            kind = "slope"
        else:
            old = self._sample_at_least(self.growth_window)
            if old is not None and commit - old["commit"] >= self.alert_growth:
                reason = (f"commit grew {((commit - old['commit']) / 1024 ** 2):.0f} MB in "
                          f"{int(self.growth_window)} s (>= {self.alert_growth / 1024 ** 2:.0f} MB)")
                kind = "growth"
        if reason and self._alert is None:
            self._alert = {"since_ms": entry["t_ms"], "reason": reason,
                           "commit": commit, "kind": kind,
                           "slope_bps": slope, "active": slope >= self.slope_stall_bps}
            self._clear_streak = 0
            return True
        if self._alert is not None:
            # active tracks whether the leak is moving NOW (drives the auto-stop
            # action), refreshed every sample so a stopped leak goes stale.
            self._alert["slope_bps"] = slope
            self._alert["active"] = slope >= self.slope_stall_bps
            # Clear only once NO rule fires and commit has fallen back under half
            # the ceiling, held for 2 consecutive samples. Clearing must follow
            # the rules themselves, not slope alone: a steady sub-ceiling leak
            # keeps the growth rule firing, and clearing on a flat slope would
            # re-raise it every cycle -- churning alert dumps and opening a guard
            # hole once per cycle (2026-12 review section 4).
            if reason is None and commit < self.alert_commit * CLEAR_RATIO:
                self._clear_streak += 1
                if self._clear_streak >= 2:
                    self._alert = None
                    self._clear_streak = 0
                    self._emit("memdiag.cleared", {"commit": commit})
            else:
                self._clear_streak = 0
        return False

    def _slope_bps(self, entry):
        """commit bytes/sec over ~slope_window (0.0 when history is too short)."""
        old = self._sample_at_least(self.slope_window)
        if old is None or old is entry:
            return 0.0
        dt = (entry["t_ms"] - old["t_ms"]) / 1000.0
        if dt <= 0:
            return 0.0
        return max(0.0, (entry["commit"] - old["commit"]) / dt)

    def _sample_at_least(self, window_sec):
        if len(self._samples) < 2:
            return None
        newest = self._samples[-1]
        horizon = newest["t_ms"] - window_sec * 1000.0
        for old in reversed(self._samples):
            if old["t_ms"] <= horizon:
                return old
        return None

    def _write_alert_dump(self):
        """One bounded evidence file per alert: recent samples + what was running."""
        with self._lock:
            samples = list(self._samples)
            alert = dict(self._alert or {})
        frames = {}
        for ident, frame in list(sys._current_frames().items())[:32]:
            stack = []
            for _i in range(8):
                if frame is None:
                    break
                stack.append(f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno} "
                             f"{frame.f_code.co_name}")
                frame = frame.f_back
            frames[str(ident)] = stack
        payload = {"alert": alert, "context": self._context(),
                   "samples": samples[-20:], "thread_frames": frames}
        name = time.strftime("alert-%Y%m%dT%H%M%SZ.json", time.gmtime())
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_text(
                json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            # Names sort chronologically; bound the directory like the ring log
            # so long-running daemons never pile up evidence files unbounded.
            old = sorted(glob.glob(str(self.dir / "alert-*.json")))
            for stale in old[:-ALERT_DUMP_KEEP]:
                try:
                    os.remove(stale)
                except OSError:
                    pass
        except OSError:
            pass
        self._emit("memdiag.alert", alert)

    def _emit(self, event_name, data):
        if self.event_sink is None:
            return
        try:
            self.event_sink(event_name, dict(data))
        except Exception:  # noqa: BLE001 - event log failure must not cascade
            pass

    def _context(self):
        if self.context_fn is None:
            return {}
        try:
            return dict(self.context_fn())
        except Exception:  # noqa: BLE001
            return {}

    # ---------------- op instrumentation ----------------
    @contextlib.contextmanager
    def op(self, name, **meta):
        """Record commit/ws around a heavy operation. The yielded dict accepts
        extra scalar fields (e.g. bytes) from the caller before exit."""
        before, ws_before = proc_counters(self._win)
        t0 = time.monotonic()
        extra = {}
        ok = True
        try:
            yield extra
        except BaseException:
            ok = False
            raise
        finally:
            after, ws_after = proc_counters(self._win)
            delta = after - before
            line = {"kind": "op", "t_ms": now_ms(), "op": name, "ok": ok,
                    "ms": round((time.monotonic() - t0) * 1000, 1),
                    "commit": after, "delta": delta, "ws_delta": ws_after - ws_before}
            line.update({k: v for k, v in meta.items() if isinstance(v, (int, str, bool))})
            line.update({k: v for k, v in extra.items() if isinstance(v, (int, str, bool))})
            if delta >= self.warn_op_delta:
                line["warn"] = "op-delta"
            self._write(line)

    # ---------------- gate ----------------
    @property
    def alert(self):
        with self._lock:
            return None if self._alert is None else {k: v for k, v in self._alert.items()
                                                     if not k.startswith("_")}

    def guard(self, action, active_only=False):
        """Raise MEM_GUARD while an alert is raised. Call only at task START
        points; never around work that must run to completion (flash writes).
        active_only=True: block only while commit is still climbing (a
        high-but-flat retained commit never clears until restart)."""
        state = self.alert
        if state and active_only and not state.get("active", True):
            return
        if state:
            raise ToolError(
                "MEM_GUARD",
                f"記憶體異常警戒中（{state['reason']}，{state['since_ms']} 起）："
                f"已暫停新的「{action}」。進行中的收集不受影響；"
                "查看 /api/diag/memory 與 diag/alert-*.json，由操作者處置後解除。", 503)

    # ---------------- reporting ----------------
    def snapshot(self):
        with self._lock:
            samples = list(self._samples)
        ring = self._ring_files()
        return {"alert": self.alert,
                "latest": samples[-1] if samples else None,
                "recent": samples[-20:],
                "thresholds": {"alert_commit": self.alert_commit,
                               "alert_growth": self.alert_growth,
                               "growth_window_sec": self.growth_window,
                               "slope_stall_bps": self.slope_stall_bps,
                               "alert_slope_bps": self.alert_slope_bps,
                                "slope_window_sec": self.slope_window,
                               "interval_sec": self.interval},
                "ring": ring,
                "context": self._context(),
                "sampler_running": self._thread is not None}

    # ---------------- bounded ring writer ----------------
    def _ring_files(self):
        files = sorted(glob.glob(str(self.dir / "mem-*.jsonl")))
        return {"files": len(files),
                "bytes": sum(os.path.getsize(f) for f in files if os.path.exists(f))}

    def _current_log_path(self):
        stamp = time.strftime("%Y%m%d", time.gmtime())
        path = self.dir / f"mem-{stamp}.jsonl"
        n = 1
        while path.exists() and path.stat().st_size > self.max_file_bytes:
            n += 1
            path = self.dir / f"mem-{stamp}.{n}.jsonl"
        return path

    def _write(self, entry):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self._current_log_path()
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            files = sorted(glob.glob(str(self.dir / "mem-*.jsonl")))
            for old in files[:-self.keep_files]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        except OSError:
            if not self._dir_failed_logged:
                self._dir_failed_logged = True
