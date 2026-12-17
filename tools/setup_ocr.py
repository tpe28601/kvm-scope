"""Install text recognition (RapidOCR) for KVM Scope into its own environment.

    py -3 tools/setup_ocr.py            install or repair
    py -3 tools/setup_ocr.py --remove   delete it again

Nothing is added to your own Python. About 320 MB goes into the `ocr-env` folder
under the KVM Scope data folder. The models come inside the package, so reading
text works without a network afterwards.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core.ocr import ENV_NAME, WORKER, env_python  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402

PACKAGES = ("rapidocr==3.10.1", "onnxruntime==1.32.0")


def main(argv=None):
    parser = argparse.ArgumentParser(description="安裝 KVM Scope 的文字辨識（RapidOCR）")
    parser.add_argument("--remove", action="store_true", help="刪除文字辨識環境")
    parser.add_argument("--data-dir", help="資料夾；預設和服務相同")
    args = parser.parse_args(argv)
    root = Path(Storage(args.data_dir).root)
    folder, python = root / ENV_NAME, env_python(root)
    if args.remove:
        if folder.is_dir():
            shutil.rmtree(folder)
        print(f"已刪除：{folder}")
        return 0
    if not python.is_file():
        print(f"建立環境：{folder}")
        subprocess.run([sys.executable, "-m", "venv", str(folder)], check=True)
    print("下載並安裝 " + "、".join(PACKAGES) + "（約 320 MB，需要幾分鐘）")
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                    "--quiet", *PACKAGES], check=True)
    print("試著載入模型 ...")
    test = subprocess.run([str(python), "-I", str(WORKER)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, timeout=120)
    if b'"ready": true' not in test.stdout:
        print("載入失敗：" + test.stdout[4:].decode("utf-8", "replace"))
        return 1
    print("完成。KVM Scope 不必重開就能使用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
