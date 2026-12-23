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

``_zero_reports()`` zeroes keyboard and mouse so a restarted daemon never
leaves a key held down on the target.

Hot-plug: the writer thread also owns opening. A missing adapter, a pulled cable
or a chip that stops answering never ends the backend; the thread keeps trying
and input is refused with the reason until the chip answers again (so nothing
typed while it was gone is replayed later). An idle GET_INFO every PING_SEC is
what notices a cable pulled while nobody is typing.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from .errors import ToolError
from .hid import (ABS_MAX, MODIFIERS, USAGE_NAME, ch9329_frame, keyboard_report,
                  mouse_abs_report, mouse_rel_report)
from .storage import now_ms
from .uart import PortConfig, list_ports_info, open_port, resolve_device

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
PING_SEC = 2.0           # idle GET_INFO: notices unplug, power loss, target USB state
RETRY_SEC = 1.0          # pause between attempts to reopen a missing port
QUICK_ANSWER_SEC = 0.15  # asking a chip that worked a moment ago (it answers in 15 ms)
QUIET_LIMIT_SEC = 1.5    # silent this long: refuse input instead of queueing it
RATE_TRUST_SEC = 3.0     # a chip that answered at this rate may be silent this long before trying another
MAX_MISSES = 2           # unanswered requests in a row before input is refused
FIRST_PROBE_WAIT_SEC = 1.5  # the constructor waits this long for the first answer
# Getting a stuck chip back without a person replugging it (2026-12-19). After
# the SUT restarts, the module sometimes stops working until both ends are
# replugged. Two cases are told apart and handled in steps, mildest first:
#   silent: the port is open but the chip never answers (also not at the
#     other baud rate): reopen the port, the PC end of a replug; if it is
#     still silent, also send CMD_RESET blindly; then give up and say so.
#   not enumerated: the chip answers but the SUT has not taken it as a USB
#     device although the SUT shows a picture (so it is on): CMD_RESET makes
#     the chip leave and rejoin the SUT's USB, the SUT end of a replug.
SILENT_RECOVER_SEC = 6.0     # silent this long before the first step
UNSEEN_RESET_SEC = 8.0       # answering but not enumerated this long, SUT on
RECOVER_GAP_SEC = 20.0       # between two steps
MAX_RESETS = 3               # automatic resets before waiting for a person
RESET_SETTLE_SEC = 2.0       # the chip restarts and the SUT enumerates it

# Rates a CH9329 is found at in practice: factory default and what
# tools/ch9329_baud.py sets. Tried in turn while the chip stays silent.
FALLBACK_BAUDS = (9600, 115200)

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


def _safe_call(fn):
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001 - "cannot tell" is never a reason to reset
        return False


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
                 port=None, probe=True, opener=None):
        """device: COM name or a stable ``uart.device_key`` (``vid:...-pid:...-sn:``).
        port: an already-open serial-like object (tests inject a fake here).
        probe: send GET_INFO and zero the reports on open, then ping when idle.
        opener: ``opener(baud) -> serial-like`` used for every (re)open.

        Never raises for a missing or busy port: ``info()`` carries the reason
        and the writer thread keeps retrying."""
        self.address = int(address) & 0xFF
        self.baud = int(baud)               # the rate in use
        self.configured_baud = int(baud)    # the rate asked for
        self.device = str(device)
        self.device_label = str(device)
        self._key = None            # stable identity, learnt on the first open
        self._port = port
        self._opener = opener or (self._open_serial if port is None else None)
        self._probe = bool(probe)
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
        self.connected = port is not None   # the serial port is open
        self.responding = None              # the chip answers (None: not asked yet)
        self.reason = None                  # why input is refused, if it is
        self.reconnects = 0
        self._misses = 0
        self.missed = 0             # unanswered requests so far (diagnostics)
        self._heard = 0.0           # when the chip last sent any valid frame
        self._info_asked = None     # a GET_INFO is on its way, nobody waits for it
        self._quiet_since = None    # a working chip went silent (see _ask)
        self._good_baud = None      # the rate the chip last answered at
        self._rel_tail = None       # (queued item, buttons, dx, dy) of the newest pure relative move
        self._resync = False        # an answer went missing: zero the reports again
        self._carry = bytearray()
        self._buttons = 0
        self._pos = (ABS_MAX // 2, ABS_MAX // 2)
        self._next_fire = 0.0       # pacing clock, see MIN_FRAME_GAP_SEC
        self._next_ping = 0.0
        self._first_probe = threading.Event()
        # Recovery (see SILENT_RECOVER_SEC). target_seen() says whether the SUT
        # shows a picture; the service sets it, None means "cannot tell".
        self.target_seen = None
        self._silent_since = None
        self._unseen_since = None
        self._step = 0              # recovery steps tried since it last worked
        self._resets = 0
        self._last_step = 0.0
        self._asked = None          # "reset" / "reopen" asked for by a person
        self.recovery = deque(maxlen=20)

        self._thread = threading.Thread(target=self._worker, daemon=True,
                                        name="ch9329-writer")
        self._thread.start()
        self._first_probe.wait(FIRST_PROBE_WAIT_SEC)

    # ------------------------------------------------------------------ opening
    def _open_serial(self, baud):
        """Open the adapter wherever Windows put it this time."""
        rows = list_ports_info()
        key = self._key or (self.device if self.device.startswith(("vid:", "hwid:")) else None)
        if key is not None:
            device = resolve_device(key, rows)
            if device is None:
                raise ToolError("PORT_NOT_FOUND", "找不到鍵鼠模組的 USB 轉串口線（可能已拔出）。", 404)
        else:
            device = self.device
        # CH9329 wants 8N1 at its own rate. DTR/RTS stay de-asserted so an
        # auto-reset circuit on the USB-TTL side cannot bounce the target.
        port = open_port(PortConfig(device=device, baudrate=baud, bytesize=8,
                                    parity="none", stopbits=1))
        # A COM name is only where the adapter is today. Remember which adapter
        # it was, so a re-plug that renumbers it is still found.
        self._key = key or next((r["key"] for r in rows
                                 if r["device"].upper() == device.upper()), None)
        self.device_label = device
        return port

    def _connect(self):
        """Open the port if needed, then ask the chip. Worker thread only."""
        if self._port is None:
            try:
                port = self._opener(self.baud)
            except Exception as exc:  # noqa: BLE001 - any failure means "try again later"
                self._set_offline(getattr(exc, "message", None) or f"開啟序列埠失敗：{exc}")
                return
            with self._lock:
                self._port = port
                self._carry.clear()
                self.connected = True
                self.responding = None
                self.reason = None
                self._misses = 0
                self._info_asked = self._quiet_since = None
        if self._probe:
            self._ping()

    def _ping(self):
        """GET_INFO: liveness, firmware version and the target's USB state."""
        try:
            payload = self._transact(ch9329_frame(CMD_GET_INFO, b""), CMD_GET_INFO,
                                     QUICK_ANSWER_SEC if self._quiet_since else None)
            if len(payload) < 2:
                raise ToolError("HID_NO_RESPONSE", "CH9329 的回應不完整。", 504)
        except ToolError as exc:
            if exc.code == "HID_DISCONNECTED":
                return
            if self.responding and (self._misses < MAX_MISSES if self._quiet_since is None
                                    else time.monotonic() - self._quiet_since < QUIET_LIMIT_SEC):
                return  # one lost answer is not an outage: _next_ping is 0, ask again
            self._next_ping = time.monotonic() + PING_SEC
            self._quiet_since = None
            self._silent()
            return
        self._on_info(payload)
        if self.responding is True and not self._resync:
            return
        # First answer after an open or a silence: whatever the target still
        # believes is held must go before any new input.
        self._zero_reports()
        with self._lock:
            if self._port is None:
                return
            self.responding = True
            self.reason = None
            self._resync = False

    def _ask(self):
        """The regular GET_INFO while the chip works: send it and go on.

        Waiting for the answer here would hold every mouse move behind it: one
        answer lost by a busy chip used to stop the pointer for half a second,
        two of them for almost six (2026-12-23). Answers to the moves count as
        a sign of life; only a chip that says nothing at all is asked again
        the slow way (_ping)."""
        now = time.monotonic()
        if self._info_asked is None:
            self._info_asked = now
            self._next_ping = now + RESPONSE_TIMEOUT_SEC
            try:
                self._transact(ch9329_frame(CMD_GET_INFO, b""), None)
            except ToolError:
                pass    # the port died: _lost() has dealt with it
            return
        asked, self._info_asked = self._info_asked, None
        alive = self._heard > asked
        if alive:
            self._next_ping = now       # only that answer was lost
            return
        self._misses += 1
        self.missed += 1
        self._quiet_since = asked
        self._ping()

    def _on_info(self, payload):
        """Take in a GET_INFO answer. Worker thread only."""
        self._next_ping = time.monotonic() + PING_SEC
        self._info_asked = self._quiet_since = None
        self._good_baud = self.baud
        self._misses = 0
        self.chip = ChipInfo(payload)
        self._silent_since = None
        if self.chip.usb_connected:
            self._unseen_since = None
            if self._step or self._resets:
                self._note_recovery("ok", "晶片有回應，SUT 也認到鍵鼠")
            self._step = self._resets = 0
        elif self._unseen_since is None:
            self._unseen_since = time.monotonic()

    def _silent(self):
        """The port works but the chip does not answer: refuse input, and try
        the other usual rate next time (a chip keeps its own baud setting)."""
        self._set_unresponsive()
        if self._opener is None:
            return
        if self._good_baud == self.baud and time.monotonic() - self._silent_since < RATE_TRUST_SEC:
            self._next_ping = time.monotonic() + 0.1    # it worked a moment ago: the rate is right
            return
        rates = [self.configured_baud] + [b for b in FALLBACK_BAUDS if b != self.configured_baud]
        self.baud = rates[(rates.index(self.baud) + 1) % len(rates)] if self.baud in rates else rates[0]
        try:
            self._port.baudrate = self.baud
            self._carry.clear()
        except Exception as exc:  # noqa: BLE001 - a port that refuses this is gone
            self._lost(f"序列埠中斷：{exc}")

    def _set_unresponsive(self):
        if self._silent_since is None:
            self._silent_since = time.monotonic()
        with self._lock:
            self.responding = False
            self.chip = None
            self.reason = ("CH9329 沒有回應。請確認 SUT 已開機供電、模組的 USB 端插在 SUT 上，"
                           "以及 TX/RX 接線。")
            self.last_error = self.reason
            self._fail_queued_locked("HID_NO_RESPONSE")

    def _set_offline(self, reason):
        with self._lock:
            self.connected = False
            self.responding = None
            self.chip = None
            self.reason = self.last_error = reason
            self._fail_queued_locked("HID_DISCONNECTED")

    def _lost(self, reason):
        """The port died under us (cable pulled): close it and start over."""
        with self._lock:
            port, self._port = self._port, None
            self.errors += 1
            self.reconnects += 1
        self._set_offline(reason)
        try:
            if port is not None:
                port.close()
        except Exception:  # noqa: BLE001 - the handle is already dead
            pass

    def _fail_queued_locked(self, code):
        """Input typed for a chip that is away must not arrive minutes later."""
        self._move_slot = None
        self._buttons = 0
        while self._work:
            _frame, _expect, done, box = self._work.popleft()
            if box is not None:
                box["error"], box["error_code"] = self.reason, code
            if done is not None:
                done.set()

    def _require_online_locked(self):
        if not self.connected:
            raise ToolError("HID_DISCONNECTED",
                            f"鍵鼠模組沒有連上：{self.reason or '連線中'}（接回後會自動恢復）", 503)
        if self.responding is False:
            raise ToolError("HID_NO_RESPONSE", self.reason, 504)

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
            self._require_online_locked()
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
        # Never dropped: a relative delta is part of a path. While earlier moves
        # still wait for a busy chip, one in the same direction is added to the
        # last of them, so the queue does not fill up and refuse input.
        pure = bool(dx or dy) and not wheel
        with self._lock:
            tail = self._rel_tail
            if (pure and tail and self._work and self._work[-1] is tail[0] and tail[1] == buttons
                    and tail[2] * dx >= 0 and tail[3] * dy >= 0
                    and abs(tail[2] + dx) <= 127 and abs(tail[3] + dy) <= 127):
                self._require_online_locked()
                dx2, dy2 = tail[2] + dx, tail[3] + dy
                item = (ch9329_frame(CMD_MS_REL, mouse_rel_report(buttons, dx2, dy2, 0)), False, None, None)
                self._work[-1] = item
                self._rel_tail = (item, buttons, dx2, dy2)
                self._record_locked({"kind": "mouse_rel", "buttons": buttons, "dx": int(dx),
                                     "dy": int(dy), "wheel": wheel}, frame)
                return
        self._submit(frame, expect=False,
                     detail={"kind": "mouse_rel", "buttons": buttons,
                             "dx": int(dx), "dy": int(dy), "wheel": wheel},
                     move=(buttons, dx, dy) if pure else None)

    def _submit(self, frame, expect, detail, move=None):
        if self._stop.is_set():
            raise ToolError("HID_CLOSED", "CH9329 後端已關閉。", 409)
        done = threading.Event() if expect else None
        box = {} if expect else None
        with self._lock:
            self._require_online_locked()
            if len(self._work) >= MAX_QUEUED:
                raise ToolError("HID_QUEUE_FULL",
                                "CH9329 指令佇列已滿（裝置可能沒在回應），請先確認連線。", 429)
            self._record_locked(detail, frame)
            item = (frame, expect, done, box)
            self._work.append(item)
            self._rel_tail = (item, *move) if move else None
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
        while not self._stop.is_set():
            if self._port is None:
                if self._opener is None:
                    self._stop.wait(0.25)   # an injected port cannot be reopened
                    continue
                self._connect()
                self._first_probe.set()
                if self._port is None:
                    self._stop.wait(RETRY_SEC)
                continue
            self._recover()
            if self._port is None:
                continue
            try:
                self._drain_locked(self._carry)     # answers nobody waits for
            except Exception as exc:  # noqa: BLE001 - the port died under us
                self._lost(f"序列埠中斷：{exc}")
                continue
            if self._probe and time.monotonic() >= self._next_ping:
                if self.responding is True and not self._resync and not self._misses:
                    self._ask()
                else:
                    self._ping()
                self._first_probe.set()
                continue
            self._first_probe.set()
            with self._lock:
                if not self._work and self._move_slot is None:
                    self._wake.wait(0.25)
                if self._work:
                    frame, expect, done, box = self._work.popleft()
                elif self._move_slot is not None:
                    frame = self._move_slot[0]
                    self._move_slot = None
                    expect, done, box = False, None, None
                else:
                    continue
            try:
                payload = self._transact(frame, frame[3] if expect else None)
                if box is not None:
                    box["payload"] = payload
            except ToolError as exc:
                if box is not None:
                    # Keep the original code: a port timeout must not surface to
                    # the caller as a firmware error, or the wrong thing gets fixed.
                    box["error"] = exc.message
                    box["error_code"] = exc.code
                if exc.code == "HID_NO_RESPONSE" and self._misses >= MAX_MISSES:
                    self._set_unresponsive()
            finally:
                if done is not None:
                    done.set()

    # ------------------------------------------------------------------ recovery
    def reset_chip(self):
        """A person asks for CMD_RESET (the SUT end of a replug)."""
        with self._lock:
            self._asked = "reset"
            self._wake.notify()
        return {"requested": "reset"}

    def reopen(self):
        """A person asks to reopen the serial port (the PC end of a replug)."""
        with self._lock:
            self._asked = "reopen"
            self._wake.notify()
        return {"requested": "reopen"}

    def _note_recovery(self, action, why):
        self.recovery.append({"t": now_ms(), "action": action, "why": why})

    def _recover(self):
        """One step of getting a stuck chip back. Worker thread only."""
        with self._lock:
            asked, self._asked = self._asked, None
        now = time.monotonic()
        if asked == "reopen":
            self._note_recovery("reopen", "操作者要求重開序列埠")
            self._reopen_port()
            return
        if asked == "reset":
            self._note_recovery("reset", "操作者要求重設晶片")
            self._send_reset()
            return
        if self._opener is None or now - self._last_step < RECOVER_GAP_SEC:
            return
        if self._silent_since is not None and now - self._silent_since >= SILENT_RECOVER_SEC:
            self._last_step = now
            self._step += 1
            if self._step == 1:
                self._note_recovery("reopen", "CH9329 沒有回應：重開序列埠")
                self._reopen_port()
            elif self._step == 2:
                self._note_recovery("reset", "重開序列埠後還是沒回應：送重設指令並再重開一次")
                self._send_reset(blind=True)
                self._reopen_port()
            elif self._step == 3:
                self._note_recovery("give_up", "自動恢復失敗")
                with self._lock:
                    self.reason = ("CH9329 沒有回應，自動重開序列埠和重設晶片都沒用。"
                                   "請把模組兩端（SUT 那頭和電腦那頭）都拔下再插回。")
                    self.last_error = self.reason
            return
        seen = self.target_seen
        if (self._unseen_since is not None and now - self._unseen_since >= UNSEEN_RESET_SEC
                and self._resets < MAX_RESETS and seen is not None and _safe_call(seen)):
            self._last_step = now
            self._resets += 1
            self._note_recovery("reset", "SUT 有畫面，但還沒認到鍵鼠模組：重設晶片")
            self._send_reset()

    def _reopen_port(self):
        with self._lock:
            port, self._port = self._port, None
            self.reconnects += 1
        self._set_offline("正在重開鍵鼠模組的序列埠")
        try:
            if port is not None:
                port.close()
        except Exception:  # noqa: BLE001 - it is being replaced anyway
            pass
        self._silent_since = None   # measure the new port from scratch

    def _send_reset(self, blind=False):
        """CMD_RESET; the chip restarts and rejoins the SUT's USB."""
        if self._port is None:
            return
        try:
            if blind:
                self._port.write(bytes(ch9329_frame(CMD_RESET, b"")))
            else:
                self._transact(ch9329_frame(CMD_RESET, b""), CMD_RESET)
        except Exception:  # noqa: BLE001 - a chip that is restarting may not answer
            pass
        with self._lock:
            self._carry.clear()
        self._resync = True
        self._unseen_since = None
        self._next_ping = time.monotonic() + RESET_SETTLE_SEC

    def _transact(self, frame, reply_to, timeout=None):
        """Write one frame; with ``reply_to`` wait for that command's answer."""
        try:
            if reply_to is None:
                # Pacing (MIN_FRAME_GAP_SEC): frames the chip never ACK-waits
                # for must not outrun its UART FIFO. A queued keyboard frame
                # may wait up to that gap behind here; a corrupt report costs
                # far more than 2.5 ms.
                # perf_counter, not monotonic: on Windows monotonic() moves in
                # 15.6 ms steps, so a 2.5 ms gap measured with it may be none.
                wait = self._next_fire - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
            self._drain_locked(self._carry)  # answers from earlier fire-and-forget frames
            self._port.write(bytes(frame))
            self._next_fire = time.perf_counter() + MIN_FRAME_GAP_SEC
            if reply_to is None:
                return b""
            reply = self._read_response(self._carry, reply_to,
                                        time.monotonic() + (timeout or RESPONSE_TIMEOUT_SEC))
        except Exception as exc:  # noqa: BLE001 - the port died under us
            self._lost(f"序列埠中斷：{exc}")
            raise ToolError("HID_DISCONNECTED", f"鍵鼠模組斷線：{exc}（接回後會自動恢復）",
                            503) from exc
        if reply is None:
            self._misses += 1
            self.missed += 1
            self._resync = self._resync or reply_to != CMD_GET_INFO    # a lost report, not a lost question
            self._next_ping = 0.0   # find out now whether the chip is still there
            self._mark_error("等待 CH9329 回應逾時。")
            raise ToolError("HID_NO_RESPONSE", "等待 CH9329 回應逾時。", 504)
        self._misses = 0
        cmd, payload = reply
        if is_error(cmd):
            code = payload[0] if payload else 0xE6
            message = f"CH9329 回報錯誤 0x{code:02X}（{error_text(code)}）。"
            self._mark_error(message)
            raise ToolError("HID_CHIP_ERROR", message, 500)
        return payload

    def _read_response(self, carry, reply_to, deadline):
        """``(cmd, payload)`` answering ``reply_to``; polls until the deadline.

        A late answer to an earlier pointer frame may still be on the wire; it
        is not the answer to this request and must not be taken for one."""
        while True:
            parsed = parse_response(carry)
            if parsed is not None:
                cmd, payload, consumed = parsed
                del carry[:consumed]
                self._heard = time.monotonic()
                if (cmd & ~RESPONSE_ERROR_MASK) == reply_to:
                    return cmd, payload
                if self._late_info(cmd, payload):
                    continue
                if is_error(cmd):
                    code = payload[0] if payload else 0xE6
                    self._mark_error(f"CH9329 回報錯誤 0x{code:02X}（{error_text(code)}）")
                continue
            if time.monotonic() > deadline:
                return None
            # Never read(64). pyserial blocks until the count is filled, so an
            # 11-byte answer would still cost the whole read timeout: about half
            # a second per frame. That holds every key physically down long
            # enough for Windows to start auto-repeating, so one tap prints two
            # or three characters. Wait for the first byte, then take whatever
            # the chip has already buffered.
            waiting = getattr(self._port, "in_waiting", 0)
            chunk = self._port.read(waiting) if waiting else self._port.read(1)
            if chunk:
                carry.extend(chunk)

    def _drain_locked(self, carry):
        """Read out whatever is already buffered, counting any error replies.

        Errors surfaced this way belong to earlier pointer frames, which the
        caller deliberately did not wait for: losing one report during a fast
        drag is fine, but the count and ``last_error`` must still show it.
        """
        waiting = getattr(self._port, "in_waiting", 0)
        while waiting:
            carry.extend(self._port.read(waiting))
            waiting = getattr(self._port, "in_waiting", 0)
        while True:
            parsed = parse_response(carry)
            if parsed is None:
                return
            cmd, payload, consumed = parsed
            del carry[:consumed]
            self._heard = time.monotonic()
            if self._late_info(cmd, payload):
                continue
            if is_error(cmd):
                code = payload[0] if payload else 0xE6
                self._mark_error(f"CH9329 回報錯誤 0x{code:02X}（{error_text(code)}）")

    def _late_info(self, cmd, payload):
        """The answer to _ask(). False if this is something else."""
        if is_error(cmd) or (cmd & ~RESPONSE_ERROR_MASK) != CMD_GET_INFO or len(payload) < 2:
            return False
        if self.responding is True and not self._resync:
            self._on_info(payload)
        return True

    def _mark_error(self, message):
        with self._lock:
            self.errors += 1
            self.last_error = message

    def _zero_reports(self):
        """Zero every report, keeping the pointer where it is. Worker thread only."""
        x, y = self._pos
        for cmd, data in ((CMD_KB, bytes(8)),
                          (CMD_MS_ABS, mouse_abs_report(0, x, y)),
                          (CMD_MS_REL, mouse_rel_report(0, 0, 0))):
            try:
                self._transact(ch9329_frame(cmd, data), cmd)
            except ToolError as exc:
                if exc.code == "HID_DISCONNECTED":
                    return
                # otherwise best effort; failures show up in errors / last_error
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
                   "responding": self.responding,
                   "ready": self.connected and self.responding is not False,
                   "reason": self.reason, "reconnects": self.reconnects,
                   "port": self.device_label, "baud": self.baud,
                   "configured_baud": self.configured_baud,
                   "reports": self.reports, "errors": self.errors,
                   "dropped_moves": self.dropped_moves, "queued": len(self._work), "missed": self.missed,
                   "last_error": self.last_error, "pointer": list(self._pos),
                   "recovery": list(self.recovery)[-10:]}
        chip = self.chip
        if chip is not None:
            out["chip"] = chip.as_dict()
            if not chip.usb_connected:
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
                      ch9329_frame(CMD_MS_ABS, mouse_abs_report(0, x, y)),
                      ch9329_frame(CMD_MS_REL, mouse_rel_report(0, 0, 0))):
            try:
                self._port.write(bytes(frame))
            except Exception:  # noqa: BLE001 - closing must always complete
                break
        try:
            self._port.close()
        except Exception:  # noqa: BLE001
            pass
        self.connected = False
