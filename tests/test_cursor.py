"""click_at against a simulated BIOS pointer: relative moves only, no way to
ask where it is, a unit that need not be one pixel; it must be found by
comparing frames and corrected before the click."""

import types
import unittest

from kvm_scope.core import cursor
from kvm_scope.core.errors import ToolError
from kvm_scope.core.service import Service

W, H = 640, 400
ICON = (12, 20)


class FakePointer:
    def __init__(self, scale=(1.0, 1.0), start=(300, 200), hidden=False, clock=False, power=1.0):
        self.pos = list(start)
        self.scale, self.hidden, self.clock, self.power = scale, hidden, clock, power
        self.ticks = 0
        self.clicks = []

    def mouse(self, sut_id, dx=None, dy=None, button=None, action=None, rel=False, **_kw):
        if dx is not None or dy is not None:
            for k, d in ((0, dx or 0), (1, dy or 0)):
                move = abs(d) ** self.power * (1 if d >= 0 else -1) * self.scale[k]
                self.pos[k] = max(0, min((W, H)[k] - 1, round(self.pos[k] + move)))
        if action in ("click", "double"):
            self.clicks.append((tuple(self.pos), action, rel))
        return {}

    def frame(self):
        sw, sh = W // cursor.SCALE, H // cursor.SCALE
        px = bytearray((x * 7 + y * 3) % 60 + 40 for y in range(sh) for x in range(sw))
        if self.clock:                       # something else that changes every frame
            self.ticks += 1
            for y in range(2, 8):
                for x in range(sw - 20, sw - 20 + (self.ticks % 2) * 10 + 4):
                    px[y * sw + x] = 250
        if not self.hidden:
            x0, y0 = self.pos[0] // cursor.SCALE, self.pos[1] // cursor.SCALE
            for y in range(y0, min(sh, y0 + ICON[1] // cursor.SCALE)):
                for x in range(x0, min(sw, x0 + ICON[0] // cursor.SCALE)):
                    px[y * sw + x] = 255
        return (W, H, sw, sh, bytes(px))


def service(fake):
    svc = Service.__new__(Service)
    events = []
    svc.kvm = types.SimpleNamespace(mouse=fake.mouse)
    svc._pointer_frame = fake.frame
    svc._pointer = {}
    svc.storage = types.SimpleNamespace(append_event=lambda *a: events.append(a))
    svc.events = events
    return svc


def click(svc, x, y, **kw):
    return Service._click_at(svc, "sut-a", x, y, kw.get("button", "left"), kw.get("action", "click"),
                             kw.get("tolerance", 4))


class LocateTests(unittest.TestCase):
    def test_two_groups_new_one_is_along_the_move(self):
        tip, icon = cursor.locate([[100, 100, 112, 120, 30], [10, 10, 22, 30, 30]], (90, 90))
        self.assertEqual((tip, icon), ((100, 100), (12, 20)))
        tip, _ = cursor.locate([[100, 100, 112, 120, 30], [10, 10, 22, 30, 30]], (-90, -90))
        self.assertEqual(tip, (10, 10))

    def test_overlapping_short_move_uses_the_icon_size(self):
        tip, _ = cursor.locate([[100, 100, 116, 120, 40]], (4, 0), before=(100, 100), icon=(12, 20))
        self.assertEqual(tip, (104, 100))
        tip, _ = cursor.locate([[100, 100, 116, 120, 40]], (-4, 0), before=(104, 100), icon=(12, 20))
        self.assertEqual(tip, (100, 100))

    def test_no_change_and_a_redraw_are_refused(self):
        with self.assertRaises(LookupError):
            cursor.locate([], (10, 10))
        with self.assertRaises(LookupError):
            cursor.locate([[0, 0, 600, 300, 5000]], (10, 10))

    def test_a_scroll_bar_that_comes_back_with_the_move(self):
        bar, old, new = [1858, 452, 1878, 944, 900], [1867, 960, 1879, 980, 40], [230, 650, 242, 670, 40]
        tip, _ = cursor.locate([bar, old, new], (-1637, -310), before=(1867, 960), icon=(12, 20))
        self.assertEqual(tip, (230, 650))

    def test_a_hidden_pointer_that_shows_up_when_moved(self):
        self.assertEqual(cursor.locate([[100, 100, 112, 120, 40]], (100, 100)), ((100, 100), (12, 20)))
        with self.assertRaises(LookupError):            # only the old one went away
            cursor.locate([[0, 0, 12, 20, 40]], (100, 100))

    def test_blobs(self):
        old = bytes(16)
        new = bytearray(16)
        new[5] = new[6] = new[9] = 200
        self.assertEqual(cursor.blobs(old, bytes(new), 4, 4), [[2, 2, 6, 6, 3]])


class ClickAtTests(unittest.TestCase):
    def test_first_click_finds_the_pointer_then_lands(self):
        fake = FakePointer()
        svc = service(fake)
        out = click(svc, 400, 250)
        self.assertTrue(out["homed"])
        self.assertEqual(len(fake.clicks), 1)
        (cx, cy), action, rel = fake.clicks[0]
        self.assertLessEqual(abs(cx - 400), 4)
        self.assertLessEqual(abs(cy - 250), 4)
        self.assertTrue(rel)                    # BIOS takes relative buttons only

    def test_a_pointer_that_is_not_one_to_one_is_learned(self):
        fake = FakePointer(scale=(1.5, 2.0))
        svc = service(fake)
        out = click(svc, 500, 300)
        self.assertLessEqual(abs(fake.clicks[0][0][0] - 500), 4)
        self.assertLessEqual(abs(fake.clicks[0][0][1] - 300), 4)
        self.assertAlmostEqual(out["scale"][0], 1.5, delta=0.1)
        self.assertEqual(len(out["moves"]), 1)                  # home measured it: no correction
        out = click(svc, 120, 80)                               # second click: no homing
        self.assertFalse(out["homed"])
        self.assertLessEqual(abs(fake.clicks[1][0][0] - 120), 4)

    def test_acceleration_is_corrected(self):
        fake = FakePointer(power=1.08)          # longer moves go further than asked
        out = click(service(fake), 600, 380)
        self.assertGreater(len(out["moves"]), 1)
        self.assertLessEqual(abs(fake.clicks[0][0][0] - 600), 4)

    def test_moved_by_someone_else_is_found_again(self):
        fake = FakePointer()
        svc = service(fake)
        click(svc, 200, 200)
        fake.pos = [50, 300]                    # a person moved it on the page
        click(svc, 260, 120)
        self.assertLessEqual(abs(fake.clicks[1][0][0] - 260), 4)
        self.assertLessEqual(abs(fake.clicks[1][0][1] - 120), 4)

    def test_a_clock_on_screen_does_not_confuse_it(self):
        fake = FakePointer(clock=True)
        click(service(fake), 320, 260)
        self.assertLessEqual(abs(fake.clicks[0][0][0] - 320), 4)

    def test_no_pointer_no_click(self):
        fake = FakePointer(hidden=True)
        with self.assertRaises(ToolError) as ctx:
            click(service(fake), 100, 100)
        self.assertEqual(ctx.exception.code, "POINTER_NOT_FOUND")
        self.assertEqual(fake.clicks, [])

    def test_move_only_and_out_of_screen(self):
        fake = FakePointer()
        svc = service(fake)
        out = click(svc, 100, 120, action="move")
        self.assertEqual((fake.clicks, out["action"]), ([], "move"))
        with self.assertRaises(ToolError) as ctx:
            click(svc, 900, 10)
        self.assertEqual(ctx.exception.code, "INVALID_REQUEST")


if __name__ == "__main__":
    unittest.main()
