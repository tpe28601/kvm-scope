"""Local VLM reader (Strata-compatible loopback client), hybrid replay and split sealing."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from kvm_scope.core import readers, replay  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from kvm_scope.web_api import Api  # noqa: E402
from test_cases import Base, shot  # noqa: E402
from test_replay import PORTS, head, row  # noqa: E402


def make_fake_server(handler_state):
    """Start a local loopback HTTP server pretending to be Strata."""

    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send_json(self, status, data):
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            with lock:
                handler_state["gets"].append(self.path)
            if handler_state.get("redirect"):
                self.send_response(302)
                self.send_header("Location", "https://example.com/v1/models")
                self.end_headers()
                return
            if self.path == "/v1/models":
                if "models" in handler_state:
                    models = handler_state["models"]
                    if models is None:
                        self._send_json(200, {})
                    else:
                        self._send_json(200, {"data": models})
                    return
                # Strata issue #8667: /v1/models may omit or report false vision capability.
                self._send_json(200, {"data": [{"id": "SampleModel-Q4", "input_modalities": ["text"]}]})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            with lock:
                handler_state["posts"].append(body)
            if handler_state.get("redirect"):
                self.send_response(302)
                self.send_header("Location", "https://example.com/v1/chat/completions")
                self.end_headers()
                return
            if handler_state.get("reject_effort") and "reasoning_effort" in body:
                self._send_json(400, {"error": "reasoning_effort unsupported"})
                return
            if handler_state.get("delay_sec"):
                time.sleep(handler_state["delay_sec"])
            reply = handler_state["reply"](body)
            if isinstance(reply, tuple) and len(reply) == 2:
                self._send_json(reply[0], reply[1])
            elif isinstance(reply, dict) and "choices" in reply:
                self._send_json(200, reply)
            else:
                self._send_json(200, {"choices": [{"finish_reason": "stop", "message": {"content": reply}}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


def make_proxy_spy(hits):
    """Start a local HTTP proxy spy that records every request sent through it."""

    lock = threading.Lock()

    class ProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _record(self):
            with lock:
                hits.append((self.command, self.path))
            self.send_response(502)
            self.end_headers()

        def do_GET(self):
            self._record()

        def do_POST(self):
            self._record()

        def do_CONNECT(self):
            self._record()

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class LocalVlmReaderTests(Base):
    def start_server(self, reply_fn=None, **flags):
        state = {"gets": [], "posts": [], "reply": reply_fn or (lambda _b: "{}"), **flags}
        server, url = make_fake_server(state)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return state, url

    def start_proxy_spy(self):
        hits = []
        server, proxy_url = make_proxy_spy(hits)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hits, proxy_url

    def test_remote_urls_and_redirects_are_rejected(self):
        for bad in ("https://example.com/v1", "http://203.0.113.10:8080/v1",
                    "http://user:pw@127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1?x=1",
                    "ftp://127.0.0.1:8080/v1", ""):
            self.assertEqual(self.code(readers.check_local_url, bad), "FORBIDDEN_ENDPOINT", bad)
        _state, url = self.start_server(redirect=True)
        vlm = readers.LocalVlmReader({"base_url": url, "timeout_sec": 3})
        self.assertEqual(self.code(vlm.probe), "FORBIDDEN_ENDPOINT")

    def test_http_proxy_env_is_bypassed_and_receives_zero_requests(self):
        proxy_hits, proxy_url = self.start_proxy_spy()
        state, url = self.start_server(lambda body: json.dumps({
            "page": "Storage",
            "answers": {json.loads(body["messages"][1]["content"][0]["text"])["questions"][0]["id"]: {
                "decision": "read", "page": "Storage"}},
        }))
        env = {
            "HTTP_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "https_proxy": proxy_url,
            "ALL_PROXY": proxy_url,
            "all_proxy": proxy_url,
            "NO_PROXY": "",
            "no_proxy": "",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            vlm = readers.LocalVlmReader({"base_url": url, "timeout_sec": 5})
            self.assertEqual(vlm.probe()["selected"], "SampleModel-Q4")
            out = vlm.answer_case(
                [{"jpeg": b"FAKE_JPEG", "sha256": "abc", "stalled": False, "stable": True,
                  "width": 100, "height": 100, "pointer": False}],
                [{"id": "q1", "ask": "page"}],
            )
        self.assertEqual(proxy_hits, [])
        self.assertIn("/v1/models", state["gets"])
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(out["answers"]["q1"], {"decision": "read", "page": "Storage"})

    def test_sends_image_without_ground_truth_and_handles_effort_fallback(self):
        def reply(body):
            user_parts = body["messages"][1]["content"]
            payload = json.loads(user_parts[0]["text"])
            qid = payload["questions"][0]["id"]
            return f"<think>checking</think>\n```json\n" + json.dumps({
                "page": "Storage",
                "answers": {qid: {"decision": "read", "page": "Storage", "group": "SATA Port 1",
                                  "label": "Status", "value": "Enabled", "focused": True}},
            }) + "\n```"

        state, url = self.start_server(reply, reject_effort=True)
        vlm = readers.LocalVlmReader({"base_url": url, "timeout_sec": 5, "reasoning_effort": "off"})
        # Probe ignores misleading vision=false / text-only modality metadata.
        self.assertEqual(vlm.probe()["selected"], "SampleModel-Q4")
        frames = [{"jpeg": b"FAKE_JPEG", "sha256": "abc", "stalled": False, "stable": True,
                   "width": 1920, "height": 1080, "pointer": False}]
        questions = [{"id": "q1", "ask": "option", "decision": "read", "label": "Status",
                      "group": "SATA Port 1", "value": "SecretRightValue", "focus": "yes", "page": "SecretPage"}]
        out = vlm.answer_case(frames, questions)
        self.assertTrue(out["model_used"])
        self.assertEqual(out["answers"]["q1"]["focus"], "yes")
        self.assertIsNone(out["options"])
        self.assertEqual(len(state["posts"]), 2)
        self.assertEqual(state["posts"][0]["reasoning_effort"], "off")
        self.assertNotIn("reasoning_effort", state["posts"][1])
        self.assertEqual(state["posts"][1]["temperature"], 0)
        sent = json.dumps(state["posts"][1])
        self.assertIn("data:image/jpeg;base64,", sent)
        self.assertNotIn("SecretRightValue", sent)
        self.assertNotIn("SecretPage", sent)

    def test_normalization_and_evidence_bounds(self):
        q = {"id": "q1", "ask": "option", "label": "Status", "group": "SATA Port 1"}
        ans = readers.normalize_answer(
            {"decision": "read", "page": "Storage", "group": "SATA Port 1",
             "label": "Status", "value": "Enabled", "focused": False,
             "evidence": [{"kind": "row", "frame": 1, "box": [10, 20, 100, 30]}]},
            q, pointer=True, frame_shapes=[(1920, 1080)])
        self.assertEqual(ans["focus"], "na")
        bad = readers.normalize_answer(
            {"decision": "read", "page": "Storage", "group": "SATA Port 1",
             "label": "Status", "value": "Enabled", "focused": True,
             "evidence": [{"kind": "row", "frame": 1, "box": [1900, 20, 100, 30]}]},
            q, pointer=False, frame_shapes=[(1920, 1080)])
        self.assertEqual(bad, {"decision": "abstain", "reason": "bad_output"})

    def test_stalled_and_unstable_frames_never_call_server(self):
        state, url = self.start_server()
        vlm = readers.LocalVlmReader({"base_url": url, "timeout_sec": 3})
        qs = [{"id": "q1", "ask": "option", "label": "Status", "group": "SATA Port 1"}]
        for key, val, expected in (("stalled", True, "stalled"), ("stable", False, "unstable")):
            frame = {"jpeg": b"X", "sha256": "a", "stalled": False, "stable": True,
                     "width": 100, "height": 100, "pointer": False}
            frame[key] = val
            out = vlm.answer_case([frame], qs)
            self.assertEqual((out["model_used"], out["answers"]["q1"]["reason"]), (False, expected))
        self.assertEqual(state["posts"], [])

    def test_timeout_and_bad_output_score_wrong_even_on_unreadable_cases(self):
        _s1, bad_url = self.start_server(lambda _b: "not json at all")
        bad_vlm = readers.LocalVlmReader({"base_url": bad_url, "model": "SampleModel-Q4", "timeout_sec": 3})
        _s2, slow_url = self.start_server(lambda _b: "{}", delay_sec=0.4)
        slow_vlm = readers.LocalVlmReader({"base_url": slow_url, "model": "SampleModel-Q4", "timeout_sec": 1})
        saved = self.store.save(shot(options=PORTS), {"lines": []}, b"jpeg", "0.0+test")
        self.store.update(saved["id"], answers=[
            {"ask": "option", "decision": "read", "page": "Storage", "group": "SATA Port 1",
             "label": "Status", "value": "Enabled", "focus": "yes"},
            {"ask": "option", "decision": "abstain", "group": "SATA Port 1",
             "label": "Hot Plug", "reason": "ambiguous"},
        ])
        out_bad = replay.run(self.store, "model", vlm=bad_vlm)
        self.assertEqual(out_bad["summary"]["ok"], 0)
        self.assertEqual([r["got"]["reason"] for r in out_bad["results"]], ["bad_output", "bad_output"])
        # Force a short socket timeout via answer_case(timeout_ms=80) for deterministic fast test.
        res = slow_vlm.answer_case(
            [{"jpeg": b"X", "sha256": "a", "stalled": False, "stable": True, "width": 100, "height": 100, "pointer": False}],
            [{"id": "q1", "ask": "page"}], timeout_ms=80)
        self.assertEqual(res["answers"]["q1"], {"decision": "abstain", "reason": "timeout"})
        self.assertFalse(replay.score({"ask": "page", "decision": "abstain", "reason": "stalled"}, res["answers"]["q1"])["ok"])

    def test_77_option_page_batches_questions_only_requests_options_for_whole_page_and_reports_truncation(self):
        rows = []
        answers = []
        for g in range(1, 8):
            group = f"Group {g}"
            rows.append(head(group))
            for i in range(1, 12):
                label = f"Option {i}"
                value = "Enabled" if (g + i) % 2 == 0 else "Disabled"
                rows.append(row(label, value))
                answers.append({
                    "ask": "option", "decision": "read", "page": "Storage",
                    "group": group, "label": label, "value": value, "focus": "no",
                })
        self.assertEqual(len(answers), 77)
        lookup = {(a["group"], a["label"]): a["value"] for a in answers}

        def reply(body):
            user_obj = json.loads(body["messages"][1]["content"][0]["text"])
            if user_obj["whole_page"] and not user_obj["questions"]:
                opts = [{"group": g, "label": lbl, "value": val, "focus": "no"}
                        for (g, lbl), val in lookup.items()]
                opts.append({"group": "Group 7", "label": "Ghost Option", "value": "On", "focus": "no"})
                raw = json.dumps({"page": "Storage", "options": opts}, ensure_ascii=False)
            else:
                ans_map = {}
                for q in user_obj["questions"]:
                    val = lookup[(q["group"], q["label"])]
                    ans_map[q["id"]] = {"decision": "read", "page": "Storage", "group": q["group"],
                                        "label": q["label"], "value": val, "focus": "no"}
                raw = json.dumps({"page": "Storage", "answers": ans_map}, ensure_ascii=False)
            limit = body["max_tokens"] * 3
            if len(raw) > limit:
                return {"choices": [{"finish_reason": "length", "message": {"content": raw[:limit]}}]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]}

        state, url = self.start_server(reply)
        vlm = readers.LocalVlmReader({"base_url": url, "model": "SampleModel-Q4", "timeout_sec": 5})
        cid = self.store.save(shot(options=rows), {"lines": []}, b"jpeg", "0.0+test")["id"]

        # 1) Non-whole-page case: never asks for options, batches 77 questions into [20, 20, 20, 17].
        self.store.update(cid, whole_page=False, answers=answers)
        out_spot = replay.run(self.store, "model", vlm=vlm)
        self.assertEqual((out_spot["summary"]["questions"], out_spot["summary"]["ok"], out_spot["summary"]["extra"]),
                         (77, 77, 0))
        q_sizes = [len(json.loads(p["messages"][1]["content"][0]["text"])["questions"]) for p in state["posts"]]
        self.assertEqual(q_sizes, [20, 20, 20, 17])
        for post in state["posts"]:
            self.assertFalse(json.loads(post["messages"][1]["content"][0]["text"])["whole_page"])
            self.assertNotIn('"options"', post["messages"][0]["content"])
            self.assertGreater(post["max_tokens"], 1024)

        # 2) Whole-page case: 1 options pass + 4 question batches, dynamic max_tokens prevents truncation.
        state["posts"].clear()
        self.store.update(cid, whole_page=True)
        out_full = replay.run(self.store, "model", vlm=vlm)
        self.assertEqual((out_full["summary"]["questions"], out_full["summary"]["ok"], out_full["summary"]["extra"]),
                         (78, 77, 1))
        self.assertEqual(len(state["posts"]), 5)
        opt_post = state["posts"][0]
        self.assertTrue(json.loads(opt_post["messages"][1]["content"][0]["text"])["whole_page"])
        self.assertEqual(json.loads(opt_post["messages"][1]["content"][0]["text"])["questions"], [])
        self.assertGreater(opt_post["max_tokens"], 1024)
        for post in state["posts"][1:]:
            self.assertFalse(json.loads(post["messages"][1]["content"][0]["text"])["whole_page"])
            self.assertNotIn('"options"', post["messages"][0]["content"])
        batch_sizes = [len(json.loads(p["messages"][1]["content"][0]["text"])["questions"]) for p in state["posts"][1:]]
        self.assertEqual(batch_sizes, [20, 20, 20, 17])

        # 3) Truncated reply (finish_reason == "length") is reported as truncated, not bad_output.
        _s_trunc, trunc_url = self.start_server(lambda _b: {
            "choices": [{"finish_reason": "length", "message": {"content": '{"page": "Storage", "answers": {"'}}]
        })
        trunc_vlm = readers.LocalVlmReader({"base_url": trunc_url, "model": "SampleModel-Q4", "timeout_sec": 3})
        with self.assertRaises(ToolError) as ctx:
            trunc_vlm._call_batch(
                [{"jpeg": b"X", "sha256": "a", "stalled": False, "stable": True, "width": 100, "height": 100, "pointer": False}],
                [{"id": "q1", "ask": "page"}], "SampleModel-Q4", 3)
        self.assertEqual(ctx.exception.code, "MODEL_TRUNCATED")
        tcid = self.store.save(shot(options=PORTS), {"lines": []}, b"jpeg2", "0.0+test")["id"]
        self.store.delete(cid)
        self.store.update(tcid, answers=[
            {"ask": "page", "decision": "read", "page": "Storage"},
            {"ask": "option", "decision": "abstain", "group": "SATA Port 1", "label": "Hot Plug", "reason": "ambiguous"},
        ])
        out_trunc = replay.run(self.store, "model", vlm=trunc_vlm)
        self.assertEqual(out_trunc["summary"]["ok"], 0)
        self.assertEqual([r["got"] for r in out_trunc["results"]], [
            {"decision": "abstain", "reason": "truncated"},
            {"decision": "abstain", "reason": "truncated"},
        ])
        self.assertEqual(out_trunc["results"][1]["outcome"], "wrong")
        self.assertEqual(out_trunc["results"][1]["wrong"], ["reason"])

    def test_unreachable_or_missing_model_stops_without_saving_run_while_single_timeout_only_fails_that_question(self):
        c1 = self.store.save(shot(options=PORTS), {"lines": []}, b"jpeg-1", "0.0+test")["id"]
        self.store.update(c1, answers=[{"ask": "page", "decision": "read", "page": "Storage"}])

        # 1) Unreachable loopback port stops immediately and saves no run.
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        dead_url = f"http://127.0.0.1:{dead_port}/v1"
        dead_vlm = readers.LocalVlmReader({"base_url": dead_url, "timeout_sec": 1})
        self.assertEqual(self.code(replay.run, self.store, "model", vlm=dead_vlm), "MODEL_UNREACHABLE")
        self.assertEqual(self.store.runs(), [])

        tmp = Path(tempfile.mkdtemp(prefix="ba-vlm-dead-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        svc = Service(tmp)
        self.addCleanup(svc.memory.close)
        router = Api(svc, {}, None)
        router.dispatch("POST", "/api/cases/model", {}, {"base_url": dead_url, "timeout_sec": 1})
        with self.assertRaises(ToolError) as ctx:
            router.dispatch("POST", "/api/cases/replay", {}, {"mode": "model"})
        self.assertEqual(ctx.exception.code, "MODEL_UNREACHABLE")
        self.assertEqual(svc.cases.runs(), [])

        # 2) Empty /v1/models and mismatched model name both stop with MODEL_NOT_FOUND.
        _se, empty_url = self.start_server(models=[])
        empty_vlm = readers.LocalVlmReader({"base_url": empty_url, "timeout_sec": 2})
        self.assertEqual(self.code(replay.run, self.store, "model", vlm=empty_vlm), "MODEL_NOT_FOUND")
        self.assertEqual(self.store.runs(), [])

        _sm, mismatch_url = self.start_server(models=[{"id": "SampleModel-Q4"}])
        mismatch_vlm = readers.LocalVlmReader({"base_url": mismatch_url, "model": "MissingModel", "timeout_sec": 2})
        self.assertEqual(self.code(replay.run, self.store, "model", vlm=mismatch_vlm), "MODEL_NOT_FOUND")
        self.assertEqual(self.store.runs(), [])

        # 3) Mid-run HTTP 503 stops and saves no partial run.
        c2 = self.store.save(shot(options=PORTS), {"lines": []}, b"jpeg-2", "0.0+test")["id"]
        self.store.update(c2, answers=[{"ask": "page", "decision": "read", "page": "Storage"}])
        crash_calls = {"n": 0}

        def crash_reply(body):
            crash_calls["n"] += 1
            if crash_calls["n"] == 2:
                return 503, {"error": "server crashed"}
            qid = json.loads(body["messages"][1]["content"][0]["text"])["questions"][0]["id"]
            return json.dumps({"page": "Storage", "answers": {qid: {"decision": "read", "page": "Storage"}}})

        _sc, crash_url = self.start_server(crash_reply)
        crash_vlm = readers.LocalVlmReader({"base_url": crash_url, "model": "SampleModel-Q4", "timeout_sec": 2})
        self.assertEqual(self.code(replay.run, self.store, "model", vlm=crash_vlm), "MODEL_UNREACHABLE")
        self.assertEqual(self.store.runs(), [])

        # 4) Single-question timeout fails only that question and still saves the run.
        to_calls = {"n": 0}
        to_lock = threading.Lock()

        def timeout_once_reply(body):
            with to_lock:
                to_calls["n"] += 1
                num = to_calls["n"]
            if num == 1:
                time.sleep(1.25)
            qid = json.loads(body["messages"][1]["content"][0]["text"])["questions"][0]["id"]
            return json.dumps({"page": "Storage", "answers": {qid: {"decision": "read", "page": "Storage"}}})

        _st, to_url = self.start_server(timeout_once_reply)
        to_vlm = readers.LocalVlmReader({"base_url": to_url, "model": "SampleModel-Q4", "timeout_sec": 1})
        out = replay.run(self.store, "model", vlm=to_vlm)
        self.assertEqual(len(self.store.runs()), 1)
        self.assertEqual((out["summary"]["questions"], out["summary"]["ok"]), (2, 1))
        failed = [r for r in out["results"] if not r["ok"]]
        passed = [r for r in out["results"] if r["ok"]]
        self.assertEqual(len(failed), 1)
        self.assertEqual(len(passed), 1)
        self.assertEqual(failed[0]["got"], {"decision": "abstain", "reason": "timeout"})

    def test_model_whole_page_extra_and_p95(self):
        def reply(body):
            payload = json.loads(body["messages"][1]["content"][0]["text"])
            qid = payload["questions"][0]["id"]
            return json.dumps({
                "page": "Storage",
                "options": [
                    {"group": "SATA Port 1", "label": "Status", "value": "Enabled", "focus": "yes"},
                    {"group": "SATA Port 1", "label": "Invented", "value": "On", "focus": "no"},
                ],
                "answers": {qid: {"decision": "read", "page": "Storage", "group": "SATA Port 1",
                                  "label": "Status", "value": "Enabled", "focus": "yes"}},
            })

        _state, url = self.start_server(reply)
        vlm = readers.LocalVlmReader({"base_url": url, "model": "SampleModel-Q4", "timeout_sec": 3})
        cid = self.store.save(shot(options=PORTS), {"lines": []}, b"jpeg", "0.0+test")["id"]
        self.store.update(cid, whole_page=True, answers=[
            {"ask": "option", "decision": "read", "page": "Storage", "group": "SATA Port 1",
             "label": "Status", "value": "Enabled", "focus": "yes"},
        ])
        out = replay.run(self.store, "model", vlm=vlm)
        self.assertEqual((out["summary"]["questions"], out["summary"]["ok"], out["summary"]["extra"]), (2, 1, 1))
        self.assertIsNotNone(out["summary"]["p95_ms"])

    def test_hybrid_only_calls_model_on_hard_questions_and_tracks_helped_hurt(self):
        class FakeVlm:
            def __init__(self):
                self.calls = []

            def info(self):
                return {"name": "fake-vlm", "model": "m", "version": "t"}

            def answer_case(self, _frames, qs, whole_page=False):
                self.calls.append(([q["id"] for q in qs], whole_page))
                out = {}
                for q in qs:
                    if q["label"] == "Status":
                        # Rescues the ambiguous question (helped).
                        out[q["id"]] = {"decision": "read", "page": "Storage", "group": "SATA Port 1",
                                        "label": "Status", "value": "Enabled", "focus": "yes"}
                    else:
                        # Overclaims an unreadable missing-group question (hurt).
                        out[q["id"]] = {"decision": "read", "page": "Storage", "group": "SATA Port 0",
                                        "label": "Ghost", "value": "On", "focus": "no"}
                return {"answers": out, "options": None, "page": "Storage", "ms": 15, "model_used": True}

        fixture = json.loads((Path(__file__).with_name("fixtures") / "screen_text.json").read_text(encoding="utf-8"))
        cid = self.store.save(shot(options=[], page="Boot"), fixture, b"jpeg", "0.0+test")["id"]
        self.store.update(cid, answers=[
            {"ask": "page", "decision": "read", "page": "Boot"},
            {"ask": "option", "decision": "read", "page": "Storage", "group": "SATA Port 1",
             "label": "Status", "value": "Enabled", "focus": "yes"},
            {"ask": "option", "decision": "abstain", "group": "SATA Port 9",
             "label": "Ghost", "reason": "hidden"},
        ])
        fake = FakeVlm()
        out = replay.run(self.store, "hybrid", vlm=fake)
        # Page question was solved by rules directly so only the 2 hard questions went to VLM.
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual((len(fake.calls[0][0]), fake.calls[0][1]), (2, False))
        self.assertEqual(out["summary"]["hybrid"], {"model_calls": 1, "helped": 1, "hurt": 1})

    def test_blind_split_is_skipped_by_default(self):
        dev = self.store.save(shot(options=[head("Main"), row("Fast Boot", "On")]), {"lines": []}, b"1", "t")["id"]
        blind = self.store.save(shot(options=[head("Main"), row("Fast Boot", "Off")]), {"lines": []}, b"2", "t")["id"]
        self.store.update(dev, split="dev", answers=[{"ask": "page", "decision": "read", "page": "Storage"}])
        self.store.update(blind, split="blind", answers=[{"ask": "page", "decision": "read", "page": "Storage"}])
        normal = replay.run(self.store, "saved")
        self.assertEqual((normal["summary"]["screens"], normal["summary"]["blind_skipped"]), (1, 1))
        sealed = replay.run(self.store, "saved", split="blind")
        self.assertEqual((sealed["summary"]["screens"], sealed["summary"]["blind_skipped"]), (1, 0))
        self.assertEqual(sealed["results"][0]["case_id"], blind)

    def test_service_and_api_model_config_stay_lazy_and_loopback(self):
        tmp = Path(tempfile.mkdtemp(prefix="ba-vlm-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        service = Service(tmp)
        self.addCleanup(service.memory.close)
        self.assertFalse((tmp / "case_model.json").exists())
        self.assertFalse((tmp / "cases").exists())
        router = Api(service, {}, None)
        status, body = router.dispatch("GET", "/api/cases", {}, None)
        self.assertEqual((status, body["result"]["model"]["base_url"]), (200, readers.DEFAULT_URL))
        with self.assertRaises(ToolError) as ctx:
            router.dispatch("POST", "/api/cases/model", {}, {"base_url": "https://example.com/v1"})
        self.assertEqual((ctx.exception.code, ctx.exception.http), ("FORBIDDEN_ENDPOINT", 400))
        _state, url = self.start_server()
        status, body = router.dispatch("POST", "/api/cases/model", {}, {"base_url": url, "timeout_sec": 10})
        self.assertEqual((status, body["result"]["base_url"]), (200, url))
        self.assertTrue((tmp / "case_model.json").exists())
        status, body = router.dispatch("POST", "/api/cases/model/test", {}, {})
        self.assertEqual((status, body["result"]["selected"]), (200, "SampleModel-Q4"))


if __name__ == "__main__":
    unittest.main()
