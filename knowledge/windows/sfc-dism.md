title: sfc、dism：檢查和修復系統檔案
env: Windows
keywords: sfc, dism, restorehealth, scanhealth, 系統檔案, 修復, 損毀
summary: Windows 系統檔案疑似損毀時，先檢查、再修復
risk: change
source: Microsoft Learn「sfc」「Repair a Windows Image」
verified: 尚未在實機試過
---
## 前提

用系統管理員開 `cmd`。每一步都可能要好幾分鐘，用 `wait_for_text` 等。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 只檢查系統檔案 | `sfc /verifyonly` | 只讀 |
| 掃描元件存放區 | `Dism /Online /Cleanup-Image /ScanHealth` | 只讀 |
| 看上次掃描的結果 | `Dism /Online /Cleanup-Image /CheckHealth` | 只讀 |
| 修復元件存放區 | `Dism /Online /Cleanup-Image /RestoreHealth` | 改設定 |
| 用自己的來源、不連 Windows Update | `Dism /Online /Cleanup-Image /RestoreHealth /Source:D:\mount\windows /LimitAccess` | 改設定 |
| 修復系統檔案 | `sfc /scannow` | 改設定 |

## 順序

先 `RestoreHealth`，再 `sfc /scannow`，因為 `sfc` 要從元件存放區拿正確的檔案。

## 注意

- 測試機沒有網路時，`RestoreHealth` 通常要加 `/Source`，來源的 Windows 版本要一致。
- 這是修 Windows 的工具。正在追 BIOS 或硬體問題時，先保留現場再修。
