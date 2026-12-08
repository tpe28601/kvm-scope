"""BIOS Automation MCP server: stdio JSON-RPC client of the Core Service daemon.

All hardware state lives in the daemon process, NOT here: captures keep running
even when the MCP client (OpenCode / Codex / Claude Code / Strata) disconnects.
This file only speaks MCP, validates arguments strictly, and forwards calls to
http://127.0.0.1:<port> discovered via listener.json — auto-starting the
daemon headless when it is not running.

Deliberately missing: any tool that raises a DUT permission or shuts the
service down. Console TX here is gated by the daemon's permission store, so an
AI agent cannot escalate itself (project requirement 6).
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[0]
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_REQUEST = 1024 * 1024
DAEMON_START_TIMEOUT = 20.0

TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
ID = {**TEXT, "pattern": r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"}


def integer(minimum, maximum):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def boolean():
    return {"type": "boolean"}


def tool(description, properties=None, required=()):
    return {"description": description,
            "inputSchema": {"type": "object", "properties": properties or {},
                            "required": list(required), "additionalProperties": False}}


PORT_BINDING = {"type": "object", "description":
                "Port binding: {key: stable device id} or {device_hint: COMxx}, optional serial overrides."}

TOOLS = {
    "service_status": tool("Core Service state: pid, uptime, DUT count, active captures and tasks."),
    "list_ports": tool("List serial ports (COM) with stable device keys and whether the daemon owns each port."),
    "list_duts": tool("List registered DUTs with topology, live port resolution and effective permission."),
    "get_dut": tool("One DUT in detail, including live device resolution and its last sessions.",
                    {"dut_id": ID}, ["dut_id"]),
    "register_dut": tool(
        "Register a DUT. Topologies: log_only (capture wire), shared_uart (one wire, console later "
        "after local grant), separate_uart (log + console wires). New DUTs are readonly; raising the "
        "permission requires the local operator in the Web UI.",
        {"dut_id": ID, "name": TEXT, "topology": {"type": "string", "enum": ["log_only", "shared_uart", "separate_uart"]},
         "ports": {"type": "object", "description": 'e.g. {"log": {...}} or {"log": {...}, "console": {...}}'},
         "note": {"type": "string", "maxLength": 2000}},
        ["dut_id", "topology", "ports"]),
    "update_dut": tool("Update name/note/topology/ports of a DUT (permission changes are not exposed here).",
                       {"dut_id": ID, "name": TEXT, "note": {"type": "string", "maxLength": 2000},
                        "topology": {"type": "string", "enum": ["log_only", "shared_uart", "separate_uart"]},
                        "ports": {"type": "object"}},
                       ["dut_id"]),
    "remove_dut": tool("Remove a DUT registration (history and sessions stay on disk).",
                       {"dut_id": ID}, ["dut_id"]),
    "start_log_capture": tool("Start capturing the DUT's log channel. Returns session_id used by all log tools.",
                              {"dut_id": ID, "name": {"type": "string", "maxLength": 200}}, ["dut_id"]),
    "start_console_capture": tool("Start capturing the dedicated console channel (separate_uart only).",
                                  {"dut_id": ID, "name": {"type": "string", "maxLength": 200}}, ["dut_id"]),
    "stop_capture": tool("Stop a running capture session (flushes and closes files).",
                         {"session_id": ID}, ["session_id"]),
    "list_captures": tool("Running capture sessions with state, byte/chunk/gap counters and TX stats."),
    "capture_status": tool("One capture session's live status snapshot.",
                           {"session_id": ID}, ["session_id"]),
    "list_sessions": tool("List capture sessions (newest first), optionally filtered by DUT.",
                          {"dut_id": ID}),
    "tail_log": tool("Read the newest bytes of a session log as lines (token-safe, <= 32 KB per call).",
                     {"session_id": ID, "max_bytes": integer(64, 32768), "cursor": integer(0, 2**62)},
                     ["session_id"]),
    "read_log_range": tool("Read a byte or time range of a session log. Use cursors from previous results.",
                           {"session_id": ID, "start": integer(0, 2**62), "length": integer(1, 32768),
                            "start_ms": integer(0, 2**62), "end_ms": integer(0, 2**62)}, ["session_id"]),
    "search_log": tool("Regex search over a session log with a pagination cursor (start of next unread line).",
                       {"session_id": ID, "pattern": {"type": "string", "minLength": 1, "maxLength": 512},
                        "ignore_case": boolean(), "max_matches": integer(1, 200),
                        "from_cursor": integer(0, 2**62)}, ["session_id", "pattern"]),
    "log_stats": tool("Line count and error/warning/info level histogram of a session log.",
                      {"session_id": ID}, ["session_id"]),
    "compare_sessions": tool("Unified diff between two session logs (line based, capped output).",
                             {"session_a": ID, "session_b": ID, "max_lines": integer(1, 20000)},
                             ["session_a", "session_b"]),
    "verify_session": tool("Replay index against raw files: CRC-32 per chunk and offset continuity.",
                           {"session_id": ID}, ["session_id"]),
    "export_log": tool("Export a session to <data>/exports as txt or json; returns path and sha256.",
                       {"session_id": ID, "fmt": {"type": "string", "enum": ["txt", "json"]},
                        "out_name": {"type": "string", "maxLength": 100}}, ["session_id"]),
    "console_send": tool(
        "Send bytes to the DUT console wire (UTF-8 text or hex data, max 4 KB). Requires the "
        "console_hid permission granted by a local operator; denied as PERMISSION_DENIED otherwise.",
        {"dut_id": ID, "text": {"type": "string", "maxLength": 2048},
         "data": {"type": "string", "pattern": "(?:[0-9A-Fa-f]{2}){1,2048}"},
         "newline": boolean()}, ["dut_id"]),
    "console_status": tool("Which channel a console read/send maps to for this DUT and whether it is connected.",
                           {"dut_id": ID}, ["dut_id"]),
    "wait_for_log": tool(
        "Wait until a regex matches newly appended log lines. Blocks up to timeout_ms; if the task "
        "is still running when this returns, poll get_task with the returned task_id.",
        {"session_id": ID, "pattern": {"type": "string", "minLength": 1, "maxLength": 512},
         "timeout_ms": integer(500, 300000), "from_cursor": integer(0, 2**62)}, ["session_id", "pattern"]),
    "get_task": tool("State and result of an async task (wait_for_log).",
                     {"task_id": {"type": "string", "pattern": "[0-9a-f]{32}"}}, ["task_id"]),
    "cancel_task": tool("Cancel a running async task.",
                        {"task_id": {"type": "string", "pattern": "[0-9a-f]{32}"}}, ["task_id"]),
    "list_tasks": tool("All recent async tasks."),
    "get_events": tool("DUT event timeline (register, capture start/stop, gaps, console TX, permission changes).",
                       {"dut_id": ID, "after_index": integer(0, 2**62), "limit": integer(1, 500)}, ["dut_id"]),
}

# Methods exposed over MCP that never need auditing as "hardware access".
GLOBAL_DUT_ID = "mcp"


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class DaemonError(Exception):
    """Structured error returned by the Core Service."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def validate_arguments(name, arguments):
    schema = TOOLS[name]["inputSchema"]
    fields = schema["properties"]
    if not isinstance(arguments, dict) or arguments.keys() - fields.keys() \
            or set(schema["required"]) - arguments.keys():
        raise DaemonError("INVALID_ARGUMENTS", "Arguments must match the tool's input schema.")
    for key, value in arguments.items():
        rules = fields[key]
        kind = rules["type"]
        if kind == "string":
            valid = (isinstance(value, str) and rules.get("minLength", 0) <= len(value) <= rules.get("maxLength", 4096)
                     and "\0" not in value and ("enum" not in rules or value in rules["enum"])
                     and ("pattern" not in rules or re.fullmatch(rules["pattern"], value)))
        elif kind == "integer":
            valid = type(value) is int and rules["minimum"] <= value <= rules["maximum"]
        elif kind == "boolean":
            valid = isinstance(value, bool)
        else:
            valid = isinstance(value, dict)
        if not valid:
            raise DaemonError("INVALID_ARGUMENTS", f"Invalid argument: {key}.")


def result_payload(value, is_error=False):
    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
    if is_error:
        result["isError"] = True
    return result


class DaemonClient:
    """Finds the Core Service via listener.json, auto-starting it when needed."""

    def __init__(self, data_dir=None):
        self.data_dir = data_dir
        self._url = None
        self._proc = None

    def root(self):
        if self.data_dir:
            return Path(self.data_dir)
        override = os.environ.get("BIOS_AUTOMATION_DATA")
        if override:
            return Path(override)
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "DevToolbox" / "bios-automation"

    def _health(self, base_url):
        try:
            with urllib.request.urlopen(base_url + "/api/health", timeout=2) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            return bool(body.get("ok"))
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _from_listener(self):
        try:
            listener = json.loads((self.root() / "listener.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        url = listener.get("url")
        if isinstance(url, str) and url.startswith("http://127.0.0.1:") and self._health(url):
            return url
        return None

    def _spawn(self):
        # Second look before spawning: another MCP client may have brought the
        # daemon up in the meantime; two spawns would leave an idle orphan on
        # the fallback port (SO_EXCLUSIVEADDRUSE keeps them apart).
        url = self._from_listener()
        if url:
            return url
        cmd = [sys.executable, str(ROOT / "bios_automation" / "web.py")]
        if self.data_dir:
            cmd += ["--data-dir", self.data_dir]
        # No --parent-pid on purpose: captures must outlive this MCP client.
        self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + DAEMON_START_TIMEOUT
        while time.monotonic() < deadline:
            url = self._from_listener()
            if url:
                return url
            time.sleep(0.2)
        raise DaemonError("DAEMON_START_FAILED",
                          "Core Service daemon 無法啟動；請執行 Run-Service.bat 查看錯誤。")

    def base_url(self):
        if self._url and self._health(self._url):
            return self._url
        self._url = self._from_listener() or self._spawn()
        return self._url

    def call(self, method, path, body=None, params=None):
        url = self.base_url() + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {"X-Toolbox-Request": "1"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read().decode("utf-8")).get("error", {})
            except (OSError, ValueError):
                err = {}
            raise DaemonError(err.get("code", "HTTP_%s" % exc.code),
                              err.get("message", f"daemon 回傳 HTTP {exc.code}")) from exc
        except (urllib.error.URLError, OSError) as exc:
            self._url = None
            raise DaemonError("DAEMON_UNREACHABLE", f"Core Service 無法連線：{exc}") from exc
        if not payload.get("ok"):
            err = payload.get("error", {})
            raise DaemonError(err.get("code", "DAEMON_ERROR"), err.get("message", "daemon 錯誤"))
        return payload.get("result")


class Server:
    def __init__(self, daemon):
        self.daemon = daemon
        self.initialized = False
        self.manifest = self._load_manifest()

    def _load_manifest(self):
        try:
            return json.loads((ROOT / "tool.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"id": "bios-automation", "version": "0.0.0"}

    def dispatch(self, method, params):
        if method == "ping":
            return {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            if not isinstance(requested, str) or not requested:
                raise RpcError(-32602, "initialize requires protocolVersion")
            self.initialized = True
            return {"protocolVersion": requested if requested in PROTOCOLS else PROTOCOLS[0],
                    "serverInfo": {"name": self.manifest["id"], "version": self.manifest["version"]},
                    "capabilities": {"tools": {"listChanged": False}}}
        if not self.initialized:
            raise RpcError(-32002, "Server not initialized")
        if method == "tools/list":
            return {"tools": [{"name": name, **spec} for name, spec in TOOLS.items()]}
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS:
                raise RpcError(-32602, "Unknown tool")
            args = params.get("arguments", {})
            try:
                validate_arguments(name, args)
                value = getattr(self, "tool_" + name)(**args)
                self._audit(name, args, "ok")
                return result_payload(value)
            except DaemonError as exc:
                self._audit(name, args, exc.code)
                return result_payload({"code": exc.code, "message": str(exc)}, True)
            except Exception as exc:  # surfaced as a tool error, never kills the loop
                self._audit(name, args, "INTERNAL")
                print(f"MCP tool {name} failed: {exc}", file=sys.stderr)
                return result_payload({"code": "INTERNAL", "message": str(exc)}, True)
        raise RpcError(-32601, "Method not found")

    # ----- audit trail: every tool call lands in the Event Timeline -----
    def _audit(self, name, args, outcome):
        data = {"tool": name, "outcome": outcome,
                "args": {k: (v[:120] if isinstance(v, str) else
                             ("<object>" if isinstance(v, dict) else v))
                         for k, v in args.items() if k in ("dut_id", "session_id", "task_id", "pattern", "kind")}}
        dut = args.get("dut_id") if isinstance(args.get("dut_id"), str) else GLOBAL_DUT_ID
        try:
            self.daemon.call("POST", "/api/audit", {"dut_id": dut, "type": "mcp.tool_call", "data": data})
        except Exception:
            pass  # audit must never break or block a tool call

    def _get(self, path, params=None):
        return self.daemon.call("GET", path, params=params)

    def _post(self, path, body):
        return self.daemon.call("POST", path, body=body)

    # ----- tool implementations (thin, daemon does everything) -----
    def tool_service_status(self):
        return self._get("/api/state")

    def tool_list_ports(self):
        return self._get("/api/ports")

    def tool_list_duts(self):
        return self._get("/api/duts")

    def tool_get_dut(self, dut_id):
        return self._get(f"/api/duts/{urllib.parse.quote(dut_id)}")

    def tool_register_dut(self, dut_id, topology, ports, name=None, note=None):
        return self._post("/api/duts", {"dut_id": dut_id, "topology": topology, "ports": ports,
                                        "name": name or "", "note": note or ""})

    def tool_update_dut(self, dut_id, name=None, note=None, topology=None, ports=None):
        changes = {k: v for k, v in (("name", name), ("note", note),
                                     ("topology", topology), ("ports", ports)) if v is not None}
        return self._post(f"/api/duts/{urllib.parse.quote(dut_id)}/update", changes)

    def tool_remove_dut(self, dut_id):
        return self._post(f"/api/duts/{urllib.parse.quote(dut_id)}/remove", {})

    def tool_start_log_capture(self, dut_id, name=None):
        return self._post("/api/captures/start", {"dut_id": dut_id, "kind": "log", "name": name or ""})

    def tool_start_console_capture(self, dut_id, name=None):
        return self._post("/api/captures/start", {"dut_id": dut_id, "kind": "console", "name": name or ""})

    def tool_stop_capture(self, session_id):
        return self._post("/api/captures/stop", {"session_id": session_id})

    def tool_list_captures(self):
        return self._get("/api/captures")

    def tool_capture_status(self, session_id):
        return self._get("/api/captures/" + urllib.parse.quote(session_id))

    def tool_list_sessions(self, dut_id=None):
        return self._get("/api/sessions", {"dut_id": dut_id} if dut_id else None)

    def tool_tail_log(self, session_id, max_bytes=None, cursor=None):
        params = {"session_id": session_id}
        if max_bytes is not None:
            params["max_bytes"] = max_bytes
        if cursor is not None:
            params["cursor"] = cursor
        return self._get("/api/log/tail", params)

    def tool_read_log_range(self, session_id, start=None, length=None, start_ms=None, end_ms=None):
        params = {"session_id": session_id}
        for key, value in (("start", start), ("length", length), ("start_ms", start_ms), ("end_ms", end_ms)):
            if value is not None:
                params[key] = value
        return self._get("/api/log/range", params)

    def tool_search_log(self, session_id, pattern, ignore_case=None, max_matches=None, from_cursor=None):
        params = {"session_id": session_id, "pattern": pattern}
        if ignore_case is not None:
            params["ignore_case"] = 1 if ignore_case else 0
        if max_matches is not None:
            params["max_matches"] = max_matches
        if from_cursor is not None:
            params["from_cursor"] = from_cursor
        return self._get("/api/log/search", params)

    def tool_log_stats(self, session_id):
        return self._get("/api/log/stats", {"session_id": session_id})

    def tool_compare_sessions(self, session_a, session_b, max_lines=None):
        params = {"session_a": session_a, "session_b": session_b}
        if max_lines is not None:
            params["max_lines"] = max_lines
        return self._get("/api/log/compare", params)

    def tool_verify_session(self, session_id):
        return self._get("/api/log/verify", {"session_id": session_id})

    def tool_export_log(self, session_id, fmt=None, out_name=None):
        body = {"session_id": session_id}
        if fmt:
            body["fmt"] = fmt
        if out_name:
            body["out_name"] = out_name
        return self._post("/api/log/export", body)

    def tool_console_send(self, dut_id, text=None, data=None, newline=None):
        body = {"dut_id": dut_id}
        if text is not None:
            body["text"] = text
        if data is not None:
            body["data"] = data
        if newline is not None:
            body["newline"] = newline
        return self._post("/api/console/send", body)

    def tool_console_status(self, dut_id):
        return self._get("/api/console/target", {"dut_id": dut_id})

    def tool_wait_for_log(self, session_id, pattern, timeout_ms=None, from_cursor=None):
        body = {"session_id": session_id, "pattern": pattern}
        if timeout_ms is not None:
            body["timeout_ms"] = timeout_ms
        if from_cursor is not None:
            body["from_cursor"] = from_cursor
        task = self._post("/api/wait", body)
        # Give the task a little longer than its own timeout to land, so most
        # callers get the final result in one round trip.
        budget = min((timeout_ms or 30000) + 2000, 55000) / 1000.0
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            if task["state"] != "running":
                return task
            time.sleep(0.25)
            task = self._get(f"/api/tasks/{task['task_id']}")
        task["hint"] = "task still running; poll get_task(task_id)"
        return task

    def tool_get_task(self, task_id):
        return self._get(f"/api/tasks/{task_id}")

    def tool_cancel_task(self, task_id):
        return self._post(f"/api/tasks/{task_id}/cancel", {})

    def tool_list_tasks(self):
        return self._get("/api/tasks")

    def tool_get_events(self, dut_id, after_index=None, limit=None):
        params = {"dut_id": dut_id}
        if after_index is not None:
            params["after_index"] = after_index
        if limit is not None:
            params["limit"] = limit
        return self._get("/api/events", params)


def error_payload(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_line(server, line):
    try:
        def reject_constant(value):
            raise ValueError(value)
        message = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return error_payload(None, -32700, "Parse error")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return error_payload(None, -32600, "Invalid Request")
    if "id" not in message:
        # Client notifications (initialized, cancelled...) get no response.
        return None
    request_id = message["id"]
    if type(request_id) not in (int, str):
        return error_payload(None, -32600, "Invalid Request ID")
    params = message.get("params", {})
    if not isinstance(params, dict):
        return error_payload(request_id, -32602, "params must be an object")
    try:
        result = server.dispatch(message["method"], params)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except RpcError as exc:
        return error_payload(request_id, exc.code, str(exc))
    except Exception as exc:
        print(f"MCP request failed: {exc}", file=sys.stderr)
        return error_payload(request_id, -32603, "Internal error")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir")
    args = parser.parse_args(argv)
    server = Server(DaemonClient(args.data_dir))
    source, target = sys.stdin.buffer, sys.stdout.buffer
    while line := source.readline(MAX_REQUEST + 1):
        if len(line) > MAX_REQUEST:
            while line and not line.endswith(b"\n"):
                line = source.readline(MAX_REQUEST + 1)
            response = error_payload(None, -32600, "Request exceeds 1 MB")
        else:
            response = handle_line(server, line)
        if response is not None:
            try:
                target.write(json.dumps(response, ensure_ascii=True, allow_nan=False).encode("utf-8") + b"\n")
                target.flush()
            except BrokenPipeError:
                break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
