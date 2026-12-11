"""M2 probe: enumerate UVC capture devices and grab one MJPEG snapshot.

Media Foundation through ctypes only (stdlib, zero install, offline). This is
the seed for core/video.py (M2-1): MJPEG passthrough means ReadSample hands
back whole JPEG frames -- no CPU-side decoding.

Usage (from the tool folder):
    python tools/video_probe.py --list                 # devices + media types
    python tools/video_probe.py                        # snapshot first device
    python tools/video_probe.py --width 1920 --height 1080 --out shot.jpg
"""

from __future__ import annotations

import argparse
import ctypes
import struct
import sys
from ctypes import (CFUNCTYPE, POINTER, byref, c_bool, c_long,
                    c_ubyte, c_ulong, c_uint64, c_void_p, c_wchar_p, cast)

# ---- COM / Media Foundation plumbing ----------------------------------------

Ole32 = ctypes.WinDLL("ole32")
Kernel32 = ctypes.WinDLL("kernel32")


def _resolve(dll_names, func_name):
    last = None
    for name in dll_names:
        try:
            dll = ctypes.WinDLL(name)
            return getattr(dll, func_name)
        except (OSError, AttributeError) as exc:  # missing DLL or export
            last = exc
    raise SystemExit(f"找不到 {func_name}（試過 {dll_names}）：{last}")


MFStartup = _resolve(["mfplat"], "MFStartup")
MFShutdown = _resolve(["mfplat"], "MFShutdown")
MFCreateAttributes = _resolve(["mfplat"], "MFCreateAttributes")
MFEnumDeviceSources = _resolve(["mf", "mfplat"], "MFEnumDeviceSources")
MFCreateSourceReaderFromMediaSource = _resolve(["mfreadwrite"], "MFCreateSourceReaderFromMediaSource")
MFStartup.argtypes = [c_ulong, c_ulong]
MFCreateAttributes.argtypes = [POINTER(c_void_p), c_ulong]
MFEnumDeviceSources.argtypes = [c_void_p, POINTER(POINTER(c_void_p)), POINTER(c_ulong)]
MFCreateSourceReaderFromMediaSource.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]

MF_VERSION = 0x00010070  # MF_SDK_VERSION<<16 | MF_API_VERSION (mfapi.h)
COINIT_MULTITHREADED = 0x0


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
ATTR_SOURCE_TYPE = GUID.from_hex("C60AC5FE-252A-478F-A0EF-BC8FA5F7CAD3")
ATTR_VIDCAP = GUID.from_hex("8AC3587A-4AE7-42D8-99E0-0A6013EEF90F")
ATTR_FRIENDLY_NAME = GUID.from_hex("60D0E559-52F8-4FA2-BBCE-ACDB34A8EC01")
ATTR_SYMBOLIC_LINK = GUID.from_hex("58F0AAD8-22BF-4F8A-BB3D-D2C4978C6E2F")
MT_MAJOR_TYPE = GUID.from_hex("48EBA18E-F8C9-4687-BF11-0A74C9F96A8F")
MT_SUBTYPE = GUID.from_hex("F7E34C9A-42E8-4714-B74B-CB29D72C35E5")
MT_FRAME_SIZE = GUID.from_hex("1652C33D-D6B2-4012-B834-72030849A37D")
MT_FRAME_RATE = GUID.from_hex("C459A2E8-3D2C-4E44-B132-FEE5156C7BB0")
IID_IMF_MEDIA_SOURCE = GUID.from_hex("279A808D-AEC7-40C8-9C6B-A6B492C78A66")


def call(this, index, argtypes=(), restype=c_long):
    """Call vtable method `index` on a raw COM interface pointer (int)."""
    vtable = ctypes.c_void_p.from_address(this).value
    fn = cast(ctypes.c_void_p.from_address(vtable + 8 * index),
              CFUNCTYPE(restype, c_void_p, *argtypes))
    fn.this = this
    return fn


def release(obj):
    if obj:
        call(obj, 2, restype=c_long)(obj)  # IUnknown: AddRef=1, Release=2


def hresult_name(hr):
    return f"0x{hr & 0xFFFFFFFF:08X}"


class HresultError(Exception):
    pass


def check(hr, what):
    if hr < 0:
        raise HresultError(f"{what} 失敗：HRESULT {hresult_name(hr)}")
    return hr


# ---- attribute / media-type helpers ----------------------------------------
# IMFAttributes vtable slots per mfobjects.h (SDK 10.0.22621):
#   GetUINT32=7 GetUINT64=8 GetDouble=9 GetGUID=10 GetAllocatedString=13
#   SetGUID=24   (CompareItem split adds one slot vs. older docs' memory)

def attr_set_guid(attr, key, value):
    check(call(attr, 24, [c_void_p, c_void_p])(attr, byref(key), byref(value)),
          "SetGUID")


def attr_get_string(attr, key):
    text, size = c_wchar_p(), c_ulong()
    hr = call(attr, 13, [c_void_p, POINTER(c_wchar_p), POINTER(c_ulong)])(
        attr, byref(key), byref(text), byref(size))  # GetAllocatedString
    if hr < 0:
        return ""
    try:
        value = text.value or ""  # decode before the CoTaskMem buffer is freed
    finally:
        Ole32.CoTaskMemFree.argtypes = [c_void_p]
        Ole32.CoTaskMemFree(text)
    return value


def mt_get_guid(mt, key):
    g = GUID()
    check(call(mt, 10, [c_void_p, c_void_p])(mt, byref(key), byref(g)), "GetGUID")
    return g


def mt_get_u64(mt, key, default=0):
    v = c_uint64(default)
    call(mt, 8, [c_void_p, POINTER(c_uint64)])(mt, byref(key), byref(v))
    return v.value


# ---- enumeration -------------------------------------------------------------

def create_attributes():
    attr = c_void_p()
    check(MFCreateAttributes(byref(attr), 1), "MFCreateAttributes")
    return attr.value if isinstance(attr, c_void_p) else attr


def list_devices():
    attr = c_void_p()
    check(MFCreateAttributes(byref(attr), 1), "MFCreateAttributes")
    attr_set_guid(attr.value, ATTR_SOURCE_TYPE, ATTR_VIDCAP)
    array, count = POINTER(c_void_p)(), c_ulong()
    check(MFEnumDeviceSources(attr.value, byref(array), byref(count)),
          "MFEnumDeviceSources")
    devices = []
    for i in range(count.value):
        act = array[i]
        name = attr_get_string(act, ATTR_FRIENDLY_NAME)
        link = attr_get_string(act, ATTR_SYMBOLIC_LINK)
        devices.append({"activate": act, "name": name, "link": link})
    return devices


def device_media_types(activate_ptr):
    # IMFActivate inherits all 30 IMFAttributes methods: ActivateObject is slot 33.
    src = c_void_p()
    check(call(activate_ptr, 33, [c_void_p, POINTER(c_void_p)])(
        activate_ptr, byref(IID_IMF_MEDIA_SOURCE), byref(src)),
        "ActivateObject(IMFMediaSource)")
    reader = c_void_p()
    check(MFCreateSourceReaderFromMediaSource(src.value, None, byref(reader)),
          "MFCreateSourceReaderFromMediaSource")
    types = []
    index = 0
    while True:
        mt = c_void_p()
        # IMFSourceReader slots: GetNativeMediaType=5
        hr = call(reader.value, 5, [c_ulong, c_ulong, POINTER(c_void_p)])(
            reader.value, 0, index, byref(mt))
        if hr < 0:
            break
        fourcc = subtype_text(mt_get_guid(mt.value, MT_SUBTYPE))
        size = mt_get_u64(mt.value, MT_FRAME_SIZE)
        rate = mt_get_u64(mt.value, MT_FRAME_RATE)
        types.append({"index": index, "fourcc": fourcc,
                      "width": size >> 32, "height": size & 0xFFFFFFFF,
                      "fps": (rate >> 32) / (rate & 0xFFFFFFFF or 1)})
        release(mt.value)
        index += 1
    return src.value, reader.value, types


# ---- snapshot ----------------------------------------------------------------

def grab_snapshot(reader, type_index, samples_to_skip=3):
    # IMFSourceReader slots per mfreadwrite.h: GetNativeMediaType=5,
    # SetCurrentMediaType=7, ReadSample=9.
    mt = c_void_p()
    check(call(reader, 5, [c_ulong, c_ulong, POINTER(c_void_p)])(
        reader, 0, type_index, byref(mt)), "GetNativeMediaType")
    check(call(reader, 7, [c_ulong, POINTER(c_ulong), c_void_p])(
        reader, 0, None, mt.value), "SetCurrentMediaType")
    release(mt.value)
    last = None
    for attempt in range(samples_to_skip + 1):
        sample = c_void_p()
        actual, flags, ts = c_ulong(), c_ulong(), ctypes.c_longlong()
        check(call(reader, 9, [c_ulong, c_ulong, POINTER(c_ulong), POINTER(c_ulong),
                               POINTER(ctypes.c_longlong), POINTER(c_void_p)])(
            reader, 0, 0, byref(actual), byref(flags), byref(ts), byref(sample)),
            f"ReadSample#{attempt}")
        data = b""
        if sample.value:
            # IMFSample inherits IMFAttributes (30 slots): GetBufferCount=39,
            # GetBufferByIndex=40, ConvertToContiguousBuffer=41.
            buf = c_void_p()
            check(call(sample.value, 41, [POINTER(c_void_p)])(
                sample.value, byref(buf)), "ConvertToContiguousBuffer")
            length = c_ulong()
            check(call(buf.value, 5, [POINTER(c_ulong)])(buf.value, byref(length)),
                  "GetCurrentLength")  # IMFMediaBuffer slot 5
            ptr = c_void_p()
            # Lock(BYTE**, DWORD* pcbMaxLength optional, DWORD* pcbCurrentLength optional)
            check(call(buf.value, 3, [POINTER(c_void_p), POINTER(c_ulong), POINTER(c_ulong)])(
                buf.value, byref(ptr), None, None), "Lock")  # slot 3
            data = ctypes.string_at(ptr.value, length.value)
            call(buf.value, 4, restype=c_long)(buf.value)  # Unlock slot 4
            release(buf.value)
            release(sample.value)
        last = data
        print(f"  sample {attempt}: {len(data)} bytes"
              + (f" magic={data[:2].hex()}" if data else ""))
    return last


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", action="store_true", help="只列裝置與格式")
    ap.add_argument("--device", type=int, default=0, help="裝置索引（預設 0）")
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--prefer", default="MJPG", help="首選 fourcc（預設 MJPG 直通）")
    ap.add_argument("--out", default="video_snap.jpg")
    args = ap.parse_args(argv)

    check(Ole32.CoInitializeEx(None, COINIT_MULTITHREADED), "CoInitializeEx")
    check(MFStartup(MF_VERSION, 0), "MFStartup")
    rc = 0
    try:
        devices = list_devices()
        if not devices:
            print("找不到任何 UVC 擷取裝置。")
            return 2
        for i, dev in enumerate(devices):
            print(f"[{i}] {dev['name']}\n    link={dev['link']}")
        src, reader, types = device_media_types(devices[args.device]["activate"])
        print(f"\n--- {devices[args.device]['name']} 串流 0 原生格式 ---")
        for t in types:
            print(f"  #{t['index']:2d} {t['fourcc']:8s} {t['width']}x{t['height']:4d}"
                  f" @ {t['fps']:.2f} fps")
        if args.list:
            return 0
        if not types:
            print("裝置沒有回傳任何媒體格式（HDMI 未接訊號源？）。")
            return 2

        def rank(t):
            exact = (t["width"], t["height"]) == (args.width or t["width"], args.height or t["height"])
            return (t["fourcc"] == args.prefer, exact if (args.width and args.height) else True,
                    min(t["width"] * t["height"], 1920 * 1080))
        best = max(types, key=rank)
        print(f"\n選用 #{best['index']} {best['fourcc']} {best['width']}x{best['height']}"
              f" @ {best['fps']} fps，取樣中…")
        data = grab_snapshot(reader, best["index"])
        if not data:
            print("沒收到任何影格（HDMI 可能無訊號）。")
            return 3
        with open(args.out, "wb") as fh:
            fh.write(data)
        ok_jpg = best["fourcc"] == "MJPG" and data[:2] == b"\xff\xd8"
        print(f"\n已存 {args.out}（{len(data)} bytes）"
              + ("，JPEG magic 正確" if ok_jpg else "，注意：非 MJPEG 或 magic 異常"))
        return 0
    except HresultError as exc:
        print(f"錯誤：{exc}")
        rc = 1
    finally:
        MFShutdown()
        Ole32.CoUninitialize()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
