title: pnputil：裝置與驅動程式
env: Windows
keywords: pnputil, driver, device manager, inf, yellow bang, 驅動, 裝置管理員, 驚嘆號, 安裝驅動
summary: 列出有問題的裝置、查和安裝驅動、重新掃描硬體，不用開裝置管理員
risk: destroy
source: Microsoft Learn「PnPUtil Command Syntax」
verified: 只讀指令在 Windows 11 試過語法，其餘未試
---
## 前提

安裝、刪除、停用要用系統管理員。有些選項只有較新的 Windows 才有。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出有問題的裝置（Win10 1903 起） | `pnputil /enum-devices /problem` | 只讀 |
| 列出已接上的裝置 | `pnputil /enum-devices /connected` | 只讀 |
| 看一個裝置用了哪些驅動（Win10 2004 起） | `pnputil /enum-devices /instanceid "裝置ID" /drivers` | 只讀 |
| 列出第三方驅動 | `pnputil /enum-drivers` | 只讀 |
| 匯出全部第三方驅動 | `pnputil /export-driver * D:\drivers` | 改設定 |
| 安裝一個驅動 | `pnputil /add-driver D:\drv\x.inf /install` | 改設定 |
| 安裝整個資料夾 | `pnputil /add-driver D:\drv\*.inf /subdirs /install` | 改設定 |
| 重新掃描硬體 | `pnputil /scan-devices` | 改設定 |
| 移除驅動 | `pnputil /delete-driver oem12.inf /uninstall` | 清資料 |

## 注意

- 裝置 ID 含有 `&`，一定要用雙引號包起來。
- `/add-driver` 只裝排名最高的驅動，不會硬蓋掉比較新的版本。
- 移除網卡、USB 或顯示驅動可能讓遠端操作中斷。先匯出，再移除。
- 不要隨便加 `/reboot`，會直接重開機。
