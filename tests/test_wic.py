"""V3 WIC JPEG 編碼器：結構大小、NV12 平面位置、自我檢查路徑（不需 Windows）。"""

import ctypes
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kvm_scope.core import mf, video_worker, wic  # noqa: E402


class WicStructTests(unittest.TestCase):
    def test_struct_sizes_match_windows_x64(self):
        # Windows x64 ABI: GUID 16, PROPBAG2 40, VARIANT 24, WICBitmapPlane 32
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            self.skipTest("64-bit layout only")
        self.assertEqual(ctypes.sizeof(wic.GUID), 16)
        self.assertEqual(ctypes.sizeof(wic.PROPBAG2), 40)
        self.assertEqual(ctypes.sizeof(wic.VARIANT), 24)
        self.assertEqual(wic.VARIANT.u.offset, 8)
        self.assertEqual(ctypes.sizeof(wic.WICBitmapPlane), 32)

    def test_guid_parse(self):
        g = wic.GUID_ContainerFormatJpeg
        self.assertEqual((g.Data1, g.Data2, g.Data3), (0x19e4a5aa, 0x5662, 0x4fc5))
        self.assertEqual(bytes(g.Data4).hex(), "a0c01758028e1057")

    def test_nv12_layout_plain_and_padded(self):
        self.assertEqual(wic.nv12_layout(1920 * 1080 * 3 // 2, 1920, 1080),
                         (0, 1920 * 1080, 1920 * 1080, 1920 * 540, 1920))
        # 1080 padded to 1088 rows: CbCr starts after the padding rows
        _, _, uv_off, uv_size, _ = wic.nv12_layout(1920 * 1088 * 3 // 2, 1920, 1080)
        self.assertEqual(uv_off, 1920 * 1088)
        self.assertEqual(uv_size, 1920 * 540)
        with self.assertRaises(wic.WicError):
            wic.nv12_layout(100, 1920, 1080)

    def test_pattern_size(self):
        self.assertEqual(len(wic.test_pattern_nv12(64, 32)), 64 * 32 * 3 // 2)

    @unittest.skipUnless(sys.platform == "win32", "WIC 只在 Windows")
    def test_decode_gray_reads_back_what_was_encoded(self):
        mf.ensure_thread_com()
        encoder = wic.JpegEncoder(64, 32, 95)
        try:                                  # left half black, right half white
            jpeg = encoder.encode_nv12((bytes(32) + b"\xff" * 32) * 32 + b"\x80" * (64 * 16))
        finally:
            encoder.close()
        w, h, sw, sh, gray = wic.decode_gray(jpeg, 4)
        self.assertEqual((w, h, sw, sh, len(gray)), (64, 32, 16, 8, 128))
        self.assertLess(gray[2], 20)
        self.assertGreater(gray[13], 235)
        with self.assertRaises(wic.WicError):
            wic.decode_gray(b"not a jpeg", 4)

    def test_encoder_unavailable_off_windows(self):
        if hasattr(ctypes, "windll"):
            self.skipTest("Windows has WIC")
        with self.assertRaises(wic.WicError):
            wic.JpegEncoder(64, 32)


class WorkerEncodeTests(unittest.TestCase):
    def test_encode_test_mode_reports_error_off_windows(self):
        if sys.platform == "win32":
            self.skipTest("real WIC")
        with self.assertRaises(mf.MfError) as ctx:
            video_worker.encode_test(64, 32, timeout=30)
        self.assertTrue(str(ctx.exception))  # COM/WIC unavailable, reported cleanly

    def test_stats_message_is_kept_and_skipped(self):
        fmt = {"index": 1, "fourcc": "NV12", "width": 64, "height": 32, "fps": 30,
               "jpeg": True, "quality": 92}
        hello = json.dumps({"format": fmt, "formats": [fmt]})
        stats = json.dumps({"encode_ms": 9.5, "encoded": 30})
        cmd = [sys.executable, "-c", (
            "import struct,sys,time\nout=sys.stdout.buffer\n"
            "def send(k,b):\n out.write(struct.pack('<cI',k,len(b)));out.write(b);out.flush()\n"
            f"send(b'H',{hello!r}.encode())\nsend(b'S',{stats!r}.encode())\n"
            "send(b'F',b'\\xff\\xd8jpeg')\ntime.sleep(30)\n")]
        stream = video_worker.open_capture(1, fourcc="NV12", command=cmd, timeout=10)
        try:
            self.assertTrue(stream.format["jpeg"])
            self.assertEqual(stream.read(), b"")          # S: no frame
            self.assertEqual(stream.stats["encode_ms"], 9.5)
            self.assertEqual(stream.read(), b"\xff\xd8jpeg")
        finally:
            stream.close()


if __name__ == "__main__":
    unittest.main()
