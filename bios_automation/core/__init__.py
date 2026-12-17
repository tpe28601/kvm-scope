"""Core Service 模組邊界（M1 起逐步實作）：

- dut_manager   DUT 註冊／UART 拓撲（log_only / shared_uart / separate_uart / kvm_only）
- capture       收集執行緒、rotation、斷線 gap 標記、重連、完整性
- storage       session 目錄、events.jsonl、設定與 listener.json
- analysis      tail／搜尋／range／stats／compare／export
- tasks         非同步 task（wait_for_log 等）與取消
- permissions   四級權限（readonly / console_hid / power / flash），TX 由 Core 強制驗證
- video         UVC 擷取（M2）
- hid           USB HID 報告與後端（FakeHid／Ch9329，設定見 hidconfig.py）
- triggers      Event Trigger（UART/畫面條件 → 預先授權動作，預留）
"""
