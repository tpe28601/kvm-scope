# Changelog

## [Unreleased]

### M1 完成（UART Log／Console 收集＋統一 Core Service＋MCP＋Web UI）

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
