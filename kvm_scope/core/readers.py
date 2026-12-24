"""Local vision-language model reader (e.g. Strata + Qwen3.8) for test cases.

Runs offline against a local OpenAI-compatible HTTP endpoint bound to loopback
(127.0.0.1 / localhost / ::1) only. System proxies, redirects and remote hosts
are refused so real SUT screens never leave this PC. Only Python's standard
library is used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .cases import EVIDENCE_KINDS, FOCUS, MAX_EVIDENCE, code_version
from .errors import ToolError
from .storage import _atomic_write

FILE = "case_model.json"
DEFAULT_URL = "http://127.0.0.1:8080/v1"
EFFORTS = ("off", "low", "medium", "")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_BODY_BYTES = 9 * 1024 * 1024          # stay below Strata's 12 MiB gateway cap
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
HYBRID_REASONS = ("ambiguous", "not_found", "no_focus", "unsure", "no_page", "doubt")
MIN_TIMEOUT_SEC = 1
MAX_TIMEOUT_SEC = 120
QUESTION_BATCH_SIZE = 20
MAX_TOKENS_CAP = 8192

_PROMPT_RULES = (
    "規則：\n"
    "1. ask=page：回答目前頁面標題，只需回 {\"decision\": \"read\", \"page\": \"...\"}。\n"
    "2. ask=focus：回答畫面上正在反白（或有焦點框）的選項列（page、group、label、value、focus=\"yes\"）；無反白或滑鼠介面請回 abstain。\n"
    "3. ask=option：依題目給的 group 與 label 找出該選項，回答 page、group、label、value、focus（yes|no|na）。\n"
    "4. 同名選項（例如不同連接埠都有 Status）必須寫出上方的群組標題；看不到群組標題時回 abstain 且 reason 設為 missing_group。\n"
    "5. 用滑鼠操作的圖形 BIOS 沒有反白列，focus 請填 na。\n"
    "6. 若不是 BIOS Setup 或無法確定，回 abstain 並填原因。"
)
SYSTEM_PROMPT_ANSWERS = (
    "你是 BIOS Setup 畫面判讀器。只根據附上的截圖回答，絕不猜測畫面外或被遮住的內容。\n"
    "只回答 questions 裡指定的題目，不要輸出 options 或未詢問的選項。\n"
    "請只輸出一個 JSON 物件，格式如下：\n"
    "{\n"
    '  "page": "頁面標題，看不清留空",\n'
    '  "answers": {\n'
    '    "<題目 id>": {"decision": "read", "page": "...", "group": "...", "label": "...", "value": "...", "focus": "yes|no|na"}\n'
    '    或 {"decision": "abstain", "reason": "not_setup|boot_menu|hidden|missing_group|ambiguous|other"}\n'
    "  }\n"
    "}\n" + _PROMPT_RULES
)
SYSTEM_PROMPT_OPTIONS = (
    "你是 BIOS Setup 畫面判讀器。只根據附上的截圖列出畫面上看得到的全部選項，絕不猜測畫面外或被遮住的內容。\n"
    "請只輸出一個 JSON 物件，格式如下：\n"
    "{\n"
    '  "page": "頁面標題，看不清留空",\n'
    '  "options": [{"group": "群組標題或空字串", "label": "選項名稱", "value": "目前顯示值", "focus": "yes|no|na"}]\n'
    "}\n"
    "規則：\n"
    "1. 同名選項必須填寫上方的群組標題。\n"
    "2. 用滑鼠操作的圖形 BIOS 沒有反白列，focus 請填 na。\n"
    "3. 若不是 BIOS Setup 或無法確定，options 請回空陣列。"
)
SYSTEM_PROMPT_WHOLE_PAGE = (
    "你是 BIOS Setup 畫面判讀器。只根據附上的截圖回答，絕不猜測畫面外或被遮住的內容。\n"
    "這是整頁案例，請同時列出畫面上全部看得到的選項與 questions 指定的每題答案。\n"
    "請只輸出一個 JSON 物件，格式如下：\n"
    "{\n"
    '  "page": "頁面標題，看不清留空",\n'
    '  "options": [{"group": "群組標題或空字串", "label": "選項名稱", "value": "目前顯示值", "focus": "yes|no|na"}],\n'
    '  "answers": {\n'
    '    "<題目 id>": {"decision": "read", "page": "...", "group": "...", "label": "...", "value": "...", "focus": "yes|no|na"}\n'
    '    或 {"decision": "abstain", "reason": "not_setup|boot_menu|hidden|missing_group|ambiguous|other"}\n'
    "  }\n"
    "}\n" + _PROMPT_RULES
)
PROMPT_HASH = hashlib.sha256(
    "\n---\n".join((SYSTEM_PROMPT_ANSWERS, SYSTEM_PROMPT_OPTIONS, SYSTEM_PROMPT_WHOLE_PAGE)).encode("utf-8")
).hexdigest()[:12]
THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S | re.I)
_CASE_ABSTAIN_CODES = {
    "MODEL_TIMEOUT": "timeout",
    "MODEL_TRUNCATED": "truncated",
    "BAD_OUTPUT": "bad_output",
}


def _system_prompt(include_options, has_questions):
    if include_options:
        return SYSTEM_PROMPT_WHOLE_PAGE if has_questions else SYSTEM_PROMPT_OPTIONS
    return SYSTEM_PROMPT_ANSWERS


def _max_tokens(num_questions, include_options):
    tokens = 512 + 128 * max(0, num_questions)
    if include_options:
        tokens += 6144 if num_questions == 0 else 4096
    return max(1024, min(MAX_TOKENS_CAP, tokens))


def check_local_url(base_url):
    """Allow only loopback HTTP(S) URLs with no credentials, query or fragment."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ToolError("FORBIDDEN_ENDPOINT", "模型位址不能是空的。", 400)
    raw = base_url.strip()
    if any(ch.isspace() or ch == "\0" for ch in raw):
        raise ToolError("FORBIDDEN_ENDPOINT", "為了保護實機畫面不外流，模型位址只能連這台電腦本機（127.0.0.1 或 localhost）。", 400)
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ToolError("FORBIDDEN_ENDPOINT", "模型位址格式不正確。", 400) from exc
    host = (parsed.hostname or "").lower()
    if (parsed.scheme not in ("http", "https") or host not in LOCAL_HOSTS
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or port == 0):
        raise ToolError("FORBIDDEN_ENDPOINT", "為了保護實機畫面不外流，模型位址只能連這台電腦本機（127.0.0.1 或 localhost）。", 400)
    return raw.rstrip("/")


def _api_url(base_url, suffix):
    clean = check_local_url(base_url)
    parsed = urlsplit(clean)
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path += "/v1"
    return parsed._replace(path=path + suffix).geturl()


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ToolError("FORBIDDEN_ENDPOINT", "為了保護實機畫面不外流，不允許模型位址重新導向。", 400)


class ModelConfig:
    """Operator setting for the local VLM endpoint (kept next to case_settings.json)."""

    DEFAULTS = {
        "base_url": DEFAULT_URL,
        "model": "",
        "timeout_sec": 20,
        "reasoning_effort": "off",
    }

    def __init__(self, root):
        self.path = Path(root) / FILE

    def get(self):
        cfg = dict(self.DEFAULTS)
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: saved[k] for k in self.DEFAULTS if k in saved})
            check_local_url(cfg["base_url"])
        except (OSError, ValueError, ToolError):
            return dict(self.DEFAULTS)
        if not isinstance(cfg["model"], str) or "\0" in cfg["model"] or len(cfg["model"]) > 200:
            cfg["model"] = ""
        if isinstance(cfg["timeout_sec"], bool) or not isinstance(cfg["timeout_sec"], int) or not MIN_TIMEOUT_SEC <= cfg["timeout_sec"] <= MAX_TIMEOUT_SEC:
            cfg["timeout_sec"] = self.DEFAULTS["timeout_sec"]
        if cfg["reasoning_effort"] not in EFFORTS:
            cfg["reasoning_effort"] = self.DEFAULTS["reasoning_effort"]
        return cfg

    def set(self, changes):
        if not isinstance(changes, dict):
            raise ToolError("INVALID_REQUEST", "模型設定格式不對。", 400)
        cfg = self.get()
        for key in self.DEFAULTS:
            if key in changes:
                cfg[key] = changes[key]
        cfg["base_url"] = check_local_url(cfg["base_url"])
        if not isinstance(cfg["model"], str) or "\0" in cfg["model"] or len(cfg["model"]) > 200:
            raise ToolError("INVALID_REQUEST", "模型名稱必須是 200 字以內的文字。", 400)
        cfg["model"] = cfg["model"].strip()
        timeout = cfg["timeout_sec"]
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not MIN_TIMEOUT_SEC <= timeout <= MAX_TIMEOUT_SEC:
            raise ToolError("INVALID_REQUEST", f"逾時秒數必須是 {MIN_TIMEOUT_SEC}..{MAX_TIMEOUT_SEC} 的整數。", 400)
        if cfg["reasoning_effort"] not in EFFORTS:
            raise ToolError("INVALID_REQUEST", "思考強度必須是 off、low、medium 或空字串。", 400)
        try:
            _atomic_write(self.path, cfg)
        except OSError as exc:
            raise ToolError("CONFIG_SAVE_FAILED", f"設定沒有存成：{exc}", 500) from exc
        return cfg


def public_questions(questions):
    """Strip all ground-truth fields before sending questions to a model."""
    out = []
    for q in questions:
        item = {"id": q["id"], "ask": q["ask"]}
        if q["ask"] == "option":
            item["label"] = q.get("label", "")
            item["group"] = q.get("group", "")
        out.append(item)
    return out


def _parse_json_text(text):
    if not isinstance(text, str):
        return None
    cleaned = THINK_RE.sub("", text).strip()
    match = FENCE_RE.search(cleaned)
    if match:
        cleaned = match.group(1).strip()
    try:
        data = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(cleaned[start:end + 1])
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def _check_evidence_bounds(raw, frame_shapes):
    if not isinstance(raw, list) or len(raw) > MAX_EVIDENCE:
        return None
    out = []
    for item in raw:
        if not isinstance(item, dict) or item.get("kind") not in EVIDENCE_KINDS:
            return None
        frame = item.get("frame")
        box = item.get("box")
        if isinstance(frame, bool) or not isinstance(frame, int) or frame < 1:
            return None
        if frame_shapes and frame > len(frame_shapes):
            return None
        if (not isinstance(box, list) or len(box) != 4
                or any(isinstance(v, bool) or not isinstance(v, int) for v in box)):
            return None
        x, y, w, h = box
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            return None
        if frame_shapes:
            fw, fh = frame_shapes[frame - 1]
            if fw and fh and (x + w > fw or y + h > fh):
                return None
        out.append({"kind": item["kind"], "frame": frame, "box": [x, y, w, h]})
    return out


def _focus_value(raw, ask, pointer):
    if "focus" in raw and raw["focus"] is not None:
        val = raw["focus"]
        return val if val in FOCUS else None
    if "focused" in raw:
        val = raw["focused"]
        if val is True:
            return "yes"
        if val is False:
            return "na" if pointer else "no"
        if val is None:
            return "na"
        return None
    if ask == "focus":
        return "yes"
    return "na" if pointer else "no"


def _str_field(raw, key):
    val = raw.get(key)
    if val is None:
        return ""
    return val.strip() if isinstance(val, str) else None


def normalize_answer(raw, question, pointer=False, frame_shapes=()):
    """Normalize a model's answer into replay.answer()'s dict format."""
    if not isinstance(raw, dict):
        return {"decision": "abstain", "reason": "bad_output"}
    evidence = None
    if raw.get("evidence") is not None:
        evidence = _check_evidence_bounds(raw["evidence"], frame_shapes)
        if evidence is None:
            return {"decision": "abstain", "reason": "bad_output"}
    decision = raw.get("decision")
    if decision == "abstain":
        reason = _str_field(raw, "reason")
        if not reason:
            return {"decision": "abstain", "reason": "bad_output"}
        out = {"decision": "abstain", "reason": reason}
        if evidence is not None:
            out["evidence"] = evidence
        return out
    if decision != "read":
        return {"decision": "abstain", "reason": "bad_output"}
    page = _str_field(raw, "page")
    if page is None:
        return {"decision": "abstain", "reason": "bad_output"}
    if question["ask"] == "page":
        if not page:
            return {"decision": "abstain", "reason": "bad_output"}
        out = {"decision": "read", "page": page}
        if evidence is not None:
            out["evidence"] = evidence
        return out
    label = _str_field(raw, "label")
    group = _str_field(raw, "group")
    value = _str_field(raw, "value")
    focus = _focus_value(raw, question["ask"], pointer)
    if not label or group is None or value is None or focus is None:
        return {"decision": "abstain", "reason": "bad_output"}
    out = {"decision": "read", "page": page, "group": group, "label": label, "value": value, "focus": focus}
    if evidence is not None:
        out["evidence"] = evidence
    return out


def _normalize_options(raw_options, pointer):
    if not isinstance(raw_options, list):
        return None
    out = []
    for item in raw_options:
        if not isinstance(item, dict):
            continue
        label = _str_field(item, "label")
        group = _str_field(item, "group")
        value = _str_field(item, "value")
        focus = _focus_value(item, "option", pointer)
        if not label or group is None or value is None or focus is None:
            continue
        out.append({"group": group, "label": label, "value": value, "kind": "choice",
                    "focused": focus == "yes", "focus": focus})
    return out


def _error_detail(exc):
    try:
        raw = exc.read(4096)
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return err["message"].strip()
            if isinstance(err, str):
                return err.strip()
    except Exception:
        return ""
    return ""


class LocalVlmReader:
    """Calls a local OpenAI-compatible VLM server (e.g. Strata) on loopback only."""

    def __init__(self, config, opener=None):
        self.config = {
            "base_url": check_local_url(config.get("base_url", DEFAULT_URL)),
            "model": str(config.get("model") or "").strip(),
            "timeout_sec": int(config.get("timeout_sec") or 20),
            "reasoning_effort": str(config.get("reasoning_effort", "off")),
        }
        if self.config["reasoning_effort"] not in EFFORTS:
            self.config["reasoning_effort"] = "off"
        # Empty ProxyHandler disables HTTP_PROXY / HTTPS_PROXY / ALL_PROXY env vars.
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirectHandler())
        self._resolved_model = self.config["model"] or None
        self._ensured = False
        self._drop_effort = False

    def info(self):
        return {
            "name": "local-vlm",
            "mode": "model",
            "model": self._resolved_model or self.config["model"] or "auto",
            "base_url": self.config["base_url"],
            "reasoning_effort": self.config["reasoning_effort"],
            "prompt_hash": PROMPT_HASH,
            "temperature": 0,
            "version": code_version(),
        }

    def _http_json(self, method, suffix, payload=None, timeout=None):
        url = _api_url(self.config["base_url"], suffix)
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(data) > MAX_BODY_BYTES:
                raise ToolError("REQUEST_TOO_LARGE", "送給模型的圖片超過大小上限。", 413)
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout or self.config["timeout_sec"]) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ToolError("BAD_OUTPUT", "模型回應過大。", 502)
                return json.loads(raw.decode("utf-8"))
        except ToolError:
            raise
        except HTTPError as exc:
            detail = _error_detail(exc)
            extra = f"（{detail[:160]}）" if detail else ""
            if exc.code == 404:
                raise ToolError("MODEL_NOT_FOUND", f"查不到本機模型端點或模型名稱（HTTP 404）{extra}。", 502) from exc
            if suffix == "/models" or exc.code >= 500:
                raise ToolError("MODEL_UNREACHABLE", f"連不上本機模型服務（HTTP {exc.code}）{extra}。", 502) from exc
            raise ToolError(f"HTTP_{exc.code}", f"模型服務回傳 HTTP {exc.code}{extra}。", 502) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise ToolError("MODEL_TIMEOUT", "模型判讀逾時。", 504) from exc
        except URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise ToolError("MODEL_TIMEOUT", "模型判讀逾時。", 504) from exc
            raise ToolError("MODEL_UNREACHABLE", f"連不上本機模型：{exc.reason}", 502) from exc
        except ValueError as exc:
            raise ToolError("BAD_OUTPUT", f"模型回應讀不出來：{exc}", 502) from exc
        except (OSError, HTTPException) as exc:
            raise ToolError("MODEL_UNREACHABLE", f"本機模型連線中斷：{exc}", 502) from exc

    def probe(self):
        """Check whether the local endpoint answers /v1/models and resolves a model name."""
        try:
            data = self._http_json("GET", "/models", timeout=min(5, self.config["timeout_sec"]))
        except ToolError as exc:
            if exc.code in ("MODEL_TIMEOUT", "BAD_OUTPUT"):
                raise ToolError("MODEL_UNREACHABLE", "連不上本機模型，或服務沒有正確回應 /v1/models。", 502) from exc
            raise
        raw_list = data.get("data") if isinstance(data, dict) else None
        if not isinstance(raw_list, list):
            raise ToolError("MODEL_NOT_FOUND", "查不到本機模型名稱（/v1/models 回應缺少模型清單）。", 502)
        models = [m["id"].strip() for m in raw_list
                  if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip()]
        if not models:
            raise ToolError("MODEL_NOT_FOUND", "查不到本機模型名稱：本機模型服務目前沒有載入任何模型。", 502)
        wanted = self.config["model"]
        if wanted and wanted not in models:
            shown = "、".join(models[:5])
            raise ToolError("MODEL_NOT_FOUND", f"查不到指定的模型「{wanted}」（目前載入：{shown}）。", 502)
        selected = wanted or models[0]
        self._resolved_model = selected
        self._ensured = True
        return {"ok": True, "base_url": self.config["base_url"], "models": models, "selected": selected}

    def ensure(self):
        """Ensure the local VLM server is reachable and a usable model name exists."""
        if self._ensured and self._resolved_model:
            return self._resolved_model
        return self.probe()["selected"]

    def _payload(self, frames, clean_questions, model_name, include_options=False, include_effort=True):
        user_obj = {"whole_page": bool(include_options), "questions": clean_questions}
        content = [{"type": "text", "text": json.dumps(user_obj, ensure_ascii=False)}]
        for frame in frames:
            b64 = base64.b64encode(frame["jpeg"]).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        body = {
            "model": model_name,
            "temperature": 0,
            "stream": False,
            "max_tokens": _max_tokens(len(clean_questions), include_options),
            "messages": [
                {"role": "system", "content": _system_prompt(include_options, bool(clean_questions))},
                {"role": "user", "content": content},
            ],
        }
        effort = self.config["reasoning_effort"]
        if include_effort and effort:
            body["reasoning_effort"] = effort
        return body

    def _build_batches(self, frames, clean_questions, model_name, include_options=False):
        if not frames:
            return []
        sample_q = clean_questions[:QUESTION_BATCH_SIZE]
        full = self._payload(frames, sample_q, model_name, include_options=include_options)
        if len(json.dumps(full, ensure_ascii=False).encode("utf-8")) <= MAX_BODY_BYTES:
            return [frames]
        # Single frame alone too big?
        for frame in frames:
            single = self._payload([frame], sample_q, model_name, include_options=include_options)
            if len(json.dumps(single, ensure_ascii=False).encode("utf-8")) > MAX_BODY_BYTES:
                raise ToolError("REQUEST_TOO_LARGE", "單張畫面超過 9 MB 上限。", 413)
        batches = []
        idx = 0
        while idx < len(frames):
            end = len(frames)
            while end > idx + 1:
                cand = self._payload(frames[idx:end], sample_q, model_name, include_options=include_options)
                if len(json.dumps(cand, ensure_ascii=False).encode("utf-8")) <= MAX_BODY_BYTES:
                    break
                end -= 1
            batches.append(frames[idx:end])
            if end >= len(frames):
                break
            idx = max(idx + 1, end - 1)   # overlap one frame across batches when possible
        return batches

    def _call_batch(self, frames, clean_questions, model_name, timeout, include_options=False):
        use_effort = bool(self.config["reasoning_effort"]) and not self._drop_effort
        try:
            resp = self._http_json(
                "POST", "/chat/completions",
                self._payload(frames, clean_questions, model_name,
                              include_options=include_options, include_effort=use_effort),
                timeout=timeout)
        except ToolError as exc:
            # Non-Strata servers may reject reasoning_effort with HTTP 400.
            if exc.code == "HTTP_400" and use_effort:
                resp = self._http_json(
                    "POST", "/chat/completions",
                    self._payload(frames, clean_questions, model_name,
                                  include_options=include_options, include_effort=False),
                    timeout=timeout)
                self._drop_effort = True
            else:
                raise
        try:
            choice = resp["choices"][0]
            if not isinstance(choice, dict):
                raise TypeError("choice must be dict")
        except (KeyError, IndexError, TypeError) as exc:
            raise ToolError("BAD_OUTPUT", "模型回應缺少內容。", 502) from exc
        if choice.get("finish_reason") in ("length", "max_tokens"):
            raise ToolError("MODEL_TRUNCATED", "模型回覆被截斷（超過長度上限）。", 502)
        try:
            text = choice["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise ToolError("BAD_OUTPUT", "模型回應缺少內容。", 502) from exc
        parsed = _parse_json_text(text)
        if parsed is None:
            raise ToolError("BAD_OUTPUT", "模型回應不是合法 JSON。", 502)
        return parsed

    def answer_case(self, frames, questions, timeout_ms=None, whole_page=False):
        """Read one case's frames and answer ``questions`` without seeing ground truth."""
        for frame in frames:
            if frame.get("stalled"):
                return {"answers": {q["id"]: {"decision": "abstain", "reason": "stalled"} for q in questions},
                        "options": None, "page": "", "ms": 0, "model_used": False}
            if not frame.get("stable", True):
                return {"answers": {q["id"]: {"decision": "abstain", "reason": "unstable"} for q in questions},
                        "options": None, "page": "", "ms": 0, "model_used": False}
        clean_q = public_questions(questions)
        raw_by_id = {q["id"]: q for q in questions}
        pointer = any(f.get("pointer") for f in frames)
        shapes = [(f.get("width") or 0, f.get("height") or 0) for f in frames]
        model_name = self.ensure()
        timeout = (timeout_ms / 1000.0) if timeout_ms else self.config["timeout_sec"]
        want_whole = bool(whole_page)
        began = time.monotonic()
        try:
            batches = self._build_batches(frames, clean_q, model_name, include_options=want_whole)
        except ToolError as exc:
            if exc.code != "REQUEST_TOO_LARGE":
                raise
            return {"answers": {q["id"]: {"decision": "abstain", "reason": "too_large"} for q in questions},
                    "options": None, "page": "", "ms": round((time.monotonic() - began) * 1000), "model_used": False}

        q_chunks = [clean_q[i:i + QUESTION_BATCH_SIZE] for i in range(0, len(clean_q), QUESTION_BATCH_SIZE)] or [[]]
        page = ""
        merged_options = None
        seen_opts = set()
        candidates_by_q = {q["id"]: [] for q in questions}

        def absorb_page(parsed):
            nonlocal page
            val = parsed.get("page")
            if not page and isinstance(val, str) and val.strip():
                page = val.strip()

        def absorb_options(parsed):
            nonlocal merged_options
            if not want_whole:
                return
            opts = _normalize_options(parsed.get("options"), pointer)
            if opts is None:
                return
            if merged_options is None:
                merged_options = []
            for opt in opts:
                key = (opt["group"].lower(), opt["label"].lower(), opt["value"].lower())
                if key not in seen_opts:
                    seen_opts.add(key)
                    merged_options.append(opt)

        for frame_batch in batches:
            if want_whole and len(clean_q) > QUESTION_BATCH_SIZE:
                try:
                    opt_parsed = self._call_batch(frame_batch, [], model_name, timeout, include_options=True)
                except ToolError as exc:
                    reason = _CASE_ABSTAIN_CODES.get(exc.code)
                    if reason is None:
                        raise
                    return {"answers": {q["id"]: {"decision": "abstain", "reason": reason} for q in questions},
                            "options": None, "page": "",
                            "ms": round((time.monotonic() - began) * 1000), "model_used": True}
                absorb_page(opt_parsed)
                absorb_options(opt_parsed)
                for q_chunk in q_chunks:
                    try:
                        parsed = self._call_batch(frame_batch, q_chunk, model_name, timeout, include_options=False)
                    except ToolError as exc:
                        reason = _CASE_ABSTAIN_CODES.get(exc.code)
                        if reason is None:
                            raise
                        for item in q_chunk:
                            candidates_by_q[item["id"]].append({"decision": "abstain", "reason": reason})
                        continue
                    absorb_page(parsed)
                    ans_map = parsed.get("answers")
                    for item in q_chunk:
                        qid = item["id"]
                        raw_ans = ans_map.get(qid) if isinstance(ans_map, dict) else None
                        candidates_by_q[qid].append(
                            normalize_answer(raw_ans, raw_by_id[qid], pointer=pointer, frame_shapes=shapes))
            else:
                for chunk_idx, q_chunk in enumerate(q_chunks):
                    want_opts = bool(want_whole and chunk_idx == 0)
                    try:
                        parsed = self._call_batch(frame_batch, q_chunk, model_name, timeout, include_options=want_opts)
                    except ToolError as exc:
                        reason = _CASE_ABSTAIN_CODES.get(exc.code)
                        if reason is None:
                            raise
                        for item in q_chunk:
                            candidates_by_q[item["id"]].append({"decision": "abstain", "reason": reason})
                        continue
                    absorb_page(parsed)
                    if want_opts:
                        absorb_options(parsed)
                    ans_map = parsed.get("answers")
                    for item in q_chunk:
                        qid = item["id"]
                        raw_ans = ans_map.get(qid) if isinstance(ans_map, dict) else None
                        candidates_by_q[qid].append(
                            normalize_answer(raw_ans, raw_by_id[qid], pointer=pointer, frame_shapes=shapes))

        elapsed = round((time.monotonic() - began) * 1000)
        answers = {}
        for q in questions:
            qid = q["id"]
            candidates = candidates_by_q[qid]
            if len(batches) <= 1:
                answers[qid] = candidates[0] if candidates else {"decision": "abstain", "reason": "bad_output"}
                continue
            reads = [c for c in candidates if c["decision"] == "read"]
            if not reads:
                answers[qid] = candidates[0] if candidates else {"decision": "abstain", "reason": "bad_output"}
            else:
                distinct = {json.dumps({k: v for k, v in c.items() if k != "evidence"}, sort_keys=True) for c in reads}
                answers[qid] = reads[0] if len(distinct) == 1 else {"decision": "abstain", "reason": "ambiguous"}
        return {"answers": answers, "options": merged_options, "page": page, "ms": elapsed, "model_used": True}
