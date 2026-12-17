title: pci、mm：PCI 設定空間與暫存器
env: UEFI Shell
keywords: pci, pcie, mm, mmio, register, config space, vendor id, device id, 暫存器, 記憶體位址, io port
summary: 列 PCI 裝置、看設定空間、讀 MMIO／IO／PCI 暫存器；mm 寫錯位址會當機
risk: destroy
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 列出全部 PCI 裝置 | `pci` | 只讀 |
| 看 Bus 0 Dev 1F Func 0，附解讀 | `pci 00 1F 00 -i` | 只讀 |
| 讀記憶體 4 bytes | `mm 地址 -w 4 -MEM -n` | 只讀 |
| 讀 MMIO 4 bytes | `mm 地址 -w 4 -MMIO -n` | 只讀 |
| 讀 IO port | `mm 80 -w 1 -IO -n` | 只讀 |
| 讀 PCI 設定空間 | `mm 0000001F0000 -w 4 -PCI -n` | 只讀 |
| 讀 PCIe 設定空間 | `mm 0000001F00000 -w 4 -PCIE -n` | 只讀 |
| 寫入 | `mm 地址 值 -w 4 -MMIO` | 清資料 |

所有數字都是十六進位。

## PCI 位址怎麼拼

- `-PCI`：`ssssbbddffrr`，依序是 segment、bus、device、function、register。
- `-PCIE`：`ssssbbddffrrr`，register 多一碼，可到 FFF。
- 前面的 0 可以省略。例：Bus 0、Dev 1F、Func 0、Reg 0 → `-PCI` 為 `0000001F0000`。

## 注意

- **讀取一定要加 `-n`**。沒加會進互動模式，提示 `>` 時打的字會直接寫進暫存器。已經進去了就輸入 `q` 離開。
- 位址要對齊 `-w` 的寬度。
- 有些暫存器讀了就會改變狀態，有些位址一碰就當機。只讀規格或任務指定的位址。
- `mm` 不會先讀再合併，寫入會蓋掉整個寬度。
