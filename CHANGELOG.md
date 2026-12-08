# Changelog

## [Unreleased]

### 審查修正（2026-12-08）

- 新增 CLI `bios_automation/cli.py`（tool.json 與 Run-CLI.bat 原本指向不存在的檔案）：`tools`／`status`／`<工具名> key=value`／`--args JSON`／`--out`／`--json`，與 MCP 共用工具表與參數驗證；審計類型 `cli.tool_call`（/api/audit 放行 `cli.*`）。
- 預設 port 8770 → 8820（8770 與 Issue-Importer 相同，往上找的範圍會碰到 HLK-Viewer 8780、Token-Meter 8790）。
- 單一實例鎖：資料夾 `daemon.lock`（Windows msvcrt／POSIX flock，行程結束即釋放），在啟動復原之前取得；第二個 daemon 回 `ALREADY_RUNNING` 並 exit 5，不再把第一個的執行中 session 標成 interrupted、也不覆寫 listener.json。
- `BIND_FAILED`／`ALREADY_RUNNING` 的 exit code 依 TOOL-SPEC 改為 5（原本誤用 HTTP 狀態欄位，實際 exit 1）。
- 測試與文件移除公司平台名與個人路徑（改用 DemoBoard、`C:\Python314\python.exe`、`py -3.12`）。
- 測試 211 項（新增 7：單一實例鎖跨行程、第二個 daemon 拒絕啟動、CLI 自動拉起／key=value／審計／exit 3）。

### Mem-1（Operational Memory 骨架＋Session Checkpoint 實動）

- `core/memory.py`：SQLite（WAL、單連線＋RLock、`schema_version` 拒開較新版）記憶層，表含 devices／ui_nodes／ui_edges／procedures／debug_notes／observations／evidence／session_state；FTS5 能力於 init 探測記 meta（目前搜尋用 LIKE，程序數小的階段足够，Mem-4 可無痛升級）。失敗一律降級 `MEMORY_UNAVAILABLE` 503，不炸 daemon。
- **Session Checkpoint（旗艦）**：`update_session_state` 每個里程碑寫入 goal／progress／current／next／last_verified，部分欄位合併更新；同一 DUT 自動沿用 current task handle（done／abandoned 後另開新任務）、task_id 不可跨 DUT。**daemon 重啟後 `get_session_state` 完整還原**；無參呼叫回傳 active 清單供新 session 的 agent 探索。
- 學習鐵律（§12.3）入程式：`save_observation` 僅能存 candidate／observed，observed 無證據拒寫（`EVIDENCE_REQUIRED`）；`save_verified_procedure` 每步必須有 `expected` checkpoint（`STEP_NOT_CHECKABLE`）＋證據＋聲明 `validation_method`，存入即 draft（released 為 Skill 需人工審核，Mem-4）；證據需引用真實 session（經 Storage 驗證）或 sha256；`invalidate_memory` 軟刪除留理由。
- MCP 工具 32→41：`get_session_state`／`update_session_state`／`search_memory`／`get_device_profile`／`get_ui_map`／`save_observation`／`save_verified_procedure`／`list_procedures`／`invalidate_memory`——全部純資料讀寫（readonly 可用），無任何提權面；procedure 存檔與 invalidate 記入 Event Timeline 審計。
- HTTP：`/api/memory/status|session|search|device|ui_map|observation|procedure|procedures|invalidate`；MCP validator 擴充 `array` 型別。Web UI 新增「記憶」分頁（checkpoint 清單＋關鍵字搜尋＋未驗證標註）。
- 測試 204 項（新增 57：checkpoint 重啟還原、鐵律拒寫、search 跨表＋NULL、HTTP 契約、MCP 端到端、DB 降級 503；Python 3.14／3.12 雙綠）。
- Reviewer 兩輪修正重點：**init 降級路徑自身會炸 daemon**（`_db` 未預建＋mkdir 在 try 外）；`invalidate` 對無 `verified`／`id` 欄的表（evidence／devices）回明確錯誤而非 500；devices 命中改以 device_key 當 id；執行中 `sqlite3.Error` 經 `_guarded`（含 rollback）統一轉 `MEMORY_UNAVAILABLE` 503 且 `/api/state` 的 `session_active` 單獨兜底不拖垮狀態頁；LIKE 萬用字元跳脫；三層（MCP／HTTP／manager）checkpoint 型別統一。

### M2-1（Video UVC 擷取：MF ctypes MJPEG 直通）

- `core/mf.py`：純 stdlib ctypes 的 Media Foundation 層（UVC 枚舉、原生格式、同步 ReadSample）。所有 GUID／vtable 槽位以 Windows SDK 10.0.22621 頭檔查證並在 UGREEN HDMI Capture（VID_345F PID_2130）實測；DLL 解析延遲、失敗僅降級為「不可用＋原因」，daemon 啟動不死。
- `core/video.py`：單裝置開啟＋背景擷取執行緒＋最新影格環形緩衝（預設 60 幀／32 MB）；開啟時略過前 3 幀管線殘影；裝置中斷（READERF_ERROR／拔卡）標記 lost 並保留最後錯誤。
- 新增 API：`/api/video/devices|formats|status|open|close|frame`；`/api/video/frame` 回二進位 JPEG＋`X-Frame-*` 溯源標頭（seq／擷取時間／格式／實測 fps）。
- MCP 工具 27→32：`list_video_devices`／`open_video_device`／`close_video_device`／`video_status`／`capture_frame`（回 MCP image content＋metadata 文字）。
- Web UI 新增 Video 分頁（裝置選單、開啟／關閉、1 秒自動更新畫面、另存影格、原生格式表）；無訊號時明確提示。
- 實機結論：枚舉 159 格式、開 MJPG #54 1920x1080@60、關閉、錯誤傳播皆通過；**UGREEN 無 HDMI 訊號源時無法啟動串流**（0xC00D3704 `MF_E_HW_MFT_FAILED_START_STREAMING`，非程式缺陷），影格內容需接上訊號源後補驗。
- 測試 147 項（新增 29：FakeMf 狀態機、HTTP 契約、MCP schema；Python 3.14 綠，3.12 見下方執行記錄）。

### M1 完成（UART Log／Console 收集＋統一 Core Service＋MCP＋Web UI）

- Reviewer 兩輪修正重點：`parent_alive` 缺 `SYNCHRONIZE` 權限使 Hub `--parent-pid` 啟動全滅（access mask 0x00101000＋argtypes）；events `tail`／游標 clamp；audit update 型別驗證；保留 dut_id `mcp` 不受註冊覆蓋；stop／連線失敗的狀態收尾。

- 核心層：pyserial 3.5 封裝（穩定識別鍵、DTR/RTS 防護）、收集執行緒（rotation 1..4 GB、raw＋index.jsonl CRC32、gap 標記＋指數退避重連、DISK_FULL 處理）、DUT 管理（log_only／shared_uart／separate_uart 三拓撲）、查詢分析（token-safe tail／regex 搜尋游標分页／range／stats／compare／export＋sha256）。
- Core Service daemon（只綁 127.0.0.1）：READY 行＋listener.json、TOOL-SPEC 安全中介（Host／X-Toolbox-Request／Origin／CSP／1 MB／reject_constant）、非同步 TaskRunner、console TX 經權限強制（readonly／console_hid／power／flash）。
- MCP server（stdio JSON-RPC 2.0）：27 工具、daemon 自動拉起（不隨 client 死）、每次呼叫寫入 Event Timeline 審計、無任何提權／關服務工具。設定文件見 `docs/mcp-setup.md`。
- Web UI（ui-kit 3.4.0）：總覽／Log（tail 輪詢＋regex 搜尋高亮）／Console（TX 授權流程）／DUT 管理（埠表＋本機授權）／AI Activity Timeline。
- 驗收（模擬／實機分欄）：模擬 2 MB 已知序列浸泡位元組完全一致；實機 COM10 loopback 5 分鐘 3,456,000 bytes／54,000 records 零缺失零重複零順序異常零 gap、CRC ok；OpenCode agent 端到端通過；封網檢查通過（僅 127.0.0.1）。
- 修正：開埠中途 stop 的 race 會使 session meta 永久卡在 active（僵屍 run 占用 DUT 與埠）；`_RawWriter` rotation 邊界、Win32 handle 洩漏、搜尋視窗行邊界等共 20 餘項（詳見 git log）。
- 測試 106 項（Python 3.12／3.14 雙版本）。

### 專案建立（M1）

- 建立 Dev-Toolbox 工具骨架：`tool.json`（id `bios-automation`、port 8770）、Run-Web／Run-CLI／Run-Service／Run-MCP／Run-Soak.bat（headless daemon）。
- vendor pyserial 3.5（剔除 `rfc2217.py` 與 socket urlhandler，保留 `loop://`，詳見 `VENDOR-LICENSES.md`）。
- ui-kit 3.4.0 複製入 `ui/`。

## [0.1.0]

- 開發版起始。
