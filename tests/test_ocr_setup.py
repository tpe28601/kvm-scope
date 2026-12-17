"""OCR 套件安裝：線上、離線、失敗時保留原本的、移除。用很小的假套件，不需要真的模型。"""

import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import ocr_setup  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


def package(version="2.0.0", abi=ocr_setup.ABI, extra=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("ocr-package.json", json.dumps(
            {"id": ocr_setup.PACKAGE_ID, "version": version, "abi": abi, "engine": "fake 1"}))
        z.writestr("python/python.exe", b"x" * 1000)
        for name in extra:
            z.writestr(name, b"bad")
    return out.getvalue()


def pin_for(data, version="2.0.0", url="http://127.0.0.1:9/none.zip"):
    return {"version": version, "abi": ocr_setup.ABI, "file": "kvm-scope-ocr.zip", "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "unpacked": 1200, "url": url}


@unittest.skipUnless(os.name == "nt", "the OCR package is for Windows")
class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.released = 0
        patch = mock.patch.object(ocr_setup, "self_test")
        self.self_test = patch.start()
        self.addCleanup(patch.stop)
        # Some Windows PCs reset loopback connections at random (WinError 10054), hence 12 tries.
        wait = mock.patch.multiple(ocr_setup, RETRY_WAIT=0.01, ATTEMPTS=12)
        wait.start()
        self.addCleanup(wait.stop)

    def setup_with(self, data, **pin):
        def release():
            self.released += 1
        return ocr_setup.OcrSetup(self.root, release=release, pin=pin_for(data, **pin))

    def install(self, data, **pin):
        setup = self.setup_with(data, **pin)
        setup.receive(io.BytesIO(data), len(data))
        setup.join(20)
        return setup

    def leftovers(self):
        return sorted(p.name for p in (self.root / "ocr").iterdir()) if (self.root / "ocr").is_dir() else []

    def legacy(self):
        python = self.root / "ocr-env" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"old")
        return python

    def serve(self, data, cut=None, resume=False):
        asked = self.asked = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                asked.append(self.headers.get("Range"))
                start = int(asked[-1][6:-1]) if resume and asked[-1] else 0
                body = (data or b"")[start:]
                self.send_response(206 if start else 200 if data else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:cut])
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/x.zip"

    def test_offline_install_then_status_and_remove(self):
        setup = self.install(package())
        status = setup.status()
        self.assertEqual((status["state"], status["job"]["state"]), ("ready", "done"))
        self.assertEqual(status["installed"]["version"], "2.0.0")
        self.assertEqual(self.released, 1)
        self.assertEqual(len(self.leftovers()), 2)                     # the folder and active.json
        self.assertEqual(setup.remove()["state"], "none")
        self.assertFalse((self.root / "ocr").exists())

    def test_a_different_file_is_refused_and_the_old_one_stays(self):
        self.install(package("1.0.0"), version="1.0.0")
        before = self.leftovers()
        good = package()
        setup = self.setup_with(good)
        self.assertEqual(setup.status()["state"], "update")
        with self.assertRaises(ToolError) as caught:
            setup.receive(io.BytesIO(good[:-1]), len(good) - 1)        # wrong size: nothing is read
        self.assertEqual(caught.exception.code, "OCR_WRONG_PACKAGE")
        setup.receive(io.BytesIO(good[:-1] + b"?"), len(good))         # right size, wrong content
        setup.join(20)
        self.assertEqual(setup.status()["job"]["state"], "failed")
        self.assertEqual(setup.status()["installed"]["version"], "1.0.0")
        self.assertEqual(self.leftovers(), before)

    def test_a_package_that_fails_its_test_is_not_used(self):
        self.install(package("1.0.0"), version="1.0.0")
        before = self.leftovers()
        self.self_test.side_effect = ToolError("OCR_TEST_FAILED", "讀不出來", 502)
        setup = self.install(package())
        self.assertEqual(setup.status()["job"]["error"], "讀不出來")
        self.assertEqual(setup.status()["installed"]["version"], "1.0.0")
        self.assertEqual(self.leftovers(), before)

    def test_an_update_replaces_the_old_folder(self):
        self.install(package("1.0.0"), version="1.0.0")
        self.install(package())
        self.assertEqual(len(self.leftovers()), 2)
        self.assertEqual(ocr_setup.find(self.root)["version"], "2.0.0")

    def test_cut_upload(self):
        data = package()
        setup = self.setup_with(data)
        with self.assertRaises(ToolError) as caught:
            setup.receive(io.BytesIO(data[:100]), len(data))
        self.assertEqual(caught.exception.code, "OCR_UPLOAD_CUT")
        self.assertEqual(self.leftovers(), [])

    def test_online(self):
        data = package()
        setup = self.setup_with(data, url=self.serve(data))
        setup.start_online()
        setup.join(20)
        self.assertEqual(setup.status()["state"], "ready", setup.status()["job"])

    def test_a_cut_download_goes_on_where_it_stopped(self):
        data = package()
        setup = self.setup_with(data, url=self.serve(data, cut=len(data) // 2 + 1, resume=True))
        setup.start_online()
        setup.join(20)
        self.assertEqual(setup.status()["state"], "ready", setup.status()["job"])
        self.assertIn(f"bytes={len(data) // 2 + 1}-", self.asked)

    def test_online_errors_point_to_offline(self):
        data = package()
        for url in (self.serve(None), self.serve(data, cut=50), "http://127.0.0.1:9/x.zip"):
            setup = self.setup_with(data, url=url)
            setup.start_online()
            setup.join(40)
            self.assertIn("離線安裝", setup.status()["job"]["error"])
            self.assertEqual(self.leftovers(), [])

    def test_cancel_before_the_switch_keeps_nothing(self):
        data = package()
        setup = self.setup_with(data)
        self.self_test.side_effect = lambda folder: setup.cancel()
        setup.receive(io.BytesIO(data), len(data))
        setup.join(20)
        self.assertEqual(setup.status()["job"]["state"], "cancelled")
        self.assertEqual((setup.status()["state"], self.leftovers()), ("none", []))

    def test_no_second_install_at_the_same_time(self):
        data, go = package(), threading.Event()
        setup = self.setup_with(data)
        self.self_test.side_effect = lambda folder: go.wait(20)
        setup.receive(io.BytesIO(data), len(data))
        with self.assertRaises(ToolError) as caught:
            setup.start_online()
        go.set()
        setup.join(20)
        self.assertEqual(caught.exception.code, "OCR_BUSY")

    def test_no_space(self):
        data = package()
        setup = self.setup_with(data)
        with mock.patch.object(ocr_setup.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            with self.assertRaises(ToolError) as caught:
                setup.receive(io.BytesIO(data), len(data))
        self.assertEqual(caught.exception.code, "OCR_NO_SPACE")

    def test_zip_cannot_write_outside_its_folder(self):
        for name in ("../evil.txt", "/evil.txt", "C:/evil.txt"):
            setup = self.install(package(extra=[name]))
            self.assertEqual(setup.status()["job"]["state"], "failed", name)
            self.assertEqual(self.leftovers(), [])

    def test_the_0_6_0_environment_still_works_until_it_is_deleted(self):
        python = self.legacy()
        found = ocr_setup.find(self.root)
        self.assertEqual((found["kind"], found["python"], found["usable"]), ("legacy", python, True))
        with self.assertRaises(ToolError):
            self.setup_with(package()).remove(legacy_only=True)        # nothing to replace it yet
        setup = self.install(package())
        self.assertTrue(setup.status()["legacy_left"])
        self.assertTrue(python.exists())
        self.assertEqual(setup.remove(legacy_only=True)["state"], "ready")
        self.assertFalse(python.exists())

    def test_another_abi_is_not_used(self):
        self.install(package(abi=ocr_setup.ABI + 1))
        self.assertFalse(ocr_setup.find(self.root)["usable"])

    def test_the_pin_that_ships_is_complete(self):
        pin = ocr_setup.pinned()
        self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(pin["abi"], ocr_setup.ABI)
        self.assertTrue(pin["url"].endswith(f"/ocr-v{pin['version']}/{pin['file']}"))


if __name__ == "__main__":
    unittest.main()
