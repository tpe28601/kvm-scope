"""Listen to the target: the capture card's sound input, played on this computer.

Done here and not in the page because a page inside the Hub may not use a
microphone, and to Windows the capture card is one. Uses winmm (part of
Windows), nothing is recorded or sent anywhere.
"""

from __future__ import annotations

import array
import ctypes
import os
import re
import threading
import time

from .errors import ToolError

RATE, CHANNELS, BITS = 48000, 2, 16
BLOCK = RATE // 50 * CHANNELS * BITS // 8      # 20 ms
BUFFERS = 8
MAX_QUEUED = 6                                 # drop sound instead of falling behind
MAPPER = 0xFFFFFFFF                            # "the default output"
DONE = 0x1
QUIET = 60                                     # of 32767; below this it is only noise


class _Format(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_uint16), ("channels", ctypes.c_uint16), ("rate", ctypes.c_uint32),
                ("bytes_sec", ctypes.c_uint32), ("align", ctypes.c_uint16), ("bits", ctypes.c_uint16),
                ("extra", ctypes.c_uint16)]


class _Header(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint32), ("recorded", ctypes.c_uint32),
                ("user", ctypes.c_void_p), ("flags", ctypes.c_uint32), ("loops", ctypes.c_uint32),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


class _InCaps(ctypes.Structure):
    _fields_ = [("mid", ctypes.c_uint16), ("pid", ctypes.c_uint16), ("version", ctypes.c_uint32),
                ("name", ctypes.c_wchar * 32), ("formats", ctypes.c_uint32),
                ("channels", ctypes.c_uint16), ("reserved", ctypes.c_uint16)]


def matches(input_name, card_name):
    """Windows calls the input 'Digital Audio (2- CARD NAME)', cut off after 31 letters."""
    inner = re.search(r"\((?:\d+- ?)?(.+?)\)?$", input_name)
    inner = (inner[1] if inner else input_name).strip().lower()
    card = (card_name or "").strip().lower()
    return len(inner) >= 4 and bool(card) and (card.startswith(inner) or inner.startswith(card))


class WinAudio:
    """The few winmm calls needed; replaced by a fake in the tests."""

    def __init__(self):
        self.lib = ctypes.WinDLL("winmm")
        handle, size = ctypes.c_void_p, ctypes.sizeof(_Header)
        for way in ("waveIn", "waveOut"):
            getattr(self.lib, way + "Open").argtypes = [ctypes.POINTER(handle), ctypes.c_uint32,
                                                        ctypes.POINTER(_Format), ctypes.c_void_p,
                                                        ctypes.c_void_p, ctypes.c_uint32]
            for call in ("PrepareHeader", "UnprepareHeader"):
                getattr(self.lib, way + call).argtypes = [handle, ctypes.POINTER(_Header), ctypes.c_uint32]
            for call in ("Reset", "Close"):
                getattr(self.lib, way + call).argtypes = [handle]
        self.lib.waveInAddBuffer.argtypes = [handle, ctypes.POINTER(_Header), ctypes.c_uint32]
        self.lib.waveOutWrite.argtypes = [handle, ctypes.POINTER(_Header), ctypes.c_uint32]
        self.lib.waveInStart.argtypes = [handle]
        self.lib.waveInGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(_InCaps), ctypes.c_uint32]
        self.size = size

    def inputs(self):
        out = []
        for i in range(self.lib.waveInGetNumDevs()):
            caps = _InCaps()
            if self.lib.waveInGetDevCapsW(i, caps, ctypes.sizeof(caps)) == 0:
                out.append((i, caps.name))
        return out

    def open(self, way, device):
        fmt = _Format(1, CHANNELS, RATE, RATE * CHANNELS * BITS // 8, CHANNELS * BITS // 8, BITS, 0)
        handle = ctypes.c_void_p()
        code = getattr(self.lib, way + "Open")(ctypes.byref(handle), device, ctypes.byref(fmt), None, None, 0)
        if code:
            raise OSError(f"{way}Open {code}")
        return handle

    def buffers(self, way, handle):
        out = []
        for _ in range(BUFFERS):
            raw = ctypes.create_string_buffer(BLOCK)
            head = _Header(ctypes.cast(raw, ctypes.c_void_p), BLOCK)
            if getattr(self.lib, way + "PrepareHeader")(handle, head, self.size):
                raise OSError(f"{way}PrepareHeader")
            out.append((raw, head))
        return out

    def close(self, way, handle, buffers):
        getattr(self.lib, way + "Reset")(handle)
        for _raw, head in buffers:
            getattr(self.lib, way + "UnprepareHeader")(handle, head, self.size)
        getattr(self.lib, way + "Close")(handle)

    def relay(self, device, stop, heard):
        """Until `stop` is set; heard(peak) is told the loudness of every block."""
        source = self.open("waveIn", device)
        taken, sink, given = [], None, []
        try:
            taken = self.buffers("waveIn", source)
            sink = self.open("waveOut", MAPPER)
            given = self.buffers("waveOut", sink)
            for _raw, head in taken:
                self.lib.waveInAddBuffer(source, head, self.size)
            self.lib.waveInStart(source)
            free, playing, at, last = list(given), [], 0, time.monotonic()
            while not stop.wait(0.005):
                while taken[at][1].flags & DONE:
                    raw, head = taken[at]
                    last = time.monotonic()
                    data = raw.raw[:head.recorded]
                    samples = array.array("h", data[:len(data) // 2 * 2])
                    heard(max(max(samples), -min(samples)) if samples else 0)
                    while playing and playing[0][1].flags & DONE:
                        free.append(playing.pop(0))
                    if free and len(playing) < MAX_QUEUED and data:
                        out = free.pop(0)
                        out[0].raw = data.ljust(BLOCK, b"\0")
                        out[1].length = len(data)
                        out[1].flags &= ~DONE
                        if self.lib.waveOutWrite(sink, out[1], self.size):
                            raise OSError("waveOutWrite")
                        playing.append(out)
                    head.recorded = 0
                    head.flags &= ~DONE
                    if self.lib.waveInAddBuffer(source, head, self.size):
                        raise OSError("waveInAddBuffer")
                    at = (at + 1) % BUFFERS
                if time.monotonic() - last > 3:
                    raise OSError("no data")
        finally:
            if sink:
                self.close("waveOut", sink, given)
            self.close("waveIn", source, taken)


class AudioMonitor:
    def __init__(self, system=None):
        self._system = system
        self._lock = threading.Lock()
        self._stop = self._thread = None
        self._error, self._peak, self._peak_at, self._heard = "", 0, 0.0, False

    def _winmm(self):
        if self._system is None:
            if os.name != "nt":
                raise ToolError("NOT_SUPPORTED", "聽 SUT 的聲音只支援 Windows。", 409)
            self._system = WinAudio()
        return self._system

    def start(self, card_name):
        self.stop()
        system = self._winmm()
        if not card_name:
            raise ToolError("AUDIO_NO_CARD", "請先開啟擷取卡。", 409)
        found = [i for i, name in system.inputs() if matches(name, card_name)]
        if not found:
            raise ToolError("AUDIO_NO_INPUT", f"找不到「{card_name}」的聲音輸入，這張擷取卡可能不支援聲音。", 404)
        with self._lock:
            stop = self._stop = threading.Event()
            self._error, self._peak, self._heard = "", 0, False
            self._thread = threading.Thread(target=self._run, args=(system, found[0], stop), daemon=True,
                                            name="audio")
            self._thread.start()
        return self.status()

    def _run(self, system, device, stop):
        def heard(peak):
            now = time.monotonic()
            if peak >= self._peak or now - self._peak_at > 1:
                self._peak, self._peak_at = peak, now
            self._heard = self._heard or peak > QUIET
        try:
            system.relay(device, stop, heard)
        except OSError as exc:
            if not stop.is_set():
                self._error = ("聲音中斷了：擷取卡被拔掉、被其他程式占用，或 Windows 的麥克風權限沒開。"
                               f"（{exc}）")

    def stop(self):
        with self._lock:
            thread, stop = self._thread, self._stop
            self._thread = self._stop = None
        if thread:
            stop.set()
            thread.join(3)
        return self.status()

    def status(self):
        on = self._thread is not None and self._thread.is_alive()
        return {"listening": on, "error": self._error, "heard": self._heard,
                "level": round(self._peak / 32767, 3) if on else 0}
