"""Small file helpers for the entry points (daemon / CLI / MCP).

Core state handling lives in bios_automation.core.storage; this module only
covers daemon-level files (tool.json, listener.json).
"""

import json
import os
import tempfile
from pathlib import Path

from .core.errors import ToolError  # re-exported so entry points import one place

__all__ = ["ToolError", "read_json", "write_json", "atomic_write_json"]


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        if default is None:
            raise ToolError("FILE_NOT_FOUND", f"找不到檔案：{path}", 404)
        return default
    except (OSError, ValueError) as exc:
        if default is None:
            raise ToolError("BAD_JSON_FILE", f"無法讀取 JSON：{path}（{exc}）", 5) from exc
        return default


def atomic_write_json(path, payload):
    """Unique temp name + os.replace so concurrent writers never clobber."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(name, path)
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


# Convenience alias (Dev-Toolbox convention name).
write_json = atomic_write_json
