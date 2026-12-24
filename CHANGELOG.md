# Changelog

## [Unreleased]

- 測試案例新增「這頁所有選項都已列入」勾選：確認整頁沒有漏項後，重跑評分會把畫面多讀出來的選項也計為錯題，並統計整頁的漏讀與多讀數量。只抽問一兩題的案例不受影響。
- 修正建 BIOS 地圖自動存案例時，同平台不同台 SUT 的頁面會互相覆蓋；現在會依各自的 SUT 分開保存。
- 修正損壞但仍是合法 JSON 的測試案例檔（如 `frames` 為空或 `answers` 為 `null`）會讓整份案例清單與評分中斷；現在只標示該筆讀不出來，其他案例照常使用。
- 修正測試案例與評分把相近頁名（如 `Processor` 與 `Processors`）當成同一頁，導致存圖混頁、跨頁未攔截或答錯頁仍算對；選圖也改為連同群組與列類型一起比對。
- 自動存的測試案例，`left_out` 改名為 `not_asked` 並附說明：它是「讀到了、但沒有做成題目」的選項數，不是漏讀的數量。舊案例照樣能用。
- 用滑鼠操作的圖形 BIOS，`read_screen` 和 `bios_read_page` 會讀出單選圓點選了哪一個（`value`）和全部選項（`choices`）；看不出選了哪個時，`value` 是空的。灰色、目前不能改的項目會標 `disabled`。文字模式的 BIOS 還不會標。
- 修正用滑鼠操作的圖形 BIOS，長頁捲動後同一項被重複列入，整頁還被標成不完整：現在依文字在頁面上的位置接合，每一項只列一次；停在畫面邊緣、被切掉一半的文字，會換成後來完整看到的內容。藍色開關沒認出來時，改看旁邊的 ON／OFF 文字，不會漏掉目前值。真的對不起來時仍會標成不完整。
- 修正開機熱鍵：重開機的黑畫面不到 2 秒時也會按鍵，條件是黑畫面之後的畫面只列出開機熱鍵（例如 F2 BIOS Setup），而且只在它還在畫面上時按。寫成句子的說明（例如 Press F2 to enter Setup）可能是說明頁，沒有看到重開機就不按。擷取短暫中斷，或螢幕關掉後回到桌面時，也不再連按。
- 修正 F12 開機選單被當成 BIOS Setup：現在要看到只有 Setup 才有的內容（變更計數、F10: Save、可改的選項、Setup 的分頁名稱），`bios_*` 動作才會做。分不清時 `read_screen` 回 `unclear`，`bios_*` 回 `SCREEN_UNCLEAR`，不送任何鍵，請操作者看截圖確認。
- 修正 AI 改 BIOS 設定或建地圖時，畫面自己跳回別頁仍繼續做：現在每次讀畫面都核對頁面，跳頁就停下並回 `PAGE_CHANGED`，不會改到別頁的同名選項；建地圖會重讀那一頁一次，還是不對才停。讀不到頁面標題，或分不清是不是同一頁（例如 Processor 和 Processors）時，先重讀兩次、不送按鍵，還是不確定就停。重讀過的頁會標示可能不完整。
- 測試案例可以在建 BIOS 地圖時自動存（預設關閉，在 紀錄 › 測試案例 打開）：每頁存成一個案例，答案先帶入讀到的內容並標成「待確認」，逐題或整頁確認後才計分。重建地圖不會一直累積相同的頁，存檔失敗也不影響地圖。
- 新增「紀錄 › 測試案例」：替存下來的畫面標正確答案（頁面、群組、選項、目前值、焦點，或「應回報無法確認」和原因），再重跑評分。可以重新辨識圖片或只重跑規則，會列出整筆正確率、錯在哪個欄位、應拒答卻作答的題數，單張和捲動頁分開算，也能比較兩次結果看有沒有退步。重跑只讀存檔，不會動到擷取卡、鍵鼠或設定。用法見 [docs/test-cases.md](docs/test-cases.md)。
- 工作台的「畫面解析」可以把目前的畫面存成測試案例：保留原始影格、同一張影格的讀取結果、影格序號、多久以前的畫面、有沒有停住，以及程式版本。捲動的長頁可以把好幾張畫面放在同一個案例。畫面可能含機器序號和公司內容，所以只存在這台電腦的資料夾，匯出記憶時不會帶走，AI 也讀不到。
- AI 可以看懂並操作用滑鼠操作的圖形 BIOS Setup（左側選單以色條標示目前頁、上方有開關的那種）。`read_screen` 會認出色條、藍色和灰色開關、頁面標題，以及下面還有沒有內容；`bios_goto`、`bios_read_page`、`bios_map_build` 改用滑鼠點左側選單和捲軸箭頭，不送任何按鍵，避免方向鍵跑到上方的開關而誤改設定。換頁後以頁面標題確認；變更計數增加就停下來。
- 這種介面的 `bios_set` 不會按鍵，會回 `USE_MOUSE` 和選項的位置。`bios_map_build` 有一兩頁打不開時，其他頁照樣存下來，並列出打不開的頁。
- 修正 `bios_map_build` 在長頁捲到底後中止、前面的頁也沒存：捲軸不再移動或消失就換下一頁，每頁點箭頭的次數有上限；中途停下時，已走完的頁會先存進地圖，沒走到的頁保留舊地圖的內容。
- 修正 AI 點擊時找不到滑鼠游標的兩種情況：游標久沒動被 BIOS 藏起來，以及移動時捲軸等大塊畫面跟著重畫。
- AI 找 BIOS 選項和頁面時，編號不同就不算同一個（例如 Boot Option #1 和 #2、IPv4 和 IPv6），只容許 0/O、1/l 這類看錯。有兩個以上都像、分不出來時會停下（`AMBIGUOUS_TARGET`），找不到時也會列出相近的名稱（`candidates`）。以前可能選到相鄰的那一項。
- 擷取畫面停住時不再當成「已穩定」：`read_screen` 多回 `frame_age_ms`（最新一張畫面是多久以前的）和 `stalled`（超過 1 秒沒有新畫面），`bios_*` 和 `click_at` 會停下並回 `VIDEO_STALLED`，不照舊畫面繼續操作。
- 同一頁有同名選項時（例如每個 SATA Port 都有 Status），`bios_read_page` 和 BIOS 地圖會全部保留，並在 `group` 記下它上方的標題；捲動時重複看到的同一項仍只算一次。`bios_set` 遇到同名選項會停下並列出候選，可以用「群組 > 名稱」指定。
- MCP 用戶端設定文件改成三種用戶端都呼叫 `Run-MCP.bat`，只要填 KVM Scope 的資料夾位置，不用再填 Python 的位置。
- AI 的工具說明補上：鍵鼠被停下（`SCREEN_NOT_CHANGING`）時，可以從 `list_suts` 的 `guard.stopped` 查有沒有解除，不用再送按鍵去試。
- 修正在一個專案新增「取代舊流程」的記憶時，會讓另一個專案的舊紀錄失效：現在只能取代同一個專案的紀錄，否則不儲存並說明原因。流程被取代很多次時，讀最舊的那筆也會直接告訴 AI 目前有效的 ID。
- 修正開機熱鍵 `boot_key` 可能按到執行中的系統：桌面上出現「Press F2 to rename」這類文字，或畫面只黑一下又回到桌面時，不再當成重開機。要黑屏接在「Restarting」或 BIOS Setup 之後、持續 2 秒以上，或顯示沒訊號，才開始按。按下取消時如果正在等別的按鍵送完，之後也不會再補送。
- 修正 AI 換頁可能停在名稱相近的另一頁：人在 CPU Configuration 要去 GPU Configuration 時，以前會當成已經到了，BIOS 地圖也會把 CPU 的內容記成 GPU 頁。用舊版建的地圖如果有這種相近的頁名，請重建一次。
- 修正 AI 可能改到另一個群組的選項：指定「CPU > Power Management」，畫面上卻只有 GPU 群組時，以前會改到 GPU 的那一個。現在名稱裡只要有一個字不同（CPU／GPU、RX／TX、Read／Load）就不算同一個，只容許看錯的字元（0/O、1/l、rn/m）、標點，以及長單字裡錯一個字母。找不到指定的群組時會停下，並列出同名選項各在哪個群組。
- F12 開機選單不再被當成 BIOS Setup：`read_screen` 會回 `kind: boot_menu`，`bios_goto`、`bios_map_build`、`bios_set`、`bios_read_page` 在這個畫面會拒絕（`BOOT_MENU`）並說明原因，不送任何按鍵或點擊。以前左邊的開機裝置可能被當成頁面點下去，直接開機。操作者自己用鍵鼠不受影響。
- AI 可以在開機時自動連按 F2、F12 等熱鍵（新工具 `boot_key`）。先呼叫、再讓 SUT 重開機：確定 SUT 在重開機後才開始按（黑畫面每秒 1 次、有畫面每秒最多 4 次，一輪最多 54 次），看到 BIOS Setup 或開機選單就停，系統已開機或時間到（預設 2 分鐘）也會停。停下後先安靜 3 秒再看一次畫面，才回報結果。工作台會顯示正在連按，操作者可以按「停止連按」。這台 SUT 設定不讓 AI 按的鍵（預設 Esc、F10）不能拿來連按。目前只用模擬的開機過程測過。
- AI 可以用 ID 讀回某一筆記憶的完整內容（新工具 `get_memory`）：流程的每個步驟和預期結果、觀察的完整資料、引用的證據。以前搜尋和清單只給摘要，也不能用 ID 查。只讀目前專案，要讀其他專案得寫明 `project_id`（搜尋結果會附上）；已作廢的不提供內容，有新版時會告訴 AI 改讀哪一筆。
- 讓工具在 Hub 裡用自己的瀏覽器執行緒（回應加 `Origin-Agent-Cluster: ?1`）：別的工具忙碌時，這個工具和 Hub 不會跟著停住。
- 修正：鍵鼠模組（CH9329）短暫忙碌時，滑鼠會停住很久。以前只要漏回一次狀態查詢，滑鼠就停約 0.5 秒；安靜超過約 0.6 秒會被當成斷線，還去試別的鮑率，約 6 秒才恢復。現在查詢時不擋住滑鼠，停頓只剩模組自己忙碌的時間；安靜 1.5 秒以上才算沒有回應，恢復也不再換鮑率。排隊的滑鼠移動會合併，不會塞滿而被丟掉。用模擬的模組重現和驗證，還沒在實機跑。
- 畫面卡頓診斷也會找出「在動滑鼠，SUT 畫面卻完全沒變」的停頓，並記錄鍵鼠模組有沒有回應、送出鍵鼠花多久、影像串流有沒有重接。以前這種停頓不會算進去。
- BIOS 滑鼠進入畫面時不再先跳到左上角，會從上次離開的地方直接跟著走。重新對齊改在滑鼠離開畫面時做。第一次進入，或 SUT 重開機、換解析度、AI 動過滑鼠之後，仍會先對齊一次。
- SUT 忙碌、漏收滑鼠移動時，BIOS 滑鼠會自己校正：游標停下約半秒後，從畫面找出它實際的位置，歪了就補回來。游標的樣子從畫面學來；找不到或分不清楚時不動。目前只用模擬的 BIOS 畫面測過。
- 全螢幕時 Esc 和 Win 鍵在 Hub 裡也能送到 SUT（長按 Esc 離開全螢幕），需要支援的 Hub 版本。以前只有直接用瀏覽器分頁打開時才行。攔不到時會提示改用按鍵面板。
- 修正：全螢幕裡打開的按鍵面板，離開再進全螢幕就關掉。現在全螢幕和一般畫面各自記住。
- 修正：鍵鼠模組斷線又連上後，按鍵面板被關掉。現在斷線時按鍵只會變淡，連上就能繼續按。

## [0.8.1] - 2026-12-23

- 修正：總覽的「開始使用」步驟跑版（圓點被壓扁、看不到勾勾、多出粗橫線）。原因是和 OCR 安裝進度共用了同一個樣式名稱。現在四個步驟排成一排，視窗變窄時改成兩排或一行一步。
- 修正：操作過 SUT 的鍵鼠，或 AI 按過鍵之後，總覽的「最近事件」和紀錄裡的 AI 活動可能停止更新或是空白。0.7.0 之後才有這個問題。

## [0.8.0] - 2026-12-23

### OS 畫面辨識變快、可選顯示卡加速（2026-12-22）

- 讀過的行不再重新辨識：每一行字和之前讀過的比對（只看字本身，不管框的位置差幾個像素），一樣的就直接沿用。捲動網頁、在選單裡移動、重新解析同一個畫面時，大部分的行都不用重認；在我的電腦上，同一張約 100 行的畫面第二次讀，從約 2.8 秒降到約 1 秒。只差一個字的行（例如時鐘跳一秒）和沒把握的行都會重新辨識。
- 小字和沒把握的行改成整批放大重讀，並記住結果；以前是一行一行讀，而且每次重來。在瀏覽器的新聞頁（約 95 行、20 行要重讀）上，同一頁再讀一次，顯示卡從約 1.9 秒降到約 0.5 秒，CPU 從約 2.3 秒降到約 1.9 秒。
- 安裝或更新 OCR 套件前會先列出目前版本、裝完的版本、這版的改變、來源和大小，確認後才開始；以前選完檔案就直接安裝。
- 修正：換了 OCR 套件或切換 CPU／顯示卡之後，設定頁在下一次讀畫面之前仍顯示舊的狀態。
- 修正：用顯示卡辨識時，辨識程式載入會一次多用 2～3 GB 記憶體，被記憶體保護誤認成影像擷取漏記憶體而關掉畫面。辨識程式現在分開計算，超過 8 GB 才處理，而且只重開辨識程式，不關畫面。
- 讀畫面時，等畫面停住的同時就先辨識，讀完再確認畫面沒變才採用；以前是等完才開始讀。讀的途中畫面變了就重讀，不會拿到舊畫面的結果。
- 畫面上有一塊一直在動（廣告、載入中動畫、影片縮圖）時，不再每次都等滿 4 秒：認出一直在動的區塊，其他地方停住就算好了。結果的 `moving` 會列出這些區塊；在動的部分超過畫面 35% 時照舊等待。
- 開始操作的步驟變少：直接點一下畫面就開始操作（這一下不會送給 SUT）；離開工作台或重新整理頁面，回來會自動接著操作。自己按「結束操作」、換 SUT 或出錯時不會自動接。
- 滑鼠模式新增「自動」（預設）：開始操作、滑鼠回到畫面或解析度改變時讀一次畫面，看到 BIOS Setup 用 BIOS 滑鼠，看到作業系統用桌面滑鼠，認不出來就維持原樣。需要文字辨識（OCR）；自己選了模式就不再自動切。
- 操作中可以在這個頁面的輸入框（搜尋 log、Console）打字，不會送到 SUT；點一下畫面就換回 SUT。
- 「開始操作／結束操作」、「按鍵」、「全部放開」移到工具列左邊同一個位置，按鍵面板的「按法」緊跟在按鍵後面；完整操作時會記住按鍵面板上次有沒有打開。
- 按鍵面板改成分頁，一次只看一種：「常用」（開機、BIOS 常用鍵和方向鍵）、「Windows」、「Linux」、「我的」和「完整鍵盤」。按鍵改成等寬、對齊的格子，組合鍵下面寫著用途；每台 SUT 各自記住上次看的那頁。Windows 新增工作管理員、Win+R／X／E／I／D／L，Linux 新增終端機、文字主控台、回桌面、Ctrl+C、Ctrl+D。
- 全螢幕控制列重新整理成一排：新增「開始操作／結束操作」和滑鼠模式，沒開始操作時也能直接按「按鍵」。最上緣中間多了一個小把手，點一下就打開控制列。鍵鼠有狀況時只留一小條說明，不再整排蓋著畫面。
- 全螢幕時按鍵面板一律浮著、可以拖動，滑鼠移開也不會消失；通知訊息現在在全螢幕也看得到。
- 按鍵面板可以「拆下」：浮在影像上，不占版面，按住左上角的點點或最上面那排的空白處就能拖動，全螢幕也能用；按「放回」回到原位。位置和有沒有拆下會記住，視窗變小時會自動往內移，不會跑到看不到的地方。
- 「完整鍵盤」頁可以點出任何按鍵；Ctrl、Shift、Alt、Win 點一下先記著，和下一個鍵一起送出，再點一次取消。
- 工具列新增「按鍵」：不用按「開始操作」，就能用畫面上的按鈕送 F2、Del、Ctrl+Alt+Del 和自訂組合鍵；這台電腦的鍵盤和滑鼠照常使用，不會被接管。再按一次就關閉並放開所有按鍵。
- 按鍵面板的按法新增「連按」：點一下開始一直重複按，再點一下停止。另外新增「實體鍵盤長按時連按」：按住實體鍵盤的按鍵時重複送出「按下、放開」，每秒約 5 次，適合開機時搶 F2、F12；預設關閉。
- 全螢幕改成預設「滿版」：畫面放大到貼齊螢幕，比例不變，大螢幕上不再四邊都是黑邊。控制列可以切回「1:1」，會記住選擇。
- 修正：切換右側的「Log／畫面解析」時，影像的 1:1 顯示會跳回「符合視窗」。
- 操作中和全螢幕的控制列新增「截圖」：把 SUT 目前的畫面複製成圖片，可以直接貼上，也能存成檔案。以前開始操作後就沒有截圖按鈕。
- 修正：BIOS 滑鼠離開影像再進來後位置歪掉。現在每次進入影像都會自動重新對齊（先把 SUT 的游標推到左上角，再移到你的滑鼠位置，約 0.4 秒），對齊完才送出點擊；拖曳中不會重新對齊。影像旁的黑邊當成影像邊緣，不再漏掉位移。
- 「對準游標」會順便量出 BIOS 游標一單位走幾個像素，每台 SUT 各自記住；不是 1:1 的 BIOS 也能對上。目前只用模擬的 BIOS 游標測過，還沒在實機跑。
- 修正：重新載入頁面後直接停在「設定 › 模組狀態」時沒有去讀狀態，OCR 顯示卡加速會顯示成「CPU」（實際設定沒有變）；「鍵盤滑鼠」子頁也有同樣問題。服務重開後設定頁現在也會自動重讀，並寫明目前用的是顯示卡還是等待載入。
- 用顯示卡時，辨識模型在背景載入時就全部準備好，第一次讀畫面不用再等。
- 「畫面變了自動解析」改成每 1 秒檢查一次（原本 2 秒）。
- 設定 › 模組狀態多了「OCR 顯示卡加速」，可以選 CPU 或顯示卡。顯示卡用 DirectML，Windows 10 以上的 NVIDIA、AMD、Intel 顯示卡都可以用；在我的電腦（RTX 3060 Ti）上，22 張畫面的中位數從 1.5 秒降到 0.5 秒，讀出的字和 CPU 一樣。不能用時會自動退回 CPU，並在設定頁說明原因。
- OCR 套件更新為 1.1.0：引擎換成 onnxruntime-directml 1.24.4（也能用 CPU 跑，CPU 的辨識結果和 1.0.0 相同），下載約 117 MB，安裝後約 291 MB。已安裝 1.0.0 的電腦仍可使用，設定頁會顯示「可更新」；還是 1.0.0 時選「顯示卡」會退回 CPU，設定頁會說明。

### 畫面解析變快，以及兩個穩定性修正（2026-12-22）

- 畫面解析只重新辨識有變的地方：和上一次比對畫面，只讀變了的區塊（會擴大到碰到的整行字），其他沿用上一次的結果。在 BIOS 裡按一下方向鍵，通常只有一兩塊在變，量到的辨識時間從整張的 1.5～2.6 秒降到 0.1～0.8 秒（在我的電腦上）。換頁這類大範圍變化（超過畫面 35%）、變化超過 6 塊、解析度改變，或連續 15 次只讀部分之後，都會自動整張重讀。「畫面解析」分頁會標出這次是整張、只讀部分還是沿用；按「重新解析」一定整張重讀，AI 的 `read_screen` 也可以帶 `full: true`。
- 開著畫面時，文字辨識程式不再因為閒置 10 分鐘就關掉；開啟擷取卡時也會先在背景載入，第一次解析不用等載入模型。關掉畫面後，閒置 10 分鐘照舊會關。
- 修正：影像子程序回報錯誤時，擷取執行緒會直接結束，畫面一直停在「啟動中」也沒有錯誤訊息。現在會標成中斷並顯示原因，並照原本的方式自動重連。
- 修正：建立或修改專案後讀回資料的那一步沒有在鎖裡，多個請求同時進來時可能互相干擾。

### 修正：UART log 與介面用詞（2026-12-19）

- 讀到 log 結尾、沒有新內容時，不再誤顯示「讀取失敗，3 秒後重試」。
- 直接開啟紀錄頁時，同一段 log 不再載入兩次；快速切換紀錄也不會混到上一份的內容。
- 介面和提示訊息的「測試機」統一改成「SUT」。只改顯示文字，設定檔與 API 欄位不變。
- `docs/mcp-setup.md` 的工具表補上 `read_screen`、`bios_*` 和 `click_at`，不再寫死工具數量，並由測試確認和程式一致。

### BIOS 滑鼠自動校正：`click_at`（2026-12-19）

- 新增 AI 工具 `click_at(x, y)`：用畫面像素指定位置點下去，BIOS Setup 裡也能用。BIOS 只收相對移動、也不回報游標在哪，所以它每移一次就比對前後兩張畫面，找出游標實際落在哪裡，差太多就再修正，最多 3 次，對準了才按（按鍵用相對報告，BIOS 才收得到）。
- 第一次使用時會先把游標推到左上角再移出來，找出游標和它的大小，並量出 BIOS 游標一單位走幾個像素（不一定是 1:1）；之後每次移動也會繼續校正這個比例。有人在網頁上動過游標也沒關係，下一次移動時會重新找到。
- 找不到游標（畫面在變、游標被藏起來、鍵鼠沒連上）或修正 3 次還沒對準，就不按，回報原因。畫面上有時鐘之類小地方在變不影響判斷。
- 目前只用模擬的游標測過（含非 1:1 和加速），還沒在實機跑。

### BIOS 高階動作與 BIOS 地圖（2026-12-19）

- 新增 AI 工具 `bios_goto`（換到某個分頁或左側選單頁）、`bios_read_page`（讀整頁，長的頁面會往下捲再把焦點放回原位）、`bios_set`（把某個選項改成某個值）、`bios_map_build`（建 BIOS 地圖）。每按一下鍵都會等畫面穩定再讀一次，確認焦點、頁面或值有照預期變化；沒變、焦點跑掉、或可選的值裡沒有要的值，就停下來回報看到的畫面和已經按過的鍵，不會繼續亂按。名稱比對容許 OCR 認錯一兩個字。
- 這些動作在背景執行，一次只跑一個，可以用 `cancel_task` 取消；每個動作最多按 60 次鍵（建地圖 600 次）。只用方向鍵、Enter、Space 和 +／-，不會按 Esc 或 F10，也不會存檔。改值後若變更計數沒增加會提醒。
- `bios_map_build` 走過分頁列或左側選單的每一頁，不改任何值，把每頁的選項存進記憶（`get_ui_map` 看得到），並用 Main 頁上的 BIOS 版本區分；同一版本重建會取代舊的。之後 `bios_set` 在目前頁面找不到選項時，會查地圖自動換到對的頁面。
- `read_screen` 會列出目前畫面適合用的工具；畫面不是 BIOS Setup 時，`bios_*` 會回 `SCREEN_NOT_BIOS`。
- 還不支援：要按 Enter 開清單選的值、需要按 Enter 進去的子頁面（建地圖也不會進去）、Insyde 那種用 F5／F6 改值的 Setup。目前只用模擬的 Setup 和兩張測試畫面驗證過，還沒在實機跑。

### 修正：CH9329 連續送滑鼠時的間距（2026-12-19）

- 送給 CH9329 的影格之間要隔 2.5 ms，以前用的時鐘在 Windows 上一格是 15.6 ms，有時量不出間距，兩個影格會緊貼著送出（滑鼠動很快時晶片可能回 checksum 錯誤）。改用高精度時鐘；原本偶爾失敗的測試 `test_flooded_moves_never_outrun_the_chip_on_the_wire` 現在很少失敗，但電腦很忙時仍可能偶爾失敗。

### 畫面解析：AI 拿到整理好的畫面（2026-12-19）

- 新增 AI 工具 `read_screen`（`POST /api/screen/read`）：等畫面穩定（預設連續 0.5 秒沒變，最多等 4 秒）才辨識，回傳畫面類型（BIOS Setup、UEFI Shell、開機畫面、作業系統或認不出來），BIOS Setup 再加上頁面、左側選單或上方分頁（哪一個被選到）、每個選項和目前值、焦點在哪一項、「N changes were made」變更計數、底部按鈕、按鍵說明和說明文字。`confidence` 表示有多少內容對得上；低的時候會附上全部文字，AI 應該改看截圖。
- 圖形化的 Setup 用青色框找焦點，開關（ON／OFF）直接從圖判斷；文字模式的 Setup 用字的顏色找焦點，`[Enabled]` 這類值會去掉括號。很小或沒把握的字會放大、必要時反白後再讀一次。這些都在 OCR 套件的程式裡做，不用另外安裝。
- 工作台右側新增「畫面解析」分頁（和 Log 切換），顯示 AI 看到的內容；畫面變了會自動重新解析，畫面沒變時不會重跑辨識。
- 用的是擷取卡送來的原始 JPEG，不是網頁上的預覽。
- 目前只用兩種自己做的測試畫面驗證過（圖形化和文字模式各一）。各家 BIOS 的版面不同，實機上讀錯的地方請截圖給我調整；勾選框還沒有樣本，所以還不會判斷。

### 自訂組合鍵與長按（2026-12-19）

- 按鍵面板新增「我的」：按「＋ 新增」可以直接在框裡按鍵錄下組合鍵，或點 Ctrl、Shift、Alt、Win 再選一個鍵。存在這台電腦（資料夾裡的 `key_combos.json`），每台測試機共用。在按鈕上按右鍵可以改名、調整位置或刪除，最多 30 個。
- 面板右邊新增「按法」，影響所有按鍵按鈕：「點一下」和以前一樣；「按住 N 秒」按下去、過 N 秒再放開（0.5 到 30 秒）；「按住不放」點一下按下、再點一下放開，按著的鍵會亮起來並寫在面板下方，「全部放開」也會放開。
- 每個組合鍵也可以自己固定「按住幾秒」或「連按幾秒」（例如開機時一直按 F2 進 Setup），不跟著面板的按法。
- 按著的時候頁面每秒送心跳，頁面關掉或斷線 3 秒後服務會自己放開，不會一直卡著。
- AI 用的 `hid_key`（`POST /api/hid/key`）新增 `hold_ms`（0 到 10000，預設 60），可以長按。
- 新增 `GET /api/kvm/combos`、`POST /api/kvm/combos`（送整個清單，順序就是按鈕的順序）。

### 鍵鼠模組卡住時自動恢復（2026-12-19）

- 測試機重開機後 CH9329 有時會卡住，以前要把兩端都拔插。現在服務會照順序自己試：晶片沒回應 6 秒，先重開序列埠（等於拔插電腦那頭）；還是不行就送重設指令再重開一次；再不行才請操作者拔插，`hid_status` 的 `reason` 會寫清楚。
- 晶片有回應、但測試機沒認到鍵鼠，而擷取卡又有畫面（測試機開著）時，服務會送重設指令讓晶片重新接上測試機的 USB（等於拔插測試機那頭），最多 3 次。純黑或純色的「沒有訊號」畫面不算開著。
- 「設定 › 鍵盤滑鼠」新增「重設晶片」「重開序列埠」兩個按鈕，以及最近的自動恢復紀錄；也可以用 `POST /api/hid/recover`（`action` 為 `reset` 或 `reopen`）。`hid_status` 新增 `recovery`。
- 還沒在實機上試過：用模擬的晶片測過各種情況，真的晶片在測試機重開後是否靠重設就能恢復，要在你的機器上確認。

### 畫面卡頓診斷（2026-12-19）

- 「設定 › 診斷」新增「畫面卡頓診斷」：記錄 30、60 或 120 秒，結束後說明畫面停頓卡在哪一段：擷取卡、這個服務、服務到網頁之間，或網頁本身。
- 服務記下每張影格到達和送出的時間、整個程式停住的時間、慢的記憶體回收和 CPU 用量；網頁記下每張影格收到和畫出來的時間、瀏覽器的長任務，以及分頁是否被切走。兩邊用影格序號對齊。
- 報告存在資料夾的 `diag/stutter-<時間>.json`，也可以按「下載報告」。報告只有時間和數字，沒有畫面內容。
- 新增 `POST /api/diag/stutter/start`、`GET /api/diag/stutter`、`POST /api/diag/stutter/page`、`GET /api/diag/stutter/report`。
- 網頁改用 `<img>` 顯示串流時（瀏覽器不支援 fetch 串流），只能看到擷取卡端的停頓。

### BIOS 防呆：AI 不能在 Setup 裡按會重開機或存檔的鍵（2026-12-19）

- 畫面是 BIOS Setup 時，AI 按 Esc、F10、Ctrl+Alt+Delete 會被擋下（`BIOS_KEY_BLOCKED`），請操作者自己按。看不出是不是 BIOS（畫面沒開或 OCR 沒裝）時也會擋。判斷方式是用 OCR 找 Setup 畫面才有的字，例如「changes were made」「APPLY CHANGES」「Save & Exit」。
- AI 連續 5 次鍵鼠操作後畫面都沒變，就停下它的鍵鼠操作（`SCREEN_NOT_CHANGING`）。工作台會顯示提示，按「讓 AI 繼續」或自己開始操作後才放行。
- 每台測試機在「設定 › 測試機 › 編輯」可以關掉防呆、改要擋的鍵，或改成 3、10 次或不檢查。也可以用 `POST /api/suts/<id>/update` 的 `bios_guard`；`GET`／`POST /api/suts/<id>/guard` 查看狀態、放行。
- 防呆只管 AI 的 `/api/hid/*`（MCP 的 `hid_*` 工具）；操作者在網頁上按鍵不受影響。
- 還沒做：擋下滑鼠點「APPLY CHANGES」、監看變更計數器。這兩項要先認得畫面上的按鈕和焦點，排在第 2 批（畫面辨識）。

### 測試機一律稱為 SUT（2026-12-18）

- 程式、AI 工具、API、文件和給 AI 的說明裡的 DUT 全部改成 SUT。
- AI 工具改名：`list_suts`、`get_sut`、`register_sut`、`update_sut`、`wake_sut`、`remove_sut`，參數 `dut_id` 改成 `sut_id`。API 改成 `/api/suts`。
- 舊名稱 `list_duts` 等、舊參數 `dut_id` 和舊路徑 `/api/duts` 到 0.9.0 前都還能用，但工具清單只列新名稱。回應裡的欄位只有 `sut_id`。
- 測試機資料夾 `duts/` 在第一次啟動時搬到 `suts/`，搬之前先複製到 `backup/duts-<時間>/`。記憶資料庫自動升級（schema 3）；0.7.0 以前匯出的記憶封包照樣能匯入。0.7.0 以前的版本不能開升級後的資料庫，也不能匯入新版匯出的封包。

## [0.7.0] - 2026-12-18

### OCR 改成獨立套件，可以線上或離線安裝（2026-12-18）

- 「設定 › 模組狀態」的 OCR 那一列可以直接安裝、更新、移除，並顯示進度；可以取消，也可以關掉視窗讓它在背景繼續。還沒安裝就用「畫面轉文字」時，會直接開啟安裝視窗。
- 線上安裝從 GitHub release `ocr-v1.0.0` 下載一個 ZIP（約 108 MB）；離線安裝選已經下載好的同一個 ZIP。兩種都核對 SHA-256，並讀一張測試圖，通過才切換。下載斷線會從中斷的地方繼續。中途失敗或取消時，原本的 OCR 不受影響。
- 套件自帶 Python 和 Visual C++ 執行檔，電腦上不必有 Python；完整版和輕量版用同一個套件。
- 0.6.0 用 `setup_ocr.py` 裝的 OCR 繼續可用；換成新套件後會問要不要刪除舊的。
- `tools/setup_ocr.py` 改成安裝同一個套件，新增 `--zip <檔案>`；不再從 PyPI 安裝。
- 套件由 `tools/pack_ocr.py` 產生，內容鎖定在 `tools/ocr-requirements.txt`。這一版接受哪個套件寫在 `kvm_scope/ocr-package.json`。
- 新增 `GET /api/ocr/status`、`POST /api/ocr/install`、`/upload`、`/cancel`、`/remove`。

### 找出缺驅動的 USB 轉串口線（2026-12-18）

- 「模組狀態」新增「USB 轉串口驅動」：列出沒有驅動的 FTDI 和 WCH 裝置與原廠下載頁，也能從原廠 ZIP 安裝。安裝前檢查是否符合目前的裝置、簽章是否有效，再交給 Windows 的 `pnputil`。
- 新增 `GET /api/usb_driver/status`、`POST /api/usb_driver/install`。

## [0.6.0] - 2026-12-18

### 控制列固定一排（2026-12-18）

- 視窗太窄時，工作台和操作中的控制列不再換成兩排。先把「影像設定」縮成圖示，再把「存前 30 秒」「聲音」等較少用的按鈕收進「更多」；延遲數字會隱藏，視窗拉寬就恢復。
- 「開始操作」「log」「按鍵」「全部放開」「結束操作」一直看得到。錄影按鈕被收起來時，錄影中「更多」會變紅。

### 修正 CH9329 鮑率工具在繁中 Windows 中斷（2026-12-18）

- 輸出導到檔案或其他程式時，驗證成功的 `✓` 無法用 Big5 輸出，程式會中途停止；改成文字「正確」。

### 加入 Dev-Toolbox 官方工具（2026-12-18）

- 公開在 github.com/tpe28601/kvm-scope，可從 Hub 安裝與更新。
- 套件補上知識庫、AI 操作手冊、OCR 安裝程式與 CH9329 鮑率工具；含 Python 的完整版也能安裝 OCR。
- 「執行中」的閃爍燈號改成一秒只重畫兩三次（ui-kit 4.0.1）。原本的平滑動畫會讓整頁以螢幕更新率不停重畫，一直吃 GPU。

### 指令與工具的知識庫（2026-12-17）

- 新增 MCP 工具 `find_howto`（只回標題、一行說明和風險）與 `read_howto`（打開一篇），HTTP 為 `GET /api/knowledge`、`GET /api/knowledge/page`。
- 內建頁面在 `knowledge/`，一個工具一個檔案，格式見 `knowledge/_template.md`；每個指令都標「只讀／改設定／清資料」。
- 不能公開的內部工具放在資料夾底下的 `knowledge/`，不進 repo，AI 一樣找得到（id 以 `local/` 開頭）。新增或修改後不必重開服務。

### 修正 AI 工具隨機回報 DAEMON_UNREACHABLE（2026-12-17）

- 有些 Windows 電腦上，由服務端先關閉連線時，回應會隨機遺失（WinError 10054，實測約六分之一）。MCP 改成讀完回應後自己關閉連線。

### 模組狀態列出 QR code 收檔案（2026-12-17）

- 設定 › 模組狀態 新增「QR code 收檔案」一列，標示「待辦」。只有說明，功能還沒做。

### 聽測試機的聲音（2026-12-17）

- 工作台、操作列、全螢幕控制列新增「聲音」：把擷取卡的聲音在這台電腦播放，不錄音。由服務播放，不需要瀏覽器的麥克風權限，在 Hub 裡也能用。
- 只會用和擷取卡同名的聲音輸入，找不到就回報，不會改用電腦的麥克風。

### 網路喚醒與滑鼠防休眠（2026-12-17）

- 測試機可以填網卡 MAC，「更多」選單出現「網路喚醒」；MCP 新增 `wake_dut`。需要「可操作」權限。MAC 只能在這台電腦上填，AI 改不了。
- 設定 › 測試機 新增「滑鼠防休眠」：定時移一格再移回來，到時間自動關閉，重開服務後不會自己恢復。有人或 AI 操作時不動。

### 錄影與「存前 30 秒」（2026-12-17）

- 工作台、操作列、全螢幕控制列都有「錄影」和「存前 30 秒」；MCP 新增 `record_screen`。檔案在資料夾底下的 `recordings/`。
- 直接存擷取卡送來的 JPEG（AVI，Motion JPEG，每秒 30 張），不重新壓縮；相同的畫面只存一次，沒有訊號的時間也照實保留。
- 開著擷取卡時，記憶體會保留最近 30 秒，最多 128 MB。畫面變化很大時可能不到 30 秒。
- 單一檔案約 1.9 GB 就換下一個；錄影檔合計超過 20 GB 或磁碟剩不到 5 GB 就停止並提示。不會自動刪除舊檔。

### Linux 救援鍵（2026-12-17）

- 按鍵面板新增 Linux 一列：同步磁碟、磁碟改唯讀、立即重開、安全重開（REISUB）。兩個重開會先確認，安全重開途中可用「全部放開」停下。
- 知識庫新增 `linux/sysrq`。

### 修正模組狀態一直顯示 OCR「還沒做」（2026-12-17）

- 「設定 → 模組狀態」的 OCR 原本是寫死的文字，改成顯示實際有沒有安裝；`GET /api/video/status` 多回 `ocr_installed`。

### 讀出畫面上的文字（OCR，2026-12-17）

- 新增 MCP 工具 `read_screen_text`：回傳畫面上每段文字和位置，可只讀一塊（`region`）；`*` 標出底色和其他行不同的文字（通常是選到的那一列），`?` 標出沒把握的。
- 新增 MCP 工具 `wait_for_text`：等某段文字出現或消失，最多 25 秒；畫面沒變就不重讀。
- 網頁新增「畫面轉文字」：在影像上拉一個框，結果可以修改、複製到自己的電腦。選取時鍵盤和滑鼠不會送到測試機，Esc 取消。
- HTTP：`POST /api/video/text`、`POST /api/video/wait_text`。
- 使用 RapidOCR（Apache-2.0），裝在資料夾底下獨立的 `ocr-env`，不動你的 Python。第一次使用前執行 `py -3 tools/setup_ocr.py`（約 320 MB）；模型包在套件裡，之後不需要網路。移除用 `--remove`。
- 限制：容易混淆 0/O、1/l/I，可能漏空格；序號、金鑰和改值前後仍要看截圖。

### 畫面沒變就不傳圖（2026-12-17）

- `capture_frame` 和 `hid_actions` 新增 `since`（上一張收到的 `seq`）：畫面看起來一樣時只回 `changed: false`，不附圖；有變才附圖，並用 `changed_boxes` 指出哪幾塊變了。
- 新增 `ignore`：比對時略過的矩形，例如畫面上的時鐘。略過範圍內的變化不會回報。
- 比對用縮小的灰階圖，1080p 一次約 15 ms；沒有安裝新套件。認不得那一張、解析度變了或解碼失敗時，一律當成有變並附圖。
- HTTP：`GET /api/video/frame` 新增 `since`、`ignore`；不帶參數時和以前一樣。

### 打字加速、一次送多個動作（2026-12-17）

- **打字變快**：Shift 和字母合成一筆送出（大寫與符號從四筆減為兩筆），等待時間和線路傳輸同時計算，不再相加。在 9600 鮑率的模擬線路上，每個字約 50 ms（原本小寫 80、大寫 126 ms）。
- `hid_type` 新增 `speed`：`safe`（預設，BIOS Setup 與 UEFI Shell）和 `fast`（已開機的作業系統，115200 鮑率才看得出差別）；`interval_ms` 改為每個字之後額外的停頓，預設 0。
- 新增 MCP 工具 `hid_actions`：一次送 1～32 個動作（文字、按鍵、滑鼠、等待），可順便帶回完成後的畫面。送出前先檢查全部動作；中途失敗會說明已送出幾個。
- 網頁「貼上文字」改由服務端打字，一次送 8 個字，仍可中途停止。
- 滑鼠點擊的固定等待從 130 ms 減為 70 ms。

### 操作控制列改版（2026-12-17）

- **操作中只留一排控制列**：取代原本的兩排，顯示測試機、更新率與延遲。影像設定、另存畫面、1:1 和 log 開關在結束操作後出現；畫面沒開時仍會顯示「開啟畫面」。
- 「相對滑鼠」改成「桌面滑鼠／BIOS 滑鼠」二選一，「回原點」改名「對準游標」，只在 BIOS 滑鼠時出現。
- **按鍵面板**：開機（F2、F12、Del、Esc）、BIOS（F10、F9、Enter）、系統（Ctrl+Alt+Del、Win、Alt+Tab、Alt+F4、F11、PrtSc）。
- **貼上文字**：把英數與半形符號逐字打到測試機；打不出來的字會先擋下，「全部放開」可中途停止。
- 鍵鼠斷線、模擬裝置、測試機沒認到鍵鼠時，原因直接寫在控制列上。
- **全螢幕有控制列了**：滑鼠停在最上緣才滑出；鍵鼠有問題時會自己出現並說明原因。

### 斷線自動恢復（2026-12-17）

- **鍵鼠模組可以熱插拔**：拔線、換 USB 孔、測試機晚點才開機，都會自動接回，不用重啟服務。以前只在啟動時開一次串口，失敗就一直用模擬裝置，按鍵不會送到測試機，畫面上也看不出來。
- **鍵鼠設定儲存後立即生效**，不用重啟。填 COM 名稱時會記成這條線的識別碼，之後 COM 號碼變了也認得。
- **鍵鼠送不出去時會說明原因**：分成「線沒接上」和「CH9329 沒有回應」。斷線時不會跳出操作，恢復後直接繼續；斷線期間按的鍵會丟掉，不會事後補送。
- 設定的鮑率連不上時，會自動改試 9600 與 115200。
- **擷取畫面會自動重連**：擷取卡中斷，或超過 10 秒沒有新畫面，就重新開啟，直到你按「關閉」。記憶體保護自動關閉時不會重開。
- **即時畫面卡住會自己恢復**：擷取端有新畫面、頁面卻沒跟上時，3 秒後換一條新連線，從最新畫面開始。
- 沒有新畫面時，更新率顯示 0，並標示「畫面停在幾秒前」；以前會一直顯示最後的數字。
- 修正 BIOS 滑鼠模式下，失焦或按「全部放開」時滑鼠鍵沒有真的放開。
- 修正「回原點」找不到游標時仍顯示「已對準左上角」。
- 修正 BIOS 滑鼠慢慢移動時的累積誤差，並限制單次位移量。
- AI 操作手冊新增 `environments.md`：從畫面判斷環境，以及 BIOS Setup、UEFI Shell、Windows、Linux 的常用按鍵與指令。

### K2 相對滑鼠：BIOS Setup 裡的滑鼠活過來了（2026-12-17）

- 實測推翻「Setup 滑鼠無效」的一半結論：BIOS 不是不收滑鼠，是**不收絕對報告（0x04）**——改發 CH9329 相對報告（`CMD_MS_REL` 0x05）後，Setup 游標依位移精準移動（右 150→下 120→左 200，落點與預測差 <10 px、errors 0、`changes were made` 維持 0）。這與 One-KVM 在 BIOS 能用滑鼠的原理一致（uinput 相對滑鼠）。
- 新增通路：`mouse_rel_report`（int8 截斷）→ `HidState.mouse_nudge`（超 ±127 自動分段、不共態——相對位移是路徑的一部分，丟一條＝游標瞬移）→ `kvm.input` 新事件 `mr` → `/api/hid/mouse` 新參數 `dx/dy` → MCP `hid_mouse` 同名欄位。安全性同時補上：**裸 nudge 預設不再是 click**（Setup 內亂點＝命中游標最後停留的控件，是真實事故面）。
- 跟進修復（使用者回報「按好幾次才點得下去」）：按下／放開原本永遠掛在 0x04 絕對報告的按鍵位元上——BIOS 不收絕對報告，等於**按鍵從未發生**。現在 `mb`/`wh` 事件與 `/api/hid/mouse` 都支援 `rel` 旗標，相對模式下按鍵改乘 0x05 的 buttons 欄；預覽新增「相對滑鼠」開關（含「回原點」：釘左上角→退讓 60 讓游標現身，避免零變化的假無效）與佇列 mr 相加共態。實機一擊切頁（Boot Configuration→Keyboard），errors 0、changes 0。另注意：BIOS 游標全域唯一，預覽操作者的移動會與 AI 推疊加，實測座標交錯時先想這條。
- 漂移治理（「飄移後自動矯正做得到嗎／回原點要優化」）：① **邊界記帳**——相對模式的位移經虛擬游標換算，撞螢幕邊緣即停止累積；超推位移記在帳上、往回走變漂移，是日常最大漂移源，直接消滅。② **回原點升級為自我驗證**：釘左上角 → 抓影格 → 退讓 60 → 再抓影格，兩幀像素 diff 找游標 blob，右下角減 icon 尺寸得尖端實測座標：與預期 (60,60) 吻合就設基準，不吻合（BIOS 移動比非 1:1 之類）改用實測值當基準並 toast 回報。BIOS 不肯回讀游標，但「動它再拍照」等於讓它自己報位置——這是不改動伺服端的連續對位基礎，全程約 0.7 秒。
- 測試：報告位元組／chunking／後端相對幀共 3 條新案例；SKILL.md §2 改寫為「絕對無效、相對可用、nudge 後截圖驗落點」；記憶層 ui 觀察作廢重存（語意修正版 `obs-20261217-a762f8555318`）。

### Setup 建圖試飛第一次跑通（2026-12-17）

- 在 一台測試機的真實 Setup 內完成首次建圖試飛，全程唯讀、底部 `changes were made` 絆線維持 0。**最大收穫是找到廠商捷徑**：`↓` 走過左選單末項會繞到右上 `VIEW ALL`，Enter 開啟「BIOS Settings at a Glance」＝整棵選單樹（15 分類、全選項名稱）一幀到位，勝過逐頁爬；關閉要 `Tab` 聚焦 ✕ → Enter，`Esc` 無效（實測）。
- 學到這類圖形化 Setup 的鍵控模型（focus traversal）：左選單 `↑↓` 只移焦點、`Enter` 才載入頁面；內容區方向鍵在可聚焦控件間走（視口跟隨滾動，`Home`/`End` 無效）；在內容控件連按 `↑` 走回頂可繞回左選單。**盲目 Enter 是此 UI 最大事故源**——Boot Sequence 的 DELETE／▲▼ 都是可聚焦控件。
- 產物入記憶層：ui 觀察一筆（選單骨架 17 頁＋Glance 全樹＋導航語意，快取鍵 platform＋bios_version）、device 觀察一筆（OS 時鐘 +6h、vPro Undefined、影格參數）、verified procedure 一筆（`proc-20261217-d52344fd4132`，圖形化 Setup 建圖八步，每步附可驗證 checkpoint）。`SKILL.md` §6 補「先找廠商捷徑」與安全絆線段落。

### K2 CH9329 自我迴圈驗證＋駕駛手冊（2026-12-17）

- CH9329 無測試機的 1:1 驗證（把 USB 裝置線插回 KVM 主機，鍵鼠直接打本機）：**絕對座標 0..4095 → 3440×1440 桌面逐點零誤差**、四角頂到邊（教訓：測邊界要用真 0/4095，留 60 的邊距在寬螢幕上是 50 px 的「假沒到角」）；鍵盤小寫 26／數字 10／符號 21（靠 Shift）／Shift 大寫組合／Enter／Backspace 全部正確、無錯位無遺漏。全程 115200＋2.5 ms 節拍約 320 條報告 **0 錯誤**。「CH9329→電腦」這條路自此有實測背書，接上測試機後只剩「目標機 BIOS 行為」一個變數。
- 新增 `skills/sut-driving/SKILL.md`：SUT 駕駛手冊——observe→act→verify 迴圈、像素→0..4095 座標換算、鍵盤優先、節拍上限與真實節律（UI 反應時間）、黑畫面判讀表、Setup 建圖（Down 不動＝到底、Enter 開清單 Esc 關＝唯讀）與照圖走＋落點驗證、安全邊界（掃描永不 Save、改值前後截圖為 evidence）、機型參數歸記憶層。建圖試飛待測試機上線後進行。

### 更名為 KVM Scope（2026-12-17）

- 工具從「BIOS Automation」更名為 **KVM Scope**，連底全改：Python 套件 `bios_automation` → `kvm_scope`；`tool.json` id `bios-automation` → `kvm-scope`（hub 入口網址變成 `/tool-kvm-scope`）；MCP server 名稱同步為 `kvm-scope`（OpenCode 註冊在 `~/.config/opencode/opencode.json` 要一起改）；工具資料夾 `tools/Bios-Automation` → `tools/KVM-Scope`；資料目錄 `%LOCALAPPDATA%\DevToolbox\bios-automation` → `%LOCALAPPDATA%\DevToolbox\kvm-scope`（hid.json、SUT 註冊表、session 記錄與 ch9329-params 原值存檔整批搬移）。HTTP server 標頭 `Server: KvmScope`。
- Dev-Toolbox 宿主同步：`Pack-Updates.ps1` 打包條目、`spec/TOOL-SPEC.md` 埠表、`ui-kit/Sync-UiKit.ps1` 與 `ui-kit`/`tools/SWB-List` 兩份 `Standalone-Update.ps1` 的獨立更新名單。
- 本 changelog 的歷史條目與已記錄的實測資料保留舊名（記錄不追溯修改），自本條起用新名。版本 0.4.0 → 0.5.0。

### 預覽延遲修正（2026-12-17）

- 擷取卡改開在 60 fps：實測發現預覽那條路把 UGREEN 開在 30 fps（`index 58`），影格天生就慢一半；現在用 `index 54`（MJPG 1920×1080@60）。
- `GET /api/video/stream` 的每個 MIME part 加上 `X-Frame-Seq` 與 `X-Captured-Utc-Ms`：延遲變成可以顯示、可以比對的數字，不用靠感覺。
- 新增 `?fps=N` 節流（1～120 的整數，不帶參數代表不節流，其他值回 400）：不到下一個時段的影格直接丟掉，而下一次 `wait_frame` 只會給更新的影格，所以送出端不會變成舊影格堆積的地方。節流留 5 ms 抖動容許量，否則這種整除目標會每兩個時段漏一次（實測要 30 fps 只送到 23 fps）。
- 每張影格一次 `wfile.write`，並對這個連線關掉 TCP Nagle：原本本體與結尾的 `\r\n` 分三次寫入，那 2 bytes 的尾段會被 Nagle 壓著等前一段的 ACK。
- 預覽播放器改寫：`<img src="/api/video/stream">` 由瀏覽器排隊，一張一張解、一張一張畫，只要有一段時間畫得比送來的慢，那個差就一直留在那裡（用起來是 1～3 秒）。改成自己讀 multipart 串流（`fetch` + `createImageBitmap` + `<canvas>`），只保留最新一張，中間積下來的直接丟：寧可掉格也不排隊，延遲就不會累積。不支援串流讀取的瀏覽器仍退回 `<img>`。
- 影格依 `Content-Length` 收尾（不在 JPEG 位元組裡找 boundary），標頭只在 1 KB 視窗內解（原本每個 chunk 都把整包重解一次）；協定對不上時丟掉手上這團、從下一個 boundary 重新接，連續 30 次讀不通就當成串流中斷並自動重連。
- 畫面旁顯示「延遲 X ms · 顯示 Y fps」；設定→擷取卡新增「串流更新率」（60 建議／30／15／不限制，記在 localStorage，改完下一張就生效；30 會多等一個時段，實測延遲從約 7 ms 變成約 19 ms，給電腦慢或透過代理看的人降載用）；串流中斷會顯示原因並自動接回；「即時串流」關掉仍是每秒抓一張。
- KVM 的滑鼠座標換算與 1:1／全螢幕顯示同時支援 `<img>` 與 `<canvas>` 兩個表面。
- 實測（daemon → 本機瀏覽器）：不節流 60.5 fps、影格間隔中位數 16.7 ms；`?fps=30` 30.0 fps、`?fps=10` 10.0 fps；影格新舊度（daemon 收到擷取卡 → 客戶端收到）中位數 17.9 ms；瀏覽器端顯示延遲 7～19 ms，顯示更新率 58.2 fps（不節流）與 29.9～30.0 fps（30）；播放器主執行緒成本約 8% 單核心（1080p、每張約 256 KB）。
- 侷限：擷取卡從 HDMI 進到 USB 出的延遲量不到，上面的數字不含這一段。延遲數字是拿 daemon 記的擷取時刻減瀏覽器時鐘，本機使用成立，跨機觀看會受時鐘偏移影響。使用者實際走的 `127.0.0.1:18700/tool-bios-automation` 入口當時沒在監聽，「那個代理會不會把這條串流整段 buffer 起來」尚未證明；新播放器自己不會排隊，若代理仍塞住，把更新率調成 15 再看那個延遲數字就能判斷。
- 測試：`tests/test_video.py` 加 3 條（part 標頭、`fps` 參數驗證、節流真的降低送出量）與共用的 `stream_window`、`PacedVideo`。

### K2 CH9329 實體鍵鼠後端（2026-12-17）

- 新增 `core/ch9329.py`：實體 CH9329 後端，沿用 `FakeHid` 的介面（`send_keyboard`／`send_mouse`／`receipts`／`info`／`close`），所以 `HidState`、`KvmManager`、網頁與 MCP 都不用改就能送真實鍵鼠。
- 協定：CH9329 每條指令都會回響應（`cmd|0x80` 為成功，再併上 `0xC0` 是錯誤，`data[0]` 為錯誤碼 `0xE1..0xE6`），不讀回應會讓下一幀錯位，所以探測與鍵盤指令會等回傳；出廠鮑率 9600 下，一條鍵盤報告來回約 25 ms，因此全部寫入由單一執行緒依序送出。
- 寫入執行緒的取捨：按鍵、按鈕、滾輪一律排隊不丟（否則「按下」會被同位置的「釋放」蓋掉，點擊消失）；只有純移動共用待送位置，變慢時丟掉較舊的（`dropped_moves` 計數）。滑鼠幀不等待回傳，錯誤只累計 `errors`／`last_error`，不打斷操作。
- 開啟與關閉時都送出「全部放開」，避免 daemon 重啟把鍵卡在 SUT 上；`GET_INFO` 回報晶片版本與 `usb_connected`（false 代表 SUT 還沒列舉 CH9329，通常是關機中，按鍵不會生效）。
- 新增 `core/hidconfig.py`：後端設定存在 `<資料根目錄>/hid.json`，可用環境變數 `BIOS_AUTOMATION_HID`／`BIOS_AUTOMATION_HID_PORT`／`BIOS_AUTOMATION_HID_BAUD` 覆蓋；開埠失敗就退回 `FakeHid` 並在 `hid_status` 與時間線寫明原因，daemon 一定起得來。儲存設定回 `restart_required`，不做熱切換（有人在按鍵時把序列埠抽掉會把按鍵凍在 SUT 上）。
- 新增拓撲 `kvm_only`：不綁序列埠也能註冊 SUT（只有 HDMI 擷取＋CH9329 鍵鼠），`console_send` 在這種拓撲改用 `hid_key`／`hid_mouse`；Web 新增／編輯測試機對話框與 MCP `register_dut`／`update_dut` 跟進；從 `kvm_only` 換回 UART 拓撲會要求重新綁 log 埠。
- 影像頁的 HID 模組標示分成「模擬／已連接／待列舉」，待列舉代表晶片有回話但 SUT 尚未列舉（按鍵不會送達）；`hid_status` 加 `config`（要求的後端與退回原因）與 `chip` 資訊。
- 修正等回應時的讀取方式：原本固定 `read(64)`，pyserial 會等到湊滿 64 bytes 或 timeout 才返回，所以晶片只回 11 bytes 也要花掉整個逾時（實測每幀約 0.5 秒）。按鍵因此被物理性地按住半秒，超過 Windows 的重複延遲，「按一次出現 2～3 個字」。改成先等第一個 byte、再把手上已有的收走，每幀降到約 30 ms（打 10 個字約 1 秒）。測試端加 `BlockingPort` 模擬 pyserial 的阻塞語意，固定大小的讀取會被標記。
- 新增 `tests/test_ch9329.py`（24）、`tests/test_hidconfig.py`（15）；`tests/test_dut.py` 加 6 條、`tests/test_service.py` 加 2 條 `kvm_only`。`tests/test_uart.py` 的實機測試改為埠被占用時 skip（daemon 啟用 ch9329 後會長期持有該埠）。
- 實機（FT232R `COM10` → CH9329，模組 USB 端接測試機，SUT 為 Windows）：9600 首次即回應、韌體 `V3.4`、`usb_connected: true`；裝置鍵 `vid:0403-pid:6001-sn:AJ00B8IKA` 自動解析為 `COM10`（換 COM 號不用重新註冊）；daemon 重啟後 `hid_status` 為 `backend: "ch9329"`。
- 實機已驗證：滑鼠移動為像素級（送 `x=1493, y=2048` → 指標落在 699,539 px；點擊後狀態列游標欄位與換算結果一致），一次點擊正好 3 筆報告（移動／按下／釋放），`errors: 0`、`dropped_moves: 0`、按壓結束後 `buttons` 回到 0。鍵盤端以 receipts 核對到送出的封包內容正確（`57 ab 00 02 08 …`、按下帶 usage、釋放為全零、每狀態各一幀），晶片逐條回成功。
- 尚未驗證：鍵盤打字的 1:1 對應。DUT 目前處在中文輸入法（注音），字母與數字會被 IME 拿去做組字／選字，畫面出現的亂碼與長串符號來自於此，不能算在 CH9329 頭上；需把 DUT 切到英文輸入法再打一次 26 個小寫字母比對。另有一次「整行被選取」的現象（像是 Shift 未釋放）後續無法重現，持續觀察。
- 新增 `GET/POST /api/hid/config` 與「設定 › 鍵盤滑鼠」面板（K2 缺的操作介面，`HidConfig.save()` 從此有呼叫端）：切換 fake／CH9329、選序列埠（複用埠表的穩定識別碼下拉）、選鮑率。回應同時給 `requested`（hid.json 現值）、`applied`（開機時實際開啟的值）與 `effective`（執行中後端），`restart_required = requested != applied`，頁面把「使用中／已儲存待重啟」兩列並排顯示，不會讓人誤以為按了儲存就生效。寫入走 `HidConfig.save()` 的全部驗證（後端白名單、ch9329 必填埠、鮑率 1200..2M），並記一筆 `hid.config` 事件；環境變數覆蓋仍贏過檔案。測試：`tests/test_web.py` 加 3 條。
- 修正同值儲存誤報待重啟（2026-12-17 線上驗證發現）：`HidConfig.save()` 硬編碼 `restart_required: True`，與 GET（比對 `requested != applied`）互相矛盾——本機已在 115200 執行中、網頁再存一次同樣的值，GET 說不用重啟、POST 卻回「重新啟動服務後生效」，誤導人去重啟（重啟會中斷進行中的 session 並要重開影像）。現在 POST 改用與 GET 相同的判斷：存進去的不等於開機套用的才算待重啟。測試：`tests/test_web.py` 加 1 條（存回運轉中的值，POST 與 GET 都不得出現待重啟）。
- AI 注入不再鬆掉人類正按住的鍵（照 One-KVM 的 `input_session` 規則：*release only this connection's held inputs, never reset an idle peer*）：`key()`／`type_text()` 移除注入前的 `release_all()`——舊行為會在人類 POST 中途按著 F2 時被 AI 打字的瞬間把 F2 鬆掉，而且網頁端不會知道。`tap_combo` 本來就只按放自己的 code，人類的鍵不受影響；同時保留與 One-KVM 相同的已知限制：人類按住 modifier 時 AI 打字會變成組合鍵（報告是疊加值）、人機同按同一鍵會互相干擾（One-KVM 標為「單一主控端」前提下未解的 ownership policy 問題，並在 doc comment 明言不該用 connection-wide reset 解）。`_ensure_free()` 仍擋「注入到別人正在操作的另一台 SUT」。測試：`tests/test_kvm.py` 加 2 條釘住新語意；判定與證據記錄於 `docs/one-kvm-evaluation.md`「審查發現」。
- 改晶片鮑率已執行（2026-12-17）：9600 → 115200，見下節。

### CH9329 鮑率（2026-12-17：量到成因 → 已寫入 115200 → 補上寫入節拍）

- 量出「滑鼠指標不跟手」的兩段成因：9600 下掃動 2 秒送出 3833 次移動，只有 155 條真的進序列埠（77 條/秒，理論上限 74），其餘被 newest-wins 融掉；端到端（送出移動 → 影格裡看到變化）中位 79 ms，其中約 70 ms 是擷取卡 HDMI 進→USB 出的固有延遲（MJPG 79 ms 對 NV12 80 ms，換格式無效）。
- 新增 `tools/ch9329_baud.py`：`scan`（掃哪些鮑率有回應，兼作救援探測）、`show`、`plan`（列出會改哪幾個 bytes 與完整封包，不寫）、`apply`（存原值 → 寫入 → 讀回驗證 → 需要時送 `RESET` → 120 條誤碼測試 → 可順帶改 `hid.json`）、`revert`（把存檔原封不動寫回）。沒有 `--yes` 一律不寫；`--stop-daemon` 負責把 daemon 持有的 COM10 換出來。
- 寫入只動參數區 offset 3..6 的鮑率欄位（big endian），其餘 46 bytes 逐位元組不變（有 assert 擋）；寫之前一定先把 50 bytes 存到 `%LOCALAPPDATA%\DevToolbox\bios-automation\ch9329-params-<UTC>.json`，並把復原指令整行印出來。
- 只讀實測：這顆晶片（`V3.4`）只在 9600 回應，19200／38400／57600／115200 完全沒回應（沒有自動偵測）；正常模式即可 `GET_PARA_CFG` 讀出 50 bytes，offset 11..14 為 `1A86:E129`（與 One-KVM 驅動同一個位移），鮑率欄位 `0x00002580` = 9600。
- 新增 `docs/ch9329-baud.md`：欄位定位的證據、操作流程與驗收方式、三種失敗情境（寫入被拒／晶片在新鮑率／完全沒回應）的救援路徑，以及動手前還沒確認的四件事（含 `SET` 腳有沒有從模組拉出來）。
- 測試：`tests/test_ch9329.py` 加 7 條，基準是實機讀到的那 50 bytes（改鮑率只會動到鮑率欄位、封包格式、存檔可被 `revert` 讀回、回應依 0xC0 旗狀判斷而非把 `GET_INFO` 的版本號當錯誤、驗證只認真的讀回值）。
- **已執行 `apply`（SET 腳有拉出、救援路徑成立後）**：9600 → 115200 成功。流程照工具設計走——50 bytes 原值先存到 `%LOCALAPPDATA%\DevToolbox\bios-automation\ch9329-params-20261217T043355Z.json`（`revert --from <該檔> --yes` 可還原）→ 只改鮑率 4 bytes → 寫入後在新鮑率讀不到、回 9600 確認參數區已是新值 → 補送 `RESET` 生效 → 讀回 `0x0001C200` = 115200、其餘欄位逐 bytes 不變 → 120 條煙測 0 錯誤 → `hid.json` 同步。重啟 daemon 後 `hid_status` 為 `baud: 115200`。
- 寫入後的實測：指標移動 → 影格裡看到變化，中位 **79 ms → 46 ms**；掃動 2 秒的線路寫入量 155 → 661～1785 條，畫面端更新頂到 60 fps 上限。
- 修 `tools/ch9329_baud.py` 一個上機才炸的 bug：`Chip.xfer` 寫成 `port = self.open()`，而 `open()` 回的是 `Chip` 自己（鏈式設計），`write()` 打到錯的物件——`show`／`apply` 對實機從未成功過。單測抓不到是因為 `ReadOnlyChip` 覆寫了 `info()`／`read_params()`、整個繞過 `xfer`。改為 `self.open()` 後取 `_port`，並補回歸測試 `test_xfer_drives_the_serial_port_it_opened`（用假序列埠釘住「指令寫進開好的埠」）。
- 115200 的新限制——**晶片吞吐 Cliff**（受控掃測，經 `/api/kvm/input` 以 100/200/400/800/1600 條/秒連打，誤差計來自 `hid_status`）：≤400/s 線路 0 毀損；800/s 約 12% 的影格收到 `0xE4`（checksum 不符）——晶片 UART FIFO 在韌體處理上一幀時溢位；空閒期間殘留的錯誤 ACK 會到下一次寫入才被 `_drain_locked` 撿走計數，所以 `errors` 的增量會落後於洪水，屬設計行為。**修法**：`core/ch9329.py` 新增 `MIN_FRAME_GAP_SEC = 0.0025`（400/s），寫入執行緒在 fire-and-forget 影格上線前补足間距（等 ACK 的鍵盤影格不必睡眠，但同樣重設時鐘，最多讓鍵盤影格多等一個間距）。Windows 把 sleep 量化到系統鐘（~15.6 ms），持續洪水實際線速約 330/s——比 400 更保守是安全方向；真實輸入（≤125/s）間距本就大於節拍，不會碰到睡眠。修正後實測：800/s 洪水 **0 錯誤**（多出的 940 條由 newest-wins 槽吸收）、100/s 0 丟棄 0 錯誤。測試：`tests/test_ch9329.py` `FramePacingTests` 2 條（連續餵 0.5 ms/幀時線路間距 ≥ 節拍、最新位置必送、鍵盤影格不被節拍拖住）。

### 發布套件（完整版／輕量版）

- Python 版本要求改成 3.11 以上（`tool.json` 的 `runtime.min`），和 Hub 選輕量版的條件一致。
- 加上 Dev-Toolbox 的獨立更新檔：`Standalone-Update.ps1`、`Tool-Updates.ps1`、`ui/tb-standalone-update.js`、`standalone_update.py`；新增 `POST /api/standalone-update`（Hub 啟動時回報由 Hub 管理）與頁首「下載更新」按鈕。
- 新增 `find-python.bat`，5 個 `Run-*.bat` 改用它找直譯器（內附 Python → 共用 Python → `DEVTOOLBOX_PYTHON` → `.venv` → `py`／`python`），並在有新版時轉給新版的啟動檔。順便修正 `Run-MCP.bat`、`Run-Soak.bat` 遇到 `py -3` 時引號包錯而啟動失敗。

### 網頁介面改版（ui-kit 4.0，2026-12-13）

- 改用 ui-kit 4.0（預設液態玻璃・輕量，跟著 Hub 的風格與深淺色；嵌入 Hub 時背景透明、藏掉自己的標題與主題鈕）。
- 8 個分頁整併成 5 個：總覽／工作台／紀錄／記憶／設定；舊網址 `#log`、`#activity`、`#console`、`#video`、`#duts` 會自動導到新分頁。
- 頁首加全域「目前 SUT」選單，各分頁共用；介面用語 DUT 一律改成 SUT（API 與 MCP 名稱不變）。
- 總覽：上手步驟、4 個指標（收集中、SUT、畫面、進行中的任務）、收集中的序列埠、最近事件時間線。
- 工作台：畫面＋即時 UART log＋Console 同一頁，可拖曳分隔線、可收起 log；畫面狀態只顯示解析度（例如 1080p），窄視窗時 log 移到畫面下方。KVM 操作列、特殊按鍵改成選單。
- 紀錄：UART log 與 AI 活動併成子分頁；AI 活動可依類別篩選，事件改成中文標題＋可展開原始內容。
- 記憶：專案資訊卡、進行中的任務、搜尋；匯入、刪除改用 ui-kit 對話框（不再用瀏覽器原生 confirm/alert/prompt）。
- 設定：左側選單（測試機／序列埠／擷取卡／模組狀態／診斷）；測試機改成表格＋新增/編輯對話框，序列埠清單可直接「用這個埠新增」。
- 新增靜態檔 `/tb-kit.js`。

### 記憶優化：連線摘要、checkpoint 新鮮度、多關鍵字搜尋（2026-12-12）

- AI 連上 MCP 時，`initialize` 回傳的 `instructions` 就是記憶摘要：目前專案、最新 5 個進行中的 checkpoint（目標＋前 3 個下一步）、最新 10 個已驗證 procedure 名稱，並提醒「動手前先查記憶」。只問已經在跑的服務，不會為了握手去啟動服務；任何失敗都改用固定的提示文字。
- 新增 `GET /api/memory/brief` 與 MCP 工具 `memory_brief`（共 49 個），回傳同樣的摘要（含 `text`）。
- `get_session_state` 帶 `dut_id` 或 `task_id` 時多回 `recent_events`（該 DUT 最新 10 筆事件，略過 MCP 呼叫紀錄，每筆內容最多 200 字）；若事件比 checkpoint 新超過 10 分鐘，回 `stale: true` 與提示。只讀，不會自動改寫 checkpoint。
- `search_memory` 的關鍵字以空白分開、全部都要符合（不限順序，最多 8 個），例如「SATA 偵測」可找到兩個詞都有的記錄；結果多回 `terms`。
- `get_session_state`／`search_memory` 的說明改成「開始任務前先呼叫」。

### V3 高畫質模式（NV12 → 本機 JPEG，2026-12-12）

- 新增 `core/wic.py`：以 ctypes 呼叫 Windows Imaging Component 的 JPEG 編碼器，NV12 的 Y 平面與 CbCr 平面直接交給 `IWICPlanarBitmapFrameEncode`（4:2:0），不做色彩轉換、沒有逐像素 Python 運算；品質預設 92（擷取卡自己的 MJPG 約 75）。
- 影像子程序：`fourcc=NV12` 時收未壓縮影格、逐張編碼後照樣送 JPEG 給服務，網頁與 MCP 都不用改看法；每秒回報編碼時間（`video/status` 的 `encoder`）。
- 新增 `GET /api/diag/video_encoder`：在一次性的子程序裡用測試圖編碼 20 張，回報是否可用與每張耗時（不需要擷取卡）。
- 開啟影像加 `quality`（50..100）；影像頁的編碼選單標示「NV12（高畫質）」並多一個畫質選項；MCP `open_video_device` 加 `quality`。
- `/api/video/stream` 放行 NV12 編碼後的 JPEG（原本只接受 MJPG）。
- 實機（UGREEN，NV12 1080p60，品質 92）：編碼自我檢查每張約 5.6 ms；擷取時每張中位數 4～11 ms，大多 55～60 fps，電腦忙時偶有 60 ms 尖峰、掉到約 43 fps；每張 JPEG 約 200～470 KB（MJPG 約 130～200 KB）；daemon 約 50 MB＋子程序約 17 MB 持平，關閉回到 23 MB。

### K1 Web KVM（模擬裝置，2026-12-12）

- 新增 `core/hid.py`：KeyboardEvent.code → USB HID usage、8-byte 鍵盤報告、絕對座標滑鼠（0..4095）、CH9329 封包編碼（57 AB … checksum）；`FakeHid` 記錄每筆報告與將送出的 CH9329 封包（K2 接上實體 CH9329）。
- 新增 `core/kvm.py`：開始／結束操作、輸入批次（kd/ku/mm/mb/wh/ra/sp/hb）、6 鍵同按、瀏覽器攔截鍵（Ctrl+Alt+Del、Win、Alt+Tab、Alt+F4、F11、Esc、PrtSc）；全部需要 DUT 的 `console_hid` 權限，每批重新檢查，權限被收回就自動結束並放開。
- 卡鍵保護：按住任何鍵時頁面每秒送心跳，daemon 3 秒沒收到就自動全部放開；頁面失焦、切分頁、離開、關閉都會放開／結束；daemon 結束前也會放開。
- 時間線：`kvm.start`／`kvm.stop`（只記按鍵數量）、`kvm.special`、`kvm.auto_release`、`hid.key`、`hid.type`（只記字數）、`hid.mouse`；一般打字內容不記錄。
- API：`/api/kvm/status|start|stop|input|release|receipts`、`/api/hid/key|type|mouse`。MCP 新增 `hid_key`、`hid_type`、`hid_mouse`、`hid_status`。
- 影像頁加操作列：選 DUT、權限與後端標示、開始／結束操作、特殊鍵按鈕、全部放開、「模擬裝置收到的內容」面板；操作中畫面加外框、滑鼠扣掉黑邊換算絕對座標；全螢幕時用 Chrome 鍵盤鎖定讓 Esc／Win 也能送出。
- 計畫書寫 WebSocket；實作改用單一佇列的 HTTP 批次（本機延遲約毫秒級、順序固定、標準函式庫就能做、經 Hub 也不受影響）。

### V2 影像子程序（2026-12-12）

- 新增 `core/video_worker.py`：Media Foundation 擷取與格式讀取改在子程序執行，影格經 stdout 管線（1 byte 類型＋4 byte 長度＋內容）送回 daemon；stdin 當生命線，daemon 關閉或結束時子程序立即退出。
- 關閉／換格式／記憶體保護：直接結束子程序，系統收回全部記憶體，daemon 與 UART 不受影響；子程序自行結束時顯示中斷原因（含 exit code 與 stderr 末幾行），不自動重開。開啟 15 秒沒回應會結束子程序並回報。
- `video/status` 加 `worker_pid`；memdiag 的 `commit` 改為 daemon＋子程序合計（`commit_self` 為 daemon 本身），子程序漏記憶體也會觸發警報。
- 測試沿用假 mf 走同一程序；新增 `tests/test_video_worker.py`（管線協定）與 WorkerModeTests。
- 實機（UGREEN 1080p60）：開啟約 0.24 秒、關閉約 12 ms；連續擷取 daemon 約 40 MB＋子程序約 13 MB 持平；換格式 4 次、開關 6 次後關閉，回到 22 MB、無殘留子程序。

### 全螢幕自動 1:1（2026-12-12）

- V0 量測：Windows 137.5% 縮放下，一般頁面的「符合視窗」會把 1920 寬畫面縮到約 77%，是畫面糊的主因；擷取卡 MJPEG 品質固定約 75，60／30 fps 畫質相同。
- 影像區進全螢幕時一律以 1:1 原尺寸顯示並置中（畫面比螢幕大時可捲動），離開全螢幕回到原本的顯示模式，下拉選單的記憶不變。

### 修正 commit 暴增根因（2026-12-12）

- `mf._release()` 呼叫的是 vtable index 1（AddRef），不是 2（Release）：每次「釋放」其實都多加一個參考，所有 COM 物件都沒被釋放。每張 MJPEG sample 的 buffer 依 dwMaxVideoFrameBufferSize 配置（1080p 約 4.15 MB），60 fps 下約 250 MB/s，關閉後也不歸還。實機量測（UGREEN 1080p60）：5 秒 300 張 → commit +1211 MB，正常關閉後仍保留。改為 index 2，並加回歸測試。`tools/video_probe.py` 同樣修正。

### V1 影像手動開啟（2026-12-12）

- 影像改成**手動開啟**：按「開啟」才開，開了就一直開著直到按「關閉」；頁面載入、輪詢、斷線（lost）、改格式下拉都不會自己開關裝置。移除「自動開啟」勾選。
- 擷取中改格式改按「套用格式」才生效（關閉後重開一次，遵守 1.5 秒 grace）。
- `/api/video/formats` 裝置關閉時只回快取（上次開啟記下的格式），不再 ActivateObject；`refresh=1`（「重新讀取」按鈕）才實際列舉，且同樣遵守 grace。
- memdiag：警戒不再擋 UART 收集與等待任務（洩漏的 commit 不會歸還，原本會擋到 daemon 重啟）；開啟視訊只在 commit 仍在上升（active）時擋。修正 `RING_MAX_BYTES` 誤寫成 `4 * 1024 ** 1024`，log 才會輪替。
- 記憶體保護自動關閉擷取時記錄原因，關閉狀態下顯示在 UI。
- 顯示模式：「符合視窗」／「1:1 原尺寸」（依 devicePixelRatio 換算，扣除 Windows 顯示縮放）。
- MJPEG 串流單次上限 30 分鐘 → 8 小時。

### 記憶搜尋加瀏覽模式（2026-12-10）

原本 UI／web API／MCP 三個入口都要求關鍵字（空 query 被 `memory.py` 擋 `INVALID_REQUEST`），observations／debug notes 又沒有「列全部」介面——等於「有紀錄但翻不到」，只能靠關鍵字碰。

- **空 query＝瀏覽**：`search()` 空／純空白 query 改為依 `updated_utc_ms` 倒序列最近 N 筆，回傳加 `browse: true`；kinds／platform／verified_only／專案 scope／invalidated 排除等規則與關鍵字模式完全一致（SQL 只差不掛 LIKE）。
- **三個入口同步**：web `/api/memory/search` 的 query 參數可缺省（原 `qs_str` 必填）；MCP `search_memory` schema 拿掉 `minLength:1` 與 `required`（OpenCode 端要重連 MCP 程序才吃到新 schema）；UI 搜尋框留空送出＝翻最新，footer 顯示「瀏覽 N 筆」區辨於「命中 N 筆」，placeholder 補「留空＝瀏覽最近紀錄」。
- reviewer 複查修正：`LIMIT` 前補 `ORDER BY updated_utc_ms DESC`（原本無 ORDER BY 的 LIMIT 取的是掃描序前 N 筆，表列數超過 limit 時「最近 N 筆」會取錯；關鍵字模式的截斷品質同步改善）；observations 的 kind 過濾下沉進 SQL（`kind IN`，原本行內過濾在 LIMIT 之後，指定 kinds 時想要的 kind 可能被其他 kind 擠出子集）；HTTP 端 query 補 200 字元上限與 MCP schema 一致；note 文案依瀏覽／命中區辨；UI 瀏覽無結果時帶出過濾器語意（「沒有『已驗證』記憶條目，可勾含未驗證」，不誤導成完全沒記憶）。
- 測試 +5（core 瀏覽排序與 invalidated/kinds 過濾、LIMIT 截斷取最新、kinds 不被餓死、route 缺 query 回 200、route 超長 query 400）＋MCP 瀏覽斷言，290 項全綠。core 排序測試原本假設「後寫入必排前面」，Windows 時鐘 ~16ms tick 內兩筆 `updated_utc_ms` 同值、穩定排序退回表掃描序——寫入間隔 `sleep(0.02)` 確保時間戳可分。
- 驗證：daemon 重啟後 HTTP 實測（browse:True、新到舊正確）、瀏覽器實測留空送出顯示「瀏覽 2 筆」與關鍵字命中不受影響。

### UI 風格對齊 Build-Runner（2026-12-10）

以 Build-Runner 為標竿（兩工具 ui-kit／主題／圖示同源，差異全在自訂層）：

- **頂欄**：`tb-topbar`→`tool-topbar tb-hide-embedded`（品牌＋「本機服務 port」小字＋狀態 badge＋主題鈕靠右，Build-Runner 同款）。port 號改從 `/api/health` 取：該端點回 flat body（無 `{ok,result}` 信封），走 `api()` 會拆 `result` 拿到 `undefined`，改直接 `fetch`。
- **區塊標題**：`h3.tb-section-title`（accent 藍）→`h2.section-title`（中性色 700、`margin: 24px 0 10px`，共 7 處）；規則照 Build-Runner，`!important` 蓋 ui-kit `.tb-app h2{margin:0}`。
- **使用中分頁**：原 toggle 的 `tb-tab--active` 在 ui-kit 無任何樣式（死代碼，等於沒有使用中提示）→ 改 Build-Runner 的 `aria-current="page"`＋`.nav a[aria-current]` 強調色；nav 補 `nav` class。
- **內容區／tabs 列**：`main.tb-content` 改全寬內距 `clamp(20px,3vw,48px)`（窄屏 12px）＋section `padding-top:12px`；`tool-tabs` 原本只掛 class 無規則，補齊（padding-block 8px、下框線）；Hub 嵌入隱藏頂欄不受影響。
- **log 檢視（UART Log／Console 共用）**：高度 `clamp(240px,48vh,650px)`＋可拉大（`resize: vertical`）＋`overscroll-behavior: contain`＋focus 外框；列改三欄網格（行號 7ch｜時間戳｜文字），**行號用持久計數器** `logView.lineNo`/`conView.lineNo`——用 `childElementCount+1` 在 trim 到 5000 後每筆新行都會卡在同一號（reviewer 抓出）；搜尋高亮 `.ba-match` 補 `color: var(--tb-text)`（原本只蓋背景，`<mark>` UA 黑字在暗色主題不可讀）。
- 指標卡數字 28px（原 1.75rem≈23.6px，比標竿小一圈）。
- **工具列底邊對齊**（使用者回饋：Log 頁按鈕浮在 select 上方 13px）：ui-kit `.tb-toolbar` 預設置中，列內含帶 label 的欄位（label＋select 高 ≈59px）時 34px 按鈕懸空——改 `align-items: flex-end`（同 Build-Runner `.log-job-controls`；四處工具列與換行列皆底齊）；Console 的權限 badge 與通道文字同抬 6px 保持同線；記憶頁專案列（`tb-input-row` 含欄位）原被 stretch 把按鈕拉高成欄位全高，補 `:has(.tb-field)` 底邊對齊，其 label 誤用 ui-kit 不存在的 `tb-label`（無樣式、列高多 2px）一併改 `tb-field__label`。
- **Video 空裝置清單不再打 `formats?index=NaN` 400**：佔位 option「（找不到 UVC 裝置）」沒設 value，取值退回選項文字，`parseInt` 出 NaN 且 `NaN != null` 為真、繞過 `if (idx != null)` 守門；佔位補 `value=""`，`vidIndex()` 改非數字一律回 null。
- 驗證：285 項全綠；瀏覽器實測暗／淺主題、嵌入隱藏、5010 行 trim 後列號 11..5010 連續無重複、port 標籤顯示。

### 根治 UVC commit 洩漏：單次 activate＋孤兒自釋＋斜率閘門（2026-12-09）

承接上一節事件，依跨 AI 回評逐條對 code 驗證後落地低風險修正（不做 worker 子程序重構、不做錄影）：

- **單次 activate 開啟**（`mf.open_capture(..., picker=)`、`video.open`）：原 `formats()` 先 activate 一次列格式、`open_capture()` 再 activate 一次，等於每次 open 對驅動做一次快速 close→open（正是緩衝堆積觸發）。改為在單一 activate 內列 native 格式並交 picker 選格式，一次 open 只 activate 一次。
- **錯誤路徑必釋 sample**（`mf.read`）：`READERF_ERROR`/`EOF` 檢查移入 `try/finally`；每顆未釋放的 MJPEG sample = 驅動依 `dwMaxVideoFrameBufferSize` 配的 4.15 MB commit 緩衝，錯誤時也必須 Release。
- **關閉先 Shutdown 再 Release**（`CaptureStream.close`）：先 `IMFMediaSource::Shutdown` 再放 reader/source，避免 source 停在 started 讓 sample 緩衝一直被 commit。
- **孤兒 session 由單一 janitor 獨佔釋放**（`video._reap_video_pipeline`）：close 被迫孤離卡死的擷取時（join 逾時），不再讓 COM 參考洩漏到 daemon 結束。改由一條 janitor 執行緒先 `join` 完 grab 與 shutdown helper、確認都沒在執行 COM 呼叫後才 `stream.close()`——避免「把釋放交給 grab 執行緒」在 grab 已解脫而 shutdown helper 仍卡住時永不釋放，也避免兩條執行緒並發 Release 同組 COM（use-after-release）。janitor／shutdown helper 都補上 `ensure_thread_com`／`uninit_thread_com`（每個碰 COM 的執行緒都要自己的 apartment）。並行 close 只建立一顆共用的 Shutdown helper（鎖下登入 session），不再有人沒被 join 的第二顆。
- **閘門改斜率**（`memdiag`、`service`）：新增 commit 斜率偵測（60 秒視窗、≥40MB/s 觸發 `kind=slope`）。實測同進程重開以 110~250MB/s 洩漏，原 ceiling(16GB) 與 growth(2GB/300s) 在窗口填滿前**完全偵測不到**（`alert=False`），斜率規則約一分鐘即攔下。alert 加 `active` 旗標（斜率 ≥10MB/s＝仍在成長）：guard 仍擋任何警戒，但**自動關擷取只在 `active`**——高但平的歷史滯留只告警、不誤殺正常長擷取。警戒解除改依斜率＋門檻（不再綁累計 growth，消除計時脆弱性）。alert 存證補 `video_abandoned_sessions` 辨識孤兒。
- 測試＋10（單次 activate、錯誤路徑釋 sample、close 先 Shutdown、孤兒後解脫自釋、斜率觸發／滯留不動作、service 端 active gating），285 項雙版本全綠。

### 記憶體閘門攔下真實洩漏：close→open 循環 driver 堆緩衝（2026-12-09）

- **事件**：Video 頁顯示 `MEM_GUARD` 警戒——daemon 進程 commit 300 秒內 +8.4GB（閘門 2GB），與 330GB 事故同模式，**非誤報**；警報存證線程堆疊指向 `mf.read`/`_grab_loop`。取樣曲線：26MB → 恆速 ~250MB/s（≈60fps×4.15MB，一顆 1080p YUY2 影框）→ 停拍後 **持平不歸還**（commit 74GB／WS 3.37GB）。
- **根因（受控重現）**：close→open 快速循環下再開 1080p60，**每次循環漏 1.8~5.6GB commit**；單一連續 session（90 秒 1080p60）完全乾淨（28MB 穩定）。觸發鏈：UI 自動開啟與手動 re-apply 互相搶裝置 → 快速 close/open 循環 → UVC 驅動在管線尚未完全拆毀時重新協商、堆積串流緩衝（commit 計在本機進程）。停拍後殘留的 commit 屬驅動層持有，無法自使用者端 free——以「減少循環＋異常即停」雙管抑制，daemon 重啟即歸零。
- **保護升級**（memdiag alert 不再只擋新任務）：
  - **警戒觸發即自動關閉視訊擷取**（`MemDiag.alert_sink` → `Service._memdiag_alert_action`）：擷取唯讀可重啟、且是實證洩漏向量；UART 收集／任務／flash **絕不動**。
  - **growth 型警戒解除修正**：原解除條件綁 16GB 門檻一半，growth 事件（commit 未達門檻）實際上永不解除——改為「連續 2 樣本無規則觸發且單步成長 < 警戒/10」。
- **循環抑制**（video.py）：
  - **open 冪等**：同裝置同effective格式的 open（UI 自動開啟撞上）直接回現況、不碰驅動；不同格式仍 VIDEO_BUSY。
  - **teardown grace 1.5s**：close 後 1.5 秒內的 open 自動等驅動拆完再開。
- 測試＋4（alert_sink 觸發／容錯、growth 解除、冪等 open、grace 等待），275 項雙版本全綠。實測：修復後正常 1080p60 長時間擷取 90 秒 commit 穩定 28MB、close 後不滯留。

### Video 頁大視窗修正（2026-12-09）

- **畫面不再放大超過原生解析度**：`.tb-vid-img` 原 `width:100%` 在寬視窗（CSS 寬 > 1920）會把 1080p 影框放大顯示、文字發糊；改 `max-width:100%` 後只縮不放，寬視窗 1:1 顯示、兩側留黑邊，全螢幕同理（實測 naturalWidth 1920 渲染寬 ≤1920）。殘留軟糊屬擷取鏈本身（MJPEG 壓縮、手機鏡像縮放、螢幕 DPR 重取樣），非顯示端設定。
- **工具列聚攏**：移除 `tb-spacer`，「全螢幕／另存影格」紧跟控制群組，不再被推到超寬視窗的最右端與左群組脫節。

### Hub 嵌入主題接線（玻璃效果）＋總覽狀態卡（2026-12-09）

- **CSP 放行 Hub 背景樣式（玻璃效果的根因）**：`tb-theme.js` 在嵌入時會跨源載入 Hub 的 `tool-theme.css`（graphite／glass／liquid 等背景風格都定義在該檔），但本工具 CSP 只有 `style-src 'self'`，該樣式表一直被擋、嵌入 Hub 後永遠是無風格外殼（本工具是 repo 內唯一漏此項的 tool）。比照 Build-Runner／Code-Flow 模式改為 `style-src 'self' {hub_origin}/tool-theme.css`（127.0.0.1 與 localhost 兩種寫法）；`tests/test_web` 加契約斷言防回歸。實測 Hub（glass）嵌入後 `tool-theme.css` 200 載入、卡片與分頁呈半透明玻璃。
- **分頁列補 `tool-tabs` class**：tool-theme.css 的玻璃工具列規則以 `.tool-tabs` 為目標（Build-Runner 同款），原本只有 `tb-tabs` 不會套用。
- **總覽狀態卡堆疊**：4 張卡原 label 與數字同線擠在一起、Hub 嵌入寬度下第 4 張換行——比照 Build-Runner `.metric` 新增 `ba-metrics`/`ba-metric`（label 上、28px 數字下、單列四格）。
- Hub 背景風格屬 Hub 設定（Hub「管理工具」頁，存 localStorage `hub.bg`）；本次驗證已把本機 Hub 設為 glass。

### UI 視覺審查（全分頁，2026-12-09）

- **未知 hash 不再白屏**：打錯連結（如 `#dut` ≠ `#duts`）改回落總覽並亮起對應頁籤（`route()` fallback）。
- **空狀態提示**：總覽「進行中的收集／最近事件」、AI Activity 時間軸、Log／Console 檢視框由 CSS `[data-empty]:empty::after` 顯示導引文字，內容填入後自動消失（無需改渲染 JS）。
- **空選單不再塌縮**：`.tb-select` 設 `min-width:150px`（Log 的 Session 下拉在尚無 session 時曾塌成 ~30px）。
- **Console 頁高度**：檢視框改 `clamp(220px, 100vh-330px, 52vh)`，送出欄固定收進視口、不再被推到要捲動才看到。
- **預留模組頁語義修正**：三張卡片原誤用 `tb-empty`（虛線置中空狀態元件），改 `tb-card` 左對齊＋「未安裝」badge。
- **CSP 殘留清零**：最後一處 inline `style=`（mem-results 的 margin-top）改 class `ba-mt-8`；瀏覽器 console 的 `style-src 'self'` 誤報歸零。
- 資料修正：一個記憶專案名稱的歷史亂碼（`??`）經 `/api/memory/projects/update` 改回正確的中文名稱，API 中文往返驗證正常（亂碼屬殘留資料、非程式編譯路徑）。
- **黑底擷取框文字可讀性（淺色主題）**：擷取框固定黑底（letterbox），但框內「尚未擷取／提示」沿用主題 `tb-muted`——淺色主題下為深灰、黑底上讀不到；改為固定淺色系文字（`strong #e6e8ed`、hint `#a9adb7`），深／淺主題皆清晰。
- 檢視後判定為**非問題**維持原樣：總覽 4 張狀態卡在窄視口換行（`auto-fit` 預期行為）、Video 工具列在 1024px 視口換行（測試台 1920px 單行）、事件列卡片風格屬 ui-kit 設計語彙、淺色下「關閉」按鈕淡色為 disabled 語意。

### 記憶體診斷與保護（2026-12 commit 異常事件）

- **新增 `core/memdiag.py`**：daemon 與 MCP bridge 各自常駐 commit／working set 取樣器（ctypes 直呼 psapi，預設 30 秒一次）：樣本存記憶體 2 小時窗口＋JSONL 環狀檔（≤4 檔 × 4 MB，自動輪替）；系統 commit／可用 RAM 同場記錄；直屬子程序取 top 8。異常判定（程序 commit ≥ 16 GB，或 5 分鐘內成長 ≥ 2 GB）→ 寫一次存證檔 `diag/alert-*.json`（含執行中任務、各執行緒堆疊）＋事件 timeline `memdiag.alert`。
- **新任務閘門**：警戒中「啟動收集／開視訊／送等待任務／記憶匯入」四個安全節點回 `MEM_GUARD` 拒絕；進行中工作（含 BIOS 更新與韌體寫入）一律不中斷、不 kill，所有讀取路徑（含 `/api/diag/memory` 本身）保持可用供調查。警戒解除需連續兩次樣本低於門檻一半，並發 `memdiag.cleared`。
- **重要操作前後差值記錄**：`start_capture`／`video_open`／`memory_export`／`memory_import` 以 `op()` 記錄 commit／working set 前後值、耗時與單次成長 ≥ 64 MB 標記 `warn`。
- **`mf.py` 影框大小防線**：`GetCurrentLength` 超過 64 MB 直接回 `MfError`，不讓損壞驅動回報轉成巨量配置。
- **新 API／工具**：`GET /api/diag/memory`（read-only snapshot：最新樣本、近期趨勢、警戒狀態、環檔統計）；MCP 工具 `diag_memory`（共 44 個）。MCP bridge 程序也自帶取樣器寫入 `diag/mcp/`（事故程序可能是 bridge 而非 daemon）。
- 驗證：新增 `tests/test_memdiag.py` 9 項（警戒升起一次／解除、閘門、op 記錄、環上限、非 Windows 停用規則）；壓測（2000 次取樣＋450 次重查詢＋閘門觸發）commit 成長有界（+2.2 MB）；實機 daemon `/api/diag/memory` 正常回讀。**本次 330 GB 事件因程序已消失無法事後取證**，此機制於下次複發時留下 alert 存證。

### Video：「自動開啟」改為可勾選

- 工具列新增「自動開啟」checkbox（預設勾選＝維持原行為：進入頁面自動開啟裝置、中斷每 8 秒自動重開）；取消後 closed／lost 不再自動開、提示改指「請按開啟」，選擇以 localStorage（`ba.vidAutoOpen`）記憶；勾回立即嘗試開啟一次。手動「開啟」與串流中換格式的重開不受影響。瀏覽器實機驗證：取消 9 秒零 open 請求、重載記憶保持、勾回立即發出 open。

### Video：可選擷取格式（Web UI）

- Video 分頁新增「格式」下拉（fourcc × 解析度 × fps，由 `/api/video/formats` 填entry、重複 media type 去重；MJPG 群組置頂＝直通零解碼，群組內高解析度／高 fps 優先），開啟時把選定值帶入 `fourcc/width/height/fps`（後端 API 本來就支援，先前只有 UI 無法選）；「自動（建議）」維持交後端 `pick_format`。串流中選單鎖定（換格式須先關閉再開啟）並顯示使用中格式。
- 修正既有競態：`videoEnter`／「重新枚舉」平行載入 devices 與 formats，formats 拿到尚未填入的裝置索引而永遠顯示空清單；改 `.then()` 串行。
- 修正 Video 分頁啟動當機：Mem-1.5 把 boot `route()` 移到 video 區之前，第一次進入頁面即觸碰 `let vidTimer` 的 TDZ 拋 `ReferenceError`，中斷整個頂層啟動（狀態輪詢、Video 面板全死）；`vidTimer` 宣告移到 routing 區之前（commit 9ceb7b0）。

### Video：卡死可復原＋MJPEG 即時串流＋畫面縮放

- **驅動卡死復原**（實機 UGREEN 確認：HDMI 源斷掉後 sync `ReadSample` 卡在內核永不返回，修前 close 卡 `closing` 只能重啟 daemon）：close 進入即把 session 設 `closing`（期間 `frame()` 快速失敗 `VIDEO_CLOSING`）；逾時先呼叫 `IMFMediaSource::Shutdown()`（新 `CaptureStream.shutdown()`，helper 執行緒執行避免 Shutdown 自身被拖住）。**vtable 槽教訓**：初版打槽 15——`IMFMediaSource` vtable 只有 14 槽（IUnknown 0–2 → IMFMediaEventGenerator 3–7 → `GetCharacteristics`=8、`CreatePresentationDescriptor`=9、`Start`=10、`Stop`=11、`Pause`=12、**`Shutdown`=13**；`BeginSequence`/`EndSequence` 在 Win8 獨立的 `IMFMediaSourceEx`，不是尾部追加），槽 15 是 vtable 末端之外的未定義記憶體，回 `hr=0x00000000` 純屬垃圾值；修正為槽 13 後實機回 `0x80004003`（E_POINTER，驅動拒絕關機）、ReadSample 仍不返回——此卡在源斷死後軟體層無解，**孤離釋放**（orphan）是最終解：close 回 `state=abandoned`＋診斷 hr，daemon 立即恢復可用、可重新 open（實機：拔手機→close abandoned→立即重開成功）；孤離判定條件為 grab 執行緒**或** Shutdown helper 任一還活著（後者卡在 COM 呼叫中時 Release 會 use-after-release 崩潰）；卡死執行緒留待源恢復後自行退出（既有 session 檢查保證不干擾新工作），並發 close 只做一次孤離計數。`status()` 新增 `abandoned_sessions`。長期解（非同步 `IMFSourceReaderCallback` 回呼模式）記錄於計畫 §15。
- **`GET /api/video/stream`（MJPEG 即時串流）**：`multipart/x-mixed-replace` 直接推送影格環形緩衝的完整 JPEG（零轉碼）；新 `VideoManager.wait_frame(after_seq, timeout)` 以條件變量等新影格（無影格靜態場景不忙等）；裝置關閉即斷流、`starting` 可掛住等新影格；Viewer 關分頁屬正常結束。Video 分頁預設以 `<img src=/api/video/stream>` 顯示（「即時串流」勾選，取消回退 1 秒輪詢），串流中斷自動重連；實機 60 fps 推送、瀏覽器連續顯示。
- **畫面隨視窗縮放**：影格改放 `.tb-vid-box`（黑底置中、`width:100%; object-fit:contain`）並新增「全螢幕」按鈕（`:fullscreen` 下自動放滿）；原先 `max-width:100%` 寫在 inline style，被本工具的 CSP（`style-src 'self'`）擋掉而從未生效（1920 原生寬溢出裁切）——這是「畫面不隨視窗縮放」的真正原因，改入 tool.css 後如預期縮放。
- **Video 分頁自動開啟**（測試台情境：開頁面就要看到畫面，不必手動按開啟）：裝置為 `closed` 時自動呼叫開啟（沿用畫面選的格式，失敗 5 秒後再試）；`lost`（源中斷／裝置被拔）每 8 秒自動 close＋重開，接回線即恢復；手動「開啟裝置」按鈕與自動路徑共用同一函式（防並發重複 open）。
- **格式改三個下拉＋串流中直接換**：單一格選拆為「編碼（MJPG 置頂＝建議，直通零解碼）／解析度（依編碼連動）／fps（依編碼＋解析度連動）」，解析度與 fps 各有「自動」；**串流中改選任一項即自動 close→open 套用**（實機：@60→@30、MJPG→NV12→回 MJPG 全程免手動關閉、影格即恢復），不再是「開著就鎖選單」。非 MJPG 格式瀏覽器無法顯示原始影格（零轉碼設計），畫面區改顯示明確提示而非破圖。
- 測試 41 項 video（新增：卡死 close 解卡／孤離釋放＋重開、關閉中的 closing／VIDEO_CLOSING、並發 close 只孤離一次、Shutdown vtable 槽 13、wait_frame 語意、stream HTTP 契約 multipart 標頭與 part 主體、非 MJPG 串流 409）；全套 Python 3.12／3.14 雙綠。

### Mem-1.5（記憶專案＋匯出匯入，§12.10）

- `core/memory.py` schema v2：新增 `projects` 表（id／name／platforms／note），八張記憶表與 `session_state` 一律帶 `project_id`（預設 `default`），內容表帶 `imported_from` 來源標記。v1 資料庫啟動時 `_migrate_to_v2`（PRAGMA 檢查＋ALTER，既有列由欄位 DEFAULT 落入 `default`，不重寫資料）；較新 schema 仍拒開。
- 專案管理：`create_project`（id 限 `[A-Za-z0-9_-]{1,64}`）／`update_project`／`list_projects`（含各專案記憶數與 is_current）／`set_current_project`（存 meta）。八個記憶方法＋search 全部專案作用域：`project_id` 未給用當前專案，不存在的專案回 `PROJECT_NOT_FOUND`（404）；`search_memory(cross_projects=true)` 才跨專案；devices 以 device_key 為全域身分（轉接器不屬單一專案）。
- 匯出匯入 `.bamem.zip`：`export_project`（manifest.json＋每檔 sha256＋memory/*.jsonl＋可選證據檔；預設不含 session_state，`procedures_only`／`verified_only` 可篩）；`import_package` 先驗格式／schema 代際／逐檔 sha256（損壞整包拒收、零殘留），單交易套用；衝突策略 keep-both（預設，重新發 id 並重映封包內引用）／overwrite／skip；冪等（同內容重複匯入全 skipped_same）；證據檔解包到 `memory/evidence/` 並改寫列 path；匯入的 active checkpoint 降為 paused（不搶本機任務）；列帶 `imported_from=import:<src>@<ts>`、source 改 `import:<src>`——外部驗證≠本機驗證，第一次重用仍須 §12.3 三段檢查（強制執行於 Mem-4）。
- 權限邊界：MCP 新增 `get_current_project`／`list_projects`（41→43，唯讀）＋既有記憶工具加 `project_id`／`cross_projects` 參數；**切換／匯出／匯入刻意不做成 MCP 工具**——只開放給本機 Web UI 與 CLI，agent 不能靜默改寫寫入目標或灌入外部記憶。
- HTTP：`/api/memory/projects[/current|/update|/use]`、`GET /api/memory/export`（Download zip）、`POST /api/memory/import`（base64，先 `dry_run` 預覽）；`/api/memory/import` 的 body 上限單獨放寬至 24 MB（其餘仍 1 MB，web.py `BIG_BODY_PATHS`）。
- CLI：`--out pkg.zip memory-export [...]`／`--in pkg.zip memory-import [on_conflict=… dry_run=true project=…]`（選項放命令名前以相容舊版 argparse）；`DaemonClient.download()`（64 MB 上限）。
- Web UI「記憶」分頁：專案下拉＋切換／新建／匯出／匯入（匯入先 dry-run 顯示將新增與衝突數再確認）、搜尋命中帶「匯入·外部驗證」標記、狀態列顯示目前專案。
- 測試 241 項（新增 37：`tests/test_projects.py` 26——專案 CRUD／作用域、v1→v2 遷移、匯出封包結構、provenance、冪等、衝突三策略、tamper 整包拒收、dry-run、證據檔往返、session 降速、HTTP 契約與 body 上限；CLI 3——兩 daemon A→B 端到端；MCP 2——工具表與 agent 無提權面、project_id schema 驗證；Python 3.14／3.12 雙綠）。
- 修正：匯入對 `session_state`（無 `imported_from` 欄）與 evidence overwrite（無 `source` 欄）不再產生壞 SQL；`PROJECT_NOT_FOUND` 對齊 404。
- reviewer 審查（12 項）修正：
  - **severe**：匯入證據檔名可含 `..\` 逃離 `memory/evidence/`（Windows 把反斜線當分隔符）→ 檔名先正規化取 basename 再強制 `[A-Za-z0-9._-]` 白名單＋resolve 雙重檢查，並補惡意封包測試（上跳路徑限縮目錄內、非法字元整包拒絕、零逃逸）。
  - 匯出證據檔改**內容定址命名**（`evidence/<sha12>-<原名>`，manifest 帶 `orig`）：兩筆證據同名不同內容不再在 zip 內互相覆蓋（原本會無聲遺失一份）；匯入 repoint 改 sha256 優先、原名 fallback。
  - 同一封包匯入**不同專案**＝在目標專案建獨立複本（原本同 id 直接被跳過，「把經驗複製到另一專案」做不到）；keep-both 後重匯同一包以 origin＋內容去重，不再累積並存垃圾列；dry-run 也計算證據 repoint，預覽計數與實際結果一致。
  - `set_current_project`／`update_project` 補 `MEMORY_UNAVAILABLE` 503 入口檢查（DB 降級時不再噴 500）；manifest 的 `schema_version`／`exported_utc_ms` 非數字回 `PACKAGE_INVALID`（不再 500）；封包列違反表限制（IntegrityError）改判 `PACKAGE_INVALID` 400。
  - zip 解壓大小上限（單檔 64 MB／總量 256 MB）：24 MB body 上限擋不住壓縮炸弹。
  - `invalidate_memory` 加專案作用域：A 專案不能再失效 B 專案的記憶（跨專案需明示 `project_id`，MCP／HTTP 同步透傳）；`on_conflict=overwrite` 同理只改目標專案的列——同 id 列住在別專案時改為並存複本，不跨專案改寫。
  - `status()` 計數改**目前專案**作用域（帶 `counts_scope` 標記），不再全域計數誤導 UI。
  - 匯出補 `memory.exported` 審計事件（外帶公司資料行為）；dry-run 匯入改記 `memory.import_preview`（不再冒充寫入）。
  - repo 內公司平台名清除（測試與 UI 範例改 `demo-board`／`DemoBoardPkg`）；UI 改名預填現有名稱與平台、留空＝清空；移除 `web_api` 函式內重複 `import base64`。
- reviewer 二輪審查（0 severe／3 medium／6 light）全修：
  - 解壓上限改**實際位元組**計數（`_zip_read` 分塊讀，central-directory `file_size` 可被捏造；單檔 64 MB／總量 256 MB／manifest 8 MB），並補 zip bomb 實測（65 MB 零組 deflate 封包被拒）。
  - export 端證據檔名 sanitize（非白名單字元代換＋截斷，原名存 manifest `orig`）：含空白／中文檔名的自家封包不再被自家匯入端拒收（roundtrip 斷裂）。
  - twin 去重改**內容雜湊索引**（每表每 origin 一次建索引）：移除 `LIMIT 50` 漏判，重複匯入 O(rows)。
  - `exported_utc_ms` 非數字改拒（與 `schema_version` 一致）；manifest `files`／`project` 條目與 evidence 列 `path`／`sha256` 型別防護（非預期型別回 `PACKAGE_INVALID`，不再 500）。
  - 證據檔名攔截 Windows 保留裝置名（`nul`／`com1`…）與尾點名稱；惡意檔名測試補反斜線、單獨 `..` 案例。
  - UI `memRefresh` 先 `await memLoadProjects()`（改名 prompt 預填競態）。

### 審查修正（2026-12-08）

- 新增 CLI `bios_automation/cli.py`（tool.json 與 Run-CLI.bat 原本指向不存在的檔案）：`tools`／`status`／`<工具名> key=value`／`--args JSON`／`--out`／`--json`，與 MCP 共用工具表與參數驗證；審計類型 `cli.tool_call`（/api/audit 放行 `cli.*`）。
- 預設 port 8770 → 8820（8770 與 Issue-Importer 相同，往上找的範圍會碰到 HLK-Viewer 8780、Token-Meter 8790）。
- 單一實例鎖：資料夾 `daemon.lock`（Windows msvcrt／POSIX flock，行程結束即釋放），在啟動復原之前取得；第二個 daemon 回 `ALREADY_RUNNING` 並 exit 5，不再把第一個的執行中 session 標成 interrupted、也不覆寫 listener.json。
- `BIND_FAILED`／`ALREADY_RUNNING` 的 exit code 依 TOOL-SPEC 改為 5（原本誤用 HTTP 狀態欄位，實際 exit 1）。
- 測試與文件移除公司平台名與個人路徑（改用 DemoBoard、`C:\Python314\python.exe`、`py -3.12`）。
- 測試 211 項（新增 7：單一實例鎖跨行程、第二個 daemon 拒絕啟動、CLI 自動拉起／key=value／審計／exit 3）。

### Mem-1（Operational Memory 骨架＋Session Checkpoint 實動）

- `core/memory.py`：SQLite（WAL、單連線＋RLock、`schema_version` 拒開較新版）記憶層，表含 devices／ui_nodes／ui_edges／procedures／debug_notes／observations／evidence／session_state；FTS5 能力於 init 探測記 meta（目前搜尋用 LIKE，程序數小的階段足够，Mem-4 可無痛升級）。失敗一律降級 `MEMORY_UNAVAILABLE` 503，不炸 daemon。
- **Session Checkpoint（旗艦）**：`update_session_state` 每個里程碑寫入 goal／progress／current／next／last_verified，部分欄位合併更新；同一 DUT 自動沿用 current task handle（done／abandoned 後另開新任務）、task_id 不可跨 DUT。**daemon 重啟後 `get_session_state` 完整還原**；無參呼叫回傳 active 清單供新 session 的 agent 探索。
- 學習鐵律（§12.3）入程式：`save_observation` 僅能存 candidate／observed，observed 無證據拒寫（`EVIDENCE_REQUIRED`）；`save_verified_procedure` 每步必須有 `expected` checkpoint（`STEP_NOT_CHECKABLE`）＋證據＋聲明 `validation_method`，存入即 draft（released 為 Skill 需人工審核，Mem-4）；證據需引用真實 session（經 Storage 驗證）或 sha256；`invalidate_memory` 軟刪除留理由。
- MCP 工具 32→41：`get_session_state`／`update_session_state`／`search_memory`／`get_device_profile`／`get_ui_map`／`save_observation`／`save_verified_procedure`／`list_procedures`／`invalidate_memory`——全部純資料讀寫（readonly 可用），無任何提權面；procedure 存檔與 invalidate 記入 Event Timeline 審計。
- HTTP：`/api/memory/status|session|search|device|ui_map|observation|procedure|procedures|invalidate`；MCP validator 擴充 `array` 型別。Web UI 新增「記憶」分頁（checkpoint 清單＋關鍵字搜尋＋未驗證標註）。
- 測試 204 項（新增 57：checkpoint 重啟還原、鐵律拒寫、search 跨表＋NULL、HTTP 契約、MCP 端到端、DB 降級 503；Python 3.14／3.12 雙綠）。
- Reviewer 兩輪修正重點：**init 降級路徑自身會炸 daemon**（`_db` 未預建＋mkdir 在 try 外）；`invalidate` 對無 `verified`／`id` 欄的表（evidence／devices）回明確錯誤而非 500；devices 命中改以 device_key 當 id；執行中 `sqlite3.Error` 經 `_guarded`（含 rollback）統一轉 `MEMORY_UNAVAILABLE` 503 且 `/api/state` 的 `session_active` 單獨兜底不拖垮狀態頁；LIKE 萬用字元跳脫；三層（MCP／HTTP／manager）checkpoint 型別統一。

### M2-1（Video UVC 擷取：MF ctypes MJPEG 直通）

- `core/mf.py`：純 stdlib ctypes 的 Media Foundation 層（UVC 枚舉、原生格式、同步 ReadSample）。所有 GUID／vtable 槽位以 Windows SDK 10.0.22621 頭檔查證並在 UGREEN HDMI Capture（VID_345F PID_2130）實測；DLL 解析延遲、失敗僅降級為「不可用＋原因」，daemon 啟動不死。
- `core/video.py`：單裝置開啟＋背景擷取執行緒＋最新影格環形緩衝（預設 60 幀／32 MB）；開啟時略過前 3 幀管線殘影；裝置中斷（READERF_ERROR／拔卡）標記 lost 並保留最後錯誤。
- 新增 API：`/api/video/devices|formats|status|open|close|frame`；`/api/video/frame` 回二進位 JPEG＋`X-Frame-*` 溯源標頭（seq／擷取時間／格式／實測 fps）。
- MCP 工具 27→32：`list_video_devices`／`open_video_device`／`close_video_device`／`video_status`／`capture_frame`（回 MCP image content＋metadata 文字）。
- Web UI 新增 Video 分頁（裝置選單、開啟／關閉、1 秒自動更新畫面、另存影格、原生格式表）；無訊號時明確提示。
- 實機結論：枚舉 159 格式、開 MJPG #54 1920x1080@60、關閉、錯誤傳播皆通過；**UGREEN 無 HDMI 訊號源時無法啟動串流**（0xC00D3704 `MF_E_HW_MFT_FAILED_START_STREAMING`，非程式缺陷），影格內容需接上訊號源後補驗。
- 測試 147 項（新增 29：FakeMf 狀態機、HTTP 契約、MCP schema；Python 3.14 綠，3.12 見下方執行記錄）。

### M1 完成（UART Log／Console 收集＋統一 Core Service＋MCP＋Web UI）

- Reviewer 兩輪修正重點：`parent_alive` 缺 `SYNCHRONIZE` 權限使 Hub `--parent-pid` 啟動全滅（access mask 0x00101000＋argtypes）；events `tail`／游標 clamp；audit update 型別驗證；保留 dut_id `mcp` 不受註冊覆蓋；stop／連線失敗的狀態收尾。

- 核心層：pyserial 3.5 封裝（穩定識別鍵、DTR/RTS 防護）、收集執行緒（rotation 1..4 GB、raw＋index.jsonl CRC32、gap 標記＋指數退避重連、DISK_FULL 處理）、DUT 管理（log_only／shared_uart／separate_uart 三拓撲）、查詢分析（token-safe tail／regex 搜尋游標分頁／range／stats／compare／export＋sha256）。
- Core Service daemon（只綁 127.0.0.1）：READY 行＋listener.json、TOOL-SPEC 安全中介（Host／X-Toolbox-Request／Origin／CSP／1 MB／reject_constant）、非同步 TaskRunner、console TX 經權限強制（readonly／console_hid／power／flash）。
- MCP server（stdio JSON-RPC 2.0）：27 工具、daemon 自動拉起（不隨 client 死）、每次呼叫寫入 Event Timeline 審計、無任何提權／關服務工具。設定文件見 `docs/mcp-setup.md`。
- Web UI（ui-kit 3.4.0）：總覽／Log（tail 輪詢＋regex 搜尋高亮）／Console（TX 授權流程）／DUT 管理（埠表＋本機授權）／AI Activity Timeline。
- 驗收（模擬／實機分欄）：模擬 2 MB 已知序列浸泡位元組完全一致；實機 COM10 loopback 5 分鐘 3,456,000 bytes／54,000 records 零缺失零重複零順序異常零 gap、CRC ok；OpenCode agent 端到端通過；封網檢查通過（僅 127.0.0.1）。
- 修正：開埠中途 stop 的 race 會使 session meta 永久卡在 active（僵屍 run 占用 DUT 與埠）；`_RawWriter` rotation 邊界、Win32 handle 洩漏、搜尋視窗行邊界等共 20 餘項（詳見 git log）。
- 測試 106 項（Python 3.12／3.14 雙版本）。

### 專案建立（M1）

- 建立 Dev-Toolbox 工具骨架：`tool.json`（id `bios-automation`、port 8770）、Run-Web／Run-CLI／Run-Service／Run-MCP／Run-Soak.bat（headless daemon）。
- vendor pyserial 3.5（剔除 `rfc2217.py` 與 socket urlhandler，保留 `loop://`，詳見 `VENDOR-LICENSES.md`）。
- ui-kit 3.4.0 複製入 `ui/`。

## [0.1.0]

- 開發版起始。
