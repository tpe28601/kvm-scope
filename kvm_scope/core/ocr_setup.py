"""Install, check and remove the OCR package (online or from a ZIP).

A package is a folder with its own Python, so it does not depend on the one that
runs KVM Scope. Installed ones live in <data>/ocr/<folder>; <data>/ocr/active.json
names the folder in use and is only written after that folder has read a test
picture, so a failed or cancelled install leaves the old one working.

kvm_scope/ocr-package.json names the one package this version installs. Its size
and SHA-256 come with KVM Scope, so a ZIP carried over by hand is checked as
strictly as a download. The abi number only changes when ocr_worker.py can no
longer use an older package.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import shutil
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from ..paths import atomic_write_json
from .errors import ToolError

ABI = 1
PACKAGE_ID = "kvm-scope-ocr"
MANIFEST = "ocr-package.json"
PIN = Path(__file__).resolve().parents[1] / MANIFEST
WORKER = Path(__file__).with_name("ocr_worker.py")
LEGACY = "ocr-env"                    # made by tools/setup_ocr.py up to 0.6.0
FOLDER = "ocr"
SPARE = 50 * 1024 * 1024
TEST_TIMEOUT = 180.0                  # the first start also compiles the Python files
MAX_FILES = 20_000
ATTEMPTS, RETRY_WAIT = 4, 1.0           # a cut download goes on where it stopped
# "KVM Scope 123" as a small JPEG: proves the models load and read.
TEST_WORD = "scope123"


class Cancelled(Exception):
    pass


def pinned():
    return json.loads(PIN.read_text(encoding="utf-8"))


def _read(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def find(root):
    """What is installed: {"kind": "package"|"legacy", "python", ...} or None."""
    root = Path(root)
    name = _read(root / FOLDER / "active.json").get("folder")
    if isinstance(name, str) and name and Path(name).name == name:
        folder = root / FOLDER / name
        python, about = folder / "python" / "python.exe", _read(folder / MANIFEST)
        if python.is_file() and about.get("id") == PACKAGE_ID:
            return {"kind": "package", "python": python, "folder": folder, "version": about.get("version"),
                    "engine": about.get("engine"), "usable": about.get("abi") == ABI}
    folder = root / LEGACY
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.is_file():
        return {"kind": "legacy", "python": python, "folder": folder, "version": None,
                "engine": None, "usable": True}
    return None


def check_file(path, pin):
    if Path(path).stat().st_size == pin["size"]:
        with open(path, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() == pin["sha256"]:
                return
    raise ToolError("OCR_WRONG_PACKAGE",
                    f"這不是這一版需要的檔案，或檔案不完整。請使用 {pin['file']}。", 422)


def extract(archive, target, progress=lambda done, total: None):
    target = Path(target)
    try:
        with zipfile.ZipFile(archive) as source:
            items = [i for i in source.infolist() if not i.is_dir()]
            total, done = sum(i.file_size for i in items), 0
            if len(items) > MAX_FILES:
                raise ValueError("too many files")
            for item in items:
                path = PurePosixPath(item.filename)
                if path.is_absolute() or ".." in path.parts or ":" in item.filename or "\\" in item.filename:
                    raise ValueError(item.filename)
                out = target.joinpath(*path.parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as data, open(out, "wb") as sink:
                    shutil.copyfileobj(data, sink, 1024 * 1024)
                done += item.file_size
                progress(done, total)
    except (zipfile.BadZipFile, ValueError, EOFError) as exc:
        raise ToolError("OCR_WRONG_PACKAGE", f"ZIP 內容不正確：{exc}", 422) from exc


def self_test(folder):
    """Read the test picture with the package in `folder`."""
    about = _read(Path(folder) / MANIFEST)
    if about.get("id") != PACKAGE_ID or about.get("abi") != ABI:
        raise ToolError("OCR_WRONG_PACKAGE", "這個 OCR 套件和這一版 KVM Scope 不相容。", 422)
    jpeg, head = base64.b64decode(TEST_JPEG), b'{"region": null}'
    try:
        done = subprocess.run([str(Path(folder) / "python" / "python.exe"), "-I", str(WORKER)],
                              input=struct.pack("<II", len(head), len(jpeg)) + head + jpeg,
                              capture_output=True, timeout=TEST_TIMEOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError("OCR_TEST_FAILED", f"OCR 套件開不起來：{exc}", 502) from exc
    out, messages = done.stdout, []
    while len(out) >= 4:
        size = struct.unpack("<I", out[:4])[0]
        messages.append(json.loads(out[4:4 + size]))
        out = out[4 + size:]
    last = messages[-1] if messages else {}
    text = "".join(line["text"] for line in last.get("lines", []))
    if TEST_WORD not in text.replace(" ", "").lower():
        why = last.get("error") or (f"讀到「{text[:40]}」" if len(messages) > 1 else
                                    done.stderr.decode("utf-8", "replace").strip()[-200:] or "沒有回應")
        raise ToolError("OCR_TEST_FAILED", f"OCR 測試沒有通過：{why}", 502)


class OcrSetup:
    """One install at a time, in the background. `release()` stops a running OCR child."""

    def __init__(self, root, release=lambda: None, pin=None):
        self.root = Path(root)
        self.home = self.root / FOLDER
        self._release = release
        self._pin = pin
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread = None
        self._job = {"state": "idle", "step": None, "done": 0, "total": 0, "error": None}
        self._size = {}

    @property
    def pin(self):
        if self._pin is None:
            self._pin = pinned()
        return self._pin

    # ------------------------------------------------------------------ state
    def _folder_size(self, folder):
        key = str(folder)
        if key not in self._size:
            total = 0
            for base, _, files in os.walk(folder):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(base, name))
                    except OSError:
                        pass
            self._size[key] = total
        return self._size[key]

    def status(self):
        now, pin = find(self.root), self.pin
        state = "none"
        if now:
            state = ("legacy" if now["kind"] == "legacy" else "outdated" if not now["usable"] else
                     "ready" if now["version"] == pin["version"] else "update")
        return {"state": state,
                "installed": now and {"version": now["version"], "engine": now["engine"],
                                      "bytes": self._folder_size(now["folder"])},
                "package": {**{k: pin[k] for k in ("version", "file", "size", "unpacked", "url")},
                            "notes": pin.get("notes", "")},
                # The 0.6.0 environment is still there next to a package that works.
                "legacy_left": bool(now and now["kind"] == "package" and (self.root / LEGACY).is_dir()),
                "job": dict(self._job)}

    def _set(self, **values):
        self._job = {**self._job, **values}

    def _progress(self, done, total):
        if self._cancel.is_set():
            raise Cancelled
        self._set(done=done, total=total)

    def _begin(self):
        with self._lock:
            if self._job["state"] == "running":
                raise ToolError("OCR_BUSY", "正在安裝 OCR，請等它完成或先取消。", 409)
            self._cancel.clear()
            self._job = {"state": "running", "step": "check", "done": 0, "total": 0, "error": None}

    def _fail(self, exc):
        if isinstance(exc, Cancelled):
            self._set(state="cancelled", error=None)
        else:
            text = exc.message if isinstance(exc, ToolError) else f"安裝失敗：{exc}"
            self._set(state="failed", error=text)

    # ---------------------------------------------------------------- install
    def _check_space(self, with_zip):
        if os.name != "nt":
            raise ToolError("OCR_UNSUPPORTED", "OCR 套件只支援 64 位元 Windows。", 409)
        need = self.pin["unpacked"] + SPARE + (self.pin["size"] if with_zip else 0)
        free = shutil.disk_usage(self.root).free
        if free < need:
            raise ToolError("OCR_NO_SPACE", f"磁碟空間不足：需要 {need / 1e6:.0f} MB，"
                            f"目前剩 {free / 1e6:.0f} MB。", 507)

    def _temp(self):
        self.home.mkdir(parents=True, exist_ok=True)
        return self.home / f".download-{uuid.uuid4().hex[:8]}.zip"

    def start_online(self):
        self._begin()
        self._run(lambda: self._install(None, None))
        return self.status()

    def start_file(self, path):
        """Install from a ZIP that stays where it is (command line)."""
        self._begin()
        self._run(lambda: self._install(Path(path), None))
        return self.status()

    def receive(self, stream, size):
        """Take an uploaded ZIP, then install in the background."""
        if size != self.pin["size"]:
            raise ToolError("OCR_WRONG_PACKAGE",
                            f"這不是這一版需要的檔案。請使用 {self.pin['file']}。", 422)
        self._begin()
        temp = None
        try:
            self._check_space(True)
            temp = self._temp()
            self._set(step="copy")
            with open(temp, "wb") as sink:
                left = size
                while left:
                    block = stream.read(min(left, 1024 * 1024))
                    if not block:
                        raise ToolError("OCR_UPLOAD_CUT", "檔案沒有傳完，請再試一次。", 400)
                    sink.write(block)
                    left -= len(block)
                    self._progress(size - left, size)
        except BaseException as exc:
            self._fail(exc)
            if temp:
                temp.unlink(missing_ok=True)
            if isinstance(exc, Cancelled):
                raise ToolError("OCR_CANCELLED", "已取消安裝。", 409) from exc
            raise
        self._run(lambda: self._install(temp, temp))
        return self.status()

    def _run(self, work):
        def guarded():
            try:
                work()
                self._set(state="done", step=None)
            except Exception as exc:  # noqa: BLE001 - shown in the page
                self._fail(exc)
        self._thread = threading.Thread(target=guarded, daemon=True, name="ocr-setup")
        self._thread.start()

    def join(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    def cancel(self):
        self._cancel.set()
        return self.status()

    def _download(self, target):
        pin = self.pin
        self._set(step="download", done=0, total=pin["size"])
        done, last = 0, None
        with open(target, "wb") as sink:
            for attempt in range(ATTEMPTS):
                if attempt and self._cancel.wait(RETRY_WAIT):
                    raise Cancelled
                headers = {"User-Agent": "kvm-scope", **({"Range": f"bytes={done}-"} if done else {})}
                try:
                    with urllib.request.urlopen(urllib.request.Request(pin["url"], headers=headers),
                                                timeout=30) as source:
                        if source.status != 206:               # no resume: from the start
                            done = 0
                            sink.seek(0)
                            sink.truncate()
                        while block := source.read(256 * 1024):
                            sink.write(block)
                            done += len(block)
                            self._progress(min(done, pin["size"]), pin["size"])
                            if done > pin["size"]:
                                return                         # check_file refuses it
                    if done == pin["size"]:
                        return
                    last = "連線提早結束"
                except urllib.error.HTTPError as exc:
                    raise ToolError("OCR_DOWNLOAD_FAILED", f"GitHub 回應 {exc.code}，沒有下載到檔案。"
                                    "可以在別台電腦下載後改用離線安裝。", 502) from exc
                except (OSError, http.client.HTTPException) as exc:
                    last = str(getattr(exc, "reason", exc)).rstrip("。")
        raise ToolError("OCR_DOWNLOAD_FAILED", f"下載中斷或連不上 GitHub（{last}）。"
                        "可以再試一次，或在別台電腦下載後改用離線安裝。", 502)

    def _install(self, archive, temp):
        folder = None
        try:
            self._set(step="check")
            self._check_space(archive is None)
            self._sweep()
            if archive is None:
                archive = temp = self._temp()
                self._download(temp)
            self._set(step="verify", done=0, total=0)
            check_file(archive, self.pin)
            self._progress(0, 0)
            self._set(step="extract")
            folder = self.home / f"{self.pin['version']}-{uuid.uuid4().hex[:6]}"
            extract(archive, folder, self._progress)
            self._set(step="test", done=0, total=0)
            self_test(folder)
            self._progress(0, 0)                          # last chance to cancel
            atomic_write_json(self.home / "active.json", {"folder": folder.name})
            folder = None
        finally:
            for leftover in (temp, folder):
                if leftover is not None:
                    _delete(leftover)
        self._size.clear()
        self._release()                                   # the next read starts the new one
        self._sweep()

    def _sweep(self):
        """Delete what no longer is in use. A folder Windows still holds goes next time."""
        if not self.home.is_dir():
            return
        keep = {"active.json", "accel.json", _read(self.home / "active.json").get("folder")}
        for item in self.home.iterdir():
            if item.name not in keep and not (item.name.startswith(".download-") and self._is_fresh(item)):
                _delete(item)

    @staticmethod
    def _is_fresh(path):
        try:
            return time.time() - path.stat().st_mtime < 3600
        except OSError:
            return False

    # ----------------------------------------------------------------- remove
    def remove(self, legacy_only=False):
        """Delete the installed OCR. `legacy_only` keeps the package and drops the 0.6.0 one."""
        self._begin()
        try:
            if legacy_only and (find(self.root) or {}).get("kind") != "package":
                raise ToolError("OCR_NOT_INSTALLED", "新的 OCR 套件還沒裝好，先保留舊的。", 409)
            self._release()
            if not legacy_only:
                (self.home / "active.json").unlink(missing_ok=True)
                _delete(self.home)
            _delete(self.root / LEGACY)
            self._size.clear()
            left = [p for p in (self.root / LEGACY, None if legacy_only else self.home) if p and p.exists()]
            if left:
                raise ToolError("OCR_IN_USE", "有檔案正在使用，沒有完全刪除。請稍後再試一次。", 409)
            self._set(state="idle", step=None)
        except BaseException as exc:
            self._fail(exc)
            raise
        return self.status()


def _delete(path):
    path = Path(path)
    for _ in range(5):
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
            return True
        except OSError:
            time.sleep(0.2)                # virus scanner, or a child that is just ending
    return False


TEST_JPEG = (
    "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"
    "edG6zJvMbAxvugYHbotdERERERERERERERERERERERERERERERERERERERERERERERERERERERERERERERF//9k="
)
