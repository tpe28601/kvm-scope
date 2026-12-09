"""BIOS Automation CLI: the MCP tool set from a terminal or a script.

Every command goes to the same Core Service daemon as the Web UI and MCP
(auto-started headless when it is not running), with the same argument
checks. Calls are recorded in the Event Timeline as cli.tool_call.

    cli.py tools                          list tools and their arguments
    cli.py status                         Core Service state
    cli.py <tool> [key=value ...]         call a tool, e.g.
    cli.py tail_log session_id=20261208T0101Z-ab12cd max_bytes=4096
    cli.py wait_for_log --args "{\\"session_id\\": \\"...\\", \\"pattern\\": \\"Shell>\\"}"
    cli.py capture_frame --out shot.jpg
    cli.py --out pkg.bamem.zip memory-export [project_id=… verified_only=true
        procedures_only=true include_session=true include_evidence_files=false]
    cli.py --in pkg.bamem.zip memory-import [on_conflict=keep-both dry_run=true
        project=demo-board]      (衝突策略 keep-both／overwrite／skip)
    （--out／--in 請放在命令名前：部分 Python 3.12 不支援命令後選項再接 key=value）

Values are read as JSON when they parse (5000, true, {"a": 1}) and as text
otherwise; use --args for exact JSON. --json prints the Dev-Toolbox result
envelope. Like MCP, there is no command that grants DUT permissions or stops
the service: those stay in the local Web UI. Project switching is also Web
UI-only; export/import move memory packages between machines (plan §12.10).
"""

import argparse
import base64
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp_server import TOOLS, DaemonClient, DaemonError, FrameResult, Server, validate_arguments  # noqa: E402

TOOL_ID = "bios-automation"
EXIT_OK, EXIT_FAIL, EXIT_ARGS, EXIT_ENV = 0, 1, 3, 5
ARG_CODES = {"INVALID_ARGUMENTS", "UNKNOWN_TOOL", "BAD_ARGS"}
ENV_CODES = {"DAEMON_START_FAILED", "DAEMON_UNREACHABLE"}


class CliServer(Server):
    AUDIT_TYPE = "cli.tool_call"


def parse_pairs(pairs):
    args = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise DaemonError("BAD_ARGS", f"參數要寫成 key=value：{pair!r}")
        try:
            args[key] = json.loads(raw)
        except ValueError:
            args[key] = raw
    return args


def describe_tools():
    rows = []
    for name, spec in TOOLS.items():
        schema = spec["inputSchema"]
        rows.append({"name": name, "description": spec["description"],
                     "required": schema["required"],
                     "optional": [k for k in schema["properties"] if k not in schema["required"]]})
    return rows


def run_tool(server, name, args, out=None):
    if name not in TOOLS:
        raise DaemonError("UNKNOWN_TOOL", f"沒有這個工具：{name}（用 tools 列出全部）")
    validate_arguments(name, args)
    try:
        value = getattr(server, "tool_" + name)(**args)
    except DaemonError as exc:
        server._audit(name, args, exc.code)
        raise
    server._audit(name, args, "ok")
    if isinstance(value, FrameResult):
        ext = ".jpg" if value.mime == "image/jpeg" else ".bin"
        path = Path(out or f"frame-{time.strftime('%Y%m%d-%H%M%S')}{ext}").resolve()
        path.write_bytes(value.data)
        return {**value.meta, "saved_to": str(path), "bytes": len(value.data)}
    return value


EXPORT_OPTS = ("project_id", "verified_only", "procedures_only",
               "include_session", "include_evidence_files")
IMPORT_OPTS = {"on_conflict": "on_conflict", "project": "target_project",
               "dry_run": "dry_run"}


def _check_opts(args, allowed):
    unknown = set(args) - set(allowed)
    if unknown:
        raise DaemonError("BAD_ARGS", f"不認識的參數：{', '.join(sorted(unknown))}")


def memory_export(server, args, out):
    """Download one project's .bamem.zip (§12.10) from the daemon to a file."""
    _check_opts(args, EXPORT_OPTS)
    params = {}
    for key, value in args.items():
        if key == "project_id":
            if not isinstance(value, str):
                raise DaemonError("BAD_ARGS", "project_id 必須是字串。")
            params[key] = value
        elif isinstance(value, bool):
            params[key] = 1 if value else 0
        else:
            raise DaemonError("BAD_ARGS", f"{key} 必須是 true 或 false。")
    try:
        filename, data = server.daemon.download("/api/memory/export", params or None)
    except DaemonError as exc:
        server._audit("memory-export", args, exc.code)
        raise
    path = Path(out or filename or "memory-export.bamem.zip").resolve()
    path.write_bytes(data)
    server._audit("memory-export", args, "ok")
    return {"saved_to": str(path), "bytes": len(data)}


def memory_import(server, args, in_file):
    """Upload a .bamem.zip to the daemon (§12.10). Import is audited server
    side too; run with dry_run=true first to preview conflicts."""
    _check_opts(args, IMPORT_OPTS)
    if not in_file:
        raise DaemonError("BAD_ARGS", "memory-import 需要 --in package.bamem.zip。")
    body = {"package_base64": base64.b64encode(Path(in_file).read_bytes()).decode("ascii")}
    for key, target in IMPORT_OPTS.items():
        if key not in args:
            continue
        want = bool if key == "dry_run" else str
        if not isinstance(args[key], want):
            raise DaemonError("BAD_ARGS", f"{key} 的型別不正確。")
        body[target] = args[key]
    try:
        result = server.daemon.call("POST", "/api/memory/import", body)
    except DaemonError as exc:
        server._audit("memory-import", {k: v for k, v in args.items()}, exc.code)
        raise
    server._audit("memory-import", dict(args), "ok")
    return result


def emit(as_json, command, result=None, error=None):
    if as_json:
        print(json.dumps({"ok": error is None, "tool": TOOL_ID, "command": command, "dryRun": False,
                          "result": result, "warnings": [], "error": error}, ensure_ascii=False))
    elif error is not None:
        print(f"[{error['code']}] {error['message']}", file=sys.stderr)
    elif command == "tools":
        for row in result:
            req = " ".join(f"{k}=…" for k in row["required"])
            opt = " ".join(f"[{k}=…]" for k in row["optional"])
            print(f"{row['name']} {req} {opt}".rstrip())
            print(f"    {row['description']}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="Run-CLI.bat", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="以 Dev-Toolbox JSON 格式輸出")
    parser.add_argument("--data-dir", help="覆寫資料夾（同 Web／MCP）")
    parser.add_argument("--args", dest="args_json", help="工具參數（JSON 物件），可與 key=value 併用")
    parser.add_argument("--out", help="capture_frame／memory-export 的存檔路徑")
    parser.add_argument("--in", dest="in_file", help="memory-import 的封包路徑")
    parser.add_argument("command", help="tools、status、memory-export、memory-import 或工具名稱")
    parser.add_argument("pairs", nargs="*", metavar="key=value")
    try:
        ns = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_ARGS

    command = ns.command
    try:
        if command == "tools":
            emit(ns.json, command, describe_tools())
            return EXIT_OK
        args = {}
        if ns.args_json:
            try:
                args = json.loads(ns.args_json)
            except ValueError as exc:
                raise DaemonError("BAD_ARGS", f"--args 不是合法 JSON：{exc}") from None
            if not isinstance(args, dict):
                raise DaemonError("BAD_ARGS", "--args 必須是 JSON 物件")
        args.update(parse_pairs(ns.pairs))
        server = CliServer(DaemonClient(ns.data_dir))
        if command == "memory-export":
            emit(ns.json, command, memory_export(server, args, ns.out))
            return EXIT_OK
        if command == "memory-import":
            emit(ns.json, command, memory_import(server, args, ns.in_file))
            return EXIT_OK
        name = "service_status" if command == "status" else command
        emit(ns.json, command, run_tool(server, name, args, ns.out))
        return EXIT_OK
    except DaemonError as exc:
        emit(ns.json, command, error={"code": exc.code, "message": str(exc), "detail": {}})
        if exc.code in ARG_CODES:
            return EXIT_ARGS
        return EXIT_ENV if exc.code in ENV_CODES else EXIT_FAIL
    except OSError as exc:
        emit(ns.json, command, error={"code": "IO_ERROR", "message": str(exc), "detail": {}})
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
