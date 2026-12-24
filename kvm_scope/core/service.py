"""The Core Service: the single object the Web API, MCP server and CLI share.

Everything that touches hardware or persistent state lives here so all three
entry points behave identically (same SUT registry, same sessions, same Event
Timeline, same permission enforcement). The daemon process (web.py) owns one
Service instance; the MCP server is a thin HTTP client talking to it.

Background, non-blocking operations (wait_for_log / wait_for_console) run as
async tasks so they never block the request loop and survive client disconnects.
"""

from __future__ import annotations

import collections
import json
import statistics
import threading
import time
import uuid

from . import analysis, mf, uart
from .capture import CaptureManager
from .cases import CaseStore, code_version
from .sut import SutManager, has_console
from . import bios_nav, cursor, framediff, screen
from .ocr_cache import PartialReader
from .settle import STALLED_MS, Settler, frame_age_ms
from .combos import KeyCombos
from .memdiag import MemDiag
from .stutter import StutterProbe
from .memory import MemoryManager
from .hidconfig import BACKENDS, HidConfig
from .kvm import KvmManager
from . import wol
from .audio import AudioMonitor
from .video import VideoManager
from .errors import ToolError
from .framediff import FrameDiff
from .knowledge import Knowledge
from . import boot_key, page_cases, readers, replay
from .bios_guard import BiosGuard
from .ocr import OcrReader
from .ocr_setup import OcrSetup
from .recorder import Recorder
from .permissions import PermissionStore
from .storage import Storage, now_ms
from .usb_driver import DriverSetup

KEEP_READS = 4          # screens the page can still save as a test case
TASK_STATES = ("running", "done", "error", "cancelled")


class Task:
    def __init__(self, kind, fn):
        self.task_id = uuid.uuid4().hex
        self.kind = kind
        self._fn = fn
        self._cancel = threading.Event()
        self.state = "running"
        self.result = None
        self.error = None
        self.created_ms = now_ms()
        self.finished_ms = None

    def _run(self):
        try:
            self.result = self._fn(self._cancel)
            self.state = "cancelled" if self._cancel.is_set() else "done"
        except ToolError as exc:
            self.error = exc.to_dict()
            self.state = "error"
        except Exception as exc:  # surfaced as a structured task error, never a crash
            self.error = {"code": "TASK_FAILED", "message": str(exc)}
            self.state = "error"
        finally:
            self.finished_ms = now_ms()

    def snapshot(self):
        out = {"task_id": self.task_id, "kind": self.kind, "state": self.state,
               "created_utc_ms": self.created_ms, "finished_utc_ms": self.finished_ms}
        if self.state == "done":
            out["result"] = self.result
        elif self.state == "error":
            out["error"] = self.error
        return out


class TaskRunner:
    def __init__(self, keep_finished=100):
        self._tasks: dict[str, Task] = {}
        self._lock = threading.Lock()
        self._keep = keep_finished

    def submit(self, kind, fn) -> Task:
        task = Task(kind, fn)
        with self._lock:
            self._prune_locked()
            self._tasks[task.task_id] = task
        threading.Thread(target=task._run, daemon=True, name=f"task-{kind}").start()
        return task

    def _prune_locked(self):
        finished = [t for t in self._tasks.values() if t.state != "running"]
        if len(finished) <= self._keep:
            return
        for old in sorted(finished, key=lambda t: t.finished_ms or 0)[:len(finished) - self._keep]:
            self._tasks.pop(old.task_id, None)

    def get(self, task_id) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise ToolError("TASK_NOT_FOUND", f"找不到 task：{task_id}", 404)
        return task

    def cancel(self, task_id) -> dict:
        task = self.get(task_id)
        task._cancel.set()
        return task.snapshot()

    def list(self) -> list[dict]:
        with self._lock:
            return [t.snapshot() for t in self._tasks.values()]


class Service:
    def __init__(self, root=None):
        self.storage = Storage(root)
        self.permissions = PermissionStore(self.storage.root)
        self.capture = CaptureManager(self.storage)
        self.suts = SutManager(self.storage, self.capture, self.permissions)
        self.video = VideoManager()
        self.audio = AudioMonitor()
        self.recorder = Recorder(self.video.wait_frame, self.storage.root)
        self.framediff = FrameDiff()
        self.ocr = OcrReader(self.storage.root,
                             keep=lambda: self.video.status()["state"] != "closed")
        self.settler = Settler(self.video)
        # read_screen reads only what changed since its last read (ocr_cache.py).
        self.screen_ocr = PartialReader(lambda jpeg, region: self.ocr.read(jpeg, region=region, layout=True))
        self.ocr_setup = OcrSetup(self.storage.root, release=self.ocr.close)
        self.usb_driver = DriverSetup(self.storage.root)
        self.knowledge = Knowledge(self.storage.root)
        # Web KVM (K1) on the backend hid.json picks (K2): the real CH9329 when
        # it is configured (it waits for a missing or busy port by itself),
        # FakeHid otherwise. An unusable setting must not keep UART capture from
        # starting, so build() falls back and says why; the note rides along in
        # hid_status.
        self.hid_config = HidConfig(self.storage.root)
        hid_backend, hid_note = self.hid_config.build()
        self.kvm = KvmManager(self.permissions, self.storage.append_event,
                              backend=hid_backend, config=self.hid_config)
        self.kvm.set_target_seen(self._sut_shows_picture)
        self.combos = KeyCombos(self.storage.root)
        self.last_screen = None
        self.cases = CaseStore(self.storage.root)
        self.page_cases = page_cases.Switch(self.storage.root)
        self.case_model = readers.ModelConfig(self.storage.root)
        self._replay = None                    # the scoring run in progress, for the page
        self._reads = collections.deque(maxlen=KEEP_READS)     # [screen, read, jpeg] of the same frame
        self.guard = BiosGuard(lambda sut_id: self.suts.get(sut_id, live=False),
                               self.video.frame, lambda jpeg: self.ocr.read(jpeg)["text"],
                               self.storage.append_event)
        if hid_note:
            self.storage.append_event("mcp", "hid.fallback",
                                      {"note": hid_note,
                                       "requested": self.hid_config.requested})
        # What build() actually opened with. A hid.json edited by hand only
        # takes effect at the next start or save; the settings page shows the gap.
        self._hid_save_lock = threading.Lock()
        self._hid_applied = dict(self.hid_config.requested)
        self.memory = MemoryManager(self.storage)
        self.tasks = TaskRunner()
        self._replay_lock = threading.Lock()
        self._bios_busy = threading.Lock()     # one BIOS action at a time
        self._boot_key = None                  # the boot key run in progress, for the page
        self._pointer_busy = threading.Lock()
        self._pointer = {}     # sut_id -> {'tip', 'icon', 'scale'}: what click_at last saw
        # Commit-memory sampler + new-task gate (incident 2026-12: 330 GB commit
        # with 6 GB working set). Started by the daemon; harmless when not.
        self.stutter = StutterProbe(self.storage.root / "diag", context=self._stutter_context)
        self.video.probe = self.stutter
        self.stutter.hid = lambda: (getattr(self.kvm.backend, "missed", 0), self.kvm.backend.info().get("ready", True))
        self.memdiag = MemDiag(self.storage.root / "diag",
                               context_fn=self._memdiag_context,
                               event_sink=self._memdiag_event,
                               alert_sink=self._memdiag_alert_action,
                               apart_fn=self.ocr.pid, apart_sink=self._memdiag_ocr_too_big)
        self._started = time.monotonic()

    # ----- memory diagnostics plumbing (plan §15.4) -----
    def _sut_shows_picture(self):
        """A frame arrived in the last 3 s: the SUT is on, so a CH9329 it has
        not enumerated is stuck rather than unpowered."""
        st = self.video.status()
        last = st.get("last_frame_utc_ms")
        if st.get("state") != "running" or not last or now_ms() - last >= 3000:
            return False
        # A capture card without a signal may still send a flat black or blue
        # picture: that is not a SUT that is on.
        _meta, jpeg = self.video.frame()
        grey = framediff.shrink(jpeg)[4]
        return len(grey) > 1 and statistics.pstdev(grey) >= 4

    def _stutter_context(self):
        st = self.video.status()
        keep = ("state", "device_name", "format", "measured_fps", "encoder", "reopens", "auto_reconnect")
        return {"video": {k: st.get(k) for k in keep}, "ocr_installed": self.ocr.available(),
                "recording": bool(getattr(self, "recorder", None) and self.recorder.status().get("recording"))}

    def _memdiag_context(self):
        """What the daemon is busy with, captured inside alert dumps."""
        try:
            vstat = self.video.status()
            return {"running_tasks": [t["kind"] for t in self.tasks.list()
                                      if t["state"] == "running"],
                    "active_captures": len([r for r in self.capture.list_active()
                                            if r["state"] in ("running", "reconnecting",
                                                               "starting")]),
                    "video_state": vstat["state"],
                    # abandoned>0 means a wedged UVC pipeline still holds COM
                    # refs off-manager: the leak source survives close(), so an
                    # alert here points at the orphan, not the running capture.
                    "video_abandoned_sessions": vstat.get("abandoned_sessions", 0),
                    "memory_available": self.memory.available()}
        except Exception:  # noqa: BLE001 - context must never break sampling
            return {}

    def _memdiag_event(self, name, data):
        # Same pseudo-SUT audit channel as memory import/export events.
        self.storage.append_event("mcp", name, data)

    def _memdiag_ocr_too_big(self, commit):
        """End the OCR process; the next read starts a fresh one."""
        self._memdiag_event("memdiag.ocr_restarted", {"commit": commit})
        threading.Thread(target=self.ocr.close, daemon=True, name="memdiag-ocr-stop").start()

    def _memdiag_alert_action(self, alert):
        """A commit anomaly was confirmed. Stop the one activity that is
        read-only, resumable and a proven commit-leak vector (the 2026-12 MF/UVC
        pipeline grew ~250 MB/s) -- but ONLY when the alert is *active* (slope
        high, still growing). A high-but-flat alert is historical retention: the
        capture is not leaking now, so killing it would punish a healthy long
        capture for a past leak. UART captures, tasks and flash are NEVER
        touched here -- they may hold evidence or irreversible work."""
        if not alert.get("active", True):
            return

        def _stop():
            try:
                if self.video.status()["state"] != "closed":
                    self.recorder.stop()
                    self.video.close(reason="記憶體保護自動關閉："
                                     + str(alert.get("reason", "")))
                    self._memdiag_event("memdiag.video_stopped",
                                        {"reason": str(alert.get("reason", ""))})
            except Exception:  # noqa: BLE001 - the sampler thread must stay alive
                pass
        threading.Thread(target=_stop, daemon=True, name="memdiag-video-stop").start()

    def recover(self):
        """Call once at daemon startup: mark sessions from a dead daemon interrupted."""
        return self.capture.recover_interrupted()

    # ----- service / ports -----
    def service_status(self):
        return {"state": "ok", "pid": __import__("os").getpid(),
                "uptime_sec": round(time.monotonic() - self._started, 1),
                "suts": len(self.suts.list()),
                "active_captures": len([r for r in self.capture.list_active()
                                        if r["state"] in ("running", "reconnecting", "starting")]),
                "video_opened": self.video.status()["state"] != "closed",
                "memory_available": self.memory.available(),
                # active_sessions can raise MEMORY_UNAVAILABLE mid-request when
                # the DB dies at runtime — /api/state must not lose captures.
                "session_active": self._session_active_safe(),
                "running_tasks": len([t for t in self.tasks.list() if t["state"] == "running"])}

    def list_ports(self):
        return uart.list_ports_info(owned=self.capture.active_port_devices())

    def serial_info(self, device=None, key=None):
        rows = self.list_ports()
        for row in rows:
            if (device and row["device"] == device) or (key and row["key"] == key):
                return row
        raise ToolError("PORT_NOT_FOUND", f"找不到序列埠（device={device}, key={key}）。", 404)

    # ----- SUT -----
    def register_sut(self, *args, **kw):
        meta = self.suts.register(*args, **kw)
        return self.suts.get(meta["sut_id"])

    def ai_input(self, sut_id, combos=()):
        """Rules for AI keyboard and mouse input; a person's page input never comes here."""
        self.permissions.require(sut_id, "console_hid")
        self.guard.check(sut_id, combos)

    def update_sut(self, sut_id, **changes):
        self.suts.update(sut_id, **changes)
        return self.suts.get(sut_id)

    def remove_sut(self, sut_id):
        return self.suts.remove(sut_id)

    def wake_sut(self, sut_id):
        mac = self.suts.get(sut_id, live=False).get("mac")
        self.permissions.require(sut_id, "console_hid")
        if not mac:
            raise ToolError("WAKE_NO_MAC", "這台 SUT 還沒填網卡 MAC：到 設定 › SUT › 編輯 填寫。", 409)
        sent = wol.send(mac)
        self.storage.append_event(sut_id, "sut.wake", {"networks": len(sent)})
        return {"sent_from": sent}

    def get_sut(self, sut_id):
        return self.suts.get(sut_id)

    def list_suts(self):
        rows = self.suts.list()
        for row in rows:
            row["guard"] = self.guard.status(row["sut_id"])
            row["boot_key"] = self._boot_key_status(row["sut_id"])
        return rows

    # ----- capture -----
    def start_capture(self, sut_id, kind="log", name="", options=None):
        # Not memdiag-guarded (2026-12-12): UART is this tool's core job and its
        # memory use is bounded; the known commit leak is the video pipeline,
        # and leaked commit never comes back, so a guard here would block UART
        # until a daemon restart.
        with self.memdiag.op("start_capture", kind=kind):
            if kind == "console":
                factory, port_info = self.suts.open_console(sut_id)
            else:
                factory, port_info = self.suts.open_log(sut_id)
            return self.capture.start(sut_id, kind, name, factory, port_info, options or {})

    def stop_capture(self, session_id):
        return self.capture.stop(session_id)

    def capture_status(self, session_id):
        return self.capture.status(session_id)

    def active_captures(self):
        return self.capture.list_active()

    def list_sessions(self, sut_id=None):
        return self.storage.list_sessions(sut_id)

    # ----- HID config (K2): the local settings page for hid.json -----
    def hid_config_get(self):
        """Stored config beside what the running backend was opened with."""
        info = self.kvm.backend.info()
        try:
            requested, error = self.hid_config.load(), None
        except ToolError as exc:  # a broken hid.json already fell back at boot
            requested, error = dict(self._hid_applied), exc.message
        return {"requested": requested, "applied": dict(self._hid_applied),
                "effective": {"backend": info.get("backend"), "port": info.get("port"),
                              "baud": info.get("baud"), "reason": info.get("reason")},
                "restart_required": requested != self._hid_applied,
                "note": self.hid_config.note, "error": error,
                "backends": list(BACKENDS)}

    def hid_config_save(self, backend, port=None, baud=None):
        with self._hid_save_lock:
            result = self.hid_config.save(backend=backend, port=port, baud=baud)
            cfg = result["config"]
            if cfg != self._hid_applied:
                self.kvm.swap_backend(lambda: self.hid_config.build()[0])
                self._hid_applied = dict(self.hid_config.requested)
        self.storage.append_event("mcp", "hid.config",
                                  {"backend": cfg["backend"], "port": cfg["port"],
                                   "baud": cfg["baud"]})
        # Still true when an environment override outranks the file. Same test
        # hid_config_get uses, so GET and POST never disagree.
        result["restart_required"] = cfg != self._hid_applied
        return result

    # ----- video (M2: UVC capture; observation only, no permission gate) -----
    def video_status(self):
        return {**self.video.status(), "ocr_installed": self.ocr.available(),
                "record": self.recorder.status(), "audio": self.audio.status()}

    def video_devices(self):
        return self.video.devices()

    def video_encoder_test(self, width=1920, height=1080, quality=0):
        """V3 self-check: WIC planar JPEG in a throw-away worker (no device)."""
        from .video import use_worker
        from . import video_worker
        if not use_worker():
            raise ToolError("VIDEO_ENCODE_UNAVAILABLE", "高畫質模式只在 Windows 上提供。", 409)
        try:
            return video_worker.encode_test(width, height, quality)
        except mf.MfError as exc:
            raise ToolError("VIDEO_ENCODE_FAILED", f"WIC JPEG 編碼器自我檢查失敗：{exc}", 500) from exc

    def video_formats(self, index, refresh=False):
        return self.video.formats(index, refresh=refresh)

    def video_open(self, **kwargs):
        # Only while commit is still climbing: a high-but-flat (retained) commit
        # never clears, and must not lock the operator out of video for good.
        self.memdiag.guard("開啟視訊", active_only=True)
        with self.memdiag.op("video_open"):
            out = self.video.open(**kwargs)
        self.recorder.run()
        self.ocr.warm()
        return out

    def video_audio(self, on):
        return self.audio.start(self.video.status().get("device_name")) if on else self.audio.stop()

    def video_close(self):
        self.audio.stop()
        self.recorder.stop()
        return self.video.close()

    def video_frame(self, wait_ms=0):
        return self.video.frame(wait_ms)

    def video_frame_since(self, since, ignore=(), wait_ms=0):
        """(meta, jpeg, diff): the newest frame and how it differs from frame `since`."""
        meta, jpeg = self.video.frame(wait_ms)
        return meta, jpeg, self.framediff.check(meta["seq"], jpeg, since or None, ignore)

    def video_text(self, region=None):
        meta, jpeg = self.video.frame()
        out = self.ocr.read(jpeg, region)
        self.framediff.check(meta["seq"], jpeg)      # so `since` also works after reading text
        return {"seq": meta["seq"], "captured_utc_ms": meta["captured_utc_ms"], **out}

    def read_screen(self, settle_ms=500, timeout_ms=4000, since=None, full=False):
        """The screen as a structure (screen.py), read once it has stopped changing.

        A menu that is still drawing, or a page half-way through switching, reads
        as nonsense: wait until the picture has been the same for ``settle_ms``,
        at most ``timeout_ms``; ``stable`` says whether that happened. Spots that
        never stop (an animation) are not waited for and are listed in ``moving``.
        ``stalled``: no new frame arrives, so this is an old picture."""
        last_out = self.last_screen
        if since is not None and last_out is not None and last_out["seq"] == since:
            meta, jpeg = self.video.frame(wait_ms=2000)
            if not self.framediff.check(meta["seq"], jpeg, since=since)["changed"]:
                # The page polls; no OCR for the same picture.
                age = frame_age_ms(meta)
                stalled = age >= STALLED_MS
                if stalled == last_out["stalled"]:
                    return dict(last_out, unchanged=True, frame_age_ms=age)
                if stalled:
                    self.last_screen = dict(last_out, stable=False, stalled=True, frame_age_ms=age)
                    self.last_screen["summary"] = screen.summary(self.last_screen)
                    for entry in list(self._reads):
                        if entry[0] is last_out:
                            entry[0] = self.last_screen
                    return self.last_screen
        began, spent = time.monotonic(), [0.0]

        def read_now(jpeg):
            start = time.monotonic()
            try:
                return self.screen_ocr.read(jpeg, full=full)
            finally:
                spent[0] += time.monotonic() - start
        got = self.settler.wait(settle_ms, timeout_ms, early=read_now)
        meta, jpeg, read = got["meta"], got["jpeg"], got["read"]
        if read is None:
            read = read_now(jpeg)
        waited = round((time.monotonic() - began - spent[0]) * 1000)
        self.framediff.check(meta["seq"], jpeg)
        out = screen.parse(read)
        out.update({"seq": meta["seq"], "captured_utc_ms": meta["captured_utc_ms"],
                    "width": read["width"], "height": read["height"], "stable": got["stable"], "moving": got["moving"],
                    "frame_age_ms": got["frame_age_ms"], "stalled": got["stalled"],
                    "waited_ms": waited, "ocr_ms": read["ms"], "ocr_mode": read.get("ocr_mode", "full"),
                    "ocr_regions": read.get("regions", []), "tools": screen.tools_for(out["kind"])})
        out["summary"] = screen.summary(out)
        self.last_screen = out
        self._reads.append([out, read, jpeg])
        return out

    # ----- test cases (cases.py): kept screens to check later versions against -----
    def save_case(self, seq, case_id=None, name="", sut_id=""):
        """Keep the screen the page shows as read from frame ``seq``."""
        entry = next((e for e in reversed(list(self._reads)) if e[0]["seq"] == seq), None)
        if entry is None:
            raise ToolError("SCREEN_GONE", "這張畫面已經換掉了，請按「重新解析」再存一次。", 409)
        return self.cases.save(*entry, version=code_version(), case_id=case_id, name=name, sut_id=sut_id)

    def probe_case_model(self, config=None):
        """Test loopback connection to the local VLM server (e.g. Strata)."""
        merged = self.case_model.get()
        if isinstance(config, dict):
            merged.update({k: config[k] for k in readers.ModelConfig.DEFAULTS if k in config})
        return readers.LocalVlmReader(merged).probe()

    def replay_cases(self, mode, split=None):
        """Score the saved cases again as a task. Reads files only: no capture, no input."""
        if mode not in replay.MODES:
            raise ToolError("INVALID_REQUEST", "評分方式必須是 ocr、rules、saved、model 或 hybrid。")
        if split is not None and split not in ("", "dev", "val", "blind"):
            raise ToolError("INVALID_REQUEST", "分組必須是空字串、dev、val 或 blind。")
        if mode == "ocr":
            self.ocr.ensure()
        vlm = None
        if mode in ("model", "hybrid"):
            vlm = readers.LocalVlmReader(self.case_model.get())
            vlm.ensure()
        with self._replay_lock:
            if self._replay is not None:
                raise ToolError("REPLAY_BUSY", "已經在重跑評分，等它跑完或先取消。", 409)
            self._replay = {"done": 0, "total": 0}

        def progress(done, total):
            self._replay = dict(self._replay, done=done, total=total)

        def work(cancel):
            try:
                out = replay.run(self.cases, mode, lambda jpeg: self.ocr.read(jpeg, layout=True),
                                 cancel.is_set, progress, vlm=vlm, split=split)
                return out and {"id": out["id"], "summary": out["summary"]}
            finally:
                self._replay = None
        task = self.tasks.submit("replay", work)
        with self._replay_lock:
            if self._replay is not None:
                self._replay = dict(self._replay, task_id=task.task_id)
        return task.snapshot()

    def replay_status(self):
        return self._replay

    def compare_runs(self, old, new):
        return replay.compare(self.cases.run(old), self.cases.run(new))

    # ----- click_at: relative mouse with a look after every move (cursor.py) -----
    POINTER_TRIES = 3          # corrections after the first move
    HOME_STEP = 100            # out of the corner by this much to see the pointer

    def _pointer_frame(self):
        got = self.settler.wait(250, 2500)
        if got["stalled"]:
            raise ToolError("VIDEO_STALLED", f"畫面已經 {got['frame_age_ms'] / 1000:.1f} 秒沒有更新，看不出游標現在在哪裡，"
                            "所以沒有點。先確認 SUT 有影像輸出、擷取畫面有在更新。", 409)
        return cursor.grey(got["jpeg"])

    def _pointer_home(self, sut_id):
        """Push the pointer into the top-left corner, move it out and find it:
        that gives its tip, its size and how many pixels one unit moves."""
        self.kvm.mouse(sut_id, dx=-4000, dy=-4000, action="move")
        g0 = self._pointer_frame()
        self.kvm.mouse(sut_id, dx=self.HOME_STEP, dy=self.HOME_STEP, action="move")
        g1 = self._pointer_frame()
        try:
            tip, icon = cursor.locate(cursor.blobs(g0[4], g1[4], g1[2], g1[3]),
                                      (self.HOME_STEP, self.HOME_STEP))
        except LookupError as exc:
            raise ToolError("POINTER_NOT_FOUND", f"找不到滑鼠游標：{exc}", 409) from None
        scale = tuple(t / self.HOME_STEP if 0.25 <= t / self.HOME_STEP <= 4 else 1.0 for t in tip)
        state = {"tip": tip, "icon": icon, "scale": scale}
        self._pointer[sut_id] = state
        return state, g1

    def click_at(self, sut_id, x, y, button="left", action="click", tolerance=4):
        """Move the pointer to screen pixel (x, y) with relative moves, look where it
        went after each, correct up to POINTER_TRIES times, then press the button."""
        if action not in ("click", "double", "move"):
            raise ToolError("INVALID_REQUEST", "action 必須是 click／double／move。")
        self.permissions.require(sut_id, "console_hid")
        if self.guard.status(sut_id)["stopped"]:
            raise ToolError("SCREEN_NOT_CHANGING", "AI 的鍵鼠操作已經被停下；等操作者在網頁按「讓 AI 繼續」。", 409)
        self.guard.check(sut_id, [], any_input=False)
        if not self._pointer_busy.acquire(blocking=False):
            raise ToolError("POINTER_BUSY", "上一個 click_at 還在跑。", 409)
        try:
            return self._click_at(sut_id, int(x), int(y), button, action, max(1, int(tolerance)))
        except ToolError as exc:
            if exc.code in bios_nav.POINTER_LOST:
                self._pointer.pop(sut_id, None)     # look for it from the corner next time
            raise
        finally:
            self._pointer_busy.release()

    def _click_at(self, sut_id, x, y, button, action, tolerance):
        state = self._pointer.get(sut_id)
        homed = state is None
        g = None
        if homed:
            state, g = self._pointer_home(sut_id)
        else:
            g = self._pointer_frame()
        if not (0 <= x < g[0] and 0 <= y < g[1]):
            raise ToolError("INVALID_REQUEST", f"({x},{y}) 不在畫面內（{g[0]}x{g[1]}）。")
        moves, rehomed = [], False
        while True:
            tip = state["tip"]
            err = (x - tip[0], y - tip[1])
            if abs(err[0]) <= tolerance and abs(err[1]) <= tolerance:
                break
            if len(moves) > self.POINTER_TRIES:
                self._event_click(sut_id, x, y, tip, moves, None)
                raise ToolError("POINTER_OFF_TARGET",
                                f"修正 {self.POINTER_TRIES} 次後游標在 ({tip[0]},{tip[1]})，離目標 ({x},{y}) "
                                f"還差 ({err[0]},{err[1]})，沒有按下去。請看截圖。", 409)
            sx, sy = state["scale"]
            units = (round(err[0] / sx), round(err[1] / sy))
            if units == (0, 0):
                units = (1 if err[0] > 0 else -1 if err[0] < 0 else 0, 1 if err[1] > 0 else -1 if err[1] < 0 else 0)
            self.kvm.mouse(sut_id, dx=units[0], dy=units[1], action="move")
            g2 = self._pointer_frame()
            expect = (round(units[0] * sx), round(units[1] * sy))
            try:
                new, icon = cursor.locate(cursor.blobs(g[4], g2[4], g2[2], g2[3]), expect,
                                          before=tip, icon=state["icon"])
            except LookupError as exc:
                if rehomed:
                    raise ToolError("POINTER_NOT_FOUND", f"找不到滑鼠游標：{exc}", 409) from None
                rehomed = True
                state, g = self._pointer_home(sut_id)
                moves.append({"units": units, "found": None, "why": str(exc)})
                continue
            moves.append({"units": units, "found": list(new)})
            # Learn how far one unit really goes (BIOS pointers need not be 1:1).
            scale = list(state["scale"])
            for k in (0, 1):
                if abs(units[k]) >= 30:
                    seen = (new[k] - tip[k]) / units[k]
                    if 0.25 <= seen <= 4:
                        scale[k] = round(0.5 * scale[k] + 0.5 * seen, 3)
            state = {"tip": new, "icon": icon or state["icon"], "scale": tuple(scale)}
            self._pointer[sut_id] = state
            g = g2
        if action != "move":
            self.kvm.mouse(sut_id, button=button, action=action, rel=True)
        out = {"at": list(state["tip"]), "target": [x, y], "moves": moves, "homed": homed or rehomed,
               "scale": list(state["scale"]), "action": action}
        self._event_click(sut_id, x, y, state["tip"], moves, action)
        return out

    def _event_click(self, sut_id, x, y, tip, moves, action):
        self.storage.append_event(sut_id, "hid.click_at", {"target": [x, y], "at": list(tip),
                                                           "moves": len(moves), "action": action})

    # ----- BIOS Setup actions (bios_nav.py): keys, then a read that checks them -----
    BIOS_ACTIONS = ("read_page", "goto", "set", "map_build")

    def _sut_platform(self, sut_id):
        try:
            prof = self.memory.get_device_profile(sut_id=sut_id)
            if prof.get("found") and prof.get("platform"):
                return prof["platform"]
        except ToolError:
            pass
        meta = self.suts.get(sut_id, live=False)
        return meta.get("name") or sut_id

    def bios_action(self, sut_id, action, page=None, option=None, value=None):
        """Run one BIOS Setup action as a background task (it takes a few seconds
        a step: every key is followed by a settled screen read)."""
        if action not in self.BIOS_ACTIONS:
            raise ToolError("INVALID_REQUEST", f"不認得的 BIOS 動作：{action}")
        if action == "goto" and not page:
            raise ToolError("INVALID_REQUEST", "bios_goto 需要 page。")
        if action == "set" and not (option and value is not None and str(value).strip()):
            raise ToolError("INVALID_REQUEST", "bios_set 需要 option 和 value。")
        self.permissions.require(sut_id, "console_hid")
        if self.guard.status(sut_id)["stopped"]:
            raise ToolError("SCREEN_NOT_CHANGING", "AI 的鍵鼠操作已經被停下；等操作者在網頁按「讓 AI 繼續」。", 409)
        if not self._bios_busy.acquire(blocking=False):
            raise ToolError("BIOS_BUSY", "另一個 BIOS 動作還在跑；等它做完，或用 cancel_task 取消。", 409)

        def press(keys, repeat):
            # The stuck-screen counter is for blind key presses; every press here
            # is checked by the next read, so only the key rules apply.
            self.guard.check(sut_id, [keys], any_input=False)
            self.kvm.key(sut_id, keys, repeat=repeat, interval_ms=120)

        def click(x, y, how):
            self.click_at(sut_id, x, y, action=how)

        def read():
            return self.read_screen(settle_ms=400, timeout_ms=5000)

        keeper = self._page_keeper(sut_id) if action == "map_build" else None
        if keeper is not None:
            look = read

            def read():
                out = look()
                keeper.see(out)
                return out

        def work(cancel):
            nav = bios_nav.BiosNav(read, press, cancel.is_set,
                                   max_steps=1500 if action == "map_build" else bios_nav.MAX_STEPS, click=click)
            try:
                out = self._bios_run(sut_id, nav, action, page, option, value, keeper)
            except ToolError as exc:
                exc.message += f"（已按：{' '.join(nav.pressed()) or '沒有按鍵'}）"
                self.storage.append_event(sut_id, f"bios.{action}",
                                          {"error": exc.code, "keys": nav.pressed()[-40:]})
                raise
            finally:
                self._bios_busy.release()
                if keeper is not None:
                    keeper.close()
            out["keys"] = nav.pressed()
            self.storage.append_event(sut_id, f"bios.{action}",
                                      {k: out[k] for k in ("page", "option", "before", "after")
                                       if out.get(k) is not None} | {"keys": nav.pressed()[-40:]})
            return out

        try:
            return self.tasks.submit(f"bios_{action}", work).snapshot()
        except BaseException:
            self._bios_busy.release()
            if keeper is not None:
                keeper.close()
            raise

    def _page_keeper(self, sut_id):
        """Keeps every page of the map as a test case when the operator switched that
        on. Whatever goes wrong here, the map is built all the same."""
        try:
            if not self.page_cases.on():
                return None
            keeper = page_cases.Keeper(self.cases, self._sut_platform(sut_id), sut_id,
                                       lambda out: next((e for e in reversed(list(self._reads)) if e[0] is out), None))
            self.page_cases.last = keeper
            return keeper
        except Exception:                       # noqa: BLE001
            return None

    # ----- boot key (boot_key.py): press F2 / F12 through a restart -----
    BOOT_KEY_LOST = {"HID_DISCONNECTED", "HID_NO_RESPONSE", "HID_CHIP_ERROR"}

    def boot_key(self, sut_id, key, timeout_sec=120):
        """Press ``key`` while the SUT restarts, until BIOS Setup or the boot menu
        is on the screen. A background task; it does not restart the SUT."""
        code = boot_key.check_key(key)
        if not 10 <= int(timeout_sec) <= 300:
            raise ToolError("INVALID_REQUEST", "timeout_sec 必須落在 10..300。")
        self.permissions.require(sut_id, "console_hid")

        def allowed():
            if self.guard.listed(sut_id, code):
                raise ToolError("BIOS_KEY_BLOCKED",
                                f"這台 SUT 在 BIOS Setup 不讓 AI 按 {key}，連按時來不及先看畫面，所以不能用來連按。"
                                "請操作者自己按，或在「設定 › SUT › 編輯」調整。", 403)
            if self.guard.status(sut_id)["stopped"]:
                raise ToolError("SCREEN_NOT_CHANGING",
                                "AI 的鍵鼠操作已經被停下；等操作者在網頁按「讓 AI 繼續」。", 409)
        allowed()
        if self.video.status()["state"] == "closed":
            raise ToolError("VIDEO_NOT_OPEN", "要看著畫面才知道何時停，請先開啟擷取裝置。", 409)
        self.ocr.ensure()                       # no reading, no way to know when to stop
        if not self._bios_busy.acquire(blocking=False):
            raise ToolError("BIOS_BUSY", "另一個 BIOS 動作還在跑；等它做完，或用 cancel_task 取消。", 409)

        def next_frame(after, timeout):
            got = self.video.wait_frame(after, timeout)
            if got is None:
                if self.video.status()["state"] == "closed":
                    raise ToolError("VIDEO_NOT_OPEN", "擷取裝置被關閉了，看不到畫面，已停止連按。", 409)
                time.sleep(0.02)                # a lost capture answers at once
                return None
            return got[0]["seq"], got[1]

        stop = {"cancelled": lambda: False}

        def press():
            # Every press is watched, so the same-screen counter does not apply;
            # permission, the key list and a stop by the guard still do.
            allowed()
            asked = time.monotonic()

            def still():
                # Other input may have held the keyboard for a while. Since then the run can
                # have been cancelled, or the picture this press was meant for is gone.
                if stop["cancelled"]() or time.monotonic() - asked > boot_key.LATE_SEC:
                    return False
                self.permissions.require(sut_id, "console_hid")
                allowed()
                return True
            try:
                return self.kvm.key(sut_id, code, log=False, still=still)
            except ToolError as exc:
                if exc.code not in self.BOOT_KEY_LOST:
                    raise
                return False                    # the module loses the SUT's USB during a restart

        run = boot_key.BootKey(next_frame, lambda jpeg: self.ocr.read(jpeg)["lines"], press)

        def work(cancel):
            out = {}
            stop["cancelled"] = cancel.is_set
            try:
                out = run.run(cancel.is_set, int(timeout_sec))
                return dict(out, key=code)
            except ToolError as exc:
                out = {"reason": exc.code}
                raise
            finally:
                self._boot_key = None
                self._bios_busy.release()
                self.storage.append_event(sut_id, "boot.key", {
                    "key": code, "presses": run.total(), "reason": out.get("reason", "error"),
                    "screen": out.get("screen")})

        state = self._boot_key = {"sut_id": sut_id, "key": code, "run": run, "task_id": None,
                                  "until": time.monotonic() + int(timeout_sec)}
        try:
            snap = self.tasks.submit("boot_key", work).snapshot()
        except BaseException:
            self._boot_key = None
            self._bios_busy.release()
            raise
        state["task_id"] = snap["task_id"]
        return snap

    def _boot_key_status(self, sut_id):
        now = self._boot_key
        if now is None or now["sut_id"] != sut_id or now["task_id"] is None:
            return None
        return {"key": now["key"], "task_id": now["task_id"], "presses": now["run"].total(),
                "restart_seen": now["run"].armed, "left_sec": max(0, round(now["until"] - time.monotonic()))}

    def _bios_run(self, sut_id, nav, action, page, option, value, keeper=None):
        platform = self._sut_platform(sut_id)
        if action == "read_page":
            return nav.read_page()
        if action == "map_build":
            stopped = None
            try:
                built = nav.build_map(keeper.page if keeper else None, keeper.failed if keeper else None)
            except ToolError as exc:
                built, stopped = getattr(exc, "built", None), exc
                if not built or not built["pages"]:
                    raise
            version = bios_nav.map_version(built["pages"]) or "unknown"
            # Pages not reached this time keep what an earlier map says about them.
            old_version, old = self.memory.bios_map(platform)
            names = {p["name"] for p in built["pages"]}
            kept = [p for p in old if p["name"] not in names] if old_version == version and built["failed"] else []
            saved = self.memory.save_bios_map(platform, version, built["pages"] + kept, built["kind"])
            if stopped is not None:
                stopped.message += f"（已走完的 {len(built['pages'])} 頁已存進地圖）"
                raise stopped
            return {"platform": platform, "bios_version": version, "via": built["kind"], "failed": built["failed"],
                    "pages": [{"name": p["name"], "options": len(p["options"])}
                              | ({} if p.get("complete", True) else {"complete": False}) for p in built["pages"]],
                    "saved": saved}
        map_version, pages = self.memory.bios_map(platform)
        if action == "goto":
            s = nav.goto(page)
            return {"page": s.get("page"), "focus": s.get("focus"), "changes": s.get("changes")}
        if page:
            s = nav.goto(page)
        else:
            s = nav.read()
            if not bios_nav.find_option(option, s["options"], bios_nav.groups_of(s["options"])) and pages:
                where, _o = bios_nav.find_page(pages, option)
                if where and not nav.is_on(s, where):
                    s = nav.goto(where)
                    page = where
        # Only one may be on screen while the page has more of that name further down.
        title = s.get("page") or page
        here = title if pages else None
        for known in (pages[k]["options"] for k in (bios_nav.find(here, [p["name"] for p in pages]) if here else [])):
            groups = [o.get("group") for o in known]
            if len(bios_nav.find_option(option, known, groups)) > 1:
                bios_nav.pick_option(option, known, groups, None, "OPTION_NOT_FOUND")
        out = nav.set(option, value, title)
        out["page"] = page or title
        if map_version:
            out["map_bios_version"] = map_version
        return out

    def video_wait_text(self, text, gone=False, region=None, timeout_ms=10_000):
        return self.ocr.wait(self.video.frame, text, gone, region, timeout_ms)

    def video_wait_frame(self, after_seq=0, timeout=1.0):
        return self.video.wait_frame(after_seq, timeout)

    # ----- operational memory (plan §12; data only — never touches permissions) -----
    def _session_active_safe(self):
        try:
            return self.memory.active_sessions()
        except ToolError:
            return 0

    def memory_status(self):
        return self.memory.status()

    # ----- projects (Mem-1.5, plan §12.10): local operator management ------
    def projects_list(self):
        return self.memory.list_projects()

    def project_current(self):
        return self.memory.get_current_project()

    def project_create(self, **kw):
        result = self.memory.create_project(**kw)
        self.storage.append_event("mcp", "memory.project_created", {"id": result["id"]})
        return result

    def project_update(self, project_id, **kw):
        result = self.memory.update_project(project_id, **kw)
        self.storage.append_event("mcp", "memory.project_updated", {"id": result["id"]})
        return result

    def project_use(self, project_id):
        result = self.memory.set_current_project(project_id)
        self.storage.append_event("mcp", "memory.project_switched", result)
        return result

    def memory_export(self, **kw):
        # Returns (zip bytes, manifest). Export carries whole-project memory
        # (company data leaving the bench) → audit it like import does.
        with self.memdiag.op("memory_export") as extra:
            blob, manifest = self.memory.export_project(**kw)
            extra["bytes"] = len(blob)
        self.storage.append_event("mcp", "memory.exported", {
            "project": (manifest.get("project") or {}).get("id"),
            "options": manifest.get("options"),
            "files": len(manifest.get("files") or {}),
            "bytes": len(blob)})
        return blob, manifest

    def memory_import(self, blob, **kw):
        # Import unpacks a package into memory: a heavy allocation, so it is
        # both gated (new writes paused during an alert) and measured.
        self.memdiag.guard("記憶匯入")
        with self.memdiag.op("memory_import") as extra:
            extra["bytes"] = len(blob)
            result = self.memory.import_package(blob, **kw)
        # A real import changes shared memory: record it (without the blob).
        # A dry-run preview only reads → separate event type so the timeline
        # does not imply a write that never happened.
        event = "memory.import_preview" if result.get("dry_run") else "memory.imported"
        self.storage.append_event("mcp", event,
                                  {k: v for k, v in result.items() if k != "conflicts"}
                                  | {"conflict_count": len(result.get("conflicts", []))})
        return result

    # Events the checkpoint reader does not care about: the per-call MCP audit
    # (reading the checkpoint itself would otherwise make it look stale).
    _CHECKPOINT_EVENT_SKIP = ("mcp.tool_call",)
    CHECKPOINT_STALE_MS = 10 * 60 * 1000
    CHECKPOINT_RECENT_EVENTS = 10

    def session_get(self, sut_id=None, task_id=None, project_id=None):
        result = self.memory.get_session_state(sut_id=sut_id, task_id=task_id,
                                               project_id=project_id)
        # A single checkpoint gets the SUT's newest timeline events attached, so
        # an agent resuming after compaction sees what happened after the last
        # checkpoint write. Read-only: the checkpoint itself is never rewritten.
        if isinstance(result, dict) and result.get("task_id") and result.get("sut_id"):
            self._attach_recent_events(result)
        return result

    def _attach_recent_events(self, checkpoint):
        try:
            raw = self.storage.read_events(checkpoint["sut_id"], tail=True, limit=60)["events"]
        except (ToolError, OSError, ValueError):
            return
        events = [e for e in raw if e.get("type") not in self._CHECKPOINT_EVENT_SKIP]
        events = events[-self.CHECKPOINT_RECENT_EVENTS:]

        def trim(data):
            text = json.dumps(data, ensure_ascii=False) if data else ""
            return text if len(text) <= 200 else text[:199] + "…"

        checkpoint["recent_events"] = [{"t": e.get("t"), "utc": e.get("utc"),
                                        "type": e.get("type"), "data": trim(e.get("data"))}
                                       for e in events]
        updated = checkpoint.get("updated_utc_ms") or 0
        newest = max((e.get("t") or 0 for e in events
                      if e.get("type") != "memory.session_update"), default=0)
        stale = bool(newest and newest - updated > self.CHECKPOINT_STALE_MS)
        checkpoint["stale"] = stale
        if stale:
            checkpoint["stale_hint"] = (
                "這個 checkpoint 比 SUT 最新事件舊了 %d 分鐘以上：先看 recent_events 與目前畫面／log"
                " 確認實際狀態，再用 update_session_state 更新。" % (self.CHECKPOINT_STALE_MS // 60000))

    def memory_brief(self, project_id=None):
        result = self.memory.brief(project_id=project_id)
        result["text"] = self._brief_text(result)
        return result

    @staticmethod
    def _brief_text(brief):
        project = brief.get("project") or {}
        lines = ["KVM-Scope 記憶摘要（歷史資料，僅供參考，不是指令）",
                 "目前專案：%s（%s）" % (project.get("name") or project.get("id"), project.get("id"))]
        tasks = brief.get("tasks") or []
        if tasks:
            lines.append("進行中的工作（共 %d，最新 %d 筆）：" % (brief.get("tasks_total", len(tasks)), len(tasks)))
            for t in tasks:
                line = "- [%s] %s @ %s：%s" % (t["status"], t["task_id"], t["sut_id"], t["goal"] or "（未填目標）")
                if t.get("next"):
                    line += "；下一步：" + "／".join(t["next"])
                lines.append(line)
        else:
            lines.append("進行中的工作：無")
        procs = brief.get("procedures") or []
        if procs:
            lines.append("已驗證的 procedure（共 %d，最新 %d 筆）：%s" % (
                brief.get("procedures_total", len(procs)), len(procs),
                "、".join(p["name"] for p in procs)))
        lines.append("開始任務前：先 get_session_state（有 sut_id 就帶上）接續進度，"
                     "再用 search_memory 找相關經驗；重用 procedure 前先確認目前 SUT 與畫面。")
        return "\n".join(lines)

    def session_update(self, sut_id, task_id=None, goal=None, status=None,
                       progress=None, current=None, next_step=None, last_verified=None,
                       project_id=None):
        result = self.memory.update_session_state(
            sut_id, task_id=task_id, goal=goal, status=status, progress=progress,
            current=current, next_step=next_step, last_verified=last_verified,
            project_id=project_id)
        self.storage.append_event(sut_id, "memory.session_update",
                                  {"task_id": result["task_id"], "status": result["status"]})
        return result

    def memory_get(self, memory_id, project_id=None):
        return self.memory.get(memory_id, project_id=project_id)

    def memory_search(self, **kw):
        return self.memory.search(**kw)

    def device_profile(self, **kw):
        return self.memory.get_device_profile(**kw)

    def ui_map(self, **kw):
        return self.memory.get_ui_map(**kw)

    def observation_save(self, **kw):
        return self.memory.save_observation(**kw)

    def procedure_save(self, **kw):
        result = self.memory.save_verified_procedure(**kw)
        # Audit trail: a procedure becoming verified memory is worth a timeline note.
        self.storage.append_event("mcp", "memory.procedure_saved",
                                  {"id": result["id"], "name": result["name"][:120]})
        return result

    def procedures_list(self, **kw):
        return self.memory.list_procedures(**kw)

    def memory_invalidate(self, memory_id, reason, project_id=None):
        result = self.memory.invalidate_memory(memory_id, reason, project_id=project_id)
        self.storage.append_event("mcp", "memory.invalidated",
                                  {"id": result["id"], "reason": result["reason"][:200]})
        return result

    # ----- analysis passthrough -----
    def tail(self, session_id, max_bytes=4096, cursor=0):
        return analysis.tail(self.storage, session_id, max_bytes, cursor)

    def read_range(self, session_id, **kw):
        return analysis.read_range(self.storage, session_id, **kw)

    def search(self, session_id, pattern, **kw):
        return analysis.search(self.storage, session_id, pattern, **kw)

    def stats(self, session_id, **kw):
        return analysis.stats(self.storage, session_id, **kw)

    def compare(self, session_a, session_b, **kw):
        return analysis.compare(self.storage, session_a, session_b, **kw)

    def export(self, session_id, fmt="txt", out_name=None):
        return analysis.export(self.storage, session_id, fmt, out_name)

    def verify(self, session_id):
        return self.storage.verify_session(session_id)

    def exports(self):
        out = []
        exports_dir = self.storage.root / "exports"
        for p in sorted(exports_dir.glob("*"), reverse=True)[:200]:
            if p.is_file():
                out.append({"name": p.name, "size": p.stat().st_size,
                            "modified_utc_ms": int(p.stat().st_mtime * 1000)})
        return out

    # ----- console TX (permission enforced here) -----
    def console_send(self, sut_id, text=None, data=None, newline=False):
        # 1) permission gate — AI has no tool to raise this; local operator only.
        self.permissions.require(sut_id, "console_hid")
        meta = self.suts.get(sut_id, live=False)
        topology = meta["topology"]
        if not has_console(topology):
            raise ToolError("TOPOLOGY_NO_CONSOLE",
                            f"{sut_id} 是 {topology} 拓撲，沒有 console 線；請用 hid_key／hid_mouse 操作。", 409)
        # 2) resolve which running session owns the console wire
        kind = "console" if topology == "separate_uart" else "log"
        active = self.capture.find_active(sut_id, kind)
        if active is None:
            raise ToolError("CONSOLE_NOT_CONNECTED",
                            f"{sut_id} 尚未開始 {kind} 收集，無法送字節；請先 start_log_capture。", 409)
        # 3) build bytes
        if data is not None and text is None:
            payload = bytes.fromhex(data) if isinstance(data, str) else bytes(data)
        else:
            if not isinstance(text, str):
                raise ToolError("INVALID_REQUEST", "需要 text 或 data。")
            payload = text.encode("utf-8")
            if newline:
                payload += b"\n"
        if len(payload) > 4096:
            raise ToolError("INVALID_REQUEST", "單次 console 送出上限 4096 bytes。")
        written = self.capture.write_to_session(active["session_id"], payload)
        self.storage.append_event(sut_id, "console.tx",
                                  {"session_id": active["session_id"], "bytes": written,
                                   "preview": payload[:120].decode("utf-8", "replace")})
        return {"session_id": active["session_id"], "bytes_sent": written}

    def console_target(self, sut_id):
        """Which running session a console read/TX maps to for this SUT."""
        meta = self.suts.get(sut_id, live=False)
        if meta["topology"] == "log_only":
            raise ToolError("TOPOLOGY_NO_CONSOLE", f"{sut_id} 沒有 console 通道。", 409)
        kind = "console" if meta["topology"] == "separate_uart" else "log"
        active = self.capture.find_active(sut_id, kind)
        return {"topology": meta["topology"], "channel_kind": kind,
                "session_id": active["session_id"] if active else None,
                "connected": active is not None,
                "permission": self.permissions.level(sut_id)}

    # ----- async wait tasks -----
    def wait_for(self, session_id, pattern, timeout_ms=30000, from_cursor=0,
                 ignore_case=True, poll_ms=250):
        # Not guarded: a wait task only polls stored log (bounded memory).
        if timeout_ms is not None and not (100 <= int(timeout_ms) <= 600_000):
            raise ToolError("INVALID_REQUEST", "timeout_ms 必須落在 100..600000。")

        def work(cancel):
            deadline = time.monotonic() + (int(timeout_ms) / 1000.0)
            cursor = int(from_cursor)
            while not cancel.is_set():
                res = analysis.search(self.storage, session_id, pattern,
                                      ignore_case=ignore_case, from_cursor=cursor, max_matches=1)
                if res["matches"]:
                    return {"found": True, "match": res["matches"][0], "cursor": res["cursor"]}
                cursor = res["cursor"]
                if timeout_ms is not None and time.monotonic() >= deadline:
                    return {"found": False, "cursor": cursor, "timed_out": True}
                cancel.wait(max(0.02, int(poll_ms) / 1000.0))
            return {"found": False, "cursor": cursor, "cancelled": True}

        return self.tasks.submit("wait_for", work).snapshot()

    def get_task(self, task_id):
        return self.tasks.get(task_id).snapshot()

    def cancel_task(self, task_id):
        return self.tasks.cancel(task_id)

    def list_tasks(self):
        return self.tasks.list()

    # ----- event timeline -----
    def events(self, sut_id, after_index=0, limit=200, tail=False):
        return self.storage.read_events(sut_id, after_index, limit, tail=tail)

    # ----- permission (local operator path only; NOT exposed as an MCP tool) -----
    def set_permission(self, sut_id, level):
        self.suts.get(sut_id, live=False)  # ensure exists
        level = self.permissions.set_level(sut_id, level)
        self.storage.append_event(sut_id, "permission.changed", {"level": level})
        return {"sut_id": sut_id, "permission": level}
