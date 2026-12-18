"""Mem-1.5：專案作用域記憶與匯出匯入（§12.10）。

覆蓋：專案 CRUD／切換、各記憶方法的 project_id 作用域、v1→v2 遷移、
.bamem.zip 匯出匯入（provenance、冪等、衝突策略、checksum 拒收、dry-run、
證據檔、schema 攔截）。匯入的記憶必帶 imported_from，第一次重用仍要三段
檢查（本檔只驗資料層標記；強制檢查是 Mem-4 行為）。
"""

from http.client import HTTPConnection
from pathlib import Path
import base64
import hashlib
import io
import json
import re
import shutil
import sqlite3
import tempfile
import threading
import unittest
import zipfile

REPO = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(REPO))

from kvm_scope import web  # noqa: E402
from kvm_scope.core import memory  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.memory import MemoryManager, SCHEMA_VERSION  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402
from kvm_scope.web_api import Api  # noqa: E402

MANIFEST = {"id": "kvm-scope", "version": "0.4.0"}


class ProjectCase(unittest.TestCase):
    """兩個 manager＝兩台機器（A 匯出、B 匯入），各自獨立資料夾。"""

    def setUp(self):
        self.dirs = []
        self.mem = self.make_manager()
        self.addCleanup(lambda: self.mem.close())

    def make_manager(self):
        root = tempfile.mkdtemp(prefix="ba-proj-")
        self.dirs.append(root)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        mem = MemoryManager(Storage(root))
        self.addCleanup(lambda: mem.close())
        return mem

    def error_code(self, fn, *a, **kw):
        try:
            fn(*a, **kw)
        except ToolError as exc:
            return exc.code
        self.fail("預期 ToolError")


class ProjectLifecycleTests(ProjectCase):
    def test_default_project_exists_and_current(self):
        self.assertEqual(self.mem.current_project(), "default")
        self.assertEqual(self.mem.get_current_project()["project"]["id"], "default")
        res = self.mem.list_projects()
        self.assertEqual(res["current_project"], "default")
        self.assertTrue([p for p in res["projects"] if p["id"] == "default"][0]["is_current"])

    def test_create_update_and_switch(self):
        p = self.mem.create_project(project_id="demo-board", name="Demo 家族",
                                    platforms=["DemoBoardPkg"], note="DT")
        self.assertEqual(p["id"], "demo-board")
        self.assertEqual(self.mem.update_project("demo-board", name="Demo DT")["name"], "Demo DT")
        self.mem.set_current_project("demo-board")
        self.assertEqual(self.mem.current_project(), "demo-board")
        res = self.mem.list_projects()
        self.assertTrue([q for q in res["projects"] if q["id"] == "demo-board"][0]["is_current"])

    def test_validation(self):
        self.assertEqual(self.error_code(self.mem.create_project, project_id="bad id",
                                         name="x"), "INVALID_REQUEST")
        self.assertEqual(self.error_code(self.mem.create_project, name=""), "INVALID_REQUEST")
        self.assertEqual(self.error_code(self.mem.create_project, name="x",
                                         platforms=["a" * 65]), "INVALID_REQUEST")
        self.mem.create_project(project_id="demo-board", name="T")
        self.assertEqual(self.error_code(self.mem.create_project, project_id="demo-board",
                                         name="dup"), "PROJECT_EXISTS")
        self.assertEqual(self.error_code(self.mem.set_current_project, "ghost"),
                         "PROJECT_NOT_FOUND")
        self.assertEqual(self.error_code(self.mem.update_project, "ghost", name="x"),
                         "PROJECT_NOT_FOUND")

    def test_memory_scoped_per_project(self):
        self.mem.create_project(project_id="a", name="A")
        self.mem.create_project(project_id="b", name="B")
        self.mem.save_observation("debug", "alpha 專屬觀察 XYZQ", project_id="a")
        # 預設只看專案 a
        self.assertEqual(self.mem.search("XYZQ", verified_only=False,
                                         project_id="a")["count"], 1)
        self.assertEqual(self.mem.search("XYZQ", verified_only=False,
                                         project_id="b")["count"], 0)
        # 切到 b 之後搜尋預設也看不到 a
        self.mem.set_current_project("b")
        self.assertEqual(self.mem.search("XYZQ", verified_only=False)["count"], 0)
        hits = self.mem.search("XYZQ", verified_only=False, cross_projects=True)
        self.assertEqual(hits["count"], 1)

    def test_session_state_scoped_per_project(self):
        self.mem.create_project(project_id="a", name="A")
        cp = self.mem.update_session_state("sut-x", goal="A 的任務", project_id="a")
        self.assertEqual(cp["project_id"], "a")
        # 同 SUT 在別的專案是另一條任務（各專案各自追蹤）
        cp2 = self.mem.update_session_state("sut-x", goal="default 的任務")
        self.assertNotEqual(cp2["task_id"], cp["task_id"])
        listed = self.mem.get_session_state()
        self.assertEqual([t["task_id"] for t in listed["tasks"]], [cp2["task_id"]])
        listed_a = self.mem.get_session_state(project_id="a")
        self.assertEqual([t["task_id"] for t in listed_a["tasks"]], [cp["task_id"]])
        self.assertEqual(listed_a["project_id"], "a")

    def test_procedure_and_lists_scoped(self):
        self.mem.create_project(project_id="a", name="A")
        proc = self.mem.save_verified_procedure(
            "開機到 Shell", [{"action": "power on", "expected": "Shell>",
                              "evidence": ["手動重放成功"]}],
            evidence=[{"type": "manual", "note": "重放成功"}],
            validation_method="retried", project_id="a")
        self.assertEqual([p["id"] for p in
                          self.mem.list_procedures(project_id="a")["procedures"]],
                         [proc["id"]])
        self.assertEqual(self.mem.list_procedures(project_id="default")["procedures"], [])

    def test_status_reports_current_project(self):
        self.assertIn("current_project", self.mem.status())


    def test_invalidate_requires_same_project(self):
        # 跨專案 invalidate 需明示 project_id（防止 A 專案的 agent 失效 B 的記憶）
        self.mem.create_project(project_id="other-p", name="他專案")
        obs = self.mem.save_observation("debug", "他專案觀察 PKGINV")  # 落在 default
        self.assertEqual(self.error_code(self.mem.invalidate_memory,
                                         obs["id"], "理由", "other-p"),
                         "MEMORY_NOT_FOUND")
        res = self.mem.invalidate_memory(obs["id"], "過時")  # 目前專案＝default
        self.assertEqual(res["verified"], "invalidated")


class MigrationTests(unittest.TestCase):
    """v1（無 project_id）→ v2：既有列落入 default，不資料重寫。"""

    V1_DDL = re.sub(r"^  (?:project_id|imported_from) TEXT NOT NULL DEFAULT '[^']*',\n",
                    "", memory._SCHEMA, flags=re.M)
    V1_DDL = re.sub(r"-- Projects \(Mem-1\.5[^\n]*\n"
                    r"CREATE TABLE IF NOT EXISTS projects \(.*?\);\n",
                    "\n", V1_DDL, flags=re.S)

    def test_v1_db_migrates_to_v2(self):
        root = tempfile.mkdtemp(prefix="ba-mig-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        db_path = Path(root) / "memory" / "memory.db"
        db_path.parent.mkdir(parents=True)
        assert "project_id" not in self.V1_DDL and "projects" not in self.V1_DDL
        db = sqlite3.connect(db_path)
        db.executescript(self.V1_DDL)
        db.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '1')")
        db.execute("INSERT INTO observations (id, kind, summary, created_utc_ms,"
                   " updated_utc_ms) VALUES ('obs-old', 'debug', '舊觀察 LEGACY', 1, 1)")
        db.execute("INSERT INTO session_state (task_id, sut_id, goal, status,"
                   " created_utc_ms, updated_utc_ms)"
                   " VALUES ('task-old', 'sut-a', '舊任務', 'active', 1, 1)")
        db.commit()
        db.close()

        mem = MemoryManager(root)
        self.addCleanup(lambda: mem.close())
        self.assertTrue(mem.available())
        self.assertEqual(mem.current_project(), "default")
        self.assertEqual(mem.search("LEGACY", verified_only=False)["count"], 1)
        cp = mem.get_session_state(task_id="task-old")
        self.assertEqual(cp["project_id"], "default")
        with sqlite3.connect(db_path) as db2:
            self.assertEqual(db2.execute("SELECT value FROM meta"
                                         " WHERE key='schema_version'").fetchone()[0], str(SCHEMA_VERSION))

    def test_newer_schema_still_refused(self):
        root = tempfile.mkdtemp(prefix="ba-mig2-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        db_path = Path(root) / "memory" / "memory.db"
        db_path.parent.mkdir(parents=True)
        db = sqlite3.connect(db_path)
        db.executescript(memory._SCHEMA)
        db.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '99')")
        db.commit()
        db.close()
        mem = MemoryManager(root)
        self.addCleanup(lambda: mem.close())
        self.assertFalse(mem.available())


class ExportImportTests(ProjectCase):
    def seed(self, mem=None):
        """一個來源專案含 observation＋procedure（各有證據），回傳封包位元組。"""
        mem = mem or self.mem
        mem.save_observation("debug", "封包觀察 PKG1", platform="Demo",
                             evidence=[{"type": "manual", "note": "證據一"}],
                             verified="observed")
        mem.save_verified_procedure(
            "封包流程", [{"action": "step", "expected": "ok", "evidence": ["重放"]}],
            evidence=[{"type": "export", "note": "log 匯出"}],
            validation_method="retried")
        blob, manifest = mem.export_project()
        return blob, manifest

    def test_export_package_shape(self):
        blob, manifest = self.seed()
        self.assertEqual(manifest["format_version"], 1)
        self.assertEqual(manifest["project"]["id"], "default")
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = set(zf.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("memory/observations.jsonl", names)
            self.assertIn("memory/procedures.jsonl", names)
            self.assertNotIn("memory/session_state.jsonl", names)  # 預設不含 checkpoint
            self.assertEqual(json.loads(zf.read("manifest.json"))["files"],
                             manifest["files"])

    def test_import_roundtrip_with_provenance(self):
        blob, _ = self.seed()
        other = self.make_manager()
        res = other.import_package(blob)
        self.assertEqual(res["source_project"], "default")
        self.assertEqual(res["inserted"].get("observations"), 1)
        self.assertEqual(res["inserted"].get("procedures"), 1)
        obs = other.search("PKG1", verified_only=False)["hits"][0]
        self.assertEqual(obs["verified"], "observed")
        self.assertTrue(obs["imported_from"].startswith("import:default@"))
        proc = other.list_procedures()["procedures"][0]
        self.assertEqual(proc["imported_from"], obs["imported_from"])
        # 來源機不受影響
        self.assertEqual(self.mem.search("PKG1", verified_only=False)["count"], 1)

    def test_import_old_package_with_dut_id(self):
        self.mem.save_observation("debug", "OLDPKG", sut_id="bench-a")
        blob, _ = self.mem.export_project()
        src, out = zipfile.ZipFile(io.BytesIO(blob)), io.BytesIO()
        manifest = json.loads(src.read("manifest.json"))
        manifest["schema_version"] = 2
        with zipfile.ZipFile(out, "w") as zf:
            for name in src.namelist():
                data = src.read(name)
                if name == "memory/observations.jsonl":
                    data = data.replace(b'"sut_id"', b'"dut_id"')
                    manifest["files"][name]["sha256"] = hashlib.sha256(data).hexdigest()
                if name != "manifest.json":
                    zf.writestr(name, data)
            zf.writestr("manifest.json", json.dumps(manifest))
        other = self.make_manager()
        self.assertEqual(other.import_package(out.getvalue())["inserted"].get("observations"), 1)
        row = other._db.execute("SELECT sut_id FROM observations WHERE summary='OLDPKG'").fetchone()
        self.assertEqual(row[0], "bench-a")

    def test_import_into_named_target_project(self):
        blob, _ = self.seed()
        other = self.make_manager()
        other.create_project(project_id="mine", name="我的")
        res = other.import_package(blob, target_project="mine")
        self.assertEqual(res["target_project"], "mine")
        # 落在 mine 專案；default（其他專案）看不到
        self.assertEqual(other.search("PKG1", verified_only=False,
                                      project_id="mine")["count"], 1)
        self.assertEqual(other.search("PKG1", verified_only=False,
                                      project_id="default")["count"], 0)

    def test_cross_project_copy_then_idempotent(self):
        # 同一包匯進兩個專案＝各專案各一份（id 跨專案不共用）；同專案重複匯入＝冪等
        blob, _ = self.seed()
        other = self.make_manager()
        other.create_project(project_id="p1", name="P1")
        other.create_project(project_id="p2", name="P2")
        r1 = other.import_package(blob, target_project="p1")
        self.assertEqual(r1["inserted"].get("observations"), 1)
        r2 = other.import_package(blob, target_project="p2")
        self.assertEqual(r2["inserted"].get("observations"), 1)  # p2 是獨立複本
        # 同專案再來一次：全部 same，不產生重複
        r1b = other.import_package(blob, target_project="p1")
        self.assertEqual(r1b["inserted"], {})
        self.assertGreaterEqual(r1b["skipped_same"], 1)
        self.assertEqual(other.search("PKG1", verified_only=False, project_id="p1")["count"], 1)
        self.assertEqual(other.search("PKG1", verified_only=False, project_id="p2")["count"], 1)

    def test_reimport_is_noop(self):
        blob, _ = self.seed()
        other = self.make_manager()
        other.import_package(blob)
        res = other.import_package(blob)
        self.assertEqual(res["inserted"], {})
        self.assertEqual(res["skipped_same"], 4)  # 2 obs/proc 列＋2 證據列

    def test_conflict_keep_both(self):
        blob, _ = self.seed()
        other = self.make_manager()
        first = other.import_package(blob)
        obs_id = other.search("PKG1", verified_only=False)["hits"][0]["id"]
        # 本機改掉同一筆 → 再匯入來源原版：衝突、keep-both 並存
        with other._lock:
            other._db.execute("UPDATE observations SET summary='本機改過 PKG1'"
                              " WHERE id=?", (obs_id,))
            other._db.commit()
        res = other.import_package(blob)
        self.assertEqual(res["kept_both"], 1)
        self.assertEqual(res["inserted"].get("observations"), 1)
        hits = other.search("PKG1", verified_only=False)["hits"]
        self.assertEqual(len(hits), 2)
        self.assertTrue(all(h["imported_from"] for h in hits
                            if h["id"] != obs_id))

    def test_conflict_overwrite(self):
        blob, _ = self.seed()
        other = self.make_manager()
        other.import_package(blob)
        # 本機改掉 observation 與證據列 → overwrite 策略以封包為準蓋回
        with other._lock:
            other._db.execute("UPDATE observations SET summary='本機改過 PKG1'"
                              " WHERE summary LIKE '%PKG1%'")
            other._db.execute("UPDATE evidence SET note='本機註解'")
            other._db.commit()
        res = other.import_package(blob, on_conflict="overwrite")
        self.assertGreaterEqual(res["overwritten"], 2)  # 含 evidence（無 source 欄）
        self.assertEqual(other.search("本機改過", verified_only=False)["count"], 0)
        self.assertEqual(other.search("PKG1", verified_only=False)["count"], 1)
        with other._lock:
            notes = [r["note"] for r in other._db.execute("SELECT note FROM evidence")]
        self.assertNotIn("本機註解", notes)

    def test_conflict_skip(self):
        blob, _ = self.seed()
        other = self.make_manager()
        other.import_package(blob)
        with other._lock:
            other._db.execute("UPDATE observations SET summary='本機改過 PKG1'"
                              " WHERE summary LIKE '%PKG1%'")
            other._db.commit()
        res = other.import_package(blob, on_conflict="skip")
        self.assertEqual(res["skipped_conflict"], 1)
        self.assertEqual(res["inserted"], {})

    def test_corrupt_package_rejected_whole(self):
        blob, manifest = self.seed()
        # 改內容但沿用舊 manifest → sha256 不符，整包拒絕且不留資料
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename.endswith(".jsonl"):
                    data = data.replace(b"PKG1", b"EVIL")
                dst.writestr(item, data)
        other = self.make_manager()
        self.assertEqual(self.error_code(other.import_package, buf.getvalue()),
                         "PACKAGE_CHECKSUM")
        self.assertEqual(other.search("EVIL", verified_only=False)["count"], 0)
        self.assertEqual(other.search("PKG1", verified_only=False)["count"], 0)

    def test_dry_run_writes_nothing(self):
        blob, _ = self.seed()
        other = self.make_manager()
        res = other.import_package(blob, dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["inserted"].get("observations"), 1)  # 預覽有計數
        self.assertEqual(other.search("PKG1", verified_only=False)["count"], 0)

    def test_unsupported_and_invalid_packages(self):
        blob, manifest = self.seed()

        def repackage(manifest_patch):
            m = json.loads(json.dumps(manifest))
            manifest_patch(m)
            buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
                for item in src.infolist():
                    data = src.read(item.filename)
                    if item.filename == "manifest.json":
                        data = json.dumps(m, ensure_ascii=False).encode("utf-8")
                    dst.writestr(item, data)
            return buf.getvalue()

        self.assertEqual(self.error_code(self.mem.import_package, repackage(
            lambda m: m.update(format_version=99))), "PACKAGE_UNSUPPORTED")
        self.assertEqual(self.error_code(self.mem.import_package, repackage(
            lambda m: m.update(schema_version=99))), "PACKAGE_SCHEMA_NEWER")
        self.assertEqual(self.error_code(self.mem.import_package, b"not a zip"),
                         "PACKAGE_INVALID")
        self.assertEqual(self.error_code(self.mem.import_package, blob,
                                         target_project="ghost"), "PROJECT_NOT_FOUND")

    def test_filters_procedures_only_and_verified_only(self):
        blob, _ = self.seed()
        limited, manifest = self.mem.export_project(procedures_only=True)
        self.assertNotIn("memory/observations.jsonl",
                         zipfile.ZipFile(io.BytesIO(limited)).namelist())
        self.assertTrue(manifest["options"]["procedures_only"])
        # candidate 觀察在 verified_only 下被過濾
        self.mem.save_observation("misc", "候選觀察 VDONLY")
        vblob, vman = self.mem.export_project(verified_only=True)
        with zipfile.ZipFile(io.BytesIO(vblob)) as zf:
            obs_lines = zf.read("memory/observations.jsonl").decode("utf-8").splitlines()
        self.assertFalse(any("VDONLY" in line for line in obs_lines))
        self.assertEqual(vman["options"]["verified_only"], True)

    def test_evidence_files_roundtrip(self):
        import hashlib
        body = b"frame-evidence-bytes"
        entry = f"evidence/{hashlib.sha256(body).hexdigest()[:12]}-boot.jpg.txt"
        ev_dir = self.mem.dir / "evidence"
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "boot.jpg.txt").write_bytes(body)
        self.mem.save_observation("ui", "含檔證據 FILEEV", verified="observed",
                                  evidence=[{"type": "manual", "path": "memory/evidence/boot.jpg.txt",
                                             "note": "截圖旁證"}])
        blob, manifest = self.mem.export_project()
        # 內容定址命名（防同名相撞）＋ manifest 帶 orig 原名供 repoint fallback
        self.assertIn(entry, manifest["files"])
        self.assertEqual(manifest["files"][entry]["orig"], "boot.jpg.txt")
        other = self.make_manager()
        res = other.import_package(blob)
        self.assertEqual(res["evidence_files"], 1)
        landed = other.dir / "evidence" / entry.rsplit("/", 1)[-1]
        self.assertTrue(landed.exists())
        self.assertEqual(landed.read_bytes(), body)
        with other._lock:
            row = other._db.execute("SELECT path FROM evidence").fetchone()
        self.assertEqual(row["path"], f"memory/{entry}")
        # path 由匯入端重導（原名 boot.jpg.txt 不再直接對應）
        self.assertIsNotNone(other._evidence_file(dict(row)))

    def test_session_export_flag_and_no_hijack(self):
        self.mem.update_session_state("sut-a", goal="進行中任務")
        blob_without, _ = self.mem.export_project()
        self.assertNotIn("memory/session_state.jsonl",
                         zipfile.ZipFile(io.BytesIO(blob_without)).namelist())
        blob_with, _ = self.mem.export_project(include_session=True)
        other = self.make_manager()
        res = other.import_package(blob_with)
        self.assertEqual(res["inserted"].get("session_state"), 1)
        # active 匯入後降為 paused：可見但不搶本機「進行中 active 任務」語意
        with other._lock:
            status = other._db.execute(
                "SELECT status FROM session_state WHERE goal='進行中任務'").fetchone()
        self.assertEqual(status["status"], "paused")


    def test_evidence_same_basename_roundtrip_no_loss(self):
        # 兩筆證據同名不同內容（各 session 一份 serial.log）→ zip 內不可靠
        # basename 相撞而無聲遺失其中一份
        import hashlib
        for tag, body in (("A", b"serial-A"), ("B", b"serial-B")):
            d = Path(self.mem.dir) / f"sess{tag}"
            d.mkdir(parents=True, exist_ok=True)
            (d / "serial.log").write_bytes(body)
            self.mem.save_observation(
                "debug", f"同名證據 {tag}", verified="observed",
                evidence=[{"type": "export", "path": f"sess{tag}/serial.log",
                           "sha256": hashlib.sha256(body).hexdigest()}])
        blob, _ = self.mem.export_project()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            ev = [n for n in zf.namelist() if n.startswith("evidence/")]
        self.assertEqual(len(ev), 2)
        self.assertEqual(len(set(ev)), 2)  # 內容定址命名，同名不同內容各一條
        other = self.make_manager()
        other.import_package(blob)
        with other._lock:
            rows = [dict(r) for r in
                    other._db.execute("SELECT path, sha256 FROM evidence")]
        self.assertEqual(len(rows), 2)
        got = set()
        for r in rows:
            p = other._evidence_file(r)
            self.assertIsNotNone(p, f"證據檔未解包：{r['path']}")
            self.assertEqual(Path(p).parent.name, "evidence")
            got.add(p.read_bytes())
        self.assertEqual(got, {b"serial-A", b"serial-B"})

    def test_zip_bomb_entry_rejected(self):
        # file_size 就算被捏小也擋得住：上限按「實際解壓位元組」累計中止
        import hashlib
        payload = b"\x00" * (65 * 1024 * 1024)  # deflate 後只有幾十 KB
        buf = io.BytesIO()
        manifest = {"format_version": 1, "schema_version": 2,
                    "project": {"id": "bomb"}, "exported_utc_ms": 1,
                    "files": {"memory/observations.jsonl":
                              {"sha256": hashlib.sha256(payload).hexdigest()}}}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("memory/observations.jsonl", payload)
        other = self.make_manager()
        self.assertEqual(self.error_code(other.import_package, buf.getvalue()),
                         "PACKAGE_INVALID")
        self.assertEqual(other.search("x", verified_only=False)["count"], 0)

    def test_evidence_weird_filename_roundtrip(self):
        # export 端 sanitize：含空白／中文的證據檔名，自家匯入端必須收得了
        import hashlib
        name = "開機 畫面 #1.log"
        body = b"cjk-evidence"
        d = Path(self.mem.dir) / "sessW"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(body)
        self.mem.save_observation(
            "ui", "特殊檔名證據 WEIRDEV", verified="observed",
            evidence=[{"type": "export", "path": f"sessW/{name}",
                       "sha256": hashlib.sha256(body).hexdigest()}])
        blob, manifest = self.mem.export_project()
        ev = [n for n in manifest["files"] if n.startswith("evidence/")]
        self.assertEqual(len(ev), 1)
        self.assertEqual(manifest["files"][ev[0]]["orig"], name)
        other = self.make_manager()
        other.import_package(blob)  # 不能被自家檔名白名單拒絕
        with other._lock:
            row = dict(other._db.execute("SELECT path, sha256 FROM evidence").fetchone())
        p = other._evidence_file(row)
        self.assertIsNotNone(p)
        self.assertEqual(p.read_bytes(), body)

    def test_malicious_evidence_names_never_escape(self):
        # 惡意 manifest 證據條目：一律不得寫到 memory/evidence/ 之外；
        # 非法檔名（空白／% 等）明確 PACKAGE_INVALID
        import hashlib
        payload = b"evil-bytes"
        sha = hashlib.sha256(payload).hexdigest()
        cases = [("evidence/../../evil-out.bin", None),  # 正規化 basename 後限縮在目錄內
                 # 反斜線條目：zipfile 讀取端會正規化為正斜線，manifest 卻列
                 # 反斜線原名 → 對不上＝封包缺檔案，整包拒收（同樣安全）
                 ("evidence\\..\\evil3.bin", "PACKAGE_INVALID"),
                 ("evidence/..", "PACKAGE_INVALID"),     # 單獨 ".."
                 ("evidence/evil ok.bin", "PACKAGE_INVALID"),
                 ("evidence/evil%x.bin", "PACKAGE_INVALID"),
                 ("evidence/nul.log", "PACKAGE_INVALID")]  # Windows 保留裝置名
        for entry, want in cases:
            buf = io.BytesIO()
            manifest = {"format_version": 1, "schema_version": 2,
                        "project": {"id": "evil"}, "exported_utc_ms": 1,
                        "files": {entry: {"sha256": sha, "count": 1}}}
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("manifest.json", json.dumps(manifest))
                zf.writestr(entry, payload)
            other = self.make_manager()
            if want:
                self.assertEqual(self.error_code(other.import_package, buf.getvalue()),
                                 want, entry)
            else:
                other.import_package(buf.getvalue())
            root = Path(other.dir)
            leaked = [p for p in root.rglob("evil*") if p.parent != root / "evidence"]
            self.assertEqual(leaked, [], f"{entry} 逃出 evidence/")

    def test_conflict_keep_both_reimport_stable(self):
        # keep-both 之後重匯同一包：不再累積第二份並存（origin twin 去重）
        blob, _ = self.seed()
        other = self.make_manager()
        other.import_package(blob)
        with other._lock:
            other._db.execute("UPDATE observations SET summary='本機改過 PKG1'"
                              " WHERE summary LIKE '%PKG1%'")
            other._db.commit()
        r2 = other.import_package(blob)
        self.assertGreaterEqual(r2["kept_both"], 1)
        r3 = other.import_package(blob)
        self.assertEqual(r3["kept_both"], 0)
        self.assertGreaterEqual(r3["skipped_same"], 1)
        self.assertEqual(other.search("PKG1", verified_only=False)["count"], 2)

    def test_conflict_overwrite_never_touches_other_project(self):
        # overwrite 只改目標專案的列：同 id 列住在別專案時改為並存複本，
        # 不得跨專案改寫（與 invalidate 作用域同一條鐵律）
        blob, _ = self.seed()
        other = self.make_manager()
        other.create_project(project_id="p1", name="P1")
        other.create_project(project_id="p2", name="P2")
        other.import_package(blob, target_project="p1")
        with other._lock:
            other._db.execute("UPDATE observations SET summary='p1 改過 PKG1'"
                              " WHERE summary LIKE '%PKG1%'")
            other._db.commit()
        res = other.import_package(blob, on_conflict="overwrite", target_project="p2")
        self.assertEqual(res["overwritten"], 0)
        self.assertGreaterEqual(res["kept_both"], 1)  # p2 拿到獨立複本
        self.assertEqual(other.search("改過", verified_only=False,
                                      project_id="p1")["count"], 1)
        self.assertEqual(other.search("PKG1", verified_only=False,
                                      project_id="p2")["count"], 1)

    def test_bad_schema_version_field_rejected(self):
        blob, manifest = self.seed()
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "manifest.json":
                    m = json.loads(data)
                    m["schema_version"] = "boom"
                    data = json.dumps(m).encode("utf-8")
                dst.writestr(item, data)
        other = self.make_manager()
        self.assertEqual(self.error_code(other.import_package, buf.getvalue()),
                         "PACKAGE_INVALID")


class ProjectApiTests(unittest.TestCase):
    """/api/memory/projects*、export 下載、import 上傳與大 body 上限。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-projapi-")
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
        data = resp.read()
        conn.close()
        return resp, data

    def test_project_routes(self):
        resp, data = self.request("GET", "/api/memory/projects/current")
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data)["result"]["project"]["id"], "default")
        resp, data = self.request("POST", "/api/memory/projects",
                                  {"project_id": "demo-board", "name": "demo-board",
                                   "platforms": ["DemoBoardPkg"]})
        self.assertEqual(resp.status, 201)
        resp, data = self.request("POST", "/api/memory/projects/use",
                                  {"project_id": "demo-board"})
        self.assertEqual(json.loads(data)["result"]["current_project"], "demo-board")
        resp, data = self.request("GET", "/api/memory/projects")
        res = json.loads(data)["result"]
        self.assertTrue([p for p in res["projects"] if p["id"] == "demo-board"][0]["is_current"])
        resp, data = self.request("POST", "/api/memory/projects", {"project_id": "x!"})
        self.assertEqual(resp.status, 400)
        resp, data = self.request("POST", "/api/memory/projects/use",
                                  {"project_id": "ghost"})
        self.assertEqual(json.loads(data)["error"]["code"], "PROJECT_NOT_FOUND")

    def test_project_id_flows_through_session_route(self):
        resp, data = self.request("POST", "/api/memory/session",
                                  {"sut_id": "sut-a", "goal": "跨專案",
                                   "project_id": "ghost"})
        self.assertEqual(resp.status, 404)
        self.assertEqual(json.loads(data)["error"]["code"], "PROJECT_NOT_FOUND")

    def test_export_download_and_import(self):
        self.service.observation_save(kind="debug", summary="路由匯出 ROUTE1")
        resp, data = self.request("GET", "/api/memory/export")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Content-Type"], "application/zip")
        self.assertIn(".bamem.zip", resp.headers["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            self.assertIn("memory/observations.jsonl", zf.namelist())
        # 匯回同一台＝冪等：全部 skipped_same，不會重複插入
        resp, data = self.request("POST", "/api/memory/import",
                                  {"package_base64": base64.b64encode(data).decode(),
                                   "dry_run": True})
        self.assertEqual(resp.status, 200)
        res = json.loads(data)["result"]
        self.assertEqual(res["inserted"], {})
        self.assertGreaterEqual(res["skipped_same"], 1)
        resp, data = self.request("POST", "/api/memory/import",
                                  {"package_base64": "not-base64!!"})
        self.assertEqual(resp.status, 400)

    def test_import_body_cap_raised_only_for_import(self):
        # 一般 POST 仍限 1 MB
        fat = {"kind": "debug", "summary": "x" * (1024 * 1024)}
        resp, data = self.request("POST", "/api/memory/observation", fat)
        self.assertEqual(resp.status, 413)
        # import 路徑上限 24 MB：1.2 MB 的合法 JSON 不應被 413 擋（內容是壞封包→400）
        pad = base64.b64encode(b"0" * (1024 * 1024)).decode()
        resp, data = self.request("POST", "/api/memory/import", {"package_base64": pad})
        self.assertNotEqual(resp.status, 413)
        self.assertEqual(resp.status, 400)


if __name__ == "__main__":
    unittest.main()
