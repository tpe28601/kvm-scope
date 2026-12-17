title: drivers、devices、dh：驅動與裝置
env: UEFI Shell
keywords: drivers, devices, dh, load, unload, connect, disconnect, reconnect, handle, protocol, 驅動, 裝置
summary: 查驅動有沒有載入、管了哪些裝置、某個 protocol 在哪些 handle 上；載入測試用驅動
risk: change
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出驅動 | `drivers` | 只讀 |
| 列出裝置，一頁一頁看 | `devices -b` | 只讀 |
| 列出全部 handle | `dh -b` | 只讀 |
| 看一個 handle 的細節 | `dh 30 -v` | 只讀 |
| 哪些 handle 有某個 protocol | `dh -p diskio` | 只讀 |
| 載入驅動並接上裝置 | `load fs0:\MyDriver.efi` | 改設定 |
| 只載入、不接裝置 | `load -nc fs0:\MyDriver.efi` | 改設定 |
| 重新接上全部驅動 | `reconnect -r` | 改設定 |

## 怎麼讀 drivers

- `DRV` 是 handle 編號（十六進位），給 `dh`、`unload` 用。
- `TYPE`：`B` 是 bus driver，`D` 是 device driver。
- `#D` 是管了幾個裝置，`#C` 是產生幾個子裝置。`#D` 空白或 0 表示載入了但沒接到裝置。

## 注意

- 這裡只列遵守 UEFI Driver Model 的驅動；其他 DXE driver 用 `dh` 找。
- `load` 只對這次開機有效。
- `reconnect -r` 會讓鍵盤、畫面和磁碟短暫斷開，可能回不來，這時要重開機。
