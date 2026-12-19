"""M1-5：查詢分析（tail／range／搜尋／stats／compare／export）。"""

from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from kvm_scope.core import analysis  # noqa: E402
from kvm_scope.core.capture import _RawWriter  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.storage import Storage  # noqa: E402


def seed(storage, text, sut="sut-a", ts0=1_000_000, line_step=1000, chunk_lines=3):
    """Write a session with known content; each line gets its own ts/gap-free chunk."""
    meta = storage.create_session(sut, "log", "seed", {"device": "FAKE"})
    sid = meta["session_id"]
    writer = _RawWriter(storage, sid, rotation_bytes=1 << 20)
    ts = ts0
    lines = text.split("\n")
    for i in range(0, len(lines), chunk_lines):
        block = "\n".join(lines[i:i + chunk_lines]) + "\n"
        writer.append(block.encode("utf-8"), ts)
        ts += line_step * chunk_lines
    writer.close()
    return sid


class AnalysisCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ba-an-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = Storage(self.root)


class TailRangeTests(AnalysisCase):
    def setUp(self):
        super().setUp()
        self.body = "\n".join(f"line {i}: hello" for i in range(50))
        self.sid = seed(self.store, self.body)

    def test_tail_returns_last_bytes_and_cursor(self):
        res = analysis.tail(self.store, self.sid, max_bytes=200)
        self.assertIn("line 49", res["text"])
        self.assertLessEqual(len(res["text"].encode()), 200 + 40)
        self.assertEqual(res["cursor"], res["total"])

    def test_tail_after_cursor_only_new(self):
        first = analysis.tail(self.store, self.sid, max_bytes=64)
        # append more via a second writer pass
        w = _RawWriter(self.store, self.sid, rotation_bytes=1 << 20)
        w.append(b"brand new tail line\n", 2_000_000)
        w.close()
        res = analysis.tail(self.store, self.sid, max_bytes=64, after_cursor=first["cursor"])
        self.assertIn("brand new tail line", res["text"])
        self.assertNotIn("line 49", res["text"])  # only new region since cursor

    def test_tail_with_nothing_new_keeps_the_same_fields(self):
        # 網頁每秒拿上次的 cursor 再讀一次；少了 lines 就會顯示「讀取失敗」
        first = analysis.tail(self.store, self.sid, max_bytes=64)
        res = analysis.tail(self.store, self.sid, max_bytes=64, after_cursor=first["cursor"])
        self.assertEqual(res["lines"], [])
        self.assertEqual(set(res), set(first))
        self.assertEqual(res["cursor"], first["cursor"])

    def test_time_range_maps_to_offsets(self):
        # first line ts=1_000_000; query a window covering the first chunk only
        res = analysis.read_range(self.store, self.sid, start_ms=1_000_000, end_ms=1_003_000)
        self.assertTrue(res["lines"])
        self.assertTrue(all("line " in l["text"] for l in res["lines"]))
        self.assertLessEqual(max(l["t_ms"] for l in res["lines"]), 1_003_000)

    def test_byte_range_offset_alignment(self):
        res = analysis.read_range(self.store, self.sid, start=0, length=40)
        self.assertEqual(res["start"], 0)
        self.assertEqual(res["end"], 40)
        self.assertTrue(res["lines"][0]["text"].startswith("line 0"))
        self.assertFalse(res["truncated"])  # 40 < max_bytes，未被截斷

    def test_byte_range_truncated_by_max_bytes(self):
        res = analysis.read_range(self.store, self.sid, start=0, max_bytes=40)
        self.assertEqual(res["end"], 40)
        self.assertTrue(res["truncated"])   # 整段 total 被 max_bytes 截短
        self.assertLess(res["end"], res["total"])


class SearchTests(AnalysisCase):
    def setUp(self):
        super().setUp()
        body = ("boot start\n"
                "INFO init ok\n"
                "ERROR: cpu assert at 0x10\n"
                "WARNING temp high\n"
                "ERROR: memory training failed\n"
                "done")
        self.sid = seed(self.store, body)

    def test_find_errors_with_times(self):
        res = analysis.search(self.store, self.sid, r"ERROR")
        self.assertEqual(res["match_count"], 2)
        self.assertTrue(all("ERROR" in m["text"] for m in res["matches"]))
        self.assertTrue(all(m["t_ms"] is not None for m in res["matches"]))

    def test_case_insensitive_toggle(self):
        self.assertEqual(analysis.search(self.store, self.sid, "error")["match_count"], 2)
        self.assertEqual(analysis.search(self.store, self.sid, "error", ignore_case=False)["match_count"], 0)

    def test_pagination_cursor(self):
        page = analysis.search(self.store, self.sid, r"ERROR|WARNING", max_matches=1)
        self.assertEqual(page["match_count"], 1)
        self.assertTrue(page["has_more"])
        page2 = analysis.search(self.store, self.sid, r"ERROR|WARNING",
                                max_matches=5, from_cursor=page["cursor"])
        self.assertNotEqual(page["matches"][0]["goffset"], page2["matches"][0]["goffset"])

    def test_bad_regex(self):
        with self.assertRaises(ToolError) as ctx:
            analysis.search(self.store, self.sid, "([")
        self.assertEqual(ctx.exception.code, "BAD_REGEX")


class StatsTests(AnalysisCase):
    def test_level_counts(self):
        body = ("INFO start\nERROR one\nWARN two\nASSERT three\nnormal line\nERROR four")
        sid = seed(self.store, body)
        st = analysis.stats(self.store, sid)
        self.assertEqual(st["levels"]["error"], 3)     # ERROR, ASSERT, ERROR
        self.assertEqual(st["levels"]["warning"], 1)
        self.assertEqual(st["levels"]["info"], 1)
        self.assertEqual(st["lines"], 6)
        self.assertGreaterEqual(st["bytes"], 1)

    def test_stats_counts_across_rotation(self):
        body = "\n".join(f"E{i} ERROR" if i % 2 else f"i{i} INFO" for i in range(100))
        meta = self.store.create_session("sut-a", "log", "rot", {"device": "FAKE"})
        sid = meta["session_id"]
        w = _RawWriter(self.store, sid, rotation_bytes=120)  # force many files
        for i, ln in enumerate(body.split("\n")):
            w.append((ln + "\n").encode(), 2_000_000 + i)
        w.close()
        st = analysis.stats(self.store, sid)
        self.assertEqual(st["levels"]["error"], 50)
        self.assertEqual(st["levels"]["info"], 50)
        self.assertEqual(st["lines"], 100)


class CompareExportTests(AnalysisCase):
    def test_compare_identical_and_diff(self):
        a = seed(self.store, "x\ny\nz", sut="a")
        b = seed(self.store, "x\nY\nz", sut="b")
        same = analysis.compare(self.store, a, a)
        self.assertTrue(same["identical"])
        diff = analysis.compare(self.store, a, b)
        self.assertFalse(diff["identical"])
        self.assertTrue(any("-y" in d or "+Y" in d for d in diff["diff"]))

    def test_export_txt_and_json(self):
        sid = seed(self.store, "alpha\nbeta ERROR\ngamma")
        txt = analysis.export(self.store, sid, fmt="txt")
        data = Path(txt["path"]).read_bytes()
        self.assertEqual(data, b"alpha\nbeta ERROR\ngamma\n")
        self.assertEqual(len(txt["sha256"]), 64)
        js = analysis.export(self.store, sid, fmt="json", out_name="report")
        obj = json.loads(Path(js["path"]).read_text(encoding="utf-8"))
        self.assertEqual(obj["meta"]["session_id"], sid)
        self.assertEqual([l["text"] for l in obj["lines"]], ["alpha", "beta ERROR", "gamma"])
        self.assertTrue(any("ERROR" in l["text"] for l in obj["lines"]))

    def test_export_bad_format(self):
        sid = seed(self.store, "x")
        with self.assertRaises(ToolError):
            analysis.export(self.store, sid, fmt="exe")


class WindowBoundaryRegressionTests(AnalysisCase):
    """Reviewer severe item: a line split across scan windows used to lose its
    tail (search missed matches, stats miscounted lines)."""

    def test_search_match_spanning_window_edge(self):
        # The needle line starts 7 bytes before the first window edge (65537
        # with max_bytes=1) and continues past it.
        body = "a" * 65529 + "\n" + "CRITICAL_ERR here\n" + "tail line\n"
        sid = seed(self.store, body)
        res = analysis.search(self.store, sid, "CRITICAL_ERR", max_bytes=1)
        self.assertEqual(res["match_count"], 1)
        self.assertEqual(res["matches"][0]["goffset"], 65530)
        self.assertEqual(res["matches"][0]["text"], "CRITICAL_ERR here")

    def test_search_cursor_resumes_at_next_line(self):
        body = "first\nNEEDLE hit\nthird\n"
        sid = seed(self.store, body)
        res = analysis.search(self.store, sid, "NEEDLE")
        # cursor = start of the line after the match -> re-search finds nothing
        self.assertEqual(res["cursor"], len(b"first\nNEEDLE hit\n"))
        again = analysis.search(self.store, sid, "NEEDLE", from_cursor=res["cursor"])
        self.assertEqual(again["match_count"], 0)

    def test_stats_line_count_exact_across_window_boundary(self):
        # ~1.4 MB forces multiple 1 MB windows; the boundary line used to be
        # half-counted with its tail skipped.
        n = 100_000
        body = "\n".join(f"ERROR line {i}" for i in range(n))
        sid = seed(self.store, body)
        res = analysis.stats(self.store, sid)
        self.assertEqual(res["lines"], n)
        self.assertEqual(res["levels"]["error"], n)
        self.assertFalse(res["truncated"])

    def test_stats_respects_max_bytes_cap(self):
        body = "\n".join(f"ERROR line {i}" for i in range(1000))
        sid = seed(self.store, body)
        res = analysis.stats(self.store, sid, max_bytes=64)
        self.assertTrue(res["truncated"])
        self.assertLessEqual(res["scanned_bytes"], 64 + 64)
        self.assertLess(res["lines"], 1000)


if __name__ == "__main__":
    unittest.main()
