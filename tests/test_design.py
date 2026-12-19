# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The design pass on the NOLGIA windows (NOL-2876): the state signs, the top line with Settings folded under it,
the request line, the one filled button, NOLGIA Grade's two columns, the Preview's two lines, and that every control
on main before the pass is still there (none removed)."""

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import fake_ui

from nolgia_resolve import chatview, signs, style
from nolgia_resolve import panel as panel_module
from nolgia_resolve import progress as P

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

# Every control of the NOLGIA window, the request window, NOLGIA Grade and NOLGIA Preview on main before NOL-2876
# (663b240), read from their layouts. "Connected" was the switch Pause and Resume now are (both called connect and
# disconnect); every other one is still in the windows, folded under Settings or not.
MAIN_PANEL = ["SignIn", "OpenPage", "CancelSignIn", "SignOut", "Connected", "AllowAgent", "AskBeforeRun", "Review",
              "CanToggle", "Grade", "NewChat", "Thread", "ChatAction", "Box", "Stop", "OpenWeb", "Send",
              "DetailsButton", "KeyCatcher", "Pause", "Details", "Example0", "Example1", "Example2", "Option0",
              "Option1", "Option2", "Option3", "CanGrade", "CanLutMenu", "CanBringIn", "CanSendOut", "CanProject",
              "CanCards"]
MAIN_REQUEST = ["RequestCode", "RequestText", "RequestKeys", "Deny", "Approve"]
MAIN_GRADE = ["Looks", "RefreshPictures", "FollowStrength", "PreviewClip", "ImportLook", "ImportFolder", "RemoveLook",
              "MadeFor", "Folder", "AddFolder", "OpenPage", "Strength", "Camera", "FindCameras", "ClipCameras",
              "ClipCamera", "SetClipCamera", "Clips", "Gamma", "Hero", "RefPictures", "AddRef", "RemoveRef",
              "RefPath", "AddRefPath", "Correct", "Skin", "Apply", "LookOnly", "InstallAll"]
MAIN_PREVIEW = ["PreviewAgain"]
# What took the place of a control that went.
REPLACED = {"Connected": "Pause"}


def load_maker():
    spec = importlib.util.spec_from_file_location("make_signs", os.path.join(REPO, "tools", "make_signs.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ids(layout):
    return [e.props.get("ID") for e in layout.walk() if e.props.get("ID")]


class SignsTest(unittest.TestCase):
    def test_the_shipped_pictures_are_what_the_maker_draws(self):
        maker = load_maker()
        drawn = maker.signs()
        self.assertEqual(sorted(drawn), sorted(signs.NAMES))
        folder = os.path.join(REPO, "nolgia_resolve", "signs")
        for name in signs.NAMES:
            with open(os.path.join(folder, name + ".png"), "rb") as handle:
                shipped = maker.read_png(handle.read())
            self.assertEqual(shipped, (64, 64, maker.draw(drawn[name])), name)

    def test_one_shape_and_one_color_each(self):
        maker = load_maker()
        drawn = maker.signs()

        def colors(name):
            return [c for _shape, c in drawn[name]]

        self.assertEqual(colors("waiting"), ["#F2C14E"])
        self.assertEqual(colors("finished")[0], "#7BD88F")
        self.assertEqual(colors("failed")[0], "#FF7B72")
        self.assertEqual(colors("stopped"), ["#B4B4B4"])
        self.assertEqual(colors("answered"), ["#B4B4B4"], "the gray check")
        self.assertEqual(colors("connecting"), ["#7A7A80"], "the arrows, dim")
        for k in range(signs.TURNS):
            self.assertEqual(colors("working-%d" % k), ["#E6E6E6"], "Working is white, never Backlight Blue")
        self.assertNotIn(style.ACCENT, [c for layers in drawn.values() for _s, c in layers])
        self.assertEqual(signs.COLORS[signs.WAITING], "#F2C14E")
        self.assertEqual(signs.COLORS[signs.FINISHED], "#7BD88F")
        self.assertEqual(signs.COLORS[signs.FAILED], "#FF7B72")
        self.assertEqual(signs.COLORS[signs.STOPPED], "#B4B4B4")
        self.assertEqual(signs.COLORS[signs.WORKING], "#E6E6E6")

    def test_working_turns_through_four_pictures(self):
        seen = [signs.picture_name(signs.WORKING, k * signs.TURN_SECONDS + 0.01) for k in range(signs.TURNS + 1)]
        self.assertEqual(seen, ["working-0", "working-1", "working-2", "working-3", "working-0"])
        self.assertEqual(signs.picture_name(signs.WORKING), "working-0")
        self.assertEqual(signs.picture_name(signs.FAILED, 12.3), "failed")

    def test_pictures_come_from_a_folder_on_disk(self):
        for name in signs.NAMES:
            self.assertTrue(os.path.isfile(signs.path(name)), name)
        tag = signs.img(signs.FINISHED)
        self.assertTrue(tag.startswith('<img src="') and tag.endswith('width="13" height="13" align="middle">'), tag)


class ZippedSignsTest(unittest.TestCase):
    """The plugin runs from nolgia_resolve.zip: Qt reads a picture only from a file, so the signs are copied once
    into NOLGIA's config folder."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-signs-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_copied_out_of_the_zip(self):
        sys.path.insert(0, REPO)
        import build
        library = os.path.join(self.dir, "nolgia_resolve.zip")
        with open(library, "wb") as handle:
            handle.write(build.library_bytes())
        code = ("import os, sys; sys.path.insert(0, %r); os.environ['NOLGIA_CONFIG_DIR'] = %r\n"
                "from nolgia_resolve import signs\n"
                "print(signs.path('waiting'))\n" % (library, os.path.join(self.dir, "config")))
        import subprocess
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=self.dir,
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        path = out.stdout.strip()
        self.assertEqual(path, os.path.join(self.dir, "config", "signs", "waiting.png"))
        with open(path, "rb") as handle, open(os.path.join(REPO, "nolgia_resolve", "signs", "waiting.png"), "rb") as b:
            self.assertEqual(handle.read(), b.read())


class RequestLineTest(unittest.TestCase):
    def line(self, state, rest=": something."):
        return {"state": state, "word": P.WORDS[state], "rest": rest, "text": P.WORDS[state] + rest, "title": "t"}

    def test_each_state_its_sign_and_word(self):
        want = {P.WORKING: ("working-0.png", "#E6E6E6", "Working"),
                P.WAITING: ("waiting.png", "#F2C14E", "Waiting for you"),
                P.FINISHED: ("finished.png", "#7BD88F", "Finished"),
                P.FAILED: ("failed.png", "#FF7B72", "Failed"),
                P.STOPPED: ("stopped.png", "#B4B4B4", "Stopped"),
                P.ANSWERED: ("answered.png", "#B4B4B4", "Answered")}
        for state, (picture, color, word) in want.items():
            text = panel_module.request_html(self.line(state))
            self.assertIn(picture + '" width="13"', text, state)
            self.assertIn('<span style="color:%s"><b>%s</b></span>: something.' % (color, word), text, state)
            self.assertNotIn(style.ACCENT, text, "Backlight Blue is the main button's only")

    def test_working_turns_on_the_line(self):
        pictures = [panel_module.request_html(self.line(P.WORKING, " for 0:01: 1 step done."),
                                              k * signs.TURN_SECONDS + 0.01) for k in range(signs.TURNS)]
        self.assertEqual([("working-%d.png" % k) in p for k, p in enumerate(pictures)], [True] * signs.TURNS)
        self.assertEqual(len(set(pictures)), signs.TURNS)


class SettledByThePersonTest(unittest.TestCase):
    """A Deny, and an approval nobody gave in time, are no failures (NOL-2876, the same words as the Premiere plugin):
    the gray square with Denied or Not answered in time. A real failure stays red Failed."""

    def setUp(self):
        import test_progress
        self.p = P.Progress(clock=test_progress.Clock())
        self.activity = P.TrackedActivity(self.p)

    def ask(self, command_id, kind="run", caller="user"):
        self.activity.add(command_id, kind, caller)
        self.activity.update(command_id, "approval")

    def test_denied_is_gray(self):
        self.ask("c1")
        line = self.p.line()
        self.assertEqual(line["text"], "Waiting for you: Your agent asks to run code in DaVinci Resolve. "
                                       "Answer it in the NOLGIA request window.")
        self.assertIn("waiting.png", panel_module.request_html(line))
        self.activity.update("c1", "failed", P.DENIED_DETAIL)  # how core/mainthread.py ends a Deny
        line = self.p.line()
        self.assertEqual((line["state"], line["word"]), (P.STOPPED, "Denied"))
        self.assertEqual(line["text"], "Denied: you clicked Deny, so running code did not happen.")
        text = panel_module.request_html(line)
        self.assertIn("stopped.png", text)
        self.assertIn('<span style="color:#B4B4B4"><b>Denied</b></span>: you clicked Deny', text)
        details = self.p.details()
        self.assertEqual((details[0]["word"], details[0]["steps"][0]["status"]), ("Denied", "Denied"))
        self.assertEqual(panel_module.STEP_SIGNS[details[0]["steps"][0]["code"]], signs.STOPPED)

    def test_not_answered_in_time_is_gray(self):
        self.ask("c1", "dit", "agent")
        self.assertEqual(self.p.line()["text"], "Waiting for you: NOLGIA Agent asks to copy your cards. "
                                                "Answer it in the NOLGIA request window.")
        self.activity.update("c1", "failed", P.NOT_ANSWERED_DETAIL)
        line = self.p.line()
        self.assertEqual((line["state"], line["word"]), (P.STOPPED, "Not answered in time"))
        self.assertEqual(line["text"], "Not answered in time: copying camera media waited for your OK too long, "
                                       "so it did not happen.")
        self.assertIn("stopped.png", panel_module.request_html(line))
        self.assertEqual(self.p.details()[0]["steps"][0]["status"], "Not answered in time")

    def test_an_approval_that_expired_on_nolgia_is_not_answered_in_time(self):
        self.ask("c1", "open", "agent")
        self.assertIn("NOLGIA Agent asks to open another project.", self.p.line()["text"])
        self.activity.update("c1", "expired", "NOLGIA no longer has this command")
        self.assertEqual(self.p.line()["word"], "Not answered in time")

    def test_an_approved_step_that_expires_while_running_is_a_failure(self):
        self.ask("c1", "run", "agent")
        self.activity.update("c1", "running")  # approved
        self.activity.update("c1", "expired", "NOLGIA no longer has this command")
        line = self.p.line()
        self.assertEqual((line["state"], line["word"]), (P.FAILED, "Failed"))

    def test_a_real_failure_stays_red(self):
        self.ask("c1")
        self.activity.update("c1", "running")  # approved
        self.activity.update("c1", "failed", "RuntimeError: no clip under the playhead")
        line = self.p.line()
        self.assertEqual((line["state"], line["word"]), (P.FAILED, "Failed"))
        self.assertIn("failed.png", panel_module.request_html(line))
        self.assertIn('<span style="color:#FF7B72"><b>Failed</b></span>', panel_module.request_html(line))
        # A command that failed without asking: red too.
        self.activity.add("c2", "info", "user")
        self.activity.update("c2", "failed", "DaVinci Resolve raised")
        self.assertEqual(self.p.details()[0]["steps"][-1]["status"], "Failed")

    def test_a_deny_inside_a_chat_turn_is_said_gray(self):
        self.p.chat_sent("Check the project")
        self.ask("c1", "run", "agent")
        self.activity.update("c1", "failed", P.DENIED_DETAIL)
        text = self.p.line()["text"]
        self.assertTrue(text.startswith("Working for "), text)
        self.assertIn("You clicked Deny, so running code did not happen.", text)
        self.assertNotIn("failed", text)

    def test_a_step_called_off_says_stopped(self):
        self.activity.add("c1", "export", "user")
        self.activity.update("c1", "cancelled", "Stopped on NOLGIA")
        step = self.p.details()[0]["steps"][0]
        self.assertEqual(step["status"], "Stopped")
        self.assertEqual(panel_module.STEP_SIGNS[step["code"]], signs.STOPPED)

    def test_answered_is_the_gray_check(self):
        line = {"state": P.ANSWERED, "word": "Answered", "rest": ": you answered NOLGIA Agent's question.",
                "text": "", "title": ""}
        text = panel_module.request_html(line)
        self.assertIn("answered.png", text)
        self.assertIn('<span style="color:#B4B4B4"><b>Answered</b></span>', text)


class ConnectionTest(unittest.TestCase):
    """The top line's words, the same as the Premiere plugin's."""

    def controller(self, signed_in=True, worker=None, message="", login=None):
        class Ctl(object):
            pass

        ctl = Ctl()
        ctl.signed_in, ctl.worker, ctl.message, ctl.login = signed_in, worker, message, login
        ctl.status_line = lambda: "Enter code ABCD-EFGH in your browser to sign in."
        return ctl

    def worker(self, state, text="", stopping=False):
        class W(object):
            pass

        w = W()
        w.state, w.status_text, w.stopping = state, text, stopping
        return w

    def test_words_and_signs(self):
        from nolgia_resolve.core.worker import Status
        C = panel_module.connection
        refused = "NOLGIA did not accept your sign in. Sign in again."
        self.assertEqual(C(self.controller(login=object()))[:3],
                         (None, "Signing in", "Enter code ABCD-EFGH in your browser to sign in."))
        self.assertEqual(C(self.controller(False))[:2], (None, "Not signed in"))
        self.assertEqual(C(self.controller(False, message="Signed out."))[:3], (None, "Signed out", ""))
        self.assertEqual(C(self.controller(False, message=refused))[:3], (signs.FAILED, "Failed", refused))
        self.assertEqual(C(self.controller(True, self.worker(Status.SIGNED_OUT, refused)))[:3],
                         (signs.FAILED, "Failed", refused))
        self.assertEqual(C(self.controller(True, None)), (signs.PAUSED, "Paused", "", panel_module.PAUSED_TIP))
        self.assertEqual(C(self.controller(True, self.worker(Status.CONNECTED, stopping=True)))[:2],
                         (signs.PAUSED, "Pausing"))
        self.assertEqual(C(self.controller(True, self.worker(Status.CONNECTED))),
                         (signs.CONNECTED, "Connected", "", panel_module.CONNECTED_TIP))
        self.assertEqual(C(self.controller(True, self.worker(Status.CONNECTING)))[:3],
                         (signs.CONNECTING, "Connecting", ""))
        retry = "Could not reach NOLGIA. Trying again in 4 s."
        self.assertEqual(C(self.controller(True, self.worker(Status.RETRYING, retry)))[:3],
                         (signs.CONNECTING, "Connecting", retry))


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-design-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.env)))
        os.environ["NOLGIA_CONFIG_DIR"] = os.path.join(self.dir, "config")
        os.environ["NOLGIA_LUT_DIR"] = os.path.join(self.dir, "luts")
        os.makedirs(os.environ["NOLGIA_LUT_DIR"])
        self.fusion, self.bmd = fake_ui.Fusion(), fake_ui.Bmd()
        from nolgia_resolve.runtime import Controller
        import fake_resolve as fake
        self.panel = panel_module.Panel(None, self.fusion, self.bmd, controller=Controller(
            fake.sample(), has_window=True, env={"NOLGIA_CONFIG_DIR": os.environ["NOLGIA_CONFIG_DIR"]},
            log=lambda line: None, open_url=lambda url: None))
        self.addCleanup(self.panel.controller.shutdown, 5)
        self.win = self.panel.build()

    def test_every_control_on_main_is_still_there(self):
        def check(win, wanted):
            here = dict((e.props["ID"], e) for e in win.layout.walk() if e.props.get("ID"))
            for element_id in wanted:
                now = REPLACED.get(element_id, element_id)
                self.assertIn(now, here, element_id)
                if here[now].kind == "Button":  # a click still does what it did
                    slot = win.On._by_id.get(now)
                    self.assertTrue(slot is not None and slot.events.get("Clicked"), "%s has no handler" % now)
            return here

        self.assertNotIn("Connected", check(self.win, MAIN_PANEL))
        check(self.panel._build_request(), MAIN_REQUEST)
        grade = self.panel.grade_window()
        grade.show()
        check(grade.win, MAIN_GRADE)
        from nolgia_resolve.previewwin import PreviewWindow
        preview = PreviewWindow(grade)
        preview.build()
        check(preview.win, MAIN_PREVIEW)

    def test_the_top_line_and_settings(self):
        order = ids(self.win.layout)
        top = next(e for e in self.win.layout.walk() if e.kind == "HGroup")
        self.assertEqual([c.props.get("ID") for c in top.children if c.props.get("ID")],
                         ["Connection", "Account", "SignIn", "OpenPage", "CancelSignIn", "Pause", "Settings"])
        self.assertEqual(self.panel.items["Pause"].props["ToolTip"], panel_module.FOOTER)
        # Settings folds the three, right under the top line.
        self.assertEqual(order[order.index("CodeHint") + 1:order.index("CodeHint") + 4],
                         ["AllowAgent", "AskBeforeRun", "SignOut"])
        self.assertFalse(self.panel._settings_open)
        self.assertIn("settings-closed.png", self.panel.items["Settings"].props["Icon"]["File"])
        self.win.fire("Settings")
        self.assertTrue(self.panel._settings_open)
        self.assertIn("settings-open.png", self.panel.items["Settings"].props["Icon"]["File"])

    def test_one_filled_button_and_quiet_others(self):
        filled = [e.props["ID"] for e in self.win.layout.walk() if e.props.get("StyleSheet") == style.MAIN_BUTTON]
        self.assertEqual(sorted(filled), ["Send", "SignIn"], "Send signed in, Sign in signed out: never both")
        self.assertIn("background-color: #6CCFFF; color: #0A0D14", style.MAIN_BUTTON)
        for element_id in ("Pause", "Settings", "SignOut", "Stop", "Review", "OpenWeb", "DetailsButton", "NewChat"):
            self.assertEqual(self.panel.items[element_id].props["StyleSheet"], style.QUIET_BUTTON, element_id)
        self.assertEqual(self.panel.items["Box"].props["StyleSheet"], style.BOX_FRAME, "a neutral frame")
        # The request line holds its buttons: Stop while working, Show request while a request waits.
        line = next(e for e in self.win.layout.walk() if e.kind == "HGroup"
                    and any(c.props.get("ID") == "Request" for c in e.children))
        self.assertEqual(ids(line), ["Request", "Stop", "Review"])
        grade = self.panel.grade_window()
        grade.show()
        filled = [e.props["ID"] for e in grade.win.layout.walk() if e.props.get("StyleSheet") == style.MAIN_BUTTON]
        self.assertEqual(filled, ["Apply"])

    def test_request_window(self):
        request = self.panel._build_request()
        row = [e for e in request.layout.walk() if e.kind == "HGroup"][-1]
        self.assertEqual([c.props.get("ID") for c in row.children if c.props.get("ID")],
                         ["RequestKeys", "Deny", "Approve"], "Deny first, the action last")
        self.assertEqual(request.Find("RequestKeys").props["MinimumSize"], [1, 1], "buttons at a normal height")
        for bid in ("Deny", "Approve"):
            button = request.Find(bid)
            self.assertFalse(button.props["Default"] or button.props["AutoDefault"], "never the Return default")
            self.assertEqual(button.props["StyleSheet"], panel_module.REQUEST_OFF_STYLES[bid])
        self.assertEqual(panel_module.REQUEST_STYLES["Approve"], style.MAIN_BUTTON)
        self.assertNotIn(style.ACCENT, panel_module.REQUEST_STYLES["Deny"], "Deny is plain, never red")
        self.assertNotIn("#FF", panel_module.REQUEST_STYLES["Deny"].upper().replace("#FFF", ""))

    def test_grade_two_columns_in_work_order(self):
        grade = self.panel.grade_window()
        grade.show()
        columns = next(e for e in grade.win.layout.walk() if e.kind == "HGroup" and len(e.children) == 2
                       and all(c.kind == "VGroup" for c in e.children))
        left, right = (ids(c) for c in columns.children)
        for element_id in ("Clips", "Camera", "FindCameras", "ClipCameras", "ClipCamera", "SetClipCamera", "Correct",
                           "Skin", "Hero", "RefPictures", "AddRef", "RemoveRef", "RefPath", "AddRefPath", "Gamma"):
            self.assertIn(element_id, left, element_id)
        for element_id in ("PicturesFrom", "RefreshPictures", "Looks", "Strength", "FollowStrength", "PreviewClip",
                           "ImportLook", "ImportFolder", "RemoveLook", "MadeFor", "Folder", "AddFolder", "OpenPage"):
            self.assertIn(element_id, right, element_id)
        self.assertLess(right.index("Looks"), right.index("Strength"), "Strength right under the list")
        # Each camera button under its menu, the order of the work: Camera, Find, the list, Selected, Use.
        self.assertEqual([i for i in left if i in ("Camera", "FindCameras", "ClipCameras", "ClipCamera",
                                                    "SetClipCamera")],
                         ["Camera", "FindCameras", "ClipCameras", "ClipCamera", "SetClipCamera"])
        rows = [e for e in grade.win.layout.walk() if e.kind == "HGroup"]
        for button in ("FindCameras", "SetClipCamera"):
            row = next(r for r in rows if button in [c.props.get("ID") for c in r.children])
            self.assertFalse([c for c in row.children if c.kind == "ComboBox"], "%s shares no row with a menu" % button)
        self.assertLess(right.index("Strength"), right.index("ImportLook"), "your LUTs last")
        band = ids(grade.win.layout)[ids(grade.win.layout).index("GradeSign"):]
        self.assertEqual(band[:5], ["GradeSign", "GradeStatus", "InstallAll", "LookOnly", "Apply"])
        # The status's sign: a hint has none; a finding, a failure and work have theirs.
        self.assertTrue(grade.items["GradeSign"].Hidden)
        grade._status("Found the camera of 2 clips.", signs.FINISHED)
        self.assertFalse(grade.items["GradeSign"].Hidden)
        self.assertIn("finished.png", grade.items["GradeSign"].Text)
        self.assertIn("<b>Finished</b></span>:", grade.items["GradeSign"].Text)
        self.assertEqual(grade.items["GradeStatus"].Text, "Found the camera of 2 clips.")
        grade._status("there is no clip under the playhead", signs.FAILED)
        self.assertIn("failed.png", grade.items["GradeSign"].Text)
        grade._status("Pick a clip in the list under Camera first.")
        self.assertTrue(grade.items["GradeSign"].Hidden, "a hint carries no sign")

    def test_grade_keeps_its_height(self):
        # DaVinci Resolve 21.1.1 let NOLGIA Grade be made 551 px tall and the camera list spilled under the row below.
        from nolgia_resolve import gradewin
        grade = self.panel.grade_window()
        grade.show()
        grade.win.Geometry = [420, 80, 971, 551]
        grade._keep_height()
        self.assertEqual(grade.win.resized[-1], [971, gradewin.MIN_HEIGHT])
        grade.win.Geometry = [420, 80, 1040, 760]
        grade._keep_height()
        self.assertEqual(len(grade.win.resized), 1, "a window tall enough is left alone")

    def test_spelling_in_shipped_strings(self):
        from nolgia_resolve import gradewin
        self.assertIn("labeled nodes", gradewin.FOOT)
        grade = self.panel.grade_window()
        grade.show()
        words = [row.Text.get(2) for row in grade.items["Looks"].rows]
        self.assertIn("Color management and correction, no look.", words)


class ThreadTest(unittest.TestCase):
    def test_speaker_names_are_gray(self):
        view = {"hidden": 0, "rows": [
            {"id": "1", "role": "user", "background": False, "text": "Hi", "status": "complete"},
            {"id": "2", "role": "agent", "status": "complete", "blocks": [{"type": "p", "parts": [{"text": "Done."}]}],
             "failure": None, "question": None, "credits": 10, "background": False}]}
        text = chatview.thread_html(view)
        self.assertNotIn("#ff6a1a", text.lower(), "the old NOLGIA orange")
        for name in ("YOU", "NOLGIA AGENT"):
            self.assertIn('<span style="color:%s; font-size:small"><b>%s</b></span>' % (chatview.SPEAKER, name), text)
        self.assertEqual(chatview.SPEAKER, "#8a8a8a")
        self.assertIn('<p style="color:#8a8a8a">Say what.</p>',
                      chatview.thread_html({"hidden": 0, "rows": []}, hint="Say what."))


class PreviewLinesTest(unittest.TestCase):
    def test_two_lines(self):
        from nolgia_resolve import previewwin

        class Frame(object):
            what = "clip 1, A.tif, at 01:00:00:00, read as Sony S-Log3 / S-Gamut3.Cine (the file name A.tif names it)"
            source = {"kind": "clip", "short": "clip 1, A.tif, at 01:00:00:00, read as Sony S-Log3 / S-Gamut3.Cine",
                      "how": "the file name A.tif names it; the picture measures as log (darkest 0.122)",
                      "graded": None}

        class Grade(object):
            @staticmethod
            def approximate_note(approximate, subject):
                return ""

        preview = previewwin.PreviewWindow.__new__(previewwin.PreviewWindow)
        preview.frame, preview.note, preview.painter, preview.approximate = Frame(), None, None, False
        preview.grade = Grade()
        preview.win = object()
        preview.items = {"PreviewLine": type("L", (), {})()}
        preview._line()
        first, second = preview.items["PreviewLine"].Text.split("<br>")
        self.assertEqual(first, "The frame: clip 1, A.tif, at 01:00:00:00, read as Sony S-Log3 / S-Gamut3.Cine.")
        self.assertIn("font-size:small", second)
        self.assertIn("The file name A.tif names it; the picture measures as log (darkest 0.122).", second)
        self.assertIn("nothing in the project changes", second)


if __name__ == "__main__":
    unittest.main()
