# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The NOLGIA window inside DaVinci Resolve (NOLGIA in Workspace > Scripts),
built with Resolve's UIManager.

The window lives as long as the script: closing it switches NOLGIA off for
this Resolve. A UIManager timer calls Controller.tick() every 100 ms on the
script's thread, which runs the commands, and redraws what changed.
"""

import html
import os
import sys
import time
import traceback

from . import bringback, cando, chatview, openmark, paths, signs, style, wayforward
from . import progress as progress_module
from .core import AGENT_URL
from .core.worker import Status
from .runtime import Controller, env_flag

WINDOW_ID = "com.nolgia.resolve.panel"
REQUEST_ID = "com.nolgia.resolve.request"
TITLE = "NOLGIA"
REQUEST_TITLE = "NOLGIA request"
TIMER_ID = "NolgiaTick"
TICK_MS = 50
# UIManager's RunLoop keeps Python's GIL most of the time, so NOLGIA's network
# and upload threads run only while the script itself runs Python. Measured in
# Resolve 21.1.1, a busy thread got about 21% of its speed with nothing given
# back, 46% when each 50 ms tick slept 5 ms and 73% with 25 ms. So each tick
# sleeps a little, and more while a command or a sign in is under way.
YIELD_IDLE = 0.005
YIELD_BUSY = 0.030
MAX_CODE_CHARS = 200000
# The request window takes an answer only from a deliberate click (the owner's
# Mac test 3: DIT copy request 74b78e66 was approved about 3 s after the
# window opened, with the pointer resting where its Copy and verify button
# appears and nobody clicking):
# - each time a request shows, both buttons look off (REQUEST_OFF_STYLES) for
#   REQUEST_ARM_SECONDS, then turn on; the log says when ("Approval buttons on
#   for request ... at +1.0 s");
# - a click answers only when its press came on that button after that:
#   UIManager reports a button's Pressed as well as its Clicked when the
#   button asks for them (REQUEST_BUTTON's Events), so a press while the
#   buttons look off, released later, never counts;
# - a press that started before the window opened is no click on the button
#   at all (Qt), so it never answers and nothing reaches the plugin to log;
# - neither button is a default button or takes keyboard focus, so Return and
#   Space never answer;
# - an answer counts only for the request the buttons were turned on for;
# - every answer and every click the window refuses is logged with its
#   request id.
# (0.2.6 switched the buttons off instead. Resolve then delivers nothing for
# a click on them, so refused clicks could not be logged; the owner's Mac
# test 4.)
REQUEST_ARM_SECONDS = 1.0
REQUEST_BUTTON = {"AutoDefault": False, "Default": False, "FocusPolicy": {"NoFocus": True},
                  "Events": {"Clicked": True, "Pressed": True, "Released": True}}
# How the two buttons look once on (NOL-2876, NOL-2128's rules 32 to 34): Deny first and plain, the action last and
# filled, both at a normal height; and while off, the same shapes dimmed, so nothing moves when they turn on.
REQUEST_STYLES = {
    "Deny": ("QPushButton { background-color: transparent; color: %s; border: 1px solid %s; border-radius: 11px; "
             "padding: 4px 16px; } QPushButton:pressed { background-color: #3A3A42; }" % (style.TEXT, style.EDGE)),
    "Approve": style.MAIN_BUTTON,
}
REQUEST_OFF_STYLES = {
    "Deny": ("QPushButton { background-color: transparent; color: #5f5f5f; border: 1px solid #3A3A42; "
             "border-radius: 11px; padding: 4px 16px; }"),
    "Approve": ("QPushButton { background-color: #2F3B42; color: #5f6b72; border: 1px solid #2F3B42; "
                "border-radius: 11px; padding: 4px 16px; font-weight: bold; }"),
}
# Keys stay in NOLGIA's windows (the owner's Mac test 5, 2026-10-30: with the
# request window in front, Return then Space started Resolve's playback).
# Resolve's shortcuts take a key unless the element with the keyboard focus is
# one you type into, and a window that is shown or clicked gives its focus to
# its first element that takes focus. In 0.2.8's request window that was the
# code, which is read only, so keys went on to Resolve (Resolve Studio 21.1.1
# on Windows: a J sent to such a window played the timeline backwards). So in
# both windows nothing takes the focus but the chat box and a key catcher
# (KEY_CATCHER): a box one pixel square that takes every key typed there and
# forgets it at once. The catcher keeps from Resolve what any box you type in
# keeps: letters, digits, Space, Return, the arrows, Home, End, Tab, Backspace
# and Delete, and the editing shortcuts (copy, paste, undo and the like).
# Escape, the function keys and Resolve's own Command or Control shortcuts
# still reach Resolve, as they do from any text box in it.
NO_FOCUS = {"NoFocus": True}
KEY_CATCHER = {"PlainText": "", "Weight": 0, "MaximumSize": [1, 1],
               "StyleSheet": "QTextEdit { border: none; background: transparent; color: transparent; }"}
KEPT_KEYS_LOG_SECONDS = 60.0
# DaVinci Resolve runs no script while it plays (the owner's Mac test 5): every
# call into it waits until playback stops, and so do this window's events. Resolve
# keeps them meanwhile (every 50 ms timer event and every click) and hands them
# over in order once playback stops, so a click made during playback arrives
# seconds or minutes late (there: a Deny from 5 minutes before, and one that
# landed on Pause and switched NOLGIA off). Resolve Studio 21.1.1 on Windows,
# measured: 22 s of playback, then 440 kept timer events and a click from its
# middle, all within 0.2 s of the stop.
#
# Each event says when it happened (ev["when"], seconds; on Windows the very
# clock of time.monotonic()). Its offset from that clock is the least lag any
# event came with; should that clock move (lags steady at more than
# CLOCK_MOVE_SECONDS over it for CLOCK_MOVE_AFTER seconds of timer events at
# the timer's pace, where kept ones would get ever less late), the offset
# follows. So:
# - a click more than CLICK_LATE_SECONDS old does not count: it is logged and
#   the person clicks again; a press counts only if it happened after the
#   request's buttons were on;
# - a timer event more than EVENT_LATE_SECONDS old does no work (at most one
#   full tick every FULL_TICK_EVERY seconds), so the kept ones are through in
#   moments and a fresh click is not stuck behind them;
# - once the window was held up for more than STALL_SECONDS (no event for that
#   long, or one event that long) a request's buttons go off again for
#   REQUEST_ARM_SECONDS, and no click counts for STALE_CLICK_SECONDS.
# For an event with no time, the last rule decides, and timer events less than
# CATCH_UP_SECONDS apart just after a hold up count as kept ones.
STALL_SECONDS = 1.0
STALE_CLICK_SECONDS = 1.0
CLICK_LATE_SECONDS = 1.0
EVENT_LATE_SECONDS = 0.25
FULL_TICK_EVERY = 5.0
CLOCK_MOVE_SECONDS = 1.0
CLOCK_MOVE_AFTER = 10.0
CLOCK_STEADY_SECONDS = 0.5
TIMER_PACE_SECONDS = 0.04
CATCH_UP_SECONDS = 0.02
# Each hold up of STALL_LOG_SECONDS or more is logged; shorter ones (a slow
# moment, or timers slowed while the window is out of sight) at most once in
# STALL_LOG_EVERY seconds, with a count.
STALL_LOG_SECONDS = 5.0
STALL_LOG_EVERY = 30.0
# Once the footer under the window; since NOL-2876 Pause's tooltip (Pause and Resume do what Connected did).
FOOTER = "NOLGIA works in this DaVinci Resolve while this window is open and Connected is on."
# Sizing, measured in Resolve 21.1.1: a UIManager window takes the width of
# the widest Weight-0 child of its VGroup and cannot be dragged wider (its
# own MinimumSize width loses to that; the height is free). So the rule under
# the top line, always shown, has the minimum width that sets the window
# width. Word-wrapped labels keep a one-line height unless given one, so the
# ones that wrap get their lines of Resolve's UI font with some air.
CONTENT_WIDTH = 400
MIN_WIDTH = 420
# Tall enough for every part of the window, the NOLGIA Agent chat included:
# UIManager windows do not scroll as a whole, so nothing may need to. The
# chat's thread and the Details list scroll on their own.
# Measured on Resolve 21.1.1 (Windows, 125%): the most the window shows at
# once (the first look with a notice, or a thread with a question's answers
# and a request waiting) fits in MIN_HEIGHT, which still fits a 13 inch
# laptop screen.
MIN_HEIGHT = 780
DEFAULT_HEIGHT = 860
# The window is laid out once before its parts are hidden for the state it is
# in, and Qt makes it tall enough for all of them: in Resolve 21.2.2 on
# Windows it opened 1181 px tall, past the bottom of a 1200 px screen
# (NOL-3305). So its height is set again, and the whole window put on the
# screen, in its first OPENING_TICKS ticks; after that its size is the
# person's.
OPENING_TICKS = 3
# Resolve on macOS lets the window be dragged shorter than its MinimumSize
# (the owner's Mac tests, 2026-10-29: to about 646 pt, where the text box sat
# over the chat). Two things keep that from showing:
# - The parts that can give up height (the chat's thread, the text box and
#   the Details list) have no hard minimum. A UIManager element with a
#   MinimumSize keeps it when its window is too short and spills over the
#   next one (the thread under the text box); without one it shrinks, and the
#   thread and Details scroll on their own. Only labels keep a minimum (the
#   height of their two lines), so they never cut a word off.
# - Every tick the height is read and, when it is under MIN_HEIGHT, put back.
HEIGHT_CHECK_TICKS = 1
# Quitting Resolve (File > Quit, Cmd+Q, its main window's close button) while a
# script's window is open does not finish (the owner's Mac test 2, 2026-10-29;
# the same on Windows 11): Resolve saves and closes the project, opens a new
# Untitled Project, asks script windows to close, and gives the quit up because
# the script is still running then, leaving itself open with no windows. Only
# resolve.Quit() finishes a quit while a script runs. Quitting someone's
# Resolve by mistake is worse than that, so a Close counts as Resolve quitting
# only when all of these hold, and then, once the window is closed, NOLGIA
# finishes the quit with resolve.Quit():
# - the window first saw the current project change less than
#   QUIT_SWITCH_SECONDS ago (it reads the project when it opens and every
#   PROJECT_CHECK_TICKS ticks),
# - to a project this window has not seen before,
# - named UNTITLED_PROJECT, with no timelines, no clips and no bins,
# - not saved in the project library (the one Resolve opens while quitting
#   never is),
# - and, where that can be read (Windows), none of Resolve's own windows is
#   left on screen.
# Anything that cannot be read counts against quitting. On macOS a new
# project made with New Project still looks like that (it is not in the
# library until it is saved), so a NOLGIA window closed within
# QUIT_SWITCH_SECONDS of one opening would quit Resolve there.
#
# In Resolve Studio 21.1.1 on Windows 11 the window first saw Resolve's new
# Untitled Project 0.02 to 0.03 s before Resolve closed it. The window allows
# 0.5 s: a quit it misses only leaves Resolve open as before 0.2.3, a wrong
# quit is worse. The project is read on every tick (about 3 ms), so a change
# is seen within a tick of Resolve showing it. (While Resolve saves the
# project on a quit its ticks stop for about 1.6 s, so the last read of the
# old project tells nothing.)
#
# On Windows the time does not count (NOL-3305): a Resolve with no window on
# screen and only the empty project it opens while quitting is not one
# somebody works in. Resolve 21.2.2 can also ask the window to close before
# the new project can be read or its own windows are gone, so after such a
# Close the window's script keeps looking for QUIT_WATCH_SECONDS. It stops
# looking once Resolve has had a window on screen for QUIT_STAYS_SECONDS: the
# person closed NOLGIA and works on.
PROJECT_CHECK_TICKS = 1
QUIT_SWITCH_SECONDS = 0.5
# A Close later than QUIT_SWITCH_SECONDS but within this many seconds of such
# a project opening logs the gap, so a quit the window missed shows why.
QUIT_NOTE_SECONDS = 10.0
QUIT_WATCH_SECONDS = 10.0
QUIT_STAYS_SECONDS = 1.0
# Resolve 21.2.2 closes only one of a script's windows for each quit: with
# NOLGIA Grade open, Grade closed and the NOLGIA window stayed on screen
# without a Resolve. So while it is open the window also looks, every
# LEFT_CHECK_SECONDS, whether Resolve has left the screen like that, and
# finishes the quit when it has for LEFT_BEHIND_SECONDS (Windows only).
LEFT_CHECK_SECONDS = 0.5
LEFT_BEHIND_SECONDS = 1.5
# How long choosing NOLGIA again waits for a window that is just closing: its
# script gives its commands 3 s to end and may look for a quit after that.
CLOSING_WAIT_SECONDS = 12.0
STARTING_WAIT_SECONDS = 5.0
UNTITLED_PROJECT = "Untitled Project"
STATUS_LINES_PX = 40
FOOTER_LINES_PX = 36
# The cost under Send: since NOL-2876 the price is beside Send and the rest
# ("On your model, never more than C for its own work. You can also use...")
# two lines of small type under it.
COST_NOTE_PX = 36
BOX_PX = 56
DETAILS_MAX_PX = 220
# The request line (NOL-2875): one line for the request the person made, in
# words and its sign, three lines of text at most (the whole of it is its
# tooltip), right above the box, with the one button that acts on it beside
# it (Stop while it works, Show request while a request waits; NOL-2876).
# Under the chat, Details (once the Activity list) lists each request with
# its steps; it is hidden until the person shows it.
REQUEST_LINES_PX = 54
REQUEST_CHARS = 130
# Each state's sign (signs.py) and the color of its word. A question the
# person answered is settled by them, so it is gray: the gray check.
REQUEST_SIGNS = {
    progress_module.WORKING: (signs.WORKING, signs.COLORS[signs.WORKING]),
    progress_module.WAITING: (signs.WAITING, signs.COLORS[signs.WAITING]),
    progress_module.FINISHED: (signs.FINISHED, signs.COLORS[signs.FINISHED]),
    progress_module.FAILED: (signs.FAILED, signs.COLORS[signs.FAILED]),
    progress_module.STOPPED: (signs.STOPPED, signs.COLORS[signs.STOPPED]),
    progress_module.ANSWERED: (signs.ANSWERED, signs.COLORS[signs.ANSWERED]),
}
# A step in Details: its sign by its status (core/commands.py's ActivityLog).
STEP_SIGNS = {"received": signs.WORKING, "running": signs.WORKING, "approval": signs.WAITING,
              "succeeded": signs.FINISHED, "failed": signs.FAILED, "expired": signs.FAILED,
              "cancelled": signs.STOPPED, progress_module.STOPPED: signs.STOPPED}  # the last: Denied, Not answered
# The top line (NOL-2876): the connection's sign and word, the account, Pause
# and Settings. Settings folds Allow NOLGIA Agent, Ask before running code and
# Sign out under it. The account is cut to ACCOUNT_CHARS so the line never
# widens the window (the whole of it is its tooltip).
SETTINGS = "Settings"
ACCOUNT_CHARS = 24
# A newer NOLGIA is out (core/update.py): a line between the top line and its rule, with Update and Not now. It waits
# while the person signs in, has Settings open or has a request to answer. Its words wrap, so the label is given its
# height: two lines for the first sentence, and one for each UPDATE_NOTE_CHARS of the note. Windows draws the lines
# higher than macOS (17 and 14.7 px), and with 34 and 14 the last line of a long note was cut (NOL-3288). In Resolve
# 21.1.1 at MIN_HEIGHT, with the longest note (200 characters) and a notice in the chat, the thread keeps 80 px
# on Windows.
UPDATE_LINES_PX = 36
UPDATE_NOTE_LINE_PX = 15
UPDATE_NOTE_CHARS = 56
UPDATE_TIP = "Opens the page of NOLGIA for DaVinci Resolve on nolgia.ai, with the download and the steps."
NOT_NOW_TIP = "Hides this until the next version is out."
# What NOLGIA can do here, in two labeled groups.
CAN_LOCAL = "IN THIS RESOLVE, NO CREDITS"
CAN_ASK = "ASK NOLGIA AGENT: A CLICK PUTS THE REQUEST IN THE BOX"
# The thread before the first message: what to do.
THREAD_HINT = "Tell NOLGIA Agent what to do in this DaVinci Resolve, or click a request above."
CONNECTED_TIP = "NOLGIA can work in this DaVinci Resolve. Pause stops it until you resume."
PAUSED_TIP = "NOLGIA does nothing in this DaVinci Resolve until you click Resume."
SHOW_DETAILS = "Show details"
HIDE_DETAILS = "Hide details"
# Details: each request's state with its sign first, then what, the detail, and the time last (NOL-2876).
DETAILS_COLUMNS = ["State", "What", "Detail", "Time"]
DETAILS_TIME = 3
# Whether What NOLGIA can do here shows its buttons (settings.json; the person's Hide and Show).
CAN_TOGGLE_SETTING = "show_can_do"
# Button text sets a minimum width: kept short so no button widens the window.
EXAMPLE_CHARS = 44
OPTION_CHARS = 26
OPTIONS = 4
# What NOLGIA can do here: two buttons to a row, each label at most this long.
CAN_CHARS = 28

# The open window, for nolgia_resolve.close_window().
current = None


def _window_size(geometry):
    """(width, height) from a UIManager Geometry, which reads back as a list
    [x, y, width, height] or as the Lua table's dict {1: x, 2: y, 3: width,
    4: height}; None when it is neither."""
    try:
        if isinstance(geometry, dict):
            width, height = geometry.get(3, geometry.get(3.0)), geometry.get(4, geometry.get(4.0))
        else:
            width, height = geometry[2], geometry[3]
        return float(width), float(height)
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def _window_origin(geometry):
    """(x, y) from a Geometry read like _window_size's."""
    if isinstance(geometry, dict):
        return float(geometry.get(1, geometry.get(1.0))), float(geometry.get(2, geometry.get(2.0)))
    return float(geometry[0]), float(geometry[1])


def find_open_window(fusion, folder=None):
    """(the NOLGIA window that is open and works, None) when the script runs
    again, else (None, the id for a new window). UIManager still finds a
    window for about 10 s after its script has ended (openmark.py): the new
    one then gets an id of its own, so that the two are never mixed up."""
    folder = folder or paths.config_dir()
    state, window_id = openmark.look(folder)
    if state == openmark.CLOSING:
        openmark.wait_until_ended(folder, CLOSING_WAIT_SECONDS)
        state, window_id = openmark.look(folder)
    if state == openmark.OPEN and window_id:
        # Its own window only: one of that script's that is just starting may
        # not be there yet.
        end = time.monotonic() + STARTING_WAIT_SECONDS
        while True:
            win = _find_window(fusion, window_id)
            if win is not None:
                return win, None
            if time.monotonic() >= end:
                break
            time.sleep(0.1)
    win = _find_window(fusion, WINDOW_ID)
    if win is None:
        return None, WINDOW_ID
    if state == openmark.UNKNOWN:
        return win, None
    return None, "%s.%d" % (WINDOW_ID, os.getpid())


def _find_window(fusion, window_id):
    if not window_id:
        return None
    try:
        return fusion.UIManager.FindWindow(window_id) or None
    except Exception:
        return None


def bring_back_open(fusion, win, log=None):
    """NOLGIA chosen again while its window is open: this runs in the second
    run of NOLGIA.py, beside the window's own script. Brings the window back
    where the person can use it (bringback.py), and an open NOLGIA Grade
    window with it (Windows only: elsewhere nothing tells an open Grade
    window from a closed one), and says so in the log. A request window is
    left to Show request, which turns its buttons on only after a second."""
    from .gradewin import GRADE_ID, GRADE_TITLE

    desktop = bringback.system_desktop()
    if bringback.is_open(GRADE_TITLE, desktop):
        try:
            grade = fusion.UIManager.FindWindow(GRADE_ID)
        except Exception:
            grade = None
        if grade:
            bringback.bring_back(grade, GRADE_TITLE, focus=False, desktop=desktop)
    done = bringback.bring_back(win, TITLE, desktop=desktop)
    if log is None and current is not None:
        log = current.log
    if log is None:
        from .settings import Log

        log = Log(paths.config_dir(), echo=False)
    log("NOLGIA chosen again: brought its window to the front%s." % ((" (" + ", ".join(done) + ")") if done else ""))
    return done


class Panel:
    def __init__(self, resolve, fusion, bmd, controller=None, log=None, window_id=None):
        self.window_id = window_id or WINDOW_ID
        self.resolve = resolve
        self.fusion = fusion
        self.ui = fusion.UIManager
        self.disp = bmd.UIDispatcher(self.ui)
        self.controller = controller or Controller(resolve, has_window=True, log=log)
        self.controller.on_approval = self._approvals_changed
        self.log = self.controller.log
        self.win = None
        self.request_win = None
        self.request_shown = None
        self._request_armed_at = None
        self._request_armed_for = None
        self._request_shown_at = None
        self._request_press = None
        self.timer = None
        self._drawn = None
        self._details_drawn = -1
        self._details_shown = False
        self._details_keys = {}
        self._expanded = {}
        self._request_drawn = Ellipsis  # never drawn yet
        self._chat_watched = None
        self._thread_drawn = None
        self._scroll_to = None
        self._scroll_ticks = 0
        self._options = []
        self._box_text = ""
        self._box_quiet = False
        self._closed = False
        self._ticks = 0
        self._height_check_off = False
        self._pm = None
        self._project_seen = None
        self._projects_seen = set()
        self._project_changed_at = None
        self._project_is_new = False
        self._finish_quit = False
        self._closed_by_event = False
        self._left_checked_at = 0.0
        self._left_since = None
        self.mark = openmark.OpenMark(self.controller.config_dir)
        self._handled_at = None
        self._handling = 0
        self._clicks_from = 0.0
        self._last_tick_at = None
        self._kept_keys_logged = {}
        self._stall_logged_at = -STALL_LOG_EVERY
        self._stalls_unlogged = 0
        self._clock_offset = None
        self._clock_moved = []
        self._full_tick_at = 0.0
        self._request_on_at = None
        self.gradewin = None
        self._settings_open = False
        global current
        current = self

    # ------------------------------------------------------------- layout

    def build(self):
        ui = self.ui
        big = ui.Font({"PointSize": 18, "Bold": True})
        bold = ui.Font({"Bold": True})
        small = ui.Font({"PointSize": style.SMALL_PT})
        small_bold = ui.Font({"PointSize": style.SMALL_PT, "Bold": True})

        def quiet(element_id, text, **more):
            return ui.Button(dict({"ID": element_id, "Text": text, "Weight": 0, "FocusPolicy": NO_FOCUS,
                                   "StyleSheet": style.QUIET_BUTTON}, **more))

        def note(element_id, text, lines_px):
            return ui.Label({"ID": element_id, "Text": text, "WordWrap": True, "Weight": 0, "Font": small,
                             "StyleSheet": style.NOTE_LABEL, "MinimumSize": [0, lines_px],
                             "Alignment": {"AlignTop": True, "AlignLeft": True}})

        def heading(element_id, text):
            return ui.Label({"ID": element_id, "Text": text, "Weight": 0, "Font": small_bold,
                             "StyleSheet": style.SECTION_LABEL})

        # Groups (NOL-2876): 8 px within a group (the Spacing), 16 px between groups (an 8 px gap more).
        layout = ui.VGroup({"Spacing": 8}, [
            # The top line: the connection, the account, Pause and Settings; signed out, Sign in.
            ui.HGroup({"Weight": 0, "Spacing": 6}, [
                ui.Label({"ID": "Connection", "Text": "", "Weight": 0}),
                ui.Label({"ID": "Account", "Text": "", "Weight": 0, "StyleSheet": style.NOTE_LABEL}),
                ui.HGap(0, 1),
                ui.Button({"ID": "SignIn", "Text": "Sign in", "Weight": 0, "FocusPolicy": NO_FOCUS,
                           "StyleSheet": style.MAIN_BUTTON}),
                quiet("OpenPage", "Open page again"),
                quiet("CancelSignIn", "Cancel"),
                quiet("Pause", "Pause", ToolTip=FOOTER),
                quiet("Settings", SETTINGS, ToolTip="Allow NOLGIA Agent, Ask before running code and Sign out."),
            ]),
            # What the top line's word does not say: a sign in under way, or what to fix.
            ui.Label({"ID": "Status", "Text": "", "WordWrap": True, "Weight": 0,
                      "MinimumSize": [0, STATUS_LINES_PX], "Alignment": {"AlignTop": True, "AlignLeft": True}}),
            ui.Label({"ID": "Code", "Text": "", "Weight": 0, "Font": big, "Alignment": {"AlignHCenter": True}}),
            ui.Label({"ID": "CodeHint", "Text": "", "WordWrap": True, "Weight": 0,
                      "MinimumSize": [0, FOOTER_LINES_PX], "Alignment": {"AlignTop": True, "AlignLeft": True}}),
            # Settings, folded under the top line until the person opens it.
            ui.VGroup({"Weight": 0, "Spacing": 4}, [
                ui.CheckBox({"ID": "AllowAgent", "Text": "Allow NOLGIA Agent", "Weight": 0, "FocusPolicy": NO_FOCUS,
                             "ToolTip": "Let your NOLGIA Agent in the cloud work here too, not only the agent apps "
                                        "you run yourself (Claude, ChatGPT and others)."}),
                ui.CheckBox({"ID": "AskBeforeRun", "Text": "Ask before running code", "Weight": 0,
                             "FocusPolicy": NO_FOCUS,
                             "ToolTip": "Show each piece of Python NOLGIA wants to run and wait for you to approve it."}),
                ui.HGroup({"Weight": 0}, [quiet("SignOut", "Sign out"), ui.HGap(0, 1)]),
                # A newer NOLGIA is out. It sits in this group because the two never show together, so it costs no gap.
                ui.HGroup({"Weight": 0, "Spacing": 8}, [
                    ui.Label({"ID": "UpdateLine", "Text": "", "WordWrap": True, "MinimumSize": [0, UPDATE_LINES_PX],
                              "Alignment": {"AlignTop": True, "AlignLeft": True}}),
                    ui.VGroup({"Weight": 0, "Spacing": 4}, [quiet("UpdateOpen", "Update", ToolTip=UPDATE_TIP),
                                                            quiet("UpdateNotNow", "Not now", ToolTip=NOT_NOW_TIP),
                                                            ui.VGap(0, 1)]),
                ]),
            ]),
            # The rule under the top line; its minimum width sets the window's width (see CONTENT_WIDTH).
            ui.Label({"ID": "TopRule", "Text": "", "Weight": 0, "StyleSheet": style.RULE,
                      "MinimumSize": [CONTENT_WIDTH, 1], "MaximumSize": style.RULE_MAX}),
            ui.VGap(8, 0),
            # What NOLGIA can do here (NOL-2867, cando.py): one button for each group of what the plugin does, which
            # opens or runs it, in two labeled groups (NOL-2876); the person can hide the list to give the chat room
            # (CAN_TOGGLE_SETTING). Its rows are one nested group, so hidden they leave one gap, not one each.
            ui.HGroup({"Weight": 0}, [
                ui.Label({"ID": "CanTitle", "Text": cando.TITLE, "Font": bold}),
                ui.HGap(0, 1),
                quiet("CanToggle", cando.HIDE, ToolTip=cando.TOGGLE_TIP),
            ]),
            ui.VGroup({"Weight": 0, "Spacing": 6}, [
                heading("CanLocal", CAN_LOCAL),
                ui.HGroup({"Weight": 0}, [
                    ui.Button({"ID": cando.BY_ID[i].id, "Text": cando.BY_ID[i].label, "ToolTip": cando.BY_ID[i].tip,
                               "FocusPolicy": NO_FOCUS})
                    for i in cando.ROWS[0]]),
                note("CanNote", cando.NOTE, FOOTER_LINES_PX - 6),
                heading("CanAsk", CAN_ASK),
            ] + [
                ui.HGroup({"Weight": 0}, [
                    ui.Button({"ID": cando.BY_ID[i].id, "Text": cando.BY_ID[i].label, "ToolTip": cando.BY_ID[i].tip,
                               "FocusPolicy": NO_FOCUS})
                    for i in row])
                for row in cando.ROWS[1:]
            ]),
            ui.VGap(8, 0),
            # The NOLGIA Agent chat: what the person types goes to their NOLGIA
            # Agent, which works in this Resolve (chat.py).
            ui.HGroup({"Weight": 0}, [
                ui.Label({"ID": "ChatTitle", "Text": "NOLGIA Agent", "Font": bold}),
                ui.HGap(0, 1),
                quiet("Grade", "Grade",
                      ToolTip="The film look library and one-click correction, in this Resolve (no credits)"),
                quiet("NewChat", "New chat"),
            ]),
            ui.Label({"ID": "ChatIntro", "Text": "Tell NOLGIA Agent what to do in this DaVinci Resolve. Try one of these:",
                      "WordWrap": True, "Weight": 0, "MinimumSize": [0, FOOTER_LINES_PX],
                      "Alignment": {"AlignTop": True, "AlignLeft": True}}),
        ] + [
            ui.Button({"ID": "Example%d" % i, "Text": short, "Weight": 0, "ToolTip": full, "FocusPolicy": NO_FOCUS})
            for i, (short, full) in enumerate(chatview.EXAMPLES)
        ] + [
            # The thread takes the free height (before the first message it says what to do).
            ui.TextEdit({"ID": "Thread", "ReadOnly": True, "Weight": 3, "FocusPolicy": NO_FOCUS}),
            # A question's answers, two to a row (hidden while a notice shows:
            # the person can always type the answer instead).
            ui.HGroup({"Weight": 0}, [ui.Button({"ID": "Option0", "Text": "", "FocusPolicy": NO_FOCUS}),
                                      ui.Button({"ID": "Option1", "Text": "", "FocusPolicy": NO_FOCUS})]),
            ui.HGroup({"Weight": 0}, [ui.Button({"ID": "Option2", "Text": "", "FocusPolicy": NO_FOCUS}),
                                      ui.Button({"ID": "Option3", "Text": "", "FocusPolicy": NO_FOCUS})]),
            # The request line: working, waiting for you, finished, failed or stopped, with its button.
            ui.HGroup({"Weight": 0, "Spacing": 6}, [
                ui.Label({"ID": "Request", "Text": "", "WordWrap": True,
                          "MinimumSize": [0, REQUEST_LINES_PX], "Alignment": {"AlignTop": True, "AlignLeft": True}}),
                # At their own height, beside the line's first line (a button in a row grows to the row's height).
                ui.VGroup({"Weight": 0, "Spacing": 0}, [quiet("Stop", "Stop"), quiet("Review", "Show request"),
                                                        ui.VGap(0, 1)]),
            ]),
            # One notice at a time, with the one click that helps: what keeps the
            # chat from sending (Resume, Allow NOLGIA Agent) first, else what
            # NOLGIA answered (out of credits, no agent yet...).
            ui.Label({"ID": "ChatNotice", "Text": "", "WordWrap": True, "Weight": 0,
                      "MinimumSize": [0, FOOTER_LINES_PX], "Alignment": {"AlignTop": True, "AlignLeft": True}}),
            ui.HGroup({"Weight": 0}, [quiet("ChatAction", ""), ui.HGap(0, 1)]),
            ui.TextEdit({"ID": "Box", "Weight": 0, "PlaceholderText": "Ask NOLGIA Agent to make or change something here",
                         "MaximumSize": [16777215, BOX_PX], "StyleSheet": style.BOX_FRAME}),
            # Send is the window's one filled button, with its price beside it.
            ui.HGroup({"Weight": 0, "Spacing": 8}, [
                quiet("OpenWeb", "Open on nolgia.ai", ToolTip="This chat on nolgia.ai, in your browser."),
                ui.HGap(0, 1),
                ui.Label({"ID": "Price", "Text": "", "Weight": 0, "StyleSheet": style.NOTE_LABEL}),
                ui.Button({"ID": "Send", "Text": "Send", "Weight": 0, "FocusPolicy": NO_FOCUS,
                           "StyleSheet": style.MAIN_BUTTON}),
            ]),
            note("ChatCost", "", COST_NOTE_PX),
            ui.HGroup({"Weight": 0}, [
                quiet("DetailsButton", SHOW_DETAILS,
                      ToolTip="Each request with the steps NOLGIA took in DaVinci Resolve for it."),
                ui.HGap(0, 1),
                # MinimumSize too: without it this row's buttons were drawn about
                # three times their height (Resolve 21.1.1 on Windows, NOL-2875's
                # in-app test).
                ui.TextEdit(dict(KEY_CATCHER, ID="KeyCatcher", MinimumSize=[1, 1])),
            ]),
            ui.Tree({"ID": "Details", "Weight": 1, "RootIsDecorated": True, "AlternatingRowColors": True,
                     "SelectionMode": "NoSelection", "MaximumSize": [16777215, DETAILS_MAX_PX],
                     "FocusPolicy": NO_FOCUS, "IconSize": [signs.SIZE, signs.SIZE]}),
        ])
        self.win = self.disp.AddWindow({"ID": self.window_id, "WindowTitle": TITLE,
                                        "Geometry": [120, 60, 440, DEFAULT_HEIGHT],
                                        "MinimumSize": [MIN_WIDTH, MIN_HEIGHT]}, layout)
        self.items = self.win.GetItems()
        tree = self.items["Details"]
        tree.ColumnCount = 4
        tree.SetHeaderLabels(DETAILS_COLUMNS)
        for column, width in enumerate((130, 110, 150, 70)):  # State fits a step's, indented under its request
            tree.ColumnWidth[column] = width
        _show(tree, False)  # Details shows when the person asks for it
        self._settings_icon(False)
        on = self.win.On
        on[self.window_id].Close = self._on_close
        click = self._click
        on.SignIn.Clicked = click("SignIn", lambda ev: self.controller.sign_in())
        on.OpenPage.Clicked = click("OpenPage", lambda ev: self.controller.open_sign_in_page())
        on.CancelSignIn.Clicked = click("CancelSignIn", lambda ev: self.controller.cancel_sign_in())
        on.SignOut.Clicked = click("SignOut", lambda ev: self.controller.sign_out())
        on.Settings.Clicked = click("Settings", lambda ev: self.show_settings(not self._settings_open))
        on.AllowAgent.Clicked = click(
            "AllowAgent", lambda ev: self.controller.set_setting("allow_agent", bool(self.items["AllowAgent"].Checked)))
        on.AskBeforeRun.Clicked = click(
            "AskBeforeRun", lambda ev: self.controller.set_setting("ask_before_run", bool(self.items["AskBeforeRun"].Checked)))
        on.UpdateOpen.Clicked = click("UpdateOpen", lambda ev: self.controller.updates.open())
        on.UpdateNotNow.Clicked = click("UpdateNotNow", lambda ev: self.controller.updates.not_now())
        on.Pause.Clicked = click("Pause", self._on_pause)
        on.DetailsButton.Clicked = click("DetailsButton", lambda ev: self.show_details(not self._details_shown))
        # Which requests the person opened or closed in Details, kept when
        # the list is drawn again (no refresh from here: Resolve may send
        # these while the list is being drawn).
        on.Details.ItemExpanded = lambda ev: self._on_expanded(ev, True)
        on.Details.ItemCollapsed = lambda ev: self._on_expanded(ev, False)
        on.Review.Clicked = click("Review", lambda ev: self.show_request(force=True))
        chat = self.controller.chat
        on.Send.Clicked = click("Send", lambda ev: self._send_from_box())
        on.Stop.Clicked = click("Stop", lambda ev: chat.stop())
        on.NewChat.Clicked = click("NewChat", lambda ev: chat.new_chat())
        on.Grade.Clicked = click("Grade", lambda ev: self.grade_window().show())
        on.OpenWeb.Clicked = click("OpenWeb", lambda ev: self._open(chat.view()["session_url"] or AGENT_URL))
        on.ChatAction.Clicked = click("ChatAction", self._on_chat_action)
        on.Box.TextChanged = self._guard(self._on_box_changed)
        on.KeyCatcher.TextChanged = self._guard(lambda ev: self._kept_keys(self.items["KeyCatcher"], "window"))
        for i, (_short, full) in enumerate(chatview.EXAMPLES):
            on["Example%d" % i].Clicked = click("Example%d" % i, lambda ev, text=full: self._put_in_box(text))
        for i in range(OPTIONS):
            on["Option%d" % i].Clicked = click("Option%d" % i, lambda ev, n=i: self._on_option(n))
        on.CanToggle.Clicked = click("CanToggle", lambda ev: self.show_can_do(not self.can_do_shown()))
        for entry in cando.ENTRIES:
            on[entry.id].Clicked = click(entry.id, lambda ev, e=entry.id: self.can_do(e))
        self._start_timer()
        self.refresh(force=True)
        return self.win

    def _start_timer(self):
        self.timer = self.ui.Timer({"ID": TIMER_ID, "Interval": TICK_MS, "SingleShot": False})
        tick = self._guard(self._on_tick)

        def on_timeout(ev):
            # Resolve 21.1.1 delivers every timer's Timeout to the dispatcher's
            # own On.Timeout, naming the timer in ev["who"] (a handler set on
            # On[<timer id>] is never called).
            if _who(ev) in (TIMER_ID, None):
                tick(ev)

        self.disp.On.Timeout = on_timeout
        self.timer.Start()

    def _guard(self, fn):
        """An event handler: a bug in it is logged, the window is redrawn
        after it, and how long the window was held up before it or by it is
        noted (STALL_SECONDS)."""
        def handler(ev):
            start = time.monotonic()
            outer = self._handling == 0
            if outer:
                if self._handled_at is not None and start - self._handled_at > STALL_SECONDS:
                    self._held_up(self._handled_at, start)
            self._handling += 1
            try:
                fn(ev)
            except Exception:
                self.log("The NOLGIA window hit a bug:\n" + traceback.format_exc())
            finally:
                self._handling -= 1
            if outer:
                end = time.monotonic()
                if end - start > STALL_SECONDS:
                    self._held_up(start, end)
                self._handled_at = end
            self.refresh()
        return handler

    def _click(self, element_id, fn):
        """A click handler for an element of this window: a click that waited
        while the window was held up does nothing (STALL_SECONDS)."""
        def handler(ev):
            if self._waited(ev):
                self.log("Ignored a click on %s: it waited while DaVinci Resolve was busy." % self._name_of(element_id))
                self.refresh(force=True)  # a switch shows what it is again
                return
            fn(ev)
        return self._guard(handler)

    # ------------------------------------------------------------- event times

    @staticmethod
    def _lag(ev):
        """time.monotonic() minus the event's own time (ev["when"]), or None
        when it has none."""
        try:
            when = ev["when"]
        except Exception:
            return None
        if isinstance(when, bool) or not isinstance(when, (int, float)):
            return None
        return time.monotonic() - float(when)

    def _age(self, ev, lag=None):
        """How long ago the event happened (see CLICK_LATE_SECONDS), or None."""
        lag = self._lag(ev) if lag is None else lag
        if lag is None or self._clock_offset is None:
            return None
        return lag - self._clock_offset

    def _learn_clock(self, now, lag, spacing):
        """Learn the offset of the events' clock from a timer event's lag (see
        CLICK_LATE_SECONDS): an event is never early, so the least lag seen is
        the offset; and when lags stay put above it (CLOCK_MOVE_SECONDS) for
        CLOCK_MOVE_AFTER seconds of timer events at the timer's pace, that
        clock moved, and the offset follows."""
        if lag is None:
            return
        if self._clock_offset is None or lag < self._clock_offset:
            self._clock_offset = lag
            self._clock_moved = []
            return
        moved = self._clock_moved
        if lag <= self._clock_offset + CLOCK_MOVE_SECONDS or spacing is None or spacing < TIMER_PACE_SECONDS:
            moved.clear()
            return
        moved.append((now, lag))
        lags = [value for _, value in moved]
        if max(lags) - min(lags) > CLOCK_STEADY_SECONDS:
            del moved[:-1]
            return
        if now - moved[0][0] >= CLOCK_MOVE_AFTER:
            self.log("The clock DaVinci Resolve stamps events with moved %.1f s; NOLGIA follows it."
                     % (min(lags) - self._clock_offset))
            self._clock_offset = min(lags)
            moved.clear()

    def _waited(self, ev):
        """Whether a click waited while DaVinci Resolve held the window up: by
        its own time when it has one, else by the last hold up."""
        age = self._age(ev)
        if age is not None and age > CLICK_LATE_SECONDS:
            return True
        return time.monotonic() < self._clicks_from

    def _happened_at(self, ev):
        """When the event happened, on time.monotonic()'s clock."""
        age = self._age(ev)
        now = time.monotonic()
        return now - age if age is not None and age > 0 else now

    def _name_of(self, element_id):
        try:
            return str(self.items[element_id].Text or element_id)
        except Exception:
            return element_id

    def _held_up(self, start, end):
        """The window could not answer from start to end (monotonic times):
        no click counts until STALE_CLICK_SECONDS after, a request's buttons
        go off again, and the controller counts the time of commands that
        came in meanwhile from the start."""
        self._clicks_from = max(self._clicks_from, end + STALE_CLICK_SECONDS)
        self.controller.note_stall(start, end)
        self._stalls_unlogged += 1
        if end - start >= STALL_LOG_SECONDS or end - self._stall_logged_at >= STALL_LOG_EVERY:
            more = self._stalls_unlogged - 1
            self.log("The NOLGIA window was held up for %.1f s (DaVinci Resolve runs no script while it plays or is "
                     "busy); clicks made meanwhile do not count.%s" % (
                         end - start, (" (%d shorter hold up%s before this one.)" % (more, "" if more == 1 else "s"))
                         if more else ""))
            self._stall_logged_at = end
            self._stalls_unlogged = 0
        self._disarm_again(end)

    def _disarm_again(self, now):
        """After a hold up, a shown request's buttons look off again and take
        no click until REQUEST_ARM_SECONDS after it."""
        shown = self.request_shown
        if shown is None or self.request_win is None:
            return
        was_on = self._request_armed_for == shown
        self._request_armed_for = None
        self._request_on_at = None
        self._request_press = None
        self._request_armed_at = max(self._request_armed_at or 0.0, now + REQUEST_ARM_SECONDS)
        items = self.request_win.GetItems()
        for bid in ("Approve", "Deny"):
            try:
                items[bid].StyleSheet = REQUEST_OFF_STYLES[bid]
            except Exception:
                pass
        if was_on:
            self.log("Approval buttons off again for request %s: DaVinci Resolve held the window up." % shown)

    def _kept_keys(self, catcher, where):
        """A key catcher (KEY_CATCHER) got keys: forget them, and say so in
        the log now and then."""
        try:
            if not str(catcher.PlainText or ""):
                return
            catcher.PlainText = ""
        except Exception:
            return
        now = time.monotonic()
        if now - self._kept_keys_logged.get(where, -KEPT_KEYS_LOG_SECONDS) < KEPT_KEYS_LOG_SECONDS:
            return
        self._kept_keys_logged[where] = now
        if where == "request":
            self.log("Kept keys typed in the request window (request %s) from DaVinci Resolve; only a click answers "
                     "a request." % self.request_shown)
        else:
            self.log("Kept keys typed in the NOLGIA window from DaVinci Resolve.")

    # ------------------------------------------------------------- events

    def _on_tick(self, ev):
        now = time.monotonic()
        last, self._last_tick_at = self._last_tick_at, now
        spacing = None if last is None else now - last
        lag = self._lag(ev)
        self._learn_clock(now, lag, spacing)
        age = self._age(ev, lag)
        if age is not None:
            kept = age > EVENT_LATE_SECONDS
        else:
            kept = spacing is not None and spacing < CATCH_UP_SECONDS and now < self._clicks_from
        if kept and now - self._full_tick_at < FULL_TICK_EVERY:
            # A timer event Resolve kept while it held the window up (see
            # STALL_SECONDS): no work, and no click counts yet.
            self._clicks_from = max(self._clicks_from, now + STALE_CLICK_SECONDS)
            if self.request_shown is not None and self._request_armed_for is None and self._request_armed_at:
                self._request_armed_at = max(self._request_armed_at, now + REQUEST_ARM_SECONDS)
            return
        self._full_tick_at = now
        self._ticks += 1
        if self._ticks == 1:
            self.log("The NOLGIA window is running (timer ticks).")
        if self._ticks <= OPENING_TICKS:
            self._set_opening_size()
        if self._ticks % HEIGHT_CHECK_TICKS == 0:
            self._keep_min_height()
        if self._ticks % PROJECT_CHECK_TICKS == 0:
            self._note_project()
        if self._left_behind():
            self._on_close(ev, quitting=True)
            return
        self._arm_request()
        ctl = self.controller
        ctl.tick()
        if self.gradewin is not None:
            self.gradewin.tick()  # the look pictures, a few milliseconds at a time (NOL-2859)
        if self._scroll_to:
            self._scroll_thread()
        busy = (ctl.login is not None or (ctl.worker is not None and ctl.worker.busy_with is not None)
                or ctl.chat.busy)
        time.sleep(YIELD_BUSY if busy else YIELD_IDLE)  # let the network threads run

    def show_settings(self, shown):
        """Settings on the top line: unfold or fold Allow NOLGIA Agent, Ask before running code and Sign out."""
        self._settings_open = bool(shown)
        self._settings_icon(self._settings_open)
        self.refresh(force=True)

    def _settings_icon(self, shown):
        """Settings' chevron: down while folded, up while open (a picture: signs.py). Set, never read."""
        where = signs.path(signs.SETTINGS_OPEN if shown else signs.SETTINGS_CLOSED)
        if not where:
            return
        try:
            button = self.items["Settings"]
            button.Icon = self.ui.Icon({"File": where})
            button.IconSize = [10, 10]
        except Exception:
            pass

    # ------------------------------------------------------------- chat

    def _open(self, url):
        if isinstance(url, str) and url.startswith("https://"):
            self.controller.open_url(url)

    def _set_box(self, text):
        self._box_quiet = True
        try:
            self.items["Box"].PlainText = text
        finally:
            self._box_quiet = False
        self._box_text = text

    def _put_in_box(self, text):
        self._set_box(text)
        try:
            self.items["Box"].SetFocus()
        except Exception:
            pass

    def _send_from_box(self):
        ctl = self.controller
        if ctl.chat_blocker() or ctl.chat.busy:
            return
        # The box empties as the message goes; if NOLGIA refuses it, the
        # chat hands the text back (take_restore, in _draw_chat).
        if self._chat_send(str(self.items["Box"].PlainText or "")):
            self._set_box("")

    def _on_box_changed(self, ev):
        """Enter at the end of the message sends it (as in the chat on
        nolgia.ai): the box then holds what it held plus one newline."""
        if self._box_quiet:
            return
        text = str(self.items["Box"].PlainText or "")
        before, self._box_text = self._box_text, text
        self.controller.chat.wake()
        if text.endswith("\n") and text[:-1] == before and before.strip():
            self._set_box(before)
            self._send_from_box()

    def _on_option(self, n):
        if n < len(self._options) and not self.controller.chat_blocker() and not self.controller.chat.busy:
            self._chat_send(self._options[n])

    def _chat_send(self, text):
        """Send a message to NOLGIA Agent: a new request (progress.py)."""
        if not self.controller.chat.send(text):
            return False
        self.controller.progress.chat_sent(text)
        return True

    def _chat_notice(self, view):
        """What the notice line says, with its button: a blocker first."""
        blocker = self.controller.chat_blocker()
        if blocker:
            return {"text": blocker["text"], "label": blocker["label"], "fix": True}
        notice = view["notice"]
        if notice:
            action = notice.get("action") or {}
            return {"text": notice["text"], "label": action.get("label") or "", "url": action.get("url"),
                    "do": action.get("do"), "fix": False}
        return None

    def _on_chat_action(self, ev):
        notice = self._chat_notice(self.controller.chat.view())
        if not notice:
            return
        if notice["fix"]:
            self.controller.fix_chat_blocker()
        elif notice.get("do") == wayforward.DO_READ_CHAT_AGAIN:
            self.controller.chat.read_again()
        elif notice.get("url"):
            self._open(notice["url"])

    def _on_pause(self, ev):
        if self.controller.connected:
            self.controller.disconnect()
        else:
            self.controller.connect()

    # ------------------------------------------------------------- what NOLGIA can do here (NOL-2867)

    def can_do_shown(self):
        return bool(self.controller.setting(CAN_TOGGLE_SETTING))

    def show_can_do(self, shown):
        """Hide or Show: the buttons of What NOLGIA can do here, kept for the next time the window opens."""
        self.controller.set_setting(CAN_TOGGLE_SETTING, bool(shown))

    def can_do(self, entry_id):
        """A button of What NOLGIA can do here: opens or runs what it names (cando.py)."""
        entry = cando.BY_ID[entry_id]
        if entry.kind == cando.GRADE:
            self.grade_window().show()
            self.log("What NOLGIA can do here: %s opened NOLGIA Grade." % entry.label)
        elif entry.kind == cando.LUT_MENU:
            grade = self.grade_window()
            grade.show()
            grade._install_all()  # Add all looks to the LUT list; NOLGIA Grade's status line says how it went
            self.log("What NOLGIA can do here: %s: %s" % (entry.label, grade.items["GradeStatus"].Text))
        elif entry.kind == cando.REQUEST:
            self._put_request(entry.text)
            self.log("What NOLGIA can do here: %s put its request in the chat box." % entry.label)

    def _put_request(self, text):
        """A request for NOLGIA Agent in the chat box, for the person to change and send. What they typed there
        themselves stays: the request goes on a new line after it. A request one of these buttons or the examples put
        there is replaced."""
        held = str(self.items["Box"].PlainText or "").strip()
        ours = set(cando.REQUEST_TEXTS) | set(full for _short, full in chatview.EXAMPLES)
        self._put_in_box(text if not held or held in ours else held + "\n" + text)

    def _draw_can_do(self, chat):
        """What NOLGIA can do here. The Grade window's two buttons and the LUT menu line always show. The four
        requests show where the chat's examples did, before the first message of a chat (they need a sign in, as
        the chat does): with a conversation under way the chat is the way to ask, and its thread needs the room.
        Measured in Resolve 21.1.1 on Windows with all six shown at MIN_HEIGHT: with a question's answers and a
        request waiting the thread kept 3 lines and the window grew to 831; at the first look with a notice, the
        examples too, it grew to 902. While the list is hidden, Grade shows beside the chat. Returns what _show
        returned."""
        it = self.items
        on = self.can_do_shown()
        view = self.controller.chat.view()
        first_look = chat and view["loaded"] and view["empty"]
        it["CanToggle"].Text = cando.HIDE if on else cando.SHOW
        # The two groups' headings show with their buttons (NOL-2876).
        shown = [_show(it["Grade"], not on), _show(it["CanNote"], on), _show(it["CanLocal"], on),
                 _show(it["CanAsk"], on and first_look)]
        for entry in cando.ENTRIES:
            shown.append(_show(it[entry.id], on and (entry.kind != cando.REQUEST or first_look)))
        return shown

    def close(self):
        """Close the window, as its close button does."""
        self._on_close(None)

    def _on_close(self, ev, quitting=False):
        if self._closed:
            return
        self._closed = True
        self.mark.closing()
        self._closed_by_event = ev is not None
        self._finish_quit = quitting or (self._closed_by_event and self._resolve_is_quitting())
        if self._finish_quit:
            changed = self._project_changed_at
            self.log("DaVinci Resolve is quitting (its new Untitled Project opened %s before the window "
                     "closed); switching off." % ("%.3f s" % (time.monotonic() - changed) if changed else "some time"))
        else:
            self.log("The NOLGIA window closed; switching off.")
        try:
            if self.timer is not None:
                self.timer.Stop()
        except Exception:
            pass
        self.controller.shutdown(wait=3.0)
        self._close_request()
        self._close_grade()
        self.disp.ExitLoop()

    def _note_project(self):
        """Remember the current project's id, when it last changed and whether
        it changed to one this window had not seen (a moment with no project
        open does not count)."""
        try:
            if self._pm is None:
                self._pm = self.resolve.GetProjectManager()
            project = self._pm.GetCurrentProject()
            seen = project.GetUniqueId() if project is not None else None
        except Exception:
            return
        if not seen:
            return
        if seen != self._project_seen:
            if self._project_seen is not None:
                self._project_changed_at = time.monotonic()
                self._project_is_new = seen not in self._projects_seen
            self._project_seen = seen
        self._projects_seen.add(seen)

    def _resolve_is_quitting(self):
        """True when this Close is Resolve quitting (see QUIT_SWITCH_SECONDS),
        not the person closing the NOLGIA window."""
        self._note_project()
        if sys.platform.startswith("win"):
            return resolve_windows_on_screen() is False and self._is_quit_project()
        changed = self._project_changed_at
        if changed is None:
            return False
        since = time.monotonic() - changed
        if since > QUIT_SWITCH_SECONDS:
            if since <= QUIT_NOTE_SECONDS and self._project_is_new and self._is_quit_project():
                self.log("The NOLGIA window closed %.3f s after a new empty Untitled Project opened, later than "
                         "Resolve's quit closes it (%.1f s); DaVinci Resolve stays open." % (since, QUIT_SWITCH_SECONDS))
            return False
        if not (self._project_is_new and self._is_quit_project()):
            self.log("The project changed just before the NOLGIA window closed, but not to the new empty "
                     "Untitled Project Resolve opens when it quits; DaVinci Resolve stays open.")
            return False
        return resolve_windows_on_screen() is not True

    def _left_behind(self):
        """True when Resolve has had no window on screen for
        LEFT_BEHIND_SECONDS and only the project it opens while quitting: it
        gave its quit up without closing this window (Windows only)."""
        if not sys.platform.startswith("win"):
            return False
        now = time.monotonic()
        if now - self._left_checked_at < LEFT_CHECK_SECONDS:
            return False
        self._left_checked_at = now
        if resolve_windows_on_screen() is not False or not self._is_quit_project():
            self._left_since = None
            return False
        if self._left_since is None:
            self._left_since = now
        return now - self._left_since >= LEFT_BEHIND_SECONDS

    def _quit_comes_late(self):
        """After the window closed on Windows and it did not look like a quit
        yet: True when Resolve then leaves the screen with only the project
        it opens while quitting (see QUIT_WATCH_SECONDS)."""
        if not self._closed_by_event or not sys.platform.startswith("win"):
            return False
        started = time.monotonic()
        seen_at = started  # when Resolve was last without a window
        while time.monotonic() - started < QUIT_WATCH_SECONDS:
            on_screen = resolve_windows_on_screen()
            if on_screen is None:
                return False
            if on_screen:
                if time.monotonic() - seen_at >= QUIT_STAYS_SECONDS:
                    return False
            else:
                seen_at = time.monotonic()
                self._note_project()
                if self._is_quit_project():
                    self.log("DaVinci Resolve is quitting (it left the screen with a new Untitled Project, seen "
                             "%.1f s after the window closed)." % (time.monotonic() - started))
                    return True
            time.sleep(0.05)
        self.log("DaVinci Resolve has no window on screen, but the open project is not the empty one it opens "
                 "when it quits; DaVinci Resolve stays open.")
        return False

    def _is_quit_project(self):
        """Whether the current project is the one Resolve opens while quitting:
        new, named UNTITLED_PROJECT, empty and not in the project library."""
        try:
            pm = self.resolve.GetProjectManager()
            project = pm.GetCurrentProject()
            if project is None or project.GetUniqueId() != self._project_seen:
                return False
            name = project.GetName()
            if name != UNTITLED_PROJECT or project.GetTimelineCount() != 0:
                return False
            root = project.GetMediaPool().GetRootFolder()
            clips, bins = root.GetClipList(), root.GetSubFolderList()
            if not isinstance(clips, (list, dict)) or not isinstance(bins, (list, dict)) or clips or bins:
                return False
            names = pm.GetProjectListInCurrentFolder()
            if not isinstance(names, (list, dict)) or name in names:
                return False
            return not pm.GetProjectLastModifiedTime(name)
        except Exception:
            return False

    def _approvals_changed(self):
        self.show_request()

    # ------------------------------------------------------------- request

    def show_request(self, force=False):
        pending = list(self.controller.executor.approvals)
        if not pending:
            self._close_request()
            return
        first = pending[0]
        if self.request_shown == first.id and not force:
            return
        win = self.request_win or self._build_request()
        request = first.request
        items = win.GetItems()
        code = bool(getattr(request, "is_code", False))
        text = "\n".join(request.lines)[:MAX_CODE_CHARS]
        # The request's state first, in the same words as the request line (NOL-2876): the diamond, Waiting for you.
        items["RequestTitle"].Text = signs.line_html(signs.WAITING, signs.WORDS[signs.WAITING], ": %s." % (
            request.title.rstrip(".").replace(" wants to ", " asks to ")))
        items["RequestTitle"].ToolTip = request.title
        # Code is shown as Python; a plain-English plan (a DIT copy, opening a
        # project) as plain text, never coloured like code.
        items["RequestCode"].PlainText = text if code else ""
        items["RequestText"].PlainText = "" if code else text
        changed = _show(items["RequestCode"], code)
        changed = _show(items["CodeNote"], code) or changed
        changed = _show(items["RequestText"], not code) or changed
        if changed:
            try:
                win.RecalcLayout()
            except Exception:
                pass
        items["Approve"].Text = request.approve_label
        self._disarm_request(items)
        # Back from the Dock or taskbar and onto a screen, in front; the
        # keyboard stays where it is (a request never takes it from Resolve).
        bringback.bring_back(win, REQUEST_TITLE, focus=False)
        try:
            items["RequestKeys"].SetFocus()  # keys typed here stay here (KEY_CATCHER)
        except Exception:
            pass
        self.request_shown = first.id
        self._request_shown_at = time.monotonic()
        self._request_armed_at = self._request_shown_at + REQUEST_ARM_SECONDS
        self.log("Asked the person: %s." % request.title)

    def _disarm_request(self, items=None):
        """Make the request window's buttons look off and refuse clicks until
        _arm_request turns them on for the request then shown (see
        REQUEST_ARM_SECONDS)."""
        self._request_armed_at = None
        self._request_armed_for = None
        self._request_on_at = None
        self._request_press = None
        if items is None and self.request_win is not None:
            items = self.request_win.GetItems()
        for bid in ("Approve", "Deny"):
            try:
                items[bid].StyleSheet = REQUEST_OFF_STYLES[bid]
            except Exception:
                pass

    def _arm_request(self):
        """Every tick: once a shown request has waited REQUEST_ARM_SECONDS, turn
        its buttons on, for that request only."""
        at = self._request_armed_at
        if at is None or self._request_armed_for is not None or self.request_shown is None:
            return
        if time.monotonic() < at:
            return
        items = self.request_win.GetItems()
        for bid in ("Approve", "Deny"):
            items[bid].StyleSheet = REQUEST_STYLES[bid]
        self._request_armed_for = self.request_shown
        self._request_on_at = time.monotonic()
        self.log("Approval buttons on for request %s at +%.1f s." % (
            self.request_shown, time.monotonic() - self._request_shown_at))

    def _build_request(self):
        """The "NOLGIA request" window, made once and reused."""
        ui = self.ui
        mono = ui.Font({"Family": "Consolas", "PointSize": 10, "MonoSpaced": True})
        # Who asks and what first (NOL-2876, NOL-2128's rules 32 to 34): the request's state with its sign, the code,
        # then Deny, plain and first, and the action, filled and last, at a normal height. Neither is a default
        # button, and only a click answers (REQUEST_ARM_SECONDS).
        layout = ui.VGroup({"Spacing": 8}, [
            ui.Label({"ID": "RequestTitle", "Text": "", "WordWrap": True, "Weight": 0}),
            ui.TextEdit({"ID": "RequestCode", "PlainText": "", "ReadOnly": True, "Font": mono,
                         "LineWrapMode": "NoWrap", "Lexer": "python", "Weight": 1, "FocusPolicy": NO_FOCUS}),
            ui.TextEdit({"ID": "RequestText", "PlainText": "", "ReadOnly": True, "Weight": 1, "FocusPolicy": NO_FOCUS}),
            ui.Label({"ID": "CodeNote", "Text": "Code runs on this computer with your permissions.", "Weight": 0,
                      "Font": ui.Font({"PointSize": style.SMALL_PT}), "StyleSheet": style.NOTE_LABEL}),
            ui.HGroup({"Weight": 0, "Spacing": 8}, [
                # MinimumSize: without it the key catcher made this row, and its buttons, about three times their
                # height (as in the NOLGIA window, NOL-2875).
                ui.TextEdit(dict(KEY_CATCHER, ID="RequestKeys", MinimumSize=[1, 1])),
                ui.HGap(0, 1),
                # Each at its own width, at the right (Weight 0): measured in Resolve 21.1.1, they shared the row.
                ui.Button(dict(REQUEST_BUTTON, ID="Deny", Text="Deny", Weight=0, StyleSheet=REQUEST_OFF_STYLES["Deny"])),
                ui.Button(dict(REQUEST_BUTTON, ID="Approve", Text="Approve", Weight=0,
                               StyleSheet=REQUEST_OFF_STYLES["Approve"])),
            ]),
        ])
        win = self.disp.AddWindow({"ID": REQUEST_ID, "WindowTitle": REQUEST_TITLE,
                                   "Geometry": [180, 160, 680, 460]}, layout)

        def pressed(bid):
            def handler(ev):
                shown = self.request_shown
                if self._waited(ev):
                    self._request_press = None  # it waited while Resolve held the window up
                    return
                on_at = self._request_on_at
                self._request_press = (bid, shown, shown is not None and self._request_armed_for == shown
                                       and on_at is not None and self._happened_at(ev) >= on_at)
            return self._guard(handler)

        def decide(approve):
            def handler(ev):
                items = win.GetItems()
                bid = "Approve" if approve else "Deny"
                label = items["Approve"].Text if approve else "Deny"
                shown = self.request_shown
                press, self._request_press = self._request_press, None
                if shown is None:
                    self.log("Ignored a click on %s: no request was showing." % label)
                    return
                if self._waited(ev):
                    self.log("Ignored a click on %s for request %s: it waited while DaVinci Resolve was busy." % (
                        label, shown))
                    return
                pending = next((p for p in self.controller.executor.approvals if p.id == shown), None)
                if pending is not None and time.monotonic() >= pending.ticket.command.deadline:
                    self.log("Ignored a click on %s for request %s: the request had run out of time." % (label, shown))
                    self.controller.bump()
                    return
                why = None
                if self._request_armed_for != shown:
                    why = "it came %.2f s after the request showed, before its buttons were on" % (
                        time.monotonic() - self._request_shown_at)
                elif press is None or press[0] != bid or press[1] != shown:
                    why = "the mouse button did not go down on it after the buttons were on"
                elif not press[2]:
                    why = "the mouse button went down on it before the buttons were on"
                if why:
                    self.log("Ignored a click on %s for request %s: %s." % (label, shown, why))
                    return
                command_id = shown
                if approve:
                    answered = self.controller.executor.approve(command_id)
                else:
                    answered = self.controller.executor.deny(command_id)
                self.log("The person clicked %s for request %s%s." % (
                    label, command_id, "" if answered else ", which was no longer waiting"))
                self.controller.bump()
                self._close_request()
            return self._guard(handler)

        win.On.Approve.Pressed = pressed("Approve")
        win.On.Deny.Pressed = pressed("Deny")
        win.On.Approve.Clicked = decide(True)
        win.On.Deny.Clicked = decide(False)
        win.On.RequestKeys.TextChanged = self._guard(lambda ev: self._kept_keys(win.GetItems()["RequestKeys"], "request"))
        # Closing the request window leaves the request waiting in the NOLGIA window.
        win.On[REQUEST_ID].Close = self.other_window_closes(self._close_request)
        self.request_win = win
        return win

    def other_window_closes(self, hide):
        """The Close handler of NOLGIA's other windows: `hide` the window, and
        when it was Resolve's quit that closed it, close the NOLGIA window
        too. Resolve 21.2.2 closes one window of a script for each quit and
        then gives the quit up (NOL-3305)."""
        def closes(ev):
            hide()
            if not self._closed and self._resolve_is_quitting():
                self._on_close(ev, quitting=True)
        return self._guard(closes)

    def grade_window(self):
        if self.gradewin is None:
            from .gradewin import GradeWindow
            self.gradewin = GradeWindow(self)
        return self.gradewin

    def _close_grade(self):
        if self.gradewin is not None:
            self.gradewin.hide()

    def _close_request(self):
        win = self.request_win
        if win is not None:
            self._disarm_request()
            try:
                win.Hide()
            except Exception:
                pass
        self.request_shown = None

    # ------------------------------------------------------------- drawing

    def refresh(self, force=False):
        if self.win is None or self._closed:
            return
        ctl = self.controller
        if force or ctl.version != self._chat_watched:
            self._chat_watched = ctl.version
            self._watch_chat()
        self._draw_request()
        state = (ctl.version, ctl.activity.version, ctl.progress.version, len(ctl.executor.approvals))
        if state == self._drawn and not force:
            return
        self._drawn = state
        it = self.items
        signing_in = ctl.login is not None
        signed_in = ctl.signed_in
        sign, word, detail, tip = connection(ctl)
        it["Connection"].Text = signs.line_html(sign, word) if sign else "<b>%s</b>" % html.escape(word)
        it["Connection"].ToolTip = tip
        it["Status"].Text = detail
        email = ctl.account_email()
        if signed_in and not signing_in:
            account = email or ("NOLGIA_TOKEN" if ctl.env_token else "")
            it["Account"].Text = (u"\u00b7 " + _shorten(account, ACCOUNT_CHARS)) if account else ""
            it["Account"].ToolTip = ("Signed in as %s" % email) if email else (
                "Signed in with NOLGIA_TOKEN" if ctl.env_token else "Signed in")
        else:
            it["Account"].Text = ""
        prompt = ctl.login.prompt if signing_in else None
        it["Code"].Text = prompt.user_code if prompt else ""
        it["CodeHint"].Text = "Approve this code in the browser page that opened." if prompt else ""
        settings = signed_in and not signing_in
        unfolded = settings and self._settings_open
        shown = [
            _show(it["Status"], bool(detail)),
            _show(it["Code"], bool(prompt)),
            _show(it["CodeHint"], bool(prompt)),
            _show(it["Account"], bool(it["Account"].Text)),
            _show(it["SignIn"], not signed_in and not signing_in),
            _show(it["OpenPage"], bool(prompt)),
            _show(it["CancelSignIn"], signing_in),
            _show(it["Settings"], settings),
            _show(it["SignOut"], unfolded),
        ]
        for key in ("AllowAgent", "AskBeforeRun"):
            shown.append(_show(it[key], unfolded))
        it["AllowAgent"].Checked = bool(ctl.setting("allow_agent"))
        it["AskBeforeRun"].Checked = bool(ctl.setting("ask_before_run"))
        waiting = len(ctl.executor.approvals)
        it["Review"].ToolTip = ("%d request%s waiting for you. Shows the first in the NOLGIA request window."
                                % (waiting, "" if waiting == 1 else "s")) if waiting else ""
        shown.append(_show(it["Review"], bool(waiting)))
        it["Pause"].Text = "Pause" if ctl.connected else "Resume"
        shown.append(_show(it["Pause"], signed_in))
        shown.extend(self._draw_chat(signed_in and not signing_in))
        shown.extend(self._draw_can_do(signed_in and not signing_in))
        shown.extend(self._draw_update(not signing_in and not unfolded and not waiting))
        if any(shown):
            self._relayout()
        self._scroll_thread()
        if self._details_shown and ctl.progress.version != self._details_drawn:
            self._details_drawn = ctl.progress.version
            self._draw_details()

    def _draw_update(self, room):
        """Draw the line for a newer NOLGIA, when there is one and `room` for it. Returns what _show returned."""
        it = self.items
        notice = self.controller.updates.notice
        if notice:
            line, note = html.escape(notice["text"]), html.escape(notice["note"])
            if note:
                line += '<br><span style="color:%s; font-size:%dpt">%s</span>' % (style.SECONDARY, style.SMALL_PT, note)
            it["UpdateLine"].Text = line
            lines = -(-len(notice["note"]) // UPDATE_NOTE_CHARS)
            it["UpdateLine"].MinimumSize = [0, UPDATE_LINES_PX + lines * UPDATE_NOTE_LINE_PX]
        return [_show(it[key], bool(notice and room)) for key in ("UpdateLine", "UpdateOpen", "UpdateNotNow")]

    def _draw_chat(self, visible):
        """Draw the NOLGIA Agent chat. Returns what _show returned for each
        element (True where that changed)."""
        it = self.items
        ctl = self.controller
        view = ctl.chat.view()
        notice = self._chat_notice(view) if visible else None
        intro = visible and view["loaded"] and view["empty"]
        # The chat's own examples, while What NOLGIA can do here is hidden; while it shows, its requests take their
        # place (_draw_can_do), so the window still fits MIN_HEIGHT (NOL-2867).
        examples = intro and not self.can_do_shown()
        rows = view["rows"] if visible else []
        question = rows[-1]["question"] if rows and not notice and not view["busy"] else None
        options = [str(o.get("label") or "") for o in (question or {}).get("options", []) if isinstance(o, dict)]
        self._options = [o for o in options if o][:OPTIONS]
        shown = [
            _show(it["ChatTitle"], visible),
            _show(it["NewChat"], visible and not view["empty"]),
            _show(it["ChatIntro"], examples),
            _show(it["Thread"], visible),
            _show(it["ChatNotice"], bool(notice)),
            _show(it["ChatAction"], bool(notice and notice["label"])),
            _show(it["Box"], visible),
            _show(it["Send"], visible),
            _show(it["Stop"], visible and view["can_stop"]),
            _show(it["OpenWeb"], visible),
            _show(it["ChatCost"], visible),
            _show(it["Price"], visible),
        ]
        for i in range(len(chatview.EXAMPLES)):
            shown.append(_show(it["Example%d" % i], examples))
        for i in range(OPTIONS):
            label = self._options[i] if i < len(self._options) else ""
            if label:
                it["Option%d" % i].Text = _shorten(label, OPTION_CHARS)
                it["Option%d" % i].ToolTip = label
            shown.append(_show(it["Option%d" % i], bool(label)))
        if not visible:
            self._thread_drawn = None
            return shown
        restore = ctl.chat.take_restore()
        if restore and not str(it["Box"].PlainText or "").strip():
            self._set_box(restore)
        it["ChatNotice"].Text = notice["text"] if notice else ""
        it["ChatAction"].Text = notice["label"] if notice else ""
        # The price beside Send, the rest of the cost sentence in one small line under it (NOL-2876).
        price, rest = chatview.price_parts(view["cost_line"])
        it["Price"].Text = price
        it["ChatCost"].Text = rest
        it["OpenWeb"].ToolTip = ("This chat on nolgia.ai, in your browser." if view["session_url"]
                                 else "NOLGIA Agent on nolgia.ai, in your browser.")
        # One message is one turn: Send waits while the Agent works.
        blocked = bool(ctl.chat_blocker())
        it["Send"].Enabled = not blocked and not view["busy"]
        it["Send"].Text = "Sending..." if ctl.chat.sending else "Send"
        signature = repr((view["hidden"], rows))
        if signature != self._thread_drawn:
            self._thread_drawn = signature
            self.items["Thread"].HTML = chatview.thread_html(view, hint=THREAD_HINT)
            self._scroll_to = chatview.scroll_target(view)
            self._scroll_ticks = 3
        return shown

    def _scroll_thread(self):
        """Scroll the thread to where _draw_chat asked, after the window laid
        itself out again (a notice or answer buttons appearing change the
        thread's height, and with it how far it can scroll). UIManager's
        TextEdit has no scroll position to read; ScrollToAnchor moves it
        without selecting text (MoveCursor selects)."""
        if not self._scroll_to:
            return
        try:
            self.items["Thread"].ScrollToAnchor(self._scroll_to)
        except Exception:
            pass  # scrolling is a nicety
        self._scroll_ticks -= 1
        if self._scroll_ticks <= 0:
            self._scroll_to = None

    def _set_min_size(self):
        """Give the shown window its MinimumSize again: set before the window
        exists, macOS may not apply it to the window it makes."""
        try:
            self.win.MinimumSize = [MIN_WIDTH, MIN_HEIGHT]
        except Exception:
            pass

    def _set_opening_size(self):
        """Give a window that opened taller than DEFAULT_HEIGHT that height,
        and put all of it on the screen (see OPENING_TICKS)."""
        try:
            self._relayout()
            geometry = self._geometry()
            size = _window_size(geometry)
            if size is not None and size[1] > DEFAULT_HEIGHT:
                try:
                    self.win.Resize([size[0], DEFAULT_HEIGHT])
                except Exception:
                    x, y = _window_origin(geometry)
                    self.win.Geometry = [x, y, size[0], DEFAULT_HEIGHT]
                self._relayout()
            bringback.show_whole(TITLE)
        except Exception:
            pass  # the window works at any size

    def _geometry(self):
        geometry = None
        try:
            geometry = self.win.GetGeometry()
        except Exception:
            pass
        return geometry if _window_size(geometry) is not None else self.win.Geometry

    def _keep_min_height(self):
        """Put the window back to MIN_HEIGHT when it was made shorter (see
        HEIGHT_CHECK_TICKS). Windows keeps the minimum itself, so this does
        nothing there; a UIManager that cannot tell the window's size or
        resize it turns the check off (the layout then only shrinks the
        thread, the box and Details)."""
        if self._height_check_off:
            return
        try:
            geometry = self._geometry()
            size = _window_size(geometry)
            if size is None or size[1] >= MIN_HEIGHT:
                return
            width = max(size[0], MIN_WIDTH)
            try:
                self.win.Resize([width, MIN_HEIGHT])
            except Exception:
                x, y = _window_origin(geometry)
                self.win.Geometry = [x, y, width, MIN_HEIGHT]
        except Exception:
            self._height_check_off = True
            return
        self._relayout()

    def _relayout(self):
        """UIManager lays a window out when it is shown. After that an element
        hidden or shown through Hidden keeps the geometry it had (one shown for
        the first time, like the sign-in code card, is drawn over the top of the
        window) until the window recalculates its layout."""
        try:
            self.win.RecalcLayout()
        except Exception:
            pass

    # ------------------------------------------------------------- requests

    def _watch_chat(self):
        """Let progress.py follow the chat turn (on each change of the chat)."""
        chat = self.controller.chat
        try:
            sending = bool(chat.sending)
            rows = chat.messages()
            view = chat.view()
        except Exception:
            return
        self.controller.progress.watch_chat(view, rows, sending)

    def _draw_request(self):
        """The request line: drawn when its words change (each second while a
        request works, for its time)."""
        line = self.controller.progress.line()
        # Working's sign turns: one of its pictures a quarter turn on every signs.TURN_SECONDS (NOL-2876).
        now = time.monotonic() if line and line["state"] == progress_module.WORKING else None
        drawn = (line["state"], line["text"], signs.picture_name(signs.WORKING, now) if now else None) if line else None
        if drawn == self._request_drawn:
            return
        self._request_drawn = drawn
        label = self.items["Request"]
        if line:
            label.Text = request_html(line, now)
            label.ToolTip = line["title"] + "\n" + line["text"]
        if _show(label, bool(line)):
            self._relayout()

    def show_details(self, shown):
        """Show or hide Details, the requests with their steps."""
        self._details_shown = bool(shown)
        self.items["DetailsButton"].Text = HIDE_DETAILS if shown else SHOW_DETAILS
        if shown:
            self._details_drawn = self.controller.progress.version
            self._draw_details()
        if _show(self.items["Details"], shown):
            self._relayout()

    def _on_expanded(self, ev, expanded):
        try:
            item = ev["item"]
            key = (str(item.Text[DETAILS_TIME]), str(item.Text[1]))
        except Exception:
            return
        number = self._details_keys.get(key)
        if number is not None:
            self._expanded[number] = expanded

    def _details_sign(self, row, sign):
        """A Details row's sign: its picture in the State column (a list row takes a picture as its icon, as the
        Grade window's looks do; set, never read). Nothing when the picture is missing: the word says it."""
        where = signs.path(sign)
        if where:
            row.Icon[0] = self.ui.Icon({"File": where})

    def _draw_details(self):
        """Each request (newest first) with its steps under it; the newest
        is open unless the person closed it, older ones closed unless the
        person opened them. Columns (NOL-2876): the state with its sign,
        what, the detail, and the time."""
        tree = self.items["Details"]
        tree.Clear()
        requests = self.controller.progress.details()
        self._details_keys = {}
        if not requests:
            row = tree.NewItem()
            row.Text[0] = ""
            row.Text[1] = "Nothing yet."
            tree.AddTopLevelItem(row)
            return
        for index, request in enumerate(requests):
            parent = tree.NewItem()
            parent.Text[0] = request["word"]
            parent.Text[1] = request["title"]
            parent.Text[2] = request["summary"]
            parent.Text[DETAILS_TIME] = time.strftime("%H:%M:%S", time.localtime(request["started"]))
            parent.ToolTip[1] = request["title"]
            parent.ToolTip[2] = request["summary"]
            self._details_sign(parent, REQUEST_SIGNS.get(request["state"], (signs.STOPPED,))[0])
            self._details_keys[(parent.Text[DETAILS_TIME], parent.Text[1])] = request["number"]
            if request["earlier"]:
                row = tree.NewItem()
                row.Text[1] = "%d earlier step%s" % (request["earlier"], "" if request["earlier"] == 1 else "s")
                parent.AddChild(row)
            for step in request["steps"]:
                row = tree.NewItem()
                row.Text[0] = step["status"]
                row.Text[1] = step["kind"]
                row.Text[2] = step["detail"]
                row.Text[DETAILS_TIME] = time.strftime("%H:%M:%S", time.localtime(step["time"]))
                row.ToolTip[2] = step["detail"]
                self._details_sign(row, STEP_SIGNS.get(step.get("code"), signs.STOPPED))
                parent.AddChild(row)
            tree.AddTopLevelItem(parent)
            # Qt opens an item only once it is in the tree.
            parent.Expanded = bool(self._expanded.get(request["number"], index == 0))

    # ------------------------------------------------------------- run

    def run(self):
        """Show the window and process its events until it closes."""
        self.mark.take(self.window_id)
        self.build()
        ctl = self.controller
        ctl.apply_env()
        if env_flag("NOLGIA_UPDATE_CHECK", ctl.env) is not False:
            ctl.updates.start()
        wanted = env_flag("NOLGIA_BRIDGE_AUTOCONNECT", ctl.env) or ctl.settings.get("connected")
        if wanted and ctl.signed_in:
            ctl.connect()
        elif ctl.settings.get("connected") and not ctl.signed_in:
            ctl.settings.update(connected=False)
        self.refresh(force=True)
        self.win.Show()
        self._set_min_size()
        self._focus_keys()
        self._note_project()
        self.log("NOLGIA window open (plugin %s, DaVinci Resolve %s, Python %s at %s)."
                 % (_plugin_version(), ctl.ops.app_version(), sys.version.split()[0], sys.executable))
        try:
            self.disp.RunLoop()
        finally:
            if not self._closed:
                self._closed = True
                ctl.shutdown(wait=3.0)
            try:
                self.win.Hide()
            except Exception:
                pass
            self._close_request()
            self._close_grade()
            try:
                if self._finish_quit or self._quit_comes_late():
                    self._finish_quit = True
                    self._quit_resolve()
            finally:
                self.mark.release()
        return True

    def _focus_keys(self):
        """Give the keyboard to the chat box, or (signed out) the key catcher,
        so a key typed in the window never reaches Resolve (KEY_CATCHER)."""
        try:
            target = "Box" if not self.items["Box"].Hidden else "KeyCatcher"
            self.items[target].SetFocus()
        except Exception:
            pass

    def _quit_resolve(self):
        """Finish the quit Resolve gave up while this window was open."""
        self.log("Finishing DaVinci Resolve's quit.")
        try:
            self.resolve.Quit()
        except Exception:
            self.log("DaVinci Resolve did not take the quit:\n" + traceback.format_exc())
            return
        if sys.platform.startswith("win") and _own_program():
            # End this script's program now, without Python's and Resolve's
            # own clean up. In Resolve 21.2.2 on Windows 11 a script that
            # ended the usual way after Quit() left Resolve.exe behind with
            # one thread that Windows could not end, about 2 GB of memory in
            # it, 4 times out of 4; ended at once, Resolve was gone in about
            # 6 s every time (NOL-3305). Everything is saved by now.
            self.mark.release()
            os._exit(0)


def _own_program():
    """True when this script runs in a program of its own (Resolve runs each
    script in fuscript), so that ending it ends nothing else."""
    name = os.path.basename(sys.executable or "").lower()
    return name.startswith(("fuscript", "python", "resolvepython"))


# The titles of NOLGIA's own windows, which do not count as Resolve's.
OWN_TITLES = (TITLE, REQUEST_TITLE) + bringback.OTHER_TITLES


def resolve_windows_on_screen():
    """True when DaVinci Resolve (the program that started this script) shows
    a window of its own, False when it shows none, None when that cannot be
    read here (macOS and Linux)."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        resolve_pid = os.getppid()
        found = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != resolve_pid:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            if title.value in OWN_TITLES:
                return True
            found.append(title.value)
            return False

        user32.EnumWindows(proc(visit), 0)
        return bool(found)
    except Exception:
        return None


def _who(ev):
    try:
        return ev["who"]
    except Exception:
        return None


def _show(element, visible):
    """Show or hide an element. True when that changed its state."""
    try:
        hidden = not visible
        if bool(element.Hidden) == hidden:
            return False
        element.Hidden = hidden
        return True
    except Exception:
        return False


def _shorten(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _plugin_version():
    from .core import PLUGIN_VERSION

    return PLUGIN_VERSION


def describe(controller):
    """A one-line state for logs and tests."""
    worker = controller.worker
    return "%s; %s" % (controller.status_line(), worker.state if worker is not None else Status.OFF)


def connection(controller):
    """The top line (NOL-2876, the same words as the Premiere plugin): (sign, word, detail, tip). Connection is not
    a request state: Connected and Paused take a neutral sign (two arrows, two bars), Connecting the arrows dim (with
    the retry's words when it retries), Pausing the bars. A sign in NOLGIA no longer accepts takes the Failed sign and
    the fix ("NOLGIA did not accept your sign in. Sign in again."). Not signed in, Signed out and Signing in take no
    sign. The detail (the Status label under the line, hidden when empty) says what the word does not."""
    ctl = controller
    if ctl.login is not None:
        return None, "Signing in", ctl.status_line(), ""
    worker = ctl.worker
    if worker is not None and worker.state == Status.SIGNED_OUT and _refused(worker.status_text):
        return signs.FAILED, signs.WORDS[signs.FAILED], worker.status_text, ""
    if not ctl.signed_in:
        message = ctl.message or ""
        if _refused(message):
            return signs.FAILED, signs.WORDS[signs.FAILED], message, ""
        if message == "Signed out.":
            return None, "Signed out", "", ""
        return None, "Not signed in", message, ""
    if worker is None:
        if _refused(ctl.message):
            return signs.FAILED, signs.WORDS[signs.FAILED], ctl.message, ""
        return signs.PAUSED, "Paused", ctl.message or "", PAUSED_TIP
    if worker.stopping:
        return signs.PAUSED, "Pausing", "", ""
    state = worker.state
    if state == Status.CONNECTED:
        return signs.CONNECTED, "Connected", "", CONNECTED_TIP
    if state == Status.CONNECTING:
        return signs.CONNECTING, "Connecting", "", ""
    if state == Status.RETRYING:
        return signs.CONNECTING, "Connecting", worker.status_text or "", ""
    if state == Status.SIGNED_OUT:
        return None, "Not signed in", worker.status_text or "", ""
    return signs.PAUSED, "Paused", "", PAUSED_TIP


def _refused(text):
    """A sign in NOLGIA no longer accepts: its one fix is to sign in again."""
    return "sign in again" in (text or "").lower()


def request_html(line, now=None):
    """The request line as the Label draws it: the state's sign (signs.py; Working's turns with `now`) and its word
    in bold in its color, then the rest in plain words (escaped, cut at REQUEST_CHARS)."""
    sign, color = REQUEST_SIGNS.get(line["state"], (signs.STOPPED, signs.COLORS[signs.STOPPED]))
    room = max(20, REQUEST_CHARS - len(line["word"]))
    rest = _shorten(line["rest"], room)
    if line["rest"][:1].isspace():
        rest = " " + rest  # "Working for 0:42", not "Workingfor 0:42"
    return '%s&nbsp;<span style="color:%s"><b>%s</b></span>%s' % (
        signs.img(sign, now), color, html.escape(line["word"]), html.escape(rest))
