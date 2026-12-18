"""Four-level permission model enforced by the Core Service.

Levels (increasing capability):

    readonly     observe/capture/log query only (default)
    console_hid  may send Console TX bytes / inject HID (later)
    power        may toggle power / reset the SUT (later)
    flash        may flash BIOS images (later)

Grants live in a single local file (`permissions.json`) next to the data root.
Only a *local* operator through the Web UI / CLI (or editing the file) can
raise a level; MCP tools can read status but are never given a grant/raise
tool, so an AI agent cannot escalate itself. Every check that fails raises
PERMISSION_DENIED and is expected to be written to the Event Timeline.
"""

from __future__ import annotations

import json
import os
import threading

from .errors import ToolError

LEVELS = ("readonly", "console_hid", "power", "flash")
_RANK = {name: i for i, name in enumerate(LEVELS)}


def at_least(granted: str, required: str) -> bool:
    return _RANK.get(granted, 0) >= _RANK.get(required, 0)


class PermissionStore:
    def __init__(self, data_root):
        self.path = os.path.join(str(data_root), "permissions.json")
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}

    def level(self, sut_id: str) -> str:
        raw = self._read().get(sut_id, "readonly")
        return raw if raw in _RANK else "readonly"

    def set_level(self, sut_id: str, level: str, actor: str = "local") -> str:
        """Local-operator only. Callers from MCP must not reach this."""
        if level not in _RANK:
            raise ToolError("INVALID_REQUEST", f"未知權限等級：{level!r}")
        with self._lock:
            data = self._read()
            data[sut_id] = level
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        return level

    def require(self, sut_id: str, required: str) -> str:
        granted = self.level(sut_id)
        if not at_least(granted, required):
            raise ToolError("PERMISSION_DENIED",
                            f"{sut_id} 目前權限為 {granted}，此操作需要 {required}；"
                            "請由本機操作者在 Web UI／CLI 明確授權。", 403)
        return granted
