"""Capture engine: one reader thread per active session.

Properties (project requirements 5/8/10):
- Raw bytes are written verbatim, immediately, from the reader thread; the
  index carries per-chunk ms timestamps and CRC-32 for later verification.
- Port drop (SerialException) inserts a gap marker into the index, emits an
  event and reconnects with exponential backoff; capture itself never dies
  from a transient disconnect and never competes forever for a busy port
  without surfacing PORT_BUSY status.
- Disk full (OSError ENOSPC/EDQUOT) stops the run with state "error" and an
  explicit DISK_FULL marker, never silently truncates.
- Receiving is independent of any MCP/Web client lifecycle.
"""

from __future__ import annotations

import errno
import json
import threading
import time
import zlib

from .errors import ToolError
from .storage import Storage, now_ms

BACKOFF_BASE = 1.0
BACKOFF_MAX = 30.0
_DISK_CODES = {errno.ENOSPC, errno.EDQUOT, errno.EROFS}
ROTATION_MIN = 1                 # positive or the append loop cannot advance
ROTATION_MAX = 4 * 1024 * 1024 * 1024


def validate_rotation(value):
    if isinstance(value, bool) or not isinstance(value, int) or not (ROTATION_MIN <= value <= ROTATION_MAX):
        raise ToolError("INVALID_REQUEST",
                        f"rotation_bytes 必須是 {ROTATION_MIN}..{ROTATION_MAX} 的整數，收到 {value!r}。")
    return value


class _RawWriter:
    """Rotating raw writer with per-chunk CRC index. Used by _Run only."""

    def __init__(self, storage: Storage, session_id: str, rotation_bytes: int):
        self._storage = storage
        self._session_dir = storage._session_dir(session_id)
        self._index = open(self._session_dir / "index.jsonl", "a", encoding="utf-8", buffering=1)
        self._seq = 0
        self._offset = 0
        self._fh = None
        self._rotation = validate_rotation(rotation_bytes)  # never 0/negative: append must advance
        existing = storage.raw_files(session_id)  # resume an interrupted session
        self._files_touched = len(existing)
        if existing:
            self._seq = max(int(p.stem.split("-")[1]) for p in existing)
            self._offset = (self._session_dir / f"raw-{self._seq:03d}.bin").stat().st_size

    def _ensure_file(self):
        if self._fh is None:
            self._fh = open(self._session_dir / f"raw-{self._seq:03d}.bin", "ab", buffering=0)
            self._files_touched = max(self._files_touched, self._seq + 1)

    def append(self, data: bytes, ts_ms: int):
        written = 0
        while written < len(data):
            self._ensure_file()
            room = self._rotation - self._offset
            piece = data[written:written + room]
            self._fh.write(piece)
            self._index.write(json.dumps(
                {"t": ts_ms, "f": self._seq, "p": self._offset, "n": len(piece),
                 "c": zlib.crc32(piece) & 0xFFFFFFFF}) + "\n")
            self._offset += len(piece)
            written += len(piece)
            if self._offset >= self._rotation:
                self._fh.close()
                self._fh = None
                self._seq += 1
                self._offset = 0

    def mark(self, payload: dict):
        payload = dict(payload, t=payload.get("t", now_ms()))
        self._index.write(json.dumps(payload) + "\n")

    def files(self):
        return self._files_touched

    def close(self):
        if self._fh:
            self._fh.close()
            self._fh = None
        self._index.close()


class _Run(threading.Thread):
    def __init__(self, manager: "CaptureManager", session_id: str, dut_id: str,
                 port_factory, options: dict):
        super().__init__(daemon=True, name=f"capture-{session_id}")
        self._manager = manager
        self.storage: Storage = manager.storage
        self.session_id = session_id
        self.dut_id = dut_id
        self._port_factory = port_factory
        self._stop_event = threading.Event()  # NOT self._stop: shadows Thread._stop()
        self._read_chunk = options.get("read_chunk", 4096)
        self._backoff_max = options.get("backoff_max", BACKOFF_MAX)
        self._max_reconnects = options.get("max_reconnects")  # None = retry forever
        self._lock = threading.Lock()
        self._state = "starting"   # starting|running|reconnecting|stopping|stopped|error
        self._error_code = None
        self._error_message = None
        self._bytes = 0
        self._chunks = 0
        self._gaps = 0
        self._reconnects = 0
        self._last_data_ms = None
        self._started_ms = now_ms()
        self._files = 0
        self._writer: _RawWriter | None = None
        self._port = None          # current pyserial handle, guarded by _lock
        self._tx_bytes = 0
        self._tx_count = 0

    # ----- status ----
    def snapshot(self) -> dict:
        with self._lock:
            return {"session_id": self.session_id, "dut_id": self.dut_id, "state": self._state,
                    "error_code": self._error_code, "error_message": self._error_message,
                    "bytes_captured": self._bytes, "chunks": self._chunks, "gaps": self._gaps,
                    "reconnects": self._reconnects, "last_data_utc_ms": self._last_data_ms,
                    "started_utc_ms": self._started_ms, "raw_files": self._files,
                    "tx_bytes": self._tx_bytes, "tx_count": self._tx_count,
                    "alive": self.is_alive()}

    def _set(self, **kw):
        with self._lock:
            for key, value in kw.items():
                setattr(self, "_" + key, value)

    # ----- main loop ----
    def run(self):
        try:
            self._writer = _RawWriter(self.storage, self.session_id,
                                      self.storage.session_meta(self.session_id)["rotation_bytes"])
        except OSError as exc:
            self._fail("DISK_FULL", f"無法開啟 session 檔案：{exc}")
            self.storage.set_session_state(self.session_id, "error", {"error": "DISK_FULL"})
            return
        port = None
        attempt = 0
        try:
            while not self._stop_event.is_set():
                if port is None:
                    try:
                        port = self._port_factory()
                    except ToolError as exc:
                        port = None
                        if not self._connect_failed(exc.code, exc.message, attempt):
                            break
                        attempt += 1
                        continue
                    except Exception as exc:  # transport-level surprise
                        port = None
                        if not self._connect_failed("PORT_OPEN_FAILED", str(exc), attempt):
                            break
                        attempt += 1
                        continue
                    # NOTE: attempt is reset further below only once data actually
                    # flows, so an open-but-read-fails device backs off exponentially.
                    if self._stop_event.is_set():
                        break  # stopped while opening: never overwrite "stopping"
                    if self._reconnects or self._gaps:
                        self._writer.mark({"resume": True, "t": now_ms()})
                    self.storage.append_event(self.dut_id, "capture.port_open",
                                              {"session_id": self.session_id})
                    with self._lock:
                        self._port = port
                    self._set(state="running")
                try:
                    data = port.read(self._read_chunk)
                except Exception as exc:  # SerialException or OS error: link dropped
                    try:  # release the stale Win32 handle now; pyserial 3.5 has no __del__
                        port.close()
                    except Exception:
                        pass
                    port = None
                    with self._lock:
                        self._port = None
                    self._gaps_event(str(exc))
                    if self._stop_event.is_set():
                        break
                    if self._max_reconnects is not None and self._reconnects >= self._max_reconnects:
                        self._set(state="error", error_code="RECONNECT_GAVE_UP",
                                  error_message=f"重連 {self._reconnects} 次後放棄：{exc}")
                        break
                    # Same exponential backoff as the open-failure path: a device
                    # that opens fine but fails every read() must not reconnect at
                    # full speed (open/read-fail/gap storm burns CPU and events log).
                    if not self._wait_backoff(attempt):
                        break
                    attempt += 1
                    continue
                if data:
                    ts = now_ms()
                    try:
                        self._writer.append(data, ts)
                    except OSError as exc:
                        if exc.errno in _DISK_CODES:
                            self._fail("DISK_FULL", f"磁碟空間不足，收集已停止：{exc}")
                            break
                        self._fail("WRITE_FAILED", f"寫入失敗：{exc}")
                        break
                    with self._lock:
                        self._bytes += len(data)
                        self._chunks += 1
                        self._last_data_ms = ts
                        self._files = self._writer.files()
                    attempt = 0  # link confirmed healthy: end any backoff ladder
                else:
                    # read() timed out with no data: cheap poll tick
                    if self._stop_event.is_set():
                        break
                    time.sleep(0.005)
        except Exception as exc:  # never let an unexpected error leave meta "active"
            self._fail("CAPTURE_CRASHED", f"收集執行緒非預期錯誤：{exc}")
        finally:
            with self._lock:
                self._port = None
            if port is not None:
                try:
                    port.close()
                except Exception:
                    pass
            if self._writer:
                try:
                    self._writer.close()
                except Exception:
                    pass
            final = self._state
            try:  # best-effort persistence; a vanished data dir must not crash the thread
                if final == "error":
                    self.storage.set_session_state(self.session_id, "error",
                                                   {"error": self._error_code})
                    self.storage.append_event(self.dut_id, "capture.error",
                                              {"session_id": self.session_id, "code": self._error_code,
                                               "message": self._error_message})
                elif final in ("stopping", "stopped") or self._stop_event.is_set():
                    # stop_event wins even if a late _set() raced past "stopping":
                    # without this the session meta would stay "active" forever.
                    self._set(state="stopped")
                    self.storage.set_session_state(self.session_id, "stopped")
                    self.storage.append_event(self.dut_id, "capture.stopped",
                                              {"session_id": self.session_id, "bytes": self._bytes})
            except Exception:
                pass

    def _connect_failed(self, code, message, attempt) -> bool:
        """Record an open-port failure; return True to keep retrying, False to stop."""
        self._reconnects += 1
        if self.snapshot()["state"] != "stopping":  # a stop request outranks reconnect display
            self._set(state="reconnecting", error_code=code, error_message=message)
        if attempt == 0:
            self.storage.append_event(self.dut_id, "capture.reconnect_wait",
                                      {"session_id": self.session_id, "code": code})
        if self._max_reconnects is not None and self._reconnects >= self._max_reconnects:
            self._set(state="error", error_code="RECONNECT_GAVE_UP",
                      error_message=f"連線 {self._reconnects} 次後放棄：{message}")
            return False
        return self._wait_backoff(attempt)

    def _wait_backoff(self, attempt) -> bool:
        delay = min(BACKOFF_BASE * (2 ** attempt), self._backoff_max)
        return self._stop_event.wait(delay) is False  # False: not stopped, keep retrying

    def _gaps_event(self, reason: str):
        self._gaps += 1
        self._reconnects += 1
        try:
            self._writer.mark({"gap": True, "t": now_ms(), "why": reason[:200]})
        except OSError:
            pass
        self.storage.append_event(self.dut_id, "capture.gap",
                                  {"session_id": self.session_id, "reason": reason[:200]})

    def _fail(self, code, message):
        self._set(state="error", error_code=code, error_message=message)

    def request_stop(self):
        # Conditional transition: never regress a terminal ("error") or already
        # stopping state -- an unconditional "stopping" here races with the run
        # thread's _fail() and can strand a finished run forever (CAPTURE_ACTIVE).
        with self._lock:
            if self._state in ("starting", "running", "reconnecting"):
                self._state = "stopping"
        self._stop_event.set()

    def write(self, data: bytes) -> int:
        """Console TX: write to the currently open port. Raises if not connected."""
        with self._lock:
            port = self._port
            state = self._state
        if port is None or state not in ("running",):
            raise ToolError("CONSOLE_NOT_CONNECTED",
                            f"session {self.session_id} 目前未連線（{state}），無法送出。", 409)
        try:
            written = port.write(data)
        except Exception as exc:
            raise ToolError("CONSOLE_WRITE_FAILED", f"送出失敗：{exc}", 500) from exc
        with self._lock:
            self._tx_bytes += written
            self._tx_count += 1
        return written


class CaptureManager:
    """Registry of active capture runs (owned by the Core Service daemon)."""

    _KEEP_FINISHED = 200

    def __init__(self, storage: Storage):
        self.storage = storage
        self._runs: dict[str, _Run] = {}
        self._lock = threading.Lock()

    def start(self, dut_id: str, kind: str, name: str, port_factory, port_info: dict,
              options: dict | None = None) -> dict:
        options = dict(options or {})
        rotation = validate_rotation(options.get("rotation_bytes", 64 * 1024 * 1024))
        options["rotation_bytes"] = rotation
        new_device = port_info.get("device")
        with self._lock:
            for run in self._runs.values():
                if run.snapshot()["state"] in ("stopped", "error"):
                    continue
                if run.dut_id == dut_id and self._kind_of(run.session_id) == kind:
                    raise ToolError("CAPTURE_ACTIVE",
                                    f"{dut_id} 已有進行中的 {kind} 收集（{run.session_id}），先停止它。", 409)
                # Different kinds must not open the same physical wire (shared_uart).
                if new_device and self._run_device(run) == new_device:
                    raise ToolError("PORT_BUSY",
                                    f"{new_device} 已被 {dut_id} 的 {self._kind_of(run.session_id)} 收集占用；"
                                    "同一實體埠不能同時開兩個 session。", 409)
            meta = self.storage.create_session(dut_id, kind, name, port_info, rotation)
            run = _Run(self, meta["session_id"], dut_id, port_factory, options)
            self._runs[meta["session_id"]] = run
            self._prune_finished_locked()
            run.start()
        self.storage.append_event(dut_id, "capture.started",
                                  {"session_id": meta["session_id"], "kind": kind,
                                   "port": port_info.get("device")})
        return meta

    def _kind_of(self, session_id: str) -> str:
        try:
            return self.storage.session_meta(session_id)["kind"]
        except ToolError:
            return "?"

    def _run_device(self, run) -> str | None:
        try:
            return self.storage.session_meta(run.session_id)["port"].get("device")
        except ToolError:
            return None

    def _prune_finished_locked(self):
        finished = [r for r in self._runs.values() if not r.is_alive()]
        if len(finished) <= self._KEEP_FINISHED:
            return
        for old in sorted(finished, key=lambda r: r._started_ms)[:len(finished) - self._KEEP_FINISHED]:
            self._runs.pop(old.session_id, None)

    def stop(self, session_id: str, timeout: float = 5.0) -> dict:
        with self._lock:
            run = self._runs.get(session_id)
        if run is None:
            meta = self.storage.session_meta(session_id)  # raises SESSION_NOT_FOUND
            if meta["state"] in ("stopped", "error"):
                return meta
            raise ToolError("SESSION_NOT_RUNNING", f"session {session_id} 未在收集中。", 409)
        if run.snapshot()["state"] in ("stopped", "error"):
            # Already finished: don't regress to "stopping". Give the run thread's
            # finally block a moment to persist meta so we don't hand back a stale
            # "active" snapshot from disk.
            run.join(1.0)
            return self.storage.session_meta(session_id)
        run.request_stop()
        run.join(timeout)
        if run.is_alive():
            raise ToolError("STOP_TIMEOUT",
                            f"session {session_id} 停止逾時（埠讀取可能卡住），稍後再查狀態。", 500)
        return self.storage.session_meta(session_id)

    def status(self, session_id: str) -> dict:
        with self._lock:
            run = self._runs.get(session_id)
        if run is not None:
            return run.snapshot()
        return self.storage.session_meta(session_id)

    def list_active(self) -> list[dict]:
        with self._lock:
            runs = list(self._runs.values())
        return [run.snapshot() for run in runs]

    def find_active(self, dut_id: str, kind: str) -> dict | None:
        """The running capture session snapshot for a DUT's given channel kind, if any."""
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            if run.dut_id != dut_id:
                continue
            snap = run.snapshot()
            if snap["state"] in ("stopped", "error"):
                continue
            if self._kind_of(run.session_id) == kind:
                return snap
        return None

    def write_to_session(self, session_id: str, data: bytes) -> int:
        with self._lock:
            run = self._runs.get(session_id)
        if run is None:
            meta = self.storage.session_meta(session_id)
            raise ToolError("SESSION_NOT_RUNNING",
                            f"session {session_id}（{meta.get('state')}）未在收集，無法送字節。", 409)
        return run.write(data)

    def active_port_devices(self) -> set[str]:
        """COM numbers this daemon currently owns (for enumeration marking)."""
        devices = set()
        for info in self.list_active():
            if info["state"] in ("running", "reconnecting", "starting", "stopping"):
                try:
                    devices.add(self.storage.session_meta(info["session_id"])["port"]["device"])
                except (ToolError, KeyError):
                    pass
        return devices

    def recover_interrupted(self) -> list[str]:
        """Daemon startup: previous 'active' metas belong to a dead daemon."""
        recovered = []
        for meta in self.storage.list_sessions():
            if meta.get("state") == "active":
                self.storage.set_session_state(meta["session_id"], "interrupted",
                                               {"error": "DAEMON_RESTART"})
                self.storage.append_event(meta["dut_id"], "capture.interrupted",
                                          {"session_id": meta["session_id"],
                                           "reason": "Core Service 曾異常終止，session 標記為 interrupted"})
                recovered.append(meta["session_id"])
        return recovered
