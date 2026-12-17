"""K2 helper: change the CH9329's UART baud rate without bricking it.

Why 115200 is worth discussing (measured on the bench, 2026-12-17):
  * 9600 8N1 costs 1.04 ms per byte, so one 13-byte absolute-pointer report takes
    13.5 ms and the wire tops out at ~74 reports/s. Dragging the cursor sent 3833
    move events, 155 reached the wire, 3678 were coalesced, ``errors: 0``: the
    link was saturated, which is what "the cursor does not follow the hand" is.
    A keystroke (press + release, both wait for the chip) costs ~50 ms.
  * At 115200 the same report costs 1.1 ms, so the wire stops being the bottleneck
    and the 60 fps display becomes it.
  * The ~70 ms the capture card adds (HDMI in -> USB out) is NOT affected: MJPG and
    NV12 measured identically (79 ms vs 80 ms end to end).

Why this is a tool and not a five-line script:
  * CH9329 stores the setting in the chip (it survives power loss) and answers ONLY
    at the rate it was last programmed for -- GET_INFO answered at 9600 and at
    nothing between 19200 and 115200, so there is no auto-detect to rescue a bad
    write.
  * So: read the whole 50-byte parameter block, save it to disk BEFORE writing,
    patch the 4 baud bytes only, then read back at the new rate to verify. Every
    failure path prints the revert command with the saved file already filled in.
  * Writing is opt-in: without ``--yes`` nothing is sent but read-only queries.

Usage (the daemon holds COM10; ``--stop-daemon`` stops it for you, bring it back
with Run-Service.bat afterwards):
    python tools/ch9329_baud.py show
    python tools/ch9329_baud.py plan --baud 115200
    python tools/ch9329_baud.py apply --baud 115200 --yes --stop-daemon
    python tools/ch9329_baud.py revert --from "%LOCALAPPDATA%\\DevToolbox\\bios-automation\\ch9329-params-....json" --yes
    python tools/ch9329_baud.py scan

Layout, runbook and recovery: docs/ch9329-baud.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from bios_automation.core.ch9329 import (CMD_GET_INFO, CMD_MS_ABS, ChipInfo,  # noqa: E402
                                         error_text, is_error, parse_response)
from bios_automation.core.errors import ToolError  # noqa: E402
from bios_automation.core.hid import ch9329_frame, mouse_abs_report  # noqa: E402
from bios_automation.core.hidconfig import HidConfig  # noqa: E402
from bios_automation.core.uart import PortConfig, open_port, resolve_device  # noqa: E402

CMD_GET_PARA_CFG = 0x08
CMD_SET_PARA_CFG = 0x09
CMD_RESET = 0x0F
SUCCESS_BIT = 0x80

# Parameter block as returned by GET_PARA_CFG (0x08), 50 bytes, from our chip
# (firmware V3.4) on 2026-12-17:
#   80 80 00 00 00 25 80 08 00 00 03 86 1a 29 e1 00 00 00 01 00 0d 00 ... 00
#   ^work ^serial      ^baud = 0x00002580 = 9600, big endian    ^VID 0x1A86 (LE)
#                                                                 ^PID 0xE129 (LE)
# VID/PID at 11..14 little endian is the same offset One-KVM's driver uses
# (PARAM_CFG_VID_PID_OFFSET = 11), which pins the block down; the 4-byte window at
# offset 3 is the only place in the block that reads as the 9600 the port actually
# runs at. 115200 = 0x0001C200, so applying it rewrites bytes 4..6 and leaves byte
# 3 at 0x00 -- i.e. three bytes change, nothing else moves.
PARAM_LEN = 50
BAUD_OFFSET = 3
BAUD_WIDTH = 4
VID_OFFSET = 11
WCH_VID = 0x1A86
WORK_MODES = (0x00, 0x01, 0x02, 0x03, 0x80, 0x81, 0x82, 0x83)
SERIAL_MODES = (0x00, 0x01, 0x02, 0x80, 0x81, 0x82)
SUPPORTED_BAUDS = (9600, 19200, 38400, 57600, 115200)


# ----------------------------------------------------------------------- pure logic
def decode_params(raw):
    """Interpret a 50-byte parameter block; refuse anything that is not one."""
    raw = bytes(raw)
    if len(raw) != PARAM_LEN:
        raise ToolError("CH9329_CFG_LEN", f"參數區應為 {PARAM_LEN} bytes，收到 {len(raw)} bytes。")
    work, serial_mode = raw[0], raw[1]
    if work not in WORK_MODES or serial_mode not in SERIAL_MODES:
        raise ToolError("CH9329_CFG_LAYOUT",
                        f"work_mode=0x{work:02X} serial_mode=0x{serial_mode:02X} 不在已知範圍，"
                        "代表讀到的不是參數區（晶片可能處於協定配置模式）。")
    baud = int.from_bytes(raw[BAUD_OFFSET:BAUD_OFFSET + BAUD_WIDTH], "big")
    return {
        "work_mode": work,
        "serial_mode": serial_mode,
        "baud": baud,
        "vendor_id": int.from_bytes(raw[VID_OFFSET:VID_OFFSET + 2], "little"),
        "product_id": int.from_bytes(raw[VID_OFFSET + 2:VID_OFFSET + 4], "little"),
        "raw": raw,
        "hex": raw.hex(" "),
    }


def patch_baud(raw, new_baud, expect_baud=None):
    """Return a copy of ``raw`` carrying ``new_baud``; only the baud bytes change."""
    if new_baud not in SUPPORTED_BAUDS:
        raise ToolError("CH9329_BAUD_UNSUPPORTED",
                        f"只允許 {SUPPORTED_BAUDS} 其中的鮑率，收到 {new_baud}。")
    current = decode_params(raw)
    if expect_baud is not None and current["baud"] != expect_baud:
        raise ToolError("CH9329_BAUD_MISMATCH",
                        f"晶片參數寫的是 {current['baud']}，與設定的 {expect_baud} 不同。"
                        "先用 scan 確認晶片實際速率，不要直接寫入。")
    out = bytearray(raw)
    out[BAUD_OFFSET:BAUD_OFFSET + BAUD_WIDTH] = int(new_baud).to_bytes(BAUD_WIDTH, "big")
    out = bytes(out)
    outside = [i for i in range(PARAM_LEN)
               if out[i] != raw[i] and not BAUD_OFFSET <= i < BAUD_OFFSET + BAUD_WIDTH]
    assert not outside, "patch_baud must never touch anything but the baud field"
    assert len(out) == PARAM_LEN
    return out


def byte_diff(old, new):
    """``(offset, before, after)`` for every differing byte."""
    return [(i, old[i], new[i]) for i in range(len(old)) if old[i] != new[i]]


# -------------------------------------------------------------------- chip access
class Chip:
    """Blocking CH9329 session on one port/baud: enough to read, write, poke."""

    def __init__(self, device, baud):
        self.device = device
        self.baud = int(baud)
        self._port = None

    def open(self):
        if self._port is None:
            self._port = open_port(PortConfig(device=self.device, baudrate=self.baud))
        return self

    def close(self):
        if self._port is not None:
            try:
                self._port.close()
            except Exception:  # noqa: BLE001 - closing must never mask the real result
                pass
            self._port = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *_exc):
        self.close()

    def xfer(self, cmd, payload=b"", wait=0.8):
        """Send one frame, return the reply payload; raise on an error reply."""
        self.open()
        port = self._port  # open() returns self; the serial port is _port
        try:
            port.reset_input_buffer()
        except Exception:  # noqa: BLE001 - not every transport implements it
            pass
        port.write(ch9329_frame(cmd, payload))
        carry = bytearray()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            waiting = getattr(port, "in_waiting", 0)
            if waiting:
                carry.extend(port.read(waiting))
                parsed = parse_response(bytes(carry))
                if parsed:
                    return self._checked(cmd, parsed[0], bytes(parsed[1]))
            else:
                time.sleep(0.004)
        parsed = parse_response(bytes(carry))
        if parsed:
            return self._checked(cmd, parsed[0], bytes(parsed[1]))
        raise ToolError("CH9329_NO_REPLY",
                        f"{self.baud} 鮑率下 {wait:.1f} 秒內晶片沒有回應"
                        f"（收到 {carry.hex(' ') or '無'}）")

    def _checked(self, sent_cmd, reply_cmd, payload):
        # Same rule as core/ch9329.py: only the 0xC0 flag means "chip said no"
        # (data[0] then carries the error code). A success payload is raw data, so
        # GET_INFO's first byte is the firmware version, not a status.
        if is_error(reply_cmd):
            raise ToolError("CH9329_CHIP_ERROR",
                            f"晶片回報錯誤：{error_text(payload[0] if payload else 0)}"
                            f"（指令 0x{sent_cmd:02X}）")
        if not reply_cmd & SUCCESS_BIT:
            raise ToolError("CH9329_BAD_REPLY",
                            f"回應旗狀異常：0x{reply_cmd:02X}（指令 0x{sent_cmd:02X}）")
        return payload

    # --- the queries this tool cares about --------------------------------
    def info(self, wait=0.8):
        return ChipInfo(self.xfer(CMD_GET_INFO, wait=wait))

    def read_params(self):
        return self.xfer(CMD_GET_PARA_CFG, wait=1.5)

    def write_params(self, block):
        return self.xfer(CMD_SET_PARA_CFG, block, wait=1.5)

    def reset_chip(self):
        try:
            self.xfer(CMD_RESET, wait=0.6)
        except ToolError:
            pass  # no reply usually means the baud already moved under us


def data_root():
    override = os.environ.get("BIOS_AUTOMATION_DATA")
    if override:
        return Path(override)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DevToolbox" / "bios-automation"


def resolve_port(name=None):
    """COM name from --port, else the daemon's hid.json (device key included)."""
    if name:
        return name, None
    root = data_root()
    cfg = HidConfig(root).load()
    if cfg["backend"] != "ch9329" or not cfg["port"]:
        raise ToolError("HID_NOT_CONFIGURED",
                        f"{root}\\hid.json 不是 ch9329 設定，請用 --port COMxx 指定。")
    return resolve_device(cfg["port"]) or cfg["port"], cfg


def save_block(device, block, note):
    """Keep the pre-write parameter block on disk; the revert path reads it back."""
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = root / f"ch9329-params-{stamp}.json"
    decoded = decode_params(block)
    path.write_text(json.dumps({
        "saved_utc": stamp,
        "device": device,
        "note": note,
        "block_hex": bytes(block).hex(" "),
        "baud": decoded["baud"],
        "vendor_id": decoded["vendor_id"],
        "product_id": decoded["product_id"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def stop_daemon():
    """POST /api/shutdown so the port is free; a no-op when nothing is listening."""
    try:
        url = json.loads((data_root() / "listener.json").read_text(encoding="utf-8"))["url"]
    except (OSError, ValueError, KeyError):
        print("（沒有 listener.json，視為 daemon 未在跑）")
        return
    request = urllib.request.Request(url + "/api/shutdown", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json",
                                              "X-Toolbox-Request": "1"})
    try:
        urllib.request.urlopen(request, timeout=10).read()
        print(f"已請 daemon 停止：{url}")
    except (urllib.error.URLError, OSError) as exc:
        print(f"（停止 daemon 失敗或本來就沒在跑：{exc}）")
        return
    for _ in range(40):
        time.sleep(0.25)
        try:
            urllib.request.urlopen(url + "/api/health", timeout=2).read()
        except Exception:  # noqa: BLE001 - any failure here means the port is ours
            print("daemon 已退出，序列埠已釋放。")
            return
    raise ToolError("DAEMON_STUCK", "daemon 在 10 秒內沒有退出，手動停止後再跑。", 409)


def scan_bauds(device, bauds=SUPPORTED_BAUDS):
    """Which rate does the chip answer at? This doubles as the brick-recovery probe."""
    found = []
    for baud in bauds:
        chip = Chip(device, baud)
        try:
            chip.open()
            info = chip.info(wait=0.5)
            print(f"  {baud:>7} → 有回應（韌體 {info.version}、USB 端"
                  f"{'已插入' if info.usb_connected else '未插入'}）")
            found.append((baud, info))
        except ToolError:
            print(f"  {baud:>7} → 無回應")
        except Exception as exc:  # noqa: BLE001 - a dead port is an expected answer here
            print(f"  {baud:>7} → 開埠失敗：{exc}")
        finally:
            chip.close()
    return found


def verify_at(device, baud, attempts=4):
    """Open at ``baud`` and confirm the parameter block says ``baud``."""
    for attempt in range(attempts):
        chip = Chip(device, baud)
        try:
            chip.open()
            chip.info()
            decoded = decode_params(chip.read_params())
            if decoded["baud"] == baud:
                print(f"  驗證：{device} @ {baud}，參數區 = {decoded['baud']} ✓")
                return True
            print(f"  驗證：{baud} 有回應，但參數區是 {decoded['baud']}")
            return False
        except ToolError:
            time.sleep(0.5 + attempt * 0.5)  # USB re-enumeration takes a moment
        finally:
            chip.close()
    return False


def smoke(chip, count):
    """Fire pointer reports (each waits for an ACK) and count chip errors."""
    ok = errs = 0
    started = time.perf_counter()
    try:
        for i in range(count):
            x = 200 + (i * 37) % 3600
            y = 200 + (i * 91) % 3600
            try:
                chip.xfer(CMD_MS_ABS, mouse_abs_report(0, x, y), wait=0.4)
                ok += 1
            except ToolError:
                errs += 1
    finally:
        chip.close()
    seconds = max(time.perf_counter() - started, 1e-6)
    print(f"  送出 {count} 條指標報表（每條等 ACK）：成功 {ok}、錯誤 {errs}、"
          f"{count / seconds:.1f} 條/秒")
    return errs == 0


# ------------------------------------------------------------------------- commands
def read_current(args):
    """Open at the known-good baud, say what the chip is, return ``(device, chip, decoded)``."""
    device, cfg = resolve_port(args.port)
    baud = args.baud_now or (cfg["baud"] if cfg else 9600)
    chip = Chip(device, baud).open()
    info = chip.info()
    print(f"埠 {device} @ {baud}：晶片在線，韌體 {info.version}、"
          f"USB 端{'已插入目標' if info.usb_connected else '未插入目標'}")
    decoded = decode_params(chip.read_params())
    print(f"參數區（{PARAM_LEN} bytes）：{decoded['hex']}")
    print(f"  work_mode=0x{decoded['work_mode']:02X} serial_mode=0x{decoded['serial_mode']:02X}"
          f" 鮑率欄位={decoded['baud']}"
          f" USB 描述符 VID=0x{decoded['vendor_id']:04X} PID=0x{decoded['product_id']:04X}")
    if decoded["vendor_id"] != WCH_VID:
        print(f"  注意：VID 不是 WCH 的 0x{WCH_VID:04X}，這塊晶片的描述符被改過。")
    if decoded["baud"] != baud:
        print(f"  注意：參數區寫的是 {decoded['baud']}，但埠是以 {baud} 溝通的。")
    return device, chip, decoded


def cmd_scan(args):
    device, _cfg = resolve_port(args.port)
    print(f"掃 {device} 的鮑率（只讀，不寫）：")
    found = scan_bauds(device)
    if not found:
        print("沒有任何鮑率回話。檢查接線與供電，或照 docs/ch9329-baud.md 的救援流程。")
        return 1
    print("在這些速率有回應：" + ", ".join(str(baud) for baud, _ in found))
    return 0


def cmd_show(args):
    _device, chip, _decoded = read_current(args)
    chip.close()
    return 0


def cmd_plan(args):
    _device, chip, decoded = read_current(args)
    chip.close()
    if decoded["baud"] == args.baud:
        print(f"已經是 {args.baud}，不需要寫入。")
        return 0
    new_block = patch_baud(decoded["raw"], args.baud, expect_baud=decoded["baud"])
    diff = byte_diff(decoded["raw"], new_block)
    print(f"\n計畫：{decoded['baud']} → {args.baud}")
    for offset, before, after in diff:
        print(f"  位址 {offset:>2}：0x{before:02X} → 0x{after:02X}")
    print(f"  其餘 {PARAM_LEN - len(diff)} bytes 逐位元組不變。")
    frame = ch9329_frame(CMD_SET_PARA_CFG, new_block)
    print(f"\n會送出的封包（{len(frame)} bytes，含 checksum）：\n  {frame.hex(' ')}")
    print("\n現在還沒有寫任何東西。確認後跑 apply --yes。")
    return 0


def cmd_apply(args):
    if not args.yes:
        raise ToolError("CONFIRM_REQUIRED",
                        "寫入會存進晶片、掉電保留。確認要改請加 --yes（先看 plan）。", 400)
    if args.stop_daemon:
        stop_daemon()
    device, chip, decoded = read_current(args)
    chip.close()
    if decoded["baud"] == args.baud:
        print(f"已經是 {args.baud}，不需要寫入。")
        return 0
    new_block = patch_baud(decoded["raw"], args.baud, expect_baud=decoded["baud"])
    saved = save_block(device, decoded["raw"], f"套用 {args.baud} 之前的原始參數")
    revert = f'python tools/ch9329_baud.py revert --from "{saved}" --yes --stop-daemon'
    print(f"\n原始參數已存檔：{saved}")
    print(f"復原指令：{revert}")

    print(f"\n寫入 {decoded['baud']} → {args.baud} ...")
    try:
        with Chip(device, decoded["baud"]) as port:
            port.write_params(new_block)
        print("  晶片已接受（ACK）。")
    except ToolError as exc:
        print(f"  寫入回應異常：{exc.message}")

    if not verify_at(device, args.baud):
        print(f"  {args.baud} 讀不到，回 {decoded['baud']} 看參數區...")
        stored = None
        try:
            with Chip(device, decoded["baud"]) as old:
                stored = decode_params(old.read_params())
        except ToolError as exc:
            print(f"  {decoded['baud']} 也讀不到：{exc.message}")
        if stored and stored["baud"] == args.baud:
            print("  參數區已是新值 → 送 RESET 讓它生效。")
            with Chip(device, decoded["baud"]) as old:
                old.reset_chip()
            time.sleep(1.5)
        elif stored:
            print(f"  參數區仍是 {stored['baud']} → 這版韌體在正常模式不接受寫入參數，"
                  "晶片維持原狀。")
            print("  docs/ch9329-baud.md 有協定配置模式的下一步。")
            return 3

    if not verify_at(device, args.baud):
        print("\n!! 新鮑率讀不到晶片。現在掃一次所有速率：")
        found = scan_bauds(device)
        rate = found[0][0] if found else decoded["baud"]
        print(f"\n用存檔的內容回寫：python tools/ch9329_baud.py revert --from \"{saved}\" "
              f"--yes --baud-now {rate}")
        if not found:
            print("完全沒回應時，照 docs/ch9329-baud.md 的救援流程（最後才是重刷韌體）。")
        return 4

    print(f"\n寫入成功，晶片現在在 {args.baud}。")
    if args.smoke:
        print("誤碼測試（會在 SUT 畫面上移動游標）：")
        smoke(Chip(device, args.baud), args.smoke)
    if args.write_config:
        result = HidConfig(data_root()).save(baud=args.baud)
        print(f"hid.json 已更新為 baud {result['config']['baud']}（重啟 daemon 生效）")
    else:
        print(f"別忘了把 hid.json 的 baud 改成 {args.baud} 並重啟 daemon，否則服務會連不上。")
    print(f"原始參數存檔：{saved}")
    return 0


def cmd_revert(args):
    if not args.yes:
        raise ToolError("CONFIRM_REQUIRED", "回寫會改晶片參數，確認請加 --yes。", 400)
    if args.stop_daemon:
        stop_daemon()
    path = Path(args.from_file)
    record = json.loads(path.read_text(encoding="utf-8"))
    block = bytes(int(token, 16) for token in record["block_hex"].split())
    target = decode_params(block)
    device, _cfg = resolve_port(args.port or record.get("device"))
    print(f"要回寫 {path.name}（存於 {record.get('saved_utc')}，鮑率欄位 {target['baud']}）"
          f"到 {device}")

    live = args.baud_now
    if live is None:
        print("先掃出晶片現在聽哪個鮑率：")
        found = scan_bauds(device)
        if not found:
            print("沒有任何鮑率回話 → 照 docs/ch9329-baud.md 的救援流程（最後才是重刷韌體）。")
            return 4
        live = found[0][0]
        print(f"用 {live} 溝通。")

    with Chip(device, live) as port:
        port.write_params(block)
        print("  晶片已接受（ACK）。")
        if target["baud"] != live:
            port.reset_chip()
            time.sleep(1.5)
    if not verify_at(device, target["baud"]):
        print(f"回寫後 {target['baud']} 讀不到，再掃一次：")
        scan_bauds(device)
        return 4
    print(f"已回到 {target['baud']}。把 hid.json 的 baud 設回 {target['baud']} 再重啟 daemon。")
    return 0


# ------------------------------------------------------------------------------ CLI
def build_parser():
    parser = argparse.ArgumentParser(description="CH9329 UART 鮑率：讀、改、驗證、回寫")
    parser.add_argument("--port", help="COM 名稱；預設讀 hid.json 的裝置鍵")
    parser.add_argument("--baud-now", type=int,
                        help="晶片現在的鮑率（預設讀 hid.json；救援時手動指定）")
    parser.add_argument("--stop-daemon", action="store_true",
                        help="先請 daemon 停止以釋放序列埠")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="掃哪些鮑率有回應（只讀）")
    sub.add_parser("show", help="讀出參數區並解碼（只讀）")

    plan = sub.add_parser("plan", help="列出會改哪些 bytes 與封包（不寫入）")
    plan.add_argument("--baud", type=int, required=True)

    apply_ = sub.add_parser("apply", help="寫入新鮑率並讀回驗證（要 --yes）")
    apply_.add_argument("--baud", type=int, required=True)
    apply_.add_argument("--yes", action="store_true")
    apply_.add_argument("--smoke", type=int, default=120,
                        help="寫完送幾條指標報表測誤碼（0 跳過）")
    apply_.add_argument("--write-config", action="store_true",
                        help="順帶把 hid.json 的 baud 改成新值")

    revert = sub.add_parser("revert", help="把存檔的參數原封不動寫回去")
    revert.add_argument("--from", dest="from_file", required=True)
    revert.add_argument("--yes", action="store_true")
    return parser


HANDLERS = {"scan": cmd_scan, "show": cmd_show, "plan": cmd_plan,
            "apply": cmd_apply, "revert": cmd_revert}


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return HANDLERS[args.command](args)
    except ToolError as exc:
        print(f"失敗：{exc.message}")
        return 2
    except (OSError, ValueError) as exc:
        print(f"失敗：{exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
