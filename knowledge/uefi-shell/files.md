title: map、ls、cp：磁碟與檔案
env: UEFI Shell
keywords: map, ls, dir, cp, copy, type, rm, del, mkdir, mv, fs0, 磁碟, 隨身碟, 檔案, 複製, 存檔, 輸出
summary: 找到隨身碟、列檔案、複製檔案、把指令輸出存成文字檔
risk: destroy
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出磁碟；剛插入就重新掃描 | `map -r` | 只讀 |
| 只加入新插的裝置，不動原有代號 | `map -u` | 只讀 |
| 切到某個磁碟 | `fs0:` | 只讀 |
| 列檔案；含子資料夾 | `ls`、`ls -r` | 只讀 |
| 列出全部，含隱藏和系統檔 | `ls -a` | 只讀 |
| 看文字檔 | `type log.txt` | 只讀 |
| 把指令輸出存成 ASCII 文字檔（會覆蓋同名檔） | `smbiosview >a fs0:\smbios.txt` | 改設定 |
| 接在原檔後面 | `ver >>a fs0:\log.txt` | 改設定 |
| 複製檔案，覆蓋前會問 | `cp fs0:\a.efi fs1:\` | 改設定 |
| 複製整個資料夾 | `cp -r fs0:\tools fs1:\` | 改設定 |
| 刪除 | `rm fs0:\a.txt` | 清資料 |

## 注意

- `fs0:` 不一定是隨身碟，重新插拔或 `map -r` 後代號可能改變。先 `ls` 看內容，確認了才寫入或刪除。
- `map -r` 會把代號重設成預設值，自己取的代號會不見；只想加入新裝置用 `map -u`。
- `cp` 加 `-q` 就不會問是否覆蓋；寫在 `.nsh` 腳本裡時一律不問。
- 複製多個檔案時，目的地必須是已存在的資料夾。

## 常見錯誤

| 現象 | 原因和處理 |
|---|---|
| 沒有 `FS` 開頭的項目，只有 `BLK` | 看不懂那個檔案系統（例如 NTFS），或磁碟沒分割。改用 FAT32 隨身碟 |
| 插了隨身碟卻看不到 | 先 `map -r`；還是沒有就換 USB 埠，或用 `devices` 看有沒有認到 |
