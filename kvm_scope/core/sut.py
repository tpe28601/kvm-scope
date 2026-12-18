"""Unified SUT registry: every SUT, its UART topology and port bindings.

All MCP / CLI / Web calls address hardware through a sut_id (plus session_id
once capturing). A SUT survives daemon restarts (persisted as one JSON file
per SUT) and re-identifies its adapters across re-plug via stable device keys
so the operator is not forced to re-register when Windows hands out a new COM
number.

Topologies (project requirement 2):
    log_only       one wire, capture only (no console channel)
    shared_uart    one wire shared by debug output and console (bidirectional)
    separate_uart  dedicated log port + dedicated console port
    kvm_only       no UART at all: HDMI capture plus CH9329 HID injection

kvm_only exists because a bench can be wired for picture and keyboard before
the debug wire lands, and the HID path does not need a serial port. Such a SUT
carries no port bindings, so log and console channels both report unavailable;
the console_hid permission still gates injection and still needs a local grant.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time

from . import bios_guard, uart, wol
from .errors import ToolError
from .names import check_sut_id
from .permissions import LEVELS

TOPOLOGIES = ("log_only", "shared_uart", "separate_uart", "kvm_only")
NO_UART = ("kvm_only",)          # topologies that carry no port bindings at all


def has_console(topology) -> bool:
    """Whether this topology can carry console bytes at all.

    log_only is capture-only and kvm_only has no wire whatsoever, so both point
    the caller at the HID path instead of a console TX that cannot land.
    """
    return topology not in NO_UART and topology != "log_only"
DEFAULT_SERIAL = {"baudrate": 115200, "bytesize": 8, "parity": "none", "stopbits": 1, "flow": []}


def _validate_serial(cfg: dict) -> dict:
    merged = dict(DEFAULT_SERIAL)
    merged.update({k: v for k, v in cfg.items()
                   if k in ("baudrate", "bytesize", "parity", "stopbits", "flow")})
    merged["flow"] = tuple(merged.get("flow") or ())
    uart.PortConfig(device="RESERVE", baudrate=merged["baudrate"], bytesize=merged["bytesize"],
                    parity=merged["parity"], stopbits=merged["stopbits"],
                    flow=merged["flow"]).validate()
    merged["flow"] = list(merged["flow"])
    return merged


def _move_old_folder(root, suts_dir):
    """0.7.0 and older kept the machines in duts/. Move it once, after a copy
    to backup/ so the old records are still there if something goes wrong."""
    old = os.path.join(root, "duts")
    if not os.path.isdir(old) or os.path.exists(suts_dir):
        return
    backup = os.path.join(root, "backup", "duts-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    shutil.copytree(old, backup)
    os.replace(old, suts_dir)


class SutManager:
    def __init__(self, storage, capture, permissions):
        self.storage = storage
        self.capture = capture
        self.permissions = permissions
        self.suts_dir = os.path.join(str(storage.root), "suts")
        _move_old_folder(str(storage.root), self.suts_dir)
        os.makedirs(self.suts_dir, exist_ok=True)
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ----- persistence -----
    def _path(self, sut_id):
        return os.path.join(self.suts_dir, f"{sut_id}.json")

    def _load_disk(self, sut_id):
        try:
            with open(self._path(sut_id), encoding="utf-8") as fh:
                meta = json.load(fh)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None
        if isinstance(meta, dict) and "dut_id" in meta:  # written by 0.7.0 and older
            meta.setdefault("sut_id", meta.pop("dut_id"))
        return meta

    def _save_disk(self, meta):
        meta["updated_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tmp = self._path(meta["sut_id"]) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self._path(meta["sut_id"]))
        with self._lock:
            self._cache[meta["sut_id"]] = meta
        return meta

    # ----- CRUD -----
    def register(self, sut_id, name, topology, ports, permission="readonly", note="") -> dict:
        check_sut_id(sut_id)
        if sut_id == "mcp":
            # Reserved: the MCP server audits global tool calls to this pseudo-SUT
            # timeline; a real SUT with the same id would mix its events in there.
            raise ToolError("INVALID_REQUEST", 'sut_id "mcp" 保留給全域工具審計，請換一個名字。')
        if topology not in TOPOLOGIES:
            raise ToolError("INVALID_REQUEST", f"topology 必須是 {TOPOLOGIES}，收到 {topology!r}")
        if permission not in LEVELS:
            raise ToolError("INVALID_REQUEST", f"權限等級必須是 {LEVELS}，收到 {permission!r}")
        if self._load_disk(sut_id) is not None:
            raise ToolError("SUT_EXISTS", f"{sut_id} 已註冊；請改用更新或換一個 sut_id。", 409)
        bindings = self._normalize_ports(topology, ports)
        meta = {"sut_id": sut_id, "name": name or sut_id, "topology": topology,
                "permission": permission, "ports": bindings, "note": note,
                "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self._save_disk(meta)
        self.permissions.set_level(sut_id, permission)  # PermissionStore is the single truth
        self.storage.append_event(sut_id, "sut.registered",
                                  {"topology": topology, "ports": bindings, "permission": permission})
        return meta

    def update(self, sut_id, **changes) -> dict:
        meta = self.get(sut_id, live=False)
        for field in ("name", "note"):
            if changes.get(field) is not None:
                meta[field] = changes[field]
        if changes.get("mac") is not None:
            meta["mac"] = wol.parse_mac(changes["mac"])
        if changes.get("bios_guard") is not None:
            meta["bios_guard"] = {**meta.get("bios_guard", {}),
                                  **bios_guard.check_settings(changes["bios_guard"])}
        if changes.get("topology") is not None:
            if changes["topology"] not in TOPOLOGIES:
                raise ToolError("INVALID_REQUEST", f"topology 必須是 {TOPOLOGIES}。")
            meta["topology"] = changes["topology"]
        if changes.get("permission") is not None:
            if changes["permission"] not in LEVELS:
                raise ToolError("INVALID_REQUEST", f"權限等級必須是 {LEVELS}。")
            self.permissions.set_level(sut_id, changes["permission"])
            meta["permission"] = changes["permission"]
        # Always re-normalize ports against the final topology so a topology
        # switch cannot leave a stale console binding (e.g. separate -> shared).
        ports = changes.get("ports") if changes.get("ports") is not None else meta["ports"]
        if meta["topology"] != "separate_uart" and isinstance(ports, dict):
            ports = {**ports, "console": None}
        meta["ports"] = self._normalize_ports(meta["topology"], ports)
        self._save_disk(meta)
        self.storage.append_event(sut_id, "sut.updated", {"fields": list(changes)})
        return meta

    def remove(self, sut_id) -> dict:
        meta = self.get(sut_id, live=False)
        active = [r for r in self.capture.list_active()
                  if r["sut_id"] == sut_id and r["state"] not in ("stopped", "error")]
        if active:
            raise ToolError("SUT_BUSY", f"{sut_id} 仍有進行中的收集，先停止再移除。", 409)
        os.remove(self._path(sut_id))
        with self._lock:
            self._cache.pop(sut_id, None)
        self.storage.append_event(sut_id, "sut.removed", {})
        return meta

    def get(self, sut_id, live=True) -> dict:
        with self._lock:
            cached = self._cache.get(sut_id)
        meta = cached or self._load_disk(sut_id)
        if meta is None:
            raise ToolError("SUT_NOT_FOUND", f"未註冊的 sut_id：{sut_id}", 404)
        if not live:
            return dict(meta)
        return self._with_live(meta)

    def list(self) -> list[dict]:
        ids = set()
        for name in os.listdir(self.suts_dir):
            if name.endswith(".json"):
                ids.add(name[:-5])
        # One enumeration for the whole list: SetupAPI calls are expensive.
        ports = uart.list_ports_info(owned=self.capture.active_port_devices())
        owned = {row["device"] for row in ports if row.get("open_by_us")}
        out = []
        for sut_id in sorted(ids):
            meta = self.get(sut_id, live=False)
            live = dict(meta)
            live["ports"] = self._live_ports(meta, owned, ports=ports)
            live["effective_permission"] = self.permissions.level(sut_id)
            live["sessions"] = self.storage.list_sessions(sut_id)[-3:]
            out.append(live)
        return out

    # ----- port normalization + live resolution -----
    def _normalize_ports(self, topology, ports):
        ports = ports or {}
        if topology in NO_UART:
            # No wire to bind. Drop whatever a previous topology left behind so
            # switching log_only -> kvm_only is a legal move, not an error.
            return {"log": None, "console": None}
        # `not ports.get(...)` rather than `not in`: a SUT coming back from
        # kvm_only carries {"log": None}, which is just as unbound as a missing key.
        if not ports.get("log"):
            raise ToolError("INVALID_REQUEST", "至少要綁一個 log 埠。")
        log = self._normalize_binding(ports["log"], "log")
        console = None
        if topology == "separate_uart":
            if not ports.get("console"):
                raise ToolError("INVALID_REQUEST", "separate_uart 需要另外綁 console 埠。")
            console = self._normalize_binding(ports["console"], "console")
        elif "console" in ports and ports["console"]:
            # shared_uart / log_only reuse the log port; ignore a separate console binding
            raise ToolError("INVALID_REQUEST", f"{topology} 不應另外綁 console 埠。")
        return {"log": log, "console": console}

    def _normalize_binding(self, binding, role):
        if not isinstance(binding, dict):
            raise ToolError("INVALID_REQUEST", f"{role} 埠綁定必須是物件。")
        serial = _validate_serial(binding.get("serial", {}))
        key = binding.get("key")
        hint = binding.get("device_hint")
        if not key and not hint:
            raise ToolError("INVALID_REQUEST", f"{role} 埠需要 key 或 device_hint 之一。")
        return {"device_hint": hint, "key": key, "serial": serial}

    def _current_device(self, binding, ports=None):
        """Resolve the live COM number for a binding (key first, hint as fallback)."""
        device = uart.resolve_device(binding["key"], ports=ports) if binding.get("key") else None
        if device is None and binding.get("device_hint"):
            if ports is None:
                ports = uart.list_ports_info()
            if binding["device_hint"] in {row["device"] for row in ports}:
                device = binding["device_hint"]
        return device

    def _resolve_binding(self, binding, owned, ports=None):
        device = self._current_device(binding, ports)
        return {"configured_key": binding.get("key"), "device_hint": binding.get("device_hint"),
                "current_device": device, "present": device is not None,
                "open_by_us": device in owned if device else False, "serial": binding["serial"]}

    def _live_ports(self, meta, owned, ports=None):
        """Resolve both channels. A kvm_only SUT binds neither, which is valid."""
        def one(binding):
            return self._resolve_binding(binding, owned, ports=ports) if binding else None
        return {"log": one(meta["ports"].get("log")),
                "console": one(meta["ports"].get("console"))}

    def _with_live(self, meta):
        ports = uart.list_ports_info(owned=self.capture.active_port_devices())
        owned = {row["device"] for row in ports if row.get("open_by_us")}
        live = dict(meta)
        live["ports"] = self._live_ports(meta, owned, ports=ports)
        live["effective_permission"] = self.permissions.level(meta["sut_id"])
        live["sessions"] = self.storage.list_sessions(meta["sut_id"])[-3:]
        return live

    # ----- capture helpers (topology aware) -----
    def open_log(self, sut_id):
        """Return (port_factory, port_info) for the SUT's log channel."""
        meta = self.get(sut_id, live=False)
        log = meta["ports"]["log"]
        if log is None:
            raise ToolError("TOPOLOGY_NO_LOG",
                            f"{sut_id} 是 {meta['topology']} 拓撲，沒有 log 埠可收。", 409)
        return self._factory_for(log, role="log")

    def open_console(self, sut_id):
        """Return (port_factory, port_info) for the console channel (shared or separate)."""
        meta = self.get(sut_id, live=False)
        if meta["topology"] == "log_only":
            raise ToolError("TOPOLOGY_NO_CONSOLE",
                            f"{sut_id} 是 log_only 拓撲，沒有 console 通道。", 409)
        binding = meta["ports"]["console"] or meta["ports"]["log"]
        if binding is None:  # kvm_only: no wire at all to borrow
            raise ToolError("TOPOLOGY_NO_CONSOLE",
                            f"{sut_id} 是 {meta['topology']} 拓撲，沒有 console 通道。", 409)
        return self._factory_for(binding, role="console")

    def _factory_for(self, binding, role):
        info = self._resolve_binding(binding, self.capture.active_port_devices())
        if not info["present"]:
            raise ToolError("PORT_NOT_FOUND",
                            f"{role} 埠未偵測到（key={binding.get('key')}, "
                            f"上次={binding.get('device_hint')}）；請確認接線。", 404)
        serial = binding["serial"]

        def factory():
            # Re-resolve on every (re)connect: Windows may hand out a new COM
            # number after re-plug; the device key is the stable identity.
            device = self._current_device(binding) or info["current_device"]
            cfg = uart.PortConfig(device=device, baudrate=serial["baudrate"],
                                  bytesize=serial["bytesize"], parity=serial["parity"],
                                  stopbits=serial["stopbits"], flow=tuple(serial["flow"]))
            return uart.open_port(cfg)

        return factory, {"device": info["current_device"], "key": binding.get("key"),
                         "serial": serial, "role": role}
