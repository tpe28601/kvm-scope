# KVM Scope

以 **AI Agent 操作實體測試機**為目的的 KVM Scope MCP Server（Dev-Toolbox 工具）。
單一 MCP Server 涵蓋全部硬體功能；UART Log／Console 為第一階段，Video（UVC）與 Operational Memory（任務 checkpoint＋經驗記憶）已上線，HID（CH9329）／OCR／Power 為預留模組。

**完全離線運行**：無遙測、無外部 API、無 CDN；MCP／CLI／Web UI 共用同一 Core Service daemon（只綁 127.0.0.1）。

靜態封網檢查（M1-9）：全部原始碼僅引用 `127.0.0.1`／`localhost`；vendor pyserial 已移除 rfc2217／socket urlhandler，保留的 `loop://` 為行程內迴環，無任何外連路徑。

## 功能狀態（模擬／實機分欄，未驗證不宣稱完成）

| 功能 | 開發 | 模擬測試 | 實機驗證 |
|---|---|---|---|
| UART Log 收集／查詢／等待／匯出 | 完成（M1-5） | 綠（單元＋整合＋2 MB 已知序列浸泡：位元組完全一致、rotation、CRC） | ✅ COM10 loopback 5 分鐘 3.4 MB：54000/54000 records 零缺失／零重複／零順序異常／零 gap、CRC ok |
| Serial Console（讀取預設；TX 需授權） | 完成（M1-6） | 綠 | ✅ TX 3.4 MB 經本機授權（console_hid）由 daemon 路由送出，loopback 全數收回 |
| DUT 管理＋Event Timeline | 完成（M1-4） | 綠 | ✅ 穩定 key 註冊認回 COM10；事件鏈與審計完整 |
| MCP 工具組（OpenCode／Codex／Claude Code／Strata） | 完成（M1-7，現 49 工具） | 綠（子程式端到端） | ✅ OpenCode agent 端到端：daemon 自動拉起、TX 被拒（readonly）、wait task、審計 Timeline |
| Web UI（Log／Console／AI Activity／Video） | 完成（M1-8、M2-1） | 綠（瀏覽器檢查零 console 錯誤） | DUT 表＋實埠列舉＋COM10 開停收集＋Video 分頁列裝置 ✅ |
| Video（UVC 擷取） | 完成（M2-1） | 綠（38 項：FakeMf 狀態機＋HTTP 契約＋MCP schema＋卡死孤離＋MJPEG 串流） | ✅ 全鏈路：枚舉／開 MJPG 1080p60／影格內容在瀏覽器可見（手機→HDMI→擷取卡）／MJPEG 即時串流 60 fps／驅動卡死可復原（拔源→close 回 abandoned→立即重開成功） |
| Operational Memory（Session Checkpoint＋記憶資料層） | 完成（Mem-1） | 綠（51 項：checkpoint 重啟還原、未驗證拒寫鐵律、DB 降級 503、HTTP 契約、MCP 端到端） | ✅ daemon 重啟後 checkpoint 完整還原（SQLite WAL）；其餘裝置端自動填報屬 Mem-2／3 |
| 記憶專案＋匯出匯入（§12.10） | 完成（Mem-1.5） | 綠（26 項：專案 CRUD／作用域搜尋、v1→v2 遷移、`.bamem.zip` checksum 拒收、衝突 keep-both／skip／overwrite、匯入冪等、HTTP 契約、body 上限、CLI 端到端） | ✅ 兩 daemon（A 機匯出 → B 機匯入）經 CLI 實測：來源標記 `imported_from`、跨專案隔離、重用前須三段檢查（強制在 Mem-4）；切換／匯入匯出不做成 MCP 工具，AI 無法自我提權或灌入記憶 |
| HID（CH9329／CH9329F） | 預留（M2b） | — | — |
| OCR（RapidOCR） | 完成：讀文字與位置、等文字出現；選單地圖未做 | 綠（假子程序） | 單張即時畫面與自製 BIOS／Shell 圖；實機 BIOS 尚未驗證 |
| Power／Reset、BIOS Flash | 預留（介面） | — | — |

未安裝／未實作的模組會回報明確的「不可用＋原因」狀態，不影響其他功能。

## 快速開始

```bat
Run-Service.bat        :: 起 Core Service daemon（headless，port 8820）
Run-Web.bat            :: 同上並開瀏覽器
Run-CLI.bat tools     :: CLI：列出全部工具
```

Hub（Dev-Toolbox）啟動亦可；實際 port 由 READY 行回報。同一資料夾只能有一個 Core Service：已有一個在跑時，再啟動會回 `ALREADY_RUNNING`（exit 5）並告知現有網址，不會把執行中的收集標成中斷。

## CLI

CLI 與 MCP 共用同一組工具與參數檢查（daemon 沒跑時自動拉起），呼叫記入 Event Timeline（`cli.tool_call`）。

```bat
Run-CLI.bat tools                                    :: 列出工具與參數
Run-CLI.bat status                                   :: Core Service 狀態
Run-CLI.bat list_duts
Run-CLI.bat tail_log session_id=<id> max_bytes=4096  :: key=value，值能解析成 JSON 就當 JSON
Run-CLI.bat wait_for_log --args "{\"session_id\":\"<id>\",\"pattern\":\"Shell>\"}"
Run-CLI.bat capture_frame --out shot.jpg
Run-CLI.bat --json list_ports                        :: Dev-Toolbox JSON 格式
Run-CLI.bat --out team.bamem.zip memory-export      :: 匯出目前專案記憶封包（本機操作）
Run-CLI.bat --in team.bamem.zip memory-import       :: 匯入封包（可加 dry_run=true）
```

exit code：0 成功、1 失敗、3 參數錯誤、5 Core Service 起不來。CLI 同樣**沒有**開權限或關服務的指令；專案**切換**只能在本機 Web UI（匯出／匯入 CLI 可做，寫入目標專案需已存在或由 Web UI 建立）。

## MCP

單一 MCP Server（stdio JSON-RPC 2.0），`mcp_server.py` 於 daemon 未運行時自動以 headless 拉起。設定範例見 `docs/mcp-setup.md`（OpenCode／Codex／Claude Code／Strata）。

權限四級：`readonly`（預設）／`console_hid`／`power`／`flash`。**Console TX 由 Core Service 強制驗證，AI 無法自行開權限**；所有操作記入 Event Timeline。

## 安全與離線政策

- 只綁 127.0.0.1；非 GET 需 `X-Toolbox-Request: 1`＋Host／Origin／Content-Type 檢查＋1 MB 上限（僅 `/api/memory/import` 放寬至 24 MB 以載入記憶封包）＋JSON reject_constant（TOOL-SPEC 安全規則全套）
- 本機行程即操作者信任邊界：AI 一律經 MCP 工具；提權只能由本機 Web UI／CLI 明確操作
- 硬體輸出（log／console／畫面文字）與**記憶內容**一律視為**資料**，不作為指令解讀；記憶工具永不觸碰硬體權限
- 依賴：Python 3.11 以上的 stdlib＋vendor pyserial 3.5（`VENDOR-LICENSES.md`）；零安裝

## 發布套件（完整版／輕量版）

Dev-Toolbox 根目錄的 `Pack-Updates.ps1 -Package kvm-scope` 會產生兩個 ZIP：

- `kvm-scope-X.Y.Z.zip`（完整版）：內附 Python（`runtime\python`），電腦不用裝 Python。
- `kvm-scope-X.Y.Z-lite.zip`（輕量版）：只有工具本身的檔案（含 vendor pyserial），用共用的 Python 或本機 Python 3.11 以上。

啟動檔（`Run-*.bat`）都透過 `find-python.bat` 找直譯器：內附 Python → 共用 Python → `DEVTOOLBOX_PYTHON` → `.venv` → `py`／`python`。不是從 Hub 開啟時，頁首會出現「下載更新」按鈕（有設定公開更新來源後才會檢查）。

## 開發

```powershell
# 測試（3.12 與 3.14 都要綠）
py -3.14 -m unittest discover -s tests
py -3.12 -m unittest discover -s tests
```

里程碑與驗收標準見專案計畫（M1：UART Log＋Console＋DUT＋Timeline＋MCP＋Web；M2 起 Video／HID）。

## 目錄

```
tool.json  core→kvm_scope/{core,cli,web}  ui/  vendor/serial/  tests/  docs/  examples/
資料目錄：%LOCALAPPDATA%\DevToolbox\kvm-scope\（sessions、events、settings、listener.json）
```
