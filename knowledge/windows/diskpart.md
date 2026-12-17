title: diskpart：磁碟與分割區
env: Windows、WinPE
keywords: diskpart, partition, format, fat32, gpt, mbr, usb, esp, 分割區, 格式化, 隨身碟, 磁碟
summary: 列出磁碟、指定磁碟代號、做 FAT32 隨身碟；選錯磁碟會清掉整顆資料
risk: destroy
source: Microsoft Learn「diskpart」「clean」「format」「assign」「select disk」
verified: 尚未在實機試過
---
## 前提

用系統管理員執行 `diskpart`，看到 `DISKPART>` 提示後再輸入下面的指令。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出磁碟 | `list disk` | 只讀 |
| 選一顆 | `select disk 1` | 只讀 |
| 看選到的是哪一顆 | `detail disk` | 只讀 |
| 列出分割區、磁碟區 | `list partition`、`list volume` | 只讀 |
| 給代號 | `assign letter=S` | 改設定 |
| 拿掉代號 | `remove letter=S` | 改設定 |
| 清掉整顆的分割資訊 | `clean` | 清資料 |
| 每個磁區都寫 0 | `clean all` | 清資料 |
| 建立分割區 | `create partition primary` | 清資料 |
| 快速格式化 | `format fs=fat32 quick` | 清資料 |
| 離開 | `exit` | 只讀 |

## 動手清除之前

1. `list disk` 看容量，找出目標。
2. `select disk N`，再 `detail disk` 看型號。
3. 截圖給操作者確認是這一顆，得到同意才 `clean`。**`clean` 不會再問一次，也不能復原。**

## 注意

- `list disk` 前面有 `*` 的是目前選到的那顆。
- UEFI 開機隨身碟用 FAT32；Windows 內建格式化對 FAT32 大小有限制，大容量隨身碟先建小一點的分割區。
- 做完用 `list volume` 確認檔案系統和代號。
