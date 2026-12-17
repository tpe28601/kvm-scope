title: ifconfig、ping：Shell 網路
env: UEFI Shell
keywords: ifconfig, ping, dhcp, ip, network, pxe, 網路, 網卡, 固定 ip
summary: 查網卡、取得 DHCP 或設固定 IP、測試連線
risk: change
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出網卡和 IP | `ifconfig -l` | 只讀 |
| 只看一張網卡 | `ifconfig -l eth0` | 只讀 |
| 用 DHCP 取得 IP | `ifconfig -s eth0 dhcp` | 改設定 |
| 設固定 IP | `ifconfig -s eth0 static 192.168.0.5 255.255.255.0 192.168.0.1` | 改設定 |
| 設 DNS（要先是固定 IP） | `ifconfig -s eth0 dns 192.168.0.8` | 改設定 |
| 測試連線 | `ping 192.168.0.1` | 只讀 |

## 注意

- 設完 DHCP 要等幾秒，再用 `ifconfig -l eth0` 看有沒有拿到 IP。
- `ifconfig -l` 沒有列出網卡：BIOS 的網路堆疊可能沒開，或沒有這張網卡的 UEFI 驅動。
