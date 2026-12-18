"""The Core Service: the single object the Web API, MCP server and CLI share.

Everything that touches hardware or persistent state lives here so all three
entry points behave identically (same SUT registry, same sessions, same Event
Timeline, same permission enforcement). The daemon process (web.py) owns one
Service instance; the MCP server is a thin HTTP client talking to it.

Background, non-blocking operations (wait_for_log / wait_for_console) run as
async tasks so they never block the request loop and survive client disconnects.
"""

from __future__ import annotations

import json
import statistics
import threading
import time
import uuid

from . import analysis, mf, uart
from .capture import CaptureManager
from .sut import SutManager, has_console
from . import bios_nav, framediff, screen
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
from .bios_guard import BiosGuard
from .ocr import OcrReader
from .ocr_setup import OcrSetup
from .recorder import Recorder
from .permissions import PermissionStore
from .storage import Storage, now_ms
from .usb_driver import DriverSetup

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
        self.ocr = OcrReader(self.storage.root)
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
        self._bios_busy = threading.Lock()     # one BIOS action at a time
        # Commit-memory sampler + new-task gate (incident 2026-12: 330 GB commit
        # with 6 GB working set). Started by the daemon; harmless when not.
        self.stutter = StutterProbe(self.storage.root / "diag", context=self._stutter_context)
        self.video.probe = self.stutter
        self.memdiag = MemDiag(self.storage.root / "diag",
                               context_fn=self._memdiag_context,
                               event_sink=self._memdiag_event,
                               alert_sink=self._memdiag_alert_action)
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
            raise ToolError("WAKE_NO_MAC", "這台測試機還沒填網卡 MAC：到 設定 › 測試機 › 編輯 填寫。", 409)
        sent = wol.send(mac)
        self.storage.append_event(sut_id, "sut.wake", {"networks": len(sent)})
        return {"sent_from": sent}

    def get_sut(self, sut_id):
        return self.suts.get(sut_id)

    def list_suts(self):
        rows = self.suts.list()
        for row in rows:
            row["guard"] = self.guard.status(row["sut_id"])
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

    def read_screen(self, settle_ms=500, timeout_ms=4000, since=None):
        """The screen as a structure (screen.py), read once it has stopped changing.

        A menu that is still drawing, or a page half-way through switching, reads
        as nonsense: wait until the picture has been the same for ``settle_ms``,
        at most ``timeout_ms``; ``stable`` says whether that happened."""
        last_out = self.last_screen
        if since is not None and last_out is not None and last_out["seq"] == since:
            meta, jpeg = self.video.frame(wait_ms=2000)
            if not self.framediff.check(meta["seq"], jpeg, since=since)["changed"]:
                return dict(last_out, unchanged=True)   # the page polls; no OCR for the same picture
        began = time.monotonic()
        deadline = began + max(0, min(int(timeout_ms), 15_000)) / 1000.0
        settle = max(0, min(int(settle_ms), 5000)) / 1000.0
        meta, jpeg = self.video.frame(wait_ms=2000)
        last = framediff.shrink(jpeg)
        same_since, stable = time.monotonic(), settle == 0
        while not stable and time.monotonic() < deadline:
            got = self.video.wait_frame(meta["seq"], min(1.0, max(0.05, deadline - time.monotonic())))
            if got is None:
                if time.monotonic() - same_since >= settle:
                    stable = True       # no new frame: the picture did not change either
                continue
            meta, jpeg = got
            grey = framediff.shrink(jpeg)
            if grey[:4] != last[:4] or framediff.changed_cells(last[4], grey[4], grey[2], grey[3]):
                last, same_since = grey, time.monotonic()
            elif time.monotonic() - same_since >= settle:
                stable = True
        waited = round((time.monotonic() - began) * 1000)
        read = self.ocr.read(jpeg, layout=True)
        self.framediff.check(meta["seq"], jpeg)
        out = screen.parse(read)
        out.update({"seq": meta["seq"], "captured_utc_ms": meta["captured_utc_ms"],
                    "width": read["width"], "height": read["height"], "stable": stable,
                    "waited_ms": waited, "ocr_ms": read["ms"], "summary": screen.summary(out),
                    "tools": screen.tools_for(out["kind"])})
        self.last_screen = out
        return out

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

        def read():
            return self.read_screen(settle_ms=400, timeout_ms=5000)

        def work(cancel):
            nav = bios_nav.BiosNav(read, press, cancel.is_set,
                                   max_steps=600 if action == "map_build" else bios_nav.MAX_STEPS)
            try:
                out = self._bios_run(sut_id, nav, action, page, option, value)
            except ToolError as exc:
                exc.message += f"（已按：{' '.join(nav.log) or '沒有按鍵'}）"
                self.storage.append_event(sut_id, f"bios.{action}",
                                          {"error": exc.code, "keys": nav.log[-40:]})
                raise
            finally:
                self._bios_busy.release()
            out["keys"] = nav.log
            self.storage.append_event(sut_id, f"bios.{action}",
                                      {k: out[k] for k in ("page", "option", "before", "after")
                                       if out.get(k) is not None} | {"keys": nav.log[-40:]})
            return out

        try:
            return self.tasks.submit(f"bios_{action}", work).snapshot()
        except BaseException:
            self._bios_busy.release()
            raise

    def _bios_run(self, sut_id, nav, action, page, option, value):
        platform = self._sut_platform(sut_id)
        if action == "read_page":
            return nav.read_page()
        if action == "map_build":
            built = nav.build_map()
            version = bios_nav.map_version(built["pages"]) or "unknown"
            saved = self.memory.save_bios_map(platform, version, built["pages"], built["kind"])
            return {"platform": platform, "bios_version": version, "via": built["kind"],
                    "pages": [{"name": p["name"], "options": len(p["options"])} for p in built["pages"]],
                    "saved": saved}
        map_version, pages = self.memory.bios_map(platform)
        if action == "goto":
            s = nav.goto(page)
            return {"page": s.get("page"), "focus": s.get("focus"), "changes": s.get("changes")}
        if page:
            nav.goto(page)
        else:
            s = nav.read()
            here = [o["label"] for o in bios_nav.focusable(s)]
            if bios_nav.best(option, here) is None and pages:
                where, _o = bios_nav.find_page(pages, option)
                if where and not (s.get("page") and bios_nav.same(s["page"], where)):
                    nav.goto(where)
                    page = where
        out = nav.set(option, value)
        out["page"] = page or (self.last_screen or {}).get("page")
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
