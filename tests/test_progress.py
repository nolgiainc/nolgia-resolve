# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The request line and Details (NOL-2875): a person's request (a chat turn,
a Grade window click, a burst from an agent outside the window) shows one
clear state, its steps grouped under it, and a failed step is never hidden.

First progress.py on its own with a stand-in clock, then the NOLGIA window
against the mock API and a stand-in UIManager."""

import shutil
import tempfile
import time
import unittest

import support
import fake_resolve as fake
import fake_ui

from nolgia_resolve import panel as panel_module
from nolgia_resolve import progress as P
from nolgia_resolve.runtime import Controller


class Clock(object):
    def __init__(self, at=1000.0):
        self.at = at

    def __call__(self):
        return self.at

    def go(self, seconds):
        self.at += seconds


def user(row_id, text):
    return {"id": row_id, "role": "user", "content": text, "status": "complete"}


def agent(row_id, asked, status="pending", content="", **extra):
    row = {"id": row_id, "role": "agent", "content": content, "status": status, "user_message_id": asked}
    row.update(extra)
    return row


WORKING_VIEW = {"working": "NOLGIA Agent is working. What it does in DaVinci Resolve shows in Activity below."}


class ProgressTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.p = P.Progress(clock=self.clock)
        self.activity = P.TrackedActivity(self.p)

    def line(self):
        return self.p.line()["text"]

    def send(self, text="Grade the timeline warm", reply_id="a-1", user_id="u-1"):
        self.p.chat_sent(text)
        self.p.watch_chat({"working": "Sending..."}, [], True)
        rows = [user(user_id, text), agent(reply_id, user_id)]
        self.p.watch_chat(WORKING_VIEW, rows, False)
        return rows

    def settle(self, rows, reply_id="a-1", **fields):
        rows = [dict(r, **fields) if r["id"] == reply_id else r for r in rows]
        self.p.watch_chat({"working": None}, rows, False)
        return rows

    def test_a_chat_turn_with_three_steps_moves_from_working_to_finished(self):
        self.assertIsNone(self.p.line())
        self.p.chat_sent("Grade the timeline warm")
        self.p.watch_chat({"working": "Sending..."}, [], True)
        self.assertEqual(self.line(), "Working for 0:00: sending your message.")
        rows = [user("u-1", "Grade the timeline warm"), agent("a-1", "u-1")]
        self.p.watch_chat(WORKING_VIEW, rows, False)
        self.clock.go(4)
        self.assertEqual(self.line(), "Working for 0:04: NOLGIA Agent is working out what to do.")
        results = {"c1": ("grade", {"clips": [{}] * 12}), "c2": ("preview", {"frame": 24}),
                   "c3": ("export", {"filename": "warm.mp4"})}
        for n, (command_id, (kind, result)) in enumerate(sorted(results.items())):
            self.activity.add(command_id, kind, "agent")
            self.activity.update(command_id, "running")
            self.clock.go(10)
            self.assertEqual(self.line(), "Working for 0:%02d: step %d, %s." % (14 + 10 * n, n + 1, P.DOING[kind]))
            self.p.step_done(command_id, kind, result)
            self.activity.update(command_id, "succeeded")
        self.assertEqual(self.line(), "Working for 0:34: 3 steps done, NOLGIA Agent is on the next one.")
        self.settle(rows, status="complete", content="I graded the **12 clips** warm and exported warm.mp4.\n\n"
                                                      "- Teal and Orange at 60%\n- 2383 print")
        line = self.p.line()
        self.assertEqual(line["state"], P.FINISHED)
        self.assertEqual(line["text"], "Finished: I graded the 12 clips warm and exported warm.mp4.")
        self.assertEqual(line["title"], "Grade the timeline warm")
        self.assertFalse(self.p.busy())
        details = self.p.details()
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["word"], "Finished")
        self.assertEqual([s["kind"] for s in details[0]["steps"]], ["grade", "preview", "export"])
        self.assertEqual([s["status"] for s in details[0]["steps"]], ["Done"] * 3)
        self.assertEqual([s["detail"] for s in details[0]["steps"]],
                         ["graded 12 clips", "made a preview still of frame 24", "exported warm.mp4"])
        self.assertTrue(details[0]["summary"].endswith("Took 0:34."), details[0]["summary"])

    def test_with_no_words_in_the_reply_the_summary_comes_from_the_steps(self):
        rows = self.send()
        for command_id, kind, result in (("c1", "grade", {"clips": [{}] * 12}), ("c2", "run", {}),
                                         ("c3", "run", {}), ("c4", "save", {})):
            self.activity.add(command_id, kind, "agent")
            self.p.step_done(command_id, kind, result)
            self.activity.update(command_id, "succeeded")
        self.settle(rows, status="complete", content="")
        self.assertEqual(self.line(), "Finished: graded 12 clips, ran code (2 times) and saved the project.")

    def test_a_failed_step_shows_on_the_line_while_the_request_goes_on_and_after(self):
        rows = self.send()
        self.activity.add("c1", "export", "agent")
        self.activity.update("c1", "running")
        self.activity.update("c1", "failed", "Traceback...\nDaVinci Resolve did not start rendering.")
        self.activity.add("c2", "preview", "agent")
        self.activity.update("c2", "running")
        self.assertEqual(self.line(), "Working for 0:00: step 2, making a preview still. The export failed "
                                      "(DaVinci Resolve did not start rendering). NOLGIA Agent got the error.")
        self.activity.update("c2", "succeeded")
        self.settle(rows, status="complete", content="The preview is ready; the export did not start.")
        line = self.p.line()
        self.assertEqual(line["state"], P.FINISHED)
        self.assertIn("The export failed (DaVinci Resolve did not start rendering).", line["text"])
        self.activity.add("c3", "export", "agent")  # after the turn: NOLGIA Agent's own burst
        self.activity.update("c3", "failed", "No timeline is open.")
        self.activity.add("c4", "export", "agent")
        self.activity.update("c4", "failed", "No timeline is open.")
        self.assertEqual(self.line(), "Failed: 2 steps failed, the newest: the export (No timeline is open). "
                                      "NOLGIA Agent got the error.")

    def test_a_failed_turn_says_what_failed_and_what_to_do(self):
        rows = self.send()
        self.settle(rows, status="failed", error="the pod restarted", error_code="timeout")
        self.assertEqual(self.line(), "Failed: NOLGIA Agent ran out of time on this one. the pod restarted "
                                      "Send the message again to try again.")
        rows = self.send("Again", reply_id="a-2", user_id="u-2")
        self.settle(rows, reply_id="a-2", status="failed", error_code="insufficient_credits")
        self.assertEqual(self.line(), "Failed: You are out of credits for NOLGIA Agent. Add credits on nolgia.ai "
                                      "to keep going.")

    def test_a_message_nolgia_did_not_take_fails_its_request(self):
        self.p.chat_sent("Grade it")
        self.p.watch_chat({"working": "Sending..."}, [], True)
        self.p.watch_chat({"working": None}, [], False)
        self.assertEqual(self.line(), "Failed: your message was not sent. It is back in the box, and the note "
                                      "below says why.")

    def test_a_turn_already_running_elsewhere_is_followed_not_mistaken_for_the_new_message(self):
        # The chat answered 409: a turn sent on nolgia.ai runs; core/chat.py follows its reply.
        self.p.chat_sent("Second thing")
        rows = [user("u-0", "First thing from the web"), agent("a-0", None)]
        self.p.watch_chat(WORKING_VIEW, rows, False)
        details = self.p.details()
        self.assertEqual([d["title"] for d in details], ["First thing from the web", "Second thing"])
        self.assertEqual([d["word"] for d in details], ["Working", "Failed"])
        self.assertEqual(self.p.line()["title"], "First thing from the web")

    def test_steps_before_a_found_turn_join_it(self):
        self.activity.add("c1", "info", "agent")
        self.activity.update("c1", "succeeded")
        rows = [user("u-9", "Make it moody"), agent("a-9", "u-9")]
        self.p.watch_chat(WORKING_VIEW, rows, False)
        details = self.p.details()
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["title"], "Make it moody")
        self.assertEqual([s["kind"] for s in details[0]["steps"]], ["info"])

    def test_a_question_waits_for_the_person_until_answered(self):
        rows = self.send()
        self.settle(rows, status="complete", content="Which look?",
                    question={"text": "Which look?", "options": [{"label": "Warm"}, {"label": "Cool"}]})
        self.assertEqual(self.line(), "Waiting for you: NOLGIA Agent asked a question. Pick an answer below or "
                                      "type one.")
        self.send("Warm", reply_id="a-2", user_id="u-2")
        self.assertEqual([d["word"] for d in self.p.details()], ["Working", "Answered"])

    def test_an_approval_waits_for_the_person_and_comes_first(self):
        self.activity.add("c1", "run", "user")
        self.activity.update("c1", "approval")
        self.p.chat_sent("Something else")
        # The same words as the Premiere plugin (NOL-2876): who asks, for what, and where to answer.
        self.assertEqual(self.line(), "Waiting for you: Your agent asks to run code in DaVinci Resolve. "
                                      "Answer it in the NOLGIA request window.")
        self.activity.update("c1", "running")
        self.assertEqual(self.p.line()["title"], "Something else")

    def test_stop_keeps_what_ran(self):
        rows = self.send()
        self.activity.add("c1", "grade", "agent")
        self.p.step_done("c1", "grade", {"changed": [1, 2]})
        self.activity.update("c1", "succeeded")
        self.settle(rows, status="interrupted")
        self.assertEqual(self.line(), "Stopped: what ran before that stays: set a look on 2 clips.")

    def test_outside_agent_commands_group_by_burst(self):
        for n in range(3):
            self.activity.add("o%d" % n, "run", "user")
            self.activity.update("o%d" % n, "running")
            self.assertEqual(self.line(), "Working for 0:%02d: step %d, running code." % (n * 5, n + 1))
            self.activity.update("o%d" % n, "succeeded")
            self.clock.go(5)
        self.assertEqual(self.line(), "Finished: ran code (3 times).")
        self.clock.go(P.BURST_GAP_SECONDS + 1)
        self.activity.add("o9", "save", "user")
        self.activity.update("o9", "succeeded")
        details = self.p.details()
        self.assertEqual([d["title"] for d in details], ["Outside agent", "Outside agent"])
        self.assertEqual([len(d["steps"]) for d in details], [1, 3])

    def test_a_grade_window_click_is_its_own_request(self):
        self.activity.add("local-1", "grade", "you")
        self.activity.update("local-1", "running", "Correct and grade")
        self.assertEqual(self.p.line()["title"], "Grade window: Correct and grade")
        self.assertEqual(self.line(), "Working for 0:00: step 1, grading clips.")
        self.activity.update("local-1", "succeeded", "Graded 12 clips in 40 s, Teal and Orange at 60%.")
        self.assertEqual(self.line(), "Finished: graded 12 clips in 40 s, Teal and Orange at 60%.")
        self.activity.add("local-2", "grade", "you")
        self.activity.update("local-2", "running", "Change look")
        self.activity.update("local-2", "failed", "There is no timeline open")
        self.assertEqual(self.line(), "Failed: There is no timeline open. Try again from the Grade window once "
                                      "that is fixed.")

    def test_a_grade_click_that_fails_during_a_chat_turn_shows_on_the_line(self):
        rows = self.send()
        self.activity.add("local-1", "grade", "you")
        self.activity.update("local-1", "running", "Change look")
        self.activity.update("local-1", "failed", "There is no timeline open")
        self.assertEqual(self.line(), "Working for 0:00: NOLGIA Agent is working out what to do. Also failed: "
                                      "Grade window: Change look: There is no timeline open. Try again from the "
                                      "Grade window once that is fixed.")
        self.clock.go(5)
        self.settle(rows, status="complete", content="Done.")
        self.assertEqual(self.line(), "Finished: Done.")  # the request that ended last
        self.assertEqual([d["word"] for d in self.p.details()], ["Failed", "Finished"])

    def test_details_keep_the_newest_steps(self):
        for n in range(30):
            self.activity.add("o%d" % n, "info", "user")
            self.activity.update("o%d" % n, "succeeded")
        details = self.p.details(steps_newest=20)
        self.assertEqual(details[0]["earlier"], 10)
        self.assertEqual(len(details[0]["steps"]), 20)

    def test_words(self):
        self.assertEqual(P.clock_text(5), "0:05")
        self.assertEqual(P.clock_text(3725), "1:02:05")
        self.assertEqual(P.reply_summary("Done.\n\nI exported the timeline to NOLGIA as warm.mp4. It is 2 s long."),
                         "Done. I exported the timeline to NOLGIA as warm.mp4.")
        self.assertEqual(P.reply_summary("## All set\n\nThe grade is on."), "All set. The grade is on.")
        self.assertEqual(len(P.reply_summary("word " * 80)), P.SUMMARY_CHARS)
        self.assertEqual(P.done_note("import_asset", {"imported": ["sunset"], "appended": {}}), "brought sunset in")
        self.assertEqual(P.done_note("import_asset", {"imported": ["x"], "applied_to": [1, 2, 3]}),
                         "applied a LUT to 3 clips")
        self.assertEqual(P.done_note("open", {"project": "Day 2"}), "opened Day 2")
        self.assertEqual(P.done_note("grade_fx", {"clips": [1]}), "set up effects on 1 clip")
        self.assertEqual(P.done_note("something_new", None), "")
        self.assertEqual(P._plain_working("Waking up NOLGIA Agent. This takes about a minute."),
                         "waking up NOLGIA Agent, this takes about a minute")


def mock(server, path, body):
    status, data = support.call(server, "POST", path, body, token=None)
    assert status in (200, 204), (status, data)
    return data


class RequestLineWindowTest(unittest.TestCase):
    """The NOLGIA window: a chat turn that sends three commands shows one
    request line moving from working to finished; Details is hidden until
    shown and then has the three steps under the request; a failing command
    shows failed on the line."""

    def setUp(self):
        self.server = support.start_mock(poll_wait_seconds=2, device_interval=1, auto_approve_after=1)
        self.tmp = tempfile.mkdtemp(prefix="nolgia-progress-")
        self.env = {"NOLGIA_API_URL": self.server.base_url, "NOLGIA_CONFIG_DIR": self.tmp,
                    "NOLGIA_INSTANCE_ID": "resolve-unit-2875"}
        self.fusion, self.bmd = fake_ui.Fusion(), fake_ui.Bmd()
        self.lines = []
        self.controller = Controller(fake.sample(), has_window=True, env=self.env, log=self.lines.append,
                                     open_url=lambda url: None)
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
        self.fail("timed out; line: %s" % self.controller.progress.line())

    def agent_command(self, kind, args=None):
        status, data = support.call(self.server, "POST", "/v1/bridge/commands",
                                    {"app": "resolve", "kind": kind, "args": args or {}, "timeout_seconds": 60},
                                    headers={"X-Nolgia-Surface": "hermes"})
        self.assertEqual(status, 201, data)
        return data["id"]

    def finished(self, command_id):
        return support.call(self.server, "GET", "/v1/bridge/commands/" + command_id)[1]["status"] in P.SETTLED

    def line(self):
        return self.item("Request").Text

    def test_a_chat_turn_with_three_commands_then_a_failing_one(self):
        self.assertFalse(self.visible("Request"), "no request yet, no line")
        self.assertFalse(self.visible("Details"), "Details is hidden until shown")
        self.assertEqual(self.item("DetailsButton").Text, "Show details")
        self.win.fire("SignIn")
        self.tick_until(lambda: self.controller.connected and self.controller.worker.state == "connected"
                        and self.controller.chat.loaded)
        self.item("Box").PlainText = "Read the project, run a check and save it."
        self.win.fire("Box", "TextChanged")
        self.win.fire("Send")
        self.tick_until(lambda: self.controller.chat.pending() and "NOLGIA Agent is working out" in self.line())
        self.assertTrue(self.visible("Request"))
        self.assertIn("Working</b>", self.line())
        self.assertIn(panel_module.REQUEST_SIGNS[P.WORKING][1], self.line())
        commands = [self.agent_command("info"), self.agent_command("run", {"code": "result = 6 * 7"}),
                    self.agent_command("save")]
        self.tick_until(lambda: all(self.finished(c) for c in commands))
        self.tick_until(lambda: "3 steps done" in self.line())
        mock(self.server, "/mock/agent/reply", {"content": "I read the project, checked it and saved it."})
        self.tick_until(lambda: "Finished</b>" in self.line())
        self.assertIn("I read the project, checked it and saved it.", self.line())
        self.assertIn(panel_module.REQUEST_SIGNS[P.FINISHED][1], self.line())
        self.assertFalse(self.visible("Details"))

        self.win.fire("DetailsButton")
        self.assertTrue(self.visible("Details"))
        self.assertEqual(self.item("DetailsButton").Text, "Hide details")
        tree = self.item("Details")
        self.assertEqual(tree.header, ["State", "What", "Detail", "Time"])
        self.assertEqual(len(tree.rows), 1)
        parent = tree.rows[0]
        self.assertEqual((parent.Text[0], parent.Text[1]), ("Finished", "Read the project, run a check and save it."))
        self.assertTrue(parent.Expanded)
        self.assertEqual([c.Text[1] for c in parent.children], ["info", "run", "save"])
        self.assertEqual([c.Text[0] for c in parent.children], ["Done"] * 3)
        self.assertEqual([c.Text[2] for c in parent.children], ["read the project", "ran code", "saved the project"])

        failing = self.agent_command("run", {"code": "raise RuntimeError('no clip under the playhead')"})
        self.tick_until(lambda: self.finished(failing))
        self.tick_until(lambda: "Failed</b>" in self.line())
        self.assertIn("Running code failed (RuntimeError: no clip under the playhead)", self.line())
        self.assertIn(panel_module.REQUEST_SIGNS[P.FAILED][1], self.line())
        self.tick_until(lambda: len(self.item("Details").rows) == 2)
        newest = self.item("Details").rows[0]
        self.assertEqual((newest.Text[1], newest.Text[0]), ("NOLGIA Agent", "Failed"))
        self.assertEqual([c.Text[0] for c in newest.children], ["Failed"])
        self.assertTrue(newest.Expanded)
        self.assertFalse(self.item("Details").rows[1].Expanded, "older requests start closed")

        # A request the person opened stays open when Details is drawn again.
        older = self.item("Details").rows[1]
        self.win.On["Details"].events["ItemExpanded"]({"item": older})
        self.win.fire("DetailsButton")
        self.win.fire("DetailsButton")
        self.assertTrue(self.item("Details").rows[1].Expanded)


if __name__ == "__main__":
    unittest.main()
