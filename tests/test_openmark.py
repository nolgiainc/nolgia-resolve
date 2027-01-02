# SPDX-License-Identifier: GPL-3.0-or-later
"""The mark of a working NOLGIA window (NOL-3305): which window choosing
NOLGIA again brings back, and when it opens a new one."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import support
import fake_ui

import nolgia_resolve
from nolgia_resolve import openmark
from nolgia_resolve import panel as panel_module

HOLD = """
import sys, time
sys.path.insert(0, %r)
from nolgia_resolve import openmark
mark = openmark.OpenMark(sys.argv[1])
assert mark.take("a.window")
print("held", flush=True)
sys.stdin.readline()
"""


class MarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nolgia-mark-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_no_mark_says_unknown(self):
        self.assertEqual(openmark.look(self.tmp), (openmark.UNKNOWN, ""))

    def test_open_then_closing_then_ended(self):
        mark = openmark.OpenMark(self.tmp)
        self.assertTrue(mark.take("a.window"))
        self.assertEqual(openmark.look(self.tmp), (openmark.OPEN, "a.window"))
        mark.closing()
        self.assertEqual(openmark.look(self.tmp), (openmark.CLOSING, "a.window"))
        mark.release()
        self.assertEqual(openmark.look(self.tmp)[0], openmark.ENDED)
        mark.release()  # twice does nothing
        again = openmark.OpenMark(self.tmp)
        self.assertTrue(again.take("b.window"), "looking left the lock held")
        again.release()

    def test_a_script_that_was_killed_has_ended(self):
        child = subprocess.Popen([sys.executable, "-c", HOLD % support.PLUGIN_DIR, self.tmp],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline().strip(), b"held")
            self.assertEqual(openmark.look(self.tmp), (openmark.OPEN, "a.window"))
            self.assertFalse(openmark.OpenMark(self.tmp).take("b.window"))
        finally:
            child.kill()
            child.wait(10)
            child.stdin.close()
            child.stdout.close()
        self.assertEqual(openmark.look(self.tmp)[0], openmark.ENDED)

    def test_waiting_for_a_window_that_is_closing(self):
        mark = openmark.OpenMark(self.tmp)
        mark.take("a.window")
        self.assertFalse(openmark.wait_until_ended(self.tmp, 5), "an open window is not waited for")
        mark.closing()
        self.assertFalse(openmark.wait_until_ended(self.tmp, 0.2))
        timer = threading.Timer(0.3, mark.release)
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertTrue(openmark.wait_until_ended(self.tmp, 5))

    def test_a_drive_without_file_locks_says_unknown(self):
        open(os.path.join(self.tmp, openmark.LOCK_NAME), "w").close()
        with mock.patch.object(openmark, "_try_lock", lambda path: (None, "unsupported")):
            self.assertEqual(openmark.look(self.tmp)[0], openmark.UNKNOWN)
            self.assertFalse(openmark.OpenMark(self.tmp).take("a.window", wait=5))


class ChosenAgainTest(unittest.TestCase):
    """NOLGIA chosen in Workspace > Scripts while UIManager finds a NOLGIA window."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nolgia-again-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fusion = fake_ui.Fusion()
        self.mark = openmark.OpenMark(self.tmp)
        self.addCleanup(self.mark.release)

    def window(self, window_id=panel_module.WINDOW_ID):
        ui = self.fusion.UIManager
        win = fake_ui.Dispatcher(ui).AddWindow({"ID": window_id, "WindowTitle": "NOLGIA"}, ui.VGroup([]))
        win.Show()
        return win

    def find(self):
        return panel_module.find_open_window(self.fusion, self.tmp)

    def test_nothing_open_opens_the_window(self):
        self.assertEqual(self.find(), (None, panel_module.WINDOW_ID))

    def test_a_working_window_comes_back(self):
        win = self.window()
        self.mark.take(panel_module.WINDOW_ID)
        self.assertEqual(self.find(), (win, None))

    def test_the_window_of_an_older_nolgia_comes_back(self):
        win = self.window()
        self.assertEqual(self.find(), (win, None))

    def test_a_window_whose_script_has_ended_is_left_alone(self):
        self.window()
        self.mark.take(panel_module.WINDOW_ID)
        self.mark.release()
        win, window_id = self.find()
        self.assertIsNone(win)
        self.assertEqual(window_id, "%s.%d" % (panel_module.WINDOW_ID, os.getpid()))

    def test_the_new_window_comes_back_not_the_dead_one_beside_it(self):
        self.window()
        new = self.window("com.nolgia.resolve.panel.77")
        self.mark.take("com.nolgia.resolve.panel.77")
        self.assertEqual(self.find(), (new, None))

    def test_a_closing_window_is_waited_for_then_a_new_one_opens(self):
        self.window()
        self.mark.take(panel_module.WINDOW_ID)
        self.mark.closing()
        timer = threading.Timer(0.3, self.mark.release)
        timer.start()
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        win, window_id = self.find()
        self.assertIsNone(win)
        self.assertNotEqual(window_id, panel_module.WINDOW_ID)
        self.assertGreater(time.monotonic() - start, 0.25)

    def test_open_window_gives_the_new_window_its_own_id(self):
        self.window()
        self.mark.take(panel_module.WINDOW_ID)
        self.mark.release()
        made = []

        class Panel:
            def __init__(self, resolve, fusion, bmd, window_id=None):
                made.append(window_id)

            def run(self):
                return True

        with mock.patch.object(panel_module, "Panel", Panel), \
                mock.patch.object(panel_module.paths, "config_dir", lambda: self.tmp):
            self.assertTrue(nolgia_resolve.open_window(None, self.fusion, None))
        self.assertEqual(made, ["%s.%d" % (panel_module.WINDOW_ID, os.getpid())])


if __name__ == "__main__":
    unittest.main()
