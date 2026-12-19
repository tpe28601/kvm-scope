"""介面和服務訊息一律把被測的機器叫做 SUT。"""

from pathlib import Path
import unittest

REPO = Path(__file__).resolve().parents[1]


class WordingTests(unittest.TestCase):
    def test_interface_says_sut(self):
        files = [*(REPO / "ui").glob("*.*"), *(REPO / "kvm_scope").rglob("*.py"), REPO / "mcp_server.py"]
        self.assertTrue(files)
        hits = [f"{path.relative_to(REPO)}:{number}"
                for path in files
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                if "測試機" in line or "目標機" in line]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
