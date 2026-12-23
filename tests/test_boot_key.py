"""Pressing a boot key through a restart, on a simulated machine with a simulated clock."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvm_scope.core import boot_key  # noqa: E402
from kvm_scope.core.boot_key import BootKey, judge  # noqa: E402
from kvm_scope.core.errors import ToolError  # noqa: E402


def page(*rows):
    return [{"text": t, "x": 40, "y": 30 + 40 * k, "w": 300, "h": 24} for k, t in enumerate(rows)]


SETUP = page("System Setup", "Overview", "Boot Configuration", "Storage", "Security", "Exit", "0 changes were made")
MENU = page("One-Time Boot Settings", "Pre-Boot Tasks", "UEFI Boot Devices", "Windows Boot Manager",
            "ONBOARD NIC (IPV4)", "BIOS SETUP", "DIAGNOSTICS", "password during boot.")
LOGO = page("F2 BIOS Setup", "F12 Boot Menu")
DESKTOP = page("Recycle Bin", "Type here to search")
TAKEN = page("Preparing one-time boot menu...")
SPINNER = page("Restarting")


class JudgeTests(unittest.TestCase):
    def test_screens(self):
        for lines, what in ((SETUP, "setup"), (MENU, "boot_menu"), (LOGO, "post"), (DESKTOP, "booted"),
                            (TAKEN, "accepted"), (SPINNER, "leaving"), (page("正在重新啟動"), "leaving"),
                            (page("Entering BIOS Setup"), "accepted"), (page("No Signal"), "no_signal"),
                            (page("无信号"), "no_signal"), (page("ACME"), "other"), ([], "other"),
                            (page("Please select boot device:", "UEFI: USB Disk", "Windows Boot Manager"), "boot_menu")):
            self.assertEqual(judge(lines), what, lines)

    def test_an_offer_on_the_logo_screen_is_not_the_menu(self):
        rows = ["ACME BIOS", "CPU", "Memory", "USB devices: 2", "NVMe: disk", "SATA: disk",
                "Press F12 for Boot Menu", "Press DEL to enter BIOS Setup"]
        self.assertEqual(judge(page(*rows)), "post")

    def test_only_one_key_a_firmware_listens_for(self):
        self.assertEqual([boot_key.check_key(k) for k in ("f12", "F2", "Del", "Esc")], ["F12", "F2", "Delete", "Escape"])
        for bad in ("Enter", "Ctrl+F2", "a", "Win"):
            with self.assertRaises(ToolError):
                boot_key.check_key(bad)


class Machine:
    """Shows ``plan`` = [(seconds, picture, lines)]; a key in ``window`` leads to
    ``target`` after ``delay`` seconds instead of the rest of the plan."""

    def __init__(self, plan, window=None, target=None, delay=1.0, read_sec=1.0):
        self.plan, self.window, self.target, self.delay, self.read_sec = plan, window, target, delay, read_sec
        self.now, self.keys, self.taken, self.no_module = 0.0, [], None, ()

    def clock(self):
        return self.now

    def scene(self):
        if self.taken is not None and self.now >= self.taken + self.delay:
            return self.target
        left = self.now
        for seconds, picture, lines in self.plan:
            if left < seconds:
                return picture, lines
            left -= seconds
        return self.plan[-1][1:]

    def frame(self, after, timeout):
        self.now += 1 / 30
        if self.scene()[0] is None:
            self.now += timeout
            return None
        return after + 1, self.scene()

    def press(self):
        self.now += 0.06
        if any(a <= self.now < b for a, b in self.no_module):
            return False
        self.keys.append(self.now)
        if self.window and self.taken is None and self.window[0] <= self.now < self.window[1]:
            self.taken = self.now
        return True

    def run(self, seconds=120, cancelled=None):
        machine = self

        class Slow(BootKey):            # the read takes simulated time, not a thread
            def _start_read(self, jpeg, number, grey):
                ready = machine.now + machine.read_sec

                class Done:
                    @staticmethod
                    def is_set():
                        return machine.now >= ready
                self._job = {"page": number, "grey": grey, "armed": self.armed, "done": Done,
                             "lines": self._read(jpeg), "error": None}
        self.loop = Slow(self.frame, lambda scene: scene[1], self.press,
                         shrink=lambda scene: (480, 270, 96, 54, bytes([scene[0]]) * (96 * 54)), clock=self.clock)
        return self.loop.run(cancelled or (lambda: False), seconds)


def restart(*after, logo=3):
    """Desktop 5 s, "Restarting" 4 s, black 6 s, the logo, then the rest."""
    return [(5, 120, DESKTOP), (4, 60, SPINNER), (6, 0, []), (logo, 200, LOGO), *after]


BOOTED = ((3, 0, []), (999, 120, DESKTOP))


class RunTests(unittest.TestCase):
    def test_f12_reaches_the_menu_and_then_stays_silent(self):
        m = Machine(restart(*BOOTED), window=(15.2, 17), target=(240, MENU))
        out = m.run()
        self.assertEqual((out["found"], out["screen"], out["still_there"]), (True, "boot_menu", True), out)
        self.assertTrue(all(t >= 9 for t in m.keys), "nothing before the black screen")
        shown = m.taken + m.delay
        self.assertLessEqual(len([t for t in m.keys if t >= shown]), 1, "presses on the menu while it is read")
        self.assertGreaterEqual(m.now - m.keys[-1], boot_key.SETTLE_SEC)

    def test_it_never_presses_into_the_running_system(self):
        m = Machine([(999, 120, DESKTOP)])
        out = m.run(60)
        self.assertEqual((out["reason"], out["presses"], out["restart_seen"], m.keys), ("timeout", 0, False, []))

    def test_hints_of_a_running_system_get_no_key(self):
        logo = [(.5, 160, LOGO), (999, 120, DESKTOP)]
        for plan in ([(999, 120, page("Recycle Bin", "Press F2 to rename"))],
                     [(5, 100, page("Notes")), (999, 120, page("Press F2 to rename", "Press F5 to enter the show"))],
                     [(5, 100, page("Notes")), (999, 120, page("F2 BIOS Setup", "F12 Boot Menu"))], logo):
            self.assertEqual(Machine(plan).run(12)["presses"], 0, plan)

    def test_a_dark_moment_is_not_a_restart(self):
        for plan in ([(1, 0, []), (999, 120, DESKTOP)],                     # black at first, then the desktop
                     [(5, 120, DESKTOP), (1, 0, []), (999, 90, page("Sign in"))],
                     [(5, 120, page("Notes")), (1.5, 0, []), (999, 120, page("Notes"))]):
            m = Machine(plan)
            self.assertEqual((m.run(40)["presses"], m.keys), (0, []), plan)

    def test_a_display_that_was_only_off_comes_back(self):
        m = Machine([(5, 120, page("Notes")), (8, 0, []), (999, 120, page("Notes"))])
        m.run(60)
        self.assertEqual([t for t in m.keys if t > 13.1], [])

    def test_a_short_black_after_restarting_or_setup_is_a_restart(self):
        for plan in ([(5, 120, DESKTOP), (4, 60, SPINNER)], [(9, 90, SETUP)]):
            m = Machine(plan + [(1, 0, []), (3, 200, LOGO), *BOOTED], window=(10, 13), target=(240, MENU))
            self.assertTrue(m.run()["found"], plan)

    def test_a_fast_restart_nobody_announced(self):
        for black in (0.3, 1, 1.9, 2.5):
            for rest in (BOOTED, ((1, 0, []), (999, 120, DESKTOP)), ((999, 120, DESKTOP),)):
                plan = [(4, 120, DESKTOP), (black, 0, []), (4, 195, LOGO), *rest]
                m = Machine(plan, window=(4 + black, 7 + black), target=(230, SETUP), read_sec=.4)
                self.assertTrue(m.run(30)["found"], (black, m.keys))
                m = Machine(plan, read_sec=.4)                  # the key was not taken: none into the desktop
                m.run(40)
                self.assertGreater(len(m.keys), 3)
                up = sum(p[0] for p in plan[:-1])
                self.assertEqual([t for t in m.keys if t > up + .1], [], black)

    def test_a_logo_before_the_one_that_names_the_keys(self):
        m = Machine([(4, 120, DESKTOP), (1, 0, []), (2, 60, page("ACME")), (4, 195, LOGO), *BOOTED],
                    window=(7, 11), target=(230, SETUP), read_sec=.4)
        self.assertTrue(m.run(30)["found"])

    def test_a_page_about_boot_keys_as_the_first_picture(self):
        hint = page("Press F2 to enter BIOS Setup", "Press F12 for the boot menu")
        for plan in ([(999, 120, hint)], [(5, 120, hint), (999, 90, page("Press F2 to enter BIOS Setup"))],
                     [(5, 120, hint), (1, 0, []), (999, 120, hint)],
                     [(5, 120, DESKTOP), (1, 0, []), (5, 100, page("Notes", "This PC")), (999, 120, hint)]):
            self.assertEqual(Machine(plan).run(30)["presses"], 0, plan)
        m = Machine([(5, 120, hint), (4, 60, SPINNER), (1, 0, []), (4, 200, LOGO), *BOOTED],
                    window=(10, 14), target=(230, SETUP), read_sec=.4)
        self.assertTrue(m.run(30)["found"], "the restart still counts")

    HELP = (page("BIOS Help", "How to enter Setup", "Press F2 to enter BIOS Setup", "Press F12 for the boot menu"),
            page("Press F2 to enter BIOS Setup", "Press F12 for the boot menu"), page("Press F2 to enter BIOS Setup"),
            page("Support", "F2 BIOS Setup", "F12 Boot Menu"), page("按 F2 進入 BIOS Setup"),
            page("Notes", "File", "Edit", "F2 BIOS Setup", "F12 Boot Menu"))

    def test_a_page_about_boot_keys_after_a_short_black_or_gap(self):
        for text in self.HELP:
            for between in ([(1, 0, [])], [(1.9, 0, [])], [(1.25, None, [])], [(3, None, [])],
                            [(1, 0, []), (5, 195, page("Notes"))], [(3, None, []), (5, 195, page("Notes"))]):
                for level in (90, 195):
                    m = Machine([(4, 120, DESKTOP), *between, (999, level, text)], read_sec=.4)
                    self.assertEqual((m.run(30)["presses"], m.keys), (0, []), (text, between))

    def test_a_logo_that_is_gone_before_it_was_read(self):
        for rest in (page("Notes"), page("Sign in"), page("Notes", "F2 to rename"), []):
            for shown in (0.1, 0.2, 0.5, 1.5):
                m = Machine([(4, 120, DESKTOP), (1, 0, []), (shown, 185, LOGO), (999, 65, rest)], read_sec=.4)
                m.run(30)
                self.assertEqual([t for t in m.keys if t > 5 + shown + .1], [], (rest, shown))

    def test_a_second_black_after_a_guess_is_not_a_restart_yet(self):
        m = Machine([(4, 120, DESKTOP), (1, 0, []), (2, 185, LOGO), (1, 0, []), (999, 65, page("Notes"))], read_sec=.4)
        m.run(30)
        self.assertEqual([t for t in m.keys if t > 7.1], [])

    def test_the_menu_after_a_guess_is_still_noticed(self):
        m = Machine([(4, 120, DESKTOP), (1, 0, []), (4, 195, LOGO), *BOOTED], window=(5, 9), target=(240, MENU), read_sec=.4)
        self.assertEqual(m.run(30)["screen"], "boot_menu")

    def test_an_unclear_screen_stops_the_keys(self):
        odd = page("Boot Manager", "OS Boot Manager", "Boot From EFI File", "BIOS Setup", "System Diagnostics", "System Setup")
        self.assertEqual(judge(odd), "unclear")
        self.assertEqual(judge(page("Please select boot devlce:", "Windows Boot Manager", "NVMe", "USB", "Diagnostics", "BIOS Setup")), "unclear")
        m = Machine(restart(*BOOTED), window=(15.2, 17), target=(240, odd))
        out = m.run()
        self.assertEqual((out["found"], out["reason"], out["screen"]), (False, "unclear", "unclear"))
        self.assertLessEqual(len([t for t in m.keys if t > m.taken + m.delay]), 1)

    def test_a_capture_that_stopped_for_a_moment(self):
        for gap in (1.25, 3):
            m = Machine([(4, 120, DESKTOP), (gap, None, []), (999, 190, page("Notes"))])
            self.assertEqual(m.run(30)["presses"], 0, gap)

    def test_the_display_comes_back_with_another_picture(self):
        m = Machine([(5, 120, DESKTOP), (4, 0, []), (999, 90, DESKTOP)])
        m.run(30)
        self.assertEqual([t for t in m.keys if t > 9.1], [])

    def test_a_busy_screen_gets_no_key(self):
        m = Machine([(5, 0, []), (999, 120, page(*[f"File {k}" for k in range(20)]))])
        m.run(40)
        self.assertLessEqual(len([t for t in m.keys if t > 5]), 3)

    def test_a_page_about_boot_keys_is_not_a_restart(self):
        m = Machine([(5, 120, DESKTOP), (999, 90, page(*["Press F12 for the boot menu"] * 14))])
        self.assertEqual((m.run(40)["presses"], m.keys), (0, []))

    def test_setup_that_was_open_before_the_restart_does_not_count(self):
        m = Machine([(6, 90, SETUP), (4, 0, []), (3, 200, LOGO), *BOOTED], window=(10, 13), target=(90, SETUP))
        self.assertEqual(m.run()["screen"], "setup")
        self.assertGreater(m.now, 10)

    def test_black_between_desktop_and_restarting(self):
        m = Machine([(5, 120, DESKTOP), (1, 0, []), (6, 60, SPINNER), (5, 0, []), (3, 200, LOGO), *BOOTED],
                    window=(17, 20), target=(90, SETUP))
        self.assertTrue(m.run()["found"])
        self.assertLessEqual(len([t for t in m.keys if 6 <= t < 12]), 5)

    def test_missed_window_ends_when_the_system_is_up(self):
        m = Machine(restart(*BOOTED))
        out = m.run()
        self.assertEqual((out["found"], out["reason"]), (False, "booted"))
        self.assertLess(m.now, 30)

    def test_after_the_firmware_took_the_key_no_more_are_sent(self):
        m = Machine([(5, 120, DESKTOP), (4, 0, []), (2, 200, LOGO), (4, 200, LOGO), *BOOTED],
                    window=(9, 12), target=(150, TAKEN), delay=0.2)
        m.run(40)
        self.assertLessEqual(len([t for t in m.keys if t > m.taken + 0.2 and t < m.taken + 20]), 4)

    def test_a_long_black_screen_leaves_presses_for_the_logo(self):
        m = Machine([(5, 120, DESKTOP), (70, 0, []), (3, 200, LOGO), *BOOTED], window=(75.1, 77), target=(90, SETUP))
        self.assertTrue(m.run()["found"])
        self.assertLessEqual(m.loop.presses["dark"], boot_key.DARK_MAX)

    def test_no_frames_during_the_restart(self):
        m = Machine([(5, 120, DESKTOP), (8, None, []), (3, 200, LOGO), *BOOTED], window=(13, 16), target=(90, SETUP))
        self.assertTrue(m.run()["found"])

    def test_the_module_is_away_for_a_while(self):
        m = Machine(restart(*BOOTED), window=(15, 18), target=(240, MENU))
        m.no_module = ((9, 14.5),)
        out = m.run()
        self.assertTrue(out["found"])
        self.assertGreater(out["keys_not_sent"], 0)

    def test_limits_and_cancel(self):
        m = Machine([(5, 0, []), (999, 200, page("ACME"))])
        out = m.run(90)
        self.assertEqual(out["reason"], "timeout")
        self.assertLessEqual(m.loop.presses["lit"], boot_key.LIT_MAX)
        m = Machine(restart(*BOOTED))
        self.assertEqual(m.run(cancelled=lambda: m.now > 12)["reason"], "cancelled")
        self.assertLessEqual(max(m.keys), 12.1)


if __name__ == "__main__":
    unittest.main()
