"""Session persistence for the Core Service.

Layout under the data root (%LOCALAPPDATA%\\DevToolbox\\kvm-scope by
default, override with BIOS_AUTOMATION_DATA for tests):

    sessions/<session_id>/meta.json     session metadata (atomic updates)
    sessions/<session_id>/raw-###.bin   received bytes, verbatim, rotated
    sessions/<session_id>/index.jsonl   per-chunk {t,f,p,n,c} + gap/resume marks
    events/<sut_id>.jsonl               Event Timeline (one line per event)

Raw files are the source of truth; the index maps time <-> byte offsets and
carries CRC-32 per chunk so a session can be verified after the fact.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
import zlib
from pathlib import Path

from .errors import ToolError
from .names import check_sut_id

MAX_ROTATION = 64 * 1024 * 1024  # 64 MB per raw file (project default)
_SESSION_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{6}")


def default_data_root() -> Path:
    override = os.environ.get("BIOS_AUTOMATION_DATA")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "DevToolbox" / "kvm-scope"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _atomic_write(path: Path, payload: dict, lock: threading.Lock | None = None):
    # Unique temp name so concurrent meta writes never clobber each other.
    def write():
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            os.replace(name, path)
        except BaseException:
            try:
                os.unlink(name)
            except OSError:
                pass
            raise
    if lock is None:
        write()
    else:
        with lock:
            write()



def _old_sut_key(meta):
    """Sessions recorded by 0.7.0 and older name the test machine dut_id."""
    if isinstance(meta, dict) and "dut_id" in meta:
        meta.setdefault("sut_id", meta.pop("dut_id"))
    return meta

class Storage:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root else default_data_root()
        self.sessions_dir = self.root / "sessions"
        self.events_dir = self.root / "events"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self._event_lock = threading.Lock()
        self._meta_lock = threading.Lock()

    # ----- SUT / paths -----------------------------------------------------

    def _check_sut(self, sut_id: str):
        check_sut_id(sut_id)

    def _session_dir(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not _SESSION_RE.fullmatch(session_id):
            raise ToolError("SESSION_NOT_FOUND", f"不存在的 session：{session_id!r}")
        path = (self.sessions_dir / session_id).resolve()
        # Path-escape guard: anything resolving outside sessions/ is "not found".
        if not path.is_relative_to(self.sessions_dir.resolve()):
            raise ToolError("SESSION_NOT_FOUND", f"不存在的 session：{session_id!r}")
        if not path.is_dir():
            raise ToolError("SESSION_NOT_FOUND", f"不存在的 session：{session_id!r}")
        return path

    # ----- sessions --------------------------------------------------------

    def create_session(self, sut_id: str, kind: str, name: str, port_info: dict,
                       rotation_bytes: int = MAX_ROTATION) -> dict:
        self._check_sut(sut_id)
        if kind not in ("log", "console"):
            raise ToolError("INVALID_REQUEST", f"session kind 必須是 log 或 console，收到 {kind!r}")
        session_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:6]
        session_dir = self.sessions_dir / session_id
        session_dir.mkdir()
        meta = {
            "session_id": session_id,
            "sut_id": sut_id,
            "kind": kind,
            "name": name or session_id,
            "port": port_info,
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "state": "active",
            "rotation_bytes": rotation_bytes,
            "tool_version": "0.1.0",
        }
        _atomic_write(session_dir / "meta.json", meta, self._meta_lock)
        return meta

    def session_meta(self, session_id: str) -> dict:
        meta_path = self._session_dir(session_id) / "meta.json"
        try:
            return _old_sut_key(json.loads(meta_path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise ToolError("SESSION_CORRUPT", f"無法讀取 {session_id} 的 meta.json：{exc}", 500)

    def set_session_state(self, session_id: str, state: str, extra: dict | None = None) -> dict:
        with self._meta_lock:
            meta = self.session_meta(session_id)
            meta["state"] = state
            meta["updated_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if extra:
                meta.update(extra)
            _atomic_write(self._session_dir(session_id) / "meta.json", meta)
        return meta

    def list_sessions(self, sut_id: str | None = None) -> list[dict]:
        rows = []
        for child in sorted(self.sessions_dir.iterdir()):
            if not (child / "meta.json").exists():
                continue
            try:
                meta = json.loads((child / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {"session_id": child.name, "state": "corrupt"}
            _old_sut_key(meta)
            if sut_id is None or meta.get("sut_id") == sut_id:
                rows.append(meta)
        return rows

    def raw_files(self, session_id: str) -> list[Path]:
        return sorted(self._session_dir(session_id).glob("raw-*.bin"))

    def index_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "index.jsonl"

    # ----- Event Timeline --------------------------------------------------

    _EVENTS_TRIM_BYTES = 8 * 1024 * 1024  # keep the timeline file bounded on long-running daemons

    def append_event(self, sut_id: str, event_type: str, data: dict | None = None) -> dict:
        self._check_sut(sut_id)
        event = {"t": now_ms(), "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "type": event_type, "data": data or {}}
        line = json.dumps(event, ensure_ascii=False)
        with self._event_lock:
            path = self.events_dir / f"{sut_id}.jsonl"
            if path.exists() and path.stat().st_size > self._EVENTS_TRIM_BYTES:
                self._trim_events(path)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return event

    @staticmethod
    def _trim_events(path: Path) -> None:
        """Drop the oldest half of a huge timeline (keep newest ~4 MB).

        Cursor-based readers (read_events) may skip past trimmed lines; that is
        acceptable for a UI timeline and prevents unbounded growth from the
        per-call audit trail.
        """
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
            keep = lines[len(lines) // 2:]
            tmp = path.with_suffix(".jsonl.trim")
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(keep) + "\n")
            os.replace(tmp, path)
        except OSError:
            pass  # trimming is best-effort; appending must never fail because of it

    def read_events(self, sut_id: str, after_index: int = 0, limit: int = 200,
                    tail: bool = False) -> dict:
        """Cursor is the absolute line number to start from (0-based).

        next_index is the cursor to resume the next page from, so a caller can
        poll an append-only timeline without re-reading delivered events. When
        _trim_events moved the lines below a stale cursor, next_index clamps to
        the real line count so incremental pollers reset instead of starving.
        tail=True returns the newest `limit` lines (overview "latest events").
        """
        self._check_sut(sut_id)
        path = self.events_dir / f"{sut_id}.jsonl"
        events = []
        lines = []
        if path.exists():
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()  # size-bounded by _trim_events
        start = max(len(lines) - limit, 0) if tail else max(after_index, 0)
        for number, line in enumerate(lines):
            if number < start:
                continue
            if len(events) >= limit:
                break
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append({"type": "corrupt_line", "raw": line[:200]})
        return {"events": events,
                "next_index": min(start, len(lines)) + len(events),
                "total": len(lines)}

    # ----- integrity -------------------------------------------------------

    def verify_session(self, session_id: str) -> dict:
        """Replay index against raw files: CRC per chunk + offset continuity.

        Robust to a missing/partial index or absent raw files (reported as
        problems, never as a raw exception). Also flags orphan raw files that
        the index no longer references.
        """
        session_dir = self._session_dir(session_id)
        index_path = session_dir / "index.jsonl"
        expected = {}  # file_seq -> next expected offset
        checked = bad = gaps = 0
        problems = []
        if not index_path.exists():
            return {"ok": False, "chunks_checked": 0, "gaps": 0, "bytes": 0,
                    "problems": [{"problem": "index.jsonl missing"}]}
        with open(index_path, encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, 1):
                try:
                    row = json.loads(line)
                except ValueError:
                    problems.append({"line": line_no, "problem": "index line unparseable"})
                    bad += 1
                    continue
                if not isinstance(row, dict):
                    problems.append({"line": line_no, "problem": "index line not an object"})
                    bad += 1
                    continue
                if "gap" in row or "resume" in row:
                    gaps += 1
                    continue
                if not all(k in row for k in ("f", "p", "n", "c")):
                    problems.append({"line": line_no, "problem": "index row missing fields"})
                    bad += 1
                    continue
                seq, pos, size, crc = row["f"], row["p"], row["n"], row["c"]
                if expected.get(seq, 0) != pos:
                    problems.append({"line": line_no, "problem": f"offset jump in file {seq}"})
                    bad += 1
                expected[seq] = pos + size
                try:
                    with open(session_dir / f"raw-{seq:03d}.bin", "rb") as raw:
                        raw.seek(pos)
                        blob = raw.read(size)
                except OSError as exc:
                    problems.append({"line": line_no, "problem": f"raw-{seq:03d}.bin unreadable: {exc}"})
                    bad += 1
                    continue
                checked += 1
                if len(blob) != size or zlib.crc32(blob) & 0xFFFFFFFF != crc:
                    problems.append({"line": line_no, "problem": "CRC mismatch or short read"})
                    bad += 1
        for seq, size_expected in expected.items():
            try:
                actual = (session_dir / f"raw-{seq:03d}.bin").stat().st_size
            except OSError:
                continue  # unreadable raw already reported at row level
            if actual != size_expected:
                problems.append({"file": f"raw-{seq:03d}.bin",
                                 "problem": f"file size {actual} != indexed {size_expected}"})
                bad += 1
        indexed_seqs = set(expected)
        for raw_file in session_dir.glob("raw-*.bin"):
            try:
                seq = int(raw_file.stem.split("-")[1])
            except (IndexError, ValueError):
                problems.append({"file": raw_file.name, "problem": "unparseable raw filename"})
                bad += 1
                continue
            if seq not in indexed_seqs:
                problems.append({"file": raw_file.name, "problem": "orphan raw file not in index"})
                bad += 1
        return {"ok": bad == 0, "chunks_checked": checked, "gaps": gaps,
                "bytes": sum(expected.values()), "problems": problems[:50]}
