"""總覽和 AI 活動的事件列表：每一種事件資料都要能顯示。"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import unittest

APP = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 app.js 的函式")
class EventViewTests(unittest.TestCase):
    def test_keys_may_be_a_list_a_text_or_a_count(self):
        view = re.search(r"^function eventView\(.*?^\}", APP, re.M | re.S)[0]
        events = [{"type": "guard.key_blocked", "data": {"keys": ["Escape", "F10"]}},
                  {"type": "kvm.stop", "data": {"keys": 12, "mouse": 3}},
                  {"type": "kvm.special", "data": {"name": "win", "keys": "MetaLeft"}},
                  {"type": "hid.key", "data": {"keys": "ControlLeft+KeyC"}},
                  {"type": "boot.key", "data": {"key": "F12", "presses": 9, "reason": "reached", "screen": "boot_menu"}},
                  {"type": "kvm.start"}]
        script = ("const suts = [], PERM_LABEL = {}, sutName = () => '';\n" + view
                  + f"\nconsole.log(JSON.stringify({json.dumps(events)}.map((e) => eventView(e).title)))")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout),
                         ["擋下 AI 按 Escape、F10", "結束操作鍵鼠", "送出特殊鍵 win", "AI 按鍵 ControlLeft+KeyC",
                          "AI 開機連按 F12 9 次：進到開機選單", "開始操作鍵鼠"])

    def test_a_test_case_answer_in_words(self):
        parts = [re.search(rf"^const {n} = .*?;$", APP, re.M | re.S)[0] for n in ("CASE_FOCUS", "CASE_REASON", "CASE_GOT")]
        parts.append(re.search(r"^function caseSays\(.*?^\}", APP, re.M | re.S)[0])
        answers = [{"decision": "read", "page": "Storage", "group": "Port 1", "label": "Status", "value": "On", "focus": "yes"},
                   {"decision": "read", "page": "Power", "group": None, "label": "Wake", "value": None, "focus": "na"},
                   {"decision": "read", "page": "Boot"}, {"decision": "abstain", "reason": "stalled"},
                   {"decision": "abstain", "reason": "not_found"}]
        out = subprocess.run(["node", "-e", "\n".join(parts) + f"\nconsole.log(JSON.stringify({json.dumps(answers)}.map(caseSays)))"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [
            "頁 Storage · Port 1 > Status · 值 On · 有反白", "頁 Power · Wake · 值 （沒有）", "頁 Boot",
            "無法確認（畫面停住，是舊畫面）", "無法確認（找不到這個選項）"])


if __name__ == "__main__":
    unittest.main()
