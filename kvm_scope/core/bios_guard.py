"""Keep the AI from pressing what it must not press in BIOS Setup.

Two rules, enforced on every AI input (/api/hid/key, type, actions, mouse);
a person on the web page is never limited by them:

1. Blocked keys. On some graphical Setup screens Esc restarts the machine at
   once, and F10 saves. While the screen is (or may be) BIOS Setup, the keys a
   SUT lists are refused. "May be" counts: with no picture or no OCR the
   screen cannot be told apart, so the key is refused and the AI is told why.
2. A screen that does not change. When the AI's inputs leave the picture as
   it was several times in a row, it is guessing; the next input is refused
   until a person lets it go on (or the picture changes by itself).

Each SUT carries its own settings under "bios_guard" (see DEFAULTS).
"""

from __future__ import annotations

import threading

from . import framediff, hid
from .errors import ToolError

DEFAULTS = {
    "enabled": True,
    "block_keys": ["Esc", "F10", "Ctrl+Alt+Delete"],
    "stuck_after": 5,
}
# Text that only BIOS Setup screens show. Matched in lower case.
BIOS_WORDS = ("system setup", "changes were made", "apply changes", "bios setup",
              "setup utility", "aptio setup", "insydeh2o setup", "boot configuration",
              "save & exit", "save and exit", "f10: save", "f9: optimized",
              "f9 setup defaults", "esc: exit")
# Only inside Setup: not on a logo screen, not in a boot menu that offers "BIOS Setup".
SETUP_ONLY = ("changes were made", "apply changes", "save & exit", "save and exit", "f9: optimized",
              "f9 setup defaults")
_SIDES = {"ControlLeft": "Control", "ControlRight": "Control", "ShiftLeft": "Shift",
          "ShiftRight": "Shift", "AltLeft": "Alt", "AltRight": "Alt",
          "MetaLeft": "Meta", "MetaRight": "Meta"}


def settings(meta):
    """The SUT's guard settings with defaults filled in."""
    out = dict(DEFAULTS)
    raw = (meta or {}).get("bios_guard")
    if isinstance(raw, dict):
        out.update({k: raw[k] for k in DEFAULTS if k in raw})
    return out


def check_settings(raw):
    """Validate a bios_guard object from the page or an API call."""
    if not isinstance(raw, dict) or set(raw) - set(DEFAULTS):
        raise ToolError("INVALID_REQUEST", f"bios_guard 只能有 {'、'.join(DEFAULTS)}。")
    out = {}
    if "enabled" in raw:
        if not isinstance(raw["enabled"], bool):
            raise ToolError("INVALID_REQUEST", "bios_guard.enabled 必須是 true 或 false。")
        out["enabled"] = raw["enabled"]
    if "block_keys" in raw:
        keys = raw["block_keys"]
        if not isinstance(keys, list) or len(keys) > 20:
            raise ToolError("INVALID_REQUEST", "bios_guard.block_keys 必須是最多 20 個按鍵的清單。")
        for k in keys:
            hid.parse_combo(k)  # raises on an unknown key
        out["block_keys"] = [k.strip() for k in keys]
    if "stuck_after" in raw:
        n = raw["stuck_after"]
        if type(n) is not int or not (n == 0 or 2 <= n <= 50):
            raise ToolError("INVALID_REQUEST", "bios_guard.stuck_after 必須是 0（不檢查）或 2..50。")
        out["stuck_after"] = n
    return out


def _combo_key(text):
    return frozenset(_SIDES.get(c, c) for c in hid.parse_combo(text))


def looks_like_bios(text):
    low = (text or "").lower()
    return any(w in low for w in BIOS_WORDS)


class BiosGuard:
    """``meta_of(sut_id)`` gives the SUT record, ``frame()`` the newest
    (meta, jpeg) or raises, ``read_text(jpeg)`` the OCR text or raises."""

    def __init__(self, meta_of, frame, read_text, event):
        self._meta_of, self._frame, self._read_text, self._event = meta_of, frame, read_text, event
        self._lock = threading.Lock()
        self._seen = {}     # sut_id -> {"grey": (w, h, bytes), "same": n, "stopped": bool}

    # ----- what the AI sends ---------------------------------------------
    def check(self, sut_id, combos=(), any_input=True):
        """Raise before an AI input that a rule forbids. ``combos`` are the
        key strings in the request; ``any_input`` False for a call that sends
        nothing (none today)."""
        cfg = settings(self._meta_of(sut_id))
        if not cfg["enabled"]:
            return
        blocked = {_combo_key(k): k for k in cfg["block_keys"]}
        hit = [c for c in combos if _combo_key(c) in blocked]
        if hit:
            kind = self.screen_kind()
            if kind != "other":
                why = ("畫面是 BIOS Setup" if kind == "bios"
                       else "無法確認畫面不是 BIOS Setup（畫面沒開或 OCR 沒裝）")
                self._event(sut_id, "guard.key_blocked", {"keys": hit, "screen": kind})
                raise ToolError("BIOS_KEY_BLOCKED",
                                f"{why}，這台 SUT 不讓 AI 按 {'、'.join(hit)}。"
                                "這個鍵在 Setup 裡可能直接重開機或存檔；需要的話請操作者自己按。", 403)
        if any_input and cfg["stuck_after"]:
            self._count_same(sut_id, cfg["stuck_after"])

    def listed(self, sut_id, combo):
        """Is this key on the SUT's list? For presses that cannot wait for a look at the screen."""
        cfg = settings(self._meta_of(sut_id))
        return cfg["enabled"] and _combo_key(combo) in {_combo_key(k) for k in cfg["block_keys"]}

    def _count_same(self, sut_id, limit):
        try:
            _meta, jpeg = self._frame()
            grey = framediff.shrink(jpeg)
        except Exception:  # noqa: BLE001 - no picture: nothing to compare, never block on it
            return
        size, pixels = (grey[2], grey[3]), grey[4]
        with self._lock:
            seen = self._seen.get(sut_id)
            same = (seen is not None and seen["grey"][0] == size
                    and not framediff.changed_cells(seen["grey"][1], pixels, *size))
            if not same:
                self._seen[sut_id] = {"grey": (size, pixels), "same": 0, "stopped": False}
                return
            seen["same"] += 1
            if seen["same"] < limit and not seen["stopped"]:
                return
            first = not seen["stopped"]
            seen["stopped"] = True
        if first:
            self._event(sut_id, "guard.stuck", {"inputs": limit})
        raise ToolError("SCREEN_NOT_CHANGING",
                        f"連續 {limit} 次操作後畫面都沒有變化，已停下 AI 的鍵鼠操作。"
                        "先截圖看清楚現在在哪裡，回報操作者；操作者在網頁按「讓 AI 繼續」後才能再送。", 409)

    def release(self, sut_id):
        """A person lets the AI go on (also after they operated it themselves)."""
        with self._lock:
            was = self._seen.pop(sut_id, None)
        if was and was["stopped"]:
            self._event(sut_id, "guard.released", {})
        return {"stopped": False}

    def status(self, sut_id):
        cfg = settings(self._meta_of(sut_id))
        with self._lock:
            seen = self._seen.get(sut_id) or {}
            return {**cfg, "same_inputs": seen.get("same", 0), "stopped": bool(seen.get("stopped"))}

    # ----- what is on the screen -------------------------------------------
    def screen_kind(self):
        """'bios', 'other' or 'unknown'."""
        try:
            _meta, jpeg = self._frame()
            text = self._read_text(jpeg)
        except Exception:  # noqa: BLE001 - no picture or no OCR
            return "unknown"
        return "bios" if looks_like_bios(text) else "other"
