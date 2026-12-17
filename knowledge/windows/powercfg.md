title: powercfg：睡眠狀態、喚醒原因、耗電報告
env: Windows
keywords: powercfg, sleep, s3, s0, modern standby, wake, hibernate, sleepstudy, energy, battery, 睡眠, 喚醒, 休眠, 耗電, 電池
summary: 查支援哪些睡眠狀態、被什麼喚醒、誰擋住睡眠，以及產生睡眠和耗電報告
risk: change
source: Microsoft Learn「Powercfg command-line options」
verified: 只讀指令在 Windows 11 試過語法，其餘未試
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 支援哪些睡眠狀態，不支援的原因 | `powercfg /a` | 只讀 |
| 上次是被什麼喚醒 | `powercfg /lastwake` | 只讀 |
| 哪些裝置可以喚醒電腦 | `powercfg /devicequery wake_armed` | 只讀 |
| 有哪些喚醒計時器（管理員） | `powercfg /waketimers` | 只讀 |
| 誰正在擋住睡眠（管理員） | `powercfg /requests` | 只讀 |
| 新式待命報告（管理員） | `powercfg /sleepstudy /output C:\sleep.html` | 改設定 |
| 60 秒耗電分析（管理員，先關掉程式） | `powercfg /energy /output C:\energy.html` | 改設定 |
| 電池報告 | `powercfg /batteryreport /output C:\battery.html` | 改設定 |
| 開／關休眠（管理員） | `powercfg /hibernate on`、`powercfg /hibernate off` | 改設定 |

標「改設定」的報告指令只會產生一個檔案。

## 注意

- `powercfg /a` 列出 `Standby (S0 Low Power Idle)` 就是新式待命，這種機器通常沒有 S3。
- `sleepstudy` 只適用新式待命，預設看最近 3 天。
- 關休眠會一起關掉快速啟動。
- 讓測試機睡下去之前，先確認有辦法叫醒它：鍵盤、網路喚醒或電源鍵。
