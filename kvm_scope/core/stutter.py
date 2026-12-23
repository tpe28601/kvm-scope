"""Find out where the live picture stalls: capture card, this service, or the page.

A recording lasts up to two minutes. Meanwhile three parts write down times:

- the capture loop: when each frame arrived and how long the read took;
- the MJPEG stream: how long writing each frame to the page took;
- the service itself: a watchdog thread that should wake every 10 ms notes
  each time it woke late (the whole process paused), garbage collections
  that took long, and the process's CPU use each second;

and the page sends its own: when each frame was received and drawn, long
tasks of the browser, and whether the tab was hidden. Frames are matched by
their sequence number, so the clocks of the page and the service never need
to agree.

A picture can also stand still while every frame arrives on time: the SUT did
not move because the mouse did not reach it. So the recording also notes when
input came in and when the keyboard/mouse module failed to answer, and counts
the times the picture stayed exactly the same while the mouse was moving.

The report holds times and counts only, never a picture, so it can be sent
on from a company PC. It is written to <data>/diag/stutter-<time>.json.
"""

from __future__ import annotations

import gc
import json
import os
import statistics
import threading
import time
from pathlib import Path

from .errors import ToolError

GAP_MS = 100           # a pause a person notices
FROZEN_MS = 200        # the same picture this long while the mouse moves
WATCH_TICK = 0.010
WATCH_LATE_MS = 40
GC_SLOW_MS = 5
MAX_SECONDS = 120
GRACE_SECONDS = 20     # wait this long for the page's half before writing without it
MAX_ROWS = 20000


class StutterProbe:
    def __init__(self, diag_dir, context=None):
        self.diag_dir = Path(diag_dir)
        self._context = context or (lambda: {})
        self._lock = threading.Lock()
        self.hid = None         # () -> (unanswered requests so far, ready); set by the service
        self._rec = None        # the recording in progress
        self._last = None       # {"summary", "file"} of the last finished one
        self.active = False     # read without the lock on hot paths

    # ----- control -----------------------------------------------------------
    def start(self, seconds=60):
        seconds = int(seconds)
        if not 10 <= seconds <= MAX_SECONDS:
            raise ToolError("INVALID_REQUEST", f"seconds 必須是 10..{MAX_SECONDS}。")
        with self._lock:
            if self._rec is not None:
                raise ToolError("STUTTER_BUSY", "已經在記錄了，等這一次結束。", 409)
            rec = {"t0": time.perf_counter(), "utc_ms": int(time.time() * 1000),
                   "seconds": seconds, "frames": [], "sends": [], "stalls": [], "gc": [],
                   "cpu": [], "inputs": [], "hid": [], "streams": [], "stop": threading.Event(), "gc_start": None,
                   "context": self._safe_context()}
            self._rec = rec
            self.active = True
        gc.callbacks.append(self._on_gc)
        threading.Thread(target=self._watch, args=(rec,), daemon=True, name="stutter-watch").start()
        return self.status()

    def status(self):
        with self._lock:
            rec = self._rec
            if rec is not None:
                left = rec["seconds"] - (time.perf_counter() - rec["t0"])
                return {"state": "recording", "seconds": rec["seconds"],
                        "left_sec": max(0, round(left)), "frames": len(rec["frames"])}
            if self._last:
                return {"state": "done", **self._last}
            return {"state": "idle"}

    def browser(self, data):
        """The page's half; ends the recording and returns the summary."""
        if not isinstance(data, dict):
            raise ToolError("INVALID_REQUEST", "需要一個物件。")
        with self._lock:
            if self._rec is None:
                raise ToolError("STUTTER_NOT_RECORDING", "目前沒有在記錄。", 409)
        return self._finish(_clean_browser(data))

    def report_path(self):
        with self._lock:
            name = (self._last or {}).get("file")
        if not name:
            raise ToolError("NOT_FOUND", "還沒有報告。", 404)
        return self.diag_dir / name

    # ----- hooks (cheap when not recording) -------------------------------------
    def on_frame(self, seq, read_ms, size):
        rec = self._rec
        if rec is not None and len(rec["frames"]) < MAX_ROWS:
            rec["frames"].append((seq, _ms(rec), round(read_ms, 1), size))

    def on_send(self, seq, write_ms):
        rec = self._rec
        if rec is not None and len(rec["sends"]) < MAX_ROWS:
            rec["sends"].append((seq, _ms(rec), round(write_ms, 1)))

    def on_input(self, moves):
        rec = self._rec
        if rec is not None and len(rec["inputs"]) < MAX_ROWS:
            rec["inputs"].append((_ms(rec), moves))

    def on_stream(self, opened):
        rec = self._rec
        if rec is not None and len(rec["streams"]) < MAX_ROWS:
            rec["streams"].append((_ms(rec), int(opened)))

    def _hid_state(self):
        try:
            return self.hid() if self.hid else None
        except Exception:  # noqa: BLE001 - diagnostics must not end the recording
            return None

    def _on_gc(self, phase, info):
        rec = self._rec
        if rec is None:
            return
        if phase == "start":
            rec["gc_start"] = time.perf_counter()
        elif rec["gc_start"] is not None:
            took = (time.perf_counter() - rec["gc_start"]) * 1000
            rec["gc_start"] = None
            if took >= GC_SLOW_MS and len(rec["gc"]) < MAX_ROWS:
                rec["gc"].append((_ms(rec), round(took, 1), info.get("generation")))

    # ----- inside -------------------------------------------------------------
    def _watch(self, rec):
        cpu_at, cpu_used = time.perf_counter(), time.process_time()
        end = rec["t0"] + rec["seconds"] + GRACE_SECONDS
        hid = self._hid_state()
        rec["hid_base"] = hid[0] if hid else 0
        while not rec["stop"].is_set():
            before = time.perf_counter()
            time.sleep(WATCH_TICK)
            now = time.perf_counter()
            late = (now - before - WATCH_TICK) * 1000
            if late >= WATCH_LATE_MS and len(rec["stalls"]) < MAX_ROWS:
                rec["stalls"].append((_ms(rec) - round(late), round(late)))
            was, hid = hid, self._hid_state()
            if hid != was and hid is not None and len(rec["hid"]) < MAX_ROWS:
                rec["hid"].append((_ms(rec), hid[0], int(hid[1])))
            if now - cpu_at >= 1.0:
                used = time.process_time()
                rec["cpu"].append((_ms(rec), round((used - cpu_used) / (now - cpu_at) * 100)))
                cpu_at, cpu_used = now, used
            if now >= end:          # the page never sent its half
                threading.Thread(target=self._finish, args=(None,), daemon=True).start()
                return

    def _finish(self, page):
        with self._lock:
            rec, self._rec = self._rec, None
            self.active = False
        if rec is None:
            return self.status()
        rec["stop"].set()
        try:
            gc.callbacks.remove(self._on_gc)
        except ValueError:
            pass
        summary = analyze(rec, page)
        report = {"format": 1, "started_utc_ms": rec["utc_ms"], "seconds": rec["seconds"],
                  "context": rec["context"], "summary": summary,
                  "service": {k: rec[k] for k in ("frames", "sends", "stalls", "gc", "cpu",
                                                 "inputs", "hid", "streams")},
                  "page": page}
        name = time.strftime("stutter-%Y%m%dT%H%M%SZ.json", time.gmtime(rec["utc_ms"] / 1000))
        try:
            self.diag_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.diag_dir / (name + ".tmp")
            tmp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.diag_dir / name)
        except OSError as exc:
            summary["write_error"] = str(exc)
            name = None
        with self._lock:
            self._last = {"summary": summary, "file": name}
        return self.status()

    def _safe_context(self):
        try:
            return self._context()
        except Exception as exc:  # noqa: BLE001 - context is a nice-to-have
            return {"error": str(exc)}


def _ms(rec):
    return round((time.perf_counter() - rec["t0"]) * 1000)


def _clean_browser(data):
    """Keep only number rows of the shapes we asked for."""
    def rows(name, width):
        raw = data.get(name)
        out = []
        for row in raw if isinstance(raw, list) else []:
            if (isinstance(row, list) and len(row) == width
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in row)):
                out.append(row)
            if len(out) >= MAX_ROWS:
                break
        return out
    page = {"received": rows("received", 2), "drawn": rows("drawn", 3),
            "longtasks": rows("longtasks", 2), "hidden": rows("hidden", 2), "posts": rows("posts", 2)}
    for key in ("path", "agent"):
        if isinstance(data.get(key), str):
            page[key] = data[key][:200]
    return page


def _gaps(times):
    return [b - a for a, b in zip(times, times[1:])]


def _max_gap_between(times, start, end):
    inside = [t for t in times if start <= t <= end]
    return max(_gaps(inside), default=0)


def _frozen(rec):
    """Times the picture stayed the same while the mouse was moving:
    [[start_ms, length_ms, the module failed to answer]]. A frame of the same
    size to the byte is taken as the same picture."""
    frames, out, i = rec["frames"], [], 0
    moving = [t for t, moves in rec.get("inputs", []) if moves]
    trouble = [row[0] for row in rec.get("hid", [])]
    while i < len(frames):
        j = i
        while j + 1 < len(frames) and frames[j + 1][3] == frames[i][3]:
            j += 1
        start, end = frames[i][1], frames[j][1]
        if end - start >= FROZEN_MS:
            hid = any(start - 100 <= t <= end + 600 for t in trouble)
            if hid or sum(start + 50 <= t <= end for t in moving) >= 3:
                out.append([start, end - start, hid])
        i = j + 1
    return out


def analyze(rec, page):
    """Count the pauses and say where each one started."""
    frames, sends = rec["frames"], rec["sends"]
    arrived = {seq: t for seq, t, _r, _s in frames}
    sent = {}
    for seq, t, _w in sends:
        sent.setdefault(seq, t)
    out = {"frames": len(frames), "gap_ms": GAP_MS}
    arrivals = [t for _seq, t, _r, _s in frames]
    gaps = _gaps(arrivals)
    if gaps:
        out["capture_fps"] = round(len(gaps) / ((arrivals[-1] - arrivals[0]) / 1000), 1) \
            if arrivals[-1] > arrivals[0] else None
        out["capture_median_ms"] = statistics.median(gaps)
        out["capture_max_ms"] = max(gaps)
        out["capture_gaps"] = sum(g > GAP_MS for g in gaps)
    frozen = _frozen(rec)
    out["frozen"] = len(frozen)
    out["frozen_max_ms"] = max((f[1] for f in frozen), default=0)
    out["frozen_hid"] = sum(f[2] for f in frozen)
    out["frozen_examples"] = frozen[:20]
    counts = [rec.get("hid_base", 0)] + [row[1] for row in rec.get("hid", [])]
    out["hid_missed"] = max(counts) - counts[0]
    out["stream_restarts"] = sum(opened for _t, opened in rec.get("streams", []))
    out["slow_posts"] = sum(took > GAP_MS for _t, took in (page or {}).get("posts", []))
    out["slow_writes"] = sum(w > 50 for _seq, _t, w in sends)
    out["service_pauses"] = len(rec["stalls"])
    out["service_pause_max_ms"] = max((ms for _t, ms in rec["stalls"]), default=0)
    out["slow_gc"] = len(rec["gc"])
    cpu = [c for _t, c in rec["cpu"]]
    out["cpu_max_pct"] = max(cpu, default=None)

    if not page or not page.get("drawn"):
        out["page"] = "missing"
        out["verdict"] = _verdict(out, None)
        return out
    drawn = page["drawn"]
    out["drawn"] = len(drawn)
    out["longtasks"] = len(page.get("longtasks", []))
    out["tab_hidden"] = bool(page.get("hidden"))
    where = {"capture": 0, "service": 0, "network": 0, "page": 0}
    examples = []
    received = {seq: t for seq, t in page.get("received", [])}
    send_times = sorted(sent.values())
    recv_times = sorted(received.values())
    busy = [(t, d) for t, d in page.get("longtasks", [])] + \
        [(t, 10 ** 9) for t, _h in page.get("hidden", [])][:1]
    for (s1, t1, _d1), (s2, t2, _d2) in zip(drawn, drawn[1:]):
        if t2 - t1 <= GAP_MS:
            continue
        cause = "page"
        # The page may skip frames on purpose, so look at every frame in between.
        arr = [arrived[s] for s in range(s1, s2 + 1) if s in arrived]
        w1, w2 = sent.get(s1), sent.get(s2)
        r1, r2 = received.get(s1), received.get(s2)
        if len(arr) >= 2 and max(_gaps(arr)) > GAP_MS:
            a1, a2 = arr[0], arr[-1]
            paused = any(a1 <= t <= a2 for t, _ms in rec["stalls"])
            cause = "service" if paused else "capture"
        elif w1 is not None and w2 is not None and _max_gap_between(send_times, w1, w2) > GAP_MS:
            cause = "service"
        elif any(st < t2 and st + dur > t1 for st, dur in busy):
            cause = "page"   # the page itself was busy; that also delays receiving
        elif r1 is not None and r2 is not None and _max_gap_between(recv_times, r1, r2) > GAP_MS:
            cause = "network"
        where[cause] += 1
        if len(examples) < 20:
            examples.append({"page_ms": round(t1), "gap_ms": round(t2 - t1), "cause": cause,
                             "seq": [s1, s2]})
    out["page_gaps"] = sum(where.values())
    out["page_gaps_by_cause"] = where
    out["examples"] = examples
    out["verdict"] = _verdict(out, where)
    return out


def _verdict(out, where):
    text = _verdict_picture(out, where)
    if out.get("frozen"):
        text += (f"另外有 {out['frozen']} 次在動滑鼠，SUT 的畫面卻完全沒變（最長 {out['frozen_max_ms']} ms）")
        text += (f"，其中 {out['frozen_hid']} 次鍵鼠模組沒有回應。" if out["frozen_hid"]
                 else "，鍵鼠模組沒有明顯異常，可能是 SUT 自己停住，或模組短暫忙碌。")
    return text


def _verdict_picture(out, where):
    if not out["frames"]:
        return "記錄期間沒有收到任何畫面：畫面沒開，或擷取卡沒有訊號。"
    if where is None:
        return ("頁面沒有送回它那一半的資料（分頁被關掉或切走了），只能看擷取卡端："
                f"超過 {GAP_MS} ms 的停頓 {out.get('capture_gaps', 0)} 次。")
    total = sum(where.values())
    if not total:
        return f"記錄期間畫面沒有超過 {GAP_MS} ms 的停頓。"
    names = {"capture": "擷取卡端（畫面本來就晚到）", "service": "這個服務（整個程式停住）",
             "network": "服務到網頁之間", "page": "網頁（瀏覽器解碼或畫圖太慢）"}
    top = max(where, key=where.get)
    parts = "、".join(f"{names[k].split('（')[0]} {v} 次" for k, v in where.items() if v)
    return f"畫面停頓 {total} 次：{parts}。大多卡在{names[top]}。"
