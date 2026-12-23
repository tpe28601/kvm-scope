"""Web KVM session (K1): who is operating, input batches, safety release.

Permission: every input path needs the SUT's console_hid level, granted only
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
# Typing: time from one keyboard report to the next. The target must see each
# report in its own poll, and firmware polls a keyboard more slowly than an OS
# does. The serial line runs inside this time, so at 9600 baud (about 22 ms a
# report) both speeds are the line's own.
TYPE_STEP_MS = {"safe": 20, "fast": 8}
MAX_TEXT = 1024
MAX_ACTIONS = 32
MAX_ACTIONS_MS = 25_000      # a batch must end well before an MCP client gives up
MAX_HOLD_MS = 10_000         # hid_key hold_ms: long enough for a power-style press
SPECIAL_COMBOS = {
    "ctrl_alt_del": ["ControlLeft", "AltLeft", "Delete"],
    "win": ["MetaLeft"],
    "alt_tab": ["AltLeft", "Tab"],
    "alt_f4": ["AltLeft", "F4"],
    "f11": ["F11"],
    "esc": ["Escape"],
    "prtsc": ["PrintScreen"],
    "ctrl_esc": ["ControlLeft", "Escape"],
    # Linux magic SysRq: Alt first, then SysRq (PrintScreen), then the command.
    **{"sysrq_" + c: ["AltLeft", "PrintScreen", "Key" + c.upper()] for c in "reisub"},
}


class KvmManager:
    def __init__(self, permissions, append_event, backend=None, config=None):
        self.permissions = permissions
        self._event = append_event
        self.backend = backend or hid.FakeHid()
        self.target_seen = None   # does the SUT show a picture? lets the chip be reset
        self._hand_target_seen()
        # HidConfig: which backend was asked for, and why a different one is in
        # use. Read-only here; a change arrives through swap_backend().
        self.config = config
        self.state = hid.HidState(self.backend)
        self._lock = threading.RLock()
        self._session = None
        self._last_input = time.monotonic()
        self._last_ai = 0.0
        self._ai_mouse = 0           # AI mouse actions so far; the page re-aligns when it changes
        self._awake = None           # keep_awake(): {"sut_id", "every", "until", "next", "moves"}
        self._stop = threading.Event()
        self._watch = threading.Thread(target=self._watchdog, daemon=True, name="kvm-watchdog")
        self._watch.start()

    # ------------------------------------------------------------------ status
    def status(self):
        with self._lock:
            s = self._session
            out = {"active": s is not None, "hid": self.backend.info(),
                   "held": self.state.held(), "text_input": True,
                   "ai_mouse": self._ai_mouse}
            if self.config is not None:
                out["config"] = self.config.as_dict()
            if self._awake:
                out["awake"] = {"sut_id": self._awake["sut_id"], "every_sec": self._awake["every"],
                                "left_sec": max(0, int(self._awake["until"] - time.monotonic())),
                                "moves": self._awake["moves"]}
            if s:
                out.update({"sut_id": s["sut_id"], "started_utc_ms": s["started"],
                            "keys": s["keys"], "mouse": s["mouse"], "specials": s["specials"]})
            return out

    def set_target_seen(self, fn):
        self.target_seen = fn
        self._hand_target_seen()

    def _hand_target_seen(self):
        if hasattr(self.backend, "target_seen"):
            self.backend.target_seen = self.target_seen

    def recover(self, action):
        """A person asks the HID module to reset its chip or reopen its port."""
        fn = {"reset": getattr(self.backend, "reset_chip", None),
              "reopen": getattr(self.backend, "reopen", None)}.get(action)
        if fn is None:
            raise ToolError("INVALID_REQUEST", "只有 CH9329 可以重設（action 為 reset 或 reopen）。")
        return fn()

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
            self._hand_target_seen()
            self.state = hid.HidState(self.backend)

    # ------------------------------------------------------------------ session
    def start(self, sut_id):
        self.permissions.require(sut_id, "console_hid")
        with self._lock:
            if self._session and self._session["sut_id"] != sut_id:
                raise ToolError("KVM_BUSY", f"{self._session['sut_id']} 正在操作中，請先結束操作。", 409)
            if not self._session:
                self._session = {"sut_id": sut_id, "started": now_ms(),
                                 "keys": 0, "mouse": 0, "specials": 0}
                self._event(sut_id, "kvm.start", {"backend": self.backend.name})
            self._last_input = time.monotonic()
            return self.status()

    def stop(self, reason="operator"):
        with self._lock:
            s = self._session
            released = self.state.release_all()
            if not s:
                return self.status()
            self._session = None
            self._event(s["sut_id"], "kvm.stop",
                        {"reason": reason, "keys": s["keys"], "mouse": s["mouse"],
                         "specials": s["specials"], "released": released})
            return self.status()

    def _require_session(self):
        s = self._session
        if not s:
            raise ToolError("KVM_NOT_ACTIVE", "尚未開始操作；請先按「開始操作」。", 409)
        # Permission can be lowered while a session runs: re-check every batch.
        try:
            self.permissions.require(s["sut_id"], "console_hid")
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
            elif t == "tx":      # pasted text, a few characters per request so it can be stopped
                text = ev.get("text")
                if not isinstance(text, str) or not 0 < len(text) <= 32:
                    raise ToolError("INVALID_REQUEST", "text 必須是 1..32 字元。")
                self._type([hid.char_to_code(ch) for ch in text], TYPE_STEP_MS["safe"])
                s["keys"] += len(text)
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
        self._event(s["sut_id"], "kvm.special", {"name": name, "keys": "+".join(combo)})

    def release_all(self, reason="page"):
        with self._lock:
            return {"released": self.state.release_all(), "reason": reason}

    # ------------------------------------------------------------------ AI tools (MCP)
    def key(self, sut_id, keys, repeat=1, interval_ms=100, hold_ms=60, log=True, still=None):
        """Press a key or combo `repeat` times (hid_key), each held ``hold_ms``.
        No UI session needed; the permission gate is the same. ``still()`` is
        asked once it is this call's turn: False sends nothing (returns None)."""
        self.permissions.require(sut_id, "console_hid")
        codes = hid.parse_combo(keys)
        repeat = max(1, min(int(repeat or 1), 50))
        with self._lock:
            if still is not None and not still():
                return None
            self._ensure_free(sut_id)
            # No release_all() here: an injection touches only its own keys --
            # One-KVM's input_session rule ("release only this connection's
            # held inputs, never reset an idle peer"). A blanket release used
            # to lift whatever a human was holding on the same SUT (their page
            # never learns). tap_combo presses and releases its own codes; a
            # human's held modifier rides along in these reports -- the shared
            # "single controlling client" limitation, noted in
            # docs/one-kvm-evaluation.md.
            hold_ms = max(0, min(int(hold_ms if hold_ms is not None else 60), MAX_HOLD_MS))
            if hold_ms * repeat > MAX_ACTIONS_MS:
                raise ToolError("INVALID_REQUEST", "hold_ms × repeat 太長，一次最多 25 秒。")
            for i in range(repeat):
                self.state.tap_combo(codes, hold_ms)
                if i + 1 < repeat:
                    time.sleep(max(0, min(int(interval_ms or 0), 5000)) / 1000.0)
        info = {"keys": "+".join(codes), "repeat": repeat}
        if hold_ms != 60:
            info["hold_ms"] = hold_ms
        if log:         # a caller that presses for a minute writes one event of its own
            self._event(sut_id, "hid.key", info)
        return {"keys": codes, "repeat": repeat, "hold_ms": hold_ms}

    def type_text(self, sut_id, text, interval_ms=0, speed="safe"):
        """Type ``text``; ``interval_ms`` is an extra pause after each character."""
        self.permissions.require(sut_id, "console_hid")
        plan, step = self._text_plan(text, speed)  # validate before sending anything
        with self._lock:
            self._ensure_free(sut_id)  # own keys only; see key()
            self._type(plan, step, max(0, min(int(interval_ms or 0), 1000)))
        self._event(sut_id, "hid.type", {"chars": len(text)})  # length only, never content
        return {"typed": len(text)}

    @staticmethod
    def _text_plan(text, speed):
        if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
            raise ToolError("INVALID_REQUEST", f"text 必須是 1..{MAX_TEXT} 字元。")
        if speed not in TYPE_STEP_MS:
            raise ToolError("INVALID_REQUEST", "speed 必須是 safe 或 fast。")
        return [hid.char_to_code(ch) for ch in text], TYPE_STEP_MS[speed]

    def _type(self, plan, step_ms, gap_ms=0):
        step, due = step_ms / 1000.0, 0.0
        for code, shift in plan:
            due = _pace(due, step)
            pressed = self.state.press_char(code, shift)
            due = _pace(due, step)
            self.state.release_char(pressed)
            if gap_ms:
                time.sleep(gap_ms / 1000.0)

    def actions(self, sut_id, actions):
        """Run up to MAX_ACTIONS inputs in order (hid_actions). Everything is
        checked before the first one is sent; a failure half-way says how many
        were done, because those have already reached the target."""
        self.permissions.require(sut_id, "console_hid")
        if not isinstance(actions, list) or not 0 < len(actions) <= MAX_ACTIONS:
            raise ToolError("INVALID_REQUEST", f"actions 必須是 1..{MAX_ACTIONS} 個動作。")
        steps, total = [], 0
        for i, act in enumerate(actions, 1):
            try:
                run, ms = self._plan_action(sut_id, act)
            except ToolError as exc:
                raise ToolError(exc.code, f"第 {i} 個動作有問題，全部都沒有送出：{exc.message}",
                                exc.http) from exc
            steps.append(run)
            total += ms
        if total > MAX_ACTIONS_MS:
            raise ToolError("INVALID_REQUEST",
                            f"整批約需 {total / 1000:.0f} 秒，上限 {MAX_ACTIONS_MS // 1000} 秒，請分批送。")
        with self._lock:
            self._ensure_free(sut_id)
        for i, run in enumerate(steps):
            try:
                run()
            except ToolError as exc:
                raise ToolError(exc.code, f"第 {i + 1} 個動作失敗，前面 {i} 個已經送出，"
                                          f"先看畫面再決定要不要重做：{exc.message}", exc.http) from exc
        return {"done": len(steps)}

    def _plan_action(self, sut_id, act):
        """(callable, estimated ms) for one hid_actions entry."""
        if not isinstance(act, dict):
            raise ToolError("INVALID_REQUEST", "每個動作必須是物件。")
        kind = act.get("type")
        fields = ACTION_FIELDS.get(kind)
        if fields is None:
            raise ToolError("INVALID_REQUEST", "type 必須是 text／key／mouse／wait。")
        extra = sorted(set(act) - {"type"} - set(fields))
        if extra:
            raise ToolError("INVALID_REQUEST", f"{kind} 沒有這個欄位：{'、'.join(map(str, extra))}")
        args = {k: v for k, v in act.items() if k != "type"}
        for name, value in args.items():
            low_high = fields[name]
            if low_high and (type(value) is not int or not low_high[0] <= value <= low_high[1]):
                raise ToolError("INVALID_REQUEST",
                                f"{name} 必須是 {low_high[0]}..{low_high[1]} 的整數。")
        if kind == "text":
            plan, step = self._text_plan(args.get("text"), args.get("speed", "safe"))
            return (lambda: self.type_text(sut_id, **args)), len(plan) * 2 * max(step, 22)
        if kind == "key":
            hid.parse_combo(args.get("keys"))
            repeat = args.get("repeat", 1)
            return (lambda: self.key(sut_id, **args)), repeat * (110 + args.get("interval_ms", 100))
        if kind == "mouse":
            self._mouse_args(args.get("button"), args.get("action"),
                             args.get("dx"), args.get("dy"))
            if not isinstance(args.get("rel", False), bool):
                raise ToolError("INVALID_REQUEST", "rel 必須是 true 或 false。")
            return (lambda: self.mouse(sut_id, **args)), 300
        if "ms" not in args:
            raise ToolError("INVALID_REQUEST", "wait 需要 ms。")
        return (lambda: time.sleep(args["ms"] / 1000.0)), args["ms"]

    @staticmethod
    def _mouse_args(button, action, dx, dy):
        btn = {"left": 0, "middle": 1, "right": 2}.get(button or "left")
        if btn is None:
            raise ToolError("INVALID_REQUEST", "button 必須是 left／middle／right。")
        if action is None:
            # A bare nudge must never click: inside a Setup menu a stray click
            # lands on whatever control the pointer last hovered.
            action = "move" if (dx is not None or dy is not None) else "click"
        if action not in ("move", "click", "double", "down", "up", "wheel"):
            raise ToolError("INVALID_REQUEST", "action 必須是 move／click／double／down／up／wheel。")
        return btn, action

    def mouse(self, sut_id, x=None, y=None, button=None, action=None, wheel=0,
              dx=None, dy=None, rel=False):
        self.permissions.require(sut_id, "console_hid")
        btn, action = self._mouse_args(button, action, dx, dy)
        rel = bool(rel) or (action != "move" and (dx is not None or dy is not None))
        with self._lock:
            self._ensure_free(sut_id)
            self._ai_mouse += 1
            if x is not None and y is not None:
                self.state.mouse_move(x, y)
            if dx is not None or dy is not None:
                # Relative nudge: the primitive that works inside BIOS Setup.
                self.state.mouse_nudge(_nudge(dx or 0), _nudge(dy or 0))
            if action in ("click", "double"):
                for _ in range(2 if action == "double" else 1):
                    self.state.mouse_button(btn, True, rel=rel)
                    time.sleep(0.035)
                    self.state.mouse_button(btn, False, rel=rel)
                    time.sleep(0.035)
            elif action in ("down", "up"):
                self.state.mouse_button(btn, action == "down", rel=rel)
            elif action == "wheel":
                self.state.wheel(wheel, rel=rel)
            pos = {"x": self.state.x, "y": self.state.y, "buttons": self.state.buttons}
        self._event(sut_id, "hid.mouse", {"action": action, "button": button or "left", **pos})
        return pos

    def _ensure_free(self, sut_id):
        # Only a session on ANOTHER SUT blocks an AI injection. Same-SUT is
        # deliberately allowed to coexist, and the injection releases nothing
        # the human holds (key()); releasing a peer's keys was the bug this
        # guard used to hide.
        if self._session and self._session["sut_id"] != sut_id:
            raise ToolError("KVM_BUSY", f"{self._session['sut_id']} 正在被操作中。", 409)
        self._last_ai = time.monotonic()

    def receipts(self, after=0, limit=200):
        if not hasattr(self.backend, "receipts"):
            return {"backend": self.backend.name, "receipts": [], "last_seq": 0}
        return self.backend.receipts(after=int(after or 0), limit=max(1, min(int(limit or 200), 500)))

    # ------------------------------------------------------------------ keep awake
    def keep_awake(self, sut_id, every_sec=60, hours=2):
        """Move the pointer one step and back now and then, for a limited time.
        sut_id None stops it. Not remembered across a restart on purpose: a
        forgotten one would spoil a later sleep test."""
        with self._lock:
            old, self._awake = self._awake, None
            if old:
                self._event(old["sut_id"], "kvm.awake_stop", {"moves": old["moves"]})
            if sut_id is not None:
                self.permissions.require(sut_id, "console_hid")
                now = time.monotonic()
                self._awake = {"sut_id": sut_id, "every": every_sec, "until": now + hours * 3600,
                               "next": now, "moves": 0}
                self._event(sut_id, "kvm.awake_start", {"every_sec": every_sec, "hours": hours})
            return self.status()

    def _awake_step(self):
        a, now = self._awake, time.monotonic()
        if a is None:
            return
        try:
            self.permissions.require(a["sut_id"], "console_hid")
        except ToolError:
            a["until"] = 0
        if now >= a["until"]:
            self.keep_awake(None)
        elif now >= a["next"]:
            # Someone is using it: that keeps the target awake already.
            if self.state.held() or now - max(self._last_input, self._last_ai) < min(a["every"], 30):
                return
            a["next"] = now + a["every"]
            self.state.mouse_nudge(1, 0)
            self.state.mouse_nudge(-1, 0)
            a["moves"] += 1

    # ------------------------------------------------------------------ safety
    def _watchdog(self):
        while not self._stop.wait(0.5):
            try:
                with self._lock:
                    if (self.state.held() and self._session is not None
                            and time.monotonic() - self._last_input > STALE_RELEASE_SEC):
                        self.state.release_all()
                        self._event(self._session["sut_id"], "kvm.auto_release",
                                    {"idle_sec": STALE_RELEASE_SEC})
                    self._awake_step()
            except Exception:  # noqa: BLE001 - the watchdog must never die
                pass

    def close(self):
        self._stop.set()
        try:
            self.stop("shutdown")
        except Exception:  # noqa: BLE001
            pass
        self.backend.close()


# hid_actions entries: allowed fields, with (min, max) where it is an integer.
ACTION_FIELDS = {
    "text": {"text": None, "speed": None, "interval_ms": (0, 1000)},
    "key": {"keys": None, "repeat": (1, 50), "interval_ms": (0, 5000)},
    "mouse": {"x": (0, 4095), "y": (0, 4095), "dx": (-2048, 2048), "dy": (-2048, 2048),
              "button": None, "action": None, "wheel": (-127, 127), "rel": None},
    "wait": {"ms": (0, 5000)},
}


def _pace(due, step):
    """Wait until ``due``; return when the next report may start."""
    now = time.monotonic()
    if due > now:
        time.sleep(due - now)
        now = time.monotonic()
    return now + step


def _nudge(v):
    return max(-MAX_NUDGE, min(MAX_NUDGE, int(v)))


def _num(ev, key):
    v = ev.get(key, 0)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError("INVALID_REQUEST", f"event 欄位 {key} 必須是數字。")
    return v
