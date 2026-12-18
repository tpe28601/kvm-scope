"""Which HID backend the daemon drives (K2): ``<data root>/hid.json``.

Saving applies at once: the service ends any running session, closes the old
port and builds the new backend (``Service.hid_config_save``).

    { "backend": "ch9329", "port": "vid:1a86-pid:7523-sn:...", "baud": 9600 }

``port`` takes a COM name or, better, a stable ``uart.device_key`` so a re-plug
that changes the COM number still resolves (same rule as SUT port bindings).
``save()`` turns a COM name into that key when the adapter has a serial number.

Environment overrides win over the file, which keeps a one-off bench run or a
test possible without touching persisted state: ``BIOS_AUTOMATION_HID``,
``BIOS_AUTOMATION_HID_PORT``, ``BIOS_AUTOMATION_HID_BAUD``.

Opening real hardware is allowed to fail: ``Ch9329`` then reports why and keeps
retrying, so the daemon still starts and plugging the module in later is enough.
Only a setting that cannot be used at all falls back to ``FakeHid`` with a note.
"""

from __future__ import annotations

import json
import os
import threading

from . import ch9329 as ch9329_mod
from . import hid
from .errors import ToolError
from .storage import _atomic_write
from .uart import list_ports_info

BACKENDS = ("fake", "ch9329")
ENV_BACKEND = "BIOS_AUTOMATION_HID"
ENV_PORT = "BIOS_AUTOMATION_HID_PORT"
ENV_BAUD = "BIOS_AUTOMATION_HID_BAUD"


def _stable_port(port):
    """COM name -> device key when the adapter has a serial number. Without one
    the key depends on the USB socket, and the COM name is no worse."""
    if not port:
        return port
    for row in list_ports_info():
        if row["device"].upper() == port.upper() and "-sn:" in row["key"]:
            return row["key"]
    return port


class HidConfig:
    def __init__(self, root, env=None):
        self.path = root / "hid.json" if root is not None else None
        self.env = os.environ if env is None else env
        self._lock = threading.Lock()
        self.note = None       # why the configured backend is not in use, if any
        self._load_error = None
        self.requested = dict(backend="fake", port=None, baud=ch9329_mod.DEFAULT_BAUD)

    # ------------------------------------------------------------------ loading
    def load(self):
        cfg = {"backend": "fake", "port": None, "baud": ch9329_mod.DEFAULT_BAUD}
        stored = {}
        self._load_error = None
        if self.path is not None and self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError) as exc:
                self._load_error = f"hid.json 讀取失敗（改用 fake）：{exc}"
                stored = {}
        for key in ("backend", "port"):
            if stored.get(key) is not None:
                cfg[key] = stored[key]
        if stored.get("baud") is not None:
            cfg["baud"] = stored["baud"]
        cfg["backend"] = (self.env.get(ENV_BACKEND) or cfg["backend"] or "fake").strip().lower()
        cfg["port"] = self.env.get(ENV_PORT) or cfg["port"]
        if self.env.get(ENV_BAUD):
            cfg["baud"] = self.env[ENV_BAUD]
        self.requested = self._validated(cfg)
        return dict(self.requested)

    def _validated(self, cfg):
        backend = cfg["backend"]
        if backend not in BACKENDS:
            raise ToolError("HID_BACKEND_UNKNOWN",
                            f"未知的 HID 後端：{backend!r}（可用：{', '.join(BACKENDS)}）。")
        try:
            baud = int(cfg["baud"])
        except (TypeError, ValueError) as exc:
            raise ToolError("HID_BAUD_INVALID", f"鮑率必須是整數：{cfg['baud']!r}") from exc
        if not 1200 <= baud <= 2_000_000:
            raise ToolError("HID_BAUD_INVALID", f"鮑率超出範圍：{baud}")
        port = cfg["port"]
        return {"backend": backend, "port": port.strip() if port else None, "baud": baud}

    # ------------------------------------------------------------------ saving
    def save(self, backend=None, port=None, baud=None):
        """Persist a change and return the new config."""
        current = self.load()
        merged = self._validated({"backend": backend or current["backend"],
                                  "port": port if port is not None else current["port"],
                                  "baud": baud or current["baud"]})
        if merged["backend"] == "ch9329" and not merged["port"]:
            raise ToolError("HID_PORT_REQUIRED", "使用 ch9329 必須指定序列埠（COM 名稱或裝置鍵）。")
        if self.path is None:
            raise ToolError("HID_CONFIG_NOWRITE", "目前沒有資料根目錄，無法儲存 HID 設定。", 500)
        merged["port"] = _stable_port(merged["port"])
        _atomic_write(self.path, merged, self._lock)
        self.requested = merged
        return {"config": merged}

    # ------------------------------------------------------------------ building
    def build(self):
        """Return ``(backend, note)``; never raises, so the daemon always starts."""
        try:
            cfg = self.load()
        except ToolError as exc:  # a bad hid.json must not stop UART capture
            self.note = f"{exc.message}（已改用 fake）"
            return hid.FakeHid(), self.note
        self.note = self._load_error
        if cfg["backend"] == "fake":
            return hid.FakeHid(), self.note
        if not cfg["port"]:
            self.note = "設定要使用 ch9329 但未指定序列埠，已改用 fake。"
            return hid.FakeHid(), self.note
        try:
            return ch9329_mod.Ch9329(cfg["port"], baud=cfg["baud"]), None
        except ToolError as exc:
            self.note = f"CH9329 開啟失敗（已改用 fake）：{exc.message}"
            return hid.FakeHid(), self.note
        except Exception as exc:  # noqa: BLE001 - a wedged driver must not stop the daemon
            self.note = f"CH9329 開啟失敗（已改用 fake）：{exc}"
            return hid.FakeHid(), self.note

    def as_dict(self):
        return {"requested": dict(self.requested), "note": self.note}
