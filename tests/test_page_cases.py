"""Pages kept while the BIOS map is built: the map must not notice."""

import json
import shutil
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from kvm_scope.core import page_cases, replay  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from test_bios_nav import FakeSetup, MouseSetup, opt  # noqa: E402

Disk = namedtuple("Disk", "total used free")


class Scrolled(FakeSetup):
    """Shows ``window`` rows in a row, headings included, around the focus."""
    first = 0

    def read(self):
        rows, items = self.pages[self.page][1], self.items()
        out = super().read()
        at = next((k for k, o in enumerate(rows) if items and o is items[self.focus[self.page]]), 0)
        self.first = max(0, min(max(self.first, at - self.window + 1), at, max(0, len(rows) - self.window)))
        out["options"] = [{"label": o["label"], "value": o["value"], "kind": o["kind"], "focused": self.first + k == at}
                          for k, o in enumerate(rows[self.first:self.first + self.window])]
        return out


def text_setup(status="Enabled"):
    ports = [o for k in range(4) for o in (opt(f"SATA Port {k}", kind="section"),
                                          opt("Status", status if k == 1 else "Disabled", ["Enabled", "Disabled"]),
                                          opt("Hot Plug", "Off", ["Off", "On"]))]
    return Scrolled([("Main", [opt("BIOS Version", "1.4.2", kind="text")]), ("Storage", ports),
                     ("Boot", [opt("Fast Boot", "On", ["On", "Off"])])], window=7)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-pages-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.addCleanup(self.service.memory.close)
        self.service.register_sut("sut-a", "A", "kvm_only", {})
        self.service.set_permission("sut-a", "console_hid")
        self.service.page_cases.set(True)

    def build(self, fake, fail_at=None):
        """One bios_map_build; (task, what was pressed and clicked)."""
        s, count = self.service, [0]

        def read_screen(**_kw):
            count[0] += 1
            if count[0] == fail_at:
                raise ToolError("VIDEO_DEVICE_LOST", "x", 409)
            out = dict(fake.read(), seq=count[0], stable=True, stalled=False, frame_age_ms=5, captured_utc_ms=1,
                       width=1920, height=1080, ocr_mode="full", confidence=1.0)
            s.last_screen = out
            s._reads.append([out, {"lines": [], "n": count[0]}, b"frame %d" % count[0]])
            return out
        done = []
        s.read_screen = read_screen
        s.kvm.key = lambda sut, keys, repeat=1, **_kw: (done.append((keys, repeat)), fake.press(keys, repeat))
        s.click_at = lambda sut, x, y, action="click": (done.append((x, y, action)), fake.click(x, y, action))
        task = s.bios_action("sut-a", "map_build")
        for _ in range(1000):
            task = s.get_task(task["task_id"])
            if task["state"] != "running":
                break
            time.sleep(0.005)
        if s.page_cases.last:
            s.page_cases.last.wait(10)
        return task, done

    def cases(self):
        return {c["name"]: c for c in self.service.cases.list()}


class PageCaseTests(Base):
    def test_off_unless_switched_on_and_it_stays(self):
        fresh = page_cases.Switch(Path(self.root) / "elsewhere")
        self.assertFalse(fresh.on())
        self.assertTrue(Service(self.root).page_cases.on())
        self.service.page_cases.set(False)
        self.build(text_setup())
        self.assertEqual(self.service.cases.list(), [])
        self.assertFalse(self.service.cases.dir.exists())

    def test_every_page_with_answers_to_confirm(self):
        task, _done = self.build(text_setup())
        self.assertEqual(task["state"], "done", task)
        cases = self.cases()
        self.assertEqual(set(cases), {"Main", "Storage", "Boot"})
        storage = self.service.cases.full(cases["Storage"]["id"])
        self.assertGreater(len(storage["frames"]), 1)               # scrolled: one case, several pictures
        for k, frame in enumerate(storage["frames"], 1):            # picture and read are of one frame
            self.assertEqual(self.service.cases.frame(storage["id"], k), b"frame %d" % frame["read"]["n"])
            self.assertEqual(frame["seq"], frame["read"]["n"])
            self.assertEqual(frame["screen"]["page"], "Storage")
        self.assertTrue(all(a["pending"] for a in storage["answers"]))
        got = {(a.get("group"), a.get("label")): a.get("value") for a in storage["answers"]}
        self.assertEqual(got[("SATA Port 1", "Status")], "Enabled")
        self.assertEqual(len(got), 9)                               # the page and 4 x 2 options
        self.assertEqual((cases["Storage"]["answers"], cases["Storage"]["pending"]), (0, 9))
        self.assertNotIn("cases", json.dumps(task["result"]))       # the AI is told nothing about them

    def test_options_that_make_no_question_are_not_called_unread(self):
        twice = [opt("Port", kind="section")] + [opt("Status", v, ["On", "Off"]) for v in ("On", "Off")] + [opt("Speed", "Fast", ["Fast"])]
        self.build(FakeSetup([("Main", twice)]))
        store, case_id = self.service.cases, self.cases()["Main"]["id"]
        case = store.full(case_id)
        self.assertEqual((case["auto"]["not_asked"], "left_out" in case["auto"]), (2, False))
        self.assertIn("不是漏讀", case["auto"]["about"])
        # A case of an earlier version has the old name: it is still read, scored and replaced.
        path = store.dir / case_id / "case.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["auto"] = {k: v for k, v in raw["auto"].items() if k not in ("not_asked", "about")} | {"left_out": 2}
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(store.get(case_id)["auto"]["left_out"], 2)
        self.assertNotIn("damaged", store.list()[0])
        store.update(case_id, answers=[{k: v for k, v in a.items() if k != "pending"} for a in raw["answers"]])
        self.assertEqual(replay.run(store, "saved")["summary"]["ok"], 2)

    def test_only_confirmed_answers_count(self):
        self.build(text_setup())
        with self.assertRaises(ToolError) as ctx:
            replay.run(self.service.cases, "saved")
        self.assertEqual(ctx.exception.code, "NO_ANSWERS")
        case = self.service.cases.get(self.cases()["Storage"]["id"])
        answers = case["answers"]
        answers[1].pop("pending")
        answers[2] = dict(answers[2], value="On")
        answers[2].pop("pending")
        after = self.service.cases.update(case["id"], answers=answers)["answers"]
        self.assertEqual([a["id"] for a in after], [a["id"] for a in answers])
        s = replay.run(self.service.cases, "saved")["summary"]
        self.assertEqual((s["questions"], s["ok"], s["screens"]), (2, 1, 1))

    def test_building_again_does_not_pile_up(self):
        for _ in range(3):
            self.build(text_setup())
        self.assertEqual(len(self.service.cases.list()), 3)
        case = self.service.cases.get(self.cases()["Storage"]["id"])
        for a in case["answers"]:
            a.pop("pending")
        self.service.cases.update(case["id"], answers=case["answers"])
        self.build(text_setup())                                    # the same: the confirmed one stays alone
        self.assertEqual(len(self.service.cases.list()), 3)
        self.assertEqual((self.service.page_cases.last.saved, self.service.page_cases.last.same), (2, 1))
        for _ in range(2):
            self.build(text_setup("Disabled"))                      # reads differently: one more to confirm
        storage = [c for c in self.service.cases.list() if c["name"] == "Storage"]
        self.assertEqual(sorted((c["answers"], c["pending"]) for c in storage), [(0, 9), (9, 0)])

    def test_a_page_that_does_not_open_is_kept_too(self):
        task, _done = self.build(MouseSetup(stuck=(2,)))
        self.assertEqual(task["result"]["failed"], ["Storage"])
        cases = self.cases()
        self.assertEqual(set(cases), {"Overview", "Boot Configuration", "Performance", "Storage（建地圖時停在這裡）"})
        bad = cases["Storage（建地圖時停在這裡）"]
        self.assertEqual((bad["frames"], bad["pending"], bad["error"]["code"]), (1, 0, "PAGE_DID_NOT_OPEN"))
        boot = self.service.cases.full(cases["Boot Configuration"]["id"])
        self.assertTrue(all(f["screen"]["page"] == "Boot Configuration" for f in boot["frames"]))

    def test_what_was_kept_stays_when_the_map_stops(self):
        task, _done = self.build(text_setup(), fail_at=9)
        self.assertEqual(task["state"], "error")
        self.assertIn("Main", self.cases())
        self.assertTrue([c for c in self.cases().values() if c["error"]])
        self.assertFalse(self.service.page_cases.status()["last"]["running"])

    def test_similar_page_names_do_not_mix_frames(self):
        fake = FakeSetup([("Processor", [opt("C-States", "Enabled", ["Enabled", "Disabled"])]),
                          ("Processors", [opt("Core Count", "All", ["All", "1"])])])
        task, _done = self.build(fake)
        self.assertEqual(task["state"], "done", task)
        cases = self.cases()
        procs = self.service.cases.full(cases["Processors"]["id"])
        self.assertTrue(all(f["screen"]["page"] == "Processors" for f in procs["frames"]))
        self.assertGreaterEqual(len(procs["answers"]), 2)

    def test_same_platform_different_suts_do_not_overwrite(self):
        self.service.register_sut("sut-b", "A", "kvm_only", {})
        self.service.set_permission("sut-b", "console_hid")
        for sut_id in ("sut-a", "sut-b"):
            keeper = page_cases.Keeper(self.service.cases, "PlatformA", sut_id, lambda _s: None)
            keeper.close()
            keeper.wait(5)
            screen = dict(FakeSetup([("Main", [opt("BIOS Version", "1.4.2", kind="text")])]).read(),
                          seq=1, stable=True, stalled=False, frame_age_ms=5, captured_utc_ms=1,
                          width=1920, height=1080, ocr_mode="full", confidence=1.0)
            keeper._write("page", "Main", "Main", [(screen, {"lines": []}, sut_id.encode())], screen["options"])
        got = sorted(c["sut_id"] for c in self.service.cases.list())
        self.assertEqual(got, ["sut-a", "sut-b"])
        # Confirming sut-a must not skip saving sut-b even when the page reads identically.
        first = next(c for c in self.service.cases.list() if c["sut_id"] == "sut-a")
        answers = [{k: v for k, v in a.items() if k != "pending"} for a in self.service.cases.get(first["id"])["answers"]]
        self.service.cases.update(first["id"], answers=answers)
        # Drop sut-b and re-save it; sut-a stays untouched and sut-b is saved again.
        second = next(c for c in self.service.cases.list() if c["sut_id"] == "sut-b")
        self.service.cases.delete(second["id"])
        keeper = page_cases.Keeper(self.service.cases, "PlatformA", "sut-b", lambda _s: None)
        keeper.close()
        keeper.wait(5)
        screen = dict(FakeSetup([("Main", [opt("BIOS Version", "1.4.2", kind="text")])]).read(),
                      seq=1, stable=True, stalled=False, frame_age_ms=5, captured_utc_ms=1,
                      width=1920, height=1080, ocr_mode="full", confidence=1.0)
        keeper._write("page", "Main", "Main", [(screen, {"lines": []}, b"sut-b-2")], screen["options"])
        self.assertEqual((keeper.saved, keeper.same), (1, 0))
        self.assertEqual(sorted(c["sut_id"] for c in self.service.cases.list()), ["sut-a", "sut-b"])

    def test_overlapping_keepers_leave_one_untouched_case(self):
        import threading
        real_save = self.service.cases.save_page

        def slow_save(*args):
            time.sleep(0.05)
            return real_save(*args)

        def make_screen(val, seq):
            return dict(FakeSetup([("Main", [opt("BIOS Version", val, kind="text")])]).read(),
                        seq=seq, stable=True, stalled=False, frame_age_ms=5, captured_utc_ms=1,
                        width=1920, height=1080, ocr_mode="full", confidence=1.0)

        k1 = page_cases.Keeper(self.service.cases, "PlatformA", "sut-a", lambda _s: None)
        k2 = page_cases.Keeper(self.service.cases, "PlatformA", "sut-a", lambda _s: None)
        k1.close(); k2.close(); k1.wait(5); k2.wait(5)
        with mock.patch.object(self.service.cases, "save_page", side_effect=slow_save):
            t1 = threading.Thread(target=k1._write, args=("page", "Main", "Main", [(make_screen("1.0", 1), {"lines": []}, b"1")], [opt("BIOS Version", "1.0", kind="text")]))
            t2 = threading.Thread(target=k2._write, args=("page", "Main", "Main", [(make_screen("1.1", 2), {"lines": []}, b"2")], [opt("BIOS Version", "1.1", kind="text")]))
            t1.start(); t2.start()
            t1.join(5); t2.join(5)
        self.assertEqual(len(self.service.cases.list()), 1)


class TheMapComesFirstTests(Base):
    def runs(self, make, **kw):
        task, done = self.build(make(), **kw)
        result = dict(task.get("result") or {})
        result.pop("saved", None)
        error = (task.get("error") or {}).get("code")
        _version, pages = self.service.memory.bios_map(self.service._sut_platform("sut-a"))
        return task["state"], error, result, done, pages

    def test_the_same_map_and_the_same_keys_on_off_or_broken(self):
        makes = {"text": (text_setup, {}), "mouse": (MouseSetup, {}), "stuck": (lambda: MouseSetup(stuck=(2,)), {}),
                 "stops": (text_setup, {"fail_at": 9}), "changes": (lambda: MouseSetup(counts_up=True), {})}
        broken = OSError(28, "No space left on device")
        for name, (make, kw) in makes.items():
            self.service.page_cases.set(False)
            plain = self.runs(make, **kw)
            self.service.page_cases.set(True)
            self.assertEqual(self.runs(make, **kw), plain, name)
            for target, bad in (("kvm_scope.core.cases._atomic_write", broken), ("kvm_scope.core.page_cases.questions", ValueError()),
                                ("kvm_scope.core.page_cases.Keeper._put", MemoryError()), ("kvm_scope.core.page_cases.useful", KeyError()),
                                ("kvm_scope.core.page_cases.Keeper.__init__", RuntimeError("no thread")),
                                ("kvm_scope.core.page_cases.shutil.disk_usage", broken)):
                with self.subTest(setup=name, broken=target), mock.patch(target, side_effect=bad):
                    self.assertEqual(self.runs(make, **kw), plain)

    def test_a_slow_disk_does_not_hold_the_map_up(self):
        real = self.service.cases.save_page

        def slow(*args):
            time.sleep(0.4)
            return real(*args)
        self.service.cases.save_page = slow
        with mock.patch.object(page_cases.Keeper, "wait", lambda self, timeout=None: None):
            began = time.monotonic()
            task, _done = self.build(text_setup())
        self.assertEqual(task["state"], "done")
        self.assertLess(time.monotonic() - began, 0.4)
        self.service.page_cases.last._thread.join(10)
        self.assertEqual(self.service.page_cases.last.saved, 3)

    def test_a_full_disk_keeps_the_earlier_cases_and_leaves_no_rest(self):
        self.build(text_setup())
        before = sorted(c["id"] for c in self.service.cases.list())
        with mock.patch.object(page_cases.shutil, "disk_usage", return_value=Disk(1, 1, 10)):
            self.build(text_setup("Disabled"))
        last = self.service.page_cases.status()["last"]
        self.assertEqual((last["saved"], last["not_saved"]), (0, 3))
        self.assertIn("1 GB", last["error"])
        with mock.patch("kvm_scope.core.cases._atomic_write", side_effect=OSError(28, "full")):
            self.build(text_setup("Disabled"))
        self.assertEqual(sorted(c["id"] for c in self.service.cases.list()), before)
        self.assertEqual(sorted(p.name for p in self.service.cases.dir.iterdir() if p.is_dir()), sorted(before + ["runs"]))


if __name__ == "__main__":
    unittest.main()
