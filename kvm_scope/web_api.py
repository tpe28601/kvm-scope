"""HTTP routes over the Core Service.

The Web UI (operator) and the MCP server (AI agent) are both clients of these
routes, so behaviour and permission checks are identical for both. There is
deliberately NO route that grants hardware access from a browser page without
an explicit operator click (POST /api/permission is the local grant path and
is never exposed as an MCP tool).
"""

import base64
import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs

from kvm_scope import __version__ as TOOL_VERSION
from kvm_scope.core.errors import ToolError

EXPORT_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,120}\.(?:txt|json)")
# /api/audit only appends tool/UI provenance events, never arbitrary timeline
# types: the append path is shared with the daemon's own capture events.
AUDIT_TYPE_RE = re.compile(r"(?:mcp|ui|cli)\.[a-z0-9_.]{1,40}")



def old_sut_names(path, query, body):
    """Until 0.9.0, also take what 0.7.0 and older sent: /api/duts and dut_id."""
    if path == "/api/duts" or path.startswith("/api/duts/"):
        path = "/api/suts" + path[len("/api/duts"):]
    if isinstance(query, dict) and "dut_id" in query and "sut_id" not in query:
        query = dict(query)
        query["sut_id"] = query.pop("dut_id")
    if isinstance(body, dict) and "dut_id" in body and "sut_id" not in body:
        body = dict(body)
        body["sut_id"] = body.pop("dut_id")
    return path, query, body

class HttpError(Exception):
    def __init__(self, status, code, message, detail=None):
        super().__init__(message)
        self.status = status
        self.response = {"ok": False, "error": {"code": code, "message": message,
                                                "detail": detail or {}}}


class Download:
    def __init__(self, data, filename, content_type="application/octet-stream", headers=None):
        self.data = data
        self.filename = filename
        self.content_type = content_type
        self.headers = headers or {}


def tool_error(exc: ToolError) -> HttpError:
    return HttpError(exc.http, exc.code, exc.message)


def ok(result, status=200):
    return status, {"ok": True, "result": result}


def body_str(body, field, required=True, default=""):
    value = body.get(field, default)
    if value is None or (isinstance(value, str) and not value.strip() and required):
        raise HttpError(400, "INVALID_REQUEST", f"缺少欄位 {field}。")
    if not isinstance(value, str) or "\0" in value:
        raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是不含 NUL 的字串。")
    return value


def body_opt_str(body, field):
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or "\0" in value:
        raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是字串或 null。")
    return value


def body_bool(body, field, default=False):
    value = body.get(field, default)
    if not isinstance(value, bool):
        raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是布林值。")
    return value


def body_int(body, field, default, minimum, maximum):
    value = body.get(field, default)
    if value is None:
        return default
    if type(value) is not int or not minimum <= value <= maximum:
        raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是 {minimum}..{maximum} 的整數。")
    return value


def body_num(body, field, default, minimum, maximum):
    value = body.get(field, default)
    if value is None:
        return default
    if isinstance(value, bool) or type(value) not in (int, float) or not minimum <= value <= maximum:
        raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是 {minimum}..{maximum} 的數字。")
    return value


def qs_int(query, field, default):
    raw = query.get(field, [None])[0]
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise HttpError(400, "INVALID_REQUEST", f"查詢參數 {field} 必須是整數。")


def parse_region(value):
    """[x, y, w, h] in frame pixels, or None for the whole screen."""
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 4
            and all(type(n) is int and 0 <= n <= 10000 for n in value) and min(value[2:]) >= 4):
        raise HttpError(400, "INVALID_REQUEST", "region 必須是 [x, y, 寬, 高]，寬高至少 4 像素。")
    return value


def parse_rects(text):
    """"x,y,w,h;x,y,w,h" in frame pixels -> list of 4-tuples (at most 16)."""
    if not text:
        return []
    if not re.fullmatch(r"\d{1,5}(,\d{1,5}){3}(;\d{1,5}(,\d{1,5}){3}){0,15}", text):
        raise HttpError(400, "INVALID_REQUEST", "ignore 必須是 x,y,w,h，多塊用分號隔開（最多 16 塊）。")
    return [tuple(int(n) for n in rect.split(",")) for rect in text.split(";")]


class Api:
    def __init__(self, service, manifest, server):
        self.service = service
        self.manifest = manifest
        self.server = server
        self.started = time.monotonic()

    # ------------------------------------------------------------------
    MJPEG_MAX_SECONDS = 8 * 3600  # one live view per working day; the UI reattaches after
    MJPEG_MIN_FPS = 1
    MJPEG_MAX_FPS = 120           # nothing upstream is faster; a typo must not mean "no pacing"
    # A 60.00 fps capture is really 16.66.. ms apart, so "arrived 33.32 ms after the
    # last send" is the frame for the 30 fps slot, not one to drop. Without slack a
    # target that divides the source rate loses every other slot (30 -> 23 fps).
    MJPEG_PACING_SLACK = 0.005

    def serve_mjpeg(self, handler):
        """GET /api/video/stream (handled before routing): live view over the
        browser-native multipart/x-mixed-replace. MJPG passthrough frames are
        whole JPEGs, so each part is the ring-buffer frame itself - no
        transcoding, no per-second refresh gap. Writes to the socket until the
        viewer disconnects, the capture ends or the session can no longer
        serve MJPEG. Read-only like /api/video/frame (no X-Toolbox-Request:
        plain <img> tags cannot send custom headers).

        ?fps=N paces the stream: a frame that arrives before the next slot is
        dropped, and the next wait only ever returns a newer one, so the sender
        cannot be the place where stale pictures pile up. Every part carries
        X-Frame-Seq and X-Captured-Utc-Ms: the page shows the delay as a number
        instead of the operator guessing whether the picture is behind."""
        if handler.command != "GET":
            raise HttpError(405, "METHOD_NOT_ALLOWED", "Video stream only supports GET。")
        fps = qs_int(parse_qs(handler.path.partition("?")[2], keep_blank_values=True), "fps", None)
        if fps is not None and not self.MJPEG_MIN_FPS <= fps <= self.MJPEG_MAX_FPS:
            raise HttpError(400, "INVALID_REQUEST",
                            f"fps 必須是 {self.MJPEG_MIN_FPS}~{self.MJPEG_MAX_FPS} 的整數（留空代表不節流）。")
        st = self.service.video_status()
        if st["state"] not in ("running", "starting"):
            raise HttpError(409, "VIDEO_NOT_RUNNING",
                            f"裝置目前沒有在擷取（{st['state']}），請先以 MJPG 格式開啟裝置。")
        fmt = st.get("format") or {}
        fourcc = fmt.get("fourcc")
        if fourcc and fourcc != "MJPG" and not fmt.get("jpeg"):  # V3 NV12 is encoded to JPEG
            # wait_frame serves nothing for raw formats and would spin the
            # loop until the max duration: reject at the door instead.
            raise HttpError(409, "FRAME_NOT_JPEG",
                            f"目前格式是 {fourcc}，無法輸出 MJPEG 串流；請以 MJPG 重新開啟裝置。")
        handler.send_response(200)
        handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=vbframe")
        handler.send_header("Cache-Control", "no-store, no-transform")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        try:
            # A live view is the one place where waiting to coalesce is the bug.
            handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        last_seq = 0
        interval = 1.0 / fps if fps is not None else 0.0
        sent_at = 0.0
        deadline = time.monotonic() + self.MJPEG_MAX_SECONDS
        self.service.stutter.on_stream(True)
        try:
            while time.monotonic() < deadline:
                out = self.service.video_wait_frame(after_seq=last_seq, timeout=2.0)
                if out is None:
                    st = self.service.video_status()
                    if (st["state"] in ("closed", "lost", "closing")
                            and not st.get("auto_reconnect")):
                        break  # capture ended: close so <img> can show the failure state
                    continue   # starting / reopening / no signal: keep waiting
                meta, jpeg = out
                last_seq = meta["seq"]
                now = time.monotonic()
                if interval and now - sent_at < interval - self.MJPEG_PACING_SLACK:
                    continue   # dropped on purpose: the next wait gives a newer frame
                sent_at = now
                # One write per frame: the 2-byte trailer as its own segment would
                # sit behind Nagle waiting for the image's ACK, and a slow frame is
                # exactly what this endpoint must not produce.
                probe = self.service.stutter
                write_at = time.perf_counter()
                handler.wfile.write(b"--vbframe\r\nContent-Type: image/jpeg\r\n"
                                    b"X-Frame-Seq: " + str(meta["seq"]).encode() + b"\r\n"
                                    b"X-Captured-Utc-Ms: " + str(meta["captured_utc_ms"]).encode() + b"\r\n"
                                    b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n"
                                    + jpeg + b"\r\n")
                if probe.active:
                    probe.on_send(meta["seq"], (time.perf_counter() - write_at) * 1000)
        except (ConnectionError, OSError, TimeoutError):
            pass  # the viewer closed the tab: normal end of a live stream
        finally:
            self.service.stutter.on_stream(False)

    # ------------------------------------------------------------------
    def route(self, method, path, query, body):
        path, query, body = old_sut_names(path, query, body)
        try:
            return self.dispatch(method, path, query, body)
        except ToolError as exc:
            raise tool_error(exc) from exc

    def upload(self, path, stream, size):
        try:
            if path == "/api/ocr/upload":
                return ok(self.service.ocr_setup.receive(stream, size), 202)
            return ok(self.service.usb_driver.install(stream, size))
        except ToolError as exc:
            raise tool_error(exc) from exc

    # ------------------------------------------------------------------
    def dispatch(self, method, path, query, body):
        if method == "GET" and path == "/api/health":
            return 200, {"ok": True, "id": self.manifest["id"], "version": self.manifest["version"],
                         "pid": os.getpid(), "port": self.server.server_port,
                         "uptimeSec": int(time.monotonic() - self.started)}
        if method == "GET" and path == "/api/info":
            return 200, {"ok": True, **self.manifest, "dataDir": str(self.service.storage.root)}
        if method == "POST" and path == "/api/diag/stutter/start":
            return ok(self.service.stutter.start(body_int(body, "seconds", 60, 10, 120)))
        if method == "GET" and path == "/api/diag/stutter":
            return ok(self.service.stutter.status())
        if method == "POST" and path == "/api/diag/stutter/page":
            return ok(self.service.stutter.browser(body))
        if method == "GET" and path == "/api/diag/stutter/report":
            report = self.service.stutter.report_path()
            return ok(json.loads(report.read_text(encoding="utf-8")))
        if method == "GET" and path == "/api/diag/memory":
            # Read-only during an anomaly (recovery path); guard never blocks it.
            return ok(self.service.memdiag.snapshot())
        if method == "POST" and path == "/api/shutdown":
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return ok({"state": "stopping"})

        if method == "GET" and path == "/api/ports":
            return ok(self.service.list_ports())
        if method == "GET" and path == "/api/state":
            return ok({"service": self.service.service_status(),
                       "captures": self.service.active_captures(),
                       "tasks": self.service.list_tasks()})

        # ----- SUT registry -----
        if method == "GET" and path == "/api/suts":
            return ok(self.service.list_suts())
        match = re.fullmatch(r"/api/suts/([A-Za-z0-9][A-Za-z0-9._-]{0,63})", path)
        if match and method == "GET":
            return ok(self.service.get_sut(match[1]))
        if method == "POST" and path == "/api/suts":
            ports = body.get("ports")
            if not isinstance(ports, dict):
                raise HttpError(400, "INVALID_REQUEST", "ports 必須是物件。")
            # permission is deliberately not accepted here: granting goes only
            # through POST /api/permission (the single local operator path).
            meta = self.service.register_sut(
                body_str(body, "sut_id"), body_opt_str(body, "name") or "",
                body_str(body, "topology"), ports,
                "readonly", body_opt_str(body, "note") or "")
            return ok(meta, 201)
        match = re.fullmatch(r"/api/suts/([A-Za-z0-9][A-Za-z0-9._-]{0,63})/guard", path)
        if match:
            self.service.suts.get(match[1], live=False)  # 404 for an unknown SUT
            if method == "GET":
                return ok(self.service.guard.status(match[1]))
            if method == "POST":
                return ok(self.service.guard.release(match[1]))
        match = re.fullmatch(r"/api/suts/([A-Za-z0-9][A-Za-z0-9._-]{0,63})/(update|remove|wake)", path)
        if match and method == "POST":
            sut_id = match[1]
            if match[2] == "remove":
                return ok(self.service.remove_sut(sut_id))
            if match[2] == "wake":
                return ok(self.service.wake_sut(sut_id))
            changes = {k: body[k] for k in ("name", "note", "mac", "topology", "ports", "bios_guard")
                       if k in body}
            for text_field in ("name", "note", "mac"):
                if text_field in changes:
                    changes[text_field] = body_str(body, text_field, required=False)
            if "topology" in changes:
                changes["topology"] = body_str(body, "topology")
            if "ports" in changes and not isinstance(changes["ports"], dict):
                raise HttpError(400, "INVALID_REQUEST", "ports 必須是物件。")
            return ok(self.service.update_sut(sut_id, **changes))

        # ----- permission grant (local operator only, never via MCP) -----
        if method == "POST" and path == "/api/permission":
            return ok(self.service.set_permission(body_str(body, "sut_id"),
                                                  body_str(body, "level")))

        # ----- capture -----
        if method == "GET" and path == "/api/captures":
            return ok(self.service.active_captures())
        if method == "POST" and path == "/api/captures/start":
            kind = body.get("kind", "log")
            if kind not in ("log", "console"):
                raise HttpError(400, "INVALID_REQUEST", "kind 必須是 log 或 console。")
            options = body.get("options") or {}
            if not isinstance(options, dict):
                raise HttpError(400, "INVALID_REQUEST", "options 必須是物件。")
            return ok(self.service.start_capture(body_str(body, "sut_id"), kind,
                                                 body.get("name", ""), options), 201)
        if method == "POST" and path == "/api/captures/stop":
            return ok(self.service.stop_capture(body_str(body, "session_id")))
        match = re.fullmatch(r"/api/captures/([A-Za-z0-9][A-Za-z0-9._-]{7,63})", path)
        if match and method == "GET":
            return ok(self.service.capture_status(match[1]))
        if method == "GET" and path == "/api/sessions":
            sut_id = query.get("sut_id", [None])[0]
            return ok(self.service.list_sessions(sut_id))

        # ----- console -----
        if method == "GET" and path == "/api/console/target":
            return ok(self.service.console_target(qs_sut(query)))
        if method == "POST" and path == "/api/console/send":
            return ok(self.service.console_send(
                body_str(body, "sut_id"), text=body_opt_str(body, "text"),
                data=body_opt_str(body, "data"), newline=body_bool(body, "newline")))

        # ----- Web KVM / HID (K1; console_hid permission enforced in KvmManager) -----
        if method == "GET" and path == "/api/kvm/status":
            return ok(self.service.kvm.status())
        if method == "POST" and path == "/api/kvm/start":
            sut_id = body_str(body, "sut_id")
            started = self.service.kvm.start(sut_id)
            self.service.guard.release(sut_id)  # a person has taken over and looked
            return ok(started)
        if method == "POST" and path == "/api/kvm/stop":
            return ok(self.service.kvm.stop(body_str(body, "reason", required=False,
                                                      default="operator") or "operator"))
        if method == "POST" and path == "/api/kvm/awake":
            if body.get("on") is not True:
                return ok(self.service.kvm.keep_awake(None))
            return ok(self.service.kvm.keep_awake(body_str(body, "sut_id"),
                                                  body_int(body, "every_sec", 60, 10, 600),
                                                  body_int(body, "hours", 2, 1, 24)))
        if method == "POST" and path == "/api/kvm/input":
            events = body.get("events")
            if self.service.stutter.active and isinstance(events, list):
                self.service.stutter.on_input(sum(isinstance(ev, dict) and ev.get("t") in ("mr", "mm") for ev in events))
            return ok(self.service.kvm.input(events))
        if method == "POST" and path == "/api/kvm/release":
            return ok(self.service.kvm.release_all(body_str(body, "reason", required=False,
                                                            default="page") or "page"))
        if method == "GET" and path == "/api/kvm/receipts":
            return ok(self.service.kvm.receipts(qs_int(query, "after", 0), qs_int(query, "limit", 200)))
        if method == "GET" and path == "/api/kvm/combos":
            return ok({"combos": self.service.combos.list()})
        if method == "POST" and path == "/api/kvm/combos":
            return ok({"combos": self.service.combos.save(body.get("combos"))})
        if method == "POST" and path == "/api/hid/key":
            self.service.ai_input(body_str(body, "sut_id"), [body_str(body, "keys")])
            return ok(self.service.kvm.key(body_str(body, "sut_id"), body_str(body, "keys"),
                                           repeat=body_int(body, "repeat", 1, 1, 50),
                                           interval_ms=body_int(body, "interval_ms", 100, 0, 5000),
                                           hold_ms=body_int(body, "hold_ms", 60, 0, 10000)))
        if method == "POST" and path == "/api/hid/boot_key":
            return ok(self.service.boot_key(body_str(body, "sut_id"), body_str(body, "key"),
                                            timeout_sec=body_int(body, "timeout_sec", 120, 10, 300)))
        if method == "POST" and path == "/api/hid/type":
            self.service.ai_input(body_str(body, "sut_id"))
            return ok(self.service.kvm.type_text(body_str(body, "sut_id"), body_str(body, "text"),
                                                 interval_ms=body_int(body, "interval_ms", 0, 0, 1000),
                                                 speed=body_opt_str(body, "speed") or "safe"))
        if method == "POST" and path == "/api/hid/actions":
            acts = body.get("actions")
            self.service.ai_input(body_str(body, "sut_id"), [
                a["keys"] for a in (acts if isinstance(acts, list) else [])
                if isinstance(a, dict) and a.get("type") == "key" and isinstance(a.get("keys"), str)])
            return ok(self.service.kvm.actions(body_str(body, "sut_id"), body.get("actions")))
        if method == "POST" and path == "/api/hid/click_at":
            return ok(self.service.click_at(body_str(body, "sut_id"), body_int(body, "x", 0, 0, 7680),
                                            body_int(body, "y", 0, 0, 4320),
                                            button=body_opt_str(body, "button") or "left",
                                            action=body_opt_str(body, "action") or "click",
                                            tolerance=body_int(body, "tolerance", 4, 1, 40)))
        if method == "POST" and path == "/api/hid/mouse":
            self.service.ai_input(body_str(body, "sut_id"))
            x = body.get("x")
            y = body.get("y")
            return ok(self.service.kvm.mouse(
                body_str(body, "sut_id"),
                x=body_int(body, "x", 0, 0, 4095) if x is not None else None,
                y=body_int(body, "y", 0, 0, 4095) if y is not None else None,
                button=body_opt_str(body, "button"),
                action=body_opt_str(body, "action"),
                wheel=body_int(body, "wheel", 0, -127, 127),
                dx=body_int(body, "dx", 0, -2048, 2048) if body.get("dx") is not None else None,
                dy=body_int(body, "dy", 0, -2048, 2048) if body.get("dy") is not None else None,
                rel=bool(body.get("rel"))))
        # HID backend config (K2): local-only write to hid.json, live after restart.
        if method == "POST" and path == "/api/hid/recover":
            return ok(self.service.kvm.recover(body_str(body, "action")))
        if method == "GET" and path == "/api/hid/config":
            return ok(self.service.hid_config_get())
        if method == "POST" and path == "/api/hid/config":
            return ok(self.service.hid_config_save(
                backend=body_str(body, "backend"),
                port=body_opt_str(body, "port"),
                baud=body_int(body, "baud", 0, 0, 2_000_000) or None))

        # ----- video (UVC capture; observation only, like log capture) -----
        if method == "GET" and path == "/api/video/status":
            return ok(self.service.video_status())
        if method == "GET" and path == "/api/video/devices":
            return ok(self.service.video_devices())
        if method == "GET" and path == "/api/video/formats":
            return ok(self.service.video_formats(qs_int(query, "index", 0),
                                                 refresh=qs_int(query, "refresh", 0) != 0))
        if method == "POST" and path == "/api/video/open":
            fourcc = (body_str(body, "fourcc", required=False, default="MJPG") or "MJPG").upper()
            if not re.fullmatch(r"[A-Z0-9]{4}", fourcc):
                raise HttpError(400, "INVALID_REQUEST", "fourcc 必須是 4 個字母數字，例如 MJPG。")
            return ok(self.service.video_open(
                index=body_int(body, "index", None, 0, 15),
                name=body_opt_str(body, "name"),
                fourcc=fourcc,
                width=body_int(body, "width", 0, 0, 4096),
                height=body_int(body, "height", 0, 0, 2304),
                fps=body_num(body, "fps", 0, 0, 240),
                quality=body_int(body, "quality", 0, 0, 100)), 201)
        if method == "GET" and path == "/api/diag/video_encoder":
            return ok(self.service.video_encoder_test(qs_int(query, "width", 1920),
                                                      qs_int(query, "height", 1080),
                                                      qs_int(query, "quality", 0)))
        if method == "POST" and path == "/api/video/close":
            return ok(self.service.video_close())
        if method == "POST" and path == "/api/video/audio":
            return ok(self.service.video_audio(body.get("on") is True))
        if method == "POST" and path == "/api/video/record/start":
            return ok(self.service.recorder.start())
        if method == "POST" and path == "/api/video/record/stop":
            return ok(self.service.recorder.stop())
        if method == "POST" and path == "/api/video/record/recent":
            return ok(self.service.recorder.save_recent(body_int(body, "seconds", 30, 1, 30)))
        if method == "POST" and path == "/api/video/record/folder":
            return ok(self.service.recorder.open_folder())
        if method == "POST" and path == "/api/screen/read":
            since = body.get("since")
            return ok(self.service.read_screen(body_int(body, "settle_ms", 500, 0, 5000),
                                               body_int(body, "timeout_ms", 4000, 0, 15000),
                                               since=body_int(body, "since", 0, 0, 2 ** 53) if since is not None else None,
                                               full=body.get("full") is True))
        if method == "GET" and path == "/api/screen/last":
            return ok(self.service.last_screen)
        # ----- test cases (the page only; on purpose not offered as MCP tools) -----
        if method == "GET" and path == "/api/cases":
            return ok({"cases": self.service.cases.list(), "folder": str(self.service.cases.dir),
                       "auto": self.service.page_cases.status(), "model": self.service.case_model.get()})
        if method == "POST" and path == "/api/cases/model":
            return ok(self.service.case_model.set(body))
        if method == "POST" and path == "/api/cases/model/test":
            cfg = body if body else None
            return ok(self.service.probe_case_model(cfg))
        if method == "POST" and path == "/api/cases/auto":
            # The operator's switch, like /api/permission: no MCP tool reaches it.
            self.service.page_cases.set(body_bool(body, "on"))
            return ok(self.service.page_cases.status())
        if method == "POST" and path == "/api/cases/save":
            return ok(self.service.save_case(body_int(body, "seq", -1, 0, 2 ** 53), body_opt_str(body, "case_id"),
                                             body_opt_str(body, "name") or "", body_opt_str(body, "sut_id") or ""), 201)
        if method == "POST" and path == "/api/cases/replay":
            return ok(self.service.replay_cases(body_str(body, "mode"), split=body_opt_str(body, "split")), 202)
        if method == "GET" and path == "/api/cases/replay":
            return ok(self.service.replay_status())
        if method == "GET" and path == "/api/cases/runs":
            return ok(self.service.cases.runs())
        if method == "GET" and path == "/api/cases/compare":
            return ok(self.service.compare_runs(query.get("old", [""])[0], query.get("new", [""])[0]))
        match = re.fullmatch(r"/api/cases/runs/([0-9A-Za-z-]{1,40})(/delete)?", path)
        if match and method == ("POST" if match[2] else "GET"):
            return ok(self.service.cases.delete_run(match[1]) if match[2] else self.service.cases.run(match[1]))
        match = re.fullmatch(r"/api/cases/([0-9A-Za-z-]{1,40})(?:/(update|delete|frame/(\d{1,2})))?", path)
        if match and match[3] and method == "GET":
            return 200, Download(self.service.cases.frame(match[1], int(match[3])), f"frame-{match[3]}.jpg",
                                 content_type="image/jpeg")
        if match and not match[2] and method == "GET":
            return ok(self.service.cases.get(match[1]))
        if match and match[2] == "update" and method == "POST":
            whole_page = body_bool(body, "whole_page") if "whole_page" in body else None
            revision = (body_int(body, "revision", None, 1, 2 ** 31)
                        if "revision" in body and body["revision"] is not None else None)
            split = body_opt_str(body, "split") if "split" in body else None
            return ok(self.service.cases.update(match[1], body_opt_str(body, "name"), body.get("answers"),
                                                whole_page=whole_page, revision=revision, split=split))
        if match and match[2] == "delete" and method == "POST":
            return ok(self.service.cases.delete(match[1]))
        if method == "POST" and path.startswith("/api/bios/") and path[10:] in self.service.BIOS_ACTIONS:
            for field in ("page", "option", "value"):
                if len(body_opt_str(body, field) or "") > 120:
                    raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 太長。")
            return ok(self.service.bios_action(body_str(body, "sut_id"), path[10:],
                                               page=body_opt_str(body, "page"),
                                               option=body_opt_str(body, "option"),
                                               value=body_opt_str(body, "value")))
        if method == "POST" and path == "/api/video/text":
            return ok(self.service.video_text(parse_region(body.get("region"))))
        # ----- optional parts (the settings page; on purpose not offered as MCP tools) -----
        if method == "GET" and path == "/api/ocr/status":
            return ok(dict(self.service.ocr_setup.status(), accel=self.service.ocr.accel_status()))
        if method == "POST" and path == "/api/ocr/accel":
            return ok(self.service.ocr.set_accel(str((body or {}).get("mode", ""))))
        if method == "POST" and path == "/api/ocr/install":
            return ok(self.service.ocr_setup.start_online(), 202)
        if method == "POST" and path == "/api/ocr/cancel":
            return ok(self.service.ocr_setup.cancel())
        if method == "POST" and path == "/api/ocr/remove":
            return ok(self.service.ocr_setup.remove(legacy_only=body_bool(body, "legacy_only")))
        if method == "GET" and path == "/api/usb_driver/status":
            return ok(self.service.usb_driver.status())
        if method == "POST" and path == "/api/video/wait_text":
            return ok(self.service.video_wait_text(
                body_str(body, "text"), gone=body.get("gone") is True,
                region=parse_region(body.get("region")),
                timeout_ms=body_int(body, "timeout_ms", 10_000, 0, 25_000)))
        if method == "GET" and path == "/api/video/frame":
            # since=N (0 = only remember this one): compare with a frame the client already has.
            since = qs_int(query, "since", None)
            diff = None
            if since is None:
                meta, jpeg = self.service.video_frame(qs_int(query, "wait_ms", 0))
            else:
                meta, jpeg, diff = self.service.video_frame_since(
                    since, parse_rects(query.get("ignore", [""])[0]), qs_int(query, "wait_ms", 0))
                if not diff["changed"]:
                    return ok({"changed": False, "since": since, **meta})
            fmt = meta["format"]
            # X-Frame-* carries frame provenance so binary clients (MCP base64,
            # the UI) need no second request to know which frame this is.
            return 200, Download(jpeg, f"frame-{meta['seq']}.jpg", content_type="image/jpeg",
                                 headers={"X-Frame-Seq": str(meta["seq"]),
                                          "X-Frame-Captured-Utc-Ms": str(meta["captured_utc_ms"]),
                                          "X-Frame-Measured-Fps": str(meta["measured_fps"]),
                                          "X-Frame-Format": f"{fmt['fourcc']} {fmt['width']}x{fmt['height']}@{fmt['fps']}",
                                          **({"X-Frame-Diff": json.dumps(diff)} if diff else {})})

        # ----- operational memory (plan §12: data only, no permission surface) -----
        if method == "GET" and path == "/api/memory/status":
            return ok(self.service.memory_status())
        if method == "GET" and path == "/api/knowledge":
            return ok(self.service.knowledge.search(query.get("q", [""])[0], query.get("env", [""])[0]))
        if method == "GET" and path == "/api/knowledge/page":
            return ok(self.service.knowledge.read(query.get("id", [""])[0]))
        if method == "GET" and path == "/api/memory/brief":
            return ok(self.service.memory_brief(
                project_id=query.get("project_id", [None])[0] or None))
        if method == "GET" and path == "/api/memory/projects/current":
            return ok(self.service.project_current())
        if method == "GET" and path == "/api/memory/projects":
            return ok(self.service.projects_list())
        if method == "POST" and path == "/api/memory/projects":
            if "platforms" in body and not isinstance(body["platforms"], list):
                raise HttpError(400, "INVALID_REQUEST", "欄位 platforms 必須是陣列。")
            return ok(self.service.project_create(
                project_id=body_opt_str(body, "project_id"),
                name=body_str(body, "name"), platforms=body.get("platforms"),
                note=body.get("note", "")), 201)
        if method == "POST" and path == "/api/memory/projects/update":
            for field in ("name", "platforms", "note"):
                if field not in body:
                    continue
                if field == "platforms" and not isinstance(body[field], list):
                    raise HttpError(400, "INVALID_REQUEST", "欄位 platforms 必須是陣列。")
                if field != "platforms" and not isinstance(body[field], str):
                    raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是字串。")
            return ok(self.service.project_update(
                body_str(body, "project_id"),
                **{k: body[k] for k in ("name", "platforms", "note") if k in body}))
        if method == "POST" and path == "/api/memory/projects/use":
            # Local operator action only; never exposed over MCP (§12.10).
            return ok(self.service.project_use(body_str(body, "project_id")))
        if method == "GET" and path == "/api/memory/export":
            # Download the .bamem.zip directly (manifest.json inside the package).
            blob, manifest = self.service.memory_export(
                project_id=query.get("project_id", [None])[0] or None,
                verified_only=qs_int(query, "verified_only", 0) != 0,
                procedures_only=qs_int(query, "procedures_only", 0) != 0,
                include_session=qs_int(query, "include_session", 0) != 0,
                include_evidence_files=qs_int(query, "include_evidence_files", 1) != 0,
                tool_version=TOOL_VERSION)
            name = "{}-{}.bamem.zip".format(
                manifest["project"]["id"],
                time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
            return 200, Download(blob, name, content_type="application/zip")
        if method == "POST" and path == "/api/memory/import":
            blob_b64 = body.get("package_base64")
            if not isinstance(blob_b64, str) or not blob_b64:
                raise HttpError(400, "INVALID_REQUEST", "需要欄位 package_base64（zip 封包）。")
            try:
                blob = base64.b64decode(blob_b64, validate=True)
            except ValueError:
                raise HttpError(400, "INVALID_REQUEST", "package_base64 不是合法的 base64。")
            return ok(self.service.memory_import(
                blob, on_conflict=body.get("on_conflict", "keep-both"),
                dry_run=bool(body.get("dry_run")),
                target_project=body_opt_str(body, "target_project")))
        if method == "GET" and path == "/api/memory/session":
            return ok(self.service.session_get(
                sut_id=query.get("sut_id", [None])[0] or None,
                task_id=query.get("task_id", [None])[0] or None,
                project_id=query.get("project_id", [None])[0] or None))
        if method == "POST" and path == "/api/memory/session":
            # Same shape rules as the MCP schema (single contract across entrances).
            for field in ("progress", "next"):
                if field in body and not isinstance(body[field], list):
                    raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是陣列。")
            if "current" in body and not isinstance(body["current"], dict):
                raise HttpError(400, "INVALID_REQUEST", "欄位 current 必須是物件。")
            last_verified = body.get("last_verified")
            if last_verified is not None and not isinstance(last_verified, (str, dict)):
                raise HttpError(400, "INVALID_REQUEST", "欄位 last_verified 必須是字串或物件。")
            return ok(self.service.session_update(
                body_str(body, "sut_id"), task_id=body_opt_str(body, "task_id"),
                goal=body_opt_str(body, "goal"), status=body_opt_str(body, "status"),
                progress=body.get("progress"), current=body.get("current"),
                next_step=body.get("next"), last_verified=last_verified,
                project_id=body_opt_str(body, "project_id")))
        if method == "GET" and path == "/api/memory/search":
            kinds_raw = query.get("kinds", [""])[0]
            # query 允許留空＝瀏覽模式（依時間倒序回最近 N 筆）
            q_raw = query.get("query", [""])[0]
            if len(q_raw) > 200:  # same cap as the MCP schema
                raise HttpError(400, "INVALID_REQUEST", "query 長度上限 200 字元。")
            return ok(self.service.memory_search(
                query=q_raw,
                kinds=[k for k in kinds_raw.split(",") if k] or None,
                platform=query.get("platform", [None])[0] or None,
                bios_version=query.get("bios_version", [None])[0] or None,
                verified_only=qs_int(query, "verified_only", 1) != 0,
                limit=qs_int(query, "limit", 20),
                project_id=query.get("project_id", [None])[0] or None,
                cross_projects=qs_int(query, "cross_projects", 0) != 0))
        if method == "GET" and path == "/api/memory/entry":
            return ok(self.service.memory_get(
                qs_str(query, "id"), project_id=query.get("project_id", [None])[0] or None))
        if method == "GET" and path == "/api/memory/device":
            return ok(self.service.device_profile(
                sut_id=query.get("sut_id", [None])[0] or None,
                device_key=query.get("device_key", [None])[0] or None,
                project_id=query.get("project_id", [None])[0] or None))
        if method == "GET" and path == "/api/memory/ui_map":
            return ok(self.service.ui_map(
                platform=query.get("platform", [None])[0] or None,
                bios_version=query.get("bios_version", [None])[0] or None,
                depth=qs_int(query, "depth", 3),
                project_id=query.get("project_id", [None])[0] or None))
        if method == "POST" and path == "/api/memory/observation":
            for field in ("payload", "applies_when"):
                if field in body and not isinstance(body[field], dict):
                    raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是物件。")
            evidence = body.get("evidence")
            if evidence is not None and not isinstance(evidence, list):
                raise HttpError(400, "INVALID_REQUEST", "欄位 evidence 必須是陣列。")
            return ok(self.service.observation_save(
                kind=body_str(body, "kind"), summary=body_str(body, "summary"),
                payload=body.get("payload"), applies_when=body.get("applies_when"),
                evidence=evidence, sut_id=body_opt_str(body, "sut_id"),
                platform=body_opt_str(body, "platform"),
                bios_version=body_opt_str(body, "bios_version"),
                verified=body.get("verified", "candidate"),
                project_id=body_opt_str(body, "project_id")), 201)
        if method == "POST" and path == "/api/memory/procedure":
            for field in ("steps", "preconditions", "evidence"):
                if field in body and not isinstance(body[field], list):
                    raise HttpError(400, "INVALID_REQUEST", f"欄位 {field} 必須是陣列。")
            if "applies_when" in body and not isinstance(body["applies_when"], dict):
                raise HttpError(400, "INVALID_REQUEST", "欄位 applies_when 必須是物件。")
            return ok(self.service.procedure_save(
                name=body_str(body, "name"), steps=body.get("steps") or [],
                applies_when=body.get("applies_when"), preconditions=body.get("preconditions"),
                evidence=body.get("evidence"),
                validation_method=body.get("validation_method", "retried"),
                supersedes=body_opt_str(body, "supersedes"),
                project_id=body_opt_str(body, "project_id")), 201)
        if method == "GET" and path == "/api/memory/procedures":
            return ok(self.service.procedures_list(
                platform=query.get("platform", [None])[0] or None,
                status=query.get("status", [None])[0] or None,
                verified_only=qs_int(query, "verified_only", 1) != 0,
                project_id=query.get("project_id", [None])[0] or None))
        if method == "POST" and path == "/api/memory/invalidate":
            return ok(self.service.memory_invalidate(
                body_str(body, "id"), body_str(body, "reason"),
                project_id=body_opt_str(body, "project_id")))

        # ----- analysis -----
        if method == "GET" and path == "/api/log/tail":
            sid = qs_str(query, "session_id")
            return ok(self.service.tail(sid, qs_int(query, "max_bytes", 4096),
                                        qs_int(query, "cursor", 0)))
        if method == "GET" and path == "/api/log/search":
            sid = qs_str(query, "session_id")
            return ok(self.service.search(
                sid, qs_str(query, "pattern"),
                ignore_case=qs_int(query, "ignore_case", 1) != 0,
                max_matches=qs_int(query, "max_matches", 50),
                from_cursor=qs_int(query, "from_cursor", 0)))
        if method == "GET" and path == "/api/log/range":
            sid = qs_str(query, "session_id")
            return ok(self.service.read_range(
                sid, start=qs_int(query, "start", 0),
                length=None if query.get("length", [""])[0] == "" else qs_int(query, "length", 0),
                start_ms=None if query.get("start_ms", [""])[0] == "" else qs_int(query, "start_ms", 0),
                end_ms=None if query.get("end_ms", [""])[0] == "" else qs_int(query, "end_ms", 0)))
        if method == "GET" and path == "/api/log/stats":
            return ok(self.service.stats(qs_str(query, "session_id")))
        if method == "GET" and path == "/api/log/compare":
            return ok(self.service.compare(
                qs_str(query, "session_a"), qs_str(query, "session_b"),
                max_lines=qs_int(query, "max_lines", 2000)))
        if method == "GET" and path == "/api/log/verify":
            return ok(self.service.verify(qs_str(query, "session_id")))
        if method == "POST" and path == "/api/log/export":
            return ok(self.service.export(body_str(body, "session_id"),
                                          body.get("fmt", "txt"), body.get("out_name")))
        if method == "GET" and path == "/api/exports":
            return ok(self.service.exports())
        match = re.fullmatch(r"/api/exports/([A-Za-z0-9._-]{1,120}\.(?:txt|json))", path)
        if match and method == "GET":
            return self.download_export(match[1])

        # ----- async tasks -----
        if method == "POST" and path == "/api/wait":
            task = self.service.wait_for(
                body_str(body, "session_id"), body_str(body, "pattern"),
                body_int(body, "timeout_ms", 30000, 500, 300000),
                body_int(body, "from_cursor", 0, 0, 2 ** 62))
            return ok(task, 202)
        if method == "GET" and path == "/api/tasks":
            return ok(self.service.list_tasks())
        match = re.fullmatch(r"/api/tasks/([0-9a-f]{32})(/cancel)?", path)
        if match and method == ("POST" if match[2] else "GET"):
            if match[2]:
                return ok(self.service.cancel_task(match[1]))
            return ok(self.service.get_task(match[1]))

        # ----- event timeline -----
        if method == "GET" and path == "/api/events":
            after = max(0, qs_int(query, "after_index", 0))
            limit = min(500, max(1, qs_int(query, "limit", 200)))  # same cap as the MCP tool
            return ok(self.service.events(qs_sut(query), after, limit,
                                          tail=qs_int(query, "tail", 0) != 0))

        # ----- audit (MCP server records every tool call here) -----
        if method == "POST" and path == "/api/audit":
            from kvm_scope.core.names import is_valid_sut_id
            sut_id = body.get("sut_id")
            if not isinstance(sut_id, str) or not is_valid_sut_id(sut_id):
                sut_id = "mcp"  # global tools audit to a pseudo-SUT timeline
            audit_type = body_str(body, "type")
            if not AUDIT_TYPE_RE.fullmatch(audit_type):
                raise HttpError(400, "INVALID_REQUEST",
                                f"audit type 不合法：{audit_type[:64]!r}（僅限 mcp.*／ui.*／cli.*）。")
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            # The timeline is append-only shared state: cap one record so no
            # local caller can inflate it without bound.
            if len(json.dumps(data, ensure_ascii=False, default=str)) > 4096:
                raise HttpError(400, "INVALID_REQUEST", "audit data 序列化後超過 4096 字元。")
            self.service.storage.append_event(sut_id, audit_type, data)
            return ok({})

        raise HttpError(404, "ROUTE_NOT_FOUND", f"沒有這個 API 路徑：{path}")

    # ------------------------------------------------------------------
    def download_export(self, name):
        exports_dir = Path(self.service.storage.root, "exports").resolve()
        target = (exports_dir / name).resolve()
        # Path guard: never traverse out of the exports directory.
        if target.parent != exports_dir or not EXPORT_NAME_RE.fullmatch(name):
            raise HttpError(400, "INVALID_REQUEST", "匯出檔名不合法。")
        if not target.is_file():
            raise HttpError(404, "EXPORT_NOT_FOUND", f"找不到匯出檔：{name}")
        return 200, Download(target.read_bytes(), name)


def qs_str(query, field):
    raw = query.get(field, [""])[0]
    if not raw.strip():
        raise HttpError(400, "INVALID_REQUEST", f"缺少查詢參數 {field}。")
    return raw


def qs_sut(query):
    return qs_str(query, "sut_id")
