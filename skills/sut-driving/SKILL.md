---
name: sut-driving
description: 用 KVM-Scope 的 MCP 工具操作 BIOS 測試機（SUT）：讀截圖、注入鍵鼠、動作後驗證、BIOS Setup 導航與建圖。要「操作 SUT、進 Setup、改 BIOS 設定、看 POST、讀畫面、掃菜單」時使用。
---

# SUT 駕駛手冊（KVM-Scope）

AI 操作實體測試機的標準流程。原語在 MCP 工具（`capture_frame`、`hid_key`、`hid_type`、`hid_mouse`、`wait_for_log`、`get_ui_map`、`save_observation`…），這裡管「怎麼開這台車」。

## 0. 開工檢查（每次）

1. `get_sut`：拓撲與權限。`effective_permission` 不含 `console_hid` → 停，請操作者授權（授權只能由人給）。
2. `hid_status`：`ready` 要是 `true`，`backend` 要是 `ch9329`。`ready:false` 看 `reason`；模組接回或測試機上電後會自動恢復，不用重啟服務；晶片卡住時服務也會自己重開序列埠、重設晶片（`hid_status` 的 `recovery` 有紀錄）。自動恢復失敗時 `reason` 會請操作者拔插，照實回報。`backend:"fake"` 代表按鍵不會送到測試機，停下來回報。
3. 人機互斥：`_ensure_free()` 會擋「注入到別人正在操作的另一台 SUT」；同一台人機共存時，**人類按住 modifier 期間不要打字**（報告是疊加值，會變組合鍵）。
4. 影格沒開 → `open_video_device`（該機參數看 device profile，見 §8）。

畫面一閃而過、突然當掉或重開：馬上用 `record_screen`（`recent`）把前 30 秒存成影片給操作者看。

要打的指令不確定語法、或沒用過的工具：先 `find_howto`，再 `read_howto` 打開那一篇；標「改設定」「清資料」的指令，任務沒有明確要求就先問操作者。找不到就說找不到，**不要猜公司內部工具的用法**。

不確定畫面是什麼環境、該按什麼鍵、該打什麼指令：讀 [environments.md](environments.md)（POST、BIOS Setup、UEFI Shell、Windows、Linux 速查）。

## 0.5 防呆（服務端強制，繞不過去）

- **`BIOS_KEY_BLOCKED`**：畫面是 BIOS Setup（或看不出來）時，這台測試機設定的鍵（預設 Esc、F10、Ctrl+Alt+Delete）不讓 AI 按。有些圖形化 Setup 按 Esc 會直接重開機、F10 會存檔。被擋就停下來，說明你想做什麼，請操作者自己按；不要改用別的鍵或滑鼠繞過。
- **`SCREEN_NOT_CHANGING`**：連續幾次鍵鼠操作後畫面都沒變，服務會停下你的鍵鼠操作。這代表你在亂試：先 `capture_frame` 看清楚，回報目前畫面和你卡在哪；操作者按「讓 AI 繼續」後才能再送。 要知道解除了沒，看 `list_suts` 裡這台 SUT 的 `guard.stopped`，不要用送按鍵來試；沒有工具可以自己解除。
- 防呆只管 AI；操作者在網頁上按鍵不受影響。設定在「設定 › SUT › 編輯」。

## 1. 核心迴圈：observe → act → verify

```
capture_frame → 判讀畫面 → 最小動作 → 等待 → 再 capture_frame 驗證
                                        ↑ 有串口/AMT 時改 wait_for_log
```

- **一動一驗證**。連續注入不看結果是事故主要來源。結果可預期又可復原的一串動作可以合成一次 `hid_actions`，那一整串算一動，做完就驗證。
- **BIOS Setup 裡用高階動作，不要自己一鍵一鍵試**：換頁用 `bios_goto(page)`，讀整頁用 `bios_read_page`，改值用 `bios_set(option, value)`。它們每按一下鍵就重讀畫面確認有照預期變化，沒變就停下來並回報看到什麼（錯誤碼和 `screen`）；照錯誤訊息處理，不要改用 `hid_key` 硬按同一件事。`bios_set` 回傳前後值和變更計數，不會存檔；存檔和離開 Setup 交給操作者。值是用 Space（開關）或 +／- 改的；要按 Enter 開清單選的值、需要按 Enter 進去的子頁面，目前還要自己處理（每一步都用 `read_screen` 驗證）。`read_screen` 的 `tools` 會列出目前畫面適合用的工具。
- **`read_screen` 回 `kind: boot_menu`（F12 開機選單）時，`bios_*` 會拒絕（`BOOT_MENU`）**：左邊列的是開機裝置，選下去會直接開機。不要改用 `click_at` 去點裝置來代替；要進 Setup 就選選單上的 BIOS Setup，動作前先 `capture_frame`。
- **`read_screen` 回 `pointer: true`（用滑鼠操作的圖形 Setup）時，不要送方向鍵、Enter、Space**：焦點會跑到上方的開關（`side`），一按就改設定。換頁用 `bios_goto`、讀頁用 `bios_read_page`，它們會改用滑鼠點左側選單和捲軸箭頭。改值時 `bios_set` 會回 `USE_MOUSE` 和位置：先 `capture_frame` 確認，用 `click_at` 點一次，再 `read_screen` 檢查值和變更計數。有些頁（例如開機順序）改了立刻生效，計數器不一定會變。
- **`AMBIGUOUS_TARGET`：有幾個都像，不要猜**：看 `candidates`，用完整名稱重試；同名選項（例如每個 Port 都有 Status）用「群組 > 名稱」，像 `bios_set("SATA Port 1 > Status", …)`。
- **`stalled: true` 或 `VIDEO_STALLED`：看到的是舊畫面**，不要照著操作。可能在切換顯示模式、重開機或沒有訊號；等一下再 `read_screen`，一直沒恢復就請操作者看擷取裝置。
- **BIOS Setup 裡先 `read_screen`**：它等畫面穩定才讀，回傳頁面、左側選單或分頁、每個選項和目前值、焦點在哪一項、變更計數和底部按鈕。改設定前用它確認焦點和目前值，改完再讀一次確認值和變更計數有變。`confidence` 低、`focus` 是 null、值看起來不對，或要存檔前，再用 `capture_frame` 看圖。
- **先讀字，再看圖**：確認在哪一頁、某項的值、要點哪裡，用 `read_screen_text`（只看一塊就帶 `region`，更快）；等重開機或長指令，用 `wait_for_text`，不要一直截圖。`*` 是底色不同的那一列，多半就是選到的項目，但分頁和按鈕也會被標。
- **這些時候一定用 `capture_frame`**：改值前後、存檔或任何確認對話框之前；序號、金鑰、檔名這類 0/O、1/l/I 認錯就出事的內容；讀出來的字不合理，或畫面是圖示。回 `OCR_NOT_INSTALLED` 就改用截圖，並告訴使用者怎麼裝。
- **驗證帶 `since`**：`capture_frame(since=<上一張的 seq>)`。沒變只回 `changed: false`，不會重傳同一張圖；有變時先看 `changed_boxes` 指的位置。畫面有時鐘就把那一塊放進 `ignore`。改值、存檔前要看完整畫面，不要帶 `ignore`。
- 等待分級：Setup 菜單切換 150～500 ms；選單彈出另算；POST 是幾十秒級，別用截圖硬等。
- 驗證失敗：原路退一個地標重試一次；再失敗就**停下來回報**，不要盲試。

## 2. 座標換算與滑鼠（只在真的要點滑鼠時）

- `hid_mouse` 絕對座標 **0..4095**（CH9329 絕對模式原生）。像素→指令：`x_cmd = pixel_x * 4095 / frame_width`（`frame_width` 取 `capture_frame` 的寬）。
- **BIOS Setup 不收絕對報告**（實測：移動零變化）。Setup 裡滑鼠改用**相對 nudge**：`hid_mouse dx/dy`（CH9329 0x05 相對報告，±127 自動分段）——實測游標依位移精準移動。nudge 沒有位置回讀，每次動作後截圖確認落點。
- **Setup 裡點擊也要走相對**：按下／放開若掛在絕對報告上，BIOS 收不到（症状＝按幾次都沒反應）。`hid_mouse` 加 `rel:true`，或預覽選「BIOS 滑鼠」（游標對不準就按「對準游標」）。注意 BIOS 游標全域唯一：預覽有人在動時，AI 的推會互相疊加，落點交錯先想到這條。
- **要點畫面上某個位置就用 `click_at(x, y)`**（畫面像素，和 `capture_frame`、`read_screen` 的 `at` 同一套座標）：它用相對移動推游標，每移一次就比對前後畫面找出游標實際位置，最多修正 3 次才按下去；第一次會先把游標推到左上角找出來，並量出 BIOS 游標一單位走幾個像素。回 `POINTER_NOT_FOUND`／`POINTER_OFF_TARGET` 表示沒有按，先截圖。不要再自己用 `hid_mouse dx/dy` 一步步推。
- **Setup 導航仍以鍵盤為主**：高亮項就是游標，鍵盤路徑可重播、不依賴游標位置；滑鼠留給「只有可點控件」或 OS／桌面場景。

## 3. 鍵盤優先

- Setup 導航：`←→` 切 tab、`↑↓` 移選項、`Enter` 開子頁/清單、`Esc` 退回、`F10` 儲存離開（只在被要求時）、`+/-` 改值。
- 列舉值清單：`Enter` 開 → 截圖記值 → **`Esc` 關**（不選）。建圖模式全程唯讀。
- `hid_type`：US 鍵盤 ASCII；不支援中文、剪貼簿、任意 Unicode。中文環境先請人把輸入法切英文。**整行一次送**，不要一個字呼叫一次。BIOS Setup／UEFI Shell 用預設的 `safe`，已開機的 OS 可用 `speed=fast`；漏字或重複字就退回 `safe`，再不行加 `interval_ms`。
- `hid_actions`：一串已知的動作一次送完，並用 `return_frame=true` 帶回結果畫面，例如 `[{"type":"text","text":"ver"},{"type":"key","keys":"Enter"},{"type":"wait","ms":500}]`。動作之間**不會看畫面**，所以只放結果可預期、可復原的步驟；存檔、刪除、刷寫、確認對話框前一定要先看畫面，那一步單獨送。回報「前面 N 個已經送出」時先截圖，不要整批重送。
- 按鍵節律：結果不確定時，一個鍵、一次截圖。不要靠連發模擬「按住」——CH9329 每條報告都是獨立的。

## 4. 節拍與速率

- 晶片吞吐上限 ≈ **400 條/秒**（寫入端有 2.5 ms 節拍保護）；人手操作碰不到，但腳本洪水會被 newest-wins 槽丟掉——「丟了」不是錯，是設計。
- 真正的節律是 **UI 反應時間**，不是線路速度：見 §1 的等待分級。

## 5. 黑畫面／無訊號判讀

| 現象 | 判斷 | 下一步 |
|---|---|---|
| `capture_frame` 逾時、frames=0 | SUT 重啟中／睡眠／線鬆 | 等 30～60 s 再抓；仍無訊號 → console/log 判斷，別猛按鍵 |
| 有訊號但全黑 | 螢幕休眠／S3 | 一條 `Esc` 或移動一條再抓 |
| 影格裝置沒開（`closed`） | daemon 重啟過／別人關了 | `open_video_device` 重開（參數見 §8） |
| `reconnecting` 或 `lost` | 擷取卡斷線 | 服務會自動重連，等幾秒再抓；不要反覆開關 |
| `running` 但 `measured_fps` 是 0 | 測試機關機、睡眠或重開中 | 這時截到的是舊畫面，不能拿來驗證動作 |
| 訊號斷斷續續 | HDMI 線／轉接頭 | 回報操作者檢查接線，這是物理問題 |

## 6. 建圖與照圖走

**先找廠商捷徑再逐頁爬**：圖形化 Setup（focus traversal 型：方向鍵在控件間移焦點、視口跟隨）常內建「全部設定」總覽——例如 `↓` 走過左選單末項繞到右上 `VIEW ALL`，Enter 開「BIOS Settings at a Glance」整棵樹一幀到位（關閉：`Tab` 聚焦 ✕ → Enter，`Esc` 無效）。總覽頁先拿到骨架，逐頁只補「現值與可選值」。

**第一次（每個韌體版本一次，約 2～5 分鐘）**：先 `get_ui_map` 看有沒有這個 BIOS 版本的圖；沒有就跑 `bios_map_build`：它只用方向鍵（必要時 Enter）走過分頁列或左側選單的每一頁、讀完整頁、不改任何值，存進記憶，之後 `bios_set` 找不到選項時會自動查圖換頁。它不進子頁面；子頁面需要時照下面手動掃：
1. 進 Setup 後先在 Main 頁讀 BIOS 版本字串。
2. 手動掃：tab 用 `←→`、項用 `↑↓`，**按 `↓` 後畫面沒動＝到底**；逐項截圖記「名稱、現值、（唯讀打開的）可選值、按鍵路徑」。
3. 寫回記憶層：`save_observation(kind="ui", ...)`；可重用的掃法存 `save_verified_procedure`（每步要有可驗證的 expected）。

**之後**：查圖拿路徑 → 按鍵過去 → 落點驗證（高亮＝目標項，外加 2～3 個地標抽查）→ 才動作。落點驗證過不了＝圖過期，退地標重定位或局部重掃並更新。

**安全絆線**：有「N changes were made」計數器的 Setup，每刀後都看一眼；非 0 立即停。方向鍵在 focus-traversal UI 裡是「移動焦點」不是「捲動頁面」，Enter 落在 DELETE／重新排序類控件上就是破壞——盲目 Enter 是建圖最大事故源。

## 7. 安全邊界（硬規定）

- 掃描／建圖**永不**按 Enter 確認或 Save；離開用 Discard／`Esc`。
- 改設定三步：截圖記「前值」→ 動作 → 截圖記「後值」，兩張都是 evidence。
- `F10`／Save & Exit 只在任務明確要求時按。
- 電源：有 `power` 工具前不要假裝能重開機；有之後，**發脈衝 ≠ 已開機**，用 `wait_for_log` 或訊號回復證明。
- 結束必收工：`kvm_release`＋`kvm_stop`（斷線 3 秒自動釋放是最後一道，不是常規）。

## 8. 機型專屬知識在記憶層

每台機的 `open_video_device` 參數（index／format）、Setup 進入鍵（F2／Del／F1）、特殊癖好 → device profile／observation。**動任何機之前先 `search_memory`**，結果只有摘要，要看完整步驟或內容用 `get_memory(id)`，別把上台的參數硬套。
