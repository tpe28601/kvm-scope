title: reset、exit：重開機、關機、進 Setup、離開 Shell
env: UEFI Shell
keywords: reset, reboot, shutdown, exit, warm, cold, fwui, 重開機, 關機, 暖開機, 冷開機, 進 setup
summary: 從 Shell 暖開機、冷開機、關機、重開後直接進 Setup
risk: change
source: EDK II ShellPkg 內建說明（tianocore/edk2）
verified: 尚未在實機試過
---
## 指令

| 要做的事 | 指令 | 風險 |
|---|---|---|
| 離開 Shell，回到開機流程 | `exit` | 改設定 |
| 冷重開（預設） | `reset`、`reset -c` | 改設定 |
| 暖重開 | `reset -w` | 改設定 |
| 關機 | `reset -s` | 改設定 |
| 重開後進韌體設定畫面 | `reset -fwui` | 改設定 |

## 注意

- `-fwui` 要韌體支援；不支援就重開後連按 Setup 進入鍵。
- `reset -s` 之後要有人按電源鍵，或用網路喚醒，才能再開機。遠端操作時先確認有辦法開回來。
- 重開後用 `wait_for_text` 等提示文字，不要連續截圖。
