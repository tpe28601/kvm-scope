title: bcfg：看和改 UEFI 開機項目
env: UEFI Shell
keywords: bcfg, boot order, BootOrder, 開機順序, 開機項目, 開機選單, driver option
summary: 列出、新增、刪除、調整開機項目；改 NVRAM，改之前先存一份現況
risk: destroy
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出開機項目 | `bcfg boot dump` | 只讀 |
| 連裝置路徑一起列 | `bcfg boot dump -v` | 只讀 |
| 列出 driver 項目 | `bcfg driver dump` | 只讀 |
| 存下現況 | `bcfg boot dump -v >a fs0:\boot.txt` | 改設定 |
| 在第 3 個位置加入一項 | `bcfg boot add 3 fs0:\EFI\Boot\bootx64.efi "My USB"` | 改設定 |
| 同上，但路徑只從分割區開始記 | `bcfg boot addp 3 fs0:\EFI\Boot\bootx64.efi "My USB"` | 改設定 |
| 把第 3 項移到第一個 | `bcfg boot mv 3 0` | 改設定 |
| 刪除第 3 項 | `bcfg boot rm 3` | 清資料 |

## 注意

- 編號是**十六進位**，從 0 開始，是清單上的位置。新增、移動或刪除後位置會變，每次都重新 `dump` 再做下一步。
- `add`、`rm`、`mv` 會一起更新 `BootOrder`。
- 要換隨身碟插的 USB 埠仍能開機，用 `addp`。
- 刪錯了沒有復原指令，只能照 `boot.txt` 重新加回去。

## 確認結果

再跑一次 `bcfg boot dump -v`，看名稱、位置和路徑。實際順序要重開機才看得到。
