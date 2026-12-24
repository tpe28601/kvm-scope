"""Test cases: what is kept, what is refused, and that nothing leaves this PC."""

import io
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from kvm_scope.core.cases import CaseStore
from kvm_scope.core.errors import ToolError
from kvm_scope.core.service import Service

JPEG = b"\xff\xd8 made up picture \xff\xd9"


def shot(seq=1, page="Storage", options=(), kind="bios", **more):
    return {"kind": kind, "page": page, "options": list(options), "seq": seq, "captured_utc_ms": 5, "frame_age_ms": 40,
            "stalled": False, "stable": True, "width": 1920, "height": 1080, "ocr_mode": "full", "confidence": 1.0, **more}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ba-cases-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = CaseStore(self.root)

    def save(self, screen=None, jpeg=JPEG, **kw):
        return self.store.save(screen or shot(), {"lines": [], "width": 1920, "height": 1080}, jpeg, "0.0+test", **kw)

    def code(self, fn, *args, **kw):
        with self.assertRaises(ToolError) as ctx:
            fn(*args, **kw)
        return ctx.exception.code


class CaseTests(Base):
    def test_the_picture_is_kept_byte_for_byte_with_its_state(self):
        saved = self.save(shot(seq=7, stalled=True, stable=False), sut_id="sut-a")
        self.assertEqual((saved["name"], saved["frames"], saved["not_steady"]), ("Storage", 1, True))
        self.assertEqual(self.store.frame(saved["id"], 1), JPEG)
        frame = self.store.full(saved["id"])["frames"][0]
        self.assertEqual((frame["seq"], frame["frame_age_ms"], frame["stalled"], frame["stable"], frame["tool_version"]),
                         (7, 40, True, False, "0.0+test"))
        self.assertIn("read", frame)
        self.assertNotIn("read", self.store.get(saved["id"])["frames"][0])

    def test_frames_of_a_scrolled_page(self):
        first = self.save(shot(seq=1))
        self.assertEqual(self.code(self.save, shot(seq=1), case_id=first["id"]), "SAME_FRAME")
        self.assertEqual(self.save(shot(seq=2), jpeg=b"two", case_id=first["id"])["frames"], 2)
        self.assertEqual(self.store.frame(first["id"], 2), b"two")
        self.assertEqual(len(self.store.list()), 1)

    def test_a_changed_picture_is_not_used(self):
        case = self.save()["id"]
        (self.store.dir / case / "frame-1.jpg").write_bytes(b"other")
        self.assertEqual(self.code(self.store.frame, case, 1), "CASE_DAMAGED")

    def test_ids_do_not_leave_the_folder(self):
        self.save()
        for bad in ("..", "../suts", "runs", "", None, "20260101T000000Z-aaaaaa"):
            self.assertEqual(self.code(self.store.get, bad), "CASE_NOT_FOUND", bad)
            self.assertEqual(self.code(self.store.delete, bad), "CASE_NOT_FOUND", bad)
        self.assertEqual(self.code(self.store.run, "../../x"), "RUN_NOT_FOUND")

    def test_a_damaged_case_does_not_hide_the_others(self):
        good, bad = self.save()["id"], self.save()["id"]
        (self.store.dir / bad / "case.json").write_text("{", encoding="utf-8")
        self.assertEqual({c["id"]: "damaged" in c for c in self.store.list()}, {good: False, bad: True})
        self.store.delete(bad)
        self.assertEqual([c["id"] for c in self.store.list()], [good])

    def test_structurally_damaged_cases_do_not_break_list(self):
        import json
        good = self.save()["id"]
        base = self.store.full(good)
        broken = [
            [],
            dict(base, frames=[]),
            dict(base, answers=None),
            dict(base, answers=[123]),
            dict(base, answers=[{"id": "a", "ask": "bad"}]),
            dict(base, auto=None),
            dict(base, frames=[dict(base["frames"][0], screen=None)]),
        ]
        bad_ids = []
        for idx, data in enumerate(broken):
            bad_id = f"20261224T00000{idx}Z-bad00{idx}"
            folder = self.store.dir / bad_id
            folder.mkdir(parents=True)
            if isinstance(data, dict):
                data = dict(data, id=bad_id)
            (folder / "case.json").write_text(json.dumps(data), encoding="utf-8")
            bad_ids.append(bad_id)
        listed = {c["id"]: "damaged" in c for c in self.store.list()}
        self.assertFalse(listed[good])
        for bad_id in bad_ids:
            self.assertTrue(listed[bad_id], bad_id)

    def test_the_folder_warns_and_is_ignored_by_git(self):
        self.assertEqual(self.store.list(), [])
        self.assertFalse(self.store.dir.exists())           # nothing is made before the first save
        self.save()
        self.assertEqual((self.store.dir / ".gitignore").read_text(encoding="utf-8"), "*\n")
        self.assertIn("序號", (self.store.dir / "README.txt").read_text(encoding="utf-8"))

    def test_whole_page_requires_confirmed_answers(self):
        cid = self.store.save_page([(shot(), {"lines": []}, JPEG)], "0.0+test", "Storage", "sut-a",
                                   {"touched": False}, [{"ask": "page", "decision": "read", "page": "Storage"}])
        self.assertEqual(self.code(self.store.update, cid, whole_page=True), "INVALID_REQUEST")
        confirmed = [{k: v for k, v in a.items() if k != "pending"} for a in self.store.get(cid)["answers"]]
        updated = self.store.update(cid, answers=confirmed, whole_page=True)
        self.assertTrue(updated["whole_page"])
        self.assertTrue(self.store.list()[0]["whole_page"])

    def test_stale_revision_is_rejected(self):
        import json
        cid = self.save()["id"]
        win_a = self.store.get(cid)
        win_b = self.store.get(cid)
        self.assertEqual((win_a["revision"], win_b["revision"]), (1, 1))
        after_a = self.store.update(cid, answers=[{"ask": "page", "decision": "read", "page": "Storage"}],
                                    revision=win_a["revision"])
        self.assertEqual(after_a["revision"], 2)
        self.assertEqual(self.code(self.store.update, cid, name="Stale", answers=win_b["answers"],
                                   revision=win_b["revision"]), "CASE_CONFLICT")
        self.assertEqual(len(self.store.get(cid)["answers"]), 1)
        # Older files without revision still load as revision 1 and update cleanly.
        path = self.store.dir / cid / "case.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.pop("revision")
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(self.store.get(cid)["revision"], 1)
        self.assertEqual(self.store.update(cid, name="Legacy", revision=1)["revision"], 2)

    def test_failed_append_removes_orphan_picture(self):
        from unittest import mock
        cid = self.save(shot(seq=1))["id"]
        with mock.patch("kvm_scope.core.cases._atomic_write", side_effect=OSError(28, "disk full")):
            self.assertEqual(self.code(self.save, shot(seq=2), jpeg=b"orphan", case_id=cid), "CASE_NOT_SAVED")
        on_disk = sorted(p.name for p in (self.store.dir / cid).glob("frame-*.jpg"))
        self.assertEqual(on_disk, ["frame-1.jpg"])
        self.assertEqual(len(self.store.full(cid)["frames"]), 1)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-cases-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.addCleanup(self.service.memory.close)

    def look(self, seq, jpeg, text="Storage"):
        """One read_screen of a made-up frame."""
        read = {"lines": [], "width": 1920, "height": 1080, "ms": 3, "text": text}
        meta = {"seq": seq, "captured_utc_ms": 9}
        self.service.settler.wait = lambda *a, **k: {"meta": meta, "jpeg": jpeg, "read": read, "stable": True,
                                                     "moving": [], "frame_age_ms": 12, "stalled": False}
        self.service.framediff.check = lambda *a, **k: {"changed": True}
        return self.service.read_screen()

    def test_the_screen_shown_is_saved_not_a_newer_one(self):
        self.look(4, b"four")
        self.look(5, b"five")
        saved = self.service.save_case(4)
        self.assertEqual(self.service.cases.frame(saved["id"], 1), b"four")
        frame = self.service.cases.full(saved["id"])["frames"][0]
        self.assertEqual((frame["seq"], frame["screen"]["seq"]), (4, 4))
        with self.assertRaises(ToolError) as ctx:
            self.service.save_case(3)
        self.assertEqual(ctx.exception.code, "SCREEN_GONE")

    def test_a_picture_that_stopped_since_is_saved_as_stopped(self):
        self.look(4, b"four")
        self.service.video.frame = lambda wait_ms=0: ({"seq": 4, "captured_utc_ms": 0}, b"four")
        self.service.framediff.check = lambda *a, **k: {"changed": False}
        self.assertTrue(self.service.read_screen(since=4)["stalled"])
        frame = self.service.cases.full(self.service.save_case(4)["id"])["frames"][0]
        self.assertEqual((frame["stalled"], frame["stable"]), (True, False))

    def test_a_memory_package_never_takes_a_case_along(self):
        self.look(4, b"SECRET-SCREEN")
        case = self.service.save_case(4)["id"]
        path = f"cases/{case}/frame-1.jpg"
        other = Path(self.root) / "sessions" / "shot.txt"
        other.write_bytes(b"ORDINARY-PROOF")
        self.service.memory.save_verified_procedure(name="p", steps=[{"action": "a", "expected": "b"}], evidence=[
            {"type": "frame", "path": path, "note": "x"},
            {"type": "frame", "path": "sessions/shot.txt", "note": "y"}])
        data, _manifest = self.service.memory.export_project()
        with zipfile.ZipFile(io.BytesIO(data)) as pack:
            packed = b"".join(pack.read(n) for n in pack.namelist())
        self.assertIn(b"ORDINARY-PROOF", packed)
        self.assertNotIn(b"SECRET-SCREEN", packed)
        self.assertIsNone(self.service.memory._evidence_file({"path": path}))
        self.assertIsNone(self.service.memory._evidence_file({"path": f"suts/../{path}"}))


if __name__ == "__main__":
    unittest.main()
