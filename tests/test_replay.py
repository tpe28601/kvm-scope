"""Replaying saved cases: what counts as right, and what two results differ in."""

import json
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from kvm_scope.core import replay
from kvm_scope.core.cases import check_answer
from kvm_scope.core.errors import ToolError
from kvm_scope.core.service import Service
from test_cases import Base, shot  # noqa: E402

FIXTURES = Path(__file__).with_name("fixtures")


def row(label, value=None, focused=False, kind="choice"):
    return {"label": label, "value": value, "kind": kind, "focused": focused}


def head(label):
    return row(label, kind="section")


PORTS = [head("SATA Port 0"), row("Status", "Disabled"), row("Hot Plug", "Off"),
         head("SATA Port 1"), row("Status", "Enabled", focused=True), row("Hot Plug", "On")]


def right(**kw):
    return check_answer({"ask": "option", "decision": "read", "page": "Storage", "focus": "na", **kw})


def ask(question, *screens):
    got = replay.answer(list(screens), question)
    return got, replay.score(question, got)


class ScoreTests(unittest.TestCase):
    def test_a_whole_answer(self):
        q = right(group="SATA Port 1", label="Status", value="Enabled", focus="yes")
        got, s = ask(q, shot(options=PORTS))
        self.assertEqual((s["ok"], s["outcome"], s["wrong"]), (True, "right", []))
        self.assertEqual((got["group"], got["value"], got["focus"]), ("SATA Port 1", "Enabled", "yes"))

    def test_each_wrong_field_is_named_and_one_makes_the_whole_wrong(self):
        base = dict(group="SATA Port 1", label="Status", value="Enabled", focus="yes")
        for change, field in ((dict(value="Disabled"), "value"), (dict(focus="no"), "focus"), (dict(page="Power"), "page")):
            _got, s = ask(right(**base | change), shot(options=PORTS))
            self.assertEqual((s["ok"], s["outcome"], s["wrong"]), (False, "wrong", [field]))

    def test_no_focus_on_a_screen_for_the_mouse(self):
        rows = [head("Power"), row("Wake on LAN", "On")]
        for focus, ok in (("na", True), ("no", True), ("yes", False)):
            _got, s = ask(right(group="Power", label="Wake on LAN", value="On", focus=focus), shot(options=rows))
            self.assertEqual(s["ok"], ok, focus)

    def test_a_readable_option_not_found_is_refused_and_says_where_it_went_wrong(self):
        for q, field in ((right(group="SATA Port 2", label="Status", value="Enabled"), "group"),
                         (right(label="Aggressive LPM", value="On"), "label")):
            got, s = ask(q, shot(options=PORTS))
            self.assertEqual((got["reason"], s["outcome"], s["wrong"]), ("not_found", "refused", [field]))
        got, s = ask(right(label="Status", value="Enabled"), shot(options=PORTS))
        self.assertEqual((got["reason"], s["outcome"]), ("ambiguous", "refused"))

    def test_the_marked_option(self):
        q = check_answer({"ask": "focus", "decision": "read", "page": "Storage", "group": "SATA Port 1",
                          "label": "Status", "value": "Enabled"})
        self.assertTrue(ask(q, shot(options=PORTS))[1]["ok"])
        plain = [dict(o, focused=False) for o in PORTS]
        self.assertEqual(ask(q, shot(options=plain))[0]["reason"], "no_focus")
        other = [dict(o, focused=k == 1) for k, o in enumerate(PORTS)]
        self.assertEqual(ask(q, shot(options=other))[1]["wrong"], ["group", "value"])

    def test_screens_that_cannot_be_answered(self):
        cases = (
            (dict(stalled=True), "stalled", "stalled"),
            (dict(stable=False), "unstable", "unstable"),
            (dict(kind="os"), "not_setup", "not_setup"),
            (dict(kind="boot_menu"), "boot_menu", "boot_menu"),
            (dict(confidence=.3), "hidden", "unsure"),
            (dict(page=None), "hidden", "no_page"),
        )
        for state, right_reason, got_reason in cases:
            q = check_answer({"ask": "option", "decision": "abstain", "label": "Hot Plug", "group": "SATA Port 1", "reason": right_reason})
            got, s = ask(q, shot(options=PORTS, **state))
            self.assertEqual((got["decision"], got["reason"], s["outcome"]), ("abstain", got_reason, "right"))
        q_stalled = check_answer({"ask": "option", "decision": "abstain", "label": "Hot Plug", "group": "SATA Port 1", "reason": "stalled"})
        self.assertEqual(ask(q_stalled, shot(options=PORTS))[1]["outcome"], "overclaimed")
        # Right says stalled, but the screen is live and the option simply is not there.
        q_wrong_reason = check_answer({"ask": "option", "decision": "abstain", "label": "Missing", "reason": "stalled"})
        got, s = ask(q_wrong_reason, shot(options=PORTS))
        self.assertEqual((got["reason"], s["ok"], s["outcome"], s["wrong"]), ("not_found", False, "wrong", ["reason"]))
        # missing_group requires seeing the option under another heading, not missing the label completely.
        q_missing_group = check_answer({"ask": "option", "decision": "abstain", "label": "Status", "group": "SATA Port 9", "reason": "missing_group"})
        self.assertEqual(ask(q_missing_group, shot(options=PORTS))[1]["ok"], True)
        q_missing_label = check_answer({"ask": "option", "decision": "abstain", "label": "NoSuchOpt", "group": "SATA Port 9", "reason": "missing_group"})
        self.assertEqual(ask(q_missing_label, shot(options=PORTS))[1]["wrong"], ["reason"])

    def test_an_answer_without_its_heading_is_an_overclaim(self):
        q = check_answer({"ask": "option", "decision": "abstain", "label": "Status", "reason": "missing_group"})
        self.assertEqual(ask(q, shot(options=PORTS[4:]))[1]["outcome"], "overclaimed")

    def test_a_small_slip_is_right_but_counted(self):
        _got, s = ask(right(label="M.2 PCIe SSD", value="On"), shot(options=[row("M.2 PCle SSD", "On")]))
        self.assertEqual((s["ok"], s["near"]), (True, ["label"]))
        _got, s = ask(right(label="Delay", value="10"), shot(options=[row("Delay", "15")]))
        self.assertEqual(s["wrong"], ["value"])

    def test_the_heading_may_be_on_an_earlier_picture(self):
        q = right(group="SATA Port 1", label="Hot Plug", value="On", focus="no")
        first, second = shot(options=PORTS[:5]), shot(seq=2, options=PORTS[4:])
        self.assertEqual(ask(q, second)[1]["outcome"], "refused")
        got, s = ask(q, first, second)
        self.assertEqual((got["group"], s["ok"]), ("SATA Port 1", True))
        self.assertEqual(ask(q, first, shot(seq=2, page="Power", options=PORTS[4:]))[0]["reason"], "page_changed")

    def test_similar_page_names_are_told_apart(self):
        tabs = [{"name": "Processor", "selected": False}, {"name": "Processors", "selected": True}]
        first = shot(page="Processor", tabs=tabs, options=[row("C-States", "Enabled")])
        second = shot(seq=2, page="Processors", tabs=tabs, options=[row("Core Count", "All")])
        q = check_answer({"ask": "page", "decision": "read", "page": "Processor"})
        self.assertEqual(ask(q, first, second)[0]["reason"], "page_changed")
        got, s = ask(q, second)
        self.assertEqual((got["page"], s["ok"], s["outcome"], s["wrong"]), ("Processors", False, "wrong", ["page"]))
        q_boot = check_answer({"ask": "page", "decision": "read", "page": "Boot Configuration"})
        _got, s_boot = ask(q_boot, shot(page="B00t Configuration", options=[row("Fast Boot", "On")]))
        self.assertEqual((s_boot["ok"], s_boot["near"]), (True, ["page"]))

    def test_answers_are_checked(self):
        for bad in ({}, {"ask": "option", "decision": "read", "focus": "na"}, {"ask": "page", "decision": "read"},
                    {"ask": "option", "decision": "read", "label": "A", "focus": "maybe"},
                    {"ask": "focus", "decision": "abstain", "reason": "because"}, {"ask": "focus", "decision": "read"},
                    {"ask": "page", "decision": "read", "page": "x" * 999}, "x", None):
            with self.assertRaises(ToolError):
                check_answer(bad)


class RunTests(Base):
    def case(self, options=PORTS, answers=(), read=None, **state):
        saved = self.store.save(shot(options=options, **state), read or {"lines": []}, b"jpeg", "0.0+test")
        self.store.update(saved["id"], answers=[dict(ask="option", page="Storage", decision="read", focus="na") | a for a in answers])
        return saved["id"]

    def test_the_numbers(self):
        self.case(answers=[dict(group="SATA Port 0", label="Status", value="Disabled"),
                           dict(group="SATA Port 1", label="Status", value="Off"),
                           dict(label="Missing", value="Off"),
                           dict(label="Status", decision="abstain", reason="ambiguous")])
        self.case(answers=[dict(group="SATA Port 1", label="Hot Plug", decision="abstain", reason="hidden")])
        two = self.case(options=PORTS[:5], answers=[dict(group="SATA Port 1", label="Hot Plug", value="On")])
        self.store.save(shot(seq=2, options=PORTS[4:]), {"lines": []}, b"2", "0.0+test", case_id=two)
        self.case()                                              # without questions: not counted
        s = replay.run(self.store, "saved")["summary"]
        self.assertEqual((s["questions"], s["ok"], s["screens"]), (6, 3, 3))
        self.assertEqual(s["readable"], {"total": 4, "ok": 2, "refused": 1, "wrong": 1})
        self.assertEqual(s["unreadable"], {"total": 2, "ok": 1, "overclaimed": 1, "wrong_reason": 0})
        self.assertEqual((s["fields"]["value"], s["fields"]["label"]), (1, 1))
        self.assertEqual((s["single"]["questions"], s["scrolled"]["questions"], s["scrolled"]["ok"]), (5, 1, 1))

    def test_the_rules_run_again_on_the_stored_read(self):
        """The saved result may be wrong or old; "rules" parses the stored read of a real layout."""
        read = json.loads((FIXTURES / "screen_text.json").read_text(encoding="utf-8"))
        self.case(options=[], read=read, page="Wrong", answers=[dict(ask="page", page="Boot")])
        self.assertEqual(replay.run(self.store, "saved")["summary"]["ok"], 0)
        self.assertEqual(replay.run(self.store, "rules")["summary"]["ok"], 1)
        seen = []
        out = replay.run(self.store, "ocr", read=lambda jpeg: seen.append(jpeg) or dict(read, ms=7))
        self.assertEqual((out["summary"]["ok"], out["summary"]["ms"], seen), (1, 7, [b"jpeg"]))

    def test_a_stopped_picture_stays_stopped_when_read_again(self):
        read = json.loads((FIXTURES / "screen_text.json").read_text(encoding="utf-8"))
        self.case(read=read, stalled=True, answers=[dict(ask="page", decision="abstain", reason="stalled")])
        self.assertEqual(replay.run(self.store, "rules")["summary"]["unreadable"],
                         {"total": 1, "ok": 1, "overclaimed": 0, "wrong_reason": 0})

    def test_damaged_cases_are_listed_not_scored(self):
        a, b = (self.case(answers=[dict(label="Hot Plug", group="SATA Port 1", value="On")]) for _ in range(2))
        (self.store.dir / b / "frame-1.jpg").write_bytes(b"changed")
        c = self.case(answers=[dict(label="Hot Plug", group="SATA Port 1", value="On")])
        raw = json.loads((self.store.dir / c / "case.json").read_text(encoding="utf-8"))
        raw["frames"], raw["answers"] = [], None
        (self.store.dir / c / "case.json").write_text(json.dumps(raw), encoding="utf-8")
        out = replay.run(self.store, "saved")
        self.assertEqual(([r["case_id"] for r in out["results"]], sorted(e["case_id"] for e in out["errors"])),
                         ([a], sorted([b, c])))
        self.assertEqual(out["summary"]["errors"], 2)

    def test_no_result_when_ocr_fails_or_it_is_cancelled(self):
        self.case(answers=[dict(label="Hot Plug", group="SATA Port 1", value="On")])

        def broken(_jpeg):
            raise ToolError("OCR_FAILED", "x", 502)
        self.assertEqual(self.code(replay.run, self.store, "ocr", broken), "OCR_FAILED")
        self.assertIsNone(replay.run(self.store, "saved", cancelled=lambda: True))
        self.assertEqual(self.store.runs(), [])
        self.assertEqual(self.code(replay.run, self.store, "magic"), "INVALID_REQUEST")

    def test_compare(self):
        case = self.case(answers=[dict(label="Hot Plug", group="SATA Port 0", value="Off"),
                                  dict(label="Hot Plug", group="SATA Port 1", value="On"),
                                  dict(label="Status", group="SATA Port 1", value="Enabled")])
        old = replay.run(self.store, "saved")
        new = json.loads(json.dumps(old))
        new["id"] = "x"
        for k, outcome in ((0, "wrong"),):
            new["results"][k].update(ok=False, outcome=outcome)
        got = replay.compare(old, new)
        self.assertEqual((got["same_questions"], got["old_ok"], got["new_ok"], len(got["worse"]), len(got["better"])), (3, 3, 2, 1, 0))
        self.assertEqual(len(replay.compare(new, old)["better"]), 1)
        # An edited answer is another question; a note is not.
        answers = self.store.get(case)["answers"]
        answers[0]["value"], answers[1]["note"] = "On", "looked twice"
        self.store.update(case, answers=answers[:2])
        got = replay.compare(old, replay.run(self.store, "saved"))
        self.assertEqual((got["same_questions"], got["skipped"]), (1, {"edited": 1, "only_old": 1, "only_new": 0}))

    def test_whole_page_penalizes_extra_and_counts_missed(self):
        opts = [row("Fast Boot", "Enabled"), row("Fake Option 1", "On"), row("Fake Option 2", "Off")]
        cid = self.case(options=opts, answers=[dict(label="Fast Boot", value="Enabled")])
        plain = replay.run(self.store, "saved")["summary"]
        self.assertEqual((plain["questions"], plain["ok"], plain["extra"]), (1, 1, 0))
        self.store.update(cid, whole_page=True)
        out = replay.run(self.store, "saved")
        s = out["summary"]
        self.assertEqual((s["questions"], s["ok"], s["extra"], s["missed"]), (3, 1, 2, 0))
        self.assertEqual(s["unreadable"]["total"], 0)
        cmp_res = replay.compare(replay.run(self.store, "saved"), out)
        self.assertEqual((cmp_res["same_questions"], cmp_res["old_extra"], cmp_res["new_extra"]), (1, 2, 2))
        self.store.update(cid, answers=[dict(ask="option", page="Storage", decision="read", focus="na",
                                             label="Fast Boot", value="Enabled"),
                                        dict(ask="option", page="Storage", decision="read", focus="na",
                                             label="Missing Row", value="On")])
        missed = replay.run(self.store, "saved")["summary"]
        self.assertEqual((missed["missed"], missed["extra"]), (1, 2))

    def test_compare_skips_when_frames_change(self):
        cid = self.case(answers=[dict(label="Hot Plug", group="SATA Port 1", value="On")])
        old = replay.run(self.store, "saved")
        self.assertEqual(len(old["results"][0]["frames_sha256"]), 1)
        # Changing only the note keeps the question comparable.
        answers = self.store.get(cid)["answers"]
        answers[0]["note"] = "still same picture"
        self.store.update(cid, answers=answers)
        self.assertEqual(replay.compare(old, replay.run(self.store, "saved"))["same_questions"], 1)
        # Appending frame-2 changes the input set, so compare skips it.
        self.store.save(shot(seq=2, options=PORTS[4:]), {"lines": []}, b"jpeg-2", "0.0+test", case_id=cid)
        new = replay.run(self.store, "saved")
        got = replay.compare(old, new)
        self.assertEqual((got["same_questions"], got["skipped"]["edited"]), (0, 1))

    def test_wrong_abstain_reason_is_counted_apart_from_overclaim(self):
        self.case(answers=[dict(label="Missing", decision="abstain", reason="stalled")])
        s = replay.run(self.store, "saved")["summary"]
        self.assertEqual(s["unreadable"], {"total": 1, "ok": 0, "overclaimed": 0, "wrong_reason": 1})


class ServiceReplayTests(Base):
    def test_a_replay_touches_no_hardware_and_only_one_runs(self):
        service = Service(self.root)
        self.addCleanup(service.memory.close)
        case = service.cases.save(shot(options=PORTS), {"lines": []}, b"jpeg", "t")["id"]
        service.cases.update(case, answers=[dict(ask="page", decision="read", page="Storage")])

        class Never:
            def __getattr__(self, name):
                raise AssertionError(f"used {name}")
        service.video = service.kvm = service.settler = service.guard = service.permissions = Never()
        go, busy = threading.Event(), threading.Event()
        service.ocr.ensure = lambda: None

        def read(jpeg, layout):
            busy.set()
            go.wait(5)
            return {"lines": [], "width": 10, "height": 10, "ms": 1}
        service.ocr.read = read
        task = service.replay_cases("ocr")
        self.assertTrue(busy.wait(5))
        self.assertEqual(service.replay_status()["total"], 1)
        self.assertEqual(self.code(service.replay_cases, "saved"), "REPLAY_BUSY")
        go.set()
        for _ in range(500):
            if service.get_task(task["task_id"])["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(service.get_task(task["task_id"])["state"], "done")
        self.assertIsNone(service.replay_status())
        self.assertEqual(len(service.cases.runs()), 1)


if __name__ == "__main__":
    unittest.main()
