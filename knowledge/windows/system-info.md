title: 系統資訊：BIOS 版本、Secure Boot、TPM、開機模式
env: Windows
keywords: systeminfo, msinfo32, win32_bios, secure boot, confirm-securebootuefi, tpm, get-tpm, uefi, 版本, 序號, 型號, 安全開機
summary: 用 PowerShell 查 BIOS 版本、型號、序號、Secure Boot、TPM 和 UEFI 開機模式
risk: read
source: Microsoft Learn「Confirm-SecureBootUEFI」「Get-Tpm」「Win32_BIOS」
verified: 只讀指令在 Windows 11 試過語法，其餘未試
---
## 指令（PowerShell）

| 要做的事 | 指令 | 風險 |
|---|---|---|
| BIOS 版本和序號 | `Get-CimInstance Win32_BIOS` | 只讀 |
| BIOS 日期 | `(Get-CimInstance Win32_BIOS).ReleaseDate` | 只讀 |
| 廠商、型號 | `Get-CimInstance Win32_ComputerSystem` | 只讀 |
| 主機板 | `Get-CimInstance Win32_BaseBoard` | 只讀 |
| Secure Boot 是否開啟（管理員） | `Confirm-SecureBootUEFI` | 只讀 |
| TPM 狀態（管理員） | `Get-Tpm` | 只讀 |
| UEFI 還是 Legacy 開機 | `$env:firmware_type` | 只讀 |
| Windows 版本 | `winver` | 只讀 |
| 全部資訊，圖形介面 | `msinfo32` | 只讀 |

## 怎麼讀

- `Confirm-SecureBootUEFI`：`True` 是開啟、`False` 是關閉。出現 `Cmdlet not supported on this platform` 表示不支援，或是用 Legacy 開機。
- `Get-Tpm`：看 `TpmPresent`、`TpmReady`、`TpmEnabled`。
- 序號容易讀錯 0／O、1／I，用截圖比對。
