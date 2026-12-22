"""Build the OCR package that KVM Scope installs (a release asset of its own).

    py -3.12 tools/pack_ocr.py --version 1.0.0 --out dist

Run it with a complete 64-bit CPython 3.12 for Windows. The package brings that Python
along, so it does not depend on the one KVM Scope runs on. Every wheel is pinned
by hash in tools/ocr-requirements.txt (`--lock` writes that file again).

It writes the ZIP and then kvm_scope/ocr-package.json: the name, size and SHA-256
this version of KVM Scope accepts. Publish the ZIP unchanged as release tag
`ocr-v<version>`; building again makes another SHA-256.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kvm_scope.core import ocr_setup  # noqa: E402

LOCK = Path(__file__).with_name("ocr-requirements.txt")
TOP = ("rapidocr==3.10.1", "onnxruntime-directml==1.24.4", "msvc-runtime==14.44.35112")
# onnxruntime-directml also runs on the CPU, so one package serves both choices.
# It asks for sympy (and mpmath), which only its model-conversion tools import.
UNUSED = {"sympy", "mpmath"}
# onnxruntime needs these two and Windows does not always have them.
MSVC = ("msvcp140.dll", "msvcp140_1.dll")
REPO = "https://github.com/tpe28601/kvm-scope/releases/download"
SKIP_LIB = {"site-packages", "__pycache__", "test", "tests", "idlelib", "ensurepip", "tkinter",
            "turtledemo", "lib2to3", "venv"}
SKIP_DLL = re.compile(r"^(_test.*|_tkinter|_ctypes_test|tcl86t|tk86t|zlib1|_msi)\.(pyd|dll)$|\.ico$", re.I)


def sha256(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def pip(*args):
    subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", *args], check=True)


def lock(folder):
    pip("download", "--quiet", "--only-binary=:all:", "--dest", str(folder), *TOP)
    lines = ["# Wheels inside the OCR package. Written by: py -3.12 tools/pack_ocr.py --lock"]
    for wheel in sorted(Path(folder).glob("*.whl"), key=lambda p: p.name.lower()):
        name, version = wheel.name.split("-")[:2]
        if name.replace("_", "-").lower() in UNUSED:
            continue
        lines.append(f"{name.replace('_', '-').lower()}=={version} --hash=sha256:{sha256(wheel)}")
    LOCK.write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    print(f"{LOCK}: {len(lines) - 1} wheels")


def copy_python(target):
    home = Path(sys.base_prefix)
    target.mkdir(parents=True)
    for file in home.iterdir():
        if file.is_file() and (file.suffix == ".dll" or file.name in ("python.exe", "LICENSE.txt")):
            shutil.copy2(file, target)
    shutil.copytree(home / "Lib", target / "Lib",
                    ignore=lambda _, names: [n for n in names if n in SKIP_LIB or n.endswith(".pyc")])
    shutil.copytree(home / "DLLs", target / "DLLs",
                    ignore=lambda _, names: [n for n in names if SKIP_DLL.search(n)])
    # With this file python.exe looks nowhere else: no registry, no environment variables.
    tag = f"python{sys.version_info.major}{sys.version_info.minor}"
    (target / f"{tag}._pth").write_text("Lib\nDLLs\n.\n..\\site\n", encoding="ascii")


def add_packages(stage):
    site = stage / "site"
    pip("install", "--quiet", "--no-deps", "--only-binary=:all:", "--require-hashes", "--no-compile",
        "--target", str(site), "-r", str(LOCK))
    found = {}
    for file in list(site.rglob("*.dll")):
        if file.name.lower() in MSVC:
            found.setdefault(file.name.lower(), file.read_bytes())
    for name in MSVC:
        (stage / "python" / name).write_bytes(found[name])
    # Only the two DLLs above are wanted from msvc-runtime; its licence stays.
    for file in [*site.glob("msvc_runtime*.pyd"), *site.glob("*.dll")]:
        file.unlink()
    shutil.rmtree(site / "bin", ignore_errors=True)
    shutil.rmtree(site / "Scripts", ignore_errors=True)
    for file in (site / "cv2").glob("opencv_videoio_ffmpeg*.dll"):
        file.unlink()                               # video decoding: 41 MB nobody uses


def write_zip(stage, path):
    files = sorted((p for p in stage.rglob("*") if p.is_file() and "__pycache__" not in p.parts),
                   key=lambda p: p.relative_to(stage).as_posix())
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as out:
        for file in files:
            info = zipfile.ZipInfo(file.relative_to(stage).as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(info, file.read_bytes())
    return len(files), sum(f.stat().st_size for f in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lock", action="store_true", help="write tools/ocr-requirements.txt again")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--out", default="dist")
    parser.add_argument("--notes", default="", help="what is new, one line, shown before installing")
    args = parser.parse_args(argv)
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2 ** 32:
        parser.error("use 64-bit CPython 3.12 for Windows")
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        parser.error("--version must be X.Y.Z")
    with tempfile.TemporaryDirectory(prefix="kvm-scope-ocr-") as temp:
        if args.lock:
            return lock(temp)
        stage = Path(temp) / "stage"
        copy_python(stage / "python")
        add_packages(stage)
        (stage / ocr_setup.MANIFEST).write_text(json.dumps({
            "id": ocr_setup.PACKAGE_ID, "version": args.version, "abi": ocr_setup.ABI,
            "engine": TOP[0].replace("==", " "), "python": sys.version.split()[0]}, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        name = f"kvm-scope-ocr-{args.version}-win-x64.zip"
        out = Path(args.out).resolve()
        out.mkdir(parents=True, exist_ok=True)
        count, unpacked = write_zip(stage, out / name)
        # The same check the installer makes, on what is really inside the ZIP.
        ocr_setup.extract(out / name, Path(temp) / "check")
        ocr_setup.self_test(Path(temp) / "check")
    pin = {"version": args.version, "abi": ocr_setup.ABI, "file": name,
           "size": (out / name).stat().st_size, "sha256": sha256(out / name),
           "unpacked": unpacked, "url": f"{REPO}/ocr-v{args.version}/{name}",
           "notes": args.notes}
    ocr_setup.PIN.write_text(json.dumps(pin, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{out / name}\n{count} files, {pin['size'] / 1e6:.0f} MB, {unpacked / 1e6:.0f} MB unpacked")
    print(f"{pin['sha256']}  -> {ocr_setup.PIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
