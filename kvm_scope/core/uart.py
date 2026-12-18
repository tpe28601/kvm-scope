"""UART device enumeration and port opening on top of the vendored pyserial.

Design notes:
- No active "busy probe": opening a port toggles DTR/RTS, which can reset
  target boards wired through auto-reset circuits. The daemon only reports
  ports it holds itself; a third-party owner surfaces as PORT_BUSY when a
  real open is attempted.
- DTR/RTS are kept de-asserted unless explicitly requested.
- Device re-identification: adapters are keyed by USB VID/PID/serial (with the
  bus location as fallback), so a re-plug that changes the COM number can
  still be matched back to the same SUT binding.
"""

from dataclasses import dataclass, field
import re
import sys
from pathlib import Path

from .errors import ToolError

VENDOR = Path(__file__).resolve().parents[2] / "vendor"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

import serial  # noqa: E402  (vendored pyserial 3.5)
from serial.tools import list_ports  # noqa: E402

PARITIES = {"none": serial.PARITY_NONE, "even": serial.PARITY_EVEN, "odd": serial.PARITY_ODD,
            "mark": serial.PARITY_MARK, "space": serial.PARITY_SPACE}
DATABITS = (5, 6, 7, 8)
STOPBITS = (1, 1.5, 2)
FLOWS = ("xonxoff", "rtscts", "dsrdtr")


@dataclass
class PortConfig:
    device: str
    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "none"
    stopbits: float = 1
    flow: tuple = ()
    # Explicit URL (loop:// etc.) for tests; device stays the display name.
    url: str | None = None
    keep_dtr: bool = False
    keep_rts: bool = False

    def validate(self):
        if self.url is not None:
            # Local test transport only. alt://importable URLs are a code-loading
            # surface and must never be reachable from external (API/MCP) input.
            if self.url != "loop://":
                raise ToolError("INVALID_SERIAL_CONFIG",
                                f"僅接受 loop:// 作為測試 URL，收到 {self.url!r}")
        if not (isinstance(self.baudrate, int) and 300 <= self.baudrate <= 4_000_000):
            raise ToolError("INVALID_SERIAL_CONFIG", f"不支援的鮑率：{self.baudrate}")
        if self.bytesize not in DATABITS:
            raise ToolError("INVALID_SERIAL_CONFIG", f"data bits 必須是 {DATABITS}，收到 {self.bytesize}")
        if self.parity not in PARITIES:
            raise ToolError("INVALID_SERIAL_CONFIG", f"parity 必須是 {sorted(PARITIES)}，收到 {self.parity!r}")
        if self.stopbits not in STOPBITS:
            raise ToolError("INVALID_SERIAL_CONFIG", f"stop bits 必須是 {STOPBITS}，收到 {self.stopbits}")
        unknown = [name for name in self.flow if name not in FLOWS]
        if unknown:
            raise ToolError("INVALID_SERIAL_CONFIG", f"未知的流控選項：{unknown}")


_HWID_SHAPES = (
    # pyserial hwid: "USB VID:PID=0403:6001 SER=AJ00B8IKA LOCATION=1-2:x"
    (re.compile(r"VID:PID=([0-9A-Fa-f]{4}):([0-9A-Fa-f]{4})"), re.compile(r"SER=([^+\\\s]+)")),
    # Windows DeviceID style: "USB\VID_0403&PID_6001+SERIAL=..."
    (re.compile(r"VID_([0-9A-Fa-f]{4}).*?PID_([0-9A-Fa-f]{4})"), re.compile(r"SERIAL=([^+\\\s]+)")),
)


def _key_parts(hwid):
    hwid = hwid or ""
    for vid_pid_re, sn_re in _HWID_SHAPES:
        m = vid_pid_re.search(hwid)
        if m:
            sn = sn_re.search(hwid)
            return m.group(1).lower(), m.group(2).lower(), sn.group(1) if sn else None
    return None, None, None


def device_key(info):
    """Stable identity for re-identification after a re-plug."""
    vid, pid, sn = _key_parts(info.hwid)
    if vid and pid and sn:
        return f"vid:{vid}-pid:{pid}-sn:{sn}"
    if vid and pid and info.location:
        return f"vid:{vid}-pid:{pid}-loc:{info.location}"
    if vid and pid:
        return f"vid:{vid}-pid:{pid}"
    return f"hwid:{(info.hwid or info.device).lower()}"


def list_ports_info(owned=()):
    """All serial ports, marked with whether this daemon already holds them."""
    owned = set(owned)
    rows = []
    for info in sorted(list_ports.comports(), key=lambda item: item.device):
        vid, pid, sn = _key_parts(info.hwid)
        rows.append({"device": info.device, "description": info.description or "",
                     "hwid": info.hwid or "", "vid": vid.upper() if vid else None,
                     "pid": pid.upper() if pid else None, "serial": sn,
                     "key": device_key(info), "open_by_us": info.device in owned})
    return rows


def resolve_device(key, ports=None):
    """Map a stable device key back to the current COM number, or None."""
    for row in (ports if ports is not None else list_ports_info()):
        if row["key"] == key:
            return row["device"]
    return None


def open_port(config: PortConfig):
    config.validate()
    target = config.url or config.device
    kwargs = {"baudrate": config.baudrate, "bytesize": config.bytesize,
              "parity": PARITIES[config.parity], "stopbits": config.stopbits,
              "xonxoff": "xonxoff" in config.flow, "rtscts": "rtscts" in config.flow,
              "dsrdtr": "dsrdtr" in config.flow, "timeout": 0.5, "write_timeout": 2.0}
    try:
        port = serial.serial_for_url(target, **kwargs)
    except serial.SerialException as exc:
        text = str(exc)
        if "Access is denied" in text or "PermissionError" in text or "being used" in text:
            raise ToolError("PORT_BUSY", f"{config.device} 已被其他程式占用，關閉它後再試。", 409) from exc
        if "FileNotFoundError" in text or "could not open" in text.lower() or "找不到" in text:
            raise ToolError("PORT_NOT_FOUND", f"找不到埠 {config.device}（可能已拔出或型號不同）。", 404) from exc
        raise ToolError("PORT_OPEN_FAILED", f"開啟 {config.device} 失敗：{text}", 500) from exc
    # Keep control lines de-asserted unless the caller asked otherwise; DTR/RTS
    # pulses have been known to reset boards with auto-reset wiring.
    try:
        if not config.keep_dtr:
            port.dtr = False
        if not config.keep_rts:
            port.rts = False
    except serial.SerialException:
        pass  # virtual backends may not expose the lines
    return port
