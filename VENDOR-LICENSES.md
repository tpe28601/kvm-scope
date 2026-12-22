# Vendored 第三方元件授權

## pyserial 3.5

- 來源：https://github.com/pyserial/pyserial（commit `a5c48d445fbc1943d4fabf8d9090a50fda3172fd`，2026-12-08 取件）
- 授權：見 `vendor/pyserial-LICENSE.txt`（原始作者 Chris Liechti，BSD 同款授權）
- 位置：`vendor/serial/`
- **修改記錄**：
  - 刪除 `serial/rfc2217.py`（網路串口後端）。
  - 刪除 `serial/urlhandler/protocol_socket.py`、`protocol_rfc2217.py`、`protocol_cp2110.py`（urlhandler 層的 TCP 後端）。
  - 理由：本工具政策為純本機運行，不允許任何網路串口來源；減少攻擊面。
  - 保留 `protocol_loop.py`（`loop://` 本機迴圈，自動化測試使用）與 `protocol_hwgrep.py`（本機列舉）。
  - 其餘檔案未改動。
- 重新取得方式：以來源 repo 的 `serial/` 目錄複製後刪除 `rfc2217.py` 即可；升級需重跑 `tests/test_vendor_pyserial.py` 與 UART 環迴測試。

## OCR 套件（另外下載，不在 KVM Scope 的 ZIP 裡）

`kvm-scope-ocr-*.zip` 由 `tools/pack_ocr.py` 產生，內容和版本見 `tools/ocr-requirements.txt`。各套件的授權檔在 ZIP 的 `site/*.dist-info/` 裡，Python 的在 `python/LICENSE.txt`；`msvcp140.dll` 與 `msvcp140_1.dll` 是 Microsoft Visual C++ 可轉散發檔案，未修改；`onnxruntime-directml` 附帶的 `DirectML.dll` 也是 Microsoft 的可轉散發檔案，未修改。
