"""read_screen: the OCR layout read turned into page / menu / options / focus."""

import json
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kvm_scope.core.bios_nav import BiosNav, PageRows  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402
from kvm_scope.core.boot_key import judge  # noqa: E402
from kvm_scope.core import screen  # noqa: E402
from kvm_scope.core.storage import now_ms  # noqa: E402
from kvm_scope.core.service import Service  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def fixture(name):
    return json.loads((FIX / f"screen_{name}.json").read_text(encoding="utf-8"))


def opts(out):
    return {o["label"]: o["value"] for o in out["options"] if o["kind"] != "section"}


class GraphicalSetupTests(unittest.TestCase):
    """A graphical setup: left menu, focus frame, switches, value under each label."""

    def setUp(self):
        self.out = screen.parse(fixture("graphical"))

    def test_page_menu_and_counter(self):
        o = self.out
        self.assertEqual((o["kind"], o["style"], o["title"]), ("bios", "graphical", "System Setup"))
        self.assertEqual(o["page"], "Boot Configuration")
        self.assertEqual(o["changes"], 0)
        self.assertEqual(len(o["menu"]), 10)
        self.assertEqual([m["name"] for m in o["menu"] if m["selected"]], ["Boot Configuration"])
        self.assertEqual(o["buttons"], ["APPLY CHANGES", "EXIT"])

    def test_options_values_and_focus(self):
        self.assertEqual(opts(self.out), {
            "Boot Sequence": "Windows Boot Manager", "Secure Boot": "ON",
            "Secure Boot Mode": "Deployed Mode", "Expert Key Management": "OFF",
            "Enable PXE Boot Priority": "OFF"})
        self.assertEqual(self.out["focus"], "Secure Boot")
        sb = next(o for o in self.out["options"] if o["label"] == "Secure Boot")
        self.assertEqual((sb["kind"], sb["focused"]), ("switch", True))
        self.assertEqual(screen.summary(self.out), "BIOS Setup（圖形化） · 頁 Boot Configuration · 焦點 Secure Boot · 變更 0 項")

    def test_switch_wins_over_the_word(self):
        read = fixture("graphical")
        for s in read["switches"]:
            if s["y"] == 408:
                s["on"] = False         # the picture says off although the text says ON
        self.assertEqual(opts(screen.parse(read))["Secure Boot"], "OFF")

    def test_no_frame_no_focus_but_menu_still_found(self):
        read = fixture("graphical")
        read["frames"] = []
        out = screen.parse(read)
        self.assertEqual(len(out["menu"]), 10)
        self.assertIsNone(out["focus"])


class TextSetupTests(unittest.TestCase):
    """A text-mode setup: tab bar, label and [value] on one row, focus by colour."""

    def setUp(self):
        self.out = screen.parse(fixture("text"))

    def test_tabs_options_focus(self):
        o = self.out
        self.assertEqual((o["kind"], o["style"], o["menu"]), ("bios", "text", []))
        self.assertEqual([t["name"] for t in o["tabs"] if t["selected"]], ["Boot"])
        self.assertEqual(o["page"], "Boot")
        self.assertEqual(o["focus"], "Quiet Boot")
        values = opts(o)
        self.assertEqual(values["Quiet Boot"], "Enabled")
        self.assertEqual(values["Bootup NumLock State"], "ON")
        self.assertEqual(values["Setup Prompt Timeout"], "1")
        self.assertEqual([x["label"] for x in o["options"] if x["kind"] == "section"],
                         ["Boot Configuration", "Boot Option Priorities"])

    def test_help_and_keys(self):
        self.assertEqual(self.out["help"], ["Enables or disables Quiet Boot option"])
        self.assertIn("F10: Save & Exit", self.out["keys"])
        self.assertEqual(len(self.out["keys"]), 8)

    def test_letters_are_not_switches(self):
        self.assertEqual(self.out["style"], "text")


class KindTests(unittest.TestCase):
    def line(self, text, y, x=10):
        return {"text": text, "x": x, "y": y, "w": 300, "h": 30, "score": 0.99}

    def kind(self, *texts):
        return screen.parse({"width": 1920, "height": 1080,
                             "lines": [self.line(t, 200 + 40 * k) for k, t in enumerate(texts)]})

    def test_kinds(self):
        self.assertEqual(self.kind("UEFI Interactive Shell v2.2", "Shell> ")["kind"], "uefi_shell")
        self.assertEqual(self.kind("FS0:\\EFI\\> ls")["kind"], "uefi_shell")
        self.assertEqual(self.kind("Press F2 to enter Setup", "F12 Boot Menu")["kind"], "post")
        self.assertEqual(self.kind("Recycle Bin", "Type here to search")["kind"], "os")
        out = self.kind("hello", "world")
        self.assertEqual((out["kind"], out["options"], out["confidence"]), ("unknown", [], 0.0))
        self.assertEqual(screen.summary(out), "畫面：unknown")

    MENU = ("One-Time Boot Settings", "Pre-Boot Tasks", "UEFI Boot Devices", "Windows Boot Manager",
            "ONBOARD NIC (IPV4)", "BIOS SETUP", "Device Configuration")

    def test_boot_menu_is_not_setup(self):
        out = self.kind(*self.MENU)
        self.assertEqual((out["kind"], out["menu"], out["page"]), ("boot_menu", [], None))
        self.assertNotIn("bios_goto", screen.tools_for(out["kind"]))
        self.assertIn("開機選單", screen.summary(out))
        self.assertEqual(self.kind(*self.MENU, "System Setup")["kind"], "boot_menu")
        self.assertEqual(self.kind("Please select boot device:", "UEFI: USB Disk", "Windows Boot Manager",
                                   "Enter Setup")["kind"], "boot_menu")
        entries = ("BIOS Setup", "Diagnostics", "Device Configuration")
        for menu in (("Please select boot device:", "Windows Boot Manager", "BIOS Setup"),      # one device
                     ("One-Time Boot Menu", "Windows Boot Manager", *entries),
                     ("Boot Menu", "USB HDD", *entries),
                     ("Boot Menu", "Windows Boot Manager", "UEFI: USB Disk", "System Setup"),   # Setup as an entry
                     ("Boot Menu", "Windows Boot Manager", "UEFI: USB Disk", "Setup Utility"),
                     ("UEFI Boot Menu", "UEFI USB Drive", *entries),
                     ("UEFI Boot Menu", "Windows Boot Manager", "UEFI: USB Disk")):
            self.assertEqual(self.kind(*menu)["kind"], "boot_menu", menu)
            self.assertEqual(judge([self.line(t, 200 + 40 * k) for k, t in enumerate(menu)]), "boot_menu", menu)

    def test_the_boot_page_of_setup_is_still_setup(self):
        devices = ("Boot Option #1 [Windows Boot Manager]", "Boot Option #2 [UEFI: USB Disk]", "UEFI PXE IPv4")
        for page in (("System Setup", "Boot Configuration", "One-Time Boot Menu", *devices),
                     ("BIOS Setup", "Boot Manager", *devices, "0 changes were made"),
                     ("Aptio Setup", "Boot Menu", *devices, "F10: Save & Exit"),
                     ("BIOS Setup", "Boot Sequence", *devices),
                     ("Aptio Setup", "Boot Menu", *devices[:2], "F10: Save", "Esc: Exit"),
                     ("Aptio Setup", "Boot Menu", *devices[:2], "Esc: Exit"),
                     ("Aptio Setup", "Boot Menu", "Windows Boot Manager", "UEFI: USB Disk", "F10: Save", "Esc: Exit"),
                     ("InsydeH2O Setup Utility", "Boot Menu", "Windows Boot Manager", "USB HDD", "F10: Save"),
                     ("Aptio Setup", "Boot Menu", "Windows Boot Manager", "UEFI: USB Disk", "Select Screen")):
            self.assertEqual(self.kind(*page)["kind"], "bios", page)
            self.assertEqual(judge([self.line(t, 200 + 40 * k) for k, t in enumerate(page)]) in ("boot_menu", "unclear"), False, page)

    def test_nothing_works_on_a_screen_that_may_be_a_boot_menu(self):
        """Only what is proven to be Setup is "bios"; the rest is a menu or unclear."""
        entries = ("BIOS Setup", "Diagnostics", "Device Configuration")
        for menu, kind in (
                (("F12 Boot Menu", "Windows Boot Manager", "USB HDD", *entries), "boot_menu"),
                (("One Time Boot Settings", "UEFI Boot Devices", "Windows Boot Manager", *entries, "Copyright 2026 Acme"), "boot_menu"),
                (("Boot Menu", "UEFI: SSD", "Windows Boot Manager", "Enter Setup", "Copyright 2026 Acme"), "boot_menu"),
                (("One-Time Boot Menu", "Windows Boot Manager", "Boot Configuration", "BIOS Setup"), "boot_menu"),
                (("UEFI Boot Menu", "Windows Boot Manager", "Esc: Exit"), "boot_menu"),
                (("Boot Menu", "Windows Boot Manager"), "boot_menu"),
                (("Boot Manager", "OS Boot Manager", "Boot From EFI File", "BIOS Setup", "System Diagnostics", "System Setup"), "unclear"),
                (("Boot Menu", "Disk 1", "BIOS Setup", "Esc: Exit"), "unclear"),
                (("Please select boot devlce:", "Windows Boot Manager", "BIOS Setup"), "unclear"),       # misread
                (("Please select boot devlce:", "Windows Boot Managar", "BIOS Setup"), "unclear"),
                (("Windows Boot Manager", "USB HDD", "BIOS Setup", "ESC to boot using defaults"), "unclear"),
                (("Aptio Setup Utility", "Boot Manager", "Windows Boot Manager", "UEFI: USB Disk"), "unclear"),
                (("System Setup", "Welcome"), "unclear")):
            out = self.kind(*menu)
            self.assertEqual((out["kind"], out["menu"], out["options"]), (kind, [], []), menu)
            self.assertFalse([t for t in screen.tools_for(kind) if t.startswith("bios_")])
            self.assertIn("截圖" if kind == "unclear" else "開機選單", screen.summary(out))
            n, sent = BiosNav(lambda: out, lambda *a: sent.append(a), click=lambda *a: sent.append(a)), []  # noqa: B023
            for run in (lambda: n.goto("BIOS Setup"), n.build_map, n.read_page, lambda: n.set("BIOS Setup", "On")):
                with self.assertRaises(ToolError) as ctx:
                    run()
                self.assertEqual(ctx.exception.code, "BOOT_MENU" if kind == "boot_menu" else "SCREEN_UNCLEAR")
            self.assertEqual(sent, [])

    def test_a_logo_screen_is_neither(self):
        for logo in (("F2 BIOS Setup", "F12 Boot Menu"), ("Press F2 to enter BIOS Setup", "Press F12 for the boot menu"),
                     ("ACME", "F2 System Setup")):
            self.assertEqual(self.kind(*logo)["kind"], "post", logo)

    def test_the_pages_in_the_tab_bar_or_menu_prove_setup(self):
        read = mouse_setup(title="Boot Configuration")
        read["lines"] = [n for n in read["lines"] if "change" not in n["text"]]
        self.assertEqual(screen.parse(read)["kind"], "bios")

    def test_empty(self):
        out = screen.parse({"width": 0, "height": 0, "lines": []})
        self.assertEqual(out["kind"], "unknown")


class StableReadTests(unittest.TestCase):
    """read_screen waits until the picture stops changing, then reads once."""

    def make(self, frames):
        seq = iter(range(1, 1000))
        pics = iter(frames)
        video = types.SimpleNamespace()
        video.frame = lambda wait_ms=0: ({"seq": 0, "captured_utc_ms": now_ms()}, b"first")

        def wait_frame(after, timeout):
            time.sleep(0.002)
            try:
                return ({"seq": next(seq), "captured_utc_ms": now_ms()}, next(pics))
            except StopIteration:
                return None
        video.wait_frame = wait_frame
        reads = []
        ocr = types.SimpleNamespace(read=lambda jpeg, layout=False: reads.append(jpeg) or dict(
            fixture("text"), ms=5))
        svc = types.SimpleNamespace(video=video, ocr=ocr, last_screen=None, _reads=[],
                                    framediff=types.SimpleNamespace(check=lambda *a, **k: None))
        from kvm_scope.core.settle import Settler
        svc.settler = Settler(video)
        from kvm_scope.core.ocr_cache import PartialReader
        svc.screen_ocr = PartialReader(lambda jpeg, region: ocr.read(jpeg, layout=True),
                                       shrink=lambda jpeg: (1, 1, 1, 1, jpeg))
        return svc, reads

    def run_read(self, frames, **kw):
        svc, reads = self.make(frames)
        shrink = lambda jpeg: (1, 1, 1, 1, jpeg)    # noqa: E731 - the bytes stand for the picture
        cells = lambda a, b, w, h: [] if a == b else [(0, 0)]  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.shrink", shrink), \
                mock.patch("kvm_scope.core.framediff.changed_cells", cells):
            out = Service.read_screen(svc, **kw)
        return out, reads, svc

    def test_reads_the_settled_picture(self):
        out, reads, svc = self.run_read([b"a", b"b", b"c"] + [b"c"] * 50, settle_ms=50, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual(reads, [b"c"])
        self.assertEqual(out["focus"], "Quiet Boot")
        self.assertIs(svc.last_screen, out)

    def test_never_settles_reads_the_last_and_says_so(self):
        frames = [bytes([k % 250]) for k in range(400)]
        out, reads, _ = self.run_read(frames, settle_ms=5000, timeout_ms=100)
        self.assertFalse(out["stable"])
        self.assertEqual(len(reads), 1)

    def test_no_new_frame_is_not_a_still_screen(self):
        out, _, svc = self.run_read([], settle_ms=50, timeout_ms=1200)
        self.assertEqual((out["stable"], out["stalled"]), (False, True))
        self.assertGreaterEqual(out["frame_age_ms"], 1000)
        self.assertIn("沒有更新", out["summary"])

    def test_a_still_screen_that_keeps_coming_is_stable(self):
        out, _, _ = self.run_read([b"first"] * 200, settle_ms=50, timeout_ms=1200)
        self.assertEqual((out["stable"], out["stalled"]), (True, False))
        self.assertLess(out["frame_age_ms"], 500)

    def test_polling_notices_that_the_picture_stopped(self):
        out, _, svc = self.run_read([b"first"] * 200, settle_ms=50, timeout_ms=1200)
        svc.framediff.check = lambda *a, **k: {"changed": False}
        age = [0]
        svc.video.frame = lambda wait_ms=0: ({"seq": out["seq"], "captured_utc_ms": now_ms() - age[0]}, b"first")
        again = Service.read_screen(svc, since=out["seq"])
        self.assertEqual((again["unchanged"], again["stable"]), (True, True))
        age[0] = 3000
        old = Service.read_screen(svc, since=out["seq"])
        self.assertEqual((old.get("unchanged"), old["stable"], old["stalled"]), (None, False, True))
        self.assertTrue(Service.read_screen(svc, since=out["seq"])["unchanged"])

    def run_timed(self, cells_at, read_sec=0.0, times=1, **kw):
        """A 1920x1080 screen that looks like cells_at(seconds since the start),
        {cell: look}; a read takes read_sec. The last of `times` reads counts."""
        svc, _ = self.make([])
        began, seq, reads = time.monotonic(), [0], []

        def now_frame():
            seq[0] += 1
            return {"seq": seq[0], "captured_utc_ms": now_ms()}, cells_at(time.monotonic() - began)

        def wait_frame(after, timeout):
            time.sleep(0.01)
            return now_frame()

        def read(jpeg, full=False):
            reads.append(jpeg)
            time.sleep(read_sec)
            return dict(fixture("text"), ms=round(read_sec * 1000))
        svc.video.frame, svc.video.wait_frame = lambda wait_ms=0: now_frame(), wait_frame
        svc.screen_ocr = types.SimpleNamespace(read=read)
        diff = lambda a, b, w, h: {c for c in {**a, **b} if a.get(c) != b.get(c)}  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.shrink", lambda look: (1920, 1080, 480, 270, look)), \
                mock.patch("kvm_scope.core.framediff.changed_cells", diff):
            for _ in range(times):
                start = time.monotonic()
                out = Service.read_screen(svc, **kw)
        return out, reads, time.monotonic() - start

    @staticmethod
    def advert(t, cells=12):
        return {(x, 5): int(t / 0.1) for x in range(cells)}

    def test_reading_overlaps_the_wait(self):
        out, reads, took = self.run_timed(lambda t: {}, read_sec=0.3, settle_ms=400, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual((len(reads), out["moving"]), (1, []))
        self.assertLess(took, 0.6)          # one after the other would be 0.7

    def test_a_change_during_the_read_is_read_again(self):
        out, reads, _ = self.run_timed(lambda t: {(1, 1): t > 0.25}, read_sec=0.2, settle_ms=400, timeout_ms=3000)
        self.assertTrue(out["stable"])
        self.assertEqual(reads, [{(1, 1): False}, {(1, 1): True}])

    def test_an_animation_is_not_waited_for(self):
        out, _, took = self.run_timed(self.advert, settle_ms=400, timeout_ms=4000)
        self.assertTrue(out["stable"])
        self.assertLess(took, 2.0)
        self.assertEqual(len(out["moving"]), 1)
        _, _, again = self.run_timed(self.advert, times=2, settle_ms=400, timeout_ms=4000)
        self.assertLess(again, 0.7)         # the spot is still known

    def test_the_rest_still_has_to_stop(self):
        # A menu draws a new row every 0.2 s next to the animation.
        def drawing(t):
            return {**self.advert(t), **{(20, y): t > 0.2 * y for y in range(1, 13)}}
        out, reads, took = self.run_timed(drawing, settle_ms=400, timeout_ms=5000)
        self.assertTrue(out["stable"])
        self.assertGreater(took, 2.4)
        self.assertTrue(all(reads[-1][(20, y)] for y in range(1, 13)))

    def test_a_known_animation_does_not_hide_a_page_switch(self):
        from kvm_scope.core.settle import Settler
        look = {(1, 1): "menu"}
        settler = Settler(None)
        settler._last = (time.monotonic(), (1920, 1080, 480, 270, look), {(3, 3)})
        diff = lambda a, b, w, h: {c for c in {**a, **b} if a.get(c) != b.get(c)}  # noqa: E731
        with mock.patch("kvm_scope.core.framediff.changed_cells", diff):
            same = settler._known((1920, 1080, 480, 270, {**look, (3, 3): "next"}))
            other = settler._known((1920, 1080, 480, 270, {(1, 1): "another page"}))
        self.assertEqual((same, other), ({(3, 3)}, set()))

    def test_a_video_over_most_of_the_screen_is_not_still(self):
        def film(t):
            return {(x, y): int(t / 0.05) for x in range(30) for y in range(12)}
        out, _, _ = self.run_timed(film, settle_ms=400, timeout_ms=1500)
        self.assertFalse(out["stable"])


def mouse_setup(mark=2, title="Storage", shapes=True):
    """A setup driven by the mouse: switches in cards, a left menu with a bar at
    the open page, a banner with the page title, values under or beside names."""
    def line(text, x, y, h=24, fg=(110, 110, 110), bg=(255, 255, 255), w=None):
        return {"text": text, "x": x, "y": y, "w": w or 9 * len(text), "h": h, "score": 0.99, "fg": list(fg), "bg": list(bg)}
    card, dark = (215, 215, 215), (60, 60, 60)
    names = ["Overview", "Boot Configuration", "Storage", "Display", "Power", "Security"]
    lines = [line("BIOS Setup", 100, 10, 33), line("Advanced", 11, 111, bg=card), line("Setup", 11, 135, bg=card),
             line("ON", 52, 166, bg=card, w=31), line("Help Text", 127, 112, bg=card), line("OFF", 167, 164, bg=card, w=33),
             line(title, 412, 68, 40, (255, 255, 255), (0, 139, 245)), line("SEARCH", 1693, 95), line("About", 9, 974),
             line("Drive Mode", 400, 140, fg=dark), line("RAID On", 400, 164, fg=(135, 135, 135)),
             line("SATA-0", 400, 300, fg=dark), line("ON", 450, 330, w=31),
             line("SATA-1", 400, 390, fg=dark), line("OFF", 450, 420, w=33),
             line("4", 1862, 134, 16, w=10),              # the scroll bar's arrow, misread
             line("EXIT", 1800, 1010), line("0", 895, 1008, w=12), line("changes were made", 940, 1005)]
    lines += [line(n, 9, 237 + 31 * k) for k, n in enumerate(names)]
    def sw(x, y, on):
        return {"x": x, "y": y, "w": 32, "h": 19, "on": on}
    out = {"width": 1920, "height": 1080, "lines": lines, "frames": [], "switches": [], "bars": [], "thumbs": []}
    if shapes:
        out["switches"] = [sw(16, 169, True), sw(132, 167, False), sw(408, 332, True), sw(408, 422, False)]
        out["bars"] = [{"x": 0, "y": 235 + 31 * mark, "w": 4, "h": 29}]
        out["thumbs"] = [{"x": 1859, "y": 152, "w": 19, "h": 358, "down": [1867, 960]}]
    return out


DARK, GREY = (60, 60, 60), (135, 135, 135)


def long_page():
    """A page of 1700 px: (lines, switches, what it says). Four cells in a row, values that
    repeat, the same option under every port, and a table of lines that are all alike."""
    lines, switches, says, y = [], [], [], 20
    def put(text, x, y, fg=DARK):
        lines.append({"text": text, "x": x, "y": y, "w": 9 * len(text), "h": 22, "fg": list(fg)})
    for block in ("System", "Processor", "Memory"):
        put(block.upper(), 400, y, GREY)
        says.append((block.upper(), None))
        for row in range(3):
            for col in range(4):
                name, value = f"{block} item {'ABC'[row]}{'KLMN'[col]}", "{None}" if row else f"{block} {'KLMN'[col]}"
                put(name, 700 + 290 * col, y)
                put(value, 700 + 290 * col, y + 23, GREY)
                says.append((name, value))
            y += 85
        y += 40
    for port in range(5):
        put(f"SATA Port {port}", 400, y)
        put("Status", 400, y + 40)
        put("ON" if port % 2 else "OFF", 445, y + 80, GREY)
        if port != 3:                               # one switch is not made out: only its word
            switches.append({"x": 408, "y": y + 80, "w": 34, "h": 19, "on": bool(port % 2)})
        says += [(f"SATA Port {port}", None), ("Status", "ON" if port % 2 else "OFF")]
        y += 125
    put("Event Log", 400, y)
    says.append(("Event Log", None))
    for k in range(6):
        put("01/01/2013 00:00:00 the same thing went wrong once again.", 400, y + 40 + 25 * k, GREY)
    return lines, switches, says, y + 200


def look_at(page, top, view=(125, 975)):
    """What OCR gives of ``page`` scrolled down by ``top``: half a line at the edge is misread."""
    lines, switches, _says, height = page
    out = mouse_setup()
    out["lines"] = [n for n in out["lines"] if n["x"] < 380 or not 125 < n["y"] < 1000]
    out["switches"] = out["switches"][:2]
    size = view[1] - view[0]
    for n in lines:
        y = n["y"] - top + view[0]
        cut = max(view[0] - y, y + n["h"] - view[1], 0)
        if cut < n["h"] * 0.7:
            text = n["text"] if not cut else n["text"][::-1].replace("e", "c") if cut > 3 else n["text"]
            out["lines"].append(dict(n, text=text, y=max(y, view[0]), h=n["h"] - cut, score=0.9, bg=[255, 255, 255]))
    for s in switches:
        y = s["y"] - top + view[0]
        if view[0] <= y and y + s["h"] <= view[1]:
            out["switches"].append(dict(s, y=y))
    bar = 797
    out["thumbs"] = [{"x": 1859, "y": 152 + bar * top // height, "w": 19, "h": bar * size // height}]
    if not top:
        out["thumbs"][0]["down"] = [1867, 960]          # later the pointer lies on it
    return screen.parse(out), max(0, height - size)


class ScrolledPageTests(unittest.TestCase):
    def join(self, page, tops):
        rows = PageRows()
        for top in tops:
            s = look_at(page, top)[0]
            rows.add(s["options"], s["spots"])
        self.assertEqual(len(rows.add(s["options"], s["spots"])), len(s["options"]))
        return [(o["label"], o["value"]) for o in rows.rows], rows.doubt

    def test_every_row_once_wherever_the_page_stops(self):
        page = long_page()
        end = look_at(page, 0)[1]
        for step in range(40, 640, 7):
            tops = [*range(0, end, step), end]
            got, doubt = self.join(page, tops)
            self.assertEqual((got, doubt), (page[2], False), step)

    def test_one_stop_anywhere_between_top_and_a_little_further(self):
        page = long_page()
        for middle in range(0, 300, 3):         # the row of names is cut off, its values are not
            got, doubt = self.join(page, [0, middle, 300])
            self.assertEqual((got, doubt), (page[2][:len(got)], False), middle)

    def test_back_up_and_the_same_screen_add_nothing(self):
        page = long_page()
        want = self.join(page, [0, 300, 600])
        self.assertEqual(self.join(page, [0, 300, 300, 600, 600, 300, 0, 450]), want)

    def test_a_page_all_alike_is_not_guessed_at(self):
        lines = [{"text": "Status", "x": 400, "y": 20 + 40 * k, "w": 60, "h": 22, "fg": list(DARK)} for k in range(60)]
        page = (lines, [], [], 2400)
        got, doubt = self.join(page, [0, 400])
        self.assertTrue(len(got) == 31 or doubt, (len(got), doubt))
        rows = PageRows()
        for top in (0, 400):
            s = look_at(page, top)[0]
            rows.add(s["options"], dict(s["spots"], thumb=None))
        self.assertTrue(rows.doubt)

    def test_a_jump_past_a_whole_screen_is_a_doubt(self):
        self.assertTrue(self.join(long_page(), [0, 851])[1])


class MouseSetupTests(unittest.TestCase):
    def test_menu_switches_and_options(self):
        o = screen.parse(mouse_setup())
        self.assertEqual((o["kind"], o["style"], o["pointer"], o["page"], o["changes"]),
                         ("bios", "graphical", True, "Storage", 0))
        self.assertEqual([m["name"] for m in o["menu"]],
                         ["Overview", "Boot Configuration", "Storage", "Display", "Power", "Security"])
        self.assertEqual([m["name"] for m in o["menu"] if m["selected"]], ["Storage"])
        self.assertEqual([(s["label"], s["value"]) for s in o["side"]], [("Advanced Setup", "ON"), ("Help Text", "OFF")])
        self.assertEqual(opts(o), {"Drive Mode": "RAID On", "SATA-0": "ON", "SATA-1": "OFF"})
        self.assertTrue(o["more"])
        self.assertNotIn("4", [x["label"] for x in o["options"]])
        right = max(9 + 9 * len(m["name"]) for m in o["menu"])
        self.assertTrue(all(right < m["at"][0] < 400 for m in o["menu"]))      # beside the text, inside the row

    def test_the_title_names_the_page_not_the_highlight(self):
        o = screen.parse(mouse_setup(mark=4))
        self.assertEqual(o["page"], "Storage")

    def choice(self, dots=((774, True),), rings=((410, False),), extra=(), pale=False):
        read = mouse_setup()
        read["lines"] = [n for n in read["lines"] if n["x"] < 380 or not 125 < n["y"] < 1000]
        read["switches"] = read["switches"][:2]
        white, black, grey = [255, 255, 255], [20, 20, 20], [100, 100, 100]
        rows = [("Security Chip", 400, 200, black), ("Security Chip", 400, 245, [192] * 3 if pale else [66] * 3),
                ("The chip keeps the keys of the operating system, among others.", 400, 285, grey),
                ("Disabled", 440, 330, grey), ("Enabled", 803, 330, grey),
                ("When disabled, the chip", 440, 356, grey), ("When enabled, the chip", 803, 356, grey),
                ("is not there for the system", 441, 381, grey), ("Next Heading", 400, 460, black), *extra]
        read["lines"] += [{"text": t, "x": x, "y": y, "w": 9 * len(t), "h": 24, "score": .99, "fg": fg, "bg": white}
                          for t, x, y, fg in rows]
        read["circles"] = [{"x": x, "y": 332, "w": 20, "h": 20, "on": on} for x, on in (*dots, *rings)]
        return screen.parse(read)["options"]

    def test_the_chosen_circle_is_the_value(self):
        got = self.choice()
        self.assertEqual([(o["label"], o["value"], o["kind"]) for o in got],
                         [("Security Chip", None, "section"), ("Security Chip", "Enabled", "choice"), ("Next Heading", None, "section")])
        self.assertEqual((got[1]["choices"], "disabled" in got[1]), (["Disabled", "Enabled"], False))
        self.assertEqual(self.choice(dots=((411, True),), rings=())[1]["value"], "Disabled")     # the empty ones were not made out
        rows = PageRows()
        rows.add(got)
        self.assertEqual(rows.options()[1], {"label": "Security Chip", "value": "Enabled", "kind": "choice",
                                             "choices": ["Disabled", "Enabled"], "group": "Security Chip"})

    def test_a_choice_that_cannot_be_made_out_has_no_value(self):
        for dots, rings in (((), ((410, False), (774, False))), (((410, True), (774, True)), ())):
            got = self.choice(dots, rings)[1]
            self.assertEqual((got["kind"], got["value"], got["choices"]), ("choice", None, ["Disabled", "Enabled"]))

    def test_what_is_greyed_out_says_so(self):
        got = self.choice(pale=True, extra=[("Fast Start", 400, 520, [192] * 3), ("OFF", 445, 560, [203] * 3), ("Slow Start", 400, 620, [60] * 3),
                                            ("ON", 445, 660, [120] * 3)])
        self.assertEqual([(o["label"], o["value"], o.get("disabled", False)) for o in got if o["kind"] != "section"],
                         [("Security Chip", "Enabled", True), ("Fast Start", "OFF", True), ("Slow Start", "ON", False)])

    def test_still_a_mouse_setup_without_bar_and_switches(self):
        o = screen.parse(mouse_setup(shapes=False))      # greyed out behind a dialog
        self.assertTrue(o["pointer"])
        self.assertEqual([m["name"] for m in o["menu"] if m["selected"]], ["Storage"])


try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None


@unittest.skipIf(cv2 is None, "needs the OCR packages")
class ShapeTests(unittest.TestCase):
    def draw(self):
        im = np.full((1080, 1920, 3), 255, np.uint8)
        im[105:198, 12:353] = 215                                   # a grey card
        def pill(x, y, colour, on):
            cv2.rectangle(im, (x + 9, y), (x + 31, y + 18), colour, -1)
            for cx in (x + 9, x + 31):
                cv2.circle(im, (cx, y + 9), 9, colour, -1)
            cv2.circle(im, (x + 33 if on else x + 7, y + 9), 8, (255, 255, 255), -1)
        pill(16, 168, (176, 116, 0), True)
        pill(408, 400, (176, 116, 0), True)
        pill(408, 500, (110, 110, 110), False)
        im[234:263, 0:4] = (160, 20, 120)                           # the bar in the menu
        im[152:600, 1859:1878] = 184                                # scroll bar and its arrow
        cv2.fillPoly(im, [np.array([[1861, 956], [1873, 956], [1867, 963]])], (184, 184, 184))
        im[1005:1033, 871:930] = (0, 200, 255)                      # a yellow counter is no switch
        return im

    def test_circles_of_a_choice(self):
        from kvm_scope.core import ocr_worker
        im = self.draw()
        cv2.circle(im, (784, 300), 5, (230, 160, 0), -1)
        for x in (421, 1147):
            cv2.circle(im, (x, 300), 9, (245, 245, 245), 1, cv2.LINE_AA)
        cv2.putText(im, "o", (440, 700), cv2.FONT_HERSHEY_SIMPLEX, 1, (60, 60, 60), 2)
        lines = [{"x": x, "y": 288, "w": 80, "h": 25} for x in (440, 803, 1166)] + [{"x": 470, "y": 680, "w": 80, "h": 25}]
        for quality in (95, 80):
            seen = cv2.imdecode(cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, quality])[1], cv2.IMREAD_COLOR)
            dots = [c for c in ocr_worker.shapes(seen, 0, 0)["circles"] if c["y"] < 400]
            self.assertEqual([(round(c["x"] + c["w"] / 2, -1), c["on"]) for c in dots], [(780, True)])
            self.assertEqual([round(c["x"] + c["w"] / 2, -1) for c in ocr_worker.rings(seen, lines)], [420, 1150])

    def test_shapes(self):
        from kvm_scope.core import ocr_worker
        out = ocr_worker.shapes(self.draw(), 0, 0)
        self.assertEqual(sorted((s["y"] // 100, s["on"]) for s in out["switches"]), [(1, True), (4, True), (5, False)])
        self.assertEqual([(b["x"], b["y"], b["h"]) for b in out["bars"]], [(0, 234, 29)])
        self.assertEqual(len(out["thumbs"]), 1)
        self.assertAlmostEqual(out["thumbs"][0]["down"][0], 1867, delta=2)


if __name__ == "__main__":
    unittest.main()
