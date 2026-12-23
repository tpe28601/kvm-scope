"""BIOS 滑鼠（相對位移）：用 Node 跑 app.js 的 relPointer，對著模擬的 BIOS 游標。

模擬的游標停在畫面邊緣，而且和真的 BIOS 一樣，把同一輪收到的位移相加後才套用邊界。"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import unittest

APP = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")

SIM = """
const W = 1920, H = 1080, log = [];
let bios = { x: 700, y: 400 }, sum = { x: 0, y: 0 }, unit = 1, clicks = [];
const poll = () => { bios.x = Math.max(0, Math.min(W - 1, bios.x + sum.x * unit)); bios.y = Math.max(0, Math.min(H - 1, bios.y + sum.y * unit)); sum = { x: 0, y: 0 }; };
const push = (ev) => { if (ev.t === "mr") { sum.x += ev.dx; sum.y += ev.dy; } };
const settled = async () => { await null; poll(); };
const click = () => { poll(); clicks.push([Math.round(bios.x), Math.round(bios.y)]); };
const idle = () => new Promise((r) => setTimeout(r, 5));
const m = relPointer(push, settled);
const go = async (x, y) => { m.move({ x, y }, W, H); await idle(); poll(); };
const off = (x, y) => Math.max(Math.abs(bios.x - x), Math.abs(bios.y - y));
(async () => { const out = {}; %s
console.log(JSON.stringify(out)); })();
"""


@unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 app.js 的函式")
class RelPointerTests(unittest.TestCase):
    def run_js(self, body):
        found = re.search(r"^function relPointer\(.*?^\}", APP, re.M | re.S)
        scale = re.search(r"^function relScale\(.*?^\}", APP, re.M | re.S)
        out = subprocess.run(["node", "-e", found[0] + "\n" + scale[0] + SIM % body], capture_output=True,
                             text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_leaving_lines_up_again(self):
        out = self.run_js("""
          await go(300, 200); out.first = off(300, 200);
          bios = { x: 1500, y: 900 };            // lost at an edge
          await go(310, 260); m.leave(); await idle(); poll(); out.parked = off(310, 260);
          await go(1000, 700); out.again = off(1000, 700);
          for (let i = 0; i < 300; i++) await go(1000 + i * 0.4, 700 - i * 0.3);
          out.slow = off(1119.6, 610.3);""")
        self.assertLessEqual(max(out.values()), 1.5, out)

    def test_coming_back_goes_straight_to_the_pointer(self):
        out = self.run_js("""
          await go(300, 200); m.leave(); await idle(); poll();
          const seen = []; m.drop();              // the window lost focus while the mouse was away
          m.move({ x: 400, y: 250 }, W, H); seen.push({ ...sum }); await idle(); poll();
          out.seen = seen; out.off = off(400, 250);
          m.leave(); m.move({ x: 900, y: 600 }, W, H); m.then(click); await idle();   // back before it is done
          out.clicks = clicks;""")
        self.assertEqual(out["seen"], [{"x": 100, "y": 50}])
        self.assertLessEqual(out["off"], 1.5)
        self.assertEqual(out["clicks"], [[900, 600]])

    def test_a_click_waits_until_the_pointer_is_there(self):
        out = self.run_js("""
          m.move({ x: 500, y: 300 }, W, H); m.then(click); m.leave();
          await idle(); out.clicks = clicks;
          bios = { x: 5, y: 5 }; m.lost(); await go(800, 600); out.back = off(800, 600);""")
        self.assertEqual(out["clicks"], [[500, 300]])
        self.assertLessEqual(out["back"], 1.5)

    def test_a_pointer_that_is_not_one_to_one(self):
        out = self.run_js("""
          unit = 1.5; await go(900, 600); out.unknown = off(900, 600);
          const k = relScale(1.497, 1.503); m.setScale(1.5, 1.5);
          await go(901, 601); out.known = off(901, 601);
          out.scales = [k, relScale(1.01, 0.99), relScale(9, 1), relScale(NaN, 1)];""")
        self.assertGreater(out["unknown"], 200)
        self.assertLessEqual(out["known"], 1.5)
        self.assertEqual(out["scales"], [{"x": 1.497, "y": 1.503}, {"x": 1, "y": 1}, None, None])

    def test_losing_track_while_lining_up_drops_the_waiting_click(self):
        out = self.run_js("""
          m.move({ x: 500, y: 300 }, W, H); m.then(click); m.lost();
          await idle(); out.clicks = clicks; await go(40, 1079); out.off = off(40, 1079);""")
        self.assertEqual(out["clicks"], [])
        self.assertLessEqual(out["off"], 1.5)


    def test_lost_movement_is_seen_in_the_picture_and_made_up(self):
        code = "".join(re.search(rf"^function {n}\(.*?^\}}", APP, re.M | re.S)[0] + "\n" for n in ("ptrLearn", "ptrFind"))
        out = self.run_js(code + """
          const w = 400, h = 300, arrow = [];
          for (let y = 0; y < 18; y++) for (let x = 0; x <= Math.min(y, 11); x++) arrow.push([x, y, x === 0 || x === Math.min(y, 11) || y === 17 ? 5 : 250]);
          const frame = (at, bg) => { const g = new Uint8Array(w * h).fill(bg); for (let i = 0; i < g.length; i += 7) g[i] += 4;
            for (const p of at) for (const [x, y, v] of arrow) g[(p.y + y) * w + p.x + x] = v; return { w, h, g }; };
          const a = { x: 60, y: 50 }, b = { x: 200, y: 150 };
          for (const bg of [245, 30, 120]) {                         // white, dark and grey pages
            const tpl = ptrLearn(frame([a], bg), frame([b], bg), a, b);
            out["at" + bg] = tpl && ptrFind(frame([{ x: 313, y: 77 }], bg), tpl);
            out["two" + bg] = tpl && ptrFind(frame([a, b], bg), tpl).clear;
            out["none" + bg] = tpl && ptrFind(frame([], bg), tpl);
          }
          out.near = ptrLearn(frame([a], 245), frame([{ x: 70, y: 50 }], 245), a, { x: 70, y: 50 });
          out.wrong = ptrLearn(frame([a], 245), frame([b], 245), a, { x: 230, y: 150 });      // the pointer is not where we think
          await go(300, 200); bios = { x: 180, y: 150 }; await go(500, 400); out.drift = off(500, 400);
          m.fix(bios.x, bios.y); await idle(); poll(); out.fixed = off(500, 400);""")
        for bg in (245, 30, 120):
            self.assertEqual({k: out[f"at{bg}"][k] for k in ("x", "y", "clear")}, {"x": 313, "y": 77, "clear": True})
            self.assertIs(out[f"two{bg}"], False)
            self.assertIsNone(out[f"none{bg}"])
        self.assertIsNone(out["near"])
        self.assertIsNone(out["wrong"])
        self.assertGreater(out["drift"], 100)
        self.assertLessEqual(out["fixed"], 1.5)

    def test_automatic_mode_only_switches_when_sure(self):
        pick = re.search(r"^function kvmAutoPick\(.*?^\}", APP, re.M | re.S)[0]
        cases = [({"stable": True, "kind": "bios", "confidence": 1}, True),
                 ({"stable": True, "kind": "bios", "confidence": 0.3}, None),   # e.g. a web page about BIOS setup
                 ({"stable": True, "kind": "boot_menu", "confidence": 0}, True),
                 ({"stable": True, "kind": "os", "confidence": 0}, False),
                 ({"stable": True, "kind": "unknown", "confidence": 0}, None),
                 ({"stable": False, "kind": "bios", "confidence": 1}, None), (None, None)]
        out = subprocess.run(["node", "-e", pick + f"\nconsole.log(JSON.stringify({json.dumps([c[0] for c in cases])}.map(kvmAutoPick)))"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(json.loads(out.stdout), [c[1] for c in cases], out.stderr)

    def test_the_floating_key_panel_stays_on_the_screen(self):
        clamp = re.search(r"^function kvmFloatClamp\(.*?^\}", APP, re.M | re.S)[0]
        cases = [([300, 200, 540, 200, 1600, 900], [300, 200]), ([-50, -50, 540, 200, 1600, 900], [8, 8]),
                 ([3000, 3000, 540, 200, 1600, 900], [1052, 692]),
                 ([300, 200, 900, 700, 760, 600], [8, 8])]             # bigger than the window: keep its handle visible
        out = subprocess.run(["node", "-e", clamp + f"\nconsole.log(JSON.stringify({json.dumps([c[0] for c in cases])}.map((a) => kvmFloatClamp(...a))))"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(json.loads(out.stdout), [c[1] for c in cases], out.stderr)

if __name__ == "__main__":
    unittest.main()
