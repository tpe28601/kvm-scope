"""Query / analysis over stored capture sessions.

Raw bytes on disk are the source of truth; this module overlays a time axis
using the capture index and exposes token-safe views for MCP/CLI/Web:

    tail()        last N bytes + a cursor to poll only new data afterwards
    read_range()  bytes by global offset range OR by wall-clock time range
    search()      regex matches with timestamps + context, paginated
    stats()       line/byte totals and level counts (ERROR/WARNING/...)
    compare()     unified diff between two sessions
    export()      full TXT or JSON dump (path-limited to exports/)

Every read result is capped (bytes and match count) and carries a cursor, so
a caller can page through arbitrarily large logs without ever loading a whole
session into memory or an AI context.
"""

from __future__ import annotations

import bisect
import difflib
import json
import os
import re
import time

from .errors import ToolError

DEFAULT_LEVELS = {
    "error": r"\b(ERROR|ERR|FAIL|FAILED|ASSERT|PANIC|CRASH|BUG:)\b",
    "warning": r"\b(WARN|WARNING|DEPRECATED)\b",
    "info": r"\b(INFO|NOTICE)\b",
}
MAX_OUT_BYTES = 32 * 1024      # per read/search payload cap
MAX_MATCHES = 200


class SessionLog:
    """Random-access reader over a session's rotated raw files + index."""

    def __init__(self, storage, session_id):
        self.dir = storage._session_dir(session_id)
        self.session_id = session_id
        self._files: dict[int, object] = {}
        self._starts: list[int] = []   # chunk global start offsets (sorted)
        self._chunks: list[tuple] = []  # (gstart, f, p, n, ts)
        self.gaps: list[tuple] = []     # (gstart, ts, why)
        self.total = 0
        self._load()

    def _load(self):
        path = self.dir / "index.jsonl"
        if not path.exists():
            return
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if "gap" in row:
                    self.gaps.append((self.total, row.get("t"), row.get("why", "")))
                    continue
                if "resume" in row:
                    continue
                n = row["n"]
                self._chunks.append((self.total, row["f"], row["p"], n, row["t"]))
                self._starts.append(self.total)
                self.total += n

    def close(self):
        for fh in self._files.values():
            try:
                fh.close()
            except OSError:
                pass
        self._files.clear()

    def _fh(self, seq):
        fh = self._files.get(seq)
        if fh is None:
            fh = open(self.dir / f"raw-{seq:03d}.bin", "rb")
            self._files[seq] = fh
        return fh

    def read_bytes(self, start: int, length: int) -> bytes:
        if start >= self.total:
            return b""
        end = min(start + length, self.total)
        out = bytearray()
        idx = max(0, bisect.bisect_right(self._starts, start) - 1)
        for i in range(idx, len(self._chunks)):
            gstart, seq, pos, n, _ts = self._chunks[i]
            c_end = gstart + n
            if c_end <= start:
                continue
            if gstart >= end:
                break
            lo = max(start, gstart) - gstart
            hi = min(end, c_end) - gstart
            fh = self._fh(seq)
            fh.seek(pos + lo)
            out += fh.read(hi - lo)
        return bytes(out)

    def time_at(self, goffset: int):
        if not self._chunks:
            return None
        i = max(0, bisect.bisect_right(self._starts, goffset) - 1)
        return self._chunks[i][4]

    def gaps_between(self, start, end) -> list[dict]:
        return [{"goffset": g, "t": t, "why": why} for (g, t, why) in self.gaps
                if start <= g <= end]

    def decode_lines(self, data: bytes, base_offset: int):
        """Yield (goffset, ts, text) per line contained in the byte slice."""
        start = 0
        n = len(data)
        i = 0
        while i <= n:
            if i == n or data[i:i + 1] == b"\n":
                if i > start:
                    goff = base_offset + start
                    yield goff, self.time_at(goff), data[start:i].decode("utf-8", "replace")
                start = i + 1
            i += 1


def _clamp_bytes(limit):
    if limit is None:
        return MAX_OUT_BYTES
    return max(1, min(int(limit), MAX_OUT_BYTES))


def tail(storage, session_id, max_bytes=4096, after_cursor=0):
    log = SessionLog(storage, session_id)
    try:
        max_bytes = _clamp_bytes(max_bytes)
        start = max(int(after_cursor), 0)
        if start > log.total:
            start = log.total
        # Return up to max_bytes ending at current end.
        avail = log.total - start
        if avail <= 0:
            return {"text": "", "lines": [], "start": start, "cursor": start, "total": log.total,
                    "dropped": 0, "gaps": log.gaps_between(start, log.total)}
        read_start = max(start, log.total - max_bytes)
        data = log.read_bytes(read_start, log.total - read_start)
        lines = [(g, t, s) for (g, t, s) in log.decode_lines(data, read_start)]
        return {"text": "\n".join(s for *_r, s in lines),
                "lines": [{"goffset": g, "t_ms": t, "text": s} for (g, t, s) in lines],
                "start": read_start, "cursor": log.total, "total": log.total,
                "dropped": read_start - start,  # bytes trimmed to fit cap
                "gaps": log.gaps_between(read_start, log.total)}
    finally:
        log.close()


def read_range(storage, session_id, start=None, length=None, start_ms=None, end_ms=None,
               max_bytes=MAX_OUT_BYTES):
    log = SessionLog(storage, session_id)
    try:
        if start_ms is not None or end_ms is not None:
            lo, hi = _time_to_offsets(log, start_ms, end_ms)
        else:
            lo = int(start or 0)
            hi = lo + int(length) if length is not None else log.total
        lo = max(0, min(lo, log.total))
        hi = max(lo, min(hi, log.total))
        max_bytes = _clamp_bytes(max_bytes)
        capped = min(hi - lo, max_bytes)
        data = log.read_bytes(lo, capped)
        lines = [(g, t, s) for (g, t, s) in log.decode_lines(data, lo)]
        return {"lines": [{"goffset": g, "t_ms": t, "text": s} for (g, t, s) in lines],
                "text": "\n".join(s for *_r, s in lines),
                "start": lo, "end": lo + capped, "requested_end": hi,
                "truncated": (hi - lo) > capped, "total": log.total,
                "gaps": log.gaps_between(lo, lo + capped)}
    finally:
        log.close()


def _time_to_offsets(log, start_ms, end_ms):
    lo = 0
    hi = log.total
    if start_ms is not None:
        lo = next((g for (g, _s, _p, _n, t) in log._chunks if t >= int(start_ms)), log.total)
    if end_ms is not None:
        hi = next((g for (g, _s, _p, _n, t) in log._chunks if t > int(end_ms)), log.total)
    return lo, hi


def _decode_window(log, scan_from, window, line_max=4 << 20):
    """Decode complete lines from one read window.

    The window is trimmed back to the last newline (unless it reaches EOF) so
    a line split across windows is never half-counted or skipped: the leftover
    bytes are re-read by the next window. A line longer than the window is
    extended up to `line_max` bytes so a match spanning the window edge is
    still found in one piece.
    Returns (lines, next_scan_from).
    """
    data = log.read_bytes(scan_from, window)
    if not data:
        return [], scan_from
    cut = data.rfind(b"\n")
    while cut < 0 and scan_from + len(data) < log.total and len(data) < line_max:
        more = log.read_bytes(scan_from + len(data), window)
        if not more:
            break
        data += more
        cut = data.rfind(b"\n")
    if cut >= 0:
        data = data[:cut + 1]
    lines = [(g, t, s) for (g, t, s) in log.decode_lines(data, scan_from)]
    return lines, scan_from + len(data)


def search(storage, session_id, pattern, ignore_case=True, context_lines=0,
           max_matches=MAX_MATCHES, from_cursor=0, max_bytes=MAX_OUT_BYTES):
    try:
        rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ToolError("BAD_REGEX", f"regular expression 錯誤：{exc}")
    log = SessionLog(storage, session_id)
    try:
        max_matches = max(1, min(int(max_matches), MAX_MATCHES))
        scan_from = max(int(from_cursor), 0)
        step = _clamp_bytes(max_bytes)
        matches = []
        while scan_from < log.total and len(matches) < max_matches:
            window = step + (1 << 16)
            lines, next_from = _decode_window(log, scan_from, window)
            if next_from == scan_from:
                break
            for goff, ts, text in lines:
                if rx.search(text):
                    matches.append({"goffset": goff, "t_ms": ts, "text": text[:500]})
                    if len(matches) >= max_matches:
                        break
            scan_from = next_from
        # Resume at the start of the line after the last match: a cursor in the
        # middle of a line would produce fragment lines and duplicate matches.
        next_cursor = (_next_line_boundary(log, matches[-1]["goffset"])
                       if matches else log.total)
        return {"pattern": pattern, "match_count": len(matches), "matches": matches,
                "cursor": next_cursor, "has_more": next_cursor < log.total,
                "total": log.total}
    finally:
        log.close()


def _next_line_boundary(log, offset):
    if offset >= log.total:
        return log.total
    one = log.read_bytes(offset, 1)
    if one == b"\n":
        return offset + 1
    nxt = log.read_bytes(offset, 65536)
    nl = nxt.find(b"\n")
    return offset + nl + 1 if nl >= 0 else log.total


def stats(storage, session_id, levels=None, max_bytes=64 * 1024 * 1024):
    levels = levels or DEFAULT_LEVELS
    rxs = {name: re.compile(pat, re.IGNORECASE) for name, pat in levels.items()}
    log = SessionLog(storage, session_id)
    try:
        counts = {name: 0 for name in rxs}
        lines = 0
        step = 1 << 20
        cap = max(1, int(max_bytes))
        scan_from = 0
        scanned = 0
        while scan_from < log.total and scanned < cap:
            window = min(step, cap - scanned)
            chunk_lines, next_from = _decode_window(log, scan_from, window)
            if next_from == scan_from:
                break
            for _g, _t, text in chunk_lines:
                lines += 1
                for name, rx in rxs.items():
                    if rx.search(text):
                        counts[name] += 1
            scanned += next_from - scan_from
            scan_from = next_from
        first = log._chunks[0][4] if log._chunks else None
        last = log._chunks[-1][4] + 0 if log._chunks else None
        return {"session_id": session_id, "bytes": log.total, "lines": lines,
                "scanned_bytes": scanned, "truncated": scan_from < log.total,
                "levels": counts, "gaps": len(log.gaps),
                "first_ts_ms": first, "last_ts_ms": last}
    finally:
        log.close()


def compare(storage, session_a, session_b, max_lines=2000):
    max_lines = max(1, min(int(max_lines), 20000))
    a = _text_lines(storage, session_a, max_lines)
    b = _text_lines(storage, session_b, max_lines)
    diff = list(difflib.unified_diff(a["lines"], b["lines"],
                                     fromfile=a["session_id"], tofile=b["session_id"], lineterm=""))
    return {"a": session_a, "b": session_b,
            "a_lines": a["count"], "b_lines": b["count"],
            "identical": not diff, "diff": diff[:max_lines],
            "truncated": a["truncated"] or b["truncated"]}


def _text_lines(storage, session_id, max_lines):
    log = SessionLog(storage, session_id)
    try:
        lines, scan_from = [], 0
        truncated = False
        while scan_from < log.total and len(lines) < max_lines:
            chunk_lines, next_from = _decode_window(log, scan_from, 1 << 20)
            if next_from == scan_from:
                break
            for _g, _t, text in chunk_lines:
                lines.append(text)
                if len(lines) >= max_lines:
                    break
            scan_from = next_from
        truncated = scan_from < log.total and len(lines) >= max_lines
        return {"session_id": session_id, "lines": lines, "count": len(lines),
                "truncated": truncated}
    finally:
        log.close()


def export(storage, session_id, fmt="txt", out_name=None):
    if fmt not in ("txt", "json"):
        raise ToolError("INVALID_REQUEST", "匯出格式必須是 txt 或 json。")
    meta = storage.session_meta(session_id)
    exports_dir = os.path.abspath(os.path.join(str(storage.root), "exports"))
    os.makedirs(exports_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", out_name or f"{meta['sut_id']}_{session_id}")
    out_path = os.path.abspath(os.path.join(exports_dir, f"{stamp}_{safe}.{fmt}"))
    # Path guard: exports must stay under <root>/exports.
    if os.path.commonpath([out_path, exports_dir]) != exports_dir:
        raise ToolError("INVALID_REQUEST", "匯出檔名不合法。")
    log = SessionLog(storage, session_id)
    try:
        if fmt == "txt":
            with open(out_path, "wb") as fh:
                scan_from = 0
                while scan_from < log.total:
                    data = log.read_bytes(scan_from, 1 << 20)
                    if not data:
                        break
                    fh.write(data)
                    scan_from += len(data)
        else:
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write('{\n"meta": ' + json.dumps(meta, ensure_ascii=False) + ',\n"lines": [')
                first = True
                scan_from = 0
                while scan_from < log.total:
                    data = log.read_bytes(scan_from, 1 << 20)
                    if not data:
                        break
                    for goff, ts, text in log.decode_lines(data, scan_from):
                        if not first:
                            fh.write(",\n")
                        first = False
                        fh.write(json.dumps({"goffset": goff, "t_ms": ts, "text": text},
                                            ensure_ascii=False))
                    scan_from += len(data)
                fh.write("],\n\"gaps\": " + json.dumps(
                    [{"goffset": g, "t_ms": t, "why": w} for (g, t, w) in log.gaps]) + "\n}\n")
        return {"path": out_path, "format": fmt, "bytes": log.total,
                "sha256": _sha256(out_path)}
    finally:
        log.close()


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()
