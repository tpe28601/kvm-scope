"""JPEG encoding through Windows Imaging Component, ctypes only (V3).

Used by the video worker for the high-quality mode: the capture card sends
uncompressed NV12 (no card-side JPEG), and we encode it ourselves at a much
higher quality than the card's fixed ~75. NV12 is a full-resolution Y plane
followed by an interleaved half-resolution CbCr plane -- exactly the two
planes IWICPlanarBitmapFrameEncode takes for 4:2:0 JPEG, so there is no
colour conversion and no per-pixel Python work.

Every GUID and vtable slot below was checked against wincodec.idl (mingw-w64
and Wine) and windows-rs (IWICPlanarBitmapFrameEncode, WICBitmapPlane).
Imports cleanly on any OS; JpegEncoder raises WicError where WIC is missing.
"""

from __future__ import annotations

import ctypes
import struct
import time
from ctypes import POINTER, byref, c_long, c_ubyte, c_uint, c_ulong, c_ushort, c_void_p, c_wchar_p

CLSCTX_INPROC_SERVER = 0x1
WICBitmapEncoderNoCache = 2
STREAM_SEEK_SET = 0
STREAM_SEEK_CUR = 1
VT_UI1 = 17
VT_R4 = 4
SUBSAMPLING_420 = 1
DEFAULT_QUALITY = 92


class WicError(Exception):
    pass


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", c_ushort), ("Data3", c_ushort),
                ("Data4", c_ubyte * 8)]

    @classmethod
    def parse(cls, text):
        h = text.replace("-", "")
        g = cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16))
        for i in range(8):
            g.Data4[i] = int(h[16 + i * 2:18 + i * 2], 16)
        return g


CLSID_WICImagingFactory = GUID.parse("cacaf262-9370-4615-a13b-9f5539da4c0a")
IID_IWICImagingFactory = GUID.parse("ec5ec8a9-c395-4314-9c77-54d7a935ff70")
IID_IWICPlanarBitmapFrameEncode = GUID.parse("f928b7b8-2221-40c1-b72e-7e82f1974d1a")
GUID_ContainerFormatJpeg = GUID.parse("19e4a5aa-5662-4fc5-a0c0-1758028e1057")
GUID_WICPixelFormat24bppBGR = GUID.parse("6fddc324-4e03-4bfe-b185-3d77768dc90c")
GUID_WICPixelFormat8bppGray = GUID.parse("6fddc324-4e03-4bfe-b185-3d77768dc908")
GUID_WICPixelFormat8bppY = GUID.parse("91b4db54-2df9-42f0-b449-2909bb3df88e")
GUID_WICPixelFormat16bppCbCr = GUID.parse("ff95ba6e-11e0-4263-bb45-01721f3460a4")


class PROPBAG2(ctypes.Structure):
    _fields_ = [("dwType", ctypes.c_uint32), ("vt", c_ushort), ("cfType", c_ushort),
                ("dwHint", ctypes.c_uint32), ("pstrName", c_wchar_p), ("clsid", GUID)]


class _VariantUnion(ctypes.Union):
    _fields_ = [("bVal", c_ubyte), ("fltVal", ctypes.c_float),
                ("_pad", c_void_p * 2)]  # largest member (BRECORD): 2 pointers


class VARIANT(ctypes.Structure):
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("u", _VariantUnion)]


class WICBitmapPlane(ctypes.Structure):
    _fields_ = [("Format", GUID), ("pbBuffer", c_void_p), ("cbStride", c_uint),
                ("cbBufferSize", c_uint)]


# vtable slots (IUnknown 0..2)
F_CREATE_ENCODER = 8            # IWICImagingFactory::CreateEncoder
F_DECODER_FROM_STREAM, F_CREATE_CONVERTER, F_CREATE_SCALER = 4, 10, 11
D_GET_FRAME = 13                # IWICBitmapDecoder::GetFrame
SRC_GET_SIZE, SRC_COPY_PIXELS = 3, 7   # IWICBitmapSource
SRC_INITIALIZE = 8              # IWICFormatConverter / IWICBitmapScaler ::Initialize
SCALE_FANT = 3                  # averages every source pixel, so thin text is not skipped
E_INITIALIZE, E_CREATE_NEW_FRAME, E_COMMIT = 3, 10, 11   # IWICBitmapEncoder
FR_INITIALIZE, FR_SET_SIZE, FR_SET_PIXEL_FORMAT, FR_COMMIT = 3, 4, 6, 12  # IWICBitmapFrameEncode
PB_WRITE = 4                    # IPropertyBag2::Write
PL_WRITE_PIXELS = 3             # IWICPlanarBitmapFrameEncode::WritePixels
S_SEEK, S_SET_SIZE = 5, 6       # IStream
U_QUERY, U_RELEASE = 0, 2


def _call(obj, index, argtypes=(), restype=c_long):
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return proto(vtbl[index])


def _release(obj):
    if obj:
        _call(obj, U_RELEASE, restype=c_ulong)(obj)


def _check(hr, what):
    if hr < 0:
        raise WicError(f"{what} 失敗：HRESULT 0x{hr & 0xFFFFFFFF:08X}")


def nv12_layout(length, width, height):
    """(y_offset, y_size, uv_offset, uv_size, stride) for one NV12 buffer.
    Drivers may pad the Y plane to a 16-line multiple (1080 -> 1088 rows);
    the padding rows sit between the planes, so infer them from the length."""
    stride = width
    need = width * height * 3 // 2
    if length < need or width % 2 or height % 2:
        raise WicError(f"NV12 影格大小不符（{length} bytes，{width}x{height} 需要 {need}）")
    rows = (length // stride) * 2 // 3          # padded luma rows
    if rows < height:
        rows = height
    return 0, stride * height, stride * rows, stride * height // 2, stride


class JpegEncoder:
    """One encoder per capture session; encode_nv12() per frame."""

    def __init__(self, width, height, quality=DEFAULT_QUALITY):
        if not hasattr(ctypes, "windll"):
            raise WicError("WIC 只能在 Windows 上使用")
        self.width, self.height = int(width), int(height)
        self.quality = max(50, min(100, int(quality)))
        self._ole32 = ctypes.windll.ole32
        self._k32 = ctypes.windll.kernel32
        self._k32.GlobalLock.restype = c_void_p
        self._k32.GlobalLock.argtypes = [c_void_p]
        self._k32.GlobalUnlock.argtypes = [c_void_p]
        # 64-bit pointers: without argtypes ctypes would pass ints as 32-bit C int.
        self._ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint,
                                                 POINTER(GUID), POINTER(c_void_p)]
        self._ole32.CreateStreamOnHGlobal.argtypes = [c_void_p, ctypes.c_int, POINTER(c_void_p)]
        self._ole32.GetHGlobalFromStream.argtypes = [c_void_p, POINTER(c_void_p)]
        self._factory = c_void_p()
        hr = self._ole32.CoCreateInstance(byref(CLSID_WICImagingFactory), None,
                                          CLSCTX_INPROC_SERVER, byref(IID_IWICImagingFactory),
                                          byref(self._factory))
        _check(hr, "CoCreateInstance(WICImagingFactory)")
        self._stream = c_void_p()
        _check(self._ole32.CreateStreamOnHGlobal(None, True, byref(self._stream)),
               "CreateStreamOnHGlobal")
        self.frames = 0
        self.last_ms = 0.0

    def close(self):
        _release(self._stream.value)
        self._stream = c_void_p()
        _release(self._factory.value)
        self._factory = c_void_p()

    # --------------------------------------------------------------
    def _reset_stream(self):
        s = self._stream.value
        _check(_call(s, S_SEEK, [ctypes.c_longlong, c_ulong, c_void_p])(s, 0, STREAM_SEEK_SET, None),
               "IStream::Seek")
        _check(_call(s, S_SET_SIZE, [ctypes.c_ulonglong])(s, 0), "IStream::SetSize")

    def _stream_bytes(self):
        s = self._stream.value
        pos = ctypes.c_ulonglong()
        _check(_call(s, S_SEEK, [ctypes.c_longlong, c_ulong, POINTER(ctypes.c_ulonglong)])(
            s, 0, STREAM_SEEK_CUR, byref(pos)), "IStream::Seek")
        hglobal = c_void_p()
        _check(self._ole32.GetHGlobalFromStream(s, byref(hglobal)), "GetHGlobalFromStream")
        ptr = self._k32.GlobalLock(hglobal)
        if not ptr:
            raise WicError("GlobalLock 失敗")
        try:
            return ctypes.string_at(ptr, pos.value)
        finally:
            self._k32.GlobalUnlock(hglobal)

    def _write_options(self, bag):
        names = [ctypes.create_unicode_buffer("ImageQuality"),
                 ctypes.create_unicode_buffer("JpegYCrCbSubsampling")]
        props = (PROPBAG2 * 2)()
        vals = (VARIANT * 2)()
        props[0].pstrName = ctypes.cast(names[0], c_wchar_p)
        props[0].vt = VT_R4
        vals[0].vt = VT_R4
        vals[0].u.fltVal = self.quality / 100.0
        props[1].pstrName = ctypes.cast(names[1], c_wchar_p)
        props[1].vt = VT_UI1
        vals[1].vt = VT_UI1
        vals[1].u.bVal = SUBSAMPLING_420
        _check(_call(bag, PB_WRITE, [c_ulong, c_void_p, c_void_p])(
            bag, 2, ctypes.cast(props, c_void_p), ctypes.cast(vals, c_void_p)),
            "IPropertyBag2::Write")

    def encode_nv12(self, data):
        t0 = time.perf_counter()
        y_off, y_size, uv_off, uv_size, stride = nv12_layout(len(data), self.width, self.height)
        buf = ctypes.c_char_p(data)            # zero-copy view of the bytes object
        base = ctypes.cast(buf, c_void_p).value
        self._reset_stream()
        encoder = c_void_p()
        frame = c_void_p()
        bag = c_void_p()
        planar = c_void_p()
        try:
            f = self._factory.value
            _check(_call(f, F_CREATE_ENCODER, [c_void_p, c_void_p, POINTER(c_void_p)])(
                f, byref(GUID_ContainerFormatJpeg), None, byref(encoder)), "CreateEncoder")
            e = encoder.value
            _check(_call(e, E_INITIALIZE, [c_void_p, c_uint])(e, self._stream.value,
                                                              WICBitmapEncoderNoCache),
                   "Encoder::Initialize")
            _check(_call(e, E_CREATE_NEW_FRAME, [POINTER(c_void_p), POINTER(c_void_p)])(
                e, byref(frame), byref(bag)), "CreateNewFrame")
            self._write_options(bag.value)
            fr = frame.value
            _check(_call(fr, FR_INITIALIZE, [c_void_p])(fr, bag.value), "Frame::Initialize")
            _check(_call(fr, FR_SET_SIZE, [c_uint, c_uint])(fr, self.width, self.height),
                   "Frame::SetSize")
            fmt = GUID.from_buffer_copy(GUID_WICPixelFormat24bppBGR)  # SetPixelFormat may rewrite it
            _check(_call(fr, FR_SET_PIXEL_FORMAT, [POINTER(GUID)])(fr, byref(fmt)),
                   "Frame::SetPixelFormat")
            _check(_call(fr, U_QUERY, [POINTER(GUID), POINTER(c_void_p)])(
                fr, byref(IID_IWICPlanarBitmapFrameEncode), byref(planar)),
                "QueryInterface(IWICPlanarBitmapFrameEncode)")
            planes = (WICBitmapPlane * 2)()
            planes[0].Format = GUID_WICPixelFormat8bppY
            planes[0].pbBuffer = base + y_off
            planes[0].cbStride = stride
            planes[0].cbBufferSize = y_size
            planes[1].Format = GUID_WICPixelFormat16bppCbCr
            planes[1].pbBuffer = base + uv_off
            planes[1].cbStride = stride
            planes[1].cbBufferSize = uv_size
            p = planar.value
            _check(_call(p, PL_WRITE_PIXELS, [c_uint, c_void_p, c_uint])(
                p, self.height, ctypes.cast(planes, c_void_p), 2), "Planar::WritePixels")
            _check(_call(fr, FR_COMMIT)(fr), "Frame::Commit")
            _check(_call(e, E_COMMIT)(e), "Encoder::Commit")
            out = self._stream_bytes()
        finally:
            _release(planar.value)
            _release(bag.value)
            _release(frame.value)
            _release(encoder.value)
            del buf
        self.frames += 1
        self.last_ms = (time.perf_counter() - t0) * 1000.0
        return out


def decode_gray(jpeg, scale=1):
    """JPEG -> (width, height, small_width, small_height, 8-bit grey bytes).

    The calling thread must have COM initialised (mf.ensure_thread_com)."""
    if not hasattr(ctypes, "windll"):
        raise WicError("WIC 只能在 Windows 上使用")
    ole32, shlwapi = ctypes.WinDLL("ole32"), ctypes.WinDLL("shlwapi")
    ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint,
                                       POINTER(GUID), POINTER(c_void_p)]
    shlwapi.SHCreateMemStream.argtypes = [ctypes.c_char_p, c_uint]
    shlwapi.SHCreateMemStream.restype = c_void_p
    held = []                        # released in reverse order

    def made(call):
        out = c_void_p()
        call(byref(out))
        held.append(out.value)
        return out.value

    try:
        f = made(lambda out: _check(ole32.CoCreateInstance(
            byref(CLSID_WICImagingFactory), None, CLSCTX_INPROC_SERVER,
            byref(IID_IWICImagingFactory), out), "CoCreateInstance(WICImagingFactory)"))
        stream = shlwapi.SHCreateMemStream(jpeg, len(jpeg))   # copies the bytes
        if not stream:
            raise WicError("SHCreateMemStream 失敗")
        held.append(stream)
        decoder = made(lambda out: _check(
            _call(f, F_DECODER_FROM_STREAM, [c_void_p, c_void_p, c_uint, c_void_p])(
                f, stream, None, 0, out), "CreateDecoderFromStream"))
        frame = made(lambda out: _check(
            _call(decoder, D_GET_FRAME, [c_uint, c_void_p])(decoder, 0, out), "GetFrame"))
        w, h = c_uint(), c_uint()
        _check(_call(frame, SRC_GET_SIZE, [c_void_p, c_void_p])(frame, byref(w), byref(h)),
               "GetSize")
        sw, sh = max(1, w.value // scale), max(1, h.value // scale)
        gray = made(lambda out: _check(
            _call(f, F_CREATE_CONVERTER, [c_void_p])(f, out), "CreateFormatConverter"))
        _check(_call(gray, SRC_INITIALIZE, [c_void_p, c_void_p, c_uint, c_void_p,
                                            ctypes.c_double, c_uint])(
            gray, frame, byref(GUID_WICPixelFormat8bppGray), 0, None, 0.0, 0),
            "FormatConverter::Initialize")
        source = gray
        if (sw, sh) != (w.value, h.value):
            source = made(lambda out: _check(
                _call(f, F_CREATE_SCALER, [c_void_p])(f, out), "CreateBitmapScaler"))
            _check(_call(source, SRC_INITIALIZE, [c_void_p, c_uint, c_uint, c_uint])(
                source, gray, sw, sh, SCALE_FANT), "BitmapScaler::Initialize")
        pixels = ctypes.create_string_buffer(sw * sh)
        _check(_call(source, SRC_COPY_PIXELS, [c_void_p, c_uint, c_uint, c_void_p])(
            source, None, sw, sw * sh, pixels), "CopyPixels")
        return w.value, h.value, sw, sh, pixels.raw
    finally:
        for obj in reversed(held):
            _release(obj)


def test_pattern_nv12(width, height):
    """Black screen with white 1-px text-like strokes: worst case for JPEG."""
    y = bytearray(width * height)
    for row in range(0, height, 16):
        start = row * width
        for col in range(0, width, 9):
            y[start + col: start + col + 6] = b"\xeb" * 6
    for col in range(0, width, 24):
        for row in range(height):
            y[row * width + col] = 0xEB
    uv = b"\x80" * (width * height // 2)
    return bytes(y) + uv


def encode_test(width=1920, height=1080, quality=DEFAULT_QUALITY, frames=20):
    """Encode a synthetic NV12 frame repeatedly: proves WIC planar JPEG works
    on this PC and measures the per-frame cost (drives the fps estimate)."""
    enc = JpegEncoder(width, height, quality)
    try:
        data = test_pattern_nv12(width, height)
        times = []
        size = 0
        jpeg = b""
        for _ in range(max(1, int(frames))):
            jpeg = enc.encode_nv12(data)
            times.append(enc.last_ms)
            size = len(jpeg)
        times.sort()
        return {"ok": jpeg[:2] == b"\xff\xd8", "width": width, "height": height,
                "quality": enc.quality, "bytes": size, "frames": len(times),
                "ms_median": round(times[len(times) // 2], 2), "ms_max": round(times[-1], 2),
                "fps_estimate": round(1000.0 / times[len(times) // 2], 1) if times[0] else 0,
                "head": jpeg[:4].hex()}
    finally:
        enc.close()
