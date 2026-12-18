import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvm_scope.core.combos import KeyCombos, check  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


class CheckTests(unittest.TestCase):
    def test_codes_and_default_label(self):
        c = check({"keys": "ControlLeft+AltLeft+F1"})
        self.assertEqual(c["codes"], ["ControlLeft", "AltLeft", "F1"])
        self.assertEqual((c["label"], c["press"], c["seconds"]), ("ControlLeft+AltLeft+F1", "panel", 0))
        self.assertEqual(check({"keys": "Ctrl+F2", "label": " 進 BIOS "})["label"], "進 BIOS")

    def test_press_and_seconds(self):
        self.assertEqual(check({"keys": "F2", "press": "repeat", "seconds": 10})["seconds"], 10.0)
        for bad in ({"keys": "F2", "press": "hold", "seconds": 0.2}, {"keys": "F2", "press": "hold", "seconds": 31},
                    {"keys": "F2", "press": "hold", "seconds": True}, {"keys": "F2", "press": "spin"},
                    {"keys": "F2+F2"}, {"keys": "Nope"}, {"keys": ""}, {"keys": "F2", "label": "x" * 25},
                    {"keys": "a+b+c+d+e+f+g"}, "F2"):
            with self.assertRaises(ToolError, msg=bad):
                check(bad)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = KeyCombos(self.tmp.name)

    def test_save_keeps_order_and_ids(self):
        self.assertEqual(self.store.list(), [])
        saved = self.store.save([{"keys": "Win+R"}, {"keys": "F2", "press": "repeat", "seconds": 10}])
        self.assertTrue(all(c["id"] for c in saved))
        again = self.store.save(list(reversed(saved)))
        self.assertEqual([c["id"] for c in again], [saved[1]["id"], saved[0]["id"]])
        self.assertEqual(KeyCombos(self.tmp.name).list(), again)

    def test_bad_list_is_refused_and_nothing_written(self):
        self.store.save([{"keys": "F2"}])
        for bad in ([{"keys": "F2"}] * 31, "x", [{"keys": "F2", "id": "a"}, {"keys": "F3", "id": "a"}]):
            with self.assertRaises(ToolError):
                self.store.save(bad)
        self.assertEqual(len(self.store.list()), 1)

    def test_hand_edited_bad_entry_is_skipped(self):
        (Path(self.tmp.name) / "key_combos.json").write_text(
            '{"combos": [{"keys": "Nope"}, {"keys": "F5"}]}', encoding="utf-8")
        self.assertEqual([c["keys"] for c in self.store.list()], ["F5"])


if __name__ == "__main__":
    unittest.main()
