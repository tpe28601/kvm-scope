title: wevtutil、Get-WinEvent：事件記錄
env: Windows
keywords: wevtutil, event log, get-winevent, whea, bugcheck, kernel-power, 41, 事件檢視器, 事件記錄, 異常重開, 藍屏
summary: 用指令查當機、異常斷電和硬體錯誤（WHEA）的事件，或匯出整份記錄
risk: destroy
source: Microsoft Learn「wevtutil」「Get-WinEvent」
verified: 只讀指令在 Windows 11 試過語法，其餘未試
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 最新 20 筆系統事件，文字格式 | `wevtutil qe System /c:20 /rd:true /f:text` | 只讀 |
| 異常斷電或當機後重開 | `wevtutil qe System /q:"*[System[(EventID=41)]]" /c:5 /rd:true /f:text` | 只讀 |
| 硬體錯誤 | `wevtutil qe System /q:"*[System[Provider[@Name='Microsoft-Windows-WHEA-Logger']]]" /c:10 /rd:true /f:text` | 只讀 |
| PowerShell：最近的錯誤，一行一筆 | `Get-WinEvent -FilterHashtable @{LogName='System';Level=1,2} -MaxEvents 20` | 只讀 |
| 列出全部記錄名稱 | `wevtutil el` | 只讀 |
| 匯出整份記錄 | `wevtutil epl System C:\system.evtx` | 改設定 |
| 清空記錄 | `wevtutil cl System` | 清資料 |

## 注意

- `/rd:true` 是從最新的開始列，沒加會從最舊的開始。
- 輸出很長時存檔再看：指令後面加 `> C:\log.txt`。
- 沒有符合的事件時，`Get-WinEvent` 會顯示紅色錯誤，這不是故障。
- 事件 41 只表示上次沒有正常關機，不會說明原因；再看前後的事件和 WHEA。
- 清空前先匯出，清掉就沒有了。
