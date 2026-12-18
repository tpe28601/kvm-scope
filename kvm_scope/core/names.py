"""Shared identifier validation for SUT ids and session names.

Single source of truth (the old duplicated regexes in storage/sut drifted).
Anchored with an explicit end pattern rather than `$` (Python's `$` also matches
a trailing newline, which would smuggle a bad id through), and Windows reserved
device names are rejected so open("CON.json") style crashes cannot happen.
"""

from __future__ import annotations

import re

from .errors import ToolError

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_RESERVED = {"con", "prn", "aux", "nul"}
_RESERVED_RE = re.compile(r"^(com|lpt)[0-9]+$")


def is_valid_sut_id(sut_id) -> bool:
    if not isinstance(sut_id, str) or not _ID_RE.fullmatch(sut_id):
        return False
    stem = sut_id.split(".")[0].lower()
    return not (stem in _RESERVED or _RESERVED_RE.match(stem))


def check_sut_id(sut_id) -> str:
    if not is_valid_sut_id(sut_id):
        raise ToolError("SUT_ID_INVALID",
                        "sut_id 只能包含字母、數字、. _ -，開頭為字母或數字，最長 64，"
                        "且不可為 Windows 保留名稱（CON/PRN/AUX/NUL/COMn/LPTn）。")
    return sut_id
