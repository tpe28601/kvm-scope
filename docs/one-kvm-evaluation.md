# One-KVM 整合評估（E1，2026-12-17）

評估 [mofeng-git/One-KVM](https://github.com/mofeng-git/One-KVM) 是否與本工具重疊、要不要整合。**結論：本工具限定 Windows 運行的前提下，不引入 One-KVM**；把它當作硬體後端會換掉本專案已完成且做得更細的 K1 層，換到的三項能力有更便宜的補法。

## 背景

需求是「給人的低延遲畫面（WebRTC／H264／RTSP／VNC／RustDesk）、音訊、USB 網路」三項能力，並確認 One-KVM 是否已涵蓋。評估時本工具定位不變：Windows 上的 AI 感知與自動化層（UART log ＋ 驗證 ＋ 記憶）。

## 查證方式

- One-KVM：`git clone --depth 1`，commit `e5bab5f`（2026-12-08）。能力判定以 `src/platform/windows.rs` 的編譯期宣告為準，不用 README／文件站描述。
- 本工具：`core/kvm.py`、`core/hid.py`、`core/video.py`、`web_api.py`、`web.py`，加上當時 `service_status` 實測回傳。
- One-KVM 現況：2.7k stars、414 commits、43 releases、LGPL-3.0、Rust ＋ Vue 3。

## One-KVM 的 MCP 介面

`http://<device>:8080/mcp`，Streamable HTTP ＋ Bearer token（`src/mcp/mod.rs:18-20`）。共 8 個工具（`src/mcp/tools.rs:79-193`）：

| 工具 | 作用 |
|---|---|
| `one_kvm_get_status` | 視頻信號、解析度、HID 能力、全域佇列長度 |
| `one_kvm_screenshot` | 原生解析度 JPEG，可給 quality 1–100，不縮放不裁切 |
| `one_kvm_execute_actions` | 1–32 個鍵鼠動作批次，座標正規化 [0,1]，可附執行後截圖 |
| `one_kvm_power` | ATX `press_short`／`press_long`（強制關機）／`reset` |
| `one_kvm_wake_on_lan` | 對指定 MAC 送魔術封包 |
| `one_kvm_list_media` | 列出已上傳 ISO/IMG 與掛載狀態 |
| `one_kvm_mount_media` | 依 `image_id` 掛到空槽，預設 CD-ROM＋唯讀 |
| `one_kvm_unmount_media` | 只卸載指定 `image_id` |

認證：`Authorization: Bearer okvm_...`，服務端比對 SHA-256（常數時間）；Origin 標頭缺失時放行，故非瀏覽器客戶端可用（`src/mcp/mod.rs:41-81`）。請求本體上限 64 KB（`src/mcp/mod.rs:99`）。

## 平台能力（`src/platform/windows.rs`）

| 項目 | Windows | Linux |
|---|---|---|
| 影像擷取 | `directshow_uvc`、`mjpeg`（:11） | V4L2 |
| 編碼 | 僅 ffmpeg 軟編 h264/h265/vp8/vp9、mjpeg（:13-20） | VAAPI／QSV／NVENC／AMF／RKMPP／V4L2M2M 硬編 |
| HID | **僅 `ch9329`**（:21）；OTG 與藍牙限 Linux（`src/hid/factory.rs:110-115`） | OTG＋CH9329＋藍牙 |
| ATX | `serial`、`wol`（:23），無 GPIO、無法偵測 LED | GPIO＋relay，可偵測電源／硬碟 LED |
| 虛擬媒體 MSD | **`unsupported on Windows`**（:24） | ISO／IMG／Ventoy |
| OTG（USB 網路、USB mic） | **`unsupported on Windows`**（:25） | NCM／ECM／RNDIS、UAC |
| 音訊 | `wasapi`＋opus（:26） | ALSA＋opus |
| 擴充 | 僅 `windows_safe`（:29） | gostc／easytier／frp |

## 需求逐項判定

| 需求 | 本工具現況 | 判定 |
|---|---|---|
| 給人的低延遲畫面 | **已實作**：`GET /api/video/stream` 以 `multipart/x-mixed-replace` 輸出 MJPG passthrough，ring buffer 的整張 JPEG 直接送出、不二次編碼（`web_api.py:122-190`、`web.py:252-255`）；NV12 高畫質模式編碼後的 JPEG 亦放行；每張影格帶 `X-Captured-Utc-Ms`，`?fps=N` 可節流，網頁端播放器只畫最新一張（2026-12-17 實測端到端 7～19 ms，不含擷取卡內部延遲） | 延遲已量到、數字就在畫面上；BIOS setup 場景 MJPEG 夠用，不需要 WebRTC |
| 人接手鍵鼠 | **已實作**（K1）：`core/kvm.py` 有 session、輸入協議、特殊鍵、審計 | 不缺 |
| WebRTC H.264 | 無 | 自建需編碼管線＋ICE／TURN，數週級；是 One-KVM 最厚的一块 |
| RTSP | 無 | 用 ffmpeg 轉接即可，見下節 |
| VNC／RustDesk | 無 | 屬便利而非需求，第三方 server 可湊 |
| 音訊 | 無 | Windows `wasapi` 可用，但**取決於擷取卡有無音訊通道**；且 wasapi 擷取的是 KVM 主機上的錄音裝置 |
| USB 網路 | 無 | **One-KVM 在 Windows 同樣做不到**（`otg: unsupported`）。實務解法：給 SUT 插一條 USB 轉網路線（實體網卡），不需要 gadget。若目的是 PXE，本來就該用實體網口 |

## 重疊範圍

重疊僅 3 個能力（截圖、鍵鼠注入、文字輸入），且本工具實作的 `hid_type` 與 `one_kvm_execute_actions` 的文字輸入限制逐字相近（US 鍵盤、ASCII、LF、Tab，不支援剪貼簿與任意 Unicode）。

本工具另有 40 餘個工具為 One-KVM 完全沒有：UART／SOL 序列埠與 console、session log 一級資料（CRC-32 `verify_session`、`compare_sessions`、gap／reconnect 計數、`export_log`）、`wait_for_log` 條件等待、記憶層（observation、evidence 綁定的 verified procedure、UI map、device profile、專案、checkpoint）、多 SUT＋權限模型＋事件時間線。

## 不引入的理由

1. **交換比不划算**：Windows 上 One-KVM 多出來的只剩 RTSP、音訊、ATX＋WOL 三項。CH9329 的 COM port 與擷取卡只能有一個擁有者，採用它必須把 `capture_frame`、`hid_*`、K1 全改走 HTTP。
2. **換出去的是安全與稽核資產**：K1 有斷線 3 秒自動釋放按鍵（`core/kvm.py:22`，搭配網頁 heartbeat）、每批輸入重查 `console_hid`（`core/kvm.py:88-93`，權限被降立即 stop）、打字只記長度不記內容（`core/kvm.py:174`）、本地單一授權路徑 `POST /api/permission`。One-KVM 明確不做仲裁——`tools.rs:100`：「No client ownership, tasks or cancellation」，多操作者要「coordinate externally」。這些是淨損失。
3. **一半想要的東西在 Windows 拿不到**：MSD（掛 ISO 開機，刷 BIOS／裝 OS 的硬需求）、OTG USB 網路、硬體編碼全部限 Linux。
4. 採用等於引入第二個常駐服務＋Rust 上游相依（43 releases，迭代快），而本工具的 daemon 已有自己的服務生命週期、診斷與更新機制。

## 缺口的補法

| 缺口 | 做法 | 成本 |
|---|---|---|
| ATX 電源 | 串口繼電器板（與 One-KVM Windows 的 `atx: ["serial"]` 同類），用現成 `core/uart.py` 驅動，新增 `power` 工具＋以 `wait_for_log` 驗證開機完成。**不可把「已發脈衝」當成「已開機」**（One-KVM `tools.rs:115` 亦如此提醒） | 低 |
| RTSP | `ffmpeg -f mjpeg -i http://127.0.0.1:<port>/api/video/stream -c copy -f rtsp rtsp://...`；或先確認 NVR 能否直接吃 MJPEG／snapshot URL，可能免轉碼 | 低 |
| 音訊 | 先查擷取卡型號有無音頻回傳；有則 wasapi 存檔當 evidence，不做即時串流（POST beep 用 UART log 或 GPIO 更可靠） | 低 |
| WebRTC | 僅在實測 MJPEG 延遲不可接受後才做；優先試提高 fps、降 JPEG quality、確認走 MJPG passthrough | 高 |

## 何時重新評估

出現任一項，應重啟評估並改採 **Linux SBC 當 KVM host**（本工具保留 UART＋驗證＋記憶＋人機仲裁，經 One-KVM 的 MCP 呼叫鍵鼠，座標 `x/4095` 換算）：

- 需要掛 ISO／IMG 開機媒體（Windows 無 MSD）。
- 需要 OTG USB 網路或 USB mic。
- 需要 GPIO 電源與 LED 偵測。
- 需要硬體編碼的低 CPU 低延遲串流、或 SUT 斷電重啟時 KVM 必須不受影響。

另註：SUT 若為 vPro 機型，Intel AMT 本身提供 SOL 與 KVM（本機 `COM3` 即 AMT SOL），但封閉、無法配合 CH9329 實體注入、依賴企業管理棧，不當主路徑。

## 審查發現（已結案 2026-12-17）

`core/kvm.py` 的 `_ensure_free()` 只在「人正在操作**另一台** SUT」時擋 AI 注入；人與 AI 操作**同一台** SUT 時不擋，而 AI 的 `key()`／`type_text()` 過去會先呼叫 `self.state.release_all()`，把操作者正按住的鍵（例如 POST 期間按著的 F2）鬆掉，且網頁端不會知道。**決定照 One-KVM 做**：One-KVM 的 `src/hid/input_session.rs` 對「斷線釋放」的規則是 *release only this connection's held inputs, never reset an idle peer*，並在 doc comment 明言 connection-wide reset 是該避免的做法（多客戶端同鍵衝突被標為未解的 ownership policy 問題，其 MCP 注入走 `send_keyboard_confirmed` 直入、不做全域預清）。本工具跟進：`key()`／`type_text()` 不再 `release_all()`（`tap_combo` 本來就只按放自己的 code），人類的鍵不會再被 AI 鬆掉。保留的已知限制與 One-KVM 相同：人類按住 modifier 時 AI 打字會變成組合鍵（報告是疊加值）、人機同按同一鍵會互相干擾——這是「單一主控端」前提下雙邊共有的未解問題。測試：`tests/test_kvm.py` 的 `test_ai_key_does_not_release_human_held_key`、`test_ai_type_text_keeps_held_modifier_pressed`。

## 後續行動

- [x] 量測 `/api/video/stream` 端到端延遲：2026-12-17 以影格自帶的 `X-Captured-Utc-Ms` 比對，daemon 收到擷取卡 → 本機客戶端中位數 17.9 ms（不節流 60.5 fps；`?fps=30` 為 30.0 fps），瀏覽器端顯示延遲 7～19 ms。擷取卡內部（HDMI 進 → USB 出）那一段量不到。**判定：不需要 WebRTC。**
- [x] 量測「動手 → 看到」的分解：HTTP 到 daemon 收下 1 ms；指標移動到影格裡看到變化中位 79 ms，其中約 70 ms 是擷取卡 HDMI 進 → USB 出的固有成本（MJPG 79 ms 對 NV12 80 ms，換格式無效）；9600 線路容量 74 條/秒（掃動 2 秒送出 3833 次移動，只有 155 條真的寫入）。
- [x] 決定是否把 CH9329 鮑率改到 115200：2026-12-17 已執行（`SET` 腳有拉出來、救援路徑成立後才動手）。寫入成功、讀回 `115200`、`hid.json` 同步；指標端到端中位 79 → 46 ms。寫入後另發現晶片 400 條/秒的吞吐 Cliff，以寫入節拍修正，細節見 `docs/ch9329-baud.md`。
- [x] 確認擷取卡有無音頻回傳：**有**（2026-12-17 Windows 裝置樹：UGREEN `VID_345F PID_2130` 除視訊外並暴露 UAC 介面，本機出現音訊端點 `Digital Audio Interface (UGREEN HDMI Capture)`，Status OK——DUT 經 HDMI 輸出的音效會進到這台 PC 的可錄取輸入；實際錄製/串出屬後續功能，尚未實作）。CH9329 模組已確認：FT232R `COM10` → CH9329 韌體 `V3.4`。
- [ ] 決定是否實作電源控制（優先序最高：重開機與強制關機是 BIOS 測試高頻需求）。2026-12-17 更新：KVM 主機經裝置樹確認是 vPro（`Intel(R) Active Management Technology - SOL (COM3)` 在列）；**若 SUT 也是 vPro 且 AMT 已佈署，AMT 的 CIM BootService（16992）可做開機／硬重置／關機，順帶 SOL 文字**——探 SUT 的 16992/16994 再決定要不要買繼電器板。
- [x] 確認 `_ensure_free()` 的人機互斥語意：2026-12-17 照 One-KVM 修正，AI 注入不再 `release_all()` 鬆人類的鍵（詳見上節「審查發現」）。

## 參考

- One-KVM repo：<https://github.com/mofeng-git/One-KVM>（commit `e5bab5f`）
- One-KVM MCP 文件：<https://docs.one-kvm.cn/feature_usage/mcp>
- 本專案 K1：CHANGELOG「K1 Web KVM」、`core/kvm.py`
- 本專案 V3：CHANGELOG「V3 高畫質模式」、`core/wic.py`
