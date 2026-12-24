"""Test cases: real screens kept with what was read from them.

A case is one screen, or several taken while scrolling one page. For every
frame the original JPEG is kept (never resized or encoded again) together with
the OCR read and the structure made from that same frame, and what was known
about the picture then: its number, age, whether it stood still. The operator
adds questions with the right answer; replay.py asks them again later.

    cases/<id>/case.json, frame-1.jpg, ...
    cases/runs/<id>.json                    results of replay.py

Screens can show serial numbers and company data. The folder is in the data
directory, never in the repo; it is left out of memory packages, no MCP tool
reads it, and it carries a .gitignore in case someone moves it into a work tree.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from .. import __version__
from .errors import ToolError
from .storage import _atomic_write, now_ms

FOLDER = "cases"
FORMAT = 1
MAX_FRAMES = 20
MAX_ANSWERS = 200
MAX_TEXT = 200
ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{6}")
README = ("這裡是 KVM Scope 的測試案例，畫面可能含機器序號和公司內容。\n"
          "請留在這台電腦，不要放進公開的 repo，也不要寄出去。\n")
# What a question is about, and why a screen cannot be answered.
ASKS = ("option", "focus", "page")
REASONS = ("not_setup", "boot_menu", "stalled", "unstable", "hidden", "missing_group", "ambiguous", "other")
FOCUS = ("yes", "no", "na")          # na: this kind of screen marks no focus (driven by the mouse)
SPLITS = ("", "dev", "val", "blind")
EVIDENCE_KINDS = ("group", "row", "page")
MAX_EVIDENCE = 8
READING = ("ocr.py", "ocr_worker.py", "screen.py", "bios_guard.py", "bios_nav.py", "replay.py", "readers.py")
STATE = ("seq", "captured_utc_ms", "frame_age_ms", "stalled", "stable", "width", "height", "ocr_mode")


def code_version():
    """The version with a short hash of the code that reads screens: between two
    releases the number stays the same while that code changes."""
    digest = hashlib.sha256()
    for name in READING:
        path = Path(__file__).with_name(name)
        if path.is_file():
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return f"{__version__}+{digest.hexdigest()[:8]}"


def new_id():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:6]


def _bad(message):
    return ToolError("INVALID_REQUEST", message)


def _text(value, field, limit=MAX_TEXT):
    if value is None:
        return ""
    if not isinstance(value, str) or "\0" in value or len(value) > limit:
        raise _bad(f"{field} 必須是 {limit} 字以內的文字。")
    return value.strip()


def _check_evidence(raw):
    if not isinstance(raw, list) or len(raw) > MAX_EVIDENCE:
        raise _bad(f"evidence 必須是最多 {MAX_EVIDENCE} 筆的清單。")
    out = []
    for item in raw:
        if not isinstance(item, dict) or item.get("kind") not in EVIDENCE_KINDS:
            raise _bad("evidence 的 kind 必須是 group、row 或 page。")
        frame = item.get("frame")
        box = item.get("box")
        if isinstance(frame, bool) or not isinstance(frame, int) or frame < 1:
            raise _bad("evidence 的 frame 必須是正整數。")
        if (not isinstance(box, list) or len(box) != 4
                or any(isinstance(v, bool) or not isinstance(v, int) for v in box)):
            raise _bad("evidence 的 box 必須是 4 個整數 [x, y, w, h]。")
        x, y, w, h = box
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise _bad("evidence 的 box 座標與寬高不合法。")
        out.append({"kind": item["kind"], "frame": frame, "box": [x, y, w, h]})
    return out


def check_answer(raw):
    """One question with its right answer, only the fields that belong to it."""
    if not isinstance(raw, dict):
        raise _bad("答案的格式不對。")
    ask, decision = raw.get("ask"), raw.get("decision")
    if ask not in ASKS:
        raise _bad("題目必須是 option、focus 或 page。")
    if decision not in ("read", "abstain"):
        raise _bad("答案必須是 read 或 abstain。")
    out = {"ask": ask, "decision": decision, "note": _text(raw.get("note"), "備註")}
    if raw.get("evidence") is not None:
        out["evidence"] = _check_evidence(raw["evidence"])
    if ask == "option":
        out["label"] = _text(raw.get("label"), "選項")
        out["group"] = _text(raw.get("group"), "群組")
        if not out["label"]:
            raise _bad("要填問的是哪一個選項。")
    if decision == "abstain":
        if raw.get("reason") not in REASONS:
            raise _bad("要選無法確認的原因。")
        return dict(out, reason=raw["reason"])
    out["page"] = _text(raw.get("page"), "頁面")
    if ask == "page":
        if not out["page"]:
            raise _bad("要填頁面名稱。")
        return out
    out["label"] = _text(raw.get("label"), "選項")
    if not out["label"]:
        raise _bad("要填選項名稱。")
    out["group"] = _text(raw.get("group"), "群組")
    out["value"] = _text(raw.get("value"), "目前值")
    out["focus"] = "yes" if ask == "focus" else raw.get("focus")
    if out["focus"] not in FOCUS:
        raise _bad("焦點必須是 yes、no 或 na。")
    return out


def _check_case(case, case_id):
    """Ensure a parsed case.json has the shape brief(), get() and replay expect."""
    if not isinstance(case, dict) or case.get("format") != FORMAT or case.get("id") != case_id:
        raise ValueError("header")
    if not isinstance(case.get("name"), str) or not isinstance(case.get("sut_id"), str):
        raise ValueError("meta")
    created = case.get("created_utc_ms")
    if isinstance(created, bool) or not isinstance(created, (int, float)):
        raise ValueError("created_utc_ms")
    frames = case.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("frames")
    for frame in frames:
        if not isinstance(frame, dict):
            raise ValueError("frame")
        if not isinstance(frame.get("sha256"), str) or not frame["sha256"]:
            raise ValueError("sha256")
        if not isinstance(frame.get("stalled"), bool) or not isinstance(frame.get("stable"), bool):
            raise ValueError("state")
        if not isinstance(frame.get("read"), dict):
            raise ValueError("read")
        screen = frame.get("screen")
        if not isinstance(screen, dict) or not isinstance(screen.get("kind"), str):
            raise ValueError("screen")
    answers = case.get("answers")
    if not isinstance(answers, list):
        raise ValueError("answers")
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get("id"), str) or not answer["id"]:
            raise ValueError("answer")
        if "pending" in answer and not isinstance(answer["pending"], bool):
            raise ValueError("pending")
        try:
            check_answer(answer)
        except ToolError as exc:
            raise ValueError("answer") from exc
    if "whole_page" in case and not isinstance(case["whole_page"], bool):
        raise ValueError("whole_page")
    if "split" in case and case["split"] not in SPLITS:
        raise ValueError("split")
    if "revision" in case:
        rev = case["revision"]
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise ValueError("revision")
    if "auto" in case:
        auto = case["auto"]
        if not isinstance(auto, dict) or (auto.get("error") is not None and not isinstance(auto["error"], dict)):
            raise ValueError("auto")


class CaseStore:
    def __init__(self, root):
        self.dir = Path(root) / FOLDER
        self.runs_dir = self.dir / "runs"
        self._lock = threading.RLock()
        self.auto_lock = threading.Lock()

    def _folder(self):
        """Made at the first save, with the warning in it."""
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        for name, text in ((".gitignore", "*\n"), ("README.txt", README)):
            if not (self.dir / name).exists():
                (self.dir / name).write_text(text, encoding="utf-8")

    def _path(self, case_id):
        if not isinstance(case_id, str) or not ID.fullmatch(case_id) or not (self.dir / case_id / "case.json").is_file():
            raise ToolError("CASE_NOT_FOUND", "找不到這個測試案例，可能已經刪除。", 404)
        return self.dir / case_id

    def _load(self, folder):
        try:
            case = json.loads((folder / "case.json").read_text(encoding="utf-8"))
            _check_case(case, folder.name)
            case.setdefault("revision", 1)
            case.setdefault("split", "")
            return case
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ToolError("CASE_DAMAGED", f"測試案例 {folder.name} 讀不出來（{exc}）。", 422) from exc

    # ----- cases ---------------------------------------------------------------
    def save(self, screen, read, jpeg, version, case_id=None, name="", sut_id=""):
        """Keep one frame: a new case, or the next picture of a scrolled page."""
        name, sut_id = _text(name, "名稱"), _text(sut_id, "SUT")
        with self._lock:
            if case_id:
                folder = self._path(case_id)
                case = self._load(folder)
                if len(case["frames"]) >= MAX_FRAMES:
                    raise ToolError("CASE_FULL", f"一個案例最多 {MAX_FRAMES} 張畫面。", 409)
                if case["frames"][-1]["seq"] == screen["seq"]:
                    raise ToolError("SAME_FRAME", "這張畫面已經在案例裡了，先捲動再加下一張。", 409)
            else:
                case = self._new(name or screen.get("page") or screen["kind"], sut_id)
                folder = self.dir / case["id"]
            self._write(folder, case, [(screen, read, jpeg)], version)
            return self.brief(case)

    def save_page(self, shots, version, name, sut_id, auto, answers):
        """A whole page at once, made while the BIOS map was built (page_cases.py).
        ``shots``: (screen, read, jpeg) in order; the answers wait for the operator."""
        with self._lock:
            case = self._new(name, sut_id)
            case["auto"] = auto
            case["answers"] = [dict(check_answer(a), id=uuid.uuid4().hex[:8], pending=True) for a in answers]
            self._write(self.dir / case["id"], case, shots, version)
            return case["id"]

    @staticmethod
    def _new(name, sut_id):
        return {"format": FORMAT, "id": new_id(), "name": name, "sut_id": sut_id,
                "created_utc_ms": now_ms(), "revision": 1, "whole_page": False, "split": "",
                "frames": [], "answers": []}

    def _write(self, folder, case, shots, version):
        """Add the pictures, then case.json. On failure remove files written in this call."""
        fresh = not folder.exists()
        before = len(case["frames"])
        written = []
        try:
            self._folder()
            folder.mkdir(exist_ok=True)
            for screen, read, jpeg in shots:
                file = f"frame-{len(case['frames']) + 1}.jpg"
                target = folder / file
                target.write_bytes(jpeg)
                written.append(target)
                case["frames"].append({k: screen.get(k) for k in STATE} | {
                    "file": file, "sha256": hashlib.sha256(jpeg).hexdigest(), "tool_version": version,
                    "read": read, "screen": screen})
            if not fresh:
                case["revision"] = case.get("revision", 1) + 1
            _atomic_write(folder / "case.json", case)
        except OSError as exc:
            del case["frames"][before:]
            if fresh:
                shutil.rmtree(folder, ignore_errors=True)
            else:
                for path in written:
                    path.unlink(missing_ok=True)
            raise ToolError("CASE_NOT_SAVED", f"測試案例沒有存成：{exc}", 500) from exc

    @staticmethod
    def brief(case):
        first = case["frames"][0]
        return {k: case[k] for k in ("id", "name", "sut_id", "created_utc_ms")} | {
            "revision": case.get("revision", 1),
            "frames": len(case["frames"]), "kind": first["screen"]["kind"], "page": first["screen"].get("page"),
            "answers": sum(not a.get("pending") for a in case["answers"]),
            "pending": sum(bool(a.get("pending")) for a in case["answers"]),
            "whole_page": bool(case.get("whole_page", False)),
            "split": case.get("split", ""),
            "auto": "auto" in case, "error": case.get("auto", {}).get("error"),
            "not_steady": any(f["stalled"] or not f["stable"] for f in case["frames"])}

    def list(self):
        out = []
        for folder in sorted(self.dir.glob("*"), reverse=True) if self.dir.is_dir() else []:
            if not ID.fullmatch(folder.name) or not (folder / "case.json").is_file():
                continue
            try:
                out.append(self.brief(self._load(folder)))
            except ToolError as exc:
                out.append({"id": folder.name, "name": folder.name, "damaged": exc.message})
        return out

    def get(self, case_id):
        """A case without the raw OCR reads, for the page."""
        case = self._load(self._path(case_id))
        for frame in case["frames"]:
            frame.pop("read")
        return case

    def auto_cases(self):
        """[(id, auto)] of the cases made while building a map."""
        out = []
        for c in self.list():
            if c.get("auto"):
                try:
                    full = self.full(c["id"])
                    out.append((c["id"], {"sut_id": full.get("sut_id", "")} | full["auto"]))
                except ToolError:
                    continue
        return out

    def drop_untouched(self, case_id):
        """Remove a case nobody has worked on; False when somebody has meanwhile."""
        with self._lock:
            try:
                folder = self._path(case_id)
                if self._load(folder).get("auto", {}).get("touched", True):
                    return False
                shutil.rmtree(folder)
            except (ToolError, OSError):
                return False
            return True

    def full(self, case_id):
        return self._load(self._path(case_id))

    def frame(self, case_id, number, case=None):
        """The stored bytes; an error when they are not the ones saved."""
        folder = self._path(case_id)
        case = case or self._load(folder)
        if not 1 <= number <= len(case["frames"]):
            raise ToolError("CASE_NOT_FOUND", "這個案例沒有這張畫面。", 404)
        frame = case["frames"][number - 1]
        try:
            data = (folder / f"frame-{number}.jpg").read_bytes()
        except OSError as exc:
            raise ToolError("CASE_DAMAGED", f"第 {number} 張畫面讀不出來。", 422) from exc
        if hashlib.sha256(data).hexdigest() != frame["sha256"]:
            raise ToolError("CASE_DAMAGED", f"第 {number} 張畫面和存檔時不同，不能用來評分。", 422)
        return data

    def update(self, case_id, name=None, answers=None, whole_page=None, revision=None, split=None):
        """Rename, or replace the list of questions. An answer keeps its id."""
        with self._lock:
            folder = self._path(case_id)
            case = self._load(folder)
            if revision is not None and revision != case["revision"]:
                raise ToolError("CASE_CONFLICT", "這個案例剛才在別的視窗改過了，請重新載入後再存。", 409)
            if name is not None:
                case["name"] = _text(name, "名稱") or case["name"]
            if answers is not None:
                if not isinstance(answers, list) or len(answers) > MAX_ANSWERS:
                    raise _bad(f"一個案例最多 {MAX_ANSWERS} 題。")
                known, new = {a["id"] for a in case["answers"]}, []
                for raw in answers:
                    answer = check_answer(raw)
                    keep = raw.get("id") in known and raw["id"] not in {a["id"] for a in new}
                    if raw.get("pending") is True:
                        answer["pending"] = True        # read by the tool, not looked at yet
                    new.append(dict(answer, id=raw["id"] if keep else uuid.uuid4().hex[:8]))
                case["answers"] = new
                if any(a.get("pending") for a in new):
                    case["whole_page"] = False
            if whole_page is not None:
                if not isinstance(whole_page, bool):
                    raise _bad("whole_page 必須是布林值。")
                if whole_page and any(a.get("pending") for a in case["answers"]):
                    raise _bad("還有待確認的題目，請先逐題確認並補上漏讀的選項。")
                case["whole_page"] = whole_page
            if split is not None:
                if split not in SPLITS:
                    raise _bad("split 必須是空字串、dev、val 或 blind。")
                case["split"] = split
            if "auto" in case:
                case["auto"]["touched"] = True          # the operator worked on it: never replaced
            case["revision"] += 1
            _atomic_write(folder / "case.json", case)
        return self.get(case_id)

    def delete(self, case_id):
        with self._lock:
            shutil.rmtree(self._path(case_id))
        return {"deleted": case_id}

    # ----- results of replays ----------------------------------------------------
    def save_run(self, run):
        with self._lock:
            self._folder()
            _atomic_write(self.runs_dir / f"{run['id']}.json", run)

    def _run_path(self, run_id):
        path = self.runs_dir / f"{run_id}.json"
        if not isinstance(run_id, str) or not ID.fullmatch(run_id) or not path.is_file():
            raise ToolError("RUN_NOT_FOUND", "找不到這次評分的結果。", 404)
        return path

    def run(self, run_id):
        try:
            data = json.loads(self._run_path(run_id).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("run")
            return data
        except (OSError, ValueError) as exc:
            raise ToolError("RUN_DAMAGED", f"評分結果讀不出來：{exc}", 422) from exc

    def runs(self):
        out = []
        for path in sorted(self.runs_dir.glob("*.json"), reverse=True) if self.runs_dir.is_dir() else []:
            if ID.fullmatch(path.stem):
                try:
                    run = self.run(path.stem)
                    out.append({k: run[k] for k in ("id", "created_utc_ms", "reader", "summary")})
                except (ToolError, KeyError, TypeError):
                    continue
        return out

    def delete_run(self, run_id):
        self._run_path(run_id).unlink()
        return {"deleted": run_id}
