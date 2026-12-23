# KVM Scope

在 Windows 電腦上看畫面、操作鍵盤滑鼠、收 UART log，遠端操作一台實體 SUT（受測機），連 BIOS Setup 和 UEFI Shell 也可以；也能透過 MCP 交給 AI 操作。

[文件](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/) · [下載最新版](https://github.com/tpe28601/kvm-scope/releases/latest) · [CHANGELOG](CHANGELOG.md)

![KVM Scope 主畫面](https://tpe28601.github.io/Dev-Toolbox/shots/kvm-scope/overview-1.png)

## 功能

- 即時畫面、截圖、錄影和存前 30 秒，斷線自動重連。
- 用 CH9329 操作鍵盤滑鼠，桌面和 BIOS 兩種滑鼠模式可以自動切換。
- 按鍵面板有常用鍵、Windows、Linux、自訂組合鍵和完整鍵盤，支援長按和連按，可以拆下來拖動，全螢幕也能用。
- 收集、搜尋、比對和匯出 UART log；授權後可以送 Serial Console 指令。
- 畫面轉文字（OCR，選用，可以用顯示卡加速）和貼上文字。
- 畫面解析，以及給 AI 用的 BIOS 換頁、改值和地圖。
- AI 權限預設只讀，只能由你在本機開放。

服務只綁 `127.0.0.1`，畫面、log 和錄影都留在這台電腦。各功能的實機驗證狀態見文件。

## 需求

- Windows 10 或 11。輕量版和原始碼需要 Python 3.11 以上。
- 看畫面：支援 UVC 的 HDMI 擷取卡。
- 操作鍵鼠：CH9329 模組和 USB 轉串口線。
- 收 log：接到 SUT UART 的序列埠。

硬體依需要準備，不用全部都有。

## 安裝與更新

- **透過 [Dev-Toolbox Hub](https://github.com/tpe28601/Dev-Toolbox)**：在「管理工具」安裝，更新也由 Hub 管理。
- **單獨使用**：到 [Releases](https://github.com/tpe28601/kvm-scope/releases/latest) 下載 ZIP，解壓後執行 `Run-Web.bat`。完整版自帶 Python；檔名有 `-lite` 的輕量版使用電腦上的 Python。有新版時頁首會出現下載圖示。

OCR 在「設定 › 模組狀態」安裝，可以線上或離線。

## 快速開始

1. 執行 `Run-Web.bat`，瀏覽器會開啟網頁（預設 port 8820）。
2. 在「設定」的 SUT 清單新增一台，選好接法和序列埠。
3. 要操作鍵盤滑鼠，到「設定 › 鍵盤滑鼠」選 CH9329 和它的序列埠。沒設定時用模擬裝置，按鍵不會送到 SUT。
4. 到「工作台」按「開啟畫面」，再按「開始操作」或直接點一下畫面。

## 文件

- [硬體與連線](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/hardware)、[控制列與鍵鼠](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/control)、[HID 設定](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/hid)
- [畫面解析與 BIOS 導航](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/bios)、[OCR 與貼上文字](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/ocr)、[錄影與聲音](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/recording)
- [AI 操作（MCP）](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/mcp)、[CLI 與疑難排解](https://tpe28601.github.io/Dev-Toolbox/kvm-scope/#cli)
- 開發參考：[MCP 用戶端設定](docs/mcp-setup.md)、[CH9329 鮑率](docs/ch9329-baud.md)、[測試案例與重跑評分](docs/test-cases.md)、[AI 操作手冊](skills/sut-driving/SKILL.md)

## 資料存放位置

`%LOCALAPPDATA%\DevToolbox\kvm-scope\`，包含 log、錄影、記憶、測試案例和設定。可以用環境變數 `BIOS_AUTOMATION_DATA` 或 `--data-dir` 換位置。

## 開發與測試

```powershell
py -3 -m unittest discover -s tests
```

程式只依賴 Python 標準函式庫和內附的 pyserial。

## 授權

[MIT](LICENSE)。第三方套件見 [VENDOR-LICENSES.md](VENDOR-LICENSES.md)。
