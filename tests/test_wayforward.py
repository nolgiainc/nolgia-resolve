# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Every failure in the NOLGIA window says one plain sentence and offers at
most one button that fits (NOL-2291). Which sentence and which button is one
function, wayforward.way_forward(), with a test for each row it decides; the
window shows what it returns, in the places of the design pass (NOL-2876):
the top line with the Failed sign for an ended sign-in, the note above the box
for the chat. An ended sign-in returns to Sign in and keeps the chat and the
switches as they were."""

import re
import shutil
import tempfile
import time
import unittest
from unittest import mock

import support
import fake_resolve as fake
import fake_ui

from nolgia_resolve import panel as panel_module
from nolgia_resolve import signs, style, wayforward
from nolgia_resolve.core.api import ApiClient, ApiError, NetworkError, Unauthorized
from nolgia_resolve.core.auth import Token
from nolgia_resolve.core import chat as chat_module
from nolgia_resolve.core.chat import AgentChat
from nolgia_resolve.runtime import Controller, LoginState, WindowChat
from nolgia_resolve.settings import Settings

OFFLINE = NetworkError("[Errno 11001] getaddrinfo failed")
# The ended sign-in in the design pass's words (NOL-2876), the same as the Adobe plugin's (nolgia-adobe main).
REFUSED = "NOLGIA did not accept your sign in. Sign in again."
RAN_OUT = "Your NOLGIA sign in expired. Sign in again."


class Decision(unittest.TestCase):
    """One row of the audit each: the case, what failed, the sentence and the button."""

    ROWS = [
        ("a sign-in NOLGIA refused, found by the connection", wayforward.SIGN_IN_ENDED, REFUSED, REFUSED, "Sign in"),
        ("a sign-in NOLGIA refused, found by the chat", wayforward.SIGN_IN_ENDED, chat_module.SIGN_IN_REFUSED, REFUSED,
         "Sign in"),
        ("a sign-in that ran out before connecting", wayforward.SIGN_IN_ENDED, None, RAN_OUT, "Sign in"),
        ("a sign-in that ended for another reason", wayforward.SIGN_IN_ENDED, "refused", REFUSED, "Sign in"),
        ("the chat did not load, offline", wayforward.CHAT_LOAD, OFFLINE,
         "NOLGIA could not be reached (this computer is not online), so the chat did not load.", "Try again"),
        ("the chat did not load, a server error", wayforward.CHAT_LOAD, ApiError(503, "Service Unavailable"),
         "NOLGIA could not answer just now, so the chat did not load.", "Try again"),
        ("the chat did not load, too many requests", wayforward.CHAT_LOAD, ApiError(429, "Too Many Requests"),
         "NOLGIA could not answer just now, so the chat did not load.", "Try again"),
        ("the chat did not load, refused", wayforward.CHAT_LOAD, ApiError(403, "Forbidden", "no access"),
         "NOLGIA did not load the chat.", "Try again"),
        ("the chat did not load, a bug", wayforward.CHAT_LOAD, RuntimeError("boom"),
         "The chat did not load.", "Try again"),
        ("a reply could not be read, offline", wayforward.CHAT_REPLY, OFFLINE,
         "NOLGIA could not be reached (this computer is not online), and the reply shows here once the "
         "connection is back.", None),
        ("a reply could not be read, a server error", wayforward.CHAT_REPLY, ApiError(502, "Bad Gateway"),
         "NOLGIA could not answer just now, and the reply shows here once it does.", None),
        ("a reply could not be read, refused", wayforward.CHAT_REPLY, ApiError(403, "Forbidden"),
         "NOLGIA did not hand over the reply just now, and the window keeps asking for it.", None),
        ("a reply could not be read, a bug", wayforward.CHAT_REPLY, RuntimeError("boom"),
         "The reply could not be read just now, and the window keeps asking for it.", None),
        ("a message on its way when the sign-in ended", wayforward.SEND_SIGN_IN_ENDED, None,
         "The message was not sent because the sign in ended. Signing in again puts it back in the box.", "Sign in"),
    ]

    def test_each_row(self):
        for name, case, err, text, button in self.ROWS:
            with self.subTest(name):
                way = wayforward.way_forward(case, err)
                self.assertEqual(way["text"], text)
                self.assertEqual(way["button"], button)

    def test_what_each_button_does(self):
        self.assertEqual(wayforward.way_forward(wayforward.SIGN_IN_ENDED)["do"], wayforward.DO_SIGN_IN)
        self.assertEqual(wayforward.way_forward(wayforward.SEND_SIGN_IN_ENDED)["do"], wayforward.DO_SIGN_IN)
        self.assertEqual(wayforward.way_forward(wayforward.CHAT_LOAD, OFFLINE)["do"], wayforward.DO_READ_CHAT_AGAIN)
        self.assertIsNone(wayforward.way_forward(wayforward.CHAT_REPLY, OFFLINE)["do"])

    def test_the_network_s_reason_in_plain_words(self):
        for reason, words in [
            ("[Errno -2] Name or service not known", "this computer is not online"),
            ("[Errno 8] nodename nor servname provided, or not known", "this computer is not online"),
            ("[Errno 101] Network is unreachable", "this computer is not online"),
            ("timed out", "no answer in time"),
            ("[WinError 10061] No connection could be made because the target machine actively refused it",
             "the connection was refused"),
            ("[Errno 104] Connection reset by peer", "the connection broke"),
            ("Remote end closed connection without response", "the connection broke"),
            ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "the secure connection could not be checked"),
        ]:
            with self.subTest(reason):
                self.assertEqual(wayforward.way_forward(wayforward.CHAT_LOAD, NetworkError(reason))["text"],
                                 "NOLGIA could not be reached (%s), so the chat did not load." % words)
        # A reason it has no plain words for is left out, never shown raw.
        self.assertEqual(wayforward.way_forward(wayforward.CHAT_LOAD, NetworkError("[Errno 99] odd_thing"))["text"],
                         "NOLGIA could not be reached, so the chat did not load.")

    def test_every_sentence_is_plain(self):
        reasons = [OFFLINE, NetworkError("timed out"), NetworkError("strange"), ApiError(500, "x"),
                   ApiError(503, "Service Unavailable"), ApiError(429, "Too Many Requests"),
                   ApiError(404, "Not Found", "no_such_field"), Unauthorized(401, "Unauthorized"), ValueError("v")]
        answers = []
        for case in (wayforward.CHAT_LOAD, wayforward.CHAT_REPLY):
            answers += [wayforward.way_forward(case, err) for err in reasons]
        for way in answers:
            text = way["text"]
            with self.subTest(text):
                self.assertTrue(text.endswith("."), text)
                self.assertIsNone(re.search(r"[.!?;]\s", text), "one sentence")
                self.assertIsNone(re.search(r"\b(you|your|yours)\b", text, re.IGNORECASE), "no pronoun")
                self.assertIsNone(re.search(r"\d", text), "no status number: the log keeps it")
                for word in ("API", "HTTP", "_", "Errno", "colour", " - ", chr(0x2014), chr(0x2013)):
                    self.assertNotIn(word, text)
                self.assertNotIn("Nolgia", text)
                self.assertIn(way["button"], (None, wayforward.TRY_AGAIN, wayforward.SIGN_IN))

    def test_the_ended_sign_in_speaks_as_the_design_pass_and_the_adobe_plugin(self):
        # The design pass's top line takes the Failed sign for a sentence that says to sign in again.
        for found_by in (REFUSED, None, Unauthorized(401, "Unauthorized")):
            with self.subTest(found_by):
                way = wayforward.way_forward(wayforward.SIGN_IN_ENDED, found_by)
                self.assertIn(way["text"], (REFUSED, RAN_OUT))
                self.assertTrue(panel_module._refused(way["text"]))
                self.assertEqual((way["button"], way["do"]), ("Sign in", wayforward.DO_SIGN_IN))

    def test_an_unknown_case_is_refused(self):
        with self.assertRaises(ValueError):
            wayforward.way_forward("something_else")


class ErrorText(unittest.TestCase):
    """WindowChat says a failure with core/chat.py's _error_text and keeps which failure it said. The core's is a
    static method: WindowChat._error_text stays one, so a call on the class still works."""

    def test_on_the_class_it_is_the_core_s_static_method(self):
        for err in (OFFLINE, ApiError(503, "Service Unavailable"), ValueError("v")):
            with self.subTest(err):
                self.assertEqual(WindowChat._error_text(err), AgentChat._error_text(err))
        self.assertIsInstance(WindowChat.__dict__.get("_error_text", AgentChat.__dict__["_error_text"]),
                              staticmethod)

    def test_on_a_chat_it_says_the_same_and_keeps_the_failure(self):
        class Owner(object):
            def log(self, text):
                pass

            def bump(self):
                pass

        chat = WindowChat(Owner(), threaded=False)
        err = ApiError(503, "Service Unavailable")
        self.assertEqual(chat._error_text(err), AgentChat._error_text(err))
        self.assertEqual(type(chat)._error_text(err), AgentChat._error_text(err))
        self.assertIs(chat._failure[1], err)


class Window(unittest.TestCase):
    """The NOLGIA window shows what way_forward() returns, against the mock API
    and a stand-in UIManager."""

    def setUp(self):
        self.server = support.start_mock(poll_wait_seconds=2, device_interval=1, auto_approve_after=1)
        self.tmp = tempfile.mkdtemp(prefix="nolgia-way-")
        self.env = {"NOLGIA_API_URL": self.server.base_url, "NOLGIA_CONFIG_DIR": self.tmp,
                    "NOLGIA_INSTANCE_ID": "resolve-unit-1", "NOLGIA_KEEPER": "0"}
        self.lines = []
        self.opened = []
        self.open_window()

    def open_window(self):
        self.fusion, self.bmd = fake_ui.Fusion(), fake_ui.Bmd()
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

    def top_line(self):
        """The top line's sign and word, and the detail under it (panel.connection())."""
        sign, word, detail, _tip = panel_module.connection(self.controller)
        return sign, word, detail

    def tick_until(self, predicate, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            self.disp.tick(panel_module.TIMER_ID)
            if predicate():
                return
            time.sleep(0.02)
        self.fail("timed out; status: %s; chat: %s" % (self.controller.status_line(), self.controller.chat.view()))

    def sign_in(self):
        self.win.fire("SignIn")
        self.tick_until(lambda: self.controller.connected and self.controller.worker.state == "connected"
                        and self.controller.chat.loaded)

    def type_and_send(self, text):
        self.item("Box").PlainText = text
        self.win.fire("Box", "TextChanged")
        self.win.fire("Send")

    def agent_submits(self):
        return support.call(self.server, "GET", "/mock/state", token=None)[1]["agent_submits"]

    def reply(self, content):
        status, data = support.call(self.server, "POST", "/mock/agent/reply", {"content": content}, token=None)
        self.assertIn(status, (200, 204), data)

    def a_chat_with_a_reply(self):
        self.sign_in()
        self.type_and_send("First")
        self.tick_until(lambda: self.agent_submits())
        self.reply("First reply")
        self.tick_until(lambda: "First reply" in self.item("Thread").HTML)

    def test_a_chat_that_did_not_load_offers_try_again_which_reads_it_again(self):
        self.a_chat_with_a_reply()
        self.controller.shutdown(wait=5)
        # The window opens again while NOLGIA cannot be reached: the remembered chat does not load.
        self.open_window()
        with mock.patch.object(ApiClient, "get_agent_session", side_effect=OFFLINE):
            self.controller.connect()
            self.tick_until(lambda: self.visible("ChatNotice"))
        way = wayforward.way_forward(wayforward.CHAT_LOAD, OFFLINE)
        self.assertEqual(self.item("ChatNotice").Text, way["text"])
        self.assertTrue(self.visible("ChatAction"))
        self.assertEqual(self.item("ChatAction").Text, "Try again")
        # The design pass's place: the note above the box, its quiet button under it; Send stays the one filled one.
        self.assertEqual(self.item("ChatAction").StyleSheet, style.QUIET_BUTTON)
        self.assertNotIn("First reply", self.item("Thread").HTML)
        # Back online, Try again reads the chat again (reads only, nothing is sent).
        self.win.fire("ChatAction")
        self.tick_until(lambda: "First reply" in self.item("Thread").HTML and not self.visible("ChatNotice"))
        self.assertFalse(self.visible("ChatAction"))
        self.assertEqual(len(self.agent_submits()), 1)

    def test_a_reply_that_cannot_be_read_says_it_comes_by_itself_with_no_button(self):
        self.sign_in()
        self.type_and_send("Make a rough cut")
        self.tick_until(lambda: self.agent_submits())
        with mock.patch.object(ApiClient, "get_agent_message", side_effect=OFFLINE), \
                mock.patch.object(ApiClient, "list_agent_messages", side_effect=OFFLINE):
            self.tick_until(lambda: self.visible("ChatNotice"))
            self.assertEqual(self.item("ChatNotice").Text, wayforward.way_forward(wayforward.CHAT_REPLY, OFFLINE)["text"])
            self.assertFalse(self.visible("ChatAction"))
        self.reply("Done")
        self.tick_until(lambda: "Done" in self.item("Thread").HTML and not self.visible("ChatNotice"))

    def test_a_status_number_stays_out_of_the_note_and_in_the_log(self):
        self.a_chat_with_a_reply()
        self.controller.shutdown(wait=5)
        self.open_window()
        with mock.patch.object(ApiClient, "get_agent_session", side_effect=ApiError(503, "Service Unavailable")):
            self.controller.connect()
            self.tick_until(lambda: self.visible("ChatNotice"))
        self.assertEqual(self.item("ChatNotice").Text, "NOLGIA could not answer just now, so the chat did not load.")
        self.assertEqual(self.item("ChatAction").Text, "Try again")
        self.assertTrue(any("503" in line for line in self.lines), self.lines)
        # A reply that cannot be read: the number goes to the log once, not on every read.
        self.win.fire("ChatAction")
        self.tick_until(lambda: "First reply" in self.item("Thread").HTML and not self.visible("ChatNotice"))
        self.type_and_send("Make a rough cut")
        self.tick_until(lambda: len(self.agent_submits()) == 2)
        failing = ApiError(502, "Bad Gateway")
        with mock.patch.object(ApiClient, "get_agent_message", side_effect=failing), \
                mock.patch.object(ApiClient, "list_agent_messages", side_effect=failing):
            self.tick_until(lambda: self.visible("ChatNotice"))
            for _ in range(3):
                self.controller.chat.tick()
                self.tick_until(lambda: True)
                time.sleep(0.2)
            self.assertEqual(self.item("ChatNotice").Text,
                             "NOLGIA could not answer just now, and the reply shows here once it does.")
            self.assertFalse(self.visible("ChatAction"))
        said = [line for line in self.lines if "502" in line]
        self.assertEqual(said, ["Chat: a reply could not be read (NOLGIA answered 502: Bad Gateway)."])
        self.reply("Done")
        self.tick_until(lambda: "Done" in self.item("Thread").HTML and not self.visible("ChatNotice"))

    def test_an_ended_sign_in_returns_to_sign_in_and_keeps_the_chat_and_the_switches(self):
        self.a_chat_with_a_reply()
        self.item("AskBeforeRun").Checked = True
        self.win.fire("AskBeforeRun")
        # NOLGIA stops taking the sign in (revoked on nolgia.ai, or ran out).
        token = Settings(self.tmp)["token"]
        with self.server.state.cond:
            self.server.state.tokens.pop(token)
        self.tick_until(lambda: self.visible("SignIn") and self.controller.worker is None)
        # The top line: the Failed sign and word, the sentence under it, Sign in beside it. The connection or the
        # chat may find it first; both say NOLGIA refused it, never why (a 401 does not say).
        self.assertEqual(self.top_line(), (signs.FAILED, "Failed", REFUSED))
        self.assertEqual(self.item("Status").Text, REFUSED)
        self.assertEqual(self.item("Connection").Text, signs.line_html(signs.FAILED, "Failed"))
        self.assertEqual(self.item("SignIn").Text, "Sign in")
        saved = Settings(self.tmp)
        self.assertTrue(saved["ask_before_run"])
        self.assertTrue(saved["allow_agent"])
        # Signing in again goes on where the window was: Connected, the same chat, the same switches.
        self.sign_in()
        self.tick_until(lambda: self.visible("Thread") and any(
            row["text"] == "First reply" for row in self.controller.chat.view()["rows"]))
        self.assertEqual(self.top_line()[:2], (signs.CONNECTED, "Connected"))
        self.assertEqual(self.item("Pause").Text, "Pause")
        self.assertTrue(self.item("AskBeforeRun").Checked)
        self.assertTrue(self.item("AllowAgent").Checked)
        self.assertNotIn(self.item("Status").Text, (REFUSED, RAN_OUT))

    def test_an_ended_sign_in_seen_by_the_chat_says_the_same_and_keeps_the_message(self):
        self.sign_in()
        with mock.patch.object(ApiClient, "submit_agent_message", side_effect=Unauthorized(401, "Unauthorized")):
            self.type_and_send("Cut the intro to ten seconds")
            self.tick_until(lambda: self.visible("SignIn") and self.controller.worker is None)
        self.assertEqual(self.top_line(), (signs.FAILED, "Failed", REFUSED))
        self.assertEqual(self.item("Status").Text, REFUSED)
        self.assertFalse(self.visible("Box"))
        self.assertFalse(self.visible("ChatNotice"))
        # The request line (NOL-2875) says what happened to the message and points to Sign in, not to the note and
        # the box, which are hidden until then.
        said = ("Failed: the message was not sent because the sign in ended. Signing in again puts it back in "
                "the box.")
        self.tick_until(lambda: self.controller.progress.line()["text"] == said)
        self.assertTrue(self.visible("Request"))
        self.assertIn("the sign in ended", self.item("Request").Text)
        self.sign_in()
        self.tick_until(lambda: self.visible("Box") and self.item("Box").PlainText == "Cut the intro to ten seconds")
        self.assertEqual(self.controller.progress.line()["text"], said)
        self.assertFalse(self.visible("ChatNotice"))

    def test_a_reply_under_way_when_the_sign_in_ended_goes_on_after_signing_in_again(self):
        self.sign_in()
        self.type_and_send("Make a rough cut")
        self.tick_until(lambda: self.agent_submits())
        self.tick_until(lambda: (self.controller.progress.line() or {}).get("state") == "working")
        token = Settings(self.tmp)["token"]
        with self.server.state.cond:
            self.server.state.tokens.pop(token)
        self.tick_until(lambda: self.visible("SignIn") and self.controller.worker is None)
        # Not "Stopped: the chat changed": the chat is the same one, and the reply goes on on NOLGIA.
        self.assertEqual(self.controller.progress.line()["state"], "working")
        self.sign_in()
        self.reply("Done")
        self.tick_until(lambda: "Done" in self.item("Thread").HTML
                        and self.controller.progress.line()["state"] == "finished")

    def test_a_look_between_the_send_ending_and_the_sign_in_ending_is_set_right(self):
        # The chat thread sets sending off a moment before it says the sign-in ended: a look in between
        # takes the message as refused; the next look, with the message kept for the box, says why.
        from nolgia_resolve import progress as progress_module
        progress = progress_module.Progress()
        progress.chat_sent("Cut the intro")
        progress.watch_chat({"loaded": True, "kept_for_sign_in": False}, [], False)
        self.assertEqual(progress.line()["state"], "failed")
        self.assertIn("note below", progress.line()["text"])
        progress.watch_chat({"loaded": False, "kept_for_sign_in": True}, [], False)
        self.assertEqual(progress.line()["text"], "Failed: the message was not sent because the sign in ended. "
                                                  "Signing in again puts it back in the box.")

    def test_a_sign_in_that_ran_out_keeps_its_sentence_when_a_refusal_comes_after_it(self):
        self.sign_in()
        self.controller.auth_failed(REFUSED)       # the chat found it
        self.controller.tick()
        self.assertEqual(self.controller.message, REFUSED)
        self.controller.message = RAN_OUT          # its own end time passed (connect() says so)
        self.controller._auth_failed(REFUSED)      # then the connection's refusal, a moment later
        self.assertEqual(self.controller.message, RAN_OUT, "the first sentence stays")

    def test_a_sign_in_that_ran_out_before_connecting_says_the_same(self):
        Settings(self.tmp).update(token="nol_old", token_api_url=self.server.base_url, token_expires_at=1.0,
                                  connected=True)
        self.controller.shutdown(wait=5)
        self.open_window()
        self.assertFalse(self.controller.connect())
        self.panel.refresh(force=True)
        self.assertEqual(self.top_line(), (signs.FAILED, "Failed", RAN_OUT))
        self.assertEqual(self.item("Status").Text, RAN_OUT)
        self.assertTrue(self.visible("SignIn"))

    def test_paused_stays_paused_after_signing_in_again_when_it_was_paused(self):
        # Paused, then the chat (still reading a reply) finds the sign-in ended.
        Settings(self.tmp).update(token="nol_old", token_api_url=self.server.base_url, connected=False)
        self.controller.shutdown(wait=5)
        self.open_window()
        self.controller.auth_failed(REFUSED)
        self.controller.tick()
        self.assertFalse(self.controller.signed_in)
        self.assertEqual(self.controller.status_line(), REFUSED)
        self.assertEqual(self.top_line(), (signs.FAILED, "Failed", REFUSED))
        state = LoginState(None)
        self.controller.login = state
        self.controller._signed_in(state, Token("nol_new", None, "test@nolgia.ai"), self.server.base_url)
        self.assertTrue(self.controller.signed_in)
        self.assertIsNone(self.controller.worker)
        self.assertEqual(self.controller.status_line(),
                         "Paused. Click Resume to let NOLGIA work in this DaVinci Resolve.")
        self.panel.refresh(force=True)
        self.assertEqual(self.top_line()[:2], (signs.PAUSED, "Paused"))
        self.assertEqual(self.item("Pause").Text, "Resume")

if __name__ == "__main__":
    unittest.main()
