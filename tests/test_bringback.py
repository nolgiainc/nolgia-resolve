# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Choosing NOLGIA again brings its window back (NOL-2866): minimized,
hidden, off screen or behind Resolve, against the stand-in UIManager and a
stand-in for Windows' screens."""

import unittest

import fake_ui

from nolgia_resolve import bringback

SCREEN = (0, 0, 1920, 1040)  # a 1920x1080 screen's work area, above the taskbar
RIGHT = (1920, 0, 4480, 1400)  # a second screen to its right
WIN = (120, 60, 560, 920)


class OntoScreen(unittest.TestCase):
    def test_a_window_on_a_screen_stays(self):
        self.assertIsNone(bringback.onto_screen(WIN, [SCREEN]))

    def test_a_window_across_two_screens_stays(self):
        self.assertIsNone(bringback.onto_screen((1700, 100, 2140, 960), [SCREEN, RIGHT]))

    def test_a_window_off_every_screen_comes_to_the_nearest(self):
        self.assertEqual(bringback.onto_screen((-5000, -3000, -4560, -2140), [SCREEN, RIGHT]), (0, 0, 440, 860))
        self.assertEqual(bringback.onto_screen((9000, 200, 9440, 1060), [SCREEN, RIGHT]), (4040, 200, 4480, 1060))

    def test_a_window_mostly_off_comes_back_whole(self):
        self.assertEqual(bringback.onto_screen((1700, 900, 2140, 1760), [SCREEN]), (1480, 180, 1920, 1040))

    def test_a_title_bar_above_the_screen_comes_down_even_when_most_shows(self):
        self.assertIsNone(bringback.onto_screen((120, -20, 560, 840), [SCREEN]), "12 px of title bar can be grabbed")
        self.assertEqual(bringback.onto_screen((120, -40, 560, 820), [SCREEN]), (120, 0, 560, 860))

    def test_a_window_bigger_than_the_screen_is_made_to_fit(self):
        self.assertEqual(bringback.onto_screen((-50, -50, 2050, 1250), [SCREEN]), (0, 0, 1920, 1040))

    def test_a_window_off_every_screen_goes_to_resolve_s_screen(self):
        self.assertEqual(bringback.onto_screen((-5000, -3000, -4560, -2140), [SCREEN, RIGHT], home=RIGHT),
                         (1920, 0, 2360, 860))

    def test_a_window_partly_on_a_screen_stays_on_that_screen(self):
        self.assertEqual(bringback.onto_screen((1700, 900, 2140, 1760), [SCREEN], home=RIGHT), (1480, 180, 1920, 1040))

    def test_a_window_with_no_size_is_left_alone(self):
        self.assertIsNone(bringback.onto_screen((10, 10, 10, 10), [SCREEN]))


class BringBack(unittest.TestCase):
    def setUp(self):
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.win = self.disp.AddWindow({"ID": "w", "WindowTitle": "NOLGIA", "Geometry": [120, 60, 440, 860]},
                                       self.ui.VGroup([self.ui.Label({"ID": "L"})]))
        self.win.Show()
        self.desk = fake_ui.Desktop([SCREEN, RIGHT], {"NOLGIA": WIN})

    def test_a_normal_window_comes_to_the_front_and_stays_where_it_is(self):
        self.assertEqual(bringback.bring_back(self.win, "NOLGIA", desktop=self.desk), [])
        self.assertTrue(self.win.shown)
        self.assertEqual(self.desk.windows["NOLGIA"]["rect"], WIN)
        self.assertEqual(self.desk.calls, [("top", "NOLGIA"), ("front", "NOLGIA")])
        self.assertGreaterEqual(self.win.raised, 1)
        self.assertGreaterEqual(self.win.activated, 1)

    def test_a_minimized_window_is_shown_normal_through_uimanager(self):
        self.win.minimized = True
        done = bringback.bring_back(self.win, "NOLGIA", desktop=None)  # macOS: no desktop calls
        self.assertEqual(done, ["was minimized"])
        self.assertFalse(self.win.minimized)
        self.assertTrue(self.win.shown)
        self.assertGreaterEqual(self.win.raised, 1)

    def test_a_minimized_window_is_restored_on_windows_too(self):
        self.win.minimized = True
        self.desk.windows["NOLGIA"]["minimized"] = True
        done = bringback.bring_back(self.win, "NOLGIA", desktop=self.desk)
        self.assertEqual(done, ["was minimized"])
        self.assertFalse(self.win.minimized)
        self.assertFalse(self.desk.windows["NOLGIA"]["minimized"])
        self.assertEqual(self.desk.windows["NOLGIA"]["rect"], WIN, "a restored window keeps its place")
        self.assertEqual(self.desk.front, "NOLGIA")

    def test_when_uimanager_cannot_say_windows_can(self):
        def cannot():
            raise TypeError("'NoneType' object is not callable")

        self.win.IsMinimized = cannot
        self.desk.windows["NOLGIA"]["minimized"] = True
        self.assertEqual(bringback.bring_back(self.win, "NOLGIA", desktop=self.desk), ["was minimized"])
        self.assertIn(("restore", "NOLGIA"), self.desk.calls)

    def test_a_hidden_window_is_shown(self):
        self.win.Hide()
        self.desk.windows["NOLGIA"]["visible"] = False
        self.assertEqual(bringback.bring_back(self.win, "NOLGIA", desktop=self.desk), ["was hidden"])
        self.assertTrue(self.win.shown)

    def test_a_window_off_every_screen_comes_to_resolve_s_screen(self):
        self.desk.windows["NOLGIA"]["rect"] = (-6000, -4000, -5560, -3140)
        self.desk.resolve = (1920, 0, 4480, 1400)
        self.assertEqual(bringback.bring_back(self.win, "NOLGIA", desktop=self.desk), ["moved onto a screen"])
        self.assertEqual(self.desk.windows["NOLGIA"]["rect"], (1920, 0, 2360, 860))

    def test_a_window_off_every_screen_with_resolve_unknown_comes_to_the_nearest(self):
        self.desk.windows["NOLGIA"]["rect"] = (-6000, -4000, -5560, -3140)
        bringback.bring_back(self.win, "NOLGIA", desktop=self.desk)
        self.assertEqual(self.desk.windows["NOLGIA"]["rect"], (0, 0, 440, 860))

    def test_without_focus_it_never_takes_the_keyboard(self):
        self.win.minimized = True
        bringback.bring_back(self.win, "NOLGIA", focus=False, desktop=self.desk)
        self.assertFalse(self.win.minimized)
        self.assertIsNone(self.desk.front)
        self.assertEqual(self.desk.top, "NOLGIA", "it still comes above the other windows")
        self.assertEqual(self.win.activated, 0)

    def test_where_the_screens_cannot_be_read_it_still_shows_and_raises(self):
        self.win.Hide()
        self.assertEqual(bringback.bring_back(self.win, "NOLGIA", desktop=None), [])
        self.assertTrue(self.win.shown)
        self.assertGreaterEqual(self.win.raised, 1)

    def test_a_desktop_that_fails_never_stops_the_window_showing(self):
        class Broken(fake_ui.Desktop):
            def rect(self, handle):
                raise OSError("no")

            def is_visible(self, handle):
                raise OSError("no")

        self.win.Hide()
        bringback.bring_back(self.win, "NOLGIA", desktop=Broken([SCREEN], {"NOLGIA": WIN}))
        self.assertTrue(self.win.shown)

    def test_a_window_not_found_on_the_desktop_still_shows(self):
        self.win.Hide()
        bringback.bring_back(self.win, "NOLGIA", desktop=fake_ui.Desktop([SCREEN], {}))
        self.assertTrue(self.win.shown)


if __name__ == "__main__":
    unittest.main()
