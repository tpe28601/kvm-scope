"""Key combos an operator saved for the key panel ("我的").

Stored once per PC in ``key_combos.json`` and shared by every SUT. The whole
list is written at once, so its order is the order of the buttons.

Each combo: ``{"id", "label", "keys", "codes", "press", "seconds"}``
    keys     what the operator picked, e.g. "Ctrl+Alt+F1" (hid.parse_combo)
    codes    the key codes the page sends, worked out here
    press    "panel": follow the panel's press mode
             "hold": hold the keys for ``seconds``
             "repeat": press again and again for ``seconds`` (F2 while booting)
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from . import hid
from .errors import ToolError
from .storage import _atomic_write

MAX_COMBOS = 30
MAX_KEYS = 6
MAX_LABEL = 24
PRESS = ("panel", "hold", "repeat")
MAX_SECONDS = 30


def check(raw):
    """One combo from the page -> the stored form, or INVALID_REQUEST."""
    if not isinstance(raw, dict):
        raise ToolError("INVALID_REQUEST", "每個組合鍵必須是物件。")
    keys = raw.get("keys")
    codes = hid.parse_combo(keys)
    if len(codes) > MAX_KEYS:
        raise ToolError("INVALID_REQUEST", f"一個組合鍵最多 {MAX_KEYS} 個鍵。")
    if len(set(codes)) != len(codes):
        raise ToolError("INVALID_REQUEST", f"組合鍵裡有重複的鍵：{keys}")
    label = raw.get("label")
    label = label.strip() if isinstance(label, str) else ""
    if len(label) > MAX_LABEL:
        raise ToolError("INVALID_REQUEST", f"名稱最多 {MAX_LABEL} 個字。")
    press = raw.get("press", "panel")
    if press not in PRESS:
        raise ToolError("INVALID_REQUEST", "press 必須是 panel、hold 或 repeat。")
    seconds = raw.get("seconds", 0 if press == "panel" else 3)
    if press != "panel":
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
                or not 0.5 <= seconds <= MAX_SECONDS:
            raise ToolError("INVALID_REQUEST", f"seconds 必須在 0.5 到 {MAX_SECONDS} 之間。")
        seconds = round(float(seconds), 1)
    else:
        seconds = 0
    cid = raw.get("id")
    if not isinstance(cid, str) or not cid.isalnum() or len(cid) > 32:
        cid = uuid.uuid4().hex[:12]
    return {"id": cid, "label": label or keys.strip(), "keys": keys.strip(), "codes": codes,
            "press": press, "seconds": seconds}


class KeyCombos:
    def __init__(self, root):
        self.path = Path(root) / "key_combos.json"
        self._lock = threading.Lock()

    def list(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for raw in data.get("combos", []) if isinstance(data, dict) else []:
            try:
                out.append(check(raw))
            except ToolError:
                continue   # a hand-edited bad entry is skipped, not fatal
        return out

    def save(self, combos):
        if not isinstance(combos, list) or len(combos) > MAX_COMBOS:
            raise ToolError("INVALID_REQUEST", f"combos 必須是陣列，最多 {MAX_COMBOS} 個。")
        items = [check(c) for c in combos]
        ids = [c["id"] for c in items]
        if len(set(ids)) != len(ids):
            raise ToolError("INVALID_REQUEST", "組合鍵的 id 重複。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.path, {"combos": items}, self._lock)
        return items
