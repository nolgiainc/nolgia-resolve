# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The line in the NOLGIA window that says a newer plugin is out: from
NOLGIA's list to the line, its two buttons, and what it steps aside for. The
check itself (core/update.py) is tested in nolgia-blender, which has the same
file."""

import shutil
import tempfile
import time
import unittest
from unittest import mock

import support
import fake_resolve as fake
import fake_ui

from nolgia_resolve import panel as panel_module
from nolgia_resolve.core import PLUGIN_VERSION
from nolgia_resolve.runtime import Controller
from nolgia_resolve.settings import Settings

PARTS = ("UpdateLine", "UpdateOpen", "UpdateNotNow")


class UpdateLineTest(unittest.TestCase):
    def setUp(self):
        self.server = support.start_mock(poll_wait_seconds=1)
        self.addCleanup(self.server.stop)
        self.tmp = tempfile.mkdtemp(prefix="nolgia-update-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.opened, self.lines = [], []
        self.open()

    def open(self, **env):
        env = dict({"NOLGIA_API_URL": self.server.base_url, "NOLGIA_CONFIG_DIR": self.tmp,
                    "NOLGIA_TOKEN": support.TOKEN, "NOLGIA_KEEPER": "0"}, **env)
        fusion, bmd = fake_ui.Fusion(), fake_ui.Bmd()
        self.controller = Controller(fake.sample(), has_window=True, env=env, log=self.lines.append,
                                     open_url=self.opened.append)
        self.addCleanup(self.controller.shutdown, 5)
        self.panel = panel_module.Panel(None, fusion, bmd, controller=self.controller)
        # run() shows the window and processes its events until it closes: here it returns at once.
        with mock.patch.object(fake_ui.Dispatcher, "RunLoop", lambda disp: None, create=True), \
                mock.patch.object(self.controller, "shutdown"):
            self.panel.run()
        self.panel._closed = False
        self.win = self.panel.win
        self.disp = bmd.dispatchers[0]

    def publish(self, version="99.0.0", note="It is faster."):
        support.call(self.server, "POST", "/mock/desktop-apps", {"plugin_version": version, "release_note": note})

    def shown(self):
        states = {not self.win.Find(part).Hidden for part in PARTS}
        self.assertEqual(len(states), 1, "the line and its buttons show together")
        return states.pop()

    def read_again(self):
        """Have the list read now, and wait for the answer."""
        self.controller.updates.start()
        self.disp.tick(panel_module.TIMER_ID)
        end = time.monotonic() + 10
        while self.controller.updates._reading:
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
            self.disp.tick(panel_module.TIMER_ID)
        self.panel.refresh()

    def test_the_window_asks_and_shows_the_line_with_its_page_and_not_now(self):
        self.assertIsNotNone(self.controller.updates._due, "run() switches the check on")
        self.read_again()
        self.assertFalse(self.shown(), "the list does not answer: no line")
        self.publish(note="Masks <now> & faster.")
        self.read_again()
        self.assertTrue(self.shown())
        text = self.win.Find("UpdateLine").Text
        self.assertTrue(text.startswith("Update NOLGIA for DaVinci Resolve: you have %s, and 99.0.0 is out." % PLUGIN_VERSION))
        self.assertIn("Masks &lt;now&gt; &amp; faster.", text)
        self.win.fire("UpdateOpen")
        self.assertEqual(self.opened, ["https://nolgia.ai/plugins/davinci-resolve"])
        self.panel.refresh()
        self.assertTrue(self.shown(), "the line stays after Update")
        self.win.fire("UpdateNotNow")
        self.panel.refresh()
        self.assertFalse(self.shown())
        self.assertEqual(Settings(self.tmp).get("update_dismissed"), "99.0.0")
        self.read_again()
        self.assertFalse(self.shown(), "Not now lasts")
        self.publish("99.0.1")
        self.read_again()
        self.assertTrue(self.shown(), "until the next version")

    def test_it_steps_aside_for_what_needs_the_person(self):
        self.publish()
        self.read_again()
        self.assertTrue(self.shown())

        self.panel.show_settings(True)
        self.assertFalse(self.shown(), "Settings is open")
        self.panel.show_settings(False)
        self.assertTrue(self.shown())

        request = mock.Mock(id="1")
        with mock.patch.object(self.controller.executor, "approvals", [request]):
            self.panel.refresh(force=True)
            self.assertFalse(self.shown(), "a request waits for an answer")
        self.panel.refresh(force=True)
        self.assertTrue(self.shown())

        self.controller.login = mock.Mock(prompt=None)
        self.panel.refresh(force=True)
        self.assertFalse(self.shown(), "signing in")
        self.controller.login = None
        self.panel.refresh(force=True)
        self.assertTrue(self.shown())

    def test_it_shows_beside_a_notice_in_the_chat(self):
        # An update may be what fixes the thing the notice is about.
        self.publish()
        self.read_again()
        self.controller.chat_blocker = lambda: {"kind": "connect", "text": "Paused.", "label": "Resume"}
        self.panel.refresh(force=True)
        self.assertFalse(self.win.Find("ChatNotice").Hidden)
        self.assertTrue(self.shown())

    def test_signed_out_it_still_shows(self):
        self.publish()
        self.read_again()
        self.controller.env_token = None
        self.panel.refresh(force=True)
        self.assertTrue(self.shown())

    def test_the_label_is_as_high_as_its_words(self):
        for note, lines in (("", 0), ("x" * panel_module.UPDATE_NOTE_CHARS, 1),
                            ("x" * (panel_module.UPDATE_NOTE_CHARS + 1), 2)):
            self.publish(note=note)
            self.read_again()
            self.assertEqual(self.win.Find("UpdateLine").MinimumSize,
                             [0, panel_module.UPDATE_LINES_PX + lines * panel_module.UPDATE_NOTE_LINE_PX], lines)

    def test_it_can_be_switched_off(self):
        self.open(NOLGIA_UPDATE_CHECK="0")
        self.assertIsNone(self.controller.updates._due)


if __name__ == "__main__":
    unittest.main()
