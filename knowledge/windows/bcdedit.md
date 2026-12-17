title: bcdedit：Windows 開機設定、測試簽章、核心除錯
env: Windows
keywords: bcdedit, bcd, testsigning, debug, boot menu, safeboot, 開機設定, 測試模式, 核心除錯, 安全模式
summary: 看和改 Windows 開機項目；開測試簽章或核心除錯前要先處理 BitLocker 和 Secure Boot
risk: destroy
source: Microsoft Learn「BCDEdit Command-Line Options」「BCDEdit /set」「BCDEdit /debug」
verified: 尚未在實機試過
---
## 前提

用系統管理員開 `cmd`。PowerShell 會把 `{current}` 當成程式碼，要寫成 `'{current}'`。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 看目前設定 | `bcdedit /enum` | 只讀 |
| 看全部，含韌體開機項目 | `bcdedit /enum all` | 只讀 |
| 先備份 | `bcdedit /export C:\bcd.bak` | 改設定 |
| 還原備份（會先清掉現有項目） | `bcdedit /import C:\bcd.bak` | 清資料 |
| 開／關測試簽章 | `bcdedit /set testsigning on`、`bcdedit /set testsigning off` | 改設定 |
| 開／關核心除錯 | `bcdedit /debug on`、`bcdedit /debug off` | 改設定 |
| 下次進安全模式 | `bcdedit /set {current} safeboot minimal` | 改設定 |
| 取消安全模式 | `bcdedit /deletevalue {current} safeboot` | 改設定 |

## 注意

- 改之前先 `manage-bde -status`。BitLocker 開著時改開機設定，下次開機可能要輸入復原金鑰，見 `windows/manage-bde`。
- Secure Boot 開著時不能開測試簽章，會回「受安全開機原則保護」之類的訊息。
- 改完要正常關機或重開才會生效。
- 安全模式的設定會一直留著，用完一定要取消。
