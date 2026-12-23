"""Mem-1：Operational Memory（core/memory.py、/api/memory/* HTTP 契約）。

Session Checkpoint 是 Mem-1 旗艦功能：任務進度必須扛得住 daemon 重啟。
其餘記憶（observation／procedure／search／invalidate／device／ui）為純資料
操作，一併在此驗證「未驗證不得存入」的學習鐵律（計畫 §12.3）。
"""

from http.client import HTTPConnection
from pathlib import Path
import json
import shutil
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(REPO))

from kvm_scope import web  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.memory import MemoryManager  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402
from kvm_scope.web_api import Api  # noqa: E402

MANIFEST = {"id": "kvm-scope", "version": "0.4.0"}


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-mem-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.storage = Storage(self.root)
        self.mem = MemoryManager(self.storage)
        self.addCleanup(lambda: self.mem.close())

    def reopen(self):
        """Simulate a daemon restart: fresh manager over the same files."""
        self.mem.close()
        self.mem = MemoryManager(self.storage)


class SchemaAndStatusTests(ManagerCase):
    def test_schema_created_and_status(self):
        st = self.mem.status()
        self.assertTrue(st["available"])
        self.assertIn("fts5", st)
        self.assertEqual(st["counts"]["session_active"], 0)
        self.assertTrue(self.mem.db_path.exists())

    def test_reopen_same_db_ok(self):
        self.mem.update_session_state("sut-a", goal="g")
        self.reopen()
        self.assertTrue(self.mem.available())
        self.assertEqual(self.mem.get_session_state(sut_id="sut-a")["goal"], "g")


class OldDutColumnTests(ManagerCase):
    def test_v2_database_with_dut_id_is_renamed(self):
        self.mem.update_session_state("sut-a", goal="g")
        self.mem.close()
        import sqlite3
        db = sqlite3.connect(str(self.mem.db_path))   # turn it back into a 0.7.0 database
        for table in ("observations", "session_state"):
            db.execute(f"ALTER TABLE {table} RENAME COLUMN sut_id TO dut_id")
        db.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
        db.commit()
        db.close()
        self.mem = MemoryManager(self.storage)
        self.assertTrue(self.mem.available(), self.mem.unavailable_reason())
        self.assertEqual(self.mem.get_session_state(sut_id="sut-a")["goal"], "g")


class SessionCheckpointTests(ManagerCase):
    def test_create_then_restore_after_restart(self):
        cp = self.mem.update_session_state(
            "sut-a", goal="Secure Boot 驗證", progress=["開 log 收集"],
            next_step=["按 F2 進 Setup"], last_verified="看到 POST done 於 log offset 1200")
        self.assertEqual(cp["status"], "active")
        self.assertEqual(cp["state"]["progress"], ["開 log 收集"])
        self.reopen()
        got = self.mem.get_session_state(sut_id="sut-a")
        self.assertEqual(got["task_id"], cp["task_id"])
        self.assertEqual(got["goal"], "Secure Boot 驗證")
        self.assertEqual(got["state"]["next"], ["按 F2 進 Setup"])
        self.assertIn("POST done", got["last_verified"])

    def test_partial_merge_keeps_other_fields(self):
        cp = self.mem.update_session_state("sut-a", goal="g1", progress=["a"])
        cp2 = self.mem.update_session_state("sut-a", task_id=cp["task_id"],
                                            current={"screen": "Setup Main"})
        self.assertEqual(cp2["goal"], "g1")
        self.assertEqual(cp2["state"]["progress"], ["a"])
        self.assertEqual(cp2["state"]["current"], {"screen": "Setup Main"})

    def test_same_sut_reuses_current_handle(self):
        cp1 = self.mem.update_session_state("sut-a", goal="g")
        cp2 = self.mem.update_session_state("sut-a", progress=["x"])
        self.assertEqual(cp1["task_id"], cp2["task_id"])

    def test_done_checkpoint_not_reused_as_current(self):
        cp1 = self.mem.update_session_state("sut-a", goal="g")
        self.mem.update_session_state("sut-a", status="done")
        cp3 = self.mem.update_session_state("sut-a", goal="new task")
        self.assertNotEqual(cp3["task_id"], cp1["task_id"])
        self.assertEqual(self.mem.get_session_state(sut_id="sut-a")["task_id"], cp3["task_id"])

    def test_task_id_cannot_cross_sut(self):
        cp = self.mem.update_session_state("sut-a", goal="g")
        with self.assertRaises(ToolError) as ctx:
            self.mem.update_session_state("sut-b", task_id=cp["task_id"])
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")

    def test_status_enum_and_task_id_shape(self):
        with self.assertRaises(ToolError):
            self.mem.update_session_state("sut-a", status="frozen")
        with self.assertRaises(ToolError):
            self.mem.update_session_state("sut-a", task_id="bad id/../x")

    def test_size_caps(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.update_session_state("sut-a", progress=["x" * 2000] * 40)
        self.assertEqual(ctx.exception.code, "MEMORY_TOO_LARGE")
        with self.assertRaises(ToolError):
            self.mem.update_session_state("sut-a", goal="y" * 3000)

    def test_get_none_and_list_and_not_found(self):
        self.assertEqual(self.mem.get_session_state(sut_id="sut-a")["state"], "none")
        self.mem.update_session_state("sut-a", goal="g")
        listing = self.mem.get_session_state()
        self.assertEqual(listing["state"], "list")
        self.assertEqual(len(listing["tasks"]), 1)
        with self.assertRaises(ToolError) as ctx:
            self.mem.get_session_state(task_id="task-20200101-deadbeef")
        self.assertEqual(ctx.exception.code, "CHECKPOINT_NOT_FOUND")

    def test_bad_sut_id_rejected(self):
        with self.assertRaises(ToolError):
            self.mem.update_session_state("CON", goal="g")


class ObservationTests(ManagerCase):
    def test_candidate_ok(self):
        obs = self.mem.save_observation(kind="debug", summary="PL2303TA 無 Win11 驅動")
        self.assertEqual(obs["verified"], "candidate")
        self.assertTrue(obs["id"].startswith("obs-"))

    def test_observed_requires_evidence(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.save_observation(kind="debug", summary="x", verified="observed")
        self.assertEqual(ctx.exception.code, "EVIDENCE_REQUIRED")

    def test_verified_level_not_settable_here(self):
        for bad in ("verified", "invalidated"):
            with self.assertRaises(ToolError):
                self.mem.save_observation(kind="debug", summary="x", verified=bad)

    def test_kind_and_summary_validated(self):
        with self.assertRaises(ToolError):
            self.mem.save_observation(kind="bogus", summary="x")
        with self.assertRaises(ToolError):
            self.mem.save_observation(kind="misc", summary="   ")

    def test_observed_with_manual_evidence_ok(self):
        obs = self.mem.save_observation(
            kind="session_note", summary="F2 熱鍵在 1.2.7 版會跳過 splash",
            verified="observed", evidence=[{"type": "manual", "note": "目視三次"}],
            sut_id="sut-a", platform="DemoBoardA", bios_version="1.2.7")
        self.assertEqual(obs["verified"], "observed")
        self.assertEqual(len(json.loads(obs["evidence"])), 1)


class EvidenceTests(ManagerCase):
    def test_unknown_session_rejected(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.add_evidence([{"type": "log_slice", "session_id": "nope"}])
        self.assertEqual(ctx.exception.code, "EVIDENCE_SESSION_NOT_FOUND")

    def test_evidence_needs_a_real_reference(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.add_evidence([{"type": "manual"}])
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")

    def test_bad_type_and_sha(self):
        with self.assertRaises(ToolError):
            self.mem.add_evidence([{"type": "vibes", "note": "x"}])
        with self.assertRaises(ToolError):
            self.mem.add_evidence([{"type": "export", "sha256": "abc"}])

    def test_export_evidence_with_sha_ok(self):
        ids = self.mem.add_evidence([{"type": "export", "sha256": "a" * 64}])
        self.assertEqual(len(ids), 1)


class ProcedureTests(ManagerCase):
    GOOD_STEPS = [{"action": "重開 SUT", "expected": "log 出現 BIOS 版本行"},
                  {"action": "搜尋版本字串", "expected": "抓到 1.2.7"}]

    def test_requires_every_step_expected(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.save_verified_procedure(
                name="p", steps=[{"action": "按 F2"}],
                evidence=[{"type": "manual", "note": "n"}])
        self.assertEqual(ctx.exception.code, "STEP_NOT_CHECKABLE")

    def test_requires_evidence(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.save_verified_procedure(name="p", steps=self.GOOD_STEPS)
        self.assertEqual(ctx.exception.code, "EVIDENCE_REQUIRED")

    def test_requires_validation_method(self):
        with self.assertRaises(ToolError):
            self.mem.save_verified_procedure(
                name="p", steps=self.GOOD_STEPS,
                evidence=[{"type": "manual", "note": "n"}], validation_method="trustme")

    def test_verified_procedure_saved_as_draft(self):
        proc = self.mem.save_verified_procedure(
            name="BIOS Version Check", steps=self.GOOD_STEPS,
            applies_when={"platform": "DemoBoardA", "bios_version_min": "1.2.0"},
            evidence=[{"type": "manual", "note": "两次重放成功"}],
            validation_method="retried")
        self.assertEqual(proc["verified"], "verified")
        self.assertEqual(proc["status"], "draft")  # Skill released 要人工審核（Mem-4）
        self.assertEqual(proc["platform"], "DemoBoardA")

    def test_supersede_marks_old_deprecated(self):
        p1 = self.mem.save_verified_procedure(
            name="v1", steps=self.GOOD_STEPS, evidence=[{"type": "manual", "note": "n"}])
        p2 = self.mem.save_verified_procedure(
            name="v2", steps=self.GOOD_STEPS, evidence=[{"type": "manual", "note": "n"}],
            supersedes=p1["id"])
        self.assertEqual(self.mem._row("procedures", p1["id"])["verified"], "invalidated")
        self.assertEqual(self.mem._row("procedures", p1["id"])["status"], "deprecated")
        self.assertEqual(p2["supersedes"], p1["id"])
        with self.assertRaises(ToolError):
            self.mem.save_verified_procedure(
                name="v3", steps=self.GOOD_STEPS, evidence=[{"type": "manual", "note": "n"}],
                supersedes="proc-20200101-ffffffff")

    def test_list_default_verified_only(self):
        self.mem.save_observation(kind="misc", summary="x")  # candidate, 不同表
        p = self.mem.save_verified_procedure(
            name="keep", steps=self.GOOD_STEPS, evidence=[{"type": "manual", "note": "n"}])
        names = [x["name"] for x in self.mem.list_procedures()["procedures"]]
        self.assertEqual(names, ["keep"])
        out = self.mem.list_procedures(platform="DemoBoardA")["procedures"]
        self.assertEqual(out, [])
        p2 = self.mem.save_verified_procedure(
            name="match", steps=self.GOOD_STEPS, evidence=[{"type": "manual", "note": "n"}],
            applies_when={"platform": "DemoBoardA"})
        out = self.mem.list_procedures(platform="DemoBoardA")["procedures"]
        self.assertEqual([x["name"] for x in out], ["match"])
        self.assertEqual(self.mem._row("procedures", p["id"])["name"], "keep")
        self.assertEqual(self.mem._row("procedures", p2["id"])["platform"], "DemoBoardA")


class ReadByIdTests(ManagerCase):
    def proc(self, name="p", **kw):
        return self.mem.save_verified_procedure(
            name=name, steps=[{"action": "按 F2", "expected": "看到 Setup"}],
            preconditions=["已關機"], evidence=[{"type": "manual", "note": "錄影 3"}], **kw)["id"]

    def refused(self, *args, **kw):
        with self.assertRaises(ToolError) as ctx:
            self.mem.get(*args, **kw)
        return ctx.exception

    def test_a_procedure_comes_back_whole(self):
        got = self.mem.get(self.proc(applies_when={"platform": "A"}))
        self.assertEqual(got["steps"], [{"action": "按 F2", "expected": "看到 Setup"}])
        self.assertEqual((got["preconditions"], got["applies_when"]), (["已關機"], {"platform": "A"}))
        self.assertEqual([(e["type"], e["note"]) for e in got["evidence"]], [("manual", "錄影 3")])

    def test_an_observation_found_by_search_is_read_in_full(self):
        long = "x" * 900
        self.mem.save_observation(kind="misc", summary="熱鍵 " + long, payload={"at": [1, 2]})
        hit = self.mem.search("熱鍵", verified_only=False)["hits"][0]
        self.assertLess(len(hit["preview"]), 400)
        got = self.mem.get(hit["id"], project_id=hit["project_id"])
        self.assertEqual((got["summary"], got["payload"]), ("熱鍵 " + long, {"at": [1, 2]}))
        self.assertEqual((got["verified"], got["evidence"]), ("candidate", []))

    def test_another_project_must_be_named(self):
        self.mem.create_project("other", "Other")
        mid = self.proc(project_id="other")
        self.assertEqual(self.refused(mid).code, "MEMORY_NOT_FOUND")
        self.assertEqual(self.mem.get(mid, project_id="other")["id"], mid)

    def test_invalidated_is_refused_and_names_the_replacement(self):
        old = self.proc()
        new = self.proc("p2", supersedes=old)
        err = self.refused(old)
        self.assertEqual(err.code, "MEMORY_INVALIDATED")
        self.assertIn(new, err.message)
        self.mem.invalidate_memory(new, "錯了")
        self.assertNotIn("proc-", self.refused(new).message.replace(new, ""))

    def test_the_oldest_of_a_chain_names_the_valid_one(self):
        a = self.proc("a")
        b = self.proc("b", supersedes=a)
        c = self.proc("c", supersedes=b)
        d = self.proc("d", supersedes=c)
        for old in (a, b, c):
            message = self.refused(old).message
            self.assertIn(d, message)
            self.assertEqual(message.count("proc-"), 2)
        self.mem.invalidate_memory(d, "錯了")
        self.assertEqual(self.refused(a).message.count("proc-"), 1)

    def test_a_replacement_leaves_other_projects_alone(self):
        self.mem.create_project("other", "Other")
        old = self.proc(project_id="other")
        count = lambda t: self.mem._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
        before = count("procedures"), count("evidence")
        with self.assertRaises(ToolError) as ctx:
            self.proc("new", supersedes=old)
        self.assertEqual(ctx.exception.code, "MEMORY_NOT_FOUND")
        self.assertIn("project_id", ctx.exception.message)
        self.assertEqual((count("procedures"), count("evidence")), before)
        self.assertEqual(self.mem.get(old, project_id="other")["verified"], "verified")
        new = self.proc("new", supersedes=old, project_id="other")
        self.assertIn(new, self.refused(old, project_id="other").message)

    def test_unknown_ids(self):
        for bad in ("obs-1", "task-1", "ev-1", "' OR 1=1"):
            self.assertEqual(self.refused(bad).code, "MEMORY_NOT_FOUND")


class SearchTests(ManagerCase):
    def setUp(self):
        super().setUp()
        self.mem.save_observation(kind="debug", summary="UGREEN 無 HDMI 訊號回 0xC00D3704")
        self.proc = self.mem.save_verified_procedure(
            name="Secure Boot Verification",
            steps=[{"action": "F2 進 Setup", "expected": "Security 頁可見 Secure Boot"}],
            applies_when={"platform": "DemoBoardA"},
            evidence=[{"type": "manual", "note": "n"}])

    def test_verified_only_default_hides_candidate(self):
        r = self.mem.search("0xC00D3704")
        self.assertEqual(r["count"], 0)
        r = self.mem.search("0xC00D3704", verified_only=False)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["hits"][0]["kind"], "debug")

    def test_kinds_filter(self):
        r = self.mem.search("Secure Boot", kinds=["procedure"])
        self.assertEqual([h["id"] for h in r["hits"]], [self.proc["id"]])
        r = self.mem.search("Secure Boot", kinds=["device"])
        self.assertEqual(r["count"], 0)

    def test_platform_filter_across_tables(self):
        # debug_notes 沒有 applies_when 欄，platform 過濾不可炸 SQL
        r = self.mem.search("Secure", platform="DemoBoardA", verified_only=False)
        self.assertEqual([h["id"] for h in r["hits"]], [self.proc["id"]])

    def test_invalidated_excluded(self):
        self.mem.invalidate_memory(self.proc["id"], "BIOS 改版選單改變")
        r = self.mem.search("Secure Boot")
        self.assertEqual(r["count"], 0)

    def test_empty_query_browses_newest_first(self):
        # 瀏覽模式：空白 query 依時間倒序回全部（不再是 INVALID_REQUEST），
        # 並沿用同樣的 verified_only／kinds 規則
        r = self.mem.search("")
        self.assertTrue(r["browse"])
        self.assertEqual([h["id"] for h in r["hits"]], [self.proc["id"]])  # candidate 預設不被看見
        time.sleep(0.02)  # Windows 時鐘解析度 ~16ms：確保與 setUp 寫入的 updated_utc_ms 不同
        newer = self.mem.save_observation(kind="misc", summary="browse newest")
        r = self.mem.search("   ", verified_only=False)  # 純空白也算浏览
        self.assertTrue(r["browse"])
        self.assertEqual(r["count"], 3)
        self.assertEqual(r["hits"][0]["id"], newer["id"])  # 最新一筆排最前

    def test_browse_respects_kinds_and_invalidated(self):
        self.mem.invalidate_memory(self.proc["id"], "BIOS 改版選單改變")
        r = self.mem.search("", verified_only=False, kinds=["procedure"])
        self.assertEqual(r["count"], 0)
        r = self.mem.search("", verified_only=False)
        self.assertEqual([h["kind"] for h in r["hits"]], ["debug"])

    def test_browse_limit_takes_newest_not_scan_order(self):
        # LIMIT 前必須 ORDER BY：否則 SQLite 回掃描序前 N 筆，
        # 表列數超過 limit 時「最近 N 筆」會取錯（reviewer 抓出）。
        # 自鋪舊列（可辨識摘要），不依賴 setUp 的內容
        for i in range(4):
            self.mem.save_observation(kind="misc", summary=f"filler {i}")
            time.sleep(0.02)
        r = self.mem.search("", verified_only=False, limit=2)
        self.assertEqual(r["count"], 2)
        self.assertEqual([h["preview"] for h in r["hits"]], ["filler 3", "filler 2"])

    def test_browse_kinds_filter_not_starved_by_limit(self):
        # kinds 過濾要下沉到 SQL：行內過濾在 LIMIT 之後，
        # 想要的 kind 可能被其他 kind 擠出子集（reviewer 抓出）
        for _ in range(3):
            self.mem.save_observation(kind="debug", summary="filler debug")
            time.sleep(0.02)
        needle = self.mem.save_observation(kind="misc", summary="needle misc")
        r = self.mem.search("", verified_only=False, kinds=["misc"], limit=3)
        self.assertEqual([h["id"] for h in r["hits"]], [needle["id"]])


class InvalidateTests(ManagerCase):
    def test_requires_reason(self):
        obs = self.mem.save_observation(kind="misc", summary="x")
        with self.assertRaises(ToolError):
            self.mem.invalidate_memory(obs["id"], "  ")

    def test_unknown_or_unparseable_id(self):
        with self.assertRaises(ToolError) as ctx:
            self.mem.invalidate_memory("nope-123", "reason")
        self.assertEqual(ctx.exception.code, "MEMORY_NOT_FOUND")
        obs = self.mem.save_observation(kind="misc", summary="x")
        with self.assertRaises(ToolError) as ctx:
            self.mem.invalidate_memory("obs-19700101-00000000", "reason")
        self.assertEqual(ctx.exception.code, "MEMORY_NOT_FOUND")

    def test_soft_delete_keeps_row(self):
        obs = self.mem.save_observation(kind="misc", summary="keep me")
        self.mem.invalidate_memory(obs["id"], "過時")
        row = self.mem._row("observations", obs["id"])
        self.assertEqual(row["verified"], "invalidated")


class DeviceAndUiMapTests(ManagerCase):
    def test_device_profile_missing_and_found(self):
        self.assertFalse(self.mem.get_device_profile(sut_id="sut-a")["found"])
        with self.assertRaises(ToolError):
            self.mem.get_device_profile()
        # simulate Mem-2 auto-registration
        from kvm_scope.core.storage import now_ms
        self.mem._insert("devices", {
            "device_key": "vid:345f-pid:2130", "sut_id": "sut-a", "platform": "DemoBoardA",
            "bios_version": "1.2.7", "bios_source": "uart_log",
            "capabilities": json.dumps({"video": True}), "ports": json.dumps({"log": "COM10"}),
            "source": "auto", "verified": "observed", "notes": "UGREEN 卡",
            "created_utc_ms": now_ms(), "updated_utc_ms": now_ms()})
        prof = self.mem.get_device_profile(sut_id="sut-a")
        self.assertTrue(prof["found"])
        self.assertEqual(prof["device_key"], "vid:345f-pid:2130")
        self.assertEqual(prof["capabilities"], {"video": True})

    def test_bios_map_is_replaced_per_version(self):
        pages = [{"name": "Main", "options": [{"label": "BIOS Version", "kind": "text", "value": "1.0"}]},
                 {"name": "Boot", "options": [{"label": "Fast Boot", "kind": "choice", "value": "Off"}]}]
        self.assertEqual(self.mem.save_bios_map("DemoBoard", "1.0", pages, "tabs")["pages"], 2)
        again = self.mem.save_bios_map("DemoBoard", "1.0", pages[:1], "tabs")
        self.assertEqual(again["replaced"], 2)
        version, got = self.mem.bios_map("DemoBoard")
        self.assertEqual((version, [p["name"] for p in got]), ("1.0", ["Main"]))
        self.mem.save_bios_map("DemoBoard", "1.1", pages, "menu")
        version, got = self.mem.bios_map("DemoBoard")
        self.assertEqual((version, got[1]["options"][0]["label"]), ("1.1", "Fast Boot"))
        ui = self.mem.get_ui_map(platform="DemoBoard", bios_version="1.1")
        self.assertEqual([e["action"] for e in ui["edges"]], ["Down"])
        self.assertEqual(self.mem.bios_map("Other"), (None, []))

    def test_ui_map_empty_and_filled(self):
        out = self.mem.get_ui_map(platform="DemoBoard")
        self.assertEqual(out["nodes"], [])
        self.assertIn("bios_map_build", out["note"])
        from kvm_scope.core.storage import now_ms
        for nid, title in (("uin-20261208-aaaa0001", "Main"), ("uin-20261208-aaaa0002", "Security")):
            self.mem._insert("ui_nodes", {
                "id": nid, "platform": "DemoBoard", "bios_version": "1.0", "title": title,
                "anchors": json.dumps([title]), "screenshot": "", "source": "auto",
                "verified": "verified", "created_utc_ms": now_ms(), "updated_utc_ms": now_ms()})
        self.mem._insert("ui_edges", {
            "id": "uie-20261208-bbbb0001", "from_node": "uin-20261208-aaaa0001",
            "to_node": "uin-20261208-aaaa0002", "action": "select Security",
            "evidence": "[]", "verified": "verified",
            "created_utc_ms": now_ms(), "updated_utc_ms": now_ms()})
        out = self.mem.get_ui_map(platform="DemoBoard")
        self.assertEqual(len(out["nodes"]), 2)
        self.assertEqual(len(out["edges"]), 1)


class DegradationTests(unittest.TestCase):
    """Reviewer severe/medium 回歸：DB 壞了記憶降級 503，daemon 必須活著。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-memdeg-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_memory_dir_is_a_file_degrades_not_raises(self):
        # memory 路徑被佔用（同名檔）：init 不得把 OSError 竄出到 Service()
        Path(self.root, "memory").write_text("occupied", encoding="utf-8")
        mem = MemoryManager(self.root)
        self.addCleanup(mem.close)
        self.assertFalse(mem.available())
        self.assertTrue(mem.unavailable_reason())
        with self.assertRaises(ToolError) as ctx:
            mem.update_session_state("sut-a", goal="g")
        self.assertEqual(ctx.exception.code, "MEMORY_UNAVAILABLE")
        self.assertEqual(ctx.exception.http, 503)
        st = mem.status()
        self.assertFalse(st["available"])
        self.assertIn("reason", st)

    def test_corrupt_db_degrades_and_service_survives(self):
        mem_dir = Path(self.root, "memory")
        mem_dir.mkdir(parents=True)
        (mem_dir / "memory.db").write_bytes(b"this is not a sqlite file" * 40)
        svc = Service(self.root)  # daemon 啟動路徑：記憶壞了也要起得來
        self.assertFalse(svc.memory.available())
        self.assertEqual(svc.service_status()["session_active"], 0)
        with self.assertRaises(ToolError) as ctx:
            svc.session_get(sut_id="sut-a")
        self.assertEqual(ctx.exception.code, "MEMORY_UNAVAILABLE")

    def test_runtime_db_error_maps_to_503_not_500(self):
        # 開檔成功後連線被無效化（模擬執行中 DB 失效）
        self.service = Service(self.root)
        self.service.memory.close()
        self.service.memory._db = None
        with self.assertRaises(ToolError) as ctx:
            self.service.memory_search(query="x")
        self.assertEqual(ctx.exception.code, "MEMORY_UNAVAILABLE")

    def test_midflight_table_loss_gives_503_not_500(self):
        # _guarded 直擊：available() 仍 True 但 execute 拋 sqlite3.Error
        mem = MemoryManager(self.root)
        self.addCleanup(mem.close)
        with mem._lock:
            mem._db.execute("DROP TABLE observations")
            mem._db.commit()
        with self.assertRaises(ToolError) as ctx:
            mem.search("anything", verified_only=False)
        self.assertEqual(ctx.exception.code, "MEMORY_UNAVAILABLE")
        self.assertEqual(ctx.exception.http, 503)

    def test_service_state_survives_midflight_db_error(self):
        # M-1 回歸：/api/state 用的 session_active 查詢壞掉時不得拖垮整個 state
        svc = Service(self.root)
        with svc.memory._lock:
            svc.memory._db.execute("DROP TABLE session_state")
            svc.memory._db.commit()
        st = svc.service_status()  # 修復前：ToolError 竄出
        self.assertTrue(st["memory_available"])  # 連線還在
        self.assertEqual(st["session_active"], 0)

    def test_evidence_captured_ts_must_be_int(self):
        mem = MemoryManager(self.root)
        self.addCleanup(mem.close)
        with self.assertRaises(ToolError) as ctx:
            mem.add_evidence([{"type": "manual", "note": "n",
                               "captured_utc_ms": {"bad": "dict"}}])
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")


class ReviewerGapTests(ManagerCase):
    def test_invalidate_evidence_and_task_ids_reject_with_guidance(self):
        obs = self.mem.save_observation(
            kind="misc", summary="x", evidence=[{"type": "manual", "note": "n"}])
        ev_id = json.loads(obs["evidence"])[0]
        with self.assertRaises(ToolError) as ctx:
            self.mem.invalidate_memory(ev_id, "try")
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")
        self.assertIn("子記錄", ctx.exception.message)
        cp = self.mem.update_session_state("sut-a", goal="g")
        with self.assertRaises(ToolError) as ctx:
            self.mem.invalidate_memory(cp["task_id"], "try")
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")

    def test_devices_hit_in_search_uses_device_key_as_id(self):
        from kvm_scope.core.storage import now_ms
        self.mem._insert("devices", {
            "device_key": "vid:345f-pid:2130", "sut_id": "sut-a",
            "platform": "DemoBoardA", "bios_version": None, "bios_source": "",
            "capabilities": "{}", "ports": "{}", "source": "auto",
            "verified": "verified", "notes": "UGREEN 擷取卡 notes 可搜到此行",
            "created_utc_ms": now_ms(), "updated_utc_ms": now_ms()})
        r = self.mem.search("UGREEN")
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["hits"][0]["id"], "vid:345f-pid:2130")
        self.assertEqual(r["hits"][0]["kind"], "device")

    def test_like_wildcards_in_query_are_literal(self):
        self.mem.save_observation(kind="misc", summary="12 low", verified="candidate")
        # 舊行為 "%12%low%" 會誤命中；跳脫後應查無
        self.assertEqual(self.mem.search("12%low", verified_only=False)["count"], 0)
        self.assertEqual(self.mem.search("12 low", verified_only=False)["count"], 1)


class ServiceWiringTests(ManagerCase):
    def test_service_status_fields(self):
        svc = Service(self.root)
        st = svc.service_status()
        self.assertTrue(st["memory_available"])
        self.assertEqual(st["session_active"], 0)
        svc.session_update("sut-a", goal="g")
        self.assertEqual(svc.service_status()["session_active"], 1)
        events = svc.events("sut-a")["events"]
        self.assertIn("memory.session_update", [e["type"] for e in events])


class MemoryApiTests(unittest.TestCase):
    """HTTP 契約：/api/memory/*（含 next 欄位對映、驗證錯誤、事件記錄）。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-memapi-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.service = Service(self.root)
        self.server = web.bind_server(0, 8820)
        self.server.hub_origins = web.loopback_origins(8700)
        self.server.api = Api(self.service, MANIFEST, self.server)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.service.memory.close)
        self.addCleanup(self._stop)
        self.port = self.server.server_port

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"X-Toolbox-Request": "1"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        conn.close()
        return resp.status, (json.loads(data) if data else None)

    def test_status_and_session_roundtrip(self):
        status, body = self.request("GET", "/api/memory/status")
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["available"])
        status, body = self.request("POST", "/api/memory/session", {
            "sut_id": "sut-a", "goal": "boot fail 分析", "progress": ["已收集 log"],
            "next": ["比對上次成功 boot"], "last_verified": "找到 ERROR: PCIe link down"})
        self.assertEqual(status, 200)
        task_id = body["result"]["task_id"]
        status, body = self.request("GET", "/api/memory/session?sut_id=sut-a")
        self.assertEqual(body["result"]["task_id"], task_id)
        self.assertEqual(body["result"]["state"]["next"], ["比對上次成功 boot"])
        status, body = self.request("GET", "/api/memory/session")
        self.assertEqual(body["result"]["state"], "list")

    def test_session_validation(self):
        status, body = self.request("POST", "/api/memory/session",
                                    {"sut_id": "sut-a", "progress": "not-a-list"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "INVALID_REQUEST")
        status, body = self.request("POST", "/api/memory/session", {"goal": "no sut"})
        self.assertEqual(status, 400)

    def test_observation_routes(self):
        status, body = self.request("POST", "/api/memory/observation", {
            "kind": "debug", "summary": "F2 無回應因 USB keyboard 未列舉",
            "platform": "DemoBoardB"})
        self.assertEqual(status, 201)
        status, body = self.request("POST", "/api/memory/observation",
                                    {"kind": "debug", "summary": "x", "verified": "observed"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "EVIDENCE_REQUIRED")
        status, body = self.request("GET", "/api/memory/search?query=keyboard&verified_only=0")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["count"], 1)

    def test_search_route_empty_query_is_browse_mode(self):
        # 不帶 query 參數＝瀏覽模式（200 + browse:True），不再回 400
        self.request("POST", "/api/memory/observation",
                     {"kind": "misc", "summary": "browse route note"})
        status, body = self.request("GET", "/api/memory/search?verified_only=0")
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["browse"])
        self.assertGreaterEqual(body["result"]["count"], 1)

    def test_brief_route_and_session_recent_events(self):
        self.request("POST", "/api/memory/session", {"sut_id": "sut-b", "goal": "brief route"})
        status, body = self.request("GET", "/api/memory/brief")
        self.assertEqual(status, 200)
        self.assertIn("brief route", body["result"]["text"])
        status, body = self.request("GET", "/api/memory/session?sut_id=sut-b")
        self.assertEqual(status, 200)
        self.assertIn("recent_events", body["result"])
        self.assertFalse(body["result"]["stale"])

    def test_search_route_rejects_overlong_query(self):
        # HTTP 端比照 MCP schema 的 200 字元上限（三入口行為一致）
        status, body = self.request("GET", "/api/memory/search?query=" + "x" * 201)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "INVALID_REQUEST")

    def test_procedure_and_invalidate_routes(self):
        status, body = self.request("POST", "/api/memory/procedure", {
            "name": "TXT Verification",
            "steps": [{"action": "enable Intel TXT", "expected": "GETVIT 於 log 出現"}],
            "evidence": [{"type": "manual", "note": "重放成功"}],
            "validation_method": "retried", "applies_when": {"platform": "DemoBoard"}})
        self.assertEqual(status, 201)
        pid = body["result"]["id"]
        status, body = self.request("GET", "/api/memory/procedures?platform=DemoBoard")
        self.assertEqual([p["name"] for p in body["result"]["procedures"]], ["TXT Verification"])
        status, body = self.request("POST", "/api/memory/invalidate",
                                    {"id": pid, "reason": "新 BIOS 選單已變"})
        self.assertEqual(status, 200)
        status, body = self.request("GET", "/api/memory/procedures")
        self.assertEqual(body["result"]["procedures"], [])

    def test_device_and_uimap_routes_found_false(self):
        status, body = self.request("GET", "/api/memory/device?sut_id=sut-z")
        self.assertEqual(status, 200)
        self.assertFalse(body["result"]["found"])
        status, body = self.request("GET", "/api/memory/ui_map?platform=DemoBoard")
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["nodes"], [])
