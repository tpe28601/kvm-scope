"""Video capture manager (M2-1): one UVC device open at a time, MJPEG passthrough.

The daemon grabs frames on a background thread and keeps the newest ones in a
small ring buffer, so snapshot requests never touch the device directly and an
MCP client disconnecting cannot stall the stream. Frames are whole JPEGs when
the chosen format is MJPG (Media Foundation hands the card's JPEG straight
back), which is what both the Web UI and the MCP capture_frame tool serve.

All Media Foundation access goes through core.mf; tests replace that module
with a fake, so every state machine path here is testable without hardware.

Opened means "keep it open": until close() is called a keeper thread reopens the
same device after a failure (cable, card or worker died) and, with the capture in
a child process, also when a live device has sent nothing for STALL_SEC.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque

from . import mf, video_worker
from .errors import ToolError
from .storage import now_ms

# Pipeline startup hands over stale/black artifacts; skip them like the probe did.
STARTUP_SKIP_FRAMES = 3
# ReadSample is blocking; after stop is set the grab thread gets this long to
# return before close() gives up (a hung driver would otherwise wedge shutdown).
JOIN_TIMEOUT_SEC = 3.0
_REAL_MF = mf


def use_worker():
    """V2: stream through a child process (video_worker) on Windows with the
    real Media Foundation module. Tests swap `mf` for a fake and stay
    in-process, on any OS."""
    return sys.platform == "win32" and mf is _REAL_MF


def pick_format(formats, fourcc="MJPG", width=0, height=0, fps=0):
    """Rank native media types: requested size first, then fps match, prefer
    <= 1080p (enough for OCR/setup screens), then larger pixel count and fps."""
    candidates = [t for t in formats if not fourcc or t["fourcc"] == fourcc]
    if not candidates:
        seen = sorted({t["fourcc"] for t in formats})
        raise ToolError("VIDEO_FORMAT_UNAVAILABLE",
                        f"裝置沒有 {fourcc} 格式；可用：{'、'.join(seen) or '（無）'}。", 409)

    def rank(t):
        size_ok = 1 if (not width or t["width"] == width) and (not height or t["height"] == height) else 0
        fps_ok = 1 if not fps or abs(t["fps"] - fps) < 0.5 else 0
        px = t["width"] * t["height"]
        return (size_ok, fps_ok, px <= 1920 * 1080, px, t["fps"])

    return max(candidates, key=rank)


def _try_source_shutdown(stream, note):
    """Best effort IMFMediaSource::Shutdown from the close() helper thread.
    The HRESULT goes into `note` for status.last_error: whether Shutdown
    itself failed or the driver ignored it decides the operator's next step
    (retry close vs replug). Any exception is non-actionable: the caller
    simply re-joins the grab thread and reports state as before.

    This helper calls into COM (Shutdown is a vtable call), so it needs its
    own apartment like every other COM-touching thread (2026-12 review)."""
    try:
        mf.ensure_thread_com()
    except Exception as exc:  # noqa: BLE001 - no apartment -> cannot safely call COM
        note.append(f"Shutdown COM 初始化失敗：{exc}")
        return
    try:
        hr = stream.shutdown()
        if isinstance(hr, int):
            note.append(f"Shutdown hr=0x{hr & 0xFFFFFFFF:08X}")
    except Exception as exc:  # noqa: BLE001 - cleanup path, nothing to do with it
        note.append(f"Shutdown 例外：{exc}")
    finally:
        mf.uninit_thread_com()


def _reap_video_pipeline(thread, killer, stream):
    """Sole owner of a wedged session's teardown (2026-12 review #2.2).

    A close() that could not clear every thread that may still be inside a COM
    call on this pipeline must NOT release it here (use-after-release) nor hand
    ownership to the grab thread's finally (the grab thread may already have
    unwound while the shutdown helper stayed wedged -> nothing would ever
    release, the exact leak). Instead ONE janitor waits for both helper threads
    to leave the COM objects, then is the only caller of stream.close(). If the
    driver never unwinds this daemon thread stays parked (bounded: only wedged
    closes spawn one) and the refs are reclaimed at process exit, exactly as
    before -- but the moment the driver frees the device the committed sample
    buffers go away instead of leaking at ~250 MB/s forever.

    The janitor performs the final Shutdown + Release, so it must run on a
    COM-initialised apartment (mf invariant); releasing without one is undefined
    for objects whose last Release destructs and re-enters MF services."""
    try:
        mf.ensure_thread_com()
    except Exception:  # noqa: BLE001 - proceed anyway: skipping the Release would leak the pipeline
        pass
    try:
        if thread is not None:
            thread.join()          # never release while the grab thread is live
        if killer is not None:
            killer.join()          # ... or while Shutdown is still in a COM call
        if stream is not None:
            stream.close()
    except Exception:  # noqa: BLE001 - best effort; nothing left to report to
        pass
    finally:
        try:
            mf.uninit_thread_com()
        except Exception:  # noqa: BLE001
            pass


def _serves_jpeg(session):
    """MJPG passthrough, or a V3 worker that encodes NV12 to JPEG itself."""
    fmt = session["format"]
    return fmt["fourcc"] == "MJPG" or bool(fmt.get("jpeg"))


class VideoManager:
    # UVC drivers keep tearing the pipeline down after close(); a re-open that
    # races that teardown (2026-12: UI auto-open vs. manual re-apply at
    # 1080p60) makes the driver stack up stream buffers - several GB of process
    # commit per cycle. Give the driver this much quiet time before a re-open.
    TEARDOWN_GRACE_SEC = 1.5
    KEEPER_TICK_SEC = 0.5
    RETRY_SEC = (1.0, 2.0, 5.0, 10.0)        # after a failure; the last one repeats
    # No frames at all is also what a powered-off target looks like, so these
    # grow: a card that resumes by itself is never disturbed for long.
    STALL_SEC = (10.0, 20.0, 40.0, 60.0)
    FPS_SILENT_SEC = 1.5     # measured_fps reads 0 once frames stop for this long

    def __init__(self, ring_frames=60, ring_bytes=32 * 1024 * 1024):
        self.probe = None    # stutter.StutterProbe, set by the service
        self._cond = threading.Condition(threading.RLock())
        self._session = None
        self._abandoned = 0  # wedged sessions orphaned by close(); see close()
        self._last_close_mono = 0.0
        # Native format lists by device symbolic link (index as fallback key),
        # filled on every successful open. Listing formats while the device is
        # closed would ActivateObject it -- a close->open on the driver right
        # before the user's own open (2026-12-11 review #1) -- so the UI reads
        # this cache and only an explicit refresh activates the device.
        self._format_cache = {}
        # Why the last session ended when it was not the user's close (e.g. the
        # memdiag alert): shown while closed so the UI can explain it instead
        # of silently re-opening (manual-open model, 2026-12-12).
        self._last_stop = None
        self._open_lock = threading.Lock()   # one open at a time (user or keeper)
        self._want = None        # what to keep open: {"args", "link", "name"}; None = closed
        self._seq = 0            # frame numbers go on across reopens: live viewers stay attached
        self._reopens = 0
        self._last_error = ""
        self._keeper = None
        self._keeper_wake = threading.Event()
        self.ring_frames = max(1, int(ring_frames))
        self.ring_bytes = max(1024, int(ring_bytes))

    # ------------------------------------------------------------------
    def status(self):
        with self._cond:
            out = {"available": mf.available(),
                   "state": self._session["state"] if self._session else "closed",
                   "abandoned_sessions": self._abandoned}
            if not self._session and self._last_stop:
                out["last_stop"] = dict(self._last_stop)
            if self._session:
                out.update(self._session_public())
            elif self._want:
                out.update({"state": "reconnecting", "device_name": self._want["name"],
                            "last_error": self._last_error})
            out["auto_reconnect"] = self._want is not None
            out["reopens"] = self._reopens
            return out

    def devices(self):
        if not mf.available():
            return []
        try:
            rows = mf.list_capture_devices()
        except mf.MfError as exc:
            raise ToolError("VIDEO_ENUM_FAILED", f"UVC 裝置枚舉失敗：{exc}", 500) from exc
        with self._cond:
            opened = self._session["device_index"] if self._session else None
        for row in rows:
            row["is_open"] = row["index"] == opened
        return rows

    def _cache_keys(self, index, link=""):
        return [k for k in (("link", link) if link else None, ("index", index)) if k]

    def formats(self, index, refresh=False):
        """Native formats of one device.

        Streaming device -> the list captured at open(). Closed device -> the
        cached list from its last open (no driver access); [] when never opened.
        Only refresh=True activates a closed device to enumerate (an explicit
        operator action, never a page load or poll)."""
        with self._cond:
            if self._session and self._session["device_index"] == index:
                # The device is streaming: return the list captured at open().
                chosen = self._session["format"]["index"]
                return [dict(t, chosen=t["index"] == chosen)
                        for t in self._session["device_formats"]]
            if self._session and refresh:
                # Another device is open; enumerating would still activate the
                # requested one. Refuse rather than touch the driver mid-stream.
                raise ToolError("VIDEO_BUSY", "擷取中無法重新讀取其他裝置的格式；請先關閉。", 409)
        link = ""
        if not refresh:
            try:
                link = next((r.get("link", "") for r in self.devices() if r["index"] == index), "")
            except ToolError:
                link = ""
            with self._cond:
                for key in self._cache_keys(index, link):
                    if key in self._format_cache:
                        return [dict(t, chosen=False) for t in self._format_cache[key]]
            return []
        grace = self.TEARDOWN_GRACE_SEC - (time.monotonic() - self._last_close_mono)
        if 0 < grace:
            time.sleep(grace)  # same driver quiet time as open()
        try:
            if use_worker():
                native = video_worker.list_native_formats(index)
            else:
                native = mf.list_native_formats(index)
        except mf.MfError as exc:
            raise ToolError("VIDEO_FORMATS_FAILED",
                            f"讀取裝置 {index} 格式失敗（是否已被其他程式佔用？）：{exc}", 409) from exc
        finally:
            # The enumeration activated and released the device: later opens
            # must give the driver the same teardown grace as after close().
            self._last_close_mono = time.monotonic()
        try:
            link = next((r.get("link", "") for r in self.devices() if r["index"] == index), "")
        except ToolError:
            link = ""
        with self._cond:
            for key in self._cache_keys(index, link):
                self._format_cache[key] = [dict(t) for t in native]
        return [dict(t, chosen=False) for t in native]

    # ------------------------------------------------------------------
    def open(self, index=None, name=None, fourcc="MJPG", width=0, height=0, fps=0, quality=0):
        args = {"fourcc": fourcc, "width": width, "height": height, "fps": fps,
                "quality": quality}
        with self._open_lock:
            with self._cond:
                lost = self._session is not None and self._session["state"] == "lost"
                if lost or self._session is None:
                    self._want = None    # the operator's choice replaces what we were retrying
            if lost:
                self._close_session()
            out = self._open(index=index, name=name, **args)
            with self._cond:
                session = self._session
                if session is not None and self._want is None:
                    self._want = {"args": args, "link": session["device_link"],
                                  "name": session["device_name"]}
                if self._keeper is None and self._want is not None:
                    self._keeper = threading.Thread(target=self._keep_open, daemon=True,
                                                    name="video-keeper")
                    self._keeper.start()
            return dict(out, auto_reconnect=True)

    # ------------------------------------------------------------------ keeper
    def _keep_open(self):
        attempt, stalls, retry_at = 0, 0, 0.0
        while True:
            self._keeper_wake.wait(self.KEEPER_TICK_SEC)
            self._keeper_wake.clear()
            with self._cond:
                want, session = self._want, self._session
                if want is None:
                    self._keeper = None      # open() starts a new one
                    return
                now = time.monotonic()
                why = None
                if session is None or session["state"] == "lost":
                    if session is not None:
                        self._last_error = session["last_error"]
                    why = self._last_error or "擷取中斷"
                elif session["state"] in ("starting", "running"):
                    quiet = now - (session["last_mono"] or session["opened_mono"])
                    if session["frames"] and quiet < self.FPS_SILENT_SEC:
                        attempt = stalls = 0
                    limit = self.STALL_SEC[min(stalls, len(self.STALL_SEC) - 1)]
                    if session.get("worker") and quiet >= limit:
                        why = f"{int(quiet)} 秒沒有收到畫面"
                        stalls += 1
                        retry_at = now
                if why is None or now < retry_at:
                    continue
            with self._open_lock:
                with self._cond:
                    if self._want is not want or self._session is not session:
                        continue             # the operator acted in between
                    self._last_error = why
                if session is not None:
                    self._close_session()
                try:
                    self._reopen(want)
                    with self._cond:
                        self._reopens += 1
                except Exception as exc:  # noqa: BLE001 - keep trying, whatever it was
                    with self._cond:
                        self._last_error = getattr(exc, "message", None) or str(exc)
                    with self._cond:
                        stale = self._want is not want
                else:
                    with self._cond:
                        stale = self._want is not want
                    if stale:
                        self._close_session()   # closed while we were reopening
            retry_at = time.monotonic() + self.RETRY_SEC[min(attempt, len(self.RETRY_SEC) - 1)]
            attempt += 1

    def _reopen(self, want):
        """Same card, wherever Windows lists it now: indexes shift on a re-plug."""
        rows = self.devices()
        hits = ([r for r in rows if want["link"] and r.get("link") == want["link"]]
                or [r for r in rows if r["name"] == want["name"]])
        if not hits:
            raise ToolError("VIDEO_NO_DEVICE", f"找不到 {want['name']}（可能已拔出）。", 404)
        self._open(index=hits[0]["index"], **want["args"])

    def _open(self, index=None, name=None, fourcc="MJPG", width=0, height=0, fps=0, quality=0):
        if not mf.available():
            raise ToolError("VIDEO_UNSUPPORTED",
                            f"此電腦無法使用 Media Foundation：{mf.unavailable_reason()}", 503)
        with self._cond:
            session = self._session
        if session is not None:
            # Idempotent re-open (e.g. the UI's auto-open ticking while the
            # device is already streaming with the settings it would pick):
            # same effective format -> no-op, never touch the driver.
            if (self._noop_reopen(session, index, name, fourcc, width, height, fps)
                    and (not quality or quality == session["format"].get("quality", quality))):
                return self.status()
            raise ToolError("VIDEO_BUSY",
                            f"{session['device_name']} 已在擷取中；請先 close。", 409)
        grace = self.TEARDOWN_GRACE_SEC - (time.monotonic() - self._last_close_mono)
        if 0 < grace:
            time.sleep(grace)  # let the UVC driver finish tearing down
        rows = self.devices()
        target = self._select_device(rows, index, name)
        # Single activation: open_capture enumerates the native formats on the
        # live reader and lets pick_format choose among them, so open() never
        # does a separate list_native_formats() activate (which would make
        # every open a rapid close->open on the driver -- 2026-12 review #2.1).
        # pick_format's ToolError (e.g. requested fourcc absent) bubbles up
        # unchanged; open_capture releases the COM refs before re-raising.
        def _picker(native):
            return pick_format(native, fourcc=fourcc, width=width, height=height, fps=fps)
        worker = use_worker()
        if fourcc in video_worker.ENCODE_FOURCCS and not worker:
            raise ToolError("VIDEO_ENCODE_UNAVAILABLE",
                            f"{fourcc} 高畫質模式需要影像子程序（Windows）；請改用 MJPG。", 409)
        try:
            if worker:
                # V2: the child activates the device and streams; closing it
                # gives every byte back to the OS (plan section 2.2).
                stream = video_worker.open_capture(target["index"], fourcc=fourcc,
                                                   width=width, height=height, fps=fps,
                                                   quality=quality)
            else:
                stream = mf.open_capture(target["index"], picker=_picker)
        except mf.MfError as exc:
            raise ToolError("VIDEO_OPEN_FAILED",
                            f"開啟 {target['name']} 失敗：{exc}", 500) from exc
        # stream.formats is the native list enumerated inside open_capture; if
        # it is empty we are already unreachable (pick_format raised ToolError on
        # an empty list, re-raised here after open_capture released the refs). Do
        # NOT call self.formats() as a fallback -- that would re-activate the
        # device, the very close->open #2.1 removed.
        formats = list(getattr(stream, "formats", None) or [])
        if not formats:
            stream.close()  # release the opened pipeline before failing (#2.1)
            raise ToolError("VIDEO_NO_FORMATS", f"{target['name']} 沒有回傳任何媒體格式。", 409)
        chosen = dict(stream.format)
        with self._cond:
            for key in self._cache_keys(target["index"], target.get("link", "")):
                self._format_cache[key] = [dict(t) for t in formats]
            self._last_stop = None
        session = {
            "stream": stream,
            "worker": worker,
            "worker_pid": getattr(stream, "pid", None) if worker else None,
            "device_index": target["index"],
            "device_name": target["name"],
            "device_link": target.get("link", ""),
            "device_formats": formats,
            "format": dict(chosen),
            "stop": threading.Event(),
            "thread": None,
            "killer": None,      # single IMFMediaSource::Shutdown helper (see close())
            "state": "starting",
            "ring": deque(),
            "ring_bytes": 0,
            "latest": None,
            "seq": 0,
            "frames": 0,
            "bytes": 0,
            "stamps": deque(maxlen=120),
            "opened_mono": time.monotonic(),
            "last_mono": None,
            "opened_utc_ms": now_ms(),
            "first_frame_utc_ms": None,
            "last_frame_utc_ms": None,
            "last_error": "",
        }
        with self._cond:
            if self._session:  # lost the race against a parallel open()
                stream.close()
                raise ToolError("VIDEO_BUSY", "另一個開啟動作已取得擷取裝置。", 409)
            self._session = session
            session["thread"] = threading.Thread(
                target=self._grab_loop, args=(session,), daemon=True,
                name=f"video-{target['index']}")
            session["thread"].start()
        return self.status()

    @staticmethod
    def _noop_reopen(session, index, name, fourcc, width, height, fps):
        """True when open(...) with these args would re-pick the exact format
        the session already runs (same device) -> the open is a no-op."""
        if index is not None and index != session["device_index"]:
            return False
        if name and name.lower() not in session["device_name"].lower():
            return False
        try:
            chosen = pick_format(session["device_formats"], fourcc=fourcc,
                                 width=width, height=height, fps=fps)
        except ToolError:
            return False
        return chosen == session["format"]

    @staticmethod
    def _select_device(rows, index, name):
        if not rows:
            raise ToolError("VIDEO_NO_DEVICE", "找不到任何 UVC 擷取裝置。", 404)
        if index is not None:
            for row in rows:
                if row["index"] == index:
                    return row
            raise ToolError("VIDEO_NO_DEVICE",
                            f"裝置索引 {index} 不存在（共 {len(rows)} 個）。", 404)
        if name:
            needle = name.lower()
            hits = [row for row in rows if needle in row["name"].lower()]
            if len(hits) == 1:
                return hits[0]
            if not hits:
                raise ToolError("VIDEO_NO_DEVICE",
                                f"找不到名稱含 {name!r} 的裝置；可用：" +
                                "、".join(r["name"] for r in rows), 404)
            raise ToolError("VIDEO_NO_DEVICE",
                            f"名稱 {name!r} 符合 {len(hits)} 個裝置，請改用 index。", 409)
        if len(rows) > 1:
            raise ToolError("VIDEO_NO_DEVICE",
                            "有多個 UVC 裝置，請指定 index 或 name：" +
                            "、".join(f"{r['index']}={r['name']}" for r in rows), 409)
        return rows[0]

    def close(self, reason=None):
        """reason=None is the operator's own close; anything else (e.g. the
        memdiag alert) is remembered and reported by status() while closed.
        Either way it stays closed: the keeper stops too."""
        with self._cond:
            wanted, self._want = self._want, None
            if wanted or self._session:
                self._last_stop = ({"reason": str(reason), "utc_ms": now_ms()}
                                   if reason else None)
            self._last_error = ""
            self._keeper_wake.set()
        return self._close_session()

    def _close_session(self):
        with self._cond:
            session = self._session
            if session is None:
                return {"state": "closed"}
            session["stop"].set()
            self._last_close_mono = time.monotonic()
            # closing 讓 frame()/stream 在整個關閉期間快速失敗，不再供舊影格
            session["state"] = "closing"
        thread = session["thread"]
        stream = session["stream"]
        note = []
        killer = None
        if session.get("worker") and stream is not None:
            # Child process: end it first. The grab thread is blocked on the
            # pipe and gets EOF at once; no COM call can be in flight here.
            stream.close()
        if thread and thread.is_alive():
            thread.join(JOIN_TIMEOUT_SEC)
            if thread.is_alive() and stream is not None:
                # Still inside ReadSample: typical when the HDMI source
                # disappears and the UVC driver never completes the sample.
                # IMFMediaSource::Shutdown tears the pipeline down so the
                # blocked call returns MF_E_SHUTDOWN and the thread unwinds.
                # Best effort on a helper thread: a fully wedged driver could
                # block Shutdown itself, and close() must stay responsive
                # (daemon shutdown waits on it). ONE helper per session, created
                # under the lock: two concurrent closes must not each spawn a
                # killer, or the loser's un-joined killer would still be inside
                # Shutdown when the reap janitor Releases (2026-12 review).
                with self._cond:
                    if self._session is session and session["killer"] is None:
                        k = threading.Thread(target=_try_source_shutdown,
                                             args=(stream, note), daemon=True,
                                             name="video-shutdown")
                        session["killer"] = k
                        k.start()
                    killer = session["killer"]
                if killer is not None:
                    killer.join(2.0)
                thread.join(JOIN_TIMEOUT_SEC)
        with self._cond:
            if self._session is not session:
                # A concurrent close already reaped this session (or a new one
                # opened while we were joining): never mutate state that no
                # longer belongs to us, and never spawn a second janitor.
                return {"state": "closed"}
            if (thread and thread.is_alive()) or (killer and killer.is_alive()):
                # Neither join nor Shutdown cleared every thread that may still
                # be inside a COM call (grab wedged in ReadSample, or the
                # Shutdown helper wedged in IMFMediaSource::Shutdown). Releasing
                # here would be use-after-release, and either thread could have
                # unwound first, so we cannot hand ownership to one of them.
                # Detach the session so open/close work again and hand teardown
                # to ONE janitor that joins both before releasing (#2.2).
                self._abandoned += 1
                self._session = None
                threading.Thread(target=_reap_video_pipeline,
                                 args=(thread, killer, stream), daemon=True,
                                 name="video-reap").start()
                return {"state": "abandoned",
                        "abandoned_sessions": self._abandoned,
                        "hint": ("UVC 驅動卡死（" + ("; ".join(note) or "Shutdown 未生效")
                                 + "）：已孤離這次擷取工作，daemon 其餘功能正常。"
                                 "請接回訊號源或重插擷取卡後再開啟；若開啟說裝置被佔用，"
                                 "表示核心還沒釋放，稍後重試。")}
            self._session = None
        if stream:
            stream.close()
        return {"state": "closed"}

    # ------------------------------------------------------------------
    def frame(self, wait_ms=0):
        """Return (meta, jpeg_bytes) of the newest frame; waits up to wait_ms
        for the first frame when none arrived yet."""
        wait_ms = max(0, min(int(wait_ms or 0), 15000))
        deadline = time.monotonic() + wait_ms / 1000.0
        with self._cond:
            while True:
                session = self._session
                if session is None and self._want:
                    raise ToolError("VIDEO_DEVICE_LOST",
                                    f"擷取裝置已中斷，自動重連中：{self._last_error}", 409)
                if session is None:
                    raise ToolError("VIDEO_NOT_OPEN", "尚未開啟擷取裝置。", 409)
                if session["state"] == "closing":
                    raise ToolError("VIDEO_CLOSING",
                                    "擷取裝置關閉中（ReadSample 尚未返回），稍後重試。", 409)
                if session["state"] == "lost":
                    raise ToolError("VIDEO_DEVICE_LOST",
                                    f"擷取裝置已中斷：{session['last_error']}", 409)
                if not _serves_jpeg(session):
                    raise ToolError("FRAME_NOT_JPEG",
                                    f"目前格式是 {session['format']['fourcc']}，無法直接輸出 JPEG；"
                                    "請以 fourcc=\"MJPG\" 重新開啟。", 409)
                if session["latest"] is not None:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolError("FRAME_NOT_READY",
                                    f"等待 {wait_ms} ms 仍沒有影格（HDMI 可能無訊號源）。", 409)
                self._cond.wait(min(remaining, 0.25))
            latest = session["latest"]
            return self._frame_meta(session, latest), latest["data"]

    def wait_frame(self, after_seq=0, timeout=1.0):
        """Block until a frame with seq > after_seq arrives (MJPEG live
        streaming). Returns (meta, jpeg), or None on timeout or when the
        session can no longer serve MJPEG frames - the stream endpoint then
        decides between waiting and ending the response."""
        deadline = time.monotonic() + max(0.0, min(float(timeout), 15.0))
        with self._cond:
            while True:
                session = self._session
                if session is None or session["state"] in ("lost", "closing"):
                    return None
                if not _serves_jpeg(session):
                    return None
                latest = session["latest"]
                if latest is not None and latest["seq"] > after_seq:
                    return self._frame_meta(session, latest), latest["data"]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.25))

    @staticmethod
    def _frame_meta(session, latest):
        return {"seq": latest["seq"], "captured_utc_ms": latest["utc_ms"],
                "bytes": len(latest["data"]), "format": dict(session["format"]),
                "device_index": session["device_index"], "device_name": session["device_name"],
                "frames": session["frames"], "measured_fps": VideoManager._measured_fps(session)}

    # ------------------------------------------------------------------
    def _grab_loop(self, session):
        try:
            try:
                if not session.get("worker"):
                    mf.ensure_thread_com()
            except mf.MfError as exc:
                self._mark_lost(session, f"執行緒 COM 初始化失敗：{exc}")
                return
            skip = STARTUP_SKIP_FRAMES
            while not session["stop"].is_set():
                read_at = time.perf_counter()
                try:
                    data = session["stream"].read()
                except (mf.MfError, ToolError) as exc:
                    # The worker relays its own errors as ToolError; letting one
                    # escape would end this thread and leave the session
                    # "starting" (or "running") with no frames for ever.
                    self._mark_lost(session, str(exc))
                    return
                if not data:
                    continue
                if skip > 0:  # pipeline startup artifacts are not worth serving
                    skip -= 1
                    continue
                with self._cond:
                    if session is not self._session:  # closed while we were reading
                        return
                    self._seq += 1
                    session["seq"] = self._seq
                    utc_ms = now_ms()
                    frame = {"seq": session["seq"], "utc_ms": utc_ms, "data": data}
                    session["latest"] = frame
                    session["ring"].append(frame)
                    session["ring_bytes"] += len(data)
                    while session["ring"] and (len(session["ring"]) > self.ring_frames
                                               or session["ring_bytes"] > self.ring_bytes):
                        old = session["ring"].popleft()
                        session["ring_bytes"] -= len(old["data"])
                    session["frames"] += 1
                    session["bytes"] += len(data)
                    session["last_mono"] = time.monotonic()
                    session["stamps"].append(session["last_mono"])
                    if session["first_frame_utc_ms"] is None:
                        session["first_frame_utc_ms"] = utc_ms
                    session["last_frame_utc_ms"] = utc_ms
                    if session["state"] == "starting":
                        session["state"] = "running"
                    self._cond.notify_all()
                probe = self.probe
                if probe is not None and probe.active:
                    probe.on_frame(frame["seq"], (time.perf_counter() - read_at) * 1000, len(data))
        except Exception as exc:  # noqa: BLE001 - a dead grab thread must still say so
            self._mark_lost(session, f"擷取執行緒錯誤：{type(exc).__name__}: {exc}")
        finally:
            # Never release the COM pipeline from here. Teardown belongs to
            # exactly one thread (close() normal path, or the reap janitor for a
            # wedged session): this thread and the shutdown helper can both be
            # inside a COM call, and whichever released last would free objects
            # the other is still using (2026-12 review). The janitor joins this
            # thread before it releases, so the pipeline is torn down once, and
            # only after no thread can touch it.
            if not session.get("worker"):
                mf.uninit_thread_com()

    def _mark_lost(self, session, message):
        with self._cond:
            if session is self._session and not session["stop"].is_set():
                session["state"] = "lost"
                session["last_error"] = message
                self._cond.notify_all()

    # ------------------------------------------------------------------
    @staticmethod
    def _measured_fps(session):
        stamps = session["stamps"]
        if len(stamps) < 2 or time.monotonic() - stamps[-1] > VideoManager.FPS_SILENT_SEC:
            return 0.0
        span = stamps[-1] - stamps[0]
        return round((len(stamps) - 1) / span, 2) if span > 0 else 0.0

    def _session_public(self):
        """Caller must hold self._cond."""
        session = self._session
        return {
            "state": session["state"],
            "device_index": session["device_index"],
            "device_name": session["device_name"],
            "format": dict(session["format"]),
            "frames": session["frames"],
            "bytes": session["bytes"],
            "ring_frames": len(session["ring"]),
            "measured_fps": self._measured_fps(session),
            "opened_utc_ms": session["opened_utc_ms"],
            "first_frame_utc_ms": session["first_frame_utc_ms"],
            "last_frame_utc_ms": session["last_frame_utc_ms"],
            "last_error": session["last_error"],
            "worker_pid": session.get("worker_pid"),
            "encoder": getattr(session["stream"], "stats", None) if session.get("worker") else None,
        }
