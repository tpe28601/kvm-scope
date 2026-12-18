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

    def test_same(self):
        self.assertTrue(bios_nav.same("[Enabled]", "enabled"))
        self.assertTrue(bios_nav.same("Hyper-Threadlng", "Hyper-Threading"))
        self.assertFalse(bios_nav.same("Enabled", "Disabled"))
        self.assertFalse(bios_nav.same("", "x"))


if __name__ == "__main__":
    unittest.main()
