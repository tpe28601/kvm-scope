"""Wake-on-LAN: one "magic packet" to every network this computer is on."""

from __future__ import annotations

import re
import socket

from .errors import ToolError

PORT = 9
REPEAT = 3


def parse_mac(text):
    """'00-11-22-aa-bb-cc' and the like -> '00:11:22:AA:BB:CC'; '' stays ''."""
    text = (text or "").strip()
    if not text:
        return ""
    digits = re.sub(r"[\s:.\-]", "", text).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        raise ToolError("INVALID_REQUEST", "網卡 MAC 要 12 個十六進位數字，例如 00:11:22:33:44:55。")
    if digits == "0" * 12 or int(digits[:2], 16) & 1:
        raise ToolError("INVALID_REQUEST", "這不是一張網卡的 MAC，請再確認。")
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def local_addresses():
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({row[4][0] for row in rows} - {"127.0.0.1"})


def send(mac, addresses=None):
    """A broadcast leaves through one network card only, so each one is asked in turn."""
    data, sent = packet(mac), []
    for address in local_addresses() if addresses is None else addresses:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((address, 0))
                for _ in range(REPEAT):
                    sock.sendto(data, ("255.255.255.255", PORT))
            sent.append(address)
        except OSError:
            continue
    if not sent:
        raise ToolError("WAKE_FAILED", "喚醒封包送不出去：這台電腦沒有可用的網路。", 502)
    return sent
