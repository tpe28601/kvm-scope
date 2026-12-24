"""Ask the saved test cases again and score the answers.

Works on the files of cases.py alone: no capture card, keyboard, mouse or
setting is touched. The answer is what the BIOS actions would conclude from the
same screens: they give no answer on a screen that is no Setup, stands still
without new frames, is still changing, or shows the option twice.

A reader turns a case into screens; three come from KVM Scope itself:

    ocr      read the stored pictures again, then the rules (screen.py, bios_nav.py)
    rules    the stored OCR read, only the rules again (no OCR needed)
    saved    what was made of the screen when it was saved

Another way of reading only has to fill ``got`` (see answer()) for each question;
score() and compare() do not care where it came from.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics

from . import screen
from .bios_nav import PageRows, find, find_option, groups_of, page_names, same, same_page, squash
from .cases import SPLITS, code_version, new_id
from .errors import ToolError
from .readers import HYBRID_REASONS
from .storage import now_ms

MODES = ("ocr", "rules", "saved", "model", "hybrid")
FIELDS = ("page", "group", "label", "value", "focus")
SURE = 0.5                   # below this confidence read_screen's caller is told to look for itself


def _steady(screens):
    """The reason these screens are not read at all, or None."""
    for s in screens:
        if s.get("kind") == "boot_menu":
            return "boot_menu"
        if s.get("kind") != "bios":
            return "not_setup"
        if s.get("stalled"):
            return "stalled"
        if not s.get("stable", True):
            return "unstable"
        if s.get("confidence", 1) < SURE:
            return "unsure"
    pages = [s.get("page") for s in screens]
    if not all(pages):
        return "no_page"
    names = next((page_names(s) for s in screens if page_names(s)), [])
    if any(not same_page(pages[0], p, page_names(s) or names) for s, p in zip(screens[1:], pages[1:])):
        return "page_changed"
    return None


def _joined(screens):
    """The rows of all screens put together, and which of them have the focus on the last."""
    if len(screens) == 1:
        rows = screens[0].get("options") or []
        return rows, {k for k, o in enumerate(rows) if o.get("focused")}, False
    page, at = PageRows(), []
    for s in screens:
        at = page.add(s.get("options") or [], s.get("spots"))
    last = screens[-1].get("options") or []
    return page.rows, {at[k] for k, o in enumerate(last) if o.get("focused")}, page.doubt


def answer(screens, question):
    """{"decision": "read", page, group, label, value, focus} or
    {"decision": "abstain", "reason", "page", "seen"?}: ``seen`` tells whether an
    option not found is there under another heading (group) or not at all (label)."""
    page = screens[-1].get("page")
    why = _steady(screens)
    if why:
        return {"decision": "abstain", "reason": why, "page": page}
    if question["ask"] == "page":
        return {"decision": "read", "page": page}
    rows, focused, doubt = _joined(screens)
    groups = groups_of(rows)
    if question["ask"] == "focus":
        hits, seen = sorted(focused), None
        if not hits:
            return {"decision": "abstain", "reason": "no_focus", "page": page}
    else:
        label, group = question["label"], question.get("group")
        hits = [k for k in find_option(f"{group} > {label}" if group else label, rows, groups)
                if rows[k].get("kind") != "section"]
        seen = "group" if find(label, [o["label"] for o in rows]) else "label"
        if not hits:
            return {"decision": "abstain", "reason": "not_found", "page": page, "seen": seen}
    if len(hits) > 1:
        return {"decision": "abstain", "reason": "ambiguous", "page": page, "seen": seen}
    if doubt:
        return {"decision": "abstain", "reason": "doubt", "page": page, "seen": seen}
    k = hits[0]
    return {"decision": "read", "page": page, "group": groups[k], "label": rows[k]["label"],
            "value": rows[k].get("value"), "focus": "yes" if k in focused else "no"}


def _reason_ok(want, got):
    """Does an abstain reason match the right answer's reason?"""
    have = got.get("reason")
    if not have or have in ("timeout", "truncated", "bad_output", "too_large"):
        return False
    if want == "other":
        return True
    if want == "missing_group":
        return have in ("missing_group", "doubt") or (have == "not_found" and got.get("seen") == "group")
    if want == "hidden":
        return have in ("hidden", "not_found", "no_focus", "no_page", "unsure", "doubt")
    return have == want


def score(right, got):
    """{"ok", "outcome", "wrong": [fields], "near": [fields read with a small slip]}

    outcome: right / wrong (another answer or wrong abstain reason) / refused
    (it could be read, but no answer was given) / overclaimed (an answer where
    none can be known)."""
    out = {"ok": False, "outcome": "wrong", "wrong": [], "near": []}
    if right["decision"] == "abstain":
        if got["decision"] != "abstain":
            return dict(out, outcome="overclaimed")
        if not _reason_ok(right.get("reason"), got):
            return dict(out, outcome="wrong", wrong=["reason"])
        return dict(out, ok=True, outcome="right")
    for field in FIELDS:
        if field not in right or field == "focus" and right[field] == "na":
            continue
        if field == "page" and not right[field]:
            continue                                # not filled in: not asked
        want, have = right[field] or "", got.get(field) or ""
        if got["decision"] == "abstain" and field != "page":
            continue
        if not want and not have or squash(want) == squash(have):
            continue
        alike = same_page(want, have) if field == "page" else same(want, have)
        out["near" if want and have and alike else "wrong"].append(field)
    if got["decision"] == "abstain":
        if got.get("seen"):
            out["wrong"].append(got["seen"])
        return dict(out, outcome="refused")
    ok = not out["wrong"]
    return dict(out, ok=ok, outcome="right" if ok else "wrong")


def extra_rows(screens, rights, rows_override=None):
    """For a case marked whole_page, return penalty records for read option rows
    that match no confirmed option answer."""
    if rows_override is not None:
        if any(s.get("stalled") or not s.get("stable", True) for s in screens):
            return []
        rows = list(rows_override)
        groups = [o.get("group") or None for o in rows]
        focused = {k for k, o in enumerate(rows) if o.get("focused") or o.get("focus") == "yes"}
    else:
        if _steady(screens) is not None:
            return []
        rows, focused, doubt = _joined(screens)
        if doubt:
            return []
        groups = groups_of(rows)
    used = {k for k, o in enumerate(rows) if o.get("kind") == "section"}
    known = [a for a in rights if not a.get("pending") and a["ask"] == "option" and a["decision"] == "read"]
    for right in known:
        label, group = right["label"], right.get("group")
        hits = [k for k in find_option(f"{group} > {label}" if group else label, rows, groups) if k not in used]
        if hits:
            used.add(hits[0])
    page = screens[-1].get("page") or ""
    out = []
    for k, row in enumerate(rows):
        if k in used:
            continue
        group = groups[k] or ""
        idx = len(out) + 1
        out.append({
            "answer_id": f"extra:{idx}",
            "right": {"ask": "option", "decision": "abstain", "label": row["label"], "group": group, "reason": "extra"},
            "got": {"decision": "read", "page": page, "group": group, "label": row["label"],
                    "value": row.get("value") or "", "focus": "yes" if k in focused else "no"},
            "ok": False, "outcome": "extra", "wrong": ["label"], "near": [],
        })
    return out


def _count(results):
    read = [r for r in results if r["right"]["decision"] == "read"]
    stop = [r for r in results if r["right"]["decision"] == "abstain" and r["outcome"] != "extra"]
    return {"questions": len(results), "ok": sum(r["ok"] for r in results),
            "readable": {"total": len(read), "ok": sum(r["ok"] for r in read),
                         "refused": sum(r["outcome"] == "refused" for r in read),
                         "wrong": sum(r["outcome"] == "wrong" for r in read)},
            "unreadable": {"total": len(stop), "ok": sum(r["ok"] for r in stop),
                           "overclaimed": sum(r["outcome"] == "overclaimed" for r in stop),
                           "wrong_reason": sum(r["outcome"] == "wrong" for r in stop)},
            "fields": {f: sum(f in r["wrong"] for r in read) for f in FIELDS},
            "missed": sum(r["outcome"] == "refused" and r["got"].get("reason") == "not_found" for r in read),
            "extra": sum(r["outcome"] == "extra" for r in results),
            "near": sum(bool(r["near"]) for r in results)}


def _p95(times):
    ordered = sorted(times)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx])


def summary(results, errors, blind_skipped=0, hybrid=None):
    """Whole answers right, over all, and single pictures apart from scrolled pages."""
    times = [r["ms"] for r in {r["case_id"]: r for r in results}.values() if r.get("ms") is not None]
    out = _count(results) | {"screens": len({r["case_id"] for r in results}),
                             "single": _count([r for r in results if r["frames"] == 1]),
                             "scrolled": _count([r for r in results if r["frames"] > 1]),
                             "errors": len(errors),
                             "blind_skipped": blind_skipped,
                             "ms": round(statistics.median(times)) if times else None,
                             "p95_ms": _p95(times) if times else None}
    if hybrid is not None:
        out["hybrid"] = hybrid
    return out


def fingerprint(right, frames=()):
    """Changes when the question, its right answer or the input frames changed (not the note)."""
    payload = {
        "answer": {k: v for k, v in right.items() if k not in ("id", "note")},
        "frames": [[f["sha256"], bool(f.get("stalled")), bool(f.get("stable", True))] for f in frames],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def _screens(store, case, mode, read):
    """(screens, ms) of a case; the state of the capture always comes from the file."""
    out, spent = [], 0
    for number, frame in enumerate(case["frames"], 1):
        jpeg = store.frame(case["id"], number, case)       # also checks that it is the saved picture
        if mode == "saved":
            s = frame["screen"]
        else:
            got = read(jpeg) if mode == "ocr" else frame["read"]
            spent += got.get("ms", 0) if mode == "ocr" else 0
            s = screen.parse(got)
        out.append(dict(s, stalled=frame["stalled"], stable=frame["stable"]))
    return out, spent if mode == "ocr" else None


def _vlm_frames(store, case):
    """Validated JPEG bytes and capture state for a VLM reader."""
    out = []
    for number, frame in enumerate(case["frames"], 1):
        jpeg = store.frame(case["id"], number, case)       # verifies sha256 matches saved picture
        scr = frame["screen"]
        out.append({
            "jpeg": jpeg,
            "sha256": frame["sha256"],
            "stalled": frame["stalled"],
            "stable": frame["stable"],
            "width": frame.get("width") or scr.get("width") or 0,
            "height": frame.get("height") or scr.get("height") or 0,
            "pointer": bool(scr.get("pointer")),
        })
    return out


def run(store, mode, read=None, cancelled=lambda: False, progress=lambda done, total: None, vlm=None, split=None):
    """Score every matching case that has confirmed questions and keep the result. None when cancelled."""
    if mode not in MODES:
        raise ToolError("INVALID_REQUEST", "評分方式必須是 ocr、rules、saved、model 或 hybrid。")
    if mode in ("model", "hybrid") and vlm is None:
        raise ToolError("INVALID_REQUEST", "缺少本機視覺模型讀取器。")
    if split is not None and split not in SPLITS:
        raise ToolError("INVALID_REQUEST", "分組必須是空字串、dev、val 或 blind。")
    if mode in ("model", "hybrid") and hasattr(vlm, "ensure"):
        vlm.ensure()
    listed = store.list()
    errors = [{"case_id": c["id"], "name": c["name"], "error": c["damaged"]} for c in listed if "damaged" in c]
    blind_skipped = 0
    ids = []
    for c in listed:
        if not c.get("answers"):
            continue
        c_split = c.get("split") or ""
        if split in (None, ""):
            if c_split == "blind":
                blind_skipped += 1
                continue
        elif c_split != split:
            continue
        ids.append(c["id"])
    if not ids:
        msg = ("目前的案例都是盲測封存，預設不跑；請選「盲測封存」分組再執行。"
               if blind_skipped else "還沒有符合條件且確認過答案的案例，先在「測試案例」標好或確認答案。")
        raise ToolError("NO_ANSWERS", msg, 409)
    results = []
    hybrid_stats = {"model_calls": 0, "helped": 0, "hurt": 0} if mode == "hybrid" else None
    for done, case_id in enumerate(ids):
        if cancelled():
            return None
        progress(done, len(ids))
        try:
            case = store.full(case_id)
            confirmed = [r for r in case["answers"] if not r.get("pending")]
            frame_hashes = [f["sha256"] for f in case["frames"]]
            if mode == "model":
                vframes = _vlm_frames(store, case)
                vlm_out = vlm.answer_case(vframes, confirmed, whole_page=bool(case.get("whole_page")))
                ms = vlm_out["ms"]
                for right in confirmed:
                    got = vlm_out["answers"][right["id"]]
                    results.append({"case_id": case_id, "answer_id": right["id"], "name": case["name"],
                                    "frames": len(vframes), "frames_sha256": frame_hashes, "right": right,
                                    "fingerprint": fingerprint(right, case["frames"]), "got": got,
                                    "ms": ms, "model_used": vlm_out["model_used"]} | score(right, got))
                if case.get("whole_page") and vlm_out["options"] is not None:
                    state_screens = [{"kind": "bios", "page": vlm_out["page"], "stalled": f["stalled"],
                                      "stable": f["stable"]} for f in case["frames"]]
                    for item in extra_rows(state_screens, case["answers"], rows_override=vlm_out["options"]):
                        results.append({"case_id": case_id, "name": case["name"], "frames": len(vframes),
                                        "frames_sha256": frame_hashes, "fingerprint": "", "ms": ms} | item)
                continue
            screens, ms = _screens(store, case, "rules" if mode == "hybrid" else mode, read)
            if mode == "hybrid":
                base_answers = {r["id"]: answer(screens, r) for r in confirmed}
                hard = [r for r in confirmed
                        if base_answers[r["id"]]["decision"] == "abstain"
                        and base_answers[r["id"]].get("reason") in HYBRID_REASONS]
                vlm_out = None
                if hard:
                    vframes = _vlm_frames(store, case)
                    need_whole = bool(case.get("whole_page") and _steady(screens) is not None)
                    vlm_out = vlm.answer_case(vframes, hard, whole_page=need_whole)
                    if vlm_out["model_used"]:
                        hybrid_stats["model_calls"] += 1
                    ms = vlm_out["ms"]
                for right in confirmed:
                    base_got = base_answers[right["id"]]
                    base_sc = score(right, base_got)
                    used = False
                    if vlm_out is not None and right["id"] in vlm_out["answers"]:
                        got = vlm_out["answers"][right["id"]]
                        used = bool(vlm_out["model_used"])
                    else:
                        got = base_got
                    final_sc = score(right, got)
                    if used:
                        if not base_sc["ok"] and final_sc["ok"]:
                            hybrid_stats["helped"] += 1
                        elif base_sc["ok"] and not final_sc["ok"]:
                            hybrid_stats["hurt"] += 1
                    results.append({"case_id": case_id, "answer_id": right["id"], "name": case["name"],
                                    "frames": len(screens), "frames_sha256": frame_hashes, "right": right,
                                    "fingerprint": fingerprint(right, case["frames"]), "got": got,
                                    "baseline_got": base_got, "model_used": used, "ms": ms} | final_sc)
                if case.get("whole_page"):
                    override = vlm_out["options"] if vlm_out is not None else None
                    for item in extra_rows(screens, case["answers"], rows_override=override):
                        results.append({"case_id": case_id, "name": case["name"], "frames": len(screens),
                                        "frames_sha256": frame_hashes, "fingerprint": "", "ms": ms} | item)
                continue
        except ToolError as exc:
            if exc.code == "CASE_NOT_FOUND":
                continue                            # deleted meanwhile
            if exc.code != "CASE_DAMAGED":
                raise                               # OCR does not work: no result is better than half of one
            errors.append({"case_id": case_id, "name": case_id, "error": exc.message})
            continue
        for right in confirmed:
            got = answer(screens, right)
            results.append({"case_id": case_id, "answer_id": right["id"], "name": case["name"], "frames": len(screens),
                            "frames_sha256": frame_hashes, "right": right, "fingerprint": fingerprint(right, case["frames"]),
                            "got": got, "ms": ms} | score(right, got))
        if case.get("whole_page"):
            for item in extra_rows(screens, case["answers"]):
                results.append({"case_id": case_id, "name": case["name"], "frames": len(screens),
                                "frames_sha256": frame_hashes, "fingerprint": "", "ms": ms} | item)
    if cancelled():
        return None
    reader_info = (dict(vlm.info(), mode=mode) if mode in ("model", "hybrid")
                   else {"name": "kvm-scope", "mode": mode, "version": code_version()})
    out = {"format": 1, "id": new_id(), "created_utc_ms": now_ms(),
           "reader": reader_info,
           "split": split or "",
           "summary": summary(results, errors, blind_skipped=blind_skipped, hybrid=hybrid_stats),
           "results": results, "errors": errors}
    store.save_run(out)
    progress(len(ids), len(ids))
    return out


def compare(old, new):
    """What changed between two results. Only questions both have with the same right
    answer count; ``skipped`` says how many do not."""
    a, b = ({(r["case_id"], r["answer_id"]): r for r in run["results"] if r.get("outcome") != "extra"}
            for run in (old, new))
    both = [k for k in b if k in a and a[k]["fingerprint"] == b[k]["fingerprint"]]

    def item(k):
        return {"case_id": k[0], "answer_id": k[1], "name": b[k]["name"], "right": b[k]["right"],
                "old": a[k]["got"], "new": b[k]["got"], "old_outcome": a[k]["outcome"], "outcome": b[k]["outcome"]}
    return {"old": old["id"], "new": new["id"], "same_questions": len(both),
            "old_ok": sum(a[k]["ok"] for k in both), "new_ok": sum(b[k]["ok"] for k in both),
            "old_extra": sum(r.get("outcome") == "extra" for r in old["results"]),
            "new_extra": sum(r.get("outcome") == "extra" for r in new["results"]),
            "worse": [item(k) for k in both if a[k]["ok"] and not b[k]["ok"]],
            "better": [item(k) for k in both if b[k]["ok"] and not a[k]["ok"]],
            "still_wrong": [item(k) for k in both if not a[k]["ok"] and not b[k]["ok"]],
            "skipped": {"edited": sum(k in a and k not in both for k in b),
                        "only_old": sum(k not in b for k in a), "only_new": sum(k not in a for k in b)}}
