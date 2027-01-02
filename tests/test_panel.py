# SPDX-License-Identifier: GPL-3.0-or-later
"""The NOLGIA window, against a stand-in UIManager: every state draws, the
buttons and switches do what they say, and code waits for Approve."""

import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import support
import fake_resolve as fake
import fake_ui

from nolgia_resolve import cando
from nolgia_resolve import panel as panel_module
from nolgia_resolve.runtime import Controller
from nolgia_resolve.settings import Settings


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.server = support.start_mock(poll_wait_seconds=2, device_interval=1, auto_approve_after=1)
        self.tmp = tempfile.mkdtemp(prefix="nolgia-panel-")
        self.env = {"NOLGIA_API_URL": self.server.base_url, "NOLGIA_CONFIG_DIR": self.tmp}
        self.fusion, self.bmd = fake_ui.Fusion(), fake_ui.Bmd()
        self.opened = []
        self.lines = []
        self.controller = Controller(fake.sample(), has_window=True, env=self.env, log=self.lines.append,
                                     open_url=self.opened.append)
        self.panel = panel_module.Panel(None, self.fusion, self.bmd, controller=self.controller)
        self.win = self.panel.build()
        self.disp = self.bmd.dispatchers[0]

    def tearDown(self):
        self.controller.shutdown(wait=5)
        self.server.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def item(self, element_id):
        return self.win.Find(element_id)

    def visible(self, element_id):
        return not self.item(element_id).Hidden

    def tick_until(self, predicate, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            self.disp.tick(panel_module.TIMER_ID)
            if predicate():
                return
            time.sleep(0.02)
        self.fail("timed out; status: %s" % self.controller.status_line())

    def ticks_for(self, seconds, clock=None):
        """Tick as Resolve's timer does (every TICK_MS) for `seconds`; with
        `clock`, each event carries its time on it, as Resolve 21.1.1's do."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(panel_module.TICK_MS / 1000.0)
            if clock is None:
                self.disp.tick(panel_module.TIMER_ID)
            else:
                self.disp.tick(panel_module.TIMER_ID, when=clock())

    def wait_for_buttons(self, request):
        """Let REQUEST_ARM_SECONDS pass, ticking; then the buttons are on."""
        self.ticks_for(panel_module.REQUEST_ARM_SECONDS + 0.06)
        self.assertFalse(self.looks_off(request))

    @staticmethod
    def looks_off(request):
        styles = dict((bid, request.Find(bid).props.get("StyleSheet")) for bid in ("Approve", "Deny"))
        if styles == panel_module.REQUEST_OFF_STYLES:
            return True
        assert styles == panel_module.REQUEST_STYLES, styles
        return False

    @staticmethod
    def click(request, bid):
        """A mouse click on a button: Resolve reports its Pressed, then its Clicked."""
        request.fire(bid, "Pressed")
        request.fire(bid, "Clicked")

    def sign_in(self):
        self.win.fire("SignIn")
        self.tick_until(lambda: self.controller.connected and self.controller.worker.state == "connected"
                        and self.item("Account").ToolTip == "Signed in as test@nolgia.ai")

    def command(self, kind, args=None):
        status, data = support.call(self.server, "POST", "/v1/bridge/commands",
                                    {"app": "resolve", "kind": kind, "args": args or {}, "timeout_seconds": 60})
        self.assertEqual(status, 201, data)
        return data["id"]

    def status_of(self, command_id):
        return support.call(self.server, "GET", "/v1/bridge/commands/" + command_id)[1]

    def test_a_window_made_too_short_gets_its_height_back(self):
        # The owner's Mac test (2026-10-29): Resolve on macOS let the window be
        # dragged shorter than its minimum, and the text box covered the chat.
        self.win.Geometry = [120, 60, 440, 600]
        for _ in range(panel_module.HEIGHT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized, [[440, panel_module.MIN_HEIGHT]])
        self.win.Geometry = {1.0: 120.0, 2.0: 60.0, 3.0: 400.0, 4.0: 500.0}   # a Lua table reads back as a dict
        for _ in range(panel_module.HEIGHT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized[-1], [panel_module.MIN_WIDTH, panel_module.MIN_HEIGHT])
        tall = len(self.win.resized)
        for _ in range(panel_module.HEIGHT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(len(self.win.resized), tall, "a window at its minimum is left alone")

    def test_nothing_that_can_shrink_has_a_hard_minimum(self):
        # The owner's Mac test 2 (2026-10-29): at 646 pt the text box was drawn
        # over the chat. A UIManager element with a MinimumSize keeps it when
        # its window is too short and spills over the next one, so only labels
        # (their two lines of text) keep one; the thread, the box and Details
        # give up height and scroll. (The key catcher's one pixel is no hard
        # minimum: it keeps the row of Show details and Pause at button height.)
        for element in self.win.layout.walk():
            minimum = element.props.get("MinimumSize")
            if minimum and minimum[1] > 1:
                self.assertEqual(element.kind, "Label", "%s has a hard minimum height" % element.props.get("ID"))
        for element_id in ("Thread", "Box", "Details"):
            self.assertNotIn("MinimumSize", self.item(element_id).props)
        self.assertEqual(self.item("Box").props["MaximumSize"][1], panel_module.BOX_PX)

    def test_the_height_is_checked_every_tick(self):
        self.win.Geometry = [120, 60, 440, 646]
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized, [[440, panel_module.MIN_HEIGHT]])

    def test_the_minimum_size_is_set_again_once_shown(self):
        self.panel._set_min_size()
        self.assertEqual(self.win.MinimumSize, [panel_module.MIN_WIDTH, panel_module.MIN_HEIGHT])

    def _request(self, command_id, label="Copy and verify"):
        from nolgia_resolve.core.mainthread import ApprovalRequest, PendingApproval

        class Command:
            id = command_id
            deadline = time.monotonic() + 600

        class Ticket:
            command = Command

        pending = PendingApproval(Ticket(), ApprovalRequest("Your NOLGIA Agent wants to copy 2 files", ["Copy 2 files"],
                                                            "n/a", approve_label=label))
        self.controller.executor.approvals.append(pending)
        return pending

    def test_the_request_buttons_are_never_default_and_never_take_focus(self):
        # Return and Space never answer a request: no default button, no focus.
        self._request("cmd-1")
        self.panel.show_request()
        for bid in ("Approve", "Deny"):
            props = self.panel.request_win.Find(bid).props
            self.assertIs(props["AutoDefault"], False)
            self.assertIs(props["Default"], False)
            self.assertEqual(props["FocusPolicy"], {"NoFocus": True})

    def test_a_click_as_the_request_opens_is_never_an_answer(self):
        # The owner's Mac test 3: request 74b78e66 was approved about 3 s after
        # it showed, with the pointer resting where its button appears.
        pending = self._request("cmd-dit")
        self.panel.show_request()
        request = self.panel.request_win
        self.assertTrue(self.looks_off(request))
        self.click(request, "Approve")
        self.click(request, "Deny")
        self.disp.tick(panel_module.TIMER_ID)
        self.assertIsNone(pending.decision)
        self.assertTrue(request.shown)
        # Each refused click is logged with its request (the owner's Mac test 4).
        refused = [line for line in self.lines if line.startswith("Ignored a click on ")]
        self.assertEqual(len(refused), 2, refused)
        self.assertRegex(refused[0], r"^Ignored a click on Copy and verify for request cmd-dit: it came 0\.\d\d s "
                                     r"after the request showed, before its buttons were on\.$")
        self.assertRegex(refused[1], r"^Ignored a click on Deny for request cmd-dit: ")
        self.ticks_for(panel_module.REQUEST_ARM_SECONDS / 2)
        self.assertTrue(self.looks_off(request), "still off half way")
        self.click(request, "Approve")
        self.assertIsNone(pending.decision)

    def test_the_log_says_when_the_buttons_turn_on(self):
        self._request("cmd-dit")
        self.panel.show_request()
        self.wait_for_buttons(self.panel.request_win)
        self.assertTrue(any(re.match(r"^Approval buttons on for request cmd-dit at \+1\.\d s\.$", line)
                            for line in self.lines), self.lines)

    def test_a_press_while_the_buttons_look_off_never_counts_even_released_later(self):
        pending = self._request("cmd-dit")
        self.panel.show_request()
        request = self.panel.request_win
        request.fire("Approve", "Pressed")  # the press lands while they look off
        self.wait_for_buttons(request)
        request.fire("Approve", "Clicked")  # released on the button after they turned on
        self.assertIsNone(pending.decision)
        self.assertIn("Ignored a click on Copy and verify for request cmd-dit: the mouse button went down on it "
                      "before the buttons were on.", self.lines)
        self.click(request, "Approve")
        self.assertIs(pending.decision, True)

    def test_a_click_with_no_press_on_that_button_never_counts(self):
        pending = self._request("cmd-dit")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        request.fire("Approve", "Clicked")
        request.fire("Deny", "Pressed")
        request.fire("Approve", "Clicked")
        self.assertIsNone(pending.decision)
        self.assertEqual(sum("the mouse button did not go down on it after the buttons were on" in line
                             for line in self.lines), 2)

    def test_once_armed_a_click_answers_that_request(self):
        pending = self._request("cmd-dit")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        self.click(request, "Approve")
        self.assertIs(pending.decision, True)
        self.assertFalse(request.shown)
        self.assertIn("The person clicked Copy and verify for request cmd-dit.", self.lines)

    def test_an_answer_goes_only_to_the_request_its_buttons_were_on_for(self):
        first = self._request("cmd-a", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        # cmd-a goes (it ran out of time), cmd-b takes its place: the buttons
        # go off again, and a click meant for cmd-a never answers cmd-b.
        self.controller.executor.approvals.remove(first)
        second = self._request("cmd-b")
        self.panel.show_request()
        self.assertTrue(self.looks_off(request))
        self.click(request, "Approve")
        self.assertIsNone(first.decision)
        self.assertIsNone(second.decision)
        self.wait_for_buttons(request)
        self.click(request, "Deny")
        self.assertIs(second.decision, False)
        self.assertIsNone(first.decision)
        self.assertIn("The person clicked Deny for request cmd-b.", self.lines)

    def test_a_closed_request_window_answers_nothing(self):
        pending = self._request("cmd-dit")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        request.fire(panel_module.REQUEST_ID, "Close")
        self.click(request, "Approve")  # a click that was already on its way
        self.assertIsNone(pending.decision)
        self.assertTrue(self.looks_off(request))
        self.assertIn("Ignored a click on Copy and verify: no request was showing.", self.lines)

    # --- N1 (the owner's Mac test 5): keys, and Resolve holding the window up

    def test_keys_stay_in_the_windows(self):
        # Space in the request window started Resolve's playback: its focus
        # was on the code, which is read only. Now nothing in either window
        # takes the focus but the chat box and a key catcher.
        self._request("cmd-1", "Run code")
        self.panel.show_request()
        for win, typing in ((self.win, {"Box", "KeyCatcher"}), (self.panel.request_win, {"RequestKeys"})):
            for element in win.layout.walk():
                if element.kind in ("Button", "CheckBox", "Tree", "TextEdit") and element.props.get("ID") not in typing:
                    self.assertEqual(element.props.get("FocusPolicy"), {"NoFocus": True}, element.props.get("ID"))
            for eid in typing - {"Box"}:
                catcher = win.Find(eid)
                self.assertEqual(catcher.kind, "TextEdit")
                self.assertFalse(catcher.props.get("ReadOnly"))
                self.assertEqual(catcher.props["MaximumSize"], [1, 1])
        self.assertTrue(self.panel.request_win.Find("RequestKeys").__dict__.get("focused"),
                        "the request window's keys go to its catcher")

    def test_keys_typed_in_the_request_window_are_forgotten_and_answer_nothing(self):
        pending = self._request("cmd-1", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        for typed in ("\n", " ", "j"):
            request.Find("RequestKeys").PlainText = typed
            request.fire("RequestKeys", "TextChanged")
            self.assertEqual(request.Find("RequestKeys").PlainText, "")
        self.assertIsNone(pending.decision)
        kept = [line for line in self.lines if line.startswith("Kept keys typed in the request window")]
        self.assertEqual(kept, ["Kept keys typed in the request window (request cmd-1) from DaVinci Resolve; only a "
                                "click answers a request."], "logged once a minute")
        self.win.Find("KeyCatcher").PlainText = " "
        self.win.fire("KeyCatcher", "TextChanged")
        self.assertEqual(self.win.Find("KeyCatcher").PlainText, "")
        self.assertIn("Kept keys typed in the NOLGIA window from DaVinci Resolve.", self.lines)

    def held_up(self, seconds=20.0):
        """As if DaVinci Resolve played for `seconds`: no event came."""
        self.panel._handled_at -= seconds

    def test_a_click_that_waited_while_resolve_played_never_answers(self):
        # Mac test 5: Deny clicks from 23:16 were handled at 23:21:49.
        pending = self._request("cmd-run", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        self.held_up()
        self.click(request, "Approve")
        self.click(request, "Deny")
        self.assertIsNone(pending.decision)
        self.assertTrue(request.shown)
        self.assertTrue(self.looks_off(request), "the buttons go off again")
        self.assertTrue(any(re.match(r"^The NOLGIA window was held up for 20\.\d s \(DaVinci Resolve runs no script "
                                     r"while it plays or is busy\); clicks made meanwhile do not count\.$", line)
                            for line in self.lines), self.lines)
        self.assertIn("Approval buttons off again for request cmd-run: DaVinci Resolve held the window up.", self.lines)
        self.assertIn("Ignored a click on Run code for request cmd-run: it waited while DaVinci Resolve was busy.",
                      self.lines)
        self.assertIn("Ignored a click on Deny for request cmd-run: it waited while DaVinci Resolve was busy.", self.lines)
        self.wait_for_buttons(request)
        self.click(request, "Approve")
        self.assertIs(pending.decision, True, "a fresh click after that answers")

    def test_a_click_that_waited_never_switches_nolgia_off(self):
        # Mac test 5: a late click landed on Pause and switched NOLGIA off.
        self.sign_in()
        self.held_up(30.0)
        self.win.fire("Pause")
        self.assertTrue(self.controller.connected)
        self.assertIn("Ignored a click on Pause: it waited while DaVinci Resolve was busy.", self.lines)
        self.item("AllowAgent").Checked = False  # the switch moved under the late click
        self.win.fire("AllowAgent")
        self.assertTrue(self.controller.setting("allow_agent"))
        self.assertTrue(self.item("AllowAgent").Checked, "the switch shows what it is again")
        self.ticks_for(panel_module.STALE_CLICK_SECONDS + 0.1)
        self.win.fire("Pause")
        self.assertFalse(self.controller.connected, "a fresh click works")

    def test_a_handler_held_up_inside_counts_too(self):
        # A call into Resolve that waits while it plays holds the handler up.
        pending = self._request("cmd-run", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        tick = self.controller.tick
        self.controller.tick = lambda: (time.sleep(panel_module.STALL_SECONDS + 0.1), tick())
        self.disp.tick(panel_module.TIMER_ID)
        self.controller.tick = tick
        self.click(request, "Approve")
        self.assertIsNone(pending.decision)
        self.assertIn("Ignored a click on Run code for request cmd-run: it waited while DaVinci Resolve was busy.",
                      self.lines)

    def test_timer_events_kept_while_held_up_do_no_work_and_keep_clicks_off(self):
        self.ticks_for(0.2)
        self.held_up()
        ticks = self.panel._ticks
        for _ in range(50):  # back to back, as kept ones would come
            self.disp.tick(panel_module.TIMER_ID)
        self.assertLessEqual(self.panel._ticks - ticks, 1, "kept timer events do no work")
        self.assertGreater(self.panel._clicks_from, time.monotonic() + panel_module.STALE_CLICK_SECONDS - 0.2)

    def test_a_request_that_ran_out_of_time_takes_no_click(self):
        pending = self._request("cmd-old", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.wait_for_buttons(request)
        pending.ticket.command.deadline = time.monotonic() - 1
        self.click(request, "Approve")
        self.assertIsNone(pending.decision)
        self.assertIn("Ignored a click on Run code for request cmd-old: the request had run out of time.", self.lines)

    # With event times (ev["when"]), as Resolve 21.1.1 gives them

    def stamped_click(self, request, bid, when):
        request.fire(bid, "Pressed", when=when)
        request.fire(bid, "Clicked", when=when + 0.1)

    def test_a_click_from_the_middle_of_playback_never_counts_however_late_it_comes(self):
        # The proof in Resolve 21.1.1 on Windows: a click made during 75 s of
        # playback reached the window 16 s after the stop, behind the timer
        # events Resolve kept, and approved code in 0.2.8.
        pending = self._request("cmd-run", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.ticks_for(panel_module.REQUEST_ARM_SECONDS + 0.2, clock=time.monotonic)
        self.assertFalse(self.looks_off(request))
        self.stamped_click(request, "Approve", time.monotonic() - 50)
        self.assertIsNone(pending.decision)
        self.assertIn("Ignored a click on Run code for request cmd-run: it waited while DaVinci Resolve was busy.",
                      self.lines)
        self.stamped_click(request, "Approve", time.monotonic())
        self.assertIs(pending.decision, True)

    def test_kept_timer_events_do_no_work_and_a_fresh_one_does(self):
        self.ticks_for(0.3, clock=time.monotonic)
        self.held_up(15.0)
        ticks = self.panel._ticks
        start = time.monotonic()
        for i in range(280):  # 14 s of kept timer events, handed over at once
            self.disp.tick(panel_module.TIMER_ID, when=start - 15 + i * 0.05)
        self.assertLessEqual(self.panel._ticks - ticks, 1, "kept timer events do no work")
        self.assertLess(time.monotonic() - start, 3.0, "and are through in moments")
        time.sleep(0.05)
        self.disp.tick(panel_module.TIMER_ID, when=time.monotonic())
        self.assertGreater(self.panel._ticks, ticks + 0, "a fresh timer event works")

    def test_a_press_made_before_the_buttons_were_on_never_counts_even_if_it_arrives_after(self):
        pending = self._request("cmd-run", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.ticks_for(panel_module.REQUEST_ARM_SECONDS + 0.2, clock=time.monotonic)
        on_at = self.panel._request_on_at
        request.fire("Approve", "Pressed", when=on_at - 0.3)  # pressed while they looked off, seen after
        request.fire("Approve", "Clicked", when=time.monotonic())
        self.assertIsNone(pending.decision)
        self.assertIn("Ignored a click on Run code for request cmd-run: the mouse button went down on it before the "
                      "buttons were on.", self.lines)

    def test_the_event_clock_may_run_from_another_start(self):
        # On macOS the events' clock may not be time.monotonic()'s: the
        # offset is learned from timer events that come at the timer's pace.
        offset = 5000.0
        pending = self._request("cmd-run", "Run code")
        self.panel.show_request()
        request = self.panel.request_win
        self.ticks_for(panel_module.REQUEST_ARM_SECONDS + 0.3, clock=lambda: time.monotonic() + offset)
        self.assertFalse(self.looks_off(request))
        self.stamped_click(request, "Approve", time.monotonic() + offset - 9)
        self.assertIsNone(pending.decision)
        self.stamped_click(request, "Approve", time.monotonic() + offset)
        self.assertIs(pending.decision, True)

    def test_kept_timer_events_never_move_the_event_clock(self):
        # Kept timer events get ever less late as they come; a clock that
        # moved stays put. Only the second moves the offset.
        self.ticks_for(0.3, clock=time.monotonic)
        offset = self.panel._clock_offset
        with mock.patch.object(panel_module, "CLOCK_MOVE_AFTER", 1.0):
            start = time.monotonic()
            self.ticks_for(1.5, clock=lambda: time.monotonic() - 15 + (time.monotonic() - start) * 0.6)
            self.assertEqual(self.panel._clock_offset, offset)
            self.ticks_for(1.5, clock=lambda: time.monotonic() - 30)
        self.assertAlmostEqual(self.panel._clock_offset, 30, delta=0.3)
        self.assertTrue(any(line.startswith("The clock DaVinci Resolve stamps events with moved 3") for line in self.lines),
                        self.lines)

    def test_a_main_window_click_from_during_playback_never_switches_off(self):
        self.sign_in()
        self.ticks_for(0.3, clock=time.monotonic)
        self.win.fire("Pause", when=time.monotonic() - 40)
        self.assertTrue(self.controller.connected)
        self.assertIn("Ignored a click on Pause: it waited while DaVinci Resolve was busy.", self.lines)
        self.win.fire("Pause", when=time.monotonic())
        self.assertFalse(self.controller.connected)

    def test_no_hold_up_in_steady_ticks(self):
        self.ticks_for(1.5)
        self.assertFalse(any("held up" in line for line in self.lines), self.lines)
        self.assertLess(self.panel._clicks_from, time.monotonic())

    def test_a_plain_request_is_shown_as_text_not_code(self):
        # The owner's Mac test 2: the DIT copy's plan was coloured like Python.
        from nolgia_resolve.core.mainthread import ApprovalRequest, PendingApproval

        class Ticket:
            class command:
                id = "cmd-dit"

        plan = ["Copy 10 files (9.3 MB) and check every copy:", "  card A001: /cards/A001 (6 files, 6.1 MB)",
                "The cards are only read. Nothing at a destination is replaced."]
        self.controller.executor.approvals.append(
            PendingApproval(Ticket(), ApprovalRequest("Your NOLGIA Agent wants to copy 10 files on this computer",
                                                      plan, "n/a", approve_label="Copy and verify")))
        self.panel.show_request()
        request = self.panel.request_win
        self.assertTrue(request.shown)
        self.assertEqual(request.Find("RequestText").PlainText, "\n".join(plan))
        self.assertFalse(request.Find("RequestText").Hidden)
        self.assertNotIn("Lexer", request.Find("RequestText").props)
        self.assertTrue(request.Find("RequestCode").Hidden)
        self.assertEqual(request.Find("RequestCode").PlainText, "")
        self.assertTrue(request.Find("CodeNote").Hidden)
        self.assertEqual(request.Find("Approve").Text, "Copy and verify")
        self.assertGreaterEqual(request.relayouts, 1)
        self.controller.executor.approvals.clear()

    def test_no_height_check_where_the_window_cannot_say_its_size(self):
        self.win.Geometry = None
        for _ in range(panel_module.HEIGHT_CHECK_TICKS * 2):
            self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized, [])

    def test_layout_and_signed_out_state(self):
        self.assertEqual(self.win.props["WindowTitle"], "NOLGIA")
        for element_id in ("Connection", "Status", "SignIn", "SignOut", "Settings", "AllowAgent", "AskBeforeRun",
                           "Details", "Pause", "Review"):
            self.assertIsNotNone(self.item(element_id), element_id)
        self.assertTrue(self.fusion.UIManager.timers[0].started)
        self.assertEqual(self.item("Connection").Text, "<b>Not signed in</b>")
        self.assertFalse(self.visible("Status"), "nothing more to say than the top line")
        self.assertTrue(self.visible("SignIn"))
        for element_id in ("SignOut", "Settings", "AllowAgent", "AskBeforeRun", "Review", "Pause"):
            self.assertFalse(self.visible(element_id), element_id)
        self.assertEqual(self.item("Details").header, ["State", "What", "Detail", "Time"])
        self.assertFalse(self.visible("Details"), "Details is hidden until the person shows it")
        self.assertFalse(self.visible("Request"), "no request yet")
        self.win.fire("DetailsButton")
        self.assertEqual(self.item("Details").rows[0].Text[1], "Nothing yet.")
        # The footer's sentence is Pause's tooltip (NOL-2876).
        self.assertIn("this window is open", self.item("Pause").ToolTip)
        self.assertEqual(self.item("Pause").ToolTip, panel_module.FOOTER)
        # The rule under the top line, always shown, sets the window width
        # (UIManager sizes the window to its widest child), and the wrapping
        # labels have two lines of height: a long retry message once spilled
        # over the title bar in a 230 px wide window.
        self.assertGreaterEqual(self.item("TopRule").props["MinimumSize"][0], 380)
        self.assertEqual(self.item("TopRule").props["MaximumSize"][1], 1)
        self.assertGreaterEqual(self.win.props["MinimumSize"][0], 400)
        for element_id in ("Status", "CodeHint", "ChatCost"):
            self.assertTrue(self.item(element_id).props["WordWrap"], element_id)
            self.assertGreaterEqual(self.item(element_id).props["MinimumSize"][1], 32, element_id)
            self.assertTrue(self.item(element_id).props["Alignment"]["AlignTop"], element_id)

    def test_sign_in_connect_pause_and_sign_out(self):
        # Resolve lays the window out once, at Show; every change of what is
        # visible has to ask for the layout again or the new elements pile up.
        before = self.win.relayouts
        self.panel.refresh(force=True)
        self.assertEqual(self.win.relayouts, before, "nothing visible changed, no relayout")
        self.win.fire("SignIn")
        self.tick_until(lambda: self.item("Code").Text != "")
        self.assertIn("Enter code", self.item("Status").Text)
        self.assertTrue(self.visible("Status"))
        self.assertIn("Signing in", self.item("Connection").Text)
        self.assertTrue(self.visible("OpenPage") and self.visible("CancelSignIn"))
        self.assertGreater(self.win.relayouts, before, "the code card appeared: the layout was recalculated")
        self.assertEqual(len(self.opened), 1)
        self.tick_until(lambda: self.controller.connected and self.item("Account").ToolTip.startswith("Signed in as"))
        self.tick_until(lambda: "<b>Connected</b>" in self.item("Connection").Text)
        self.assertEqual(self.item("Account").Text, u"\u00b7 test@nolgia.ai")
        self.assertIn("connected.png", self.item("Connection").Text)
        self.assertFalse(self.visible("Status"), "Connected says it all")
        self.assertTrue(self.visible("Settings"))
        for element_id in ("AllowAgent", "AskBeforeRun", "SignOut"):
            self.assertFalse(self.visible(element_id), "%s is folded under Settings" % element_id)
        self.assertTrue(self.item("AllowAgent").Checked)
        self.assertFalse(self.item("AskBeforeRun").Checked)
        self.assertEqual(self.item("Pause").Text, "Pause")
        self.assertFalse(self.visible("Code"))
        self.assertGreater(self.win.relayouts, before + 1, "the code card went away: recalculated again")
        self.win.fire("Pause")
        self.tick_until(lambda: self.controller.worker is None)
        self.assertEqual(self.item("Pause").Text, "Resume")
        self.assertIn("<b>Paused</b>", self.item("Connection").Text)
        self.assertIn("paused.png", self.item("Connection").Text)
        self.assertFalse(Settings(self.tmp)["connected"])
        self.win.fire("Pause")  # Resume: what the Connected box did
        self.tick_until(lambda: self.controller.connected)
        self.assertTrue(Settings(self.tmp)["connected"])
        self.win.fire("Settings")
        for element_id in ("AllowAgent", "AskBeforeRun", "SignOut"):
            self.assertTrue(self.visible(element_id), "%s shows under Settings" % element_id)
        self.win.fire("SignOut")
        self.tick_until(lambda: self.controller.worker is None)
        self.assertEqual(self.item("Status").Text, "")
        self.assertFalse(self.visible("Status"), "the word says it")
        self.assertEqual(self.item("Connection").Text, "<b>Signed out</b>")
        self.assertFalse(self.visible("Settings") or self.visible("SignOut"))
        self.assertTrue(self.visible("SignIn"))
        self.assertEqual(Settings(self.tmp)["token"], "")

    def test_ask_before_running_code(self):
        self.sign_in()
        self.item("AskBeforeRun").Checked = True
        self.win.fire("AskBeforeRun")
        self.assertTrue(Settings(self.tmp)["ask_before_run"])
        first = self.command("run", {"code": "result = 6 * 7"})
        self.tick_until(lambda: self.panel.request_win is not None)
        request = self.panel.request_win
        self.assertEqual(request.props["WindowTitle"], "NOLGIA request")
        title = request.Find("RequestTitle").Text
        self.assertIn("waiting.png", title)
        self.assertIn("<b>Waiting for you</b></span>: Your agent asks to run Python in DaVinci Resolve.", title)
        self.assertEqual(request.Find("RequestCode").PlainText, "result = 6 * 7")
        self.assertFalse(request.Find("RequestCode").Hidden)
        self.assertEqual(request.Find("RequestCode").Lexer, "python")
        self.assertTrue(request.Find("RequestText").Hidden)
        self.assertFalse(request.Find("CodeNote").Hidden)
        self.assertEqual(request.Find("Approve").Text, "Run code")
        self.assertTrue(self.visible("Review"))
        self.assertEqual(self.item("Review").ToolTip,
                         "1 request waiting for you. Shows the first in the NOLGIA request window.")
        self.assertIn("<b>Connected</b>", self.item("Connection").Text, "the request line says what waits")
        self.assertEqual(self.controller.progress.line()["text"],
                         "Waiting for you: Your agent asks to run code in DaVinci Resolve. "
                         "Answer it in the NOLGIA request window.")
        self.assertIn("Waiting for you</b>", self.item("Request").Text)
        self.assertTrue(request.shown)
        self.assertTrue(self.looks_off(request))
        self.click(request, "Approve")  # a click as the window opens is no answer
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual([p.id for p in self.controller.executor.approvals], [first])
        self.assertTrue(any(line.startswith("Ignored a click on Run code for request %s: it came " % first)
                            for line in self.lines), self.lines)
        self.wait_for_buttons(request)
        self.click(request, "Approve")
        self.tick_until(lambda: self.status_of(first)["status"] == "succeeded")
        self.assertIn("The person clicked Run code for request %s." % first, self.lines)
        self.assertEqual(self.status_of(first)["result"]["value"], 42)
        self.assertFalse(request.shown)

        second = self.command("run", {"code": "result = 1"})
        self.tick_until(lambda: request.shown)
        self.assertEqual(request.Find("RequestCode").PlainText, "result = 1")
        request.fire(panel_module.REQUEST_ID, "Close")  # closing leaves it waiting
        self.assertFalse(request.shown)
        self.disp.tick(panel_module.TIMER_ID)
        self.assertFalse(request.shown, "a closed request must not pop up again by itself")
        self.assertTrue(self.visible("Review"))
        self.win.fire("Review")
        self.assertTrue(request.shown)
        self.assertTrue(self.looks_off(request), "showing it again turns the buttons off again")
        self.wait_for_buttons(request)
        self.click(request, "Deny")
        self.tick_until(lambda: self.status_of(second)["status"] == "failed")
        self.assertEqual(self.status_of(second)["error"], "The person at DaVinci Resolve clicked Deny, so this did not run.")
        # Both came from the person's own agent, one after the other: one request, both steps under it.
        self.win.fire("DetailsButton")
        # A Deny is no failure (NOL-2876): the gray square and its word, the request too.
        self.tick_until(lambda: [c.Text[0] for c in self.item("Details").rows[0].children] == ["Done", "Denied"])
        self.assertEqual([c.Icon[0]["File"].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                          for c in self.item("Details").rows[0].children], ["finished.png", "stopped.png"])
        self.assertEqual(self.item("Details").rows[0].Text[1], "Outside agent")
        self.assertEqual(self.item("Details").rows[0].Text[0], "Denied")
        self.assertEqual([c.Text[1] for c in self.item("Details").rows[0].children], ["run", "run"])
        line = self.controller.progress.line()
        self.assertEqual((line["state"], line["word"]), ("stopped", "Denied"))
        self.assertTrue(line["text"].startswith("Denied: you clicked Deny, so running code did not happen."),
                        line["text"])
        self.assertNotIn("failed", line["text"])
        self.assertIn("stopped.png", self.item("Request").Text)

    def test_allow_agent_switch(self):
        self.sign_in()
        self.item("AllowAgent").Checked = False
        self.win.fire("AllowAgent")
        self.assertFalse(Settings(self.tmp)["allow_agent"])
        self.assertFalse(self.controller.snapshot["allow_agent"])

    def test_close_switches_off(self):
        self.sign_in()
        sid = support.call(self.server, "GET", "/v1/bridge/sessions")[1]["sessions"][0]["id"]
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self.assertTrue(self.disp.exited)
        self.assertIsNone(self.controller.worker)
        deleted = support.call(self.server, "GET", "/mock/state", token=None)[1]["deleted_sessions"]
        self.assertIn(sid, [d["session_id"] for d in deleted])
        self.assertTrue(Settings(self.tmp)["connected"], "closing the window keeps Connected for next time")

    def _fake_resolve(self, windows_on_screen=None):
        """A Resolve with a project manager, and resolve_windows_on_screen
        answering windows_on_screen (None, as on macOS, by default)."""
        class Folder:
            def __init__(self, clips, bins):
                self.clips, self.bins = clips, bins

            def GetClipList(self):
                return list(self.clips)

            def GetSubFolderList(self):
                return list(self.bins)

        class Pool:
            def __init__(self, folder):
                self.folder = folder

            def GetRootFolder(self):
                return self.folder

        class Project:
            def __init__(self, uid, name="Client cut", timelines=0, clips=(), bins=()):
                self.uid, self.name, self.timelines = uid, name, timelines
                self.pool = Pool(Folder(clips, bins))

            def GetUniqueId(self):
                return self.uid

            def GetName(self):
                return self.name

            def GetTimelineCount(self):
                return self.timelines

            def GetMediaPool(self):
                return self.pool

        class Manager:
            def __init__(self):
                self.project = Project("project-a", timelines=2, clips=["A001.mov"])
                self.library = {"Client cut": "Wed Oct 28 18:02:11 2026"}

            def GetCurrentProject(self):
                return self.project

            def GetProjectListInCurrentFolder(self):
                return sorted(self.library)

            def GetProjectLastModifiedTime(self, name):
                return self.library.get(name, "")

        class Resolve:
            def __init__(self):
                self.manager = Manager()
                self.quits = 0

            def GetProjectManager(self):
                return self.manager

            def Quit(self):
                self.quits += 1

        fake_resolve = Resolve()
        fake_resolve.Project = Project
        self.panel.resolve = fake_resolve
        self.addCleanup(setattr, panel_module, "resolve_windows_on_screen", panel_module.resolve_windows_on_screen)
        panel_module.resolve_windows_on_screen = lambda: windows_on_screen
        for _ in range(panel_module.PROJECT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        return fake_resolve

    def _resolve_quits(self, resolve):
        """What Resolve does on a quit: it closes the project for a new empty
        Untitled Project (not in the library), then closes script windows."""
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        self.win.fire(panel_module.WINDOW_ID, "Close")

    def _closes_without_quitting(self, resolve):
        self.assertTrue(self.disp.exited)
        self.assertFalse(self.panel._finish_quit)
        self.assertEqual(resolve.quits, 0)
        self.assertIn("The NOLGIA window closed; switching off.", self.lines)

    def test_resolve_quitting_closes_the_window_and_the_quit_is_finished(self):
        # The owner's Mac test 2: with the NOLGIA window open, Quit DaVinci
        # Resolve left Resolve open with no windows.
        resolve = self._fake_resolve()
        self._resolve_quits(resolve)
        self.assertTrue(self.disp.exited)
        self.assertTrue(self.panel._finish_quit)
        self.panel._quit_resolve()
        self.assertEqual(resolve.quits, 1)
        self.assertTrue(any(line.startswith("DaVinci Resolve is quitting (its new Untitled Project opened ")
                            and line.endswith(" s before the window closed); switching off.")
                            for line in self.lines), self.lines)

    def test_resolve_quitting_on_windows_with_its_windows_gone_is_finished(self):
        resolve = self._fake_resolve(windows_on_screen=False)
        with mock.patch("sys.platform", "win32"):
            self._resolve_quits(resolve)
        self.assertTrue(self.panel._finish_quit)

    def test_a_new_untitled_project_then_a_close_after_0_6_s_never_quits_resolve(self):
        # Resolve closes script windows 0.02 to 0.03 s after its new Untitled
        # Project opens; 0.6 s later is a person, never Resolve's quit.
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        self.disp.tick(panel_module.TIMER_ID)
        time.sleep(0.6)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)
        self.assertTrue(any(line.startswith("The NOLGIA window closed 0.6") and "DaVinci Resolve stays open" in line
                            for line in self.lines), self.lines)

    def test_the_quit_window_is_half_a_second_and_the_project_is_read_every_tick(self):
        self.assertEqual(panel_module.QUIT_SWITCH_SECONDS, 0.5)
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("project-b", "Ad spot")
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.panel._project_seen, "project-b")

    def test_closing_the_window_never_quits_resolve(self):
        resolve = self._fake_resolve()
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_opening_a_real_project_then_closing_never_quits_resolve(self):
        resolve = self._fake_resolve()
        resolve.manager.library["Ad spot"] = "Thu Oct 29 09:10:00 2026"
        resolve.manager.project = resolve.Project("project-b", "Ad spot", timelines=1, clips=["B001.mov"])
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)
        self.assertTrue(any("DaVinci Resolve stays open" in line for line in self.lines))

    def test_opening_an_empty_saved_project_then_closing_never_quits_resolve(self):
        resolve = self._fake_resolve()
        resolve.manager.library["Ideas"] = "Thu Oct 29 09:10:00 2026"
        resolve.manager.project = resolve.Project("project-b", "Ideas")
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_a_new_project_made_by_hand_then_closing_never_quits_resolve(self):
        # New Project gives a new, empty, unsaved "Untitled Project", just as
        # Resolve's quit does; closing the window later than that is no quit.
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("hand-new", panel_module.UNTITLED_PROJECT)
        for _ in range(panel_module.PROJECT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.panel._project_changed_at -= panel_module.QUIT_SWITCH_SECONDS + 0.1
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_opening_a_saved_empty_untitled_project_never_quits_resolve(self):
        resolve = self._fake_resolve()
        resolve.manager.library[panel_module.UNTITLED_PROJECT] = "Thu Oct 29 09:10:00 2026"
        resolve.manager.project = resolve.Project("saved-untitled", panel_module.UNTITLED_PROJECT)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_a_saved_project_known_only_by_its_modified_time_never_quits_resolve(self):
        resolve = self._fake_resolve()
        resolve.manager.GetProjectListInCurrentFolder = lambda: []
        resolve.manager.library[panel_module.UNTITLED_PROJECT] = "Thu Oct 29 09:10:00 2026"
        resolve.manager.project = resolve.Project("saved-untitled", panel_module.UNTITLED_PROJECT)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def _untitled_with(self, **contents):
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT, **contents)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_an_untitled_project_with_a_timeline_never_quits_resolve(self):
        self._untitled_with(timelines=1)

    def test_an_untitled_project_with_a_clip_never_quits_resolve(self):
        self._untitled_with(clips=["A001.mov"])

    def test_an_untitled_project_with_a_bin_never_quits_resolve(self):
        self._untitled_with(bins=["Selects"])

    def test_going_back_to_a_project_seen_before_never_quits_resolve(self):
        resolve = self._fake_resolve()
        untitled = resolve.Project("untitled-1", panel_module.UNTITLED_PROJECT)
        resolve.manager.project = untitled
        for _ in range(panel_module.PROJECT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        resolve.manager.project = resolve.Project("project-a", timelines=2)
        for _ in range(panel_module.PROJECT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        resolve.manager.project = untitled
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_a_project_that_cannot_be_read_never_quits_resolve(self):
        resolve = self._fake_resolve()
        project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        project.GetMediaPool = lambda: None
        resolve.manager.project = project
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_resolve_still_on_screen_is_not_a_quit(self):
        resolve = self._fake_resolve(windows_on_screen=True)
        self._resolve_quits(resolve)
        self.assertFalse(self.panel._finish_quit)

    def test_on_windows_a_window_check_that_cannot_be_read_is_not_a_quit(self):
        resolve = self._fake_resolve(windows_on_screen=None)
        with mock.patch("sys.platform", "win32"):
            self._resolve_quits(resolve)
        self.assertFalse(self.panel._finish_quit)

    def test_a_close_long_after_resolve_s_switch_is_not_a_quit(self):
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        for _ in range(panel_module.PROJECT_CHECK_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.panel._project_changed_at -= panel_module.QUIT_SWITCH_SECONDS + 0.1
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self._closes_without_quitting(resolve)

    def test_close_window_from_code_never_quits_resolve(self):
        resolve = self._fake_resolve()
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        self.panel.close()
        self.assertFalse(self.panel._finish_quit)

    def test_a_quit_right_after_the_window_opens_is_finished(self):
        # Quitting before the first project check: the window noted the
        # project when it opened, so the switch to Untitled is still seen.
        resolve = self._fake_resolve()
        ctl = Controller(fake.sample(), has_window=True, env=self.env, log=self.lines.append)
        fusion, bmd = fake_ui.Fusion(), fake_ui.Bmd()
        panel = panel_module.Panel(resolve, fusion, bmd, controller=ctl)

        def run_loop():
            resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
            fusion.UIManager.windows[panel_module.WINDOW_ID].fire(panel_module.WINDOW_ID, "Close")

        panel.build = (lambda build: (lambda: (build(), setattr(bmd.dispatchers[0], "RunLoop", run_loop))[0]))(panel.build)
        self.assertTrue(panel.run())
        self.assertEqual(resolve.quits, 1)
        self.assertIn("Finishing DaVinci Resolve's quit.", self.lines)

    # .............................................................. quits Resolve 21.2.2 leaves unfinished (NOL-3305)

    def _quits_on_windows(self, windows_on_screen=False):
        resolve = self._fake_resolve(windows_on_screen=windows_on_screen)
        patcher = mock.patch("sys.platform", "win32")
        patcher.start()
        self.addCleanup(patcher.stop)
        desktop = mock.patch.object(panel_module.bringback, "system_desktop", lambda: None)
        desktop.start()
        self.addCleanup(desktop.stop)
        return resolve

    def test_a_quit_that_closes_only_the_grade_window_closes_nolgia_and_is_finished(self):
        # Resolve 21.2.2 closes one window of a script for each quit: with Grade open the NOLGIA window stayed.
        resolve = self._quits_on_windows()
        self.win.fire("Grade")
        grade = self.fusion.UIManager.windows["com.nolgia.resolve.grade"]
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        grade.fire("com.nolgia.resolve.grade", "Close")
        self.assertFalse(grade.shown)
        self.assertTrue(self.disp.exited)
        self.assertTrue(self.panel._finish_quit)

    def test_closing_the_grade_window_leaves_nolgia_open(self):
        for on_screen in (True, False, None):
            self._quits_on_windows(windows_on_screen=on_screen)
            self.win.fire("Grade")
            self.fusion.UIManager.windows["com.nolgia.resolve.grade"].fire("com.nolgia.resolve.grade", "Close")
            self.assertFalse(self.disp.exited)
            self.assertFalse(self.panel._closed)

    def test_a_resolve_that_left_the_screen_is_noticed_without_a_close(self):
        resolve = self._quits_on_windows()
        resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
        with mock.patch.object(panel_module, "LEFT_CHECK_SECONDS", 0.0), \
                mock.patch.object(panel_module, "LEFT_BEHIND_SECONDS", 0.2):
            self.disp.tick(panel_module.TIMER_ID)
            self.assertFalse(self.disp.exited, "one look is not enough")
            self.ticks_for(0.3)
        self.assertTrue(self.disp.exited)
        self.assertTrue(self.panel._finish_quit)

    def test_a_resolve_without_windows_but_with_work_in_it_is_left_alone(self):
        self._quits_on_windows()
        with mock.patch.object(panel_module, "LEFT_CHECK_SECONDS", 0.0), \
                mock.patch.object(panel_module, "LEFT_BEHIND_SECONDS", 0.0):
            self.ticks_for(0.2)
        self.assertFalse(self.disp.exited)

    def test_on_windows_a_quit_from_an_untitled_project_open_for_long_is_finished(self):
        resolve = self._quits_on_windows()
        resolve.manager.project = resolve.Project("untitled-old", panel_module.UNTITLED_PROJECT)
        self.panel._note_project()
        self.panel._project_changed_at -= 600
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self.assertTrue(self.panel._finish_quit)

    def test_a_close_that_comes_before_the_new_project_is_still_a_quit(self):
        resolve = self._quits_on_windows(windows_on_screen=True)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self.assertFalse(self.panel._finish_quit)

        def leaves():
            resolve.manager.project = resolve.Project("untitled-new", panel_module.UNTITLED_PROJECT)
            panel_module.resolve_windows_on_screen = lambda: False
        timer = threading.Timer(0.3, leaves)
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertTrue(self.panel._quit_comes_late())
        self.assertTrue(any("it left the screen with a new Untitled Project" in line for line in self.lines))

    def test_closing_nolgia_while_resolve_stays_looks_for_a_second_and_lets_it_be(self):
        self.assertEqual(panel_module.QUIT_STAYS_SECONDS, 1.0)
        self._quits_on_windows(windows_on_screen=True)
        self.win.fire(panel_module.WINDOW_ID, "Close")
        with mock.patch.object(panel_module, "QUIT_STAYS_SECONDS", 0.2):
            self.assertFalse(self.panel._quit_comes_late())

    def test_no_late_look_for_a_quit_where_windows_cannot_be_read_or_code_closed_it(self):
        resolve = self._fake_resolve()
        self.win.fire(panel_module.WINDOW_ID, "Close")
        self.assertFalse(self.panel._quit_comes_late())  # macOS and Linux
        self.assertEqual(resolve.quits, 0)
        self.panel._closed_by_event = False
        with mock.patch("sys.platform", "win32"):
            self.assertFalse(self.panel._quit_comes_late())

    def test_on_windows_the_script_ends_right_after_it_finished_the_quit(self):
        # Ending the usual way left Resolve.exe behind, which Windows could not end.
        resolve = self._quits_on_windows()
        ended = []
        for executable, ends in (("C:\\Resolve\\fuscript.exe".replace("\\", os.sep), 1),
                                 ("C:\\Resolve\\Resolve.exe".replace("\\", os.sep), 0)):
            del ended[:]
            with mock.patch.object(panel_module.sys, "executable", executable), \
                    mock.patch.object(panel_module.os, "_exit", ended.append):
                self.panel._quit_resolve()
            self.assertEqual(ended, [0] * ends, executable)
        self.assertEqual(resolve.quits, 2)

        def refuses():
            raise RuntimeError("busy")
        resolve.Quit = refuses
        with mock.patch.object(panel_module.sys, "executable", "fuscript.exe"), \
                mock.patch.object(panel_module.os, "_exit", ended.append):
            self.panel._quit_resolve()
        self.assertEqual(ended, [], "the script ended though Resolve did not take the quit")

    def test_every_nolgia_window_is_left_out_when_looking_for_resolve_s(self):
        from nolgia_resolve.gradewin import GRADE_TITLE
        from nolgia_resolve.previewwin import PREVIEW_TITLE

        self.assertEqual(set(panel_module.OWN_TITLES),
                         {panel_module.TITLE, panel_module.REQUEST_TITLE, GRADE_TITLE, PREVIEW_TITLE})

    # .............................................................. the size it opens with (NOL-3305)

    def test_a_window_that_opens_too_tall_gets_its_height_and_sits_on_the_screen(self):
        desk = self.desktop(NOLGIA=(180, 90, 840, 1380))
        self.win.Geometry = {1.0: 120.0, 2.0: 60.0, 3.0: 440.0, 4.0: 1181.0}
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized, [[440, panel_module.DEFAULT_HEIGHT]])
        self.assertEqual(desk.windows["NOLGIA"]["rect"], (180, 0, 840, 1290), "not at the top of a screen it is taller than")
        desk.windows["NOLGIA"]["rect"] = (180, 90, 840, 1000)
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(desk.windows["NOLGIA"]["rect"], (180, 90, 840, 1000), "a window on the screen does not move")

    def test_the_person_s_own_size_is_kept(self):
        for _ in range(panel_module.OPENING_TICKS):
            self.disp.tick(panel_module.TIMER_ID)
        self.win.Geometry = [120, 60, 700, 1100]
        self.disp.tick(panel_module.TIMER_ID)
        self.assertEqual(self.win.resized, [])

    def test_reconnects_when_left_on(self):
        Settings(self.tmp).update(token="unit-token", token_api_url=self.server.base_url, connected=True)
        self.server.state.add_token("unit-token")
        ctl = Controller(fake.sample(), has_window=True, env=self.env, log=self.lines.append)
        fusion, bmd = fake_ui.Fusion(), fake_ui.Bmd()
        panel = panel_module.Panel(None, fusion, bmd, controller=ctl)
        bmd_disp_run = []

        def run_loop():
            bmd_disp_run.append(True)
            win = fusion.UIManager.windows[panel_module.WINDOW_ID]
            self.assertTrue(win.shown)
            self.assertTrue(ctl.connected)
            win.fire(panel_module.WINDOW_ID, "Close")

        panel.build = (lambda build: (lambda: (build(), setattr(bmd.dispatchers[0], "RunLoop", run_loop))[0]))(panel.build)
        self.assertTrue(panel.run())
        self.assertEqual(bmd_disp_run, [True])
        self.assertIsNone(ctl.worker)

    def test_open_window_brings_an_open_one_forward(self):
        import nolgia_resolve

        self.win.Show()
        self.assertFalse(nolgia_resolve.open_window(None, self.fusion, self.bmd))
        self.assertEqual(len(self.bmd.dispatchers), 1, "a second window was made")

    def desktop(self, **windows):
        desk = fake_ui.Desktop([(0, 0, 1920, 1040)], windows)
        patcher = mock.patch.object(panel_module.bringback, "system_desktop", lambda: desk)
        patcher.start()
        self.addCleanup(patcher.stop)
        return desk

    def test_nolgia_chosen_again_restores_a_minimized_window_and_says_so(self):
        import nolgia_resolve

        desk = self.desktop(NOLGIA=(120, 60, 560, 920))
        self.win.Show()
        self.win.minimized = True
        desk.windows["NOLGIA"]["minimized"] = True
        self.assertFalse(nolgia_resolve.open_window(None, self.fusion, self.bmd))
        self.assertFalse(self.win.minimized)
        self.assertEqual(desk.front, "NOLGIA")
        self.assertIn("NOLGIA chosen again: brought its window to the front (was minimized).", self.lines)

    def test_nolgia_chosen_again_brings_a_window_off_screen_back(self):
        import nolgia_resolve

        desk = self.desktop(NOLGIA=(-3000, 2400, -2560, 3260))
        self.win.Show()
        nolgia_resolve.open_window(None, self.fusion, self.bmd)
        self.assertEqual(desk.windows["NOLGIA"]["rect"], (0, 180, 440, 1040))
        self.assertIn("NOLGIA chosen again: brought its window to the front (moved onto a screen).", self.lines)

    def test_the_grade_button_brings_its_window_back(self):
        desk = self.desktop(**{"NOLGIA Grade": (480, 80, 1340, 840)})
        self.win.fire("Grade")
        grade = self.fusion.UIManager.windows["com.nolgia.resolve.grade"]
        self.assertTrue(grade.shown)
        grade.minimized = True
        desk.windows["NOLGIA Grade"]["rect"] = (9000, 5000, 9860, 5760)
        self.win.fire("Grade")
        self.assertFalse(grade.minimized)
        self.assertEqual(desk.windows["NOLGIA Grade"]["rect"], (1060, 280, 1920, 1040))
        self.assertEqual(desk.front, "NOLGIA Grade")

    # .............................................................. what NOLGIA can do here (NOL-2867)

    def can_do_ids(self):
        return [e.id for e in cando.ENTRIES]

    def test_what_nolgia_can_do_here_names_every_group_above_the_chat(self):
        # A tester looked for the plugin's looks and corrections in a node's LUT menu: the window now names what
        # the plugin does, one button for each group, between the switches and the chat.
        self.assertEqual(self.item("CanTitle").Text, "What NOLGIA can do here")
        self.assertEqual(self.item("CanToggle").Text, "Hide")
        order = [e.props.get("ID") for e in self.win.layout.walk() if e.props.get("ID")]
        self.assertLess(order.index("SignOut"), order.index("CanTitle"), "under the top line and its Settings")
        # Two labeled groups (NOL-2876): what runs here with no credits, then what asks NOLGIA Agent.
        self.assertLess(order.index("CanLocal"), order.index("CanGrade"))
        self.assertLess(order.index("CanNote"), order.index("CanAsk"))
        self.assertLess(order.index("CanAsk"), order.index("CanBringIn"))
        self.assertLess(order.index("CanNote"), order.index("ChatTitle"), "the chat stays under it, where it was")
        self.assertEqual(sorted(order.index(i) for i in self.can_do_ids()),
                         [order.index(i) for i in self.can_do_ids()], "in the order cando.ENTRIES gives")
        rows = [e for e in self.win.layout.walk() if e.kind == "HGroup"
                and any(c.props.get("ID") in self.can_do_ids() for c in e.children)]
        self.assertEqual([[c.props["ID"] for c in row.children] for row in rows], [list(r) for r in cando.ROWS])
        self.assertEqual(sorted(i for r in cando.ROWS for i in r), sorted(self.can_do_ids()))
        kinds = [cando.BY_ID[i].kind for i in self.can_do_ids()]
        self.assertEqual(kinds, [cando.GRADE, cando.LUT_MENU] + [cando.REQUEST] * 4)
        for entry in cando.ENTRIES:
            button = self.item(entry.id)
            self.assertEqual(button.Text, entry.label)
            # Two buttons to a row at the window's width: a longer label would widen the window.
            self.assertLessEqual(len(entry.label), panel_module.CAN_CHARS, entry.label)
            self.assertEqual(button.props["FocusPolicy"], {"NoFocus": True})
            self.assertGreater(len(button.props["ToolTip"]), 60, entry.id)
            self.assertEqual(bool(entry.text), entry.kind == cando.REQUEST, entry.id)
        self.assertIn("LUT > NOLGIA Grade > Looks", self.item("CanNote").Text)
        self.assertIn("Add looks to the LUT menu", self.item("CanNote").Text)
        texts = [cando.TITLE, cando.NOTE, cando.TOGGLE_TIP, panel_module.CAN_LOCAL, panel_module.CAN_ASK,
                 panel_module.THREAD_HINT] + [t for e in cando.ENTRIES for t in (e.label, e.tip,
                                                                                                  e.text or "")]
        for text in texts:
            for dash in (" - ", chr(0x2013), chr(0x2014)):
                self.assertNotIn(dash, text)
            self.assertNotIn("colour", text.lower())
            self.assertNotIn("free", text.lower())

    def test_signed_out_the_grade_buttons_show_and_the_requests_wait_for_a_sign_in(self):
        for element_id in ("CanTitle", "CanToggle", "CanGrade", "CanLutMenu", "CanNote"):
            self.assertTrue(self.visible(element_id), element_id)
        for element_id in ("CanBringIn", "CanSendOut", "CanProject", "CanCards"):
            self.assertFalse(self.visible(element_id), "%s needs the chat, which needs a sign in" % element_id)
        self.assertFalse(self.visible("Grade"), "Grade beside the chat would say the same as the list")
        self.sign_in()
        self.tick_until(lambda: self.controller.chat.loaded and self.visible("CanBringIn"))
        for element_id in self.can_do_ids():
            self.assertTrue(self.visible(element_id), element_id)
        for element_id in ("Grade", "ChatIntro", "Example0"):
            self.assertFalse(self.visible(element_id), "%s: the list's requests stand in for the examples" % element_id)

    def test_hide_gives_the_chat_room_and_is_kept(self):
        self.sign_in()
        self.tick_until(lambda: self.controller.chat.loaded and self.visible("CanBringIn"))
        before = self.win.relayouts
        self.win.fire("CanToggle")
        self.assertEqual(self.item("CanToggle").Text, "Show")
        for element_id in self.can_do_ids() + ["CanNote"]:
            self.assertFalse(self.visible(element_id), element_id)
        self.assertTrue(self.visible("CanTitle") and self.visible("CanToggle"))
        self.assertTrue(self.visible("Grade"), "Grade comes back beside the chat")
        self.assertTrue(self.visible("ChatIntro") and self.visible("Example0"), "and the chat's own examples")
        self.assertGreater(self.win.relayouts, before)
        self.assertIs(Settings(self.tmp)["show_can_do"], False)
        # The next time the window opens it stays hidden.
        fusion, bmd = fake_ui.Fusion(), fake_ui.Bmd()
        again = panel_module.Panel(None, fusion, bmd, controller=Controller(
            fake.sample(), has_window=True, env=self.env, log=self.lines.append, open_url=self.opened.append))
        self.addCleanup(again.controller.shutdown, 5)
        win = again.build()
        self.assertTrue(win.Find("CanGrade").Hidden)
        self.assertEqual(win.Find("CanToggle").Text, "Show")
        self.win.fire("CanToggle")
        self.assertEqual(self.item("CanToggle").Text, "Hide")
        for element_id in self.can_do_ids() + ["CanNote"]:
            self.assertTrue(self.visible(element_id), element_id)
        self.assertFalse(self.visible("Grade") or self.visible("Example0"))
        self.assertIs(Settings(self.tmp)["show_can_do"], True)

    def test_the_grade_entry_opens_nolgia_grade(self):
        desk = self.desktop(**{"NOLGIA Grade": (480, 80, 1340, 840)})
        self.win.fire("CanGrade")
        grade = self.fusion.UIManager.windows["com.nolgia.resolve.grade"]
        self.assertTrue(grade.shown)
        self.assertEqual(desk.front, "NOLGIA Grade")
        self.assertIn("What NOLGIA can do here: Grade: looks and correction opened NOLGIA Grade.", self.lines)

    def test_the_lut_menu_entry_adds_every_look_to_the_lut_list(self):
        from nolgia_resolve.grading import library, looks

        self.desktop()
        luts = tempfile.mkdtemp(prefix="nolgia-luts-")
        self.addCleanup(shutil.rmtree, luts, True)
        resolve = self.controller.ops.resolve
        with mock.patch.dict("os.environ", {"NOLGIA_LUT_DIR": luts}):
            self.win.fire("CanLutMenu")
        grade = self.fusion.UIManager.windows["com.nolgia.resolve.grade"]
        self.assertTrue(grade.shown, "NOLGIA Grade opens to say how it went")
        status = grade.Find("GradeStatus").Text
        self.assertTrue(status.startswith("Added %d looks" % len(looks.LOOKS)), status)
        for look in looks.LOOKS:
            cube = os.path.join(luts, library.SUBFOLDER, looks.file_name(look, "dwg"))
            self.assertTrue(os.path.isfile(cube), cube)
        self.assertGreater(resolve.pm.current.lut_refreshes, 0, "Resolve's LUT list was read again")
        self.assertIn("What NOLGIA can do here: Add looks to the LUT menu: " + status, self.lines)

    def test_a_request_entry_puts_its_request_in_the_box_and_sends_nothing(self):
        self.sign_in()
        self.win.fire("CanSendOut")
        self.assertEqual(self.item("Box").PlainText, cando.BY_ID["CanSendOut"].text)
        self.assertTrue(self.item("Box").__dict__.get("focused"), "the keyboard goes to the box")
        self.assertIn("What NOLGIA can do here: Send to NOLGIA put its request in the chat box.", self.lines)
        self.win.fire("CanBringIn")
        self.assertEqual(self.item("Box").PlainText, cando.BY_ID["CanBringIn"].text, "its own request is replaced")
        self.panel._put_in_box("Then make the timeline 4K")
        self.win.fire("CanCards")
        self.assertEqual(self.item("Box").PlainText, "Then make the timeline 4K\n" + cando.BY_ID["CanCards"].text,
                         "what the person typed stays")
        self.ticks_for(0.3)
        state = support.call(self.server, "GET", "/mock/state", token=None)[1]
        self.assertEqual(state.get("agent_submits") or [], [], "nothing is sent without Send")
        self.assertFalse(self.controller.chat.busy)

    def test_a_late_click_on_the_list_does_nothing(self):
        self.disp.tick(panel_module.TIMER_ID)
        self.held_up()
        self.win.fire("CanGrade")
        self.assertNotIn("com.nolgia.resolve.grade", self.fusion.UIManager.windows)
        self.assertIn("Ignored a click on Grade: looks and correction: it waited while DaVinci Resolve was busy.",
                      self.lines)

    def test_nolgia_chosen_again_brings_an_open_grade_window_back_too_but_never_a_closed_one(self):
        import nolgia_resolve

        desk = self.desktop(**{"NOLGIA": (120, 60, 560, 920), "NOLGIA Grade": (480, 80, 1340, 840)})
        self.win.Show()
        self.win.fire("Grade")
        grade = self.fusion.UIManager.windows["com.nolgia.resolve.grade"]
        grade.minimized = True
        desk.windows["NOLGIA Grade"]["rect"] = (-9000, 5000, -8140, 5760)
        nolgia_resolve.open_window(None, self.fusion, self.bmd)
        self.assertFalse(grade.minimized)
        self.assertEqual(desk.windows["NOLGIA Grade"]["rect"], (0, 280, 860, 1040))
        self.assertEqual(desk.front, "NOLGIA", "the NOLGIA window comes last, with the keyboard")
        grade.Hide()
        desk.windows["NOLGIA Grade"]["visible"] = False
        nolgia_resolve.open_window(None, self.fusion, self.bmd)
        self.assertFalse(grade.shown, "a closed Grade window stays closed")

    def test_a_request_comes_back_without_taking_the_keyboard(self):
        desk = self.desktop(**{"NOLGIA request": (-4000, -4000, -3320, -3700)})
        self.sign_in()
        self.controller.set_setting("ask_before_run", True)
        self.command("run", {"code": "result = 1"})
        self.tick_until(lambda: self.panel.request_shown is not None)
        self.assertEqual(desk.windows["NOLGIA request"]["rect"], (0, 0, 680, 300))
        self.assertIsNone(desk.front)

    def test_close_window_from_run_code(self):
        self.sign_in()
        cid = self.command("run", {"code": "import nolgia_resolve\nresult = nolgia_resolve.close_window()"})
        self.tick_until(lambda: self.disp.exited)
        self.assertEqual(self.status_of(cid)["status"], "succeeded")
        self.assertIs(self.status_of(cid)["result"]["value"], True)
        self.assertIsNone(self.controller.worker)


if __name__ == "__main__":
    unittest.main()
