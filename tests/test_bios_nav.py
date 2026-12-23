"""bios_nav against a simulated BIOS Setup: every action must check the
screen after its keys and stop, saying what it saw, when it did not move."""

import unittest

from kvm_scope.core import bios_nav
from kvm_scope.core.bios_nav import BiosNav, find_page
from kvm_scope.core.errors import ToolError


def opt(label, value=None, values=None, kind="choice"):
    return {"label": label, "value": value, "values": values or ([value] if value else []), "kind": kind}


class FakeSetup:
    """A small setup: pages reached by tabs (text mode) or a left menu
    (graphical). Up/Down move the focus, +/- cycle a value, Space flips a
    switch; only ``window`` rows of a page are visible at a time."""

    def __init__(self, pages, style="tabs", window=10, frozen=False, kind="bios", ocr=None):
        self.pages = pages                      # [(name, [opt...])]
        self.style, self.window, self.frozen, self.kind = style, window, frozen, kind
        self.page = 0
        self.focus = {k: 0 for k in range(len(pages))}
        self.top = {k: 0 for k in range(len(pages))}
        self.on_menu = style == "menu"
        self.changes = 0
        self.pressed = []
        self.ocr = ocr or {}                    # label -> how OCR misreads it

    def items(self, page=None):
        return [o for o in self.pages[self.page if page is None else page][1] if o["kind"] != "section"]

    def press(self, keys, repeat=1):
        for _ in range(repeat):
            self.pressed.append(keys)
            if not self.frozen:
                self.key(keys)

    def key(self, k):
        items, p = self.items(), self.page
        if self.style == "tabs" and k in ("Left", "Right"):
            self.page = max(0, min(len(self.pages) - 1, p + (1 if k == "Right" else -1)))
        elif self.style == "menu" and self.on_menu and k in ("Up", "Down"):
            self.page = max(0, min(len(self.pages) - 1, p + (1 if k == "Down" else -1)))
        elif self.style == "menu" and self.on_menu and k in ("Enter", "Right"):
            self.on_menu = not items
        elif self.style == "menu" and k == "Left":
            self.on_menu = True
        elif k in ("Up", "Down") and items:
            f = max(0, min(len(items) - 1, self.focus[p] + (1 if k == "Down" else -1)))
            self.focus[p] = f
            if f < self.top[p]:
                self.top[p] = f
            elif f >= self.top[p] + self.window:
                self.top[p] = f - self.window + 1
        elif items:
            o = items[self.focus[p]]
            step = {"NumpadAdd": 1, "Shift+Equal": 1, "NumpadSubtract": -1, "Minus": -1}.get(k)
            if o["kind"] == "switch" and k == "Space":
                o["value"] = "OFF" if o["value"] == "ON" else "ON"
                self.changes += 1
            elif o["kind"] == "choice" and step and len(o["values"]) > 1:
                i = o["values"].index(o["value"])
                o["value"] = o["values"][(i + step) % len(o["values"])]
                self.changes += 1

    def read(self):
        if self.kind != "bios":
            return {"kind": self.kind, "options": []}
        p = self.page
        rows = self.pages[p][1]
        focus_obj = self.items()[self.focus[p]] if self.items() and not self.on_menu else None
        vis_items = self.items()[self.top[p]:self.top[p] + self.window]
        options = []
        for o in rows:
            if o["kind"] == "section" or o in vis_items:
                options.append({"label": self.ocr.get(o["label"], o["label"]), "value": o["value"],
                                "kind": o["kind"], "focused": o is focus_obj})
        names = [{"name": n, "selected": k == p} for k, (n, _o) in enumerate(self.pages)]
        return {"kind": "bios", "page": self.pages[p][0], "options": options,
                "tabs": names if self.style == "tabs" else [],
                "menu": names if self.style == "menu" else [],
                "focus": focus_obj["label"] if focus_obj else (self.pages[p][0] if self.on_menu else None),
                "changes": self.changes}


def setup(**kw):
    return FakeSetup([
        ("Main", [opt("System Time", "10:00", kind="text"), opt("BIOS Version", "1.4.2", kind="text")]),
        ("Advanced", [opt("CPU", kind="section"),
                      opt("Hyper-Threading", "Enabled", ["Enabled", "Disabled"]),
                      opt("Turbo Mode", "Enabled", ["Enabled", "Disabled"])]),
        ("Boot", [opt("Boot Mode", "UEFI", ["UEFI", "Legacy"]),
                  opt("Secure Boot", "ON", kind="switch"),
                  opt("Fast Boot", "Disabled", ["Disabled", "Enabled"]),
                  opt("Boot Delay", "0", ["0", "1", "2", "5", "10"])]),
        ("Exit", []),
    ], **kw)


def nav(fake, **kw):
    return BiosNav(fake.read, fake.press, **kw)


class GotoTests(unittest.TestCase):
    def test_tab_bar(self):
        fake = setup()
        s = nav(fake).goto("Boot")
        self.assertEqual(s["page"], "Boot")
        self.assertEqual(fake.pressed, ["Right", "Right"])

    TWINS = (("CPU Configuration", "GPU Configuration"), ("Processor", "Processors"), ("Performance", "Perfomance"))

    def test_a_page_with_a_similar_name_is_not_the_page(self):
        for style in ("tabs", "menu"):
            for a, b in self.TWINS:
                for start, name in ((0, b), (1, a)):
                    fake = FakeSetup([(a, [opt("First", "1", ["1"])]), (b, [opt("Second", "2", ["2"])])], style=style)
                    fake.page = start
                    with self.subTest(style=style, name=name):
                        self.assertEqual(nav(fake).goto(name)["page"], name)
                        self.assertEqual(fake.page, 1 - start)

    def test_the_map_keeps_similar_pages_apart(self):
        for style in ("tabs", "menu"):
            for a, b in self.TWINS:
                fake = FakeSetup([(a, [opt("First", "1", ["1"])]), (b, [opt("Second", "2", ["2"])])], style=style)
                pages = nav(fake).build_map()["pages"]
                self.assertEqual([(p["name"], p["page"], [o["label"] for o in p["options"]]) for p in pages],
                                 [(a, a, ["First"]), (b, b, ["Second"])], style)

    def test_already_there_presses_nothing(self):
        fake = setup()
        nav(fake).goto("main")
        self.assertEqual(fake.pressed, [])

    def test_left_menu_from_the_content(self):
        fake = setup(style="menu")
        fake.page, fake.on_menu = 2, False
        s = nav(fake).goto("Advanced")
        self.assertEqual(s["page"], "Advanced")
        self.assertEqual(fake.pressed[0], "Left")

    def test_set_after_going_to_a_menu_page(self):
        fake = setup(style="menu")
        n = nav(fake)
        n.goto("Boot")
        self.assertTrue(fake.on_menu)
        self.assertEqual(n.set("Fast Boot", "Enabled")["after"], "Enabled")
        self.assertIn("Right", fake.pressed)
        self.assertEqual(fake.page, 2)

    def test_unknown_page_lists_what_there_is(self):
        with self.assertRaises(ToolError) as ctx:
            nav(setup()).goto("Chipset")
        self.assertEqual(ctx.exception.code, "PAGE_NOT_FOUND")
        self.assertIn("Advanced", ctx.exception.message)

    def test_keys_that_do_nothing_stop_it(self):
        with self.assertRaises(ToolError) as ctx:
            nav(setup(frozen=True)).goto("Exit")
        self.assertEqual(ctx.exception.code, "PAGE_DID_NOT_MOVE")
        self.assertEqual(ctx.exception.to_dict()["screen"]["page"], "Main")

    def test_an_old_picture_stops_it_without_a_key(self):
        fake = setup()
        n = BiosNav(lambda: dict(fake.read(), stalled=True, frame_age_ms=4200), fake.press)
        with self.assertRaises(ToolError) as ctx:
            n.goto("Boot")
        self.assertEqual((ctx.exception.code, fake.pressed), ("VIDEO_STALLED", []))

    def test_an_unclear_screen_for_a_moment_does_not_stop_the_work(self):
        fake, count = setup(), [0]
        real = fake.read

        def read():
            count[0] += 1
            return dict(real(), kind="unclear", page=None, options=[]) if count[0] % 3 == 0 else real()
        fake.read = read
        self.assertEqual(nav(fake).goto("Boot")["page"], "Boot")
        self.assertEqual(nav(fake, max_steps=500).build_map()["failed"], [])

    def test_boot_menu_gets_no_input(self):
        clicks = []
        for run in (lambda n: n.goto("Boot"), lambda n: n.build_map(), lambda n: n.read_page(),
                    lambda n: n.set("Turbo Mode", "Disabled")):
            fake = setup(kind="boot_menu")
            with self.assertRaises(ToolError) as ctx:
                run(BiosNav(fake.read, fake.press, click=lambda *a: clicks.append(a)))
            self.assertEqual((ctx.exception.code, fake.pressed, clicks), ("BOOT_MENU", [], []))
        self.assertIn("開機裝置", ctx.exception.message)

    def test_not_bios(self):
        with self.assertRaises(ToolError) as ctx:
            nav(setup(kind="os")).goto("Boot")
        self.assertEqual(ctx.exception.code, "SCREEN_NOT_BIOS")


class SetTests(unittest.TestCase):
    def boot(self, **kw):
        fake = setup(**kw)
        fake.page = 2
        return fake

    def test_choice_with_plus(self):
        fake = self.boot()
        out = nav(fake).set("Fast Boot", "Enabled")
        self.assertEqual((out["before"], out["after"], out["changed"]), ("Disabled", "Enabled", True))
        self.assertEqual(out["changes"], [0, 1])
        self.assertEqual(fake.pressed, ["Down", "Down", "NumpadAdd"])

    def test_switch_with_space(self):
        fake = self.boot()
        out = nav(fake).set("Secure Boot", "off")
        self.assertEqual(out["after"], "OFF")
        self.assertEqual(fake.pressed[-1], "Space")

    def test_cycles_to_a_far_value(self):
        fake = self.boot()
        out = nav(fake).set("Boot Delay", "5")
        self.assertEqual(out["after"], "5")
        self.assertEqual(fake.pressed.count("NumpadAdd"), 3)

    def test_value_already_set(self):
        fake = self.boot()
        out = nav(fake).set("Boot Mode", "UEFI")
        self.assertFalse(out["changed"])
        self.assertEqual(fake.pressed, [])

    def test_value_not_offered_goes_back_round(self):
        fake = self.boot()
        with self.assertRaises(ToolError) as ctx:
            nav(fake).set("Boot Delay", "3")
        self.assertEqual(ctx.exception.code, "VALUE_NOT_OFFERED")
        self.assertIn("10", ctx.exception.message)
        self.assertEqual(fake.pages[2][1][3]["value"], "0")     # back where it was

    def test_option_not_on_the_page(self):
        with self.assertRaises(ToolError) as ctx:
            nav(self.boot()).set("Turbo Mode", "Disabled")
        self.assertEqual(ctx.exception.code, "OPTION_NOT_FOUND")

    def test_misread_label_still_matches(self):
        fake = self.boot(ocr={"Secure Boot": "Secure 8oot"})
        self.assertEqual(nav(fake).set("Secure Boot", "OFF")["after"], "OFF")

    def test_a_text_field_is_not_changed_blindly(self):
        fake = setup()
        with self.assertRaises(ToolError) as ctx:
            nav(fake).set("System Time", "11:00")
        self.assertEqual(ctx.exception.code, "VALUE_DID_NOT_CHANGE")
        self.assertEqual(fake.pages[0][1][0]["value"], "10:00")

    def test_step_limit(self):
        fake = self.boot()
        with self.assertRaises(ToolError) as ctx:
            nav(fake, max_steps=2).set("Boot Delay", "10")
        self.assertEqual(ctx.exception.code, "TOO_MANY_STEPS")

    def test_cancel(self):
        with self.assertRaises(ToolError) as ctx:
            nav(self.boot(), cancelled=lambda: True).set("Fast Boot", "Enabled")
        self.assertEqual(ctx.exception.code, "CANCELLED")


class PageAndMapTests(unittest.TestCase):
    def long_page(self):
        rows = [opt(f"Item {k}", "Disabled", ["Disabled", "Enabled"]) for k in range(9)]
        fake = FakeSetup([("Long", rows), ("Other", [opt("X", "1", ["1"])])], window=4)
        fake.focus[0] = 2
        return fake

    def test_long_page_is_read_whole_and_focus_put_back(self):
        fake = self.long_page()
        page = nav(fake).read_page()
        self.assertEqual([o["label"] for o in page["options"]], [f"Item {k}" for k in range(9)])
        self.assertEqual(fake.focus[0], 2)
        self.assertEqual(fake.changes, 0)

    def test_focus_far_down_the_page(self):
        fake = self.long_page()
        fake.page = 0
        nav(fake).set("Item 7", "Enabled")
        self.assertEqual(fake.pages[0][1][7]["value"], "Enabled")

    def test_map_visits_every_page_and_changes_nothing(self):
        fake = setup()
        fake.page = 1
        m = nav(fake, max_steps=500).build_map()
        self.assertEqual([p["name"] for p in m["pages"]], ["Main", "Advanced", "Boot", "Exit"])
        self.assertEqual(fake.changes, 0)
        self.assertEqual(fake.page, 1)                        # back where it started
        self.assertEqual(find_page(m["pages"], "turbo mode")[0], "Advanced")
        self.assertEqual(find_page(m["pages"], "Nothing Here"), (None, None))
        self.assertEqual(bios_nav.map_version(m["pages"]), "1.4.2")
        self.assertFalse(set(fake.pressed) - {"Left", "Right", "Up", "Down"})

    def ports(self, count=5, window=5):
        """A text setup where every port has a Status; headings scroll with the page."""
        rows = []
        for k in range(count):
            rows += [opt(f"SATA Port {k}", kind="section"), opt("Status", "Enabled", ["Enabled", "Disabled"]),
                     opt("Hot Plug", "Disabled", ["Disabled", "Enabled"])]

        class Scrolls(FakeSetup):
            def read(self):
                out = FakeSetup.read(self)
                if self.page:
                    return out
                at = [k for k, r in enumerate(rows) if r["kind"] != "section"][self.focus[0]]
                self.line = min(max(getattr(self, "line", 0), at - window + 1), at)
                shown = rows[self.line:self.line + window]
                focus = self.items()[self.focus[0]]
                return dict(out, options=[{"label": r["label"], "value": r["value"], "kind": r["kind"],
                                           "focused": r is focus} for r in shown])
        return Scrolls([("Storage", rows), ("Other", [])]), rows

    def test_the_same_name_in_several_groups_is_kept(self):
        fake, rows = self.ports()
        rows[7]["value"] = "Disabled"
        out = nav(fake, max_steps=500).read_page()
        self.assertEqual([(o["label"], o["value"]) for o in out["options"]], [(r["label"], r["value"]) for r in rows])
        self.assertEqual([o["group"] for o in out["options"] if o["label"] == "Status"],
                         [f"SATA Port {k}" for k in range(5)])
        self.assertEqual((fake.focus[0], fake.changes), (0, 0))

    def test_set_asks_which_one_and_takes_the_group(self):
        fake, rows = self.ports()
        with self.assertRaises(ToolError) as ctx:
            nav(fake).set("Status", "Disabled")
        err = ctx.exception.to_dict()
        self.assertEqual(err["code"], "AMBIGUOUS_TARGET")
        self.assertEqual([c["group"] for c in err["candidates"]], ["SATA Port 0", "SATA Port 1"])
        self.assertEqual((fake.pressed, fake.changes), ([], 0))
        self.assertEqual(nav(fake).set("SATA Port 3 > Status", "Disabled")["after"], "Disabled")
        self.assertEqual([r["value"] for r in rows if r["label"] == "Status"],
                         ["Enabled"] * 3 + ["Disabled", "Enabled"])

    def test_screens_of_one_page_are_lined_up(self):
        def row(label, value=None):
            return {"label": label, "value": value, "kind": "text" if value else "section"}
        page = bios_nav.PageRows()
        page.add([row("P0"), row("Status", "On"), row("P1"), row("Status")])        # the last one is cut off
        at = page.add([row("junk"), row("P1"), row("Status", "Off"), row("P2"), row("Status", "On")])
        self.assertEqual([(o["label"], o["value"]) for o in page.rows ],
                         [("P0", None), ("Status", "On"), ("P1", None), ("Status", "Off"), ("P2", None), ("Status", "On")])
        self.assertEqual([page.rows[k]["label"] for k in at], ["Status", "P1", "Status", "P2", "Status"])
        size = len(page.rows)
        page.add([row("P1"), row("Status", "Off")])                                # back up: nothing new
        self.assertEqual((len(page.rows), page.doubt), (size, False))

    def test_same(self):
        self.assertTrue(bios_nav.same("[Enabled]", "enabled"))
        self.assertTrue(bios_nav.same("Hyper-Threadlng", "Hyper-Threading"))
        self.assertFalse(bios_nav.same("Enabled", "Disabled"))
        self.assertFalse(bios_nav.same("", "x"))

    def test_a_different_number_is_another_entry(self):
        for a, b in (("Boot Option #1", "Boot Option #2"), ("Boot Option #1", "Boot Option #11"),
                     ("Boot Option #1", "Boot Option #?"), ("PCIe Slot 1 Configuration", "PCIe Slot 2 Configuration"),
                     ("IPv4 PXE Support", "IPv6 PXE Support"), ("Memory Channel A", "Memory Channel B"),
                     ("Memory DIMM A1 Slot", "Memory DIMM B1 Slot"), ("DDR5-6400 Profile", "DDR5-6000 Profile"),
                     # one word is another: a letter apart, or a few in a long name
                     ("CPU", "GPU"), ("CPU Configuration", "GPU Configuration"), ("CPU Power Management", "GPU Power Management"),
                     ("RX Equalization Preset", "TX Equalization Preset"), ("LAN Controller Support", "WLAN Controller Support"),
                     ("Enable Secure Boot Mode", "Disable Secure Boot Mode"), ("TPM Device Selection", "TCM Device Selection"),
                     ("Internal Graphics Device", "External Graphics Device"), ("Memory Read Timing", "Memory Load Timing"),
                     ("Symmetric Memory Mode", "Asymmetric Memory Mode"), ("Secure Boot", "Secure Boat"),
                     ("System Fan Control", "System Pan Control"), ("處理器風扇轉速控制", "處理器風扇溫度控制")):
            with self.subTest(a=a, b=b):
                self.assertFalse(bios_nav.same(a, b))
                self.assertFalse(bios_nav.same(b, a))
        for a, b in (("Boot Option #1", "Boot Option #l"), ("Onboard SATA Port 0", "Onboard SATA Port O"),
                     ("Secure Boot", "Secure 8oot"), ("Update,Recovery", "Update, Recovery"),
                     ("Virtualization Support", "Virtuallzation Support"), ("M.2 PCIe SSD-0", "M.2 PCle SSD-0"),
                     ("Virtualization Support", "Virtuolization Support"), ("System Management", "SystemManagement"),
                     ("Performance", "Perfomance"), ("Modern Standby", "Modem Standby"), ("Date/Time", "Date Time"), ("Pre-boot Behavior", "Pre boot Behavior"),
                     ("CPU Configuration", "CPU Configurat1on")):
            with self.subTest(a=a, b=b):
                self.assertTrue(bios_nav.same(a, b))

    def test_find(self):
        names = ["Boot Option #1", "Boot Option #2", "Boot Option #3"]
        self.assertEqual(bios_nav.find("boot option #2", names), [1])
        self.assertEqual(bios_nav.find("Boot Option #4", names), [])
        self.assertEqual(bios_nav.find("Boot Option #?", names), [])
        self.assertEqual(bios_nav.near("Boot Option #4", names), names)
        self.assertEqual(bios_nav.find("Secure Boot", ["Secure Boot", "Secure Boat"]), [0])       # equal wins
        self.assertEqual(bios_nav.find("Secure Boot", ["Secure Boat", "Secure Bost"]), [])
        self.assertEqual(bios_nav.near("Secure Boot", ["Secure Boat", "Secure Bost"]), ["Secure Boat", "Secure Bost"])
        self.assertEqual(bios_nav.find("Performance", ["Perfarmance", "Perfurmance"]), [0, 1])

    def test_an_option_that_cannot_be_told_apart_stops_before_any_key(self):
        fake = FakeSetup([("Main", [opt("Perfarmance", "Off", ["Off", "On"]), opt("Perfurmance", "Off", ["Off", "On"])])])
        with self.assertRaises(ToolError) as ctx:
            nav(fake).set("Performance", "On")
        err = ctx.exception.to_dict()
        self.assertEqual((err["code"], [c["label"] for c in err["candidates"]]),
                         ("AMBIGUOUS_TARGET", ["Perfarmance", "Perfurmance"]))
        self.assertEqual((fake.pressed, fake.changes), ([], 0))

    def test_the_same_option_under_another_heading_is_left_alone(self):
        for headings in (["GPU"], ["GPU", "NPU"]):
            rows = [o for h in headings for o in (opt(h, kind="section"), opt("Power Management", "Enabled", ["Enabled", "Disabled"]))]
            fake = FakeSetup([("Power", rows)])
            with self.assertRaises(ToolError) as ctx:
                nav(fake).set("CPU > Power Management", "Disabled")
            err = ctx.exception.to_dict()
            self.assertEqual((err["code"], err["candidates"]),
                             ("OPTION_NOT_FOUND", [f"{h} > Power Management" for h in headings]))
            self.assertEqual(fake.changes, 0)

    def test_a_missing_number_is_not_replaced_by_its_neighbour(self):
        fake = FakeSetup([("Main", [opt(f"Boot Option #{k}", "Off", ["Off", "On"]) for k in (1, 3)])])
        with self.assertRaises(ToolError) as ctx:
            nav(fake).set("Boot Option #2", "On")
        err = ctx.exception.to_dict()
        self.assertEqual((err["code"], err["candidates"]), ("OPTION_NOT_FOUND", ["Boot Option #1", "Boot Option #3"]))
        self.assertEqual(fake.changes, 0)

    def test_an_option_on_several_pages_of_the_map(self):
        pages = [{"name": n, "options": [{"label": "Status", "value": n}]} for n in ("Storage", "Network")]
        with self.assertRaises(ToolError) as ctx:
            find_page(pages, "Status")
        self.assertEqual([c["page"] for c in ctx.exception.to_dict()["candidates"]], ["Storage", "Network"])


class MouseSetup:
    """A graphical setup driven by the mouse: the first click on a menu entry only
    highlights it, a click without moving does nothing, long pages scroll with the
    arrow of the scroll bar, and any key flips the switch above the menu."""

    PAGES = [("Overview", ["BIOS Version", "Memory"]), ("Boot Configuration", [f"Boot item {k}" for k in range(30)]),
             ("Storage", ["SATA-0"]), ("Performance", ["Turbo"])]
    ROWS = 10

    def __init__(self, stuck=(), counts_up=False, bar="stays", lose=(), step=1):
        self.bar, self.lose, self.step = bar, list(lose), step
        self.shown = True
        self.page, self.hover, self.top, self.last = 0, None, 0, None
        self.stuck, self.counts_up = stuck, counts_up
        self.changes, self.keys, self.clicks = 0, [], []

    def press(self, keys, repeat=1):
        self.keys.append(keys)
        self.changes += 1

    def click(self, x, y, action="click"):
        if self.lose and self.lose[0] == self.page and x == 1867:
            raise ToolError("POINTER_NOT_FOUND", "x", 409)
        self.clicks.append((x, y, action))
        self.shown = self.bar != "hides" or x != 1867
        moved, self.last = self.last != (x, y), (x, y)
        if action == "move":
            return
        if x == 1867:
            self.top = min(self.top + self.step, max(0, len(self.PAGES[self.page][1]) - self.ROWS))
            return
        k = (y - 250) // 30
        if not moved:
            return
        if self.hover != k:
            self.hover = k
        elif k not in self.stuck:
            self.page, self.top = k, 0
            self.changes += self.counts_up

    def read(self):
        name, rows = self.PAGES[self.page]
        seen, more = rows[self.top:self.top + self.ROWS], self.top + self.ROWS < len(rows)
        thumb = 800 * self.ROWS // max(self.ROWS, len(rows))
        more = more or self.bar == "wrong"           # the bar seems to go on although nothing moves
        last = self.top + self.ROWS >= len(rows)
        gone = not self.shown or (self.bar == "gone at the end" and last and self.page == 1)
        out = {"kind": "bios", "pointer": True, "page": name, "focus": name, "changes": self.changes, "tabs": [],
                "menu": [{"name": n, "selected": k == (self.hover or 0), "at": [230, 250 + 30 * k]}
                         for k, (n, _r) in enumerate(self.PAGES)],
                "options": [{"label": r, "value": "1.4.2" if r == "BIOS Version" else None, "at": [420, 300],
                             "kind": "text" if r == "BIOS Version" else "section", "focused": False} for r in seen],
                "more": more, "scroll": {"down": None if self.last and self.last[0] == 1867 else [1867, 960],
                                         "top": 152 + self.top * thumb // self.ROWS, "height": thumb}}
        return dict(out, more=False, scroll=None) if gone else out


class DriftTests(unittest.TestCase):
    """The setup jumps back to the page before by itself after ``GPU`` was reached."""

    A, B = "CPU Configuration", "GPU Configuration"

    def fake(self, times=1, after=1):
        fake = FakeSetup([(self.A, [opt("Power Management", "Enabled", ["Enabled", "Disabled"]), opt("CPU Fan", "Auto", ["Auto"])]),
                          (self.B, [opt("Power Management", "Enabled", ["Enabled", "Disabled"]), opt("GPU Fan", "Auto", ["Auto"])])])
        left, seen = [times], []
        real = fake.read

        def read():
            if left[0] and seen[-after:] == [self.B] * after and fake.page == 1:
                left[0] -= 1
                fake.page = 0
            s = real()
            seen.append(s["page"])
            return s
        fake.read = read
        return fake

    def values(self, fake):
        return [p[1][0]["value"] for p in fake.pages]

    def test_no_value_is_changed_on_another_page(self):
        for after in (1, 2, 3, 4):
            fake = self.fake(after=after)
            n = nav(fake)
            n.goto(self.B)
            try:
                n.set("Power Management", "Disabled", self.B)
            except ToolError as exc:
                self.assertEqual(exc.code, "PAGE_CHANGED")
            self.assertEqual(self.values(fake)[0], "Enabled", after)

    def test_the_map_reads_the_page_again_or_stops(self):
        pages = nav(self.fake(), max_steps=500).build_map()["pages"]
        self.assertEqual([[o["label"] for o in p["options"]] for p in pages],
                         [["Power Management", "CPU Fan"], ["Power Management", "GPU Fan"]])
        with self.assertRaises(ToolError) as ctx:
            nav(self.fake(times=99), max_steps=500).build_map()
        self.assertEqual((ctx.exception.code, [p["name"] for p in ctx.exception.built["pages"]]), ("PAGE_CHANGED", [self.A]))

    def test_no_value_is_changed_when_the_title_cannot_be_read(self):
        fake = self.fake(times=0)
        real = fake.read
        n = BiosNav(lambda: dict(real(), page=None), fake.press)
        with self.assertRaises(ToolError) as ctx:
            n.set("Power Management", "Disabled", self.B)
        self.assertEqual((ctx.exception.code, fake.pressed), ("PAGE_CHANGED", []))
        with self.assertRaises(ToolError) as ctx:
            n.set("Power Management", "Disabled")
        self.assertEqual((ctx.exception.code, fake.pressed), ("PAGE_CHANGED", []))

    def leaves(self, names, at, how, focus=0, reads=99):
        """After ``at`` reads of the second page the first one is there, and for ``reads``
        reads ``how`` changes what is seen of it."""
        fake = FakeSetup([(n, [opt(f"{n} Fan", "Auto", ["Auto"]), opt("Power Management", "Enabled", ["Enabled", "Disabled"])])
                          for n in names])
        real, count = fake.read, [0]

        def read():
            count[0] += fake.page == 1 or count[0] >= at
            if count[0] == at:
                fake.page = 0
                fake.focus[0] = focus
            s = real()
            return dict(s, **how) if at <= count[0] < at + reads else s
        fake.read = read
        return fake

    def test_a_page_that_cannot_be_named_gets_no_key(self):
        """The title or the tab bar is gone while the setup is on another page."""
        for names, how in (((self.A, self.B), {"page": None}), ((self.A, self.B), {"page": None, "tabs": []}),
                           (("Processor", "Processors"), {"tabs": []}), (("Processor", "Processors"), {"page": None})):
            for at in (2, 3, 4, 5):
                for focus in (0, 1):
                    fake = self.leaves(names, at, how, focus)
                    n, sent = BiosNav(fake.read, fake.press, max_steps=500), []
                    n.goto(names[1])
                    try:
                        n.set("Power Management", "Disabled", names[1])
                    except ToolError as exc:
                        self.assertEqual(exc.code, "PAGE_CHANGED")
                        sent = fake.pressed[:]
                    self.assertEqual(fake.pages[0][1][1]["value"], "Enabled", (names, how, at, focus, sent))

    def test_the_map_never_holds_another_page(self):
        for names, how in (((self.A, self.B), {"page": None}), (("Processor", "Processors"), {"tabs": []})):
            for at in (2, 3, 4):
                for reads in (1, 2, 3, 99):
                    n = nav(self.leaves(names, at, how, reads=reads), max_steps=500)
                    try:
                        pages = n.build_map()["pages"]
                    except ToolError as exc:
                        pages = exc.built["pages"]
                    for p in pages:
                        self.assertEqual(p["options"][0]["label"], p["name"] + " Fan", (names, at, reads))

    def test_a_title_missed_for_a_moment_does_not_stop_the_work(self):
        fake = self.fake(times=0)
        real, count = fake.read, [0]

        def read():
            count[0] += 1
            return dict(real(), page=None) if count[0] % 3 == 0 else real()
        n = BiosNav(read, fake.press)
        n.goto(self.B)
        self.assertEqual(n.set("Power Management", "Disabled", self.B)["after"], "Disabled")

    def test_a_page_read_again_says_that_its_top_may_be_missing(self):
        long = [opt(f"Item {k}", "On", ["On"]) for k in range(12)]
        fake = FakeSetup([(self.A, [opt("CPU Fan", "Auto", ["Auto"])]), (self.B, long)], window=4)
        real, seen = fake.read, []

        def read():
            seen.append(fake.page)
            if seen.count(1) == 3 and fake.page == 1:
                fake.page = 0
            return real()
        fake.read = read
        page = nav(fake, max_steps=500).build_map()["pages"][1]
        self.assertTrue(len(page["options"]) == 12 or page["complete"] is False, page)


class MouseTests(unittest.TestCase):
    def nav(self, fake, **kw):
        return BiosNav(fake.read, fake.press, click=fake.click, **kw)

    def test_goto_clicks_until_the_title_changes_and_sends_no_key(self):
        fake = MouseSetup()
        self.assertEqual(self.nav(fake).goto("storage")["page"], "Storage")
        self.assertEqual(len(fake.clicks), 2)
        self.assertEqual(fake.keys, [])

    def test_a_click_that_opens_a_similar_page_is_not_enough(self):
        class Twins(MouseSetup):
            PAGES = [("CPU Configuration", ["First"]), ("GPU Configuration", ["Second"])]
        fake = Twins()
        self.assertEqual(self.nav(fake).goto("GPU Configuration")["page"], "GPU Configuration")
        self.assertGreater(len(fake.clicks), 0)
        stuck = Twins(stuck=(1,))
        with self.assertRaises(ToolError) as ctx:
            self.nav(stuck).goto("GPU Configuration")
        self.assertEqual(ctx.exception.code, "PAGE_DID_NOT_OPEN")

    def test_a_page_that_does_not_open_stops(self):
        fake = MouseSetup(stuck=(2,))
        with self.assertRaises(ToolError) as ctx:
            self.nav(fake).goto("Storage")
        self.assertEqual(ctx.exception.code, "PAGE_DID_NOT_OPEN")
        self.assertEqual(fake.keys, [])

    def test_a_setting_that_changes_on_the_way_stops_it(self):
        with self.assertRaises(ToolError) as ctx:
            self.nav(MouseSetup(counts_up=True)).goto("Storage")
        self.assertEqual(ctx.exception.code, "SETTING_CHANGED")

    def test_long_page_is_scrolled_with_the_arrow(self):
        fake = MouseSetup()
        n = self.nav(fake)
        n.goto("Boot Configuration")
        out = n.read_page()
        self.assertEqual((len(out["options"]), out["complete"]), (30, True))
        self.assertEqual(fake.keys, [])

    def test_the_end_is_noticed_however_the_bar_looks(self):
        for bar, complete in (("stays", True), ("hides", True), ("wrong", True), ("gone at the end", False)):
            with self.subTest(bar=bar):
                fake = MouseSetup(bar=bar)
                n = self.nav(fake, max_steps=500)
                n.goto("Boot Configuration")
                out = n.read_page()
                self.assertEqual((len(out["options"]), out["complete"]), (30, complete))
                # 20 to the end, 2 too many in that batch, one more batch of 8
                # that moves nothing, and one last try.
                self.assertLessEqual(sum(c[0] == 1867 for c in fake.clicks), 31)

    def test_the_same_name_under_every_port(self):
        rows = []
        for k in range(9):
            rows += [(f"SATA Port {k}", None), ("Status", "Enabled" if k % 3 else "Disabled"), ("Model", "SSD")]

        class Ports(MouseSetup):
            PAGES = [("Overview", ["BIOS Version"]), ("Storage", rows)]

            def read(self):
                out = super().read()
                if self.page == 1:
                    out["options"] = [{"label": n, "value": v, "at": [420, 300], "focused": False,
                                       "kind": "text" if v else "section"}
                                      for n, v in rows[self.top:self.top + self.ROWS]]
                return out
        for step in (1, 3):
            with self.subTest(step=step):
                n = self.nav(Ports(step=step), max_steps=500)
                n.goto("Storage")
                out = n.read_page()
                self.assertEqual([(o["label"], o["value"]) for o in out["options"]], rows)
                self.assertTrue(out["complete"])
                self.assertEqual([o["group"] for o in out["options"] if o["label"] == "Status"],
                                 [f"SATA Port {k}" for k in range(9)])

    def test_a_lost_pointer_ends_the_page_not_the_map(self):
        fake = MouseSetup(lose=[1])
        m = self.nav(fake, max_steps=500).build_map()
        self.assertEqual(len(m["pages"]), 4)
        self.assertEqual([p["complete"] for p in m["pages"]], [True, False, True, True])

    def test_an_error_carries_the_pages_read_so_far(self):
        fake = MouseSetup(stuck=(2,))
        calls = []

        def cancelled():
            calls.append(1)
            return fake.page == 3
        with self.assertRaises(ToolError) as ctx:
            self.nav(fake, max_steps=500, cancelled=cancelled).build_map()
        self.assertEqual(ctx.exception.code, "CANCELLED")
        self.assertEqual([p["name"] for p in ctx.exception.built["pages"]], ["Overview", "Boot Configuration"])

    def test_the_log_counts_repeats(self):
        n = self.nav(MouseSetup())
        n.log = ["a", "b", "b", "b", "a"]
        self.assertEqual(n.pressed(), ["a", "b×3", "a"])

    def test_map_keeps_the_other_pages_when_one_does_not_open(self):
        fake = MouseSetup(stuck=(2,))
        m = self.nav(fake, max_steps=500).build_map()
        self.assertEqual([p["name"] for p in m["pages"]], ["Overview", "Boot Configuration", "Performance"])
        self.assertEqual(m["failed"], ["Storage"])
        self.assertEqual(bios_nav.map_version(m["pages"]), "1.4.2")
        self.assertEqual((fake.keys, fake.changes, fake.page), ([], 0, 0))

    def test_set_never_presses_a_key(self):
        fake = MouseSetup()
        with self.assertRaises(ToolError) as ctx:
            self.nav(fake).set("BIOS Version", "2")
        self.assertEqual(ctx.exception.code, "USE_MOUSE")
        self.assertIn("[420, 300]", ctx.exception.message)
        self.assertEqual((fake.keys, fake.clicks), ([], []))


if __name__ == "__main__":
    unittest.main()
