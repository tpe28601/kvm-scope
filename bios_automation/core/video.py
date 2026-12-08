"""Video capture manager (M2-1): one UVC device open at a time, MJPEG passthrough.

The daemon grabs frames on a background thread and keeps the newest ones in a
small ring buffer, so snapshot requests never touch the device directly and an
MCP client disconnecting cannot stall the stream. Frames are whole JPEGs when
the chosen format is MJPG (Media Foundation hands the card's JPEG straight
back), which is what both the Web UI and the MCP capture_frame tool serve.

All Media Foundation access goes through core.mf; tests replace that module
with a fake, so every state machine path here is testable without hardware.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from . import mf
from .errors import ToolError
from .storage import now_ms

# Pipeline startup hands over stale/black artifacts; skip them like the probe did.
STARTUP_SKIP_FRAMES = 3
# ReadSample is blocking; after stop is set the grab thread gets this long to
# return before close() gives up (a hung driver would otherwise wedge shutdown).
JOIN_TIMEOUT_SEC = 3.0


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


class VideoManager:
    def __init__(self, ring_frames=60, ring_bytes=32 * 1024 * 1024):
        self._cond = threading.Condition(threading.RLock())
        self._session = None
        self.ring_frames = max(1, int(ring_frames))
        self.ring_bytes = max(1024, int(ring_bytes))

    # ------------------------------------------------------------------
    def status(self):
        with self._cond:
            out = {"available": mf.available(),
                   "state": self._session["state"] if self._session else "closed"}
            if self._session:
                out.update(self._session_public())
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

    def formats(self, index):
        with self._cond:
            if self._session and self._session["device_index"] == index:
                # The device is streaming: return the list captured at open().
                chosen = self._session["format"]["index"]
                return [dict(t, chosen=t["index"] == chosen)
                        for t in self._session["device_formats"]]
        try:
            return [dict(t, chosen=False) for t in mf.list_native_formats(index)]
        except mf.MfError as exc:
            raise ToolError("VIDEO_FORMATS_FAILED",
                            f"讀取裝置 {index} 格式失敗（是否已被其他程式佔用？）：{exc}", 409) from exc

    # ------------------------------------------------------------------
    def open(self, index=None, name=None, fourcc="MJPG", width=0, height=0, fps=0):
        if not mf.available():
            raise ToolError("VIDEO_UNSUPPORTED",
                            f"此電腦無法使用 Media Foundation：{mf.unavailable_reason()}", 503)
        with self._cond:
            if self._session:
                raise ToolError("VIDEO_BUSY",
                                f"{self._session['device_name']} 已在擷取中；請先 close。", 409)
        rows = self.devices()
        target = self._select_device(rows, index, name)
        formats = self.formats(target["index"])
        if not formats:
            raise ToolError("VIDEO_NO_FORMATS", f"{target['name']} 沒有回傳任何媒體格式。", 409)
        chosen = pick_format(formats, fourcc=fourcc, width=width, height=height, fps=fps)
        try:
            stream = mf.open_capture(target["index"], chosen)
        except mf.MfError as exc:
            raise ToolError("VIDEO_OPEN_FAILED",
                            f"開啟 {target['name']} 失敗：{exc}", 500) from exc
        session = {
            "stream": stream,
            "device_index": target["index"],
            "device_name": target["name"],
            "device_link": target.get("link", ""),
            "device_formats": formats,
            "format": dict(chosen),
            "stop": threading.Event(),
            "thread": None,
            "state": "starting",
            "ring": deque(),
            "ring_bytes": 0,
            "latest": None,
            "seq": 0,
            "frames": 0,
            "bytes": 0,
            "stamps": deque(maxlen=120),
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

    def close(self):
        with self._cond:
            session = self._session
            if session is None:
                return {"state": "closed"}
            session["stop"].set()
        thread = session["thread"]
        if thread and thread.is_alive():
            thread.join(JOIN_TIMEOUT_SEC)
        with self._cond:
            if thread and thread.is_alive():
                # Still inside ReadSample: releasing the COM objects now would
                # crash the thread, so leave them to the next close()/daemon exit.
                session["state"] = "closing"
                session["last_error"] = "擷取執行緒仍卡在 ReadSample，稍後再 close 一次。"
                return self._session_public()
            stream = session["stream"]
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
                if session is None:
                    raise ToolError("VIDEO_NOT_OPEN", "尚未開啟擷取裝置。", 409)
                if session["state"] == "closing":
                    raise ToolError("VIDEO_CLOSING",
                                    "擷取裝置關閉中（ReadSample 尚未返回），稍後重試。", 409)
                if session["state"] == "lost":
                    raise ToolError("VIDEO_DEVICE_LOST",
                                    f"擷取裝置已中斷：{session['last_error']}", 409)
                if session["format"]["fourcc"] != "MJPG":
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
            meta = {"seq": latest["seq"], "captured_utc_ms": latest["utc_ms"],
                    "bytes": len(latest["data"]), "format": dict(session["format"]),
                    "device_index": session["device_index"], "device_name": session["device_name"],
                    "frames": session["frames"], "measured_fps": self._measured_fps(session)}
            return meta, latest["data"]

    # ------------------------------------------------------------------
    def _grab_loop(self, session):
        try:
            try:
                mf.ensure_thread_com()
            except mf.MfError as exc:
                self._mark_lost(session, f"執行緒 COM 初始化失敗：{exc}")
                return
            skip = STARTUP_SKIP_FRAMES
            while not session["stop"].is_set():
                try:
                    data = session["stream"].read()
                except mf.MfError as exc:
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
                    session["seq"] += 1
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
                    session["stamps"].append(time.monotonic())
                    if session["first_frame_utc_ms"] is None:
                        session["first_frame_utc_ms"] = utc_ms
                    session["last_frame_utc_ms"] = utc_ms
                    if session["state"] == "starting":
                        session["state"] = "running"
                    self._cond.notify_all()
        finally:
            mf.uninit_thread_com()

    def _mark_lost(self, session, message):
        with self._cond:
            if session is self._session:
                session["state"] = "lost"
                session["last_error"] = message
                self._cond.notify_all()

    # ------------------------------------------------------------------
    @staticmethod
    def _measured_fps(session):
        stamps = session["stamps"]
        if len(stamps) < 2:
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
        }
