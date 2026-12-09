"""CLI 入口與「同一資料夾只能一個 Core Service」單一實例鎖。不碰實體 COM 埠。"""

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from bios_automation.paths import ToolError, acquire_instance_lock  # noqa: E402

ENV = dict(os.environ, PYTHONIOENCODING="utf-8")


def run_cli(data_dir, *args):
    proc = subprocess.run([sys.executable, str(REPO / "bios_automation" / "cli.py"),
                           "--data-dir", str(data_dir), *args],
                          capture_output=True, cwd=str(REPO), env=ENV, timeout=60)
    return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8")


def shutdown(data_dir):
    try:
        info = json.loads((Path(data_dir) / "listener.json").read_text(encoding="utf-8"))
        req = urllib.request.Request(info["url"] + "/api/shutdown", data=b"{}", method="POST",
                                     headers={"X-Toolbox-Request": "1", "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        return
    deadline = time.time() + 10
    while time.time() < deadline and (Path(data_dir) / "listener.json").exists():
        time.sleep(0.1)


class InstanceLockTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-lock-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_second_lock_in_other_process_is_refused(self):
        held = acquire_instance_lock(self.root)
        self.addCleanup(held.close)
        code = ("import sys; sys.path.insert(0, sys.argv[1]);"
                "from bios_automation.paths import acquire_instance_lock, ToolError\n"
                "try:\n    acquire_instance_lock(sys.argv[2])\nexcept ToolError as e:\n"
                "    print(e.code); sys.exit(e.exit_code)\nprint('GOT')")
        proc = subprocess.run([sys.executable, "-c", code, str(REPO), self.root],
                              capture_output=True, env=ENV, timeout=30)
        self.assertEqual(proc.stdout.decode().strip(), "ALREADY_RUNNING")
        self.assertEqual(proc.returncode, 5)

    def test_lock_is_free_again_after_release(self):
        acquire_instance_lock(self.root).close()
        acquire_instance_lock(self.root).close()

    def test_second_daemon_refuses_and_keeps_first_sessions(self):
        first = subprocess.Popen([sys.executable, str(REPO / "bios_automation" / "web.py"),
                                  "--data-dir", self.root, "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV)
        self.addCleanup(first.wait, 10)
        self.addCleanup(shutdown, self.root)
        line = first.stdout.readline().decode().strip()
        self.assertTrue(line.startswith("READY http://127.0.0.1:"), line)
        url = line.split()[1]
        second = subprocess.run([sys.executable, str(REPO / "bios_automation" / "web.py"),
                                 "--data-dir", self.root, "--port", "0"],
                                capture_output=True, env=ENV, timeout=30)
        self.assertEqual(second.returncode, 5)
        self.assertNotIn(b"READY", second.stdout)
        self.assertIn(url, second.stderr.decode("utf-8"))
        listener = json.loads((Path(self.root) / "listener.json").read_text(encoding="utf-8"))
        self.assertEqual(listener["pid"], first.pid)


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="ba-cli-")

    @classmethod
    def tearDownClass(cls):
        shutdown(cls.root)
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_tools_lists_without_daemon(self):
        code, out, _ = run_cli(self.root, "--json", "tools")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertTrue(doc["ok"])
        names = {row["name"] for row in doc["result"]}
        self.assertIn("tail_log", names)
        self.assertFalse(names & {"set_permission", "grant", "shutdown"})

    def test_status_autostarts_daemon(self):
        code, out, _ = run_cli(self.root, "--json", "status")
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        self.assertEqual(doc["tool"], "bios-automation")
        self.assertEqual(doc["result"]["service"]["state"], "ok")

    def test_key_value_arguments_and_audit(self):
        code, out, _ = run_cli(self.root, "--json", "register_dut", "dut_id=cli-a",
                               "topology=log_only", 'ports={"log": {"device_hint": "COM99"}}')
        self.assertEqual(code, 0, out)
        code, out, _ = run_cli(self.root, "--json", "get_events", "dut_id=cli-a")
        self.assertEqual(code, 0, out)
        self.assertIn("cli.tool_call", out)

    def test_unknown_tool_and_bad_arguments_exit_3(self):
        code, out, _ = run_cli(self.root, "--json", "no_such_tool")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["error"]["code"], "UNKNOWN_TOOL")
        code, out, _ = run_cli(self.root, "--json", "get_dut", "nope")
        self.assertEqual(code, 3)
        code, out, _ = run_cli(self.root, "--json", "get_dut", "dut_id=a", "extra=1")
        self.assertEqual(code, 3)
        code, _, err = run_cli(self.root, "tail_log")
        self.assertEqual(code, 3)
        self.assertIn("INVALID_ARGUMENTS", err)


class CliMemoryPackageTests(unittest.TestCase):
    """CLI .bamem.zip 匯出匯入：A 機匯出 → B 機匯入（兩個 daemon、兩個資料夾）。"""

    @classmethod
    def setUpClass(cls):
        cls.root_a = tempfile.mkdtemp(prefix="ba-cli-exp-")
        cls.root_b = tempfile.mkdtemp(prefix="ba-cli-imp-")
        cls.pkg = Path(cls.root_a) / "export.bamem.zip"

    @classmethod
    def tearDownClass(cls):
        shutdown(cls.root_a)
        shutdown(cls.root_b)
        shutil.rmtree(cls.root_a, ignore_errors=True)
        shutil.rmtree(cls.root_b, ignore_errors=True)

    def test_0_export_then_import_between_machines(self):
        code, out, err = run_cli(self.root_a, "--json", "save_observation",
                                 "kind=debug", "summary=CLI封包 CLI1")
        self.assertEqual(code, 0, err)
        code, out, err = run_cli(self.root_a, "--json", "memory-export",
                                 "--out", str(self.pkg))
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertTrue(doc["ok"])
        self.assertTrue(self.pkg.exists())
        head = self.pkg.read_bytes()[:2]
        self.assertEqual(head, b"PK")

        code, out, _ = run_cli(self.root_b, "--json", "memory-import",
                               "--in", str(self.pkg))
        self.assertEqual(code, 0, out)
        result = json.loads(out)["result"]
        self.assertEqual(result["inserted"].get("observations"), 1)
        self.assertTrue(result["source_project"])
        code, out, _ = run_cli(self.root_b, "--json", "search_memory",
                               "query=CLI1", "verified_only=false")
        self.assertEqual(code, 0, out)
        hits = json.loads(out)["result"]["hits"]
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0]["imported_from"].startswith("import:"))

    def test_import_requires_in_file(self):
        code, out, _ = run_cli(self.root_b, "--json", "memory-import")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["error"]["code"], "BAD_ARGS")

    def test_export_unknown_project_fails(self):
        # 選項放在命令名前（3.12 argparse 不支援命令後 option 再接 key=value）
        code, out, _ = run_cli(self.root_a, "--json",
                               "--out", str(Path(self.root_a) / "x.zip"),
                               "memory-export", "project_id=ghost")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "PROJECT_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
