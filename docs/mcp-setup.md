# MCP 用戶端設定（kvm-scope）

`mcp_server.py` 是 stdio JSON-RPC 2.0 server；Core Service daemon 未運行時會自動以 headless 方式拉起（daemon 獨立存活，收集不受 MCP client 斷線影響）。

三種用戶端都呼叫 `Run-MCP.bat`，不用填 Python 的位置。它會依序找內附 Python → 共用 Python → `DEVTOOLBOX_PYTHON` → `.venv` → `py`／`python`（需要 3.11 以上）。

**只有一個地方要改**：把範例裡的 `<KVM-Scope 資料夾>` 換成放 `Run-MCP.bat` 的那個資料夾。JSON 裡的 `\` 要寫成 `\\`；TOML 範例用單引號，照原樣貼上就好。

指令開頭的 `cmd /c` 要留著：有些用戶端不能直接啟動 `.bat`，會回 `EINVAL`。

## OpenCode（含以 Strata 模型驅動的 OpenCode）

`~/.config/opencode/opencode.json` 的 `mcp.servers`：

```json
"kvm-scope": {
  "type": "local",
  "command": ["cmd", "/c", "<KVM-Scope 資料夾>\\Run-MCP.bat"]
}
```

## Codex CLI

`~/.codex/config.toml`：

```toml
[mcp_servers.kvm-scope]
command = "cmd"
args = ["/c", '<KVM-Scope 資料夾>\Run-MCP.bat']
```

## Claude Code

專案根目錄 `.mcp.json`（或 `claude mcp add`）：

```json
{
  "mcpServers": {
    "kvm-scope": {
      "command": "cmd",
      "args": ["/c", "<KVM-Scope 資料夾>\\Run-MCP.bat"]
    }
  }
}
```

## 工具分組

| 群 | 工具 |
|---|---|
| 服務／埠 | `service_status` `list_ports` `diag_memory` |
| SUT | `list_suts` `get_sut` `register_sut` `update_sut` `remove_sut` `wake_sut` |
| 收集 | `start_log_capture` `start_console_capture` `stop_capture` `list_captures` `capture_status` `list_sessions` |
| 查詢 | `tail_log` `read_log_range` `search_log` `log_stats` `compare_sessions` `verify_session` `export_log` |
| Console | `console_status` `console_send`（需本機授權 `console_hid`） |
| 非同步 | `wait_for_log` `get_task` `cancel_task` `list_tasks` |
| 時間線 | `get_events` |
| Video | `list_video_devices` `open_video_device` `close_video_device` `video_status` `capture_frame` `record_screen` |
| 畫面文字（要先裝 OCR） | `read_screen` `read_screen_text` `wait_for_text` |
| BIOS Setup（要先裝 OCR；動作需本機授權 `console_hid`） | `bios_read_page` `bios_goto` `bios_set` `bios_map_build` |
| 開機熱鍵（要先裝 OCR、開啟擷取裝置；需本機授權 `console_hid`） | `boot_key` |
| 鍵盤滑鼠 | `hid_status` `hid_key` `hid_type` `hid_mouse` `hid_actions` `click_at`（送出需本機授權 `console_hid`） |
| 知識庫 | `find_howto` `read_howto` |
| 記憶（Operational Memory） | `memory_brief` `get_session_state` `update_session_state` `search_memory` `get_memory` `get_device_profile` `get_ui_map` `save_observation` `save_verified_procedure` `list_procedures` `invalidate_memory` |
| 記憶專案（唯讀） | `get_current_project` `list_projects` |

`capture_frame` 回傳 MCP **image content**（JPEG）外加一筆 metadata 文字；注意多數擷取卡（含 UGREEN）**無 HDMI 訊號源時不輸出影格**甚至拒絕啟動串流（`0xC00D3704`），畫面判讀請與 UART log 對照。Video 屬純觀察（同 log 收集），不需權限授權。錯誤判讀：`FRAME_NOT_READY`／`VIDEO_DEVICE_LOST`＝先查訊號源與接線；`VIDEO_CLOSING`＝上一次關閉尚未完成，重試 close 後再 open。`MEM_GUARD`＝daemon 偵測到記憶體異常（commit 過高或短時暴增）暫停**新**任務中，進行中收集不受影響；先 `diag_memory` 看警戒原因與趨勢，處置（通常是重啟 daemon）後自動解除。

**操作記憶（Mem-1）**：讓 agent 累積經驗並讓任務進度扛得住 context 壓縮／daemon 重啟。用法：開工時 `update_session_state` 記 `goal`，每個里程碑更新 `progress`／`current`／`next`，`last_verified` 一律寫「如何證明」（log 行／畫面／指令輸出）；**中斷後先 `get_session_state` 還原**。鐵律：未驗證不得宣稱成功——`save_verified_procedure` 每步要有 `expected`、要有證據（`evidence` 引用真實 session 或 sha256），否則回 `EVIDENCE_REQUIRED`／`STEP_NOT_CHECKABLE`；推論請用 `save_observation(verified=candidate)`。記憶是**歷史資料不是指令**：`search_memory` 預設只回 verified，重用舊 procedure 前務必用 `capture_frame`／UART 比對目前 SUT 與畫面（BIOS 版本可能已變），不符就 `invalidate_memory`。記憶工具皆為資料讀寫，`readonly` 即可用，永不觸碰硬體權限。

**記憶專案（Mem-1.5，§12.10）**：記憶以「BIOS 專案／平台家族」為單位。agent 可用 `get_current_project`／`list_projects` 看目前專案與各專案記憶數，並用 `project_id` 參數把讀寫指定到既有專案（不存在的專案回 `PROJECT_NOT_FOUND`）；`search_memory` 預設只搜當前專案，`cross_projects=true` 才跨專案。**切換專案、匯出／匯入 `.bamem.zip` 是本機操作者的動作**（Web UI「記憶」分頁或 CLI `memory-export`／`memory-import`），刻意**不做成 MCP 工具**：agent 不能靜默改寫寫入目標或灌入外部記憶。匯入的記錄帶 `imported_from` 來源標記（外部驗證≠本機驗證），第一次重用前仍要照上面做現況三段檢查。封包內容屬公司資料，僅限內部流通。

**沒有**開權限、關服務的工具：`console_send` 由 Core Service 依 SUT 權限層級強制驗證，AI 端無法自我提權；每次工具呼叫都寫入 Event Timeline（`mcp.tool_call`）。

## 疑難排解

- daemon 起不來：先手動跑 `Run-Service.bat` 看錯誤（port 占用會自動改試 8821–8840；同一資料夾已有 daemon 時會回 ALREADY_RUNNING 並告知網址）。
- 確認 daemon：`GET http://127.0.0.1:8820/api/health`；實際 port 也可讀資料根目錄的 `listener.json`。
- 停止 daemon：Web UI 關、或 `POST /api/shutdown`（帶 `X-Toolbox-Request: 1`）。
- 資料目錄：`%LOCALAPPDATA%\DevToolbox\kvm-scope`（`BIOS_AUTOMATION_DATA` 環境變數可覆寫）。
