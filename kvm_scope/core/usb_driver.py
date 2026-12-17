"""USB-to-serial adapters: find the ones without a driver and install the maker's.

KVM Scope does not ship drivers (their licences do not let us pass them on). The
operator downloads the ZIP from FTDI or WCH; this module checks that it fits a
connected adapter and is signed, then hands it to Windows' own pnputil, which
asks for an administrator.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from .errors import ToolError

MAX_ZIP = 64 * 1024 * 1024
MAX_UNPACKED = 256 * 1024 * 1024
MAX_FILES = 2000
NO_DRIVER = (1, 18, 28)          # not configured, reinstall, no driver installed
WCH = "https://www.wch-ic.com/downloads/"
FTDI = "https://ftdichip.com/drivers/vcp-drivers/"
CH34 = WCH + "CH341SER_ZIP.html"
CH343 = WCH + "CH343SER_ZIP.html"
WCH_CHIPS = {"7523": ("CH340", CH34), "7522": ("CH340", CH34), "5523": ("CH341", CH34),
             "55D2": ("CH342", CH343), "55D3": ("CH343", CH343), "55D4": ("CH9102", CH343),
             "55D5": ("CH344", CH343), "55D8": ("CH9101", CH343)}


def chip(hardware):
    """(maker, chip, download page) for a USB id such as USB\\VID_1A86&PID_7523."""
    match = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", hardware.upper())
    if match and match[1] == "0403":
        return "FTDI", "FT232 系列", FTDI
    if match and match[1] == "1A86" and match[2] in WCH_CHIPS:
        return ("WCH", *WCH_CHIPS[match[2]])
    return None


def _usb_devices():
    """(instance id, problem code or 0, {driver key, port}) for every connected USB device."""
    if os.name != "nt":
        return []
    import winreg
    cfg = ctypes.WinDLL("cfgmgr32")
    flags, size = 0x1 | 0x100, ctypes.c_ulong()          # by enumerator, present only
    found = []
    for enumerator in ("USB", "FTDIBUS"):
        if cfg.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), enumerator, flags) or size.value < 2:
            continue
        buffer = ctypes.create_unicode_buffer(size.value)
        if cfg.CM_Get_Device_ID_ListW(enumerator, buffer, size, flags):
            continue
        for device in filter(None, buffer[:size.value].split("\0")):
            node, state, problem = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
            if (cfg.CM_Locate_DevNodeW(ctypes.byref(node), device, 0)
                    or cfg.CM_Get_DevNode_Status(ctypes.byref(state), ctypes.byref(problem), node, 0)):
                continue
            about = {}
            base = rf"SYSTEM\CurrentControlSet\Enum\{device}"
            for key, name, label in ((base, "Driver", "driver"),
                                     (base + r"\Device Parameters", "PortName", "port")):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as opened:
                        about[label] = winreg.QueryValueEx(opened, name)[0]
                except OSError:
                    pass
            if about.get("driver"):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                        r"SYSTEM\CurrentControlSet\Control\Class" + "\\" + about["driver"]) as opened:
                        about["version"] = winreg.QueryValueEx(opened, "DriverVersion")[0]
                except OSError:
                    pass
            found.append((device, problem.value if state.value & 0x400 else 0, about))
    return found


def scan(devices=None):
    """{"missing": [...], "ready": [...]} for the serial adapters KVM Scope knows."""
    missing, ready = [], []
    for device, problem, about in (_usb_devices() if devices is None else devices):
        known = chip(device.replace("+", "&"))            # FTDIBUS\VID_0403+PID_6001+...
        if not known:
            continue
        row = {"maker": known[0], "chip": known[1], "url": known[2]}
        if problem in NO_DRIVER:
            match = re.search(r"VID_[0-9A-F]{4}&PID_[0-9A-F]{4}", device.upper().replace("+", "&"))
            missing.append({**row, "id": match[0]})
        elif about.get("port") and not problem:
            ready.append({**row, "port": about["port"], "version": about.get("version")})
    return {"missing": missing, "ready": sorted(ready, key=lambda r: r["port"])}


def _unpack(archive, target):
    try:
        with zipfile.ZipFile(archive) as source:
            items = [i for i in source.infolist() if not i.is_dir()]
            if len(items) > MAX_FILES or sum(i.file_size for i in items) > MAX_UNPACKED:
                raise ValueError("檔案太多或太大")
            for item in items:
                path = PurePosixPath(item.filename.replace("\\", "/"))
                if path.is_absolute() or ".." in path.parts or ":" in item.filename:
                    raise ValueError(item.filename)
                out = Path(target).joinpath(*path.parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as data, open(out, "wb") as sink:
                    shutil.copyfileobj(data, sink)
    except zipfile.BadZipFile as exc:
        raise ToolError("DRIVER_BAD_ZIP", "這個檔案不是完整的 ZIP。", 422) from exc
    except (ValueError, OSError, RuntimeError) as exc:
        raise ToolError("DRIVER_BAD_ZIP", f"這個 ZIP 打不開：{exc}", 422) from exc


def _text(path):
    data = path.read_bytes()
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "latin-1", "replace")


def matching(folder, missing):
    """The .inf files in `folder` for 64-bit Windows that name a connected adapter."""
    ids = {row["id"] for row in missing}
    hits = []
    for path in sorted(Path(folder).rglob("*")):
        if path.suffix.lower() != ".inf":
            continue
        text = _text(path).upper()
        if "NTAMD64" in text and any(i in text for i in ids):
            hits.append(path)
    # Makers pack one copy per Windows version or processor; the newest is enough.
    newest = {}
    for path in hits:
        match = re.search(r"DRIVERVER\s*=\s*(\d+)/(\d+)/(\d+)", _text(path).upper())
        date = (int(match[3]), int(match[1]), int(match[2])) if match else (0, 0, 0)
        if path.name.lower() not in newest or date > newest[path.name.lower()][0]:
            newest[path.name.lower()] = (date, path)
    return [path for _, path in newest.values()]


def signed(inf):
    """True when the catalogue this .inf names carries a signature Windows trusts."""
    names = re.findall(r"(?im)^\s*CatalogFile[.\w]*\s*=\s*([^\s;]+)", _text(inf))
    here = {p.name.lower(): p for p in inf.parent.iterdir()}
    files = [here[n.strip('"').lower()] for n in names if n.strip('"').lower() in here]
    if not files:
        return False
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-AuthenticodeSignature -LiteralPath $env:KVM_SCOPE_CAT).Status"],
        env={**os.environ, "KVM_SCOPE_CAT": str(files[0])}, capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout.strip() == "Valid"


def run_pnputil(inf):
    """Run pnputil as administrator (Windows asks on the screen). Returns its exit code."""
    class Info(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("fMask", ctypes.c_ulong), ("hwnd", ctypes.c_void_p),
                    ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p),
                    ("lpParameters", ctypes.c_wchar_p), ("lpDirectory", ctypes.c_wchar_p),
                    ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
                    ("dwHotKey", ctypes.c_ulong), ("hIcon", ctypes.c_void_p), ("hProcess", ctypes.c_void_p)]
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "pnputil.exe"
    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x40 | 0x400, lpVerb="runas", lpFile=str(tool),
                lpParameters=f'/add-driver "{inf}" /install', nShow=0)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.get_last_error() == 1223:
            raise ToolError("DRIVER_CANCELLED", "你取消了系統管理員確認，驅動沒有安裝。", 409)
        raise ToolError("DRIVER_FAILED", f"無法啟動安裝（錯誤 {ctypes.get_last_error()}）。", 502)
    process = ctypes.c_void_p(info.hProcess)
    try:
        if kernel.WaitForSingleObject(process, 180_000):
            raise ToolError("DRIVER_FAILED", "安裝超過 3 分鐘沒有完成，請看裝置管理員。", 504)
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(process, ctypes.byref(code))
        return code.value
    finally:
        kernel.CloseHandle(process)


class DriverSetup:
    def __init__(self, root, scan=scan, run=run_pnputil, signed=signed):
        self._home = Path(root) / "driver-temp"
        self._scan, self._run, self._signed = scan, run, signed
        self._lock = threading.Lock()

    def status(self):
        return self._scan()

    def install(self, stream, size):
        """Install from a maker's ZIP. Waits for the operator's answer to Windows."""
        if not 0 < size <= MAX_ZIP:
            raise ToolError("DRIVER_BAD_ZIP", "驅動 ZIP 上限為 64 MB。", 413)
        if not self._lock.acquire(blocking=False):
            raise ToolError("DRIVER_BUSY", "另一個驅動安裝還沒結束。", 409)
        folder = self._home / uuid.uuid4().hex[:8]
        try:
            data = stream.read(size)
            if len(data) != size:
                raise ToolError("DRIVER_BAD_ZIP", "檔案沒有傳完，請再試一次。", 400)
            missing = self._scan()["missing"]
            if not missing:
                raise ToolError("DRIVER_NOT_NEEDED", "目前沒有缺驅動的 USB 轉串口裝置。", 409)
            folder.mkdir(parents=True)
            (folder / "driver.zip").write_bytes(data)
            _unpack(folder / "driver.zip", folder / "files")
            infs = matching(folder / "files", missing)
            if not infs:
                raise ToolError("DRIVER_NO_MATCH", "這個 ZIP 裡沒有 " + "、".join(
                    sorted({m["chip"] for m in missing})) + " 的 64 位元驅動。如果下載的是安裝程式（.exe），"
                    "請直接執行它。", 422)
            for inf in infs:
                if not self._signed(inf):
                    raise ToolError("DRIVER_NOT_SIGNED", f"{inf.name} 沒有有效的簽章，不能安裝。", 422)
            restart = False
            for inf in infs:
                code = self._run(inf)
                if code not in (0, 259, 3010):            # 259: already there
                    raise ToolError("DRIVER_FAILED", f"Windows 沒有裝上 {inf.name}（代碼 {code}）。", 502)
                restart = restart or code == 3010
            return {**self._scan(), "restart": restart}
        finally:
            shutil.rmtree(self._home, ignore_errors=True)
            self._lock.release()
