"""Web KVM session (K1): who is operating, input batches, safety release.

Permission: every input path needs the DUT's console_hid level, granted only
by the local operator (same rule as console TX). Timeline: start/stop and
special keys are logged with names; ordinary typing is logged as counts only
so passwords never land in the event log.
"""

from __future__ import annotations

import threading
import time

from . import hid
from .errors import ToolError
from .storage import now_ms

MAX_BATCH = 200
# One relative event may cross any real screen a few times over, no more: each
# 127 units is a separate report, so an unbounded value would hold the queue.
MAX_NUDGE = 4096
# Keys/buttons held with no input or heartbeat for this long are released
# (closed tab, crashed browser, lost network). The page sends a heartbeat
# every second while anything is held, so holding F2 through POST is fine.
STALE_RELEASE_SEC = 3.0
SPECIAL_COMBOS = {
    "ctrl_alt_del": ["ControlLeft", "AltLeft", "Delete"],
    "win": ["MetaLeft"],
    "alt_tab": ["AltLeft", "Tab"],
    "alt_f4": ["AltLeft", "F4"],
    "f11": ["F11"],
    "esc": ["Escape"],
    "prtsc": ["PrintScreen"],
    "ctrl_esc": ["ControlLeft", "Escape"],
}


class KvmManager:
    def __init__(self, permissions, append_event, backend=None, config=None):
        self.permissions = permissions
        self._event = append_event
        self.backend = backend or hid.FakeHid()
        # HidConfig: which backend was asked for, and why a different one is in
        # use. Read-only here; a change arrives through swap_backend().
        self.config = config
        self.state = hid.HidState(self.backend)
        self._lock = threading.RLock()
        self._session = None
        self._last_input = time.monotonic()
        self._stop = threading.Event()
        self._watch = threading.Thread(target=self._watchdog, daemon=True, name="kvm-watchdog")
        self._watch.start()

    # ------------------------------------------------------------------ status
    def status(self):
        with self._lock:
            s = self._session
            out = {"active": s is not None, "hid": self.backend.info(),
                   "held": self.state.held()}
            if self.config is not None:
                out["config"] = self.config.as_dict()
            if s:
                out.update({"dut_id": s["dut_id"], "started_utc_ms": s["started"],
                            "keys": s["keys"], "mouse": s["mouse"], "specials": s["specials"]})
            return out

    def swap_backend(self, build):
        """Replace the backend after a settings change. The running session is
        ended and everything released first; the old port closes before
        ``build()`` runs because both may be the same COM port."""
        with self._lock:
            if self._session:
                self.stop("hid_config_changed")
            else:
                self.state.release_all()
            self.backend.close()
            self.backend = build()
            self.state = hid.HidState(self.backend)

    # ------------------------------------------------------------------ session
    def start(self, dut_id):
        self.permissions.require(dut_id, "console_hid")
        with self._lock:
            if self._session and self._session["dut_id"] != dut_id:
                raise ToolError("KVM_BUSY", f"{self._session['dut_id']} 正在操作中，請先結束操作。", 409)
            if not self._session:
                self._session = {"dut_id": dut_id, "started": now_ms(),
                                 "keys": 0, "mouse": 0, "specials": 0}
                self._event(dut_id, "kvm.start", {"backend": self.backend.name})
            self._last_input = time.monotonic()
            return self.status()

    def stop(self, reason="operator"):
        with self._lock:
            s = self._session
            released = self.state.release_all()
            if not s:
                return self.status()
            self._session = None
            self._event(s["dut_id"], "kvm.stop",
                        {"reason": reason, "keys": s["keys"], "mouse": s["mouse"],
                         "specials": s["specials"], "released": released})
            return self.status()

    def _require_session(self):
        s = self._session
        if not s:
            raise ToolError("KVM_NOT_ACTIVE", "尚未開始操作；請先按「開始操作」。", 409)
        # Permission can be lowered while a session runs: re-check every batch.
        try:
            self.permissions.require(s["dut_id"], "console_hid")
        except ToolError:
            self.stop("permission_revoked")
            raise
        return s

    # ------------------------------------------------------------------ input
    def input(self, events):
        if not isinstance(events, list) or len(events) > MAX_BATCH:
            raise ToolError("INVALID_REQUEST", f"events 必須是陣列，最多 {MAX_BATCH} 筆。")
        with self._lock:
            s = self._require_session()
            self._last_input = time.monotonic()
            return self._apply(s, events)

    def _apply(self, s, events):
        applied = 0
        for ev in events:
            if not isinstance(ev, dict):
                raise ToolError("INVALID_REQUEST", "每個 event 必須是物件。")
            t = ev.get("t")
            if t == "kd":
                if self.state.key_down(str(ev.get("code", ""))):
                    s["keys"] += 1
            elif t == "ku":
                self.state.key_up(str(ev.get("code", "")))
            elif t == "mm":
                if self.state.mouse_move(_num(ev, "x"), _num(ev, "y")):
                    s["mouse"] += 1
            elif t == "mr":
                if self.state.mouse_nudge(_nudge(_num(ev, "dx")), _nudge(_num(ev, "dy"))):
                    s["mouse"] += 1
            elif t == "mb":
                if self.state.mouse_button(_num(ev, "b"), bool(ev.get("down")),
                                           rel=bool(ev.get("rel"))):
                    s["mouse"] += 1
            elif t == "wh":
                if self.state.wheel(_num(ev, "d"), rel=bool(ev.get("rel"))):
                    s["mouse"] += 1
            elif t == "ra":
                self.state.release_all()
            elif t == "sp":
                self._special(s, str(ev.get("name", "")))
            elif t == "hb":
                pass
            else:
                raise ToolError("INVALID_REQUEST", f"未知的 event 類型：{t!r}")
            applied += 1
        return {"applied": applied, "held": self.state.held()}

    def _special(self, s, name):
        combo = SPECIAL_COMBOS.get(name)
        if combo is None:
            raise ToolError("INVALID_REQUEST", f"未知的特殊鍵：{name!r}")
        self.state.release_all()
        self.state.tap_combo(combo)
        s["specials"] += 1
        self._event(s["dut_id"], "kvm.special", {"name": name, "keys": "+".join(combo)})

    def release_all(self, reason="page"):
        with self._lock:
            return {"released": self.state.release_all(), "reason": reason}

    # ------------------------------------------------------------------ AI tools (MCP)
    def key(self, dut_id, keys, repeat=1, interval_ms=100):
        """Press a key or combo `repeat` times (hid_key). No UI session needed;
        the permission gate is the same."""
        self.permissions.require(dut_id, "console_hid")
        codes = hid.parse_combo(keys)
        repeat = max(1, min(int(repeat or 1), 50))
        with self._lock:
            self._ensure_free(dut_id)
            # No release_all() here: an injection touches only its own keys --
            # One-KVM's input_session rule ("release only this connection's
            # held inputs, never reset an idle peer"). A blanket release used
            # to lift whatever a human was holding on the same DUT (their page
            # never learns). tap_combo presses and releases its own codes; a
            # human's held modifier rides along in these reports -- the shared
            # "single controlling client" limitation, noted in
            # docs/one-kvm-evaluation.md.
            for i in range(repeat):
                self.state.tap_combo(codes)
                if i + 1 < repeat:
                    time.sleep(max(0, min(int(interval_ms or 0), 5000)) / 1000.0)
        self._event(dut_id, "hid.key", {"keys": "+".join(codes), "repeat": repeat})
        return {"keys": codes, "repeat": repeat}

    def type_text(self, dut_id, text, interval_ms=20):
        self.permissions.require(dut_id, "console_hid")
        if not isinstance(text, str) or not text or len(text) > 1024:
            raise ToolError("INVALID_REQUEST", "text 必須是 1..1024 字元。")
        plan = [hid.char_to_code(ch) for ch in text]  # validate before sending anything
        with self._lock:
            self._ensure_free(dut_id)  # own keys only; see key()
            for code, shift in plan:
                self.state.tap_combo(["ShiftLeft", code] if shift else [code], hold_ms=15)
                time.sleep(max(0, min(int(interval_ms or 0), 1000)) / 1000.0)
        self._event(dut_id, "hid.type", {"chars": len(text)})  # length only, never content
        return {"typed": len(text)}

    def mouse(self, dut_id, x=None, y=None, button=None, action=None, wheel=0,
              dx=None, dy=None, rel=False):
        self.permissions.require(dut_id, "console_hid")
        btn = {"left": 0, "middle": 1, "right": 2}.get(button or "left")
        if btn is None:
            raise ToolError("INVALID_REQUEST", "button 必須是 left／middle／right。")
        if action is None:
            # A bare nudge must never click: inside a Setup menu a stray click
            # lands on whatever control the pointer last hovered.
            action = "move" if (dx is not None or dy is not None) else "click"
        if action not in ("move", "click", "double", "down", "up", "wheel"):
            raise ToolError("INVALID_REQUEST", "action 必須是 move／click／double／down／up／wheel。")
        rel = bool(rel) or (action != "move" and (dx is not None or dy is not None))
        with self._lock:
            self._ensure_free(dut_id)
            if x is not None and y is not None:
                self.state.mouse_move(x, y)
            if dx is not None or dy is not None:
                # Relative nudge: the primitive that works inside BIOS Setup.
                self.state.mouse_nudge(_nudge(dx or 0), _nudge(dy or 0))
            if action in ("click", "double"):
                for _ in range(2 if action == "double" else 1):
                    self.state.mouse_button(btn, True, rel=rel)
                    time.sleep(0.05)
                    self.state.mouse_button(btn, False, rel=rel)
                    time.sleep(0.08)
            elif action in ("down", "up"):
                self.state.mouse_button(btn, action == "down", rel=rel)
            elif action == "wheel":
                self.state.wheel(wheel, rel=rel)
            pos = {"x": self.state.x, "y": self.state.y, "buttons": self.state.buttons}
        self._event(dut_id, "hid.mouse", {"action": action, "button": button or "left", **pos})
        return pos

    def _ensure_free(self, dut_id):
        # Only a session on ANOTHER DUT blocks an AI injection. Same-DUT is
        # deliberately allowed to coexist, and the injection releases nothing
        # the human holds (key()); releasing a peer's keys was the bug this
        # guard used to hide.
        if self._session and self._session["dut_id"] != dut_id:
            raise ToolError("KVM_BUSY", f"{self._session['dut_id']} 正在被操作中。", 409)

    def receipts(self, after=0, limit=200):
        if not hasattr(self.backend, "receipts"):
            return {"backend": self.backend.name, "receipts": [], "last_seq": 0}
        return self.backend.receipts(after=int(after or 0), limit=max(1, min(int(limit or 200), 500)))

    # ------------------------------------------------------------------ safety
    def _watchdog(self):
        while not self._stop.wait(0.5):
            try:
                with self._lock:
                    if (self.state.held() and self._session is not None
                            and time.monotonic() - self._last_input > STALE_RELEASE_SEC):
                        self.state.release_all()
                        self._event(self._session["dut_id"], "kvm.auto_release",
                                    {"idle_sec": STALE_RELEASE_SEC})
            except Exception:  # noqa: BLE001 - the watchdog must never die
                pass

    def close(self):
        self._stop.set()
        try:
            self.stop("shutdown")
        except Exception:  # noqa: BLE001
            pass
        self.backend.close()


def _nudge(v):
    return max(-MAX_NUDGE, min(MAX_NUDGE, int(v)))


def _num(ev, key):
    v = ev.get(key, 0)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError("INVALID_REQUEST", f"event 欄位 {key} 必須是數字。")
    return v
