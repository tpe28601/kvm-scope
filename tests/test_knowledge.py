"""知識庫：搜尋、讀取、本機頁面，以及內建頁面的格式檢查。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvm_scope.core import knowledge  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402

PAGE = "title: {t}\nenv: {e}\nkeywords: {k}\nsummary: {s}\nrisk: read\n---\n{b}\n"


class LookupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.put("in/shell/bcfg.md", t="bcfg", e="UEFI Shell", k="bcfg, 開機順序", s="看開機項目", b="bcfg boot dump")
        self.put("in/win/bcdedit.md", t="bcdedit", e="Windows", k="bcdedit", s="Windows 開機設定", b="bcdedit /enum")
        self.put("in/_template.md", t="x", e="x", k="bcfg", s="x", b="x")
        self.put("data/knowledge/flash.md", t="內部燒錄工具", e="Windows", k="flash", s="", b="")
        self.kb = knowledge.Knowledge(self.root / "data", builtin=self.root / "in")

    def put(self, name, **parts):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(PAGE.format(**parts), encoding="utf-8")

    def ids(self, *args):
        return [h["id"] for h in self.kb.search(*args)["hits"]]

    def test_command_name_wins_and_body_is_not_returned(self):
        hits = self.kb.search("bcfg")["hits"]
        self.assertEqual([h["id"] for h in hits], ["shell/bcfg"])
        self.assertEqual(set(hits[0]), {"id", "title", "env", "summary", "risk"})

    def test_chinese_question_and_env_filter(self):
        self.assertEqual(self.ids("怎麼看開機順序")[0], "shell/bcfg")
        self.assertEqual(self.ids("開機", "windows"), ["win/bcdedit"])

    def test_no_match_lists_what_there_is(self):
        out = self.kb.search("zzz")
        self.assertEqual((out["hits"], out["all_ids"]), ([], ["shell/bcfg", "win/bcdedit", "local/flash"]))

    def test_local_pages_are_found_and_read(self):
        self.assertEqual(self.ids("燒錄"), ["local/flash"])
        self.assertEqual(self.kb.read("local/flash")["title"], "內部燒錄工具")

    def test_only_listed_pages_can_be_read(self):
        for bad in ("../in/shell/bcfg", "shell/../win/bcdedit", "_template", "local/../../x", ""):
            with self.assertRaises(ToolError):
                self.kb.read(bad)

    def test_a_broken_file_does_not_hide_the_rest(self):
        (self.root / "in" / "bad.md").write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.ids("bcfg"), ["shell/bcfg"])


class BuiltinPageTests(unittest.TestCase):
    def test_every_page_is_complete(self):
        for page in knowledge.Knowledge("no-such-folder")._pages():
            with self.subTest(page["id"]):
                for field in knowledge.FIELDS:
                    self.assertTrue(page[field], field)
                self.assertIn(page["risk"], knowledge.RISKS)
                self.assertIn("| 風險 |", page["body"])
                self.assertLess(len(page["body"]), 6000, "一篇太長，拆開")
                marks = {"只讀": 0, "改設定": 1, "清資料": 2}
                worst = max((level for mark, level in marks.items() if f"| {mark} |" in page["body"]), default=0)
                self.assertEqual(knowledge.RISKS[worst], page["risk"], "risk 和表格裡最危險的不一致")


if __name__ == "__main__":
    unittest.main()
