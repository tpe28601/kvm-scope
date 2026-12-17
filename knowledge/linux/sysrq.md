title: SysRq：Linux 當掉時存檔、重開
env: Linux
keywords: sysrq, magic sysrq, reisub, hang, freeze, kernel panic, 當機, 沒反應, 強制重開
summary: Linux 畫面沒反應時，用鍵盤直接叫核心寫入磁碟、改唯讀、重開，比直接斷電安全
risk: destroy
source: Linux kernel 文件「Linux Magic System Request Key Hacks」
verified: 尚未在實機試過
---
用 `hid_key` 送，例如 `Alt+PrintScreen+s`。PrintScreen 就是 SysRq 鍵。

## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 看有沒有開放 | `cat /proc/sys/kernel/sysrq` | 只讀 |
| 這次開機全部開放（root） | `echo 1 > /proc/sys/kernel/sysrq` | 改設定 |
| 把資料寫進磁碟 | `Alt+PrintScreen+s` | 改設定 |
| 所有磁碟改唯讀 | `Alt+PrintScreen+u` | 改設定 |
| 馬上重開，不存檔 | `Alt+PrintScreen+b` | 清資料 |
| 結束所有程式（先禮後兵） | `Alt+PrintScreen+e`，再 `Alt+PrintScreen+i` | 清資料 |

## 安全重開的順序

`r`、`e`、`i`、`s`、`u`、`b`，每一步隔 1～5 秒，`e` 和 `s` 之後要等久一點。

## 怎麼讀 /proc/sys/kernel/sysrq

`0` 全部關閉、`1` 全部開放，其他數字是加總：16 同步、32 改唯讀、64 結束程式、128 重開。例如 176 可以同步、改唯讀、重開，但不能結束程式。

## 注意

- 重開前先存下需要的證據：畫面、UART log。
- 核心完全停住時，SysRq 也不會有反應。
