# 環境速查：開機階段、BIOS Setup、UEFI Shell、OS

先判斷「現在在哪」，再選做法。按鍵名稱可直接給 `hid_key`，指令用 `hid_type` 輸入後再 `hid_key Enter`。

標「需同意」的動作會改變測試機狀態或中斷工作：任務沒有明確要求就先問操作者。

## 1. 從畫面判斷環境

| 畫面 | 環境 | 先做什麼 |
|---|---|---|
| 廠商標誌、進度條、開機碼 | POST | 要進 Setup 就立刻按進入鍵（§2）；否則等 |
| 選單、分頁、`F10 Save` 之類提示 | BIOS Setup | 用鍵盤；滑鼠要用相對模式（`dx/dy`、`rel:true`） |
| `Shell>` 或 `FS0:\>` | UEFI Shell | 直接打指令（§3） |
| `Press ESC in N seconds to skip startup.nsh` | Shell 啟動倒數 | 要手動操作就按 `Escape`；不按會執行 `startup.nsh` |
| 裝置清單（硬碟、USB、PXE） | 開機選單 | `↑↓` 選、`Enter` 開機、`Esc` 離開 |
| `Start PXE over IPv4` | 網路開機 | 等逾時或按 `Esc` |
| Windows 標誌、轉圈 | OS 載入中 | 等，不要按鍵 |
| 時鐘大字、無輸入框 | Windows 鎖定畫面 | 按一次 `Space` 叫出登入框；密碼由操作者輸入 |
| 藍底「需要復原金鑰」 | BitLocker 復原 | 停下來回報，金鑰由操作者輸入 |
| 藍底錯誤碼 | Windows 當機 | 先截圖存證，不要按鍵 |
| `login:` 或 `user@host:~$` | Linux 文字主控台 | 打指令（§5） |

## 2. POST 與 BIOS Setup

進入鍵依廠牌不同，以開機畫面提示和 device profile 為準。常見的有：

| 用途 | 先試 | 其他可能 |
|---|---|---|
| 進 Setup | `F2` | `Delete`、`F1`、`F10`、`Escape` |
| 開機選單 | `F12` | `F11`、`F9`、`F8`、`Escape` |

- 按鍵窗口只有幾秒，看到 logo 才按通常來不及。**先**呼叫 `boot_key(sut_id, key="F2")`（開機選單用 `F12`），**再**讓 SUT 重開機：它等畫面變黑才開始按，看到 Setup 或開機選單就停。用 `get_task` 看結果；`reason` 是 `booted` 或 `timeout` 就是沒進去，等 OS 起來後重來。
- 不要用 `hid_key` 的 `repeat` 搶開機熱鍵：多按的鍵會被韌體留著，之後才跑出來，可能誤入別的功能。
- 進到開機選單後，左欄的開機裝置點第二下就會直接開機，要動作前先看畫面。
- POST 很快或鍵盤太晚被認到時，改由 OS 指定下次進 Setup（§4、§5），比搶按鍵可靠。
- 改過記憶體或 CPU 設定後，第一次開機可能黑畫面數分鐘（記憶體訓練）。有 log 就看 log，不要急著斷電。
- Setup 常見鍵：方向鍵移動、`Enter` 進入、`Esc` 返回、`+`／`-` 改值、`F9` 載入預設值（需同意）、`F10` 儲存離開（需同意）。各家不同，先看畫面上的說明列。
- 灰色選項通常是被別的設定或管理員密碼鎖住，不是按鍵沒送到。
- 改 Secure Boot、TPM、開機模式前，先確認 OS 有沒有 BitLocker（§4），否則下次開機會要求復原金鑰。

## 3. UEFI Shell

先 `map -r` 列出磁碟，再輸入 `fs0:` 切換。路徑用反斜線，指令不分大小寫。

| 要做的事 | 指令 |
|---|---|
| 重新掃描並列出磁碟 | `map -r` |
| 切到第一個檔案系統、列檔案 | `fs0:` 然後 `ls` |
| 分頁顯示（輸出超過一頁時） | 指令後加 `-b`，例如 `help -b` |
| 指令說明 | `help <指令>` 或 `<指令> -?` |
| Shell 與韌體版本 | `ver` |
| 看文字檔 | `type 檔名` |
| 執行程式 | `程式.efi` |
| 開機項目清單 | `bcfg boot dump -v` |
| 驅動、裝置、handle | `drivers`、`devices`、`dh` |
| PCI 裝置 | `pci` |
| SMBIOS 資訊 | `smbiosview` |
| UEFI 變數（只讀） | `dmpstore -b` |
| 記憶體配置 | `memmap -b` |
| 輸出存檔（ASCII） | `<指令> >a fs0:\out.txt` |
| 離開 Shell | `exit` |

- 以下需同意：`reset`（重開機；`-w` 暖開機、`-s` 關機）、`bcfg boot add/rm/mv`、`dmpstore -d`、`setvar` 寫入、`mm` 寫入、`rm`、`cp` 覆蓋、`format` 類工具、任何燒錄工具。
- `fs0:` 不一定是隨身碟，順序會隨插拔改變。用 `ls` 看內容確認後再寫入。
- 看不到 USB 磁碟：檔案系統要是 FAT32，插好後再 `map -r`。
- `is not recognized as an internal or external command`：多半是路徑不對，或精簡版 Shell 沒有這個指令。
- 跑到一半要停：`Ctrl+C`。

## 4. Windows

- 開程式：`Win+R` → 打 `cmd`、`powershell`、`msinfo32`、`devmgmt.msc` → `Enter`。需要系統管理員權限時用 `Ctrl+Shift+Enter`，再處理 UAC 對話框。
- 打指令前先截圖確認輸入法是英文。中文輸入法會吃掉字母，用 `Shift` 或 `Win+Space` 切換。
- 先確認焦點視窗再打字；`Alt+Tab` 切換，`Win+D` 回桌面。
- 桌面用絕對座標點擊即可，不需要相對模式。

| 要做的事 | 指令 |
|---|---|
| BIOS 版本 | PowerShell：`Get-CimInstance Win32_BIOS` |
| 系統資訊 | `msinfo32` |
| BitLocker 狀態（管理員） | `manage-bde -status` |
| 下次開機進 Setup（管理員，需同意） | `shutdown /r /fw /t 0` |
| 進進階啟動選單（需同意） | `shutdown /r /o /t 0` |
| 重開／完整關機（需同意） | `shutdown /r /t 0`、`shutdown /s /t 0` |

- 開始功能表的「關機」可能是快速啟動，不算完整的冷開機。驗證冷開機用 `shutdown /s /t 0`。
- 畫面全黑：先按 `Shift` 喚醒螢幕。`Ctrl+Alt+Delete` 有反應代表 OS 還活著。
- 不要用電源鍵或 `Win+X` 選單猜測目前狀態；先截圖。

## 5. Linux

- 桌面開終端機：`Ctrl+Alt+T`（多數 Ubuntu 類桌面）。切到文字主控台：`Ctrl+Alt+F3`，切回圖形通常是 `Ctrl+Alt+F1` 或 `F2`。

| 要做的事 | 指令 |
|---|---|
| BIOS 版本 | `sudo dmidecode -s bios-version` |
| 這次開機的核心訊息 | `sudo dmesg \| less`（`q` 離開） |
| UEFI 開機項目 | `efibootmgr -v` |
| 下次開機進 Setup（需同意） | `sudo systemctl reboot --firmware-setup` |
| 重開／關機（需同意） | `sudo reboot`、`sudo poweroff` |

- `sudo` 要密碼時停下來，請操作者輸入。

## 6. 沒有反應時，依序排除

1. `hid_status`：`ready:false` 就看 `reason`，模組接回或測試機上電後會自動恢復，不用重啟服務。`backend:"fake"` 代表按鍵根本沒送出去。
2. `chip.usb_connected:false`：測試機沒認到鍵鼠，可能關機或 USB 沒插好。
3. `video_status`：`reconnecting` 表示正在自動重連；`running` 但 `measured_fps` 是 0，表示沒有新畫面，截圖會是舊的。
4. 以上都正常，用可逆的小動作測試：Setup 按一次 `↓` 再 `↑`；OS 按 `CapsLock` 後看 `chip.caps_lock` 有沒有變，再按回來。`caps_lock` 約 2 秒更新一次。
5. 還是沒反應，等 30 秒再截圖比對。畫面完全沒變才判斷為當機，回報操作者，不要自行斷電。
