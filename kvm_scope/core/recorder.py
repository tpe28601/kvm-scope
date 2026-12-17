"""Screen recording: manual recording, and the last seconds kept in memory.

The capture card already delivers JPEG pictures, so a recording is those same
pictures in an AVI container (Motion JPEG) at a fixed 30 pictures a second.
A picture equal to the one before, or a moment without any, is stored as an
empty chunk, which players show as "keep the previous picture". The clock of
the recording is therefore right even while the target's screen is off.
"""

from __future__ import annotations

import atexit
import os
import shutil
import struct
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from .errors import ToolError

FPS = 30
RECENT_SEC = 30
RECENT_BYTES = 128 * 1024 * 1024
FILE_BYTES = 1900 * 1024 * 1024          # AVI sizes are 32-bit; go on in a new file before that
TOTAL_BYTES = 20 * 1024 ** 3             # all recordings together
MIN_FREE_BYTES = 5 * 1024 ** 3
PATCH_EVERY = FPS * 2                    # a killed service loses the index, not the recording


class AviWriter:
    def __init__(self, path, width, height, fps=FPS):
        self.path, self.slots, self.bytes = Path(path), 0, 0
        self._index, self._last, self._fps = [], None, fps
        self._file = open(self.path, "xb")
        strf = struct.pack("<IiiHH4sIiiII", 40, width, height, 1, 24, b"MJPG", width * height * 3, 0, 0, 0, 0)
        strh = struct.pack("<4s4sIHHIIIIIIIIhhhh", b"vids", b"MJPG", 0, 0, 0, 0, 1, fps, 0, 0,
                           0, 0xFFFFFFFF, 0, 0, 0, width, height)
        avih = struct.pack("<14I", 1_000_000 // fps, 0, 0, 0x10, 0, 0, 1, 0, width, height, 0, 0, 0, 0)
        strl = b"strl" + _chunk(b"strh", strh) + _chunk(b"strf", strf)
        hdrl = b"hdrl" + _chunk(b"avih", avih) + _chunk(b"LIST", strl)
        head = b"AVI " + _chunk(b"LIST", hdrl)
        self._file.write(b"RIFF" + struct.pack("<I", 0) + head + b"LIST" + struct.pack("<I", 4))
        self._movi = self._file.tell()
        self._file.write(b"movi")
        self._avih_frames = 12 + 12 + 8 + 16                         # RIFF, hdrl, avih, 4 fields in
        self._strh_length = 12 + 12 + 8 + 56 + 12 + 8 + 32           # ..., strl, strh, length
        self._patch()

    def add(self, jpeg):
        """One slot; None, or the same picture again, is an empty chunk.

        Once a second the picture is stored anyway, so a player can jump there."""
        data = b"" if jpeg is None or (jpeg == self._last and self.slots % self._fps) else jpeg
        self._last = jpeg or self._last
        self._index.append(struct.pack("<4sIII", b"00dc", 0x10 if data else 0,
                                       self._file.tell() - self._movi, len(data)))
        self._file.write(_chunk(b"00dc", data))
        self.slots += 1
        self.bytes = self._file.tell()
        if self.slots % PATCH_EVERY == 0:
            self._patch()

    def _patch(self, end=None):
        end = end or self._file.tell()
        here = self._file.tell()
        for at, value in ((4, here - 8), (self._avih_frames, self.slots),
                          (self._strh_length, self.slots), (self._movi - 4, end - self._movi)):
            self._file.seek(at)
            self._file.write(struct.pack("<I", value))
        self._file.seek(here)
        self._file.flush()

    def close(self):
        if self._file.closed:
            return
        try:
            end = self._file.tell()
            self._file.write(_chunk(b"idx1", b"".join(self._index)))
            self.bytes = self._file.tell()
            self._patch(end)
        finally:
            self._file.close()


def _chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")


class Recorder:
    def __init__(self, wait_frame, root, clock=time.monotonic):
        self._wait_frame = wait_frame          # (after_seq, timeout) -> (meta, jpeg) or None
        self.folder = Path(root) / "recordings"
        self._clock = clock
        self._lock = threading.RLock()
        self._recent = deque()                 # (slot number since start-up, size, jpeg)
        self._recent_bytes = 0
        self._writer = None
        self._size = None
        self._start_slot = self._file_slot = 0
        self._done_bytes = 0
        self._files = []
        self._note = ""
        self._zero = clock()
        self._thread = None

    # ------------------------------------------------------------- taking pictures
    def _slot(self):
        return int((self._clock() - self._zero) * FPS)

    def run(self):
        """Called whenever the capture card is opened; the first call starts the thread."""
        with self._lock:
            if self._thread is None:
                atexit.register(self.stop)
                self._thread = threading.Thread(target=self._loop, daemon=True, name="recorder")
                self._thread.start()

    def _loop(self):
        seq = last = 0
        while True:
            got = self._wait_frame(seq, 1.0)
            slot = self._slot()
            if got is None:
                time.sleep(0.1)
                jpeg = size = None
            else:
                meta, jpeg = got
                seq, size = meta["seq"], (meta["format"]["width"], meta["format"]["height"])
            if slot > last:
                last = slot
                try:
                    self.take(slot, size, jpeg)
                except OSError as exc:         # disk full or folder gone: say so, keep running
                    self._finish(f"寫入失敗，已停止錄影：{exc}")

    def take(self, slot, size, jpeg):
        with self._lock:
            if jpeg is not None:
                if self._recent and self._recent[-1][2] == jpeg:
                    jpeg = self._recent[-1][2]          # equal pictures share one copy
                else:
                    self._recent_bytes += len(jpeg)
                self._recent.append((slot, size, jpeg))
            while self._recent and (slot - self._recent[0][0] > RECENT_SEC * FPS
                                    or self._recent_bytes > RECENT_BYTES):
                old = self._recent.popleft()
                if not self._recent or self._recent[0][2] is not old[2]:
                    self._recent_bytes -= len(old[2])
            if self._files and self._note == "":
                self._record(slot, size, jpeg)

    def _record(self, slot, size, jpeg):
        if self._writer and ((size and size != self._size) or self._writer.bytes > FILE_BYTES):
            self._close_file()
            self._files.append(self._new_path(f"-{len(self._files) + 1}"))
        if self._writer is None:
            if size is None:
                return                                   # the first picture decides the size
            self._check_space()
            self._writer, self._size = AviWriter(self._files[-1], *size), size
            self._file_slot = slot
        while self._writer.slots < slot - self._file_slot:
            self._writer.add(None)
        self._writer.add(jpeg)
        if self._writer.slots % (FPS * 10) == 0:
            try:
                self._check_space()
            except ToolError as exc:
                self._finish(exc.message)

    # ------------------------------------------------------------- files
    def _new_path(self, suffix=""):
        self.folder.mkdir(parents=True, exist_ok=True)
        base = datetime.now().strftime("%Y%m%d-%H%M%S") + suffix
        path, n = self.folder / f"{base}.avi", 1
        while path.exists():
            n += 1
            path = self.folder / f"{base}_{n}.avi"
        return path

    def _check_space(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        used = sum(p.stat().st_size for p in self.folder.glob("*.avi"))
        if used > TOTAL_BYTES:
            raise ToolError("RECORD_NO_SPACE", f"錄影檔已經超過 {TOTAL_BYTES >> 30} GB，請先刪掉不需要的。", 409)
        if shutil.disk_usage(self.folder).free < MIN_FREE_BYTES:
            raise ToolError("RECORD_NO_SPACE", f"磁碟剩不到 {MIN_FREE_BYTES >> 30} GB，不能錄影。", 409)

    def _close_file(self):
        writer, self._writer = self._writer, None
        if writer:
            try:
                writer.close()
            finally:
                self._done_bytes += writer.bytes

    def _finish(self, note):
        with self._lock:
            if self._files and not self._note:
                self._note = note
                try:
                    self._close_file()
                except OSError:
                    pass

    # ------------------------------------------------------------- commands
    def start(self):
        with self._lock:
            if self._files and not self._note:
                return self.status()
            if not self._recent or self._slot() - self._recent[-1][0] > FPS * 5:
                raise ToolError("RECORD_NO_PICTURE", "現在沒有畫面可以錄，請先開啟擷取卡。", 409)
            self._check_space()
            self._files, self._note, self._done_bytes = [self._new_path()], "", 0
            self._start_slot = self._slot()
            return self.status()

    def stop(self):
        self._finish("已停止")
        return self.status()

    def save_recent(self, seconds=RECENT_SEC):
        with self._lock:
            since = self._slot() - int(max(1, min(seconds, RECENT_SEC)) * FPS)
            rows = [row for row in self._recent if row[0] >= since]
            if not rows:
                raise ToolError("RECORD_NO_PICTURE", "最近沒有畫面可以存。", 409)
            self._check_space()
            path = self._new_path("-recent")
        size = rows[-1][1]                               # after a mode change only the new mode fits
        first = next(i for i, row in enumerate(rows) if all(r[1] == size for r in rows[i:]))
        rows = rows[first:]
        writer = AviWriter(path, *size)
        try:
            for slot, _size, jpeg in rows:
                while writer.slots < slot - rows[0][0]:
                    writer.add(None)
                writer.add(jpeg)
        finally:
            writer.close()
        return {"file": path.name, "folder": str(self.folder), "seconds": round(writer.slots / FPS, 1),
                "bytes": writer.bytes}

    def open_folder(self):
        if not hasattr(os, "startfile"):
            raise ToolError("NOT_SUPPORTED", f"請自己打開資料夾：{self.folder}", 409)
        self.folder.mkdir(parents=True, exist_ok=True)
        os.startfile(self.folder)
        return {"folder": str(self.folder)}

    def status(self):
        with self._lock:
            on = bool(self._files) and not self._note
            recent = (self._recent[-1][0] - self._recent[0][0] + 1) / FPS if self._recent else 0
            out = {"recording": on, "recent_sec": round(recent, 1), "folder": str(self.folder)}
            if self._files:
                out.update(files=[p.name for p in self._files], note=self._note,
                           bytes=self._done_bytes + (self._writer.bytes if self._writer else 0))
                if on:
                    out["seconds"] = round((self._slot() - self._start_slot) / FPS, 1)
            return out
