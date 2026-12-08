# MCP 客户端设定（bios-automation）

`mcp_server.py` 是 stdio JSON-RPC 2.0 server；Core Service daemon 未运行时会自动以 headless 方式拉起（daemon 独立存活，收集不受 MCP client 断线影响）。

Python 解释器需求：3.10+（本專案以 3.12 与 3.14 双版本验证）。以下範例用 `C:\Python314\python.exe`，換機器時改路徑即可；用 `Run-MCP.bat` 則依 `DEVTOOLBOX_PYTHON` → `.venv` → `py -3` 順序自動找。

## OpenCode（含以 Strata 模型驅動的 OpenCode）

`~/.config/opencode/opencode.json` 的 `mcp.servers`：

```json
"bios-automation": {
  "type": "local",
  "command": [
    "D:\\Dev-Toolbox\\tools\\Bios-Automation\\Run-MCP.bat"
  ],
  "environment": {
    "DEVTOOLBOX_PYTHON": "C:\\Python314\\python.exe"
  }
}
```

## Codex CLI

`~/.codex/config.toml`：

```toml
[mcp_servers.bios-automation]
command = "C:\\Python314\\python.exe"
args = ["D:\\Dev-Toolbox\\tools\\Bios-Automation\\mcp_server.py"]
```

## Claude Code

專案根目錄 `.mcp.json`（或 `claude mcp add`）：

```json
{
  "mcpServers": {
    "bios-automation": {
      "command": "C:\\Python314\\python.exe",
      "args": ["D:\\Dev-Toolbox\\tools\\Bios-Automation\\mcp_server.py"]
    }
  }
}
```

## 工具分組（27 個）

| 群 | 工具 |
|---|---|
| 服務／埠 | `service_status` `list_ports` |
| DUT | `list_duts` `get_dut` `register_dut` `update_dut` `remove_dut` |
| 收集 | `start_log_capture` `start_console_capture` `stop_capture` `list_captures` `capture_status` `list_sessions` |
| 查詢 | `tail_log` `read_log_range` `search_log` `log_stats` `compare_sessions` `verify_session` `export_log` |
| Console | `console_status` `console_send`（需本機授權 `console_hid`） |
| 非同步 | `wait_for_log` `get_task` `cancel_task` `list_tasks` |
| 時間線 | `get_events` |

**沒有**開權限、關服務的工具：`console_send` 由 Core Service 依 DUT 權限層級強制驗證，AI 端無法自我提權；每次工具呼叫都寫入 Event Timeline（`mcp.tool_call`）。

## 疑難排解

- daemon 起不來：先手動跑 `Run-Service.bat` 看錯誤（port 占用會自動改試 8771–8790）。
- 確認 daemon：`GET http://127.0.0.1:8770/api/health`；實際 port 也可讀資料根目錄的 `listener.json`。
- 停止 daemon：Web UI 關、或 `POST /api/shutdown`（帶 `X-Toolbox-Request: 1`）。
- 資料目錄：`%LOCALAPPDATA%\DevToolbox\bios-automation`（`BIOS_AUTOMATION_DATA` 環境變數可覆寫）。
