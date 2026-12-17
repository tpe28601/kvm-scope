title: manage-bde：BitLocker 狀態、暫停、復原金鑰
env: Windows
keywords: manage-bde, bitlocker, recovery key, suspend, 復原金鑰, 加密, 暫停保護
summary: 更新 BIOS 或改 Secure Boot、TPM、開機設定之前，先查 BitLocker 並暫停保護
risk: destroy
source: Microsoft Learn「manage-bde status」「manage-bde protectors」「manage-bde off」
verified: 尚未在實機試過
---
## 前提

用系統管理員開 `cmd`。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 看每個磁碟的狀態 | `manage-bde -status` | 只讀 |
| 只看 C 槽 | `manage-bde -status C:` | 只讀 |
| 看保護方式和復原金鑰（畫面會出現金鑰） | `manage-bde -protectors -get C:` | 只讀 |
| 暫停保護，重開一次後自動恢復 | `manage-bde -protectors -disable C:` | 改設定 |
| 暫停到手動恢復為止 | `manage-bde -protectors -disable C: -RebootCount 0` | 改設定 |
| 恢復保護 | `manage-bde -protectors -enable C:` | 改設定 |
| 完全解密（很久） | `manage-bde -off C:` | 改設定 |
| 刪除保護方式 | `manage-bde -protectors -delete C:` | 清資料 |

## 注意

- 看 `Protection Status`：`Protection On` 就要先暫停，再做 BIOS 更新、改 Secure Boot、TPM 或開機模式。
- 更新要重開不只一次時，用 `-RebootCount` 指定次數，或設 0 之後手動恢復。
- 暫停期間磁碟等於沒有保護，做完要恢復。
- **復原金鑰不要抄進記憶、log 或回報。** 開機時要求輸入，停下來請操作者處理。
