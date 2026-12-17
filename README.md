# KVM Scope

在 Windows 電腦上看畫面、操作鍵盤滑鼠、收 UART log，遠端操作一台實體測試機，連 BIOS Setup 和 UEFI Shell 也可以。你可以用網頁自己操作，也可以透過 MCP 交給 AI 操作。

服務只綁 `127.0.0.1`，畫面、log 和錄影都留在這台電腦。只有檢查／下載更新和安裝 OCR 時會連網。

## 功能

| 功能 | 說明 | 狀態 |
|---|---|---|
| 畫面 | HDMI 擷取卡（UVC）即時畫面、截圖、斷線自動重連 | 實機驗證過（1080p60） |
| 鍵盤滑鼠 | 透過 CH9329 操作；桌面滑鼠和 BIOS 滑鼠兩種模式、常用按鍵面板、斷線自動接回 | 實機驗證過 |
| 貼上文字、Linux 救援鍵 | 把英數文字打到測試機；同步磁碟、安全重開（REISUB） | 還沒在實機充分測試 |
| UART log | 收集、搜尋、等待特定文字、比對、匯出 | 實機驗證過（loopback） |
| Serial Console | 預設只讀，授權後才能送指令 | 實機驗證過（loopback） |
| 錄影 | 錄下畫面，或存下剛才最多 30 秒 | 還沒在實機充分測試 |
| 聲音 | 在這台電腦播放測試機的 HDMI 聲音，不錄音 | 還沒在實機充分測試 |
| 網路喚醒、滑鼠防休眠 | 從選單喚醒測試機；定時微動滑鼠 | 還沒在實機充分測試 |
| 畫面轉文字（OCR） | 框選畫面轉成可複製的文字；AI 可以讀文字、等文字出現 | 要另外安裝；實機 BIOS 還沒充分測試 |
| 任務進度與經驗記憶 | AI 中斷後可以接續，重用驗證過的步驟；依專案分開，可匯出匯入 | 可用 |
| 指令知識庫 | UEFI Shell、Windows、Linux 指令說明，標明只讀、改設定或清資料 | 可用 |
| 電源控制、BIOS 燒錄、QR code 收檔案 | — | 還沒做 |

沒有接上或沒有安裝的部分會說明原因，不影響其他功能。

## 需要的硬體

依需要準備，不用全部都有：

- **看畫面**：支援 UVC 的 HDMI 擷取卡。
- **操作鍵盤滑鼠**：CH9329 模組和 USB 轉串口線。
- **收 log、送 Console 指令**：接到測試機 UART 的序列埠。

## 安裝與更新

- **透過 Dev-Toolbox Hub**：使用 Hub 0.6.0 以上，在「管理工具」安裝。更新也由 Hub 管理。
- **獨立使用**：到 [GitHub Releases](https://github.com/tpe28601/kvm-scope/releases) 下載 ZIP，解壓後執行 `Run-Web.bat`。完整版內附 Python；檔名有 `-lite` 的輕量版需要 Python 3.11 以上。

## 快速開始

1. 執行 `Run-Web.bat`，瀏覽器會開啟網頁（預設 port 8820，被占用時看 `READY` 那一行的網址）。
2. 在「設定 › 測試機」新增測試機，選好序列埠。只有畫面和鍵鼠、沒有 UART 也可以。
3. 要操作鍵盤滑鼠，在「設定 › 鍵盤滑鼠」選 CH9329 和它的序列埠。沒設定時用的是模擬裝置，按鍵不會送到測試機。
4. 到「工作台」按「開啟畫面」，再按「開始操作」。

滑鼠反應慢時，可以把 CH9329 的鮑率從 9600 改成 115200，步驟和復原方法見 [docs/ch9329-baud.md](docs/ch9329-baud.md)。

只要背景服務、不開瀏覽器時，執行 `Run-Service.bat`。同一個資料夾只能有一個服務；已經在執行時會告訴你現有的網址。

### 安裝 OCR（選用）

到「設定 › 模組狀態」，在「畫面文字辨識（OCR）」按「安裝」：

- **線上安裝**：從 GitHub 下載 OCR 套件，約 108 MB。
- **離線安裝**：在別台電腦下載 `kvm-scope-ocr-1.0.0-win-x64.zip`（視窗裡可以複製連結），帶過來後選這個檔案。

裝好約佔 280 MB，放在資料夾底下的 `ocr`。套件自帶 Python，不會動到你的 Python，也不需要系統管理員；裝好後不需要網路。KVM Scope 會核對檔案的 SHA-256，並讀一張測試圖，通過才啟用。移除也在同一列的「管理」。

也可以用指令安裝，輕量版請把 `runtime\python\python.exe` 換成 `py -3`：

```powershell
runtime\python\python.exe tools\setup_ocr.py                 # 線上
runtime\python\python.exe tools\setup_ocr.py --zip <ZIP 檔>  # 離線
runtime\python\python.exe tools\setup_ocr.py --remove        # 移除
```

從 0.6.0 升級時，原本裝好的 OCR 可以繼續用。OCR 容易混淆 0／O、1／l／I，序號和金鑰請對照截圖。

### USB 轉串口驅動

「設定 › 模組狀態」會列出沒有驅動的 FTDI 和 WCH（CH340 等）裝置。KVM Scope 不附驅動：從視窗裡的連結到原廠下載 ZIP，再選這個檔案安裝，Windows 會要求系統管理員確認。

## 給 AI 使用（MCP）

`Run-MCP.bat` 是 stdio MCP server，提供 56 個工具；服務沒在執行時會自動啟動。Claude Code、Codex、OpenCode 的設定範例和工具清單見 [docs/mcp-setup.md](docs/mcp-setup.md)，操作測試機的手冊在 [skills/sut-driving/SKILL.md](skills/sut-driving/SKILL.md)。

每台測試機的權限預設是「只讀」：AI 只能看 log 和畫面。改成「可操作」後，AI 才能送 Console 指令和鍵盤滑鼠。權限只能由你在這台電腦上改，AI 沒有開權限的工具，它的操作都會記錄在事件時間線。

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

## 安全

- 只綁 `127.0.0.1`。會改變狀態的請求要帶 `X-Toolbox-Request: 1`，並檢查 Host、Origin、Content-Type 和大小。
- log、Console 輸出、畫面文字和記憶內容一律當成資料，不會當成指令執行。
- 依賴只有 Python 標準函式庫和內附的 pyserial 3.5（授權見 `VENDOR-LICENSES.md`）。OCR 是選用的獨立套件。

## 發布套件（完整版／輕量版）

Dev-Toolbox 根目錄的 `Pack-Updates.ps1 -Package kvm-scope` 會產生兩個 ZIP：

- `kvm-scope-X.Y.Z.zip`（完整版）：內附 Python（`runtime\python`），電腦不用裝 Python。
- `kvm-scope-X.Y.Z-lite.zip`（輕量版）：只有工具本身的檔案（含 vendor pyserial），用共用的 Python 或本機 Python 3.11 以上。

啟動檔（`Run-*.bat`）都透過 `find-python.bat` 找直譯器：內附 Python → 共用 Python → `DEVTOOLBOX_PYTHON` → `.venv` → `py`／`python`。不是從 Hub 開啟時，頁首會出現「下載更新」按鈕。

## 開發

```powershell
py -3 -m unittest discover -s tests
```

## 目錄

```
kvm_scope/   服務、網頁 API、CLI          ui/         網頁介面
mcp_server.py  MCP server                 knowledge/  指令知識庫
skills/      AI 操作手冊                  docs/       MCP 設定、CH9329 鮑率
tools/       OCR 安裝與打包、鮑率工具、實測工具  vendor/     pyserial
tests/       自動測試
```

資料放在 `%LOCALAPPDATA%\DevToolbox\kvm-scope\`（log、錄影、記憶、設定）。
