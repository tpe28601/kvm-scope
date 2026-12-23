"""docs/mcp-setup.md 的工具表要和 mcp_server.TOOLS 一致。"""

import json
from pathlib import Path
import re
import sys
import tomllib
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import mcp_server  # noqa: E402


class McpDocTests(unittest.TestCase):
    def setUp(self):
        text = (REPO / "docs" / "mcp-setup.md").read_text(encoding="utf-8")
        self.heading, body = re.search(r"^(## 工具分組.*)\n([\s\S]*?)(?=^`|^#)", text, re.M).groups()
        # 每一列的第二欄；括號裡是說明，不是工具
        cells = [re.sub(r"（[^）]*）", "", row.split("|")[2]) for row in body.splitlines() if row.startswith("|")]
        self.listed = re.findall(r"`([a-z_]+)`", "".join(cells))

    def test_table_lists_every_tool_once(self):
        self.assertEqual(sorted(self.listed), sorted(mcp_server.TOOLS))

    def test_examples_need_only_the_folder(self):
        text = (REPO / "docs" / "mcp-setup.md").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"[A-Za-z]:\\")                   # no path of one particular computer
        blocks = re.findall(r"```(?:json|toml)\n([\s\S]*?)```", text)
        self.assertEqual(len(blocks), 3)
        for block in blocks:
            self.assertEqual(block.count("<KVM-Scope 資料夾>"), 1)
            self.assertIn("Run-MCP.bat", block)
            self.assertIn('"/c"', block)
        tomllib.loads(blocks[1])
        json.loads("{" + blocks[0] + "}")
        json.loads(blocks[2])

    def test_heading_has_no_count_to_go_stale(self):
        self.assertNotRegex(self.heading, r"\d")


if __name__ == "__main__":
    unittest.main()
