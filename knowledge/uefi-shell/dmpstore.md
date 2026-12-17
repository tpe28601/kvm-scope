title: dmpstore、setvar：看和改 UEFI 變數
env: UEFI Shell
keywords: dmpstore, setvar, variable, nvram, SecureBoot, SetupMode, BootOrder, 變數, 安全開機
summary: 讀 UEFI 變數、備份到檔案、查 Secure Boot 狀態；寫入和刪除可能讓機器開不了機
risk: destroy
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出標準變數，一頁一頁看 | `dmpstore -b` | 只讀 |
| 列出全部變數 | `dmpstore -all -b` | 只讀 |
| 看一個標準變數 | `dmpstore SecureBoot` | 只讀 |
| 看其他 GUID 的變數 | `dmpstore 變數名 -guid GUID` | 只讀 |
| 把全部變數備份到檔案 | `dmpstore -all -s fs0:\vars.bin` | 改設定 |
| 從檔案寫回變數 | `dmpstore -all -l fs0:\vars.bin` | 清資料 |
| 刪除變數 | `dmpstore -d 變數名` | 清資料 |
| 看一個變數 | `setvar 變數名 -guid GUID` | 只讀 |
| 寫入一個位元組 01 | `setvar 變數名 -guid GUID =01` | 清資料 |

## 注意

- 沒寫 `-guid` 就只看 `EFI_GLOBAL_VARIABLE`。廠商的 Setup 變數要加 GUID，或用 `-all`。
- `setvar` 的等號後面**沒有資料就是刪除變數**。
- `dmpstore -d` 加 `-all` 會刪全部變數，不要用。
- 已存在的變數改不了屬性，`-bs`、`-rt`、`-nv` 只對新變數有效。
- 直接改 Setup 變數會跳過 BIOS 的檢查，能在 Setup 選單改就不要用這個。

## 怎麼讀

數值是十六進位。`SecureBoot` 為 `01` 是開啟、`00` 是關閉；`SetupMode` 為 `01` 表示還沒裝平台金鑰（PK）。
