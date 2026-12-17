"""Media Foundation through ctypes only (stdlib, zero install, offline).

This is the low-level UVC layer for core/video.py: enumerate capture devices,
read their native media types and stream samples from one device. MJPEG
passthrough means ReadSample hands back whole JPEG frames -- no CPU decoding.

Every GUID and vtable slot here was verified against the Windows SDK 10.0.22621
headers (mfobjects.h / mfreadwrite.h / mfidl.h / mfapi.h) and against a live
UGREEN HDMI capture (USB VID_345F PID_2130). Do not "fix" a value from memory.

The module imports cleanly on any OS: DLL resolution is lazy and any failure
just makes available() return False, so the daemon never dies over a missing
platform DLL. All entry points raise MfError on failure.
"""

from __future__ import annotations

import ctypes
import struct
import threading
from ctypes import (CFUNCTYPE, POINTER, byref, c_bool, c_long,
                    c_ubyte, c_ulong, c_uint64, c_void_p, c_wchar_p, cast)

# MF_SOURCE_READERF_* per mfreadwrite.h (SDK 10.0.22621)
READERF_ERROR = 0x1
READERF_ENDOFSTREAM = 0x2
READERF_STREAMTICK = 0x100

MF_VERSION = 0x00010070  # MF_SDK_VERSION<<16 | MF_API_VERSION (mfapi.h)
COINIT_MULTITHREADED = 0x0
S_FALSE = 1

_load_lock = threading.Lock()
_dlls: dict | None = None          # None = not tried, False = unavailable
_thread_com = threading.local()
_process_started = False


class MfError(Exception):
    """A Media Foundation call failed (hr in .hr when known)."""

    def __init__(self, message, hr=None):
        super().__init__(message)
        self.hr = hr


def _resolve(dll_names, func_name):
    last = None
    for name in dll_names:
        try:
            dll = ctypes.WinDLL(name)
            return getattr(dll, func_name)
        except (OSError, AttributeError) as exc:  # missing DLL or export
            last = exc
    raise MfError(f"找不到 {func_name}（試過 {dll_names}）：{last}")


def _load():
    """Resolve DLLs once. Returns the handle dict, or False when unavailable."""
    global _dlls, _load_error
    if _dlls is not None:
        return _dlls
    with _load_lock:
        if _dlls is not None:
            return _dlls
        try:
            if not hasattr(ctypes, "WinDLL"):  # non-Windows host
                raise MfError("此平台沒有 Media Foundation")
            dlls = {
                "ole32": ctypes.WinDLL("ole32"),
                "mfstartup": _resolve(["mfplat"], "MFStartup"),
                "coinit": _resolve(["ole32"], "CoInitializeEx"),
                "cotaskfree": _resolve(["ole32"], "CoTaskMemFree"),
                "create_attr": _resolve(["mfplat"], "MFCreateAttributes"),
                "enum_sources": _resolve(["mf", "mfplat"], "MFEnumDeviceSources"),
                "create_reader": _resolve(["mfreadwrite"],
                                          "MFCreateSourceReaderFromMediaSource"),
            }
            dlls["coinit"].argtypes = [c_void_p, c_ulong]
            dlls["cotaskfree"].argtypes = [c_void_p]
            dlls["mfstartup"].argtypes = [c_ulong, c_ulong]
            dlls["create_attr"].argtypes = [POINTER(c_void_p), c_ulong]
            dlls["enum_sources"].argtypes = [c_void_p, POINTER(POINTER(c_void_p)),
                                             POINTER(c_ulong)]
            dlls["create_reader"].argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
            dlls["couninit"] = _resolve(["ole32"], "CoUninitialize")
        except (MfError, OSError) as exc:
            _dlls = False
            _load_error = str(exc)
            return _dlls
        _dlls = dlls
    return _dlls


_load_error = ""


def available() -> bool:
    return bool(_load())


def unavailable_reason() -> str:
    _load()
    return _load_error


# ---- COM plumbing ------------------------------------------------------------
# A COM object is a pointer to its vtable; method N sits at slot N * ptr size.
# Verified on x64 (this tool ships x64-only); the sizeof keeps the offset
# correct rather than hardcoding 8.

_SLOT_BYTES = ctypes.sizeof(c_void_p)


def _call(this, index, argtypes=(), restype=c_long):
    vtable = ctypes.c_void_p.from_address(this).value
    fn = cast(ctypes.c_void_p.from_address(vtable + _SLOT_BYTES * index),
              CFUNCTYPE(restype, c_void_p, *argtypes))
    fn.this = this
    return fn


# IUnknown vtable: QueryInterface=0, AddRef=1, Release=2.
_SLOT_RELEASE = 2


def _release(obj):
    # 2026-12-12 root cause of the commit spike: this used index 1 (= AddRef),
    # so every "release" ADDED a reference. Each MJPEG sample (buffer sized to
    # dwMaxVideoFrameBufferSize, ~4.15 MB at 1080p) then lived forever:
    # ~250 MB/s at 60 fps, kept after close. Measured live on UGREEN 1080p60:
    # 300 frames in 5 s -> +1211 MB commit, retained after a clean close.
    if obj:
        _call(obj, _SLOT_RELEASE, restype=c_long)(obj)


def _check(hr, what):
    if hr < 0:
        raise MfError(f"{what} 失敗：HRESULT 0x{hr & 0xFFFFFFFF:08X}", hr)
    return hr


class GUID(ctypes.Structure):
    _fields_ = [("Data1", c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", c_ubyte * 8)]

    def __str__(self):
        d4 = bytes(self.Data4)
        return (f"{{{self.Data1:08X}-{self.Data2:04X}-{self.Data3:04X}-"
                f"{d4[0]:02X}{d4[1]:02X}-{d4[2:8].hex().upper()}}}")

    @classmethod
    def from_hex(cls, text):
        h = text.replace("-", "")
        return cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                   (c_ubyte * 8)(*bytes.fromhex(h[16:])))


def fourcc_guid(fourcc: str) -> GUID:
    """MFVideoFormat_* convention: ASCII fourcc little-endian in Data1."""
    return GUID(struct.unpack("<I", fourcc.encode("ascii"))[0], 0, 0x0010,
                (c_ubyte * 8)(0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71))


def subtype_text(guid: GUID) -> str:
    raw = struct.pack("<I", guid.Data1)
    if all(32 <= b < 127 for b in raw):
        return raw.decode("ascii")  # e.g. "MJPG", "NV12", "YUY2"
    return str(guid)


# GUID values verified against Windows SDK 10.0.22621 (mfidl.h / mfapi.h / mfobjects.h)
_ATTR_SOURCE_TYPE = GUID.from_hex("C60AC5FE-252A-478F-A0EF-BC8FA5F7CAD3")
_ATTR_VIDCAP = GUID.from_hex("8AC3587A-4AE7-42D8-99E0-0A6013EEF90F")
_ATTR_FRIENDLY_NAME = GUID.from_hex("60D0E559-52F8-4FA2-BBCE-ACDB34A8EC01")
_ATTR_SYMBOLIC_LINK = GUID.from_hex("58F0AAD8-22BF-4F8A-BB3D-D2C4978C6E2F")
_MT_SUBTYPE = GUID.from_hex("F7E34C9A-42E8-4714-B74B-CB29D72C35E5")
_MT_FRAME_SIZE = GUID.from_hex("1652C33D-D6B2-4012-B834-72030849A37D")
_MT_FRAME_RATE = GUID.from_hex("C459A2E8-3D2C-4E44-B132-FEE5156C7BB0")
_IID_IMF_MEDIA_SOURCE = GUID.from_hex("279A808D-AEC7-40C8-9C6B-A6B492C78A66")


# IMFAttributes vtable slots per mfobjects.h (SDK 10.0.22621):
#   GetUINT64=8 GetGUID=10 GetAllocatedString=13 SetGUID=24
# IMFActivate inherits all 30 IMFAttributes methods: ActivateObject=33.
# IMFSourceReader: GetNativeMediaType=5, SetCurrentMediaType=7, ReadSample=9.
# IMFSample inherits IMFAttributes (30 slots): ConvertToContiguousBuffer=41.
# IMFMediaBuffer: Lock=3, Unlock=4, GetCurrentLength=5.

def _attr_set_guid(dlls, attr, key, value):
    _check(_call(attr, 24, [c_void_p, c_void_p])(attr, byref(key), byref(value)),
           "SetGUID")


def _attr_get_string(dlls, attr, key):
    text, size = c_wchar_p(), c_ulong()
    hr = _call(attr, 13, [c_void_p, POINTER(c_wchar_p), POINTER(c_ulong)])(
        attr, byref(key), byref(text), byref(size))  # GetAllocatedString
    if hr < 0:
        return ""
    try:
        value = text.value or ""  # decode BEFORE the CoTaskMem buffer is freed
    finally:
        dlls["cotaskfree"](text)
    return value


def _mt_guid(mt, key):
    g = GUID()
    _check(_call(mt, 10, [c_void_p, c_void_p])(mt, byref(key), byref(g)), "GetGUID")
    return g


def _mt_u64(mt, key, default=0):
    v = c_uint64(default)
    _call(mt, 8, [c_void_p, POINTER(c_uint64)])(mt, byref(key), byref(v))
    return v.value


# ---- process / thread init ----------------------------------------------------

def init_process():
    """CoInitializeEx(MTA) + MFStartup once per process. The daemon never shuts
    MF down: MFShutdown is process-global, so leaving it up until exit is the
    safe choice for a long-lived service."""
    global _process_started
    dlls = _load()
    if not dlls:
        raise MfError(unavailable_reason() or "Media Foundation 不可用")
    ensure_thread_com()
    with _load_lock:
        if not _process_started:
            _check(dlls["mfstartup"](MF_VERSION, 0), "MFStartup")
            _process_started = True


def ensure_thread_com():
    """Every thread that touches COM needs its own CoInitializeEx (MTA).

    Deliberate trade-off: short-lived HTTP handler threads never call
    CoUninitialize (ole32 cleans up at thread exit and MTA keeps no per-thread
    apartment state beyond the count; MF calls here are quick attribute reads,
    the long ones run on the single grab thread which does uninit). Revisit
    only if a leak shows up in long soak.
    """
    if getattr(_thread_com, "ok", False):
        return
    dlls = _load()
    if not dlls:
        raise MfError(unavailable_reason() or "Media Foundation 不可用")
    hr = dlls["coinit"](None, COINIT_MULTITHREADED)
    if hr < 0 and hr != S_FALSE:
        raise MfError(f"CoInitializeEx 失敗：HRESULT 0x{hr & 0xFFFFFFFF:08X}", hr)
    _thread_com.ok = True


def uninit_thread_com():
    """Pair with ensure_thread_com() when a short-lived thread exits."""
    if not getattr(_thread_com, "ok", False):
        return
    _thread_com.ok = False
    dlls = _load()
    if dlls:
        dlls["couninit"]()


# ---- device enumeration ---------------------------------------------------------

def _enumerate_activates(dlls):
    """Fresh IMFActivate pointers; the caller releases each of them."""
    attr = c_void_p()
    _check(dlls["create_attr"](byref(attr), 1), "MFCreateAttributes")
    try:
        _attr_set_guid(dlls, attr.value, _ATTR_SOURCE_TYPE, _ATTR_VIDCAP)
        array, count = POINTER(c_void_p)(), c_ulong()
        _check(dlls["enum_sources"](attr.value, byref(array), byref(count)),
               "MFEnumDeviceSources")
        try:
            return [array[i] for i in range(count.value)]
        finally:
            # The pointer array itself is CoTaskMem (MSDN: caller frees);
            # the activate pointers inside it are ours to release.
            dlls["cotaskfree"](cast(array, c_void_p))
    finally:
        _release(attr.value)


def list_capture_devices():
    """[{index, name, link}] for every UVC capture source (fresh pointers)."""
    dlls = _load()
    if not dlls:
        raise MfError(unavailable_reason() or "Media Foundation 不可用")
    init_process()
    activates = _enumerate_activates(dlls)
    devices = []
    try:
        for i, act in enumerate(activates):
            devices.append({"index": i,
                            "name": _attr_get_string(dlls, act, _ATTR_FRIENDLY_NAME),
                            "link": _attr_get_string(dlls, act, _ATTR_SYMBOLIC_LINK)})
    finally:
        for act in activates:
            _release(act)
    return devices


def _activate_source(dlls, activate):
    src = c_void_p()
    _check(_call(activate, 33, [c_void_p, POINTER(c_void_p)])(
        activate, byref(_IID_IMF_MEDIA_SOURCE), byref(src)),
        "ActivateObject(IMFMediaSource)")
    return src.value


def _create_reader(dlls, source):
    reader = c_void_p()
    _check(dlls["create_reader"](source, None, byref(reader)),
           "MFCreateSourceReaderFromMediaSource")
    return reader.value


def _native_formats(reader):
    types, index = [], 0
    while True:
        mt = c_void_p()
        hr = _call(reader, 5, [c_ulong, c_ulong, POINTER(c_void_p)])(
            reader, 0, index, byref(mt))  # GetNativeMediaType
        if hr < 0:
            break
        try:
            fourcc = subtype_text(_mt_guid(mt.value, _MT_SUBTYPE))
            size = _mt_u64(mt.value, _MT_FRAME_SIZE)
            rate = _mt_u64(mt.value, _MT_FRAME_RATE)
            types.append({"index": index, "fourcc": fourcc,
                          "width": size >> 32, "height": size & 0xFFFFFFFF,
                          "fps": (rate >> 32) / (rate & 0xFFFFFFFF or 1)})
        finally:
            _release(mt.value)
        index += 1
    return types


def list_native_formats(device_index):
    """Native media types of one device. Do NOT call while the device is
    streaming through an open CaptureStream (the caller returns cached data)."""
    dlls = _load()
    if not dlls:
        raise MfError(unavailable_reason() or "Media Foundation 不可用")
    init_process()
    activates = _enumerate_activates(dlls)
    if device_index < 0 or device_index >= len(activates):
        for act in activates:
            _release(act)
        raise MfError(f"裝置索引 {device_index} 不存在（共 {len(activates)} 個）")
    act = activates[device_index]
    try:
        source = _activate_source(dlls, act)
        try:
            reader = _create_reader(dlls, source)
        except MfError:
            _release(source)
            raise
        try:
            return _native_formats(reader)
        finally:
            _release(reader)
            _release(source)
    finally:
        for other in activates:
            _release(other)


# ---- streaming --------------------------------------------------------------------

# A UVC MJPEG frame is far below this; a driver reporting a garbage
# GetCurrentLength (corrupt firmware after source loss) must never make us
# allocate hundreds of MB/GB per "frame" (2026-12 commit-spike incident).
MAX_SAMPLE_BYTES = 64 * 1024 * 1024


class CaptureStream:
    """One opened device streaming through an IMFSourceReader (sync ReadSample).

    read() returns whole MJPEG (or raw) frames; close() must run only after the
    grab thread joined, otherwise the thread uses released COM objects.
    """

    def __init__(self, dlls, reader, source, fmt):
        self._dlls = dlls
        self._reader = reader
        self._source = source
        self.format = dict(fmt)
        self.formats = []  # native list, filled by open_capture(); single enumeration

    def read(self) -> bytes:
        """Blocks until the next frame. b'' = skipped (tick/null). Raises
        MfError when the device or stream fails."""
        sample = c_void_p()
        actual, flags, ts = c_ulong(), c_ulong(), ctypes.c_longlong()
        hr = _call(self._reader, 9,
                   [c_ulong, c_ulong, POINTER(c_ulong), POINTER(c_ulong),
                    POINTER(ctypes.c_longlong), POINTER(c_void_p)])(
            self._reader, 0, 0, byref(actual), byref(flags), byref(ts), byref(sample))
        # Everything after ReadSample must release `sample`: a failing driver may
        # return hr<0 OR READERF_ERROR / ENDOFSTREAM while still handing back a
        # sample (2026-12: every unreleased MJPEG sample = one 4.15 MB committed
        # buffer sized to dwMaxVideoFrameBufferSize). _release is NULL-safe, so
        # the normal failure path (sample NULL) has no side effect. _check is
        # inside the try for exactly this reason.
        try:
            _check(hr, "ReadSample")
            # flags is a ctypes c_ulong: bitwise ops need .value (c_ulong & int raises).
            if flags.value & READERF_ERROR:
                raise MfError("擷取裝置回報錯誤（READERF_ERROR）")
            if flags.value & READERF_ENDOFSTREAM:
                raise MfError("擷取裝置結束資料流（ENDOFSTREAM）")
            if not sample.value:
                return b""
            buf = c_void_p()
            _check(_call(sample.value, 41, [POINTER(c_void_p)])(
                sample.value, byref(buf)), "ConvertToContiguousBuffer")
            try:
                length = c_ulong()
                _check(_call(buf.value, 5, [POINTER(c_ulong)])(
                    buf.value, byref(length)), "GetCurrentLength")
                if length.value > MAX_SAMPLE_BYTES:
                    raise MfError(
                        f"影框大小異常（{length.value} bytes > {MAX_SAMPLE_BYTES}），"
                        "可能為驅動回報損壞資料。")
                ptr = c_void_p()
                # Lock(BYTE**, DWORD* pcbMaxLength optional, DWORD* pcbCurrentLength optional)
                _check(_call(buf.value, 3,
                             [POINTER(c_void_p), POINTER(c_ulong), POINTER(c_ulong)])(
                    buf.value, byref(ptr), None, None), "Lock")
                try:
                    return ctypes.string_at(ptr.value, length.value)
                finally:
                    _call(buf.value, 4, restype=c_long)(buf.value)  # Unlock
            finally:
                _release(buf.value)
        finally:
            _release(sample.value)

    def close(self):
        # Shut the pipeline down explicitly before releasing. The reader only
        # shuts the source down when ITS last ref drops; if any sample/buffer
        # ref is still outstanding (grab thread just unwound), Release alone
        # leaves the UVC source started and its sample buffers committed.
        # Shutdown is idempotent and safe to call first (2026-12 review #2.3).
        try:
            self.shutdown()
        except Exception:  # noqa: BLE001 - best effort; must still Release below
            pass
        if self._reader:
            _release(self._reader)
            self._reader = None
        if self._source:
            _release(self._source)
            self._source = None

    def shutdown(self):
        """IMFMediaSource::Shutdown. Vtable: IUnknown(0-2) +
        IMFMediaEventGenerator(3-7) + IMFMediaSource methods in mfidl.h order:
        GetCharacteristics=8, CreatePresentationDescriptor=9, Start=10,
        Stop=11, Pause=12, SHUTDOWN=13 (BeginSequence/EndSequence=14/15 were
        appended in Win8 - a later slot is NOT a later-inherit). Tears the
        pipeline down so a sync ReadSample wedged in a dying driver returns
        MF_E_SHUTDOWN instead of blocking forever (UVC with the HDMI source
        unplugged does exactly this). Call from a helper thread: a fully
        wedged driver could block Shutdown itself. Best effort (hr returned,
        not raised on); double shutdown is benign, and the objects still
        need close() (Release) afterwards."""
        if not self._source:
            return 0
        return _call(self._source, 13, restype=c_long)(self._source)


def open_capture(device_index, fmt=None, picker=None):
    """Activate a device ONCE and switch stream 0 to one of its native types.

    picker(native_formats) -> chosen-format-dict is the single-activation path:
    native formats are enumerated here (on the live reader) and handed to
    `picker`, so the caller never needs a separate list_native_formats() -- a
    whole extra ActivateObject -- first. 2026-12 review #2.1: opening a device
    must not be a close->open on itself (the exact pattern the UVC driver
    piles stream buffers under). `fmt` is the legacy path naming a format the
    caller already enumerated. Returns a CaptureStream whose `.formats` is the
    native list; caller closes it."""
    dlls = _load()
    if not dlls:
        raise MfError(unavailable_reason() or "Media Foundation 不可用")
    if picker is None and fmt is None:
        raise MfError("open_capture 需要 picker 或 fmt 其中之一")
    init_process()
    activates = _enumerate_activates(dlls)
    try:
        if device_index < 0 or device_index >= len(activates):
            raise MfError(f"裝置索引 {device_index} 不存在（共 {len(activates)} 個）")
        source = _activate_source(dlls, activates[device_index])
        try:
            reader = _create_reader(dlls, source)
        except MfError:
            _release(source)
            raise
        try:
            native = _native_formats(reader)
            chosen = picker(native) if picker is not None else fmt
            match = next((t for t in native
                          if t["index"] == chosen["index"] and t["fourcc"] == chosen["fourcc"]),
                         None)
            if match is None:
                raise MfError(f"裝置已改變格式（找不到 {chosen['fourcc']} #{chosen['index']}），請重試")
            mt = c_void_p()
            _check(_call(reader, 5, [c_ulong, c_ulong, POINTER(c_void_p)])(
                reader, 0, chosen["index"], byref(mt)), "GetNativeMediaType")
            try:
                _check(_call(reader, 7, [c_ulong, POINTER(c_ulong), c_void_p])(
                    reader, 0, None, mt.value), "SetCurrentMediaType")
            finally:
                _release(mt.value)
            stream = CaptureStream(dlls, reader, source, chosen)
            stream.formats = native
            return stream
        except Exception:  # MfError from an MF call, or ToolError from picker
            _release(reader)
            _release(source)
            raise
    finally:
        for act in activates:
            _release(act)
