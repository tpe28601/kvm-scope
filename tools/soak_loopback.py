"""M1-9: real-hardware loopback soak (the "real machine" column).

Prerequisite: short TXD-RXD on the console wire (e.g. COM10) so everything the
daemon writes echoes back into the same capture. This script talks to the
running Core Service ONLY through its HTTP API - the same path an MCP client
uses - then replays a known record sequence and reports what came back.

Usage (after Run-Service.bat, TX-RX shorted):
    python tools/soak_loopback.py --com COM10 --minutes 5
    python tools/soak_loopback.py --com COM10 --bytes 65536   # quick smoke

Exit code 0 only when: verify ok, zero gaps, and every record echoed exactly
once in order. Any loss shows up as missing/duplicate/out-of-order counts.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RECORD = 64


def make_records(start, count):
    out = bytearray()
    for n in range(start, start + count):
        body = f"{n:08d}".encode()
        out += body + b"x" * (RECORD - len(body) - 1) + b"\n"
    return bytes(out)


def ping(url, attempts=3):
    """/api/health has a flat body (TOOL-SPEC), not the {ok, result} envelope."""
    for _ in range(attempts):
        try:
            req = urllib.request.Request(url + "/api/health", headers={"X-Toolbox-Request": "1"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                if json.loads(resp.read().decode("utf-8")).get("ok"):
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def daemon_url():
    override = os.environ.get("BIOS_AUTOMATION_DATA")
    base = Path(override) if override else Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DevToolbox" / "bios-automation"
    try:
        info = json.loads((base / "listener.json").read_text(encoding="utf-8"))
        url = info["url"]
    except (OSError, ValueError, KeyError):
        sys.exit(f"找不到 daemon（{base}\\listener.json）；請先執行 Run-Service.bat。")
    if not ping(url):
        sys.exit(f"listener.json 指向 {url} 但 daemon 沒回應；請重跑 Run-Service.bat。")
    return url


def call(base, path, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-Toolbox-Request": "1",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read().decode("utf-8")).get("error", {})
        except (OSError, ValueError):
            err = {}
        raise SystemExit(f"API {path} 失敗：{err.get('code', exc.code)} {err.get('message', '')}")
    if not payload.get("ok"):
        err = payload.get("error", {})
        raise SystemExit(f"API {path} 失敗：{err.get('code')} {err.get('message')}")
    return payload["result"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--com", required=True, help="loopback 埠，例如 COM10")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--minutes", type=float, default=5.0, help="依鮑率折算傳送時長")
    ap.add_argument("--bytes", type=int, help="直接指定總 bytes（覆蓋 --minutes）")
    ap.add_argument("--dut", default="dut-soak")
    args = ap.parse_args()

    base = daemon_url()
    total = args.bytes or int(args.minutes * 60 * args.baud / 10)
    total -= total % RECORD
    if total < RECORD:
        sys.exit("量太小。")
    total_records = total // RECORD

    # Operator script: (re)register the DUT and grant console_hid locally.
    try:
        call(base, f"/api/duts/{urllib.parse.quote(args.dut)}/remove", "POST", {})
    except SystemExit:
        pass
    call(base, "/api/duts", "POST", {
        "dut_id": args.dut, "name": "loopback soak", "topology": "shared_uart",
        "ports": {"log": {"device_hint": args.com, "serial": {"baudrate": args.baud}}}})
    call(base, "/api/permission", "POST", {"dut_id": args.dut, "level": "console_hid"})

    meta = call(base, "/api/captures/start", "POST",
                {"dut_id": args.dut, "kind": "log", "name": "loopback-soak",
                 "options": {"rotation_bytes": max(256 * 1024, min(1 << 30, total // 4))}})
    sid = meta["session_id"]
    print(f"daemon {base} · session {sid} · 目標 {total} bytes（{total_records} records @ {args.baud} 8N1）")

    # The port opens asynchronously; TX is refused until the run reaches running.
    deadline = time.monotonic() + 15
    while True:
        status = call(base, f"/api/captures/{sid}")
        if status["state"] == "running":
            break
        if status["state"] not in ("starting", "reconnecting"):
            raise SystemExit(f"收集啟動失敗：state={status['state']}")
        if time.monotonic() > deadline:
            raise SystemExit("等待埠開啟逾時（COM 號是否被占用？）")
        time.sleep(0.1)

    sent = 0
    t0 = time.monotonic()
    # ~200 ms of wire per request, but never above the daemon's 4 KB TX cap.
    pace_bytes_per_req = max(RECORD, min(4096, int(args.baud / 10 / 5)))
    pace_bytes_per_req -= pace_bytes_per_req % RECORD
    try:
        while sent < total:
            blob = make_records(sent // RECORD, min(pace_bytes_per_req, total - sent) // RECORD)
            call(base, "/api/console/send", "POST",
                 {"dut_id": args.dut, "data": blob.hex(), "newline": False})
            sent += len(blob)
            ahead = max(0.0, (sent / (args.baud / 10)) - (time.monotonic() - t0))
            time.sleep(ahead)  # pace to baud so the echo does not overrun buffers
            status = call(base, f"/api/captures/{sid}")
            if status["state"] != "running":
                raise SystemExit(f"收集中斷：state={status['state']}（看 events/或重試）")
        # Wait for the tail of the echo to drain back in.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = call(base, f"/api/captures/{sid}")
            if status["bytes_captured"] >= sent:
                break
            time.sleep(0.5)
    finally:
        call(base, "/api/captures/stop", "POST", {"session_id": sid})
        call(base, "/api/permission", "POST", {"dut_id": args.dut, "level": "readonly"})
    stop = call(base, f"/api/captures/{sid}")  # finished run snapshot: has gaps + raw_files

    verify = call(base, f"/api/log/verify?session_id={sid}")
    # Read the captured stream back through the API (paged lines, like any client).
    seqs = []
    got_bytes = 0
    cursor = 0
    while True:
        res = call(base, f"/api/log/range?session_id={sid}&start={cursor}&length=262144")
        for ln in res["lines"]:
            text = ln["text"]
            if len(text) >= 8 and text[:8].isdigit():
                seqs.append(int(text[:8]))
        cursor = res["end"]
        got_bytes = res["total"]
        if cursor >= res["total"]:
            break
    missing = total_records - len(set(seqs))
    duplicates = len(seqs) - len(set(seqs))
    out_of_order = sum(1 for a, b in zip(seqs, seqs[1:]) if b <= a)
    gaps = stop.get("gaps", "?")

    print("---- 實機 loopback 報告 ----")
    print(f"送出 {sent} bytes / {total_records} records")
    print(f"收回 {got_bytes} bytes / {len(seqs)} records（缺失 {missing}、重複 {duplicates}、順序異常 {out_of_order}）")
    print(f"gaps={gaps} · rotation raw files={stop.get('raw_files')} · integrity verify={'ok' if verify['ok'] else verify['problems'][:3]}")
    print(f"session_id={sid}（資料根目錄 sessions/ 下，可用 tail_log/export_log 檢視）")
    ok = (verify["ok"] and not gaps and missing == 0 and duplicates == 0
          and out_of_order == 0 and seqs == list(range(len(seqs))))
    print("結果：" + ("通過" if ok else "未通過"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
