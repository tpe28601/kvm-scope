"""Small file helpers for the entry points (daemon / CLI / MCP).

Core state handling lives in bios_automation.core.storage; this module only
covers daemon-level files (tool.json, listener.json).
"""

import json
import os
import tempfile
from pathlib import Path

from .core.errors import ToolError  # re-exported so entry points import one place

__all__ = ["ToolError", "read_json", "write_json", "atomic_write_json", "acquire_instance_lock"]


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


def acquire_instance_lock(root):
    """One Core Service per data folder.

    A second daemon on the same folder would mark the first one's running
    captures interrupted (startup recovery) and overwrite listener.json, so
    startup takes an exclusive OS lock that lives as long as the process (the
    OS drops it on any exit, crash included). Returns the open handle; keep a
    reference to it. Raises ToolError ALREADY_RUNNING (exit 5) when taken.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    fh = open(root / "daemon.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        info = read_json(root / "listener.json", {})
        where = info.get("url") or "（啟動中）"
        err = ToolError("ALREADY_RUNNING",
                        f"Core Service 已在 {where} 運行（pid {info.get('pid', '?')}），"
                        f"同一資料夾只能有一個。", 409)
        err.exit_code = 5  # TOOL-SPEC: environment not usable
        raise err from None
    return fh
