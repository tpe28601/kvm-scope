"""網頁 log 檢視器：停掉再開時，還在路上的讀取不能再寫進畫面（用 Node 跑 app.js 裡的函式）。"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import unittest

APP = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")

SCRIPT = """
const waiting = [];
const feed = freshOnly(() => new Promise((resolve, reject) => waiting.push({ resolve, reject })));
const seen = [];
const watch = (name, p) => p.then((v) => seen.push([name, v]), (e) => seen.push([name, "error " + e]));
watch("before restart", feed.fetch(null));
watch("failed before restart", feed.fetch(null));
feed.renew();
watch("after restart", feed.fetch(null));
waiting[0].resolve("old"); waiting[1].reject("old"); waiting[2].resolve("new");
watch("later failure", feed.fetch(1));
waiting[3].reject("down");
setImmediate(() => console.log(JSON.stringify(seen)));
"""


class LogFeedTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 app.js 的函式")
    def test_reply_from_before_a_restart_is_dropped(self):
        found = re.search(r"^function freshOnly\(.*?^\}", APP, re.M | re.S)
        self.assertIsNotNone(found, "app.js 沒有 freshOnly")
        out = subprocess.run(["node", "-e", found[0] + SCRIPT], capture_output=True, text=True,
                             encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(sorted(json.loads(out.stdout)),
                         [["after restart", "new"], ["later failure", "error down"]])

    def test_every_restart_renews_the_feed(self):
        for view in ("hist", "live"):
            lines = [line for line in APP.splitlines()
                     if re.search(rf"\b{view}\.stop\(\); {view}\.", line) or f"{view}Feed.renew()" in line]
            self.assertTrue(lines)
            for line in lines:
                self.assertIn(f"{view}.stop(); {view}Feed.renew(); {view}.", line)


if __name__ == "__main__":
    unittest.main()
