"""Keyboard / mouse injection for Web KVM (K1, plan 2026-12-12 section 4).

The browser sends KeyboardEvent.code names and absolute mouse positions;
HidState turns them into USB HID boot reports (8-byte keyboard, absolute
mouse 0..4095) and hands them to a backend:

    FakeHid  records every report (and the CH9329 frame it would send) so the
             whole path can be developed and checked without hardware.
    Ch9329   the real backend over USB-TTL: see core/ch9329.py (K2).

CH9329 frame (WCH protocol): 57 AB | addr 00 | cmd | len | data | checksum
(sum of all previous bytes & 0xFF). cmd 0x02 = keyboard (8 bytes), cmd 0x04 =
absolute mouse (7 bytes: 0x02, buttons, x lo, x hi, y lo, y hi, wheel).
"""

from __future__ import annotations

import threading
import time
from collections import deque

from .errors import ToolError
from .storage import now_ms

ABS_MAX = 4095
MAX_KEYS = 6  # boot keyboard report: 6 simultaneous non-modifier keys

MODIFIERS = {
    "ControlLeft": 0x01, "ShiftLeft": 0x02, "AltLeft": 0x04, "MetaLeft": 0x08,
    "ControlRight": 0x10, "ShiftRight": 0x20, "AltRight": 0x40, "MetaRight": 0x80,
}

USAGE = {}
for _i, _c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
    USAGE["Key" + _c] = 0x04 + _i
for _i, _c in enumerate("1234567890"):
    USAGE["Digit" + _c] = 0x1E + _i
for _i in range(12):
    USAGE[f"F{_i + 1}"] = 0x3A + _i
USAGE.update({
    "Enter": 0x28, "Escape": 0x29, "Backspace": 0x2A, "Tab": 0x2B, "Space": 0x2C,
    "Minus": 0x2D, "Equal": 0x2E, "BracketLeft": 0x2F, "BracketRight": 0x30,
    "Backslash": 0x31, "Semicolon": 0x33, "Quote": 0x34, "Backquote": 0x35,
    "Comma": 0x36, "Period": 0x37, "Slash": 0x38, "CapsLock": 0x39,
    "PrintScreen": 0x46, "ScrollLock": 0x47, "Pause": 0x48, "Insert": 0x49,
    "Home": 0x4A, "PageUp": 0x4B, "Delete": 0x4C, "End": 0x4D, "PageDown": 0x4E,
    "ArrowRight": 0x4F, "ArrowLeft": 0x50, "ArrowDown": 0x51, "ArrowUp": 0x52,
    "NumLock": 0x53, "NumpadDivide": 0x54, "NumpadMultiply": 0x55,
    "NumpadSubtract": 0x56, "NumpadAdd": 0x57, "NumpadEnter": 0x58,
    "Numpad1": 0x59, "Numpad2": 0x5A, "Numpad3": 0x5B, "Numpad4": 0x5C,
    "Numpad5": 0x5D, "Numpad6": 0x5E, "Numpad7": 0x5F, "Numpad8": 0x60,
    "Numpad9": 0x61, "Numpad0": 0x62, "NumpadDecimal": 0x63,
    "IntlBackslash": 0x64, "ContextMenu": 0x65,
    "F13": 0x68, "F14": 0x69, "F15": 0x6A, "F16": 0x6B,
})
USAGE_NAME = {v: k for k, v in USAGE.items()}

# Friendly names for hid_key ("Ctrl+Alt+Delete", "F2", "Win+R").
ALIASES = {
    "ctrl": "ControlLeft", "control": "ControlLeft", "shift": "ShiftLeft",
    "alt": "AltLeft", "win": "MetaLeft", "meta": "MetaLeft", "cmd": "MetaLeft",
    "rctrl": "ControlRight", "rshift": "ShiftRight", "ralt": "AltRight", "altgr": "AltRight",
    "rwin": "MetaRight", "esc": "Escape", "enter": "Enter", "return": "Enter",
    "del": "Delete", "delete": "Delete", "ins": "Insert", "insert": "Insert",
    "bksp": "Backspace", "backspace": "Backspace", "tab": "Tab", "space": "Space",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "pgup": "PageUp", "pageup": "PageUp", "pgdn": "PageDown", "pagedown": "PageDown",
    "home": "Home", "end": "End", "prtsc": "PrintScreen", "printscreen": "PrintScreen",
    "menu": "ContextMenu", "capslock": "CapsLock", "numlock": "NumLock",
    "pause": "Pause", "scrolllock": "ScrollLock",
}

# US layout text -> (code, shift) for hid_type.
_SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7",
            "*": "8", "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]",
            "|": "\\", ":": ";", '"': "'", "~": "`", "<": ",", ">": ".", "?": "/"}
_PUNCT = {"-": "Minus", "=": "Equal", "[": "BracketLeft", "]": "BracketRight",
          "\\": "Backslash", ";": "Semicolon", "'": "Quote", "`": "Backquote",
          ",": "Comma", ".": "Period", "/": "Slash", " ": "Space", "\n": "Enter",
          "\t": "Tab"}


def char_to_code(ch):
    """(code, shift) for one US-layout character; ToolError for anything else."""
    if "a" <= ch <= "z":
        return "Key" + ch.upper(), False
    if "A" <= ch <= "Z":
        return "Key" + ch, True
    if "0" <= ch <= "9":
        return "Digit" + ch, False
    if ch in _PUNCT:
        return _PUNCT[ch], False
    if ch in _SHIFTED:
        return char_to_code(_SHIFTED[ch])[0], True
    raise ToolError("HID_UNSUPPORTED_CHAR",
                    f"無法用美式鍵盤輸入字元 {ch!r}（只支援 ASCII 可列印字元、Enter、Tab）。")


def parse_combo(text):
    """'Ctrl+Alt+Delete' -> ['ControlLeft', 'AltLeft', 'Delete'] (codes)."""
    if not isinstance(text, str) or not text.strip():
        raise ToolError("INVALID_REQUEST", "keys 不可為空，例如 F2、Enter、Ctrl+Alt+Delete。")
    out = []
    for raw in text.split("+"):
        name = raw.strip()
        if not name:
            raise ToolError("INVALID_REQUEST", f"按鍵組合格式錯誤：{text!r}")
        code = None
        if name in USAGE or name in MODIFIERS:
            code = name
        elif name.lower() in ALIASES:
            code = ALIASES[name.lower()]
        elif len(name) == 1:
            code = char_to_code(name.lower() if name.isalpha() else name)[0]
        elif name.upper() in USAGE:  # f2 -> F2
            code = name.upper()
        if code is None:
            raise ToolError("HID_UNKNOWN_KEY", f"不認得的按鍵：{name!r}")
        out.append(code)
    return out


def ch9329_frame(cmd, data):
    body = bytes([0x57, 0xAB, 0x00, cmd, len(data)]) + bytes(data)
    return body + bytes([sum(body) & 0xFF])


def keyboard_report(mods, keys):
    keys = list(keys)[:MAX_KEYS]
    return bytes([mods & 0xFF, 0]) + bytes(keys + [0] * (MAX_KEYS - len(keys)))


def mouse_abs_report(buttons, x, y, wheel=0):
    x = max(0, min(ABS_MAX, int(x)))
    y = max(0, min(ABS_MAX, int(y)))
    return bytes([0x02, buttons & 0x07, x & 0xFF, x >> 8, y & 0xFF, y >> 8, wheel & 0xFF])


def mouse_rel_report(buttons, dx, dy, wheel=0):
    """CH9329 relative mouse report (CMD 0x05): four signed bytes.

    BIOS boot-stage pointer drivers speak relative reports only; the absolute
    one above reaches a booted OS but is ignored inside Setup menus (measured
    on a graphical Setup, 2026-12-17)."""
    def s8(value):
        return max(-127, min(127, int(value))) & 0xFF
    return bytes([buttons & 0x07, s8(dx), s8(dy), wheel & 0xFF])


# --------------------------------------------------------------------------- backends

class FakeHid:
    """Records reports instead of sending them (K1 development backend)."""
    name = "fake"

    def __init__(self, keep=500):
        self._lock = threading.Lock()
        self._log = deque(maxlen=keep)
        self._seq = 0
        self.reports = 0

    def _record(self, entry):
        with self._lock:
            self._seq += 1
            self.reports += 1
            entry["seq"] = self._seq
            entry["t"] = now_ms()
            self._log.append(entry)

    def send_keyboard(self, mods, keys):
        rep = keyboard_report(mods, keys)
        self._record({"kind": "keyboard", "mods": [n for n, b in MODIFIERS.items() if mods & b],
                      "keys": [USAGE_NAME.get(k, hex(k)) for k in keys],
                      "frame": ch9329_frame(0x02, rep).hex(" ")})

    def send_mouse(self, buttons, x, y, wheel=0):
        rep = mouse_abs_report(buttons, x, y, wheel)
        self._record({"kind": "mouse", "buttons": buttons, "x": int(x), "y": int(y),
                      "wheel": wheel, "frame": ch9329_frame(0x04, rep).hex(" ")})

    def send_mouse_rel(self, buttons, dx, dy, wheel=0):
        rep = mouse_rel_report(buttons, dx, dy, wheel)
        self._record({"kind": "mouse_rel", "buttons": buttons, "dx": int(dx),
                      "dy": int(dy), "wheel": wheel,
                      "frame": ch9329_frame(0x05, rep).hex(" ")})

    def receipts(self, after=0, limit=200):
        with self._lock:
            rows = [dict(e) for e in self._log if e["seq"] > after]
            last = self._seq
        return {"backend": self.name, "last_seq": last, "reports": self.reports,
                "receipts": rows[-limit:]}

    def info(self):
        return {"backend": self.name, "connected": True, "reports": self.reports}

    def close(self):
        pass


# Backend errors that mean the port or chip is away; it may come back by itself.
OFFLINE_CODES = ("HID_DISCONNECTED", "HID_NO_RESPONSE")


# --------------------------------------------------------------------------- state

class HidState:
    """Pressed keys / buttons / pointer; every change emits one report."""

    def __init__(self, backend):
        self.backend = backend
        self._lock = threading.RLock()
        self.mods = 0
        self.keys = []      # usage codes, press order
        self.buttons = 0
        self._rel_bits = 0  # buttons that went down on a relative report
        self.x = ABS_MAX // 2
        self.y = ABS_MAX // 2

    def held(self):
        with self._lock:
            return bool(self.mods or self.keys or self.buttons)

    def _send(self, report, *args):
        try:
            report(*args)
        except ToolError as exc:
            if exc.code in OFFLINE_CODES:
                # The backend zeroes every report when the module answers again,
                # so what we thought was held will not be.
                self.forget()
            raise

    def _kbd(self):
        self._send(self.backend.send_keyboard, self.mods, self.keys)

    def key_down(self, code):
        with self._lock:
            if code in MODIFIERS:
                if self.mods & MODIFIERS[code]:
                    return False
                self.mods |= MODIFIERS[code]
            elif code in USAGE:
                usage = USAGE[code]
                if usage in self.keys:
                    return False  # auto-repeat from the browser: already down
                if len(self.keys) >= MAX_KEYS:
                    self.keys.pop(0)
                self.keys.append(usage)
            else:
                raise ToolError("HID_UNKNOWN_KEY", f"不支援的按鍵代碼：{code!r}")
            self._kbd()
            return True

    def key_up(self, code):
        with self._lock:
            if code in MODIFIERS:
                if not self.mods & MODIFIERS[code]:
                    return False
                self.mods &= ~MODIFIERS[code]
            elif code in USAGE and USAGE[code] in self.keys:
                self.keys.remove(USAGE[code])
            else:
                return False
            self._kbd()
            return True

    def mouse_move(self, x, y):
        with self._lock:
            x = max(0, min(ABS_MAX, int(x)))
            y = max(0, min(ABS_MAX, int(y)))
            if (x, y) == (self.x, self.y):
                return False
            self.x, self.y = x, y
            self._send(self.backend.send_mouse, self.buttons, x, y)
            return True

    def mouse_nudge(self, dx, dy):
        """Relative motion for BIOS Setup: split into int8 steps, stream them.

        No absolute position is tracked -- on a target whose pointer position
        the Setup does not expose, a nudge is the only honest primitive."""
        dx, dy = int(dx), int(dy)
        if not dx and not dy:
            return False
        with self._lock:
            while dx or dy:
                step_x = max(-127, min(127, dx))
                step_y = max(-127, min(127, dy))
                self._send(self.backend.send_mouse_rel, self.buttons, step_x, step_y)
                dx -= step_x
                dy -= step_y
            return True

    def mouse_button(self, button, down, rel=False):
        bit = {0: 0x01, 1: 0x04, 2: 0x02}.get(int(button))  # DOM: 0 left, 1 middle, 2 right
        if bit is None:
            return False
        with self._lock:
            new = (self.buttons | bit) if down else (self.buttons & ~bit)
            if new == self.buttons:
                return False
            self.buttons = new
            # A button is let go on the kind of report that pressed it: the
            # target tracks the two as separate mice, so switching modes while
            # holding would leave it down on the other one.
            if down:
                self._rel_bits = (self._rel_bits | bit) if rel else (self._rel_bits & ~bit)
            else:
                rel = bool(self._rel_bits & bit)
                self._rel_bits &= ~bit
            # BIOS Setup 不收絕對報告：相對模式下按鍵必須掛在 0x05 上，
            # 否則按下／放開對 BIOS 來說從未發生過。
            if rel:
                self._send(self.backend.send_mouse_rel, self.buttons, 0, 0)
            else:
                self._send(self.backend.send_mouse, self.buttons, self.x, self.y)
            return True

    def wheel(self, steps, rel=False):
        steps = max(-127, min(127, int(steps)))
        if not steps:
            return False
        with self._lock:
            if rel:
                self._send(self.backend.send_mouse_rel, self.buttons, 0, 0, steps & 0xFF)
            else:
                self._send(self.backend.send_mouse, self.buttons, self.x, self.y, steps & 0xFF)
            return True

    def release_all(self):
        """Let go of everything. Never raises: stopping a session has to work
        while the module is unplugged, and the backend zeroes all reports by
        itself when it comes back."""
        with self._lock:
            sends = []
            if self.mods or self.keys:
                sends.append(lambda: self._send(self.backend.send_keyboard, 0, []))
            if self.buttons & self._rel_bits:
                sends.append(lambda: self._send(self.backend.send_mouse_rel, 0, 0, 0))
            if self.buttons & ~self._rel_bits:
                sends.append(lambda: self._send(self.backend.send_mouse, 0, self.x, self.y))
            self.forget()
            for send in sends:
                try:
                    send()
                except ToolError:
                    pass  # counted and reported by the backend
            return bool(sends)

    def forget(self):
        """Drop the held state without sending (the target was already reset)."""
        with self._lock:
            self.mods, self.keys, self.buttons, self._rel_bits = 0, [], 0, 0

    def press_char(self, code, shift):
        """One character down in a single report (Shift and key together).
        Returns what this call pressed, for release_char()."""
        with self._lock:
            usage = USAGE[code]
            if usage in self.keys:       # still down: without a release no second character
                self.keys.remove(usage)
                self._kbd()
            elif len(self.keys) >= MAX_KEYS:
                self.keys.pop(0)
            added = MODIFIERS["ShiftLeft"] & ~self.mods if shift else 0
            self.mods |= added
            self.keys.append(usage)
            self._kbd()
            return usage, added

    def release_char(self, pressed):
        usage, added = pressed
        with self._lock:
            if usage in self.keys:
                self.keys.remove(usage)
            self.mods &= ~added
            self._kbd()

    def tap_combo(self, codes, hold_ms=60):
        """Press codes in order, hold, release in reverse (Ctrl+Alt+Del)."""
        for code in codes:
            self.key_down(code)
        time.sleep(max(0, hold_ms) / 1000.0)
        for code in reversed(codes):
            self.key_up(code)
