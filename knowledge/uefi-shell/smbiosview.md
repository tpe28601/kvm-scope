title: smbiosview：BIOS 版本、型號、序號、記憶體
env: UEFI Shell
keywords: smbiosview, smbios, dmi, bios version, serial, memory, 版本, 序號, 型號, 記憶體, 資產
summary: 在 Shell 裡查 BIOS 版本、系統型號與序號、CPU、記憶體插槽
risk: change
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| BIOS 廠商、版本、日期 | `smbiosview -t 0` | 只讀 |
| 系統廠商、型號、序號、UUID | `smbiosview -t 1` | 只讀 |
| 主機板 | `smbiosview -t 2` | 只讀 |
| CPU | `smbiosview -t 4` | 只讀 |
| 擴充槽 | `smbiosview -t 9` | 只讀 |
| OEM 字串 | `smbiosview -t 11` | 只讀 |
| 每支記憶體的大小和速度 | `smbiosview -t 17` | 只讀 |
| 各類型的數量統計 | `smbiosview -s` | 只讀 |
| 全部存成檔案 | `smbiosview -a >a fs0:\smbios.txt` | 改設定 |

## 注意

- 類型編號是十進位，照 SMBIOS 規格。
- 一次看一種類型，輸出才不會捲出畫面；要全部就存檔。
- 序號在畫面上容易把 0／O、1／I 認錯，用截圖或存檔比對。
