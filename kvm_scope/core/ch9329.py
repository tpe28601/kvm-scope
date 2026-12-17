"""CH9329 HID backend (K2): real keyboard / mouse injection over USB-TTL.

Same backend interface as ``hid.FakeHid`` (``send_keyboard`` / ``send_mouse`` /
``receipts`` / ``info`` / ``close``), so ``HidState``, ``KvmManager``, the web
UI and the MCP tools need no changes to drive real hardware.

Protocol (WCH CH9329 datasheet, cross-checked against One-KVM's
``ch9329_proto.rs``):

    request   57 AB | addr 00 | cmd | len | data... | checksum
    response  57 AB | addr 00 | cmd|0x80 | len | data... | checksum
    error     that cmd has 0xC0 set as well; data[0] is the error code

``hid.ch9329_frame()`` already builds the request; this module adds response
parsing. Every command answers, so the writer thread consumes one response per
request -- leftover bytes would shift the next frame out of alignment.

Why a writer thread: the CH9329 ships at 9600 baud, where one keyboard report
(13 bytes out, 10 back) costs about 24 ms. Web KVM and MCP callers must not
block on that, and pointer moves must not pile up behind each other:

    keyboard, mouse button, wheel   queued in order (never dropped)
    pure pointer move               coalesced: only the newest survives
    keyboard                        caller waits for the chip's answer
    pointer                         fire and forget (errors counted, not raised)

A button press therefore always goes through the queue: if it shared the
coalesced slot, the release that follows it could overwrite the press and the
click would vanish.

``release_reports()`` zeroes keyboard and mouse so a restarted daemon never
leaves a key held down on the target.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from .errors import ToolError
from .hid import (ABS_MAX, MODIFIERS, USAGE_NAME, ch9329_frame, keyboard_report,
                  mouse_abs_report, mouse_rel_report)
from .storage import now_ms
from .uart import PortConfig, open_port, resolve_device

CMD_GET_INFO = 0x01
CMD_KB = 0x02
CMD_KB_MEDIA = 0x03
CMD_MS_ABS = 0x04
CMD_MS_REL = 0x05
CMD_RESET = 0x0F

RESPONSE_SUCCESS_MASK = 0x80
RESPONSE_ERROR_MASK = 0xC0
HEADER = (0x57, 0xAB)
MAX_DATA_LEN = 64

DEFAULT_BAUD = 9600  # CH9329 factory setting; 115200 only after SET_PARA_CFG
RESPONSE_TIMEOUT_SEC = 0.5
CALL_TIMEOUT_SEC = 2.0
MAX_QUEUED = 64      # pointer moves are coalesced, so this is a safety valve
# Measured on the live chip (V3.4 @ 115200, 2026-12-17): bursts of 100-400
# reports/s reach the wire with zero corruption, 800/s corrupts ~12% (the chip
# answers 0xE4 checksum: its UART FIFO overruns while firmware still digests
# the previous frame). Fire-and-forget frames therefore keep a minimum spacing
# of 1/400 s. Real input never reaches that (a browser sends at most ~125/s);
# scripted floods are exactly what the newest-wins move slot exists to absorb.
# (Windows quantises sleep() to the system tick, so a sustained burst paces
# even coarser, ~1/16 ms -- conservative is the safe direction here.)
MIN_FRAME_GAP_SEC = 0.0025

# CH9329 firmware error codes (response data[0]).
ERROR_CODES = {
    0x00: "成功",
    0xE1: "序列埠接收逾時",
    0xE2: "封包標頭錯誤",
    0xE3: "指令碼不支援",
    0xE4: "checksum 不符",
    0xE5: "參數錯誤",
    0xE6: "操作失敗",
}


def error_text(code):
    return ERROR_CODES.get(code, f"未知錯誤 0x{code:02X}")


def parse_response(data):
    """Extract the first complete response from a byte buffer.

    Returns ``(cmd, payload, consumed)`` or ``None`` while more bytes are still
    needed. Bytes before a header are skipped; a bad checksum skips one byte and
    resyncs inside the frame.
    """
    data = bytes(data)
    offset = 0
    while offset + 6 <= len(data):
        if data[offset] != HEADER[0] or data[offset + 1] != HEADER[1]:
            offset += 1
            continue
        cmd = data[offset + 3]
        length = data[offset + 4]
        if length > MAX_DATA_LEN:
            offset += 1
            continue
        end = offset + 6 + length  # payload + checksum
        if len(data) < end:
            return None  # incomplete: the caller waits for the rest
        payload = data[offset + 5:offset + 5 + length]
        if (sum(data[offset:offset + 5 + length]) & 0xFF) != data[end - 1]:
            offset += 1
            continue
        return cmd, payload, end
    return None


def is_error(cmd):
    return (cmd & RESPONSE_ERROR_MASK) == RESPONSE_ERROR_MASK


def build_response(cmd, payload=b"", error=False):
    """A CH9329-shaped reply (used by tests and by ``hid_probe`` loopback)."""
    real = cmd | (RESPONSE_ERROR_MASK if error else RESPONSE_SUCCESS_MASK)
    body = bytes([HEADER[0], HEADER[1], 0x00, real, len(payload)]) + bytes(payload)
    return body + bytes([sum(body) & 0xFF])


class ChipInfo:
    """Result of CMD_GET_INFO (0x01)."""

    def __init__(self, payload):
        self.version_raw = payload[0]
        self.version = f"V{self.version_raw >> 4}.{self.version_raw & 0x0F}"
        # The CH9329's own view of its USB side: False means the module is not
        # plugged into the target, so injected reports go nowhere.
        self.usb_connected = payload[1] == 0x01
        leds = payload[2] if len(payload) > 2 else 0
        self.num_lock = bool(leds & 0x01)
        self.caps_lock = bool(leds & 0x02)
        self.scroll_lock = bool(leds & 0x04)

    def as_dict(self):
        return {"version": self.version, "usb_connected": self.usb_connected,
                "num_lock": self.num_lock, "caps_lock": self.caps_lock,
                "scroll_lock": self.scroll_lock}


class Ch9329:
    """One writer thread owns the port; callers only hand off frames."""

    name = "ch9329"

    def __init__(self, device, baud=DEFAULT_BAUD, address=0, keep_receipts=500,
                 port=None, probe=True):
        """device: COM name or a stable ``uart.device_key`` (``vid:...-pid:...-sn:``).
        port: an already-open serial-like object (tests inject a fake here).
        probe: send GET_INFO and zero the reports on open."""
        self.address = int(address) & 0xFF
        self.baud = int(baud)
        self.device_label = str(device)
        self._port = port
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._work = deque()        # (frame, expect_reply, done_event, box)
        self._move_slot = None      # coalesced pure pointer frame
        self._stop = threading.Event()
        self._log = deque(maxlen=keep_receipts)
        self._seq = 0
        self.reports = 0
        self.errors = 0
        self.dropped_moves = 0
        self.last_error = None
        self.chip = None
        self.connected = False
        self._buttons = 0
        self._pos = (ABS_MAX // 2, ABS_MAX // 2)
        self._next_fire = 0.0       # pacing clock, see MIN_FRAME_GAP_SEC

        if self._port is None:
            self._open()
        self.connected = True
        self._thread = threading.Thread(target=self._worker, daemon=True,
                                        name="ch9329-writer")
        self._thread.start()
        if probe:
            self.query_info()
            self.release_reports()

    # ------------------------------------------------------------------ opening
    def _open(self):
        device = resolve_device(self.device_label) or self.device_label
        # CH9329 wants 8N1 at its own rate. DTR/RTS stay de-asserted so an
        # auto-reset circuit on the USB-TTL side cannot bounce the target.
        config = PortConfig(device=device, baudrate=self.baud, bytesize=8,
                            parity="none", stopbits=1)
        try:
            self._port = open_port(config)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported as a tool error
            raise ToolError("HID_OPEN_FAILED",
                            f"開啟 CH9329 埠 {device} 失敗：{exc}", 500) from exc
        self.device_label = device

    # ------------------------------------------------------------------ sending
    def send_keyboard(self, mods, keys):
        frame = ch9329_frame(CMD_KB, keyboard_report(mods, keys))
        self._submit(frame, expect=True,
                     detail={"kind": "keyboard",
                             "mods": [n for n, b in MODIFIERS.items() if mods & b],
                             "keys": [USAGE_NAME.get(k, hex(k)) for k in keys]})

    def send_mouse(self, buttons, x, y, wheel=0):
        frame = ch9329_frame(CMD_MS_ABS, mouse_abs_report(buttons, x, y, wheel))
        detail = {"kind": "mouse", "buttons": buttons, "x": int(x), "y": int(y),
                  "wheel": wheel}
        with self._lock:
            # A pure move (same buttons, no wheel) may overwrite the previous
            # move; a button or wheel change must reach the wire as its own
            # report, so it goes through the queue and clears the slot.
            coalesce = (not wheel and buttons == self._buttons)
            if coalesce:
                if self._move_slot is not None:
                    self.dropped_moves += 1
                self._move_slot = (frame, detail)
                self._pos = (int(x), int(y))
                self._record_locked(detail, frame)
                self._wake.notify()
                return
            self._buttons = buttons
            self._pos = (int(x), int(y))
            self._move_slot = None
        self._submit(frame, expect=False, detail=detail)

    def send_mouse_rel(self, buttons, dx, dy, wheel=0):
        frame = ch9329_frame(CMD_MS_REL, mouse_rel_report(buttons, dx, dy, wheel))
        # Never coalesced: a relative delta is part of a path, dropping one
        # teleports the pointer. The queue bound and MIN_FRAME_GAP_SEC keep a
        # flood honest.
        self._submit(frame, expect=False,
                     detail={"kind": "mouse_rel", "buttons": buttons,
                             "dx": int(dx), "dy": int(dy), "wheel": wheel})

    def _submit(self, frame, expect, detail):
        if self._stop.is_set():
            raise ToolError("HID_CLOSED", "CH9329 後端已關閉。", 409)
        done = threading.Event() if expect else None
        box = {} if expect else None
        with self._lock:
            if len(self._work) >= MAX_QUEUED:
                raise ToolError("HID_QUEUE_FULL",
                                "CH9329 指令佇列已滿（裝置可能沒在回應），請先確認連線。", 429)
            self._record_locked(detail, frame)
            self._work.append((frame, expect, done, box))
            self._wake.notify()
        if done is None:
            return
        if not done.wait(CALL_TIMEOUT_SEC):
            raise ToolError("HID_NO_RESPONSE",
                            "CH9329 未在 2 秒內回應，請確認模組供電、鮑率與接線。", 504)
        if box.get("error"):
            raise ToolError(box.get("error_code", "HID_CHIP_ERROR"), box["error"], 500)

    def _record_locked(self, detail, frame):
        self._seq += 1
        self.reports += 1
        self._log.append({"seq": self._seq, "t": now_ms(), **detail,
                          "frame": frame.hex(" ")})

    # ------------------------------------------------------------------ worker
    def _worker(self):
        carry = bytearray()
        while not self._stop.is_set():
            with self._lock:
                while (not self._work and self._move_slot is None
                       and not self._stop.is_set()):
                    self._wake.wait(0.25)
                if self._stop.is_set():
                    break
                if self._work:
                    frame, expect, done, box = self._work.popleft()
                else:
                    frame = self._move_slot[0]
                    self._move_slot = None
                    expect, done, box = False, None, None
            try:
                if not expect:
                    # Pacing (MIN_FRAME_GAP_SEC): frames the chip never ACK-waits
                    # for must not outrun its UART FIFO. A queued keyboard frame
                    # may wait up to that gap behind here; a corrupt report costs
                    # far more than 2.5 ms.
                    wait = self._next_fire - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                self._drain_locked(carry)  # answers from earlier fire-and-forget frames
                try:
                    self._port.write(bytes(frame))
                except Exception as exc:  # noqa: BLE001 - the port died under us
                    raise ToolError("HID_WRITE_FAILED", f"寫入 CH9329 失敗：{exc}", 500) from exc
                self._next_fire = time.monotonic() + MIN_FRAME_GAP_SEC
                if expect:
                    reply = self._read_response(carry,
                                                time.monotonic() + RESPONSE_TIMEOUT_SEC)
                    if reply is None:
                        raise ToolError("HID_NO_RESPONSE", "等待 CH9329 回應逾時。", 504)
                    cmd, payload = reply
                    if is_error(cmd):
                        code = payload[0] if payload else 0xE6
                        raise ToolError("HID_CHIP_ERROR",
                                        f"CH9329 回報錯誤 0x{code:02X}（{error_text(code)}）。",
                                        500)
                    if box is not None:
                        box["payload"] = payload
            except ToolError as exc:
                self._mark_error(exc.message)
                if box is not None:
                    # Keep the original code: a port timeout must not surface to
                    # the caller as a firmware error, or the wrong thing gets fixed.
                    box["error"] = exc.message
                    box["error_code"] = exc.code
            finally:
                if done is not None:
                    done.set()

    def _read_response(self, carry, deadline):
        """One parsed ``(cmd, payload)``; polls the port until the deadline."""
        while True:
            parsed = parse_response(carry)
            if parsed is not None:
                cmd, payload, consumed = parsed
                del carry[:consumed]
                return cmd, payload
            if time.monotonic() > deadline:
                return None
            try:
                # Never read(64). pyserial blocks until the count is filled, so an
                # 11-byte answer would still cost the whole read timeout: about half
                # a second per frame. That holds every key physically down long
                # enough for Windows to start auto-repeating, so one tap prints two
                # or three characters. Wait for the first byte, then take whatever
                # the chip has already buffered.
                waiting = getattr(self._port, "in_waiting", 0)
                chunk = self._port.read(waiting) if waiting else self._port.read(1)
            except Exception as exc:  # noqa: BLE001
                raise ToolError("HID_READ_FAILED", f"讀取 CH9329 失敗：{exc}", 500) from exc
            if chunk:
                carry.extend(chunk)

    def _drain_locked(self, carry):
        """Read out whatever is already buffered, counting any error replies.

        Errors surfaced this way belong to earlier pointer frames, which the
        caller deliberately did not wait for: losing one report during a fast
        drag is fine, but the count and ``last_error`` must still show it.
        """
        try:
            waiting = getattr(self._port, "in_waiting", 0)
            while waiting:
                carry.extend(self._port.read(waiting))
                waiting = getattr(self._port, "in_waiting", 0)
        except Exception:  # noqa: BLE001 - stale bytes are never worth failing on
            return
        while True:
            parsed = parse_response(carry)
            if parsed is None:
                return
            cmd, payload, consumed = parsed
            del carry[:consumed]
            if is_error(cmd):
                code = payload[0] if payload else 0xE6
                self._mark_error(f"CH9329 回報錯誤 0x{code:02X}（{error_text(code)}）")

    def _mark_error(self, message):
        with self._lock:
            self.errors += 1
            self.last_error = message

    # ------------------------------------------------------------------ setup calls
    def _request(self, frame, timeout=1.0):
        """Synchronous command for setup and diagnostics, not for hot paths."""
        done, box = threading.Event(), {}
        if self._stop.is_set():
            raise ToolError("HID_CLOSED", "CH9329 後端已關閉。", 409)
        with self._lock:
            self._work.append((frame, True, done, box))
            self._wake.notify()
        if not done.wait(timeout + CALL_TIMEOUT_SEC):
            raise ToolError("HID_NO_RESPONSE", "等待 CH9329 回應逾時。", 504)
        if box.get("error"):
            raise ToolError(box.get("error_code", "HID_CHIP_ERROR"), box["error"], 500)
        return box.get("payload", b"")

    def query_info(self):
        """CMD_GET_INFO; caches and returns ``ChipInfo``, or None if unusable."""
        try:
            payload = self._request(ch9329_frame(CMD_GET_INFO, b""))
        except ToolError:
            return None
        if len(payload) < 2:
            return None
        self.chip = ChipInfo(payload)
        return self.chip

    def release_reports(self):
        """Zero every report, keeping the pointer where it is."""
        x, y = self._pos
        for cmd, data in ((CMD_KB, bytes(8)),
                          (CMD_MS_ABS, mouse_abs_report(0, x, y)),
                          (CMD_MS_REL, bytes([0x01, 0, 0, 0, 0]))):
            try:
                self._request(ch9329_frame(cmd, data))
            except ToolError:
                pass  # best effort; failures show up in errors / last_error
        with self._lock:
            self._buttons = 0
            self._move_slot = None

    # ------------------------------------------------------------------ reporting
    def receipts(self, after=0, limit=200):
        with self._lock:
            rows = [dict(e) for e in self._log if e["seq"] > after]
            last, errors, dropped = self._seq, self.errors, self.dropped_moves
        return {"backend": self.name, "last_seq": last, "reports": self.reports,
                "errors": errors, "dropped_moves": dropped, "receipts": rows[-limit:]}

    def info(self):
        with self._lock:
            out = {"backend": self.name, "connected": self.connected,
                   "port": self.device_label, "baud": self.baud,
                   "reports": self.reports, "errors": self.errors,
                   "dropped_moves": self.dropped_moves, "queued": len(self._work),
                   "last_error": self.last_error, "pointer": list(self._pos)}
        if self.chip is not None:
            out["chip"] = self.chip.as_dict()
            if not self.chip.usb_connected:
                out["warning"] = "CH9329 的 USB 端未接到被控端，注入的鍵鼠不會有效果。"
        return out

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        with self._lock:
            self._wake.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.5)
        # The worker is stopped, so release the target directly.
        x, y = self._pos
        for frame in (ch9329_frame(CMD_KB, bytes(8)),
                      ch9329_frame(CMD_MS_ABS, mouse_abs_report(0, x, y))):
            try:
                self._port.write(bytes(frame))
            except Exception:  # noqa: BLE001 - closing must always complete
                break
        try:
            self._port.close()
        except Exception:  # noqa: BLE001
            pass
        self.connected = False
