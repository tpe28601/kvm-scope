"""Install text recognition (OCR) for KVM Scope from the command line.

    py -3 tools/setup_ocr.py                 download it from GitHub and install
    py -3 tools/setup_ocr.py --zip <file>    install a ZIP that was downloaded before
    py -3 tools/setup_ocr.py --remove        delete it again

The page does the same under 設定 > 模組狀態. Nothing is added to your own Python.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.ocr_setup import OcrSetup  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402

STEPS = {"check": "檢查磁碟空間", "download": "下載", "verify": "驗證檔案", "extract": "解壓縮",
         "test": "讀一張測試圖"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="安裝 KVM Scope 的文字辨識（OCR）")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--zip", help="用已經下載的 OCR 套件安裝，不需要網路")
    what.add_argument("--remove", action="store_true", help="刪除文字辨識")
    parser.add_argument("--data-dir", help="資料夾；預設和服務相同")
    args = parser.parse_args(argv)
    setup = OcrSetup(Storage(args.data_dir).root)
    try:
        if args.remove:
            setup.remove()
            print("已刪除文字辨識。")
            return 0
        if args.zip and not Path(args.zip).is_file():
            print(f"找不到檔案：{args.zip}", file=sys.stderr)
            return 1
        print(f"OCR 套件 {setup.pin['version']}，安裝後約 {setup.pin['unpacked'] / 1e6:.0f} MB")
        setup.start_file(args.zip) if args.zip else setup.start_online()
        shown = None
        while True:
            job = setup.status()["job"]
            if job["step"] != shown and job["step"]:
                shown = job["step"]
                print(STEPS.get(shown, shown) + " ...", flush=True)
            if job["state"] != "running":
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        setup.cancel()
        setup.join(30)
        print("已取消。")
        return 1
    except ToolError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    if job["state"] != "done":
        print(job["error"] or "已取消。", file=sys.stderr)
        return 1
    print("完成。KVM Scope 不必重開就能使用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
