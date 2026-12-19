# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The state signs (NOL-2876): one shape and one color for each state, always with its word, the same in the
Resolve, Premiere and Final Cut plugins.

    Working          a half filled circle that turns, white     (four pictures, swapped on the window's timer)
    Waiting for you  a diamond, amber
    Finished         a check in a filled circle, green
    Failed           a cross in a filled circle, red
    Stopped          a square, gray: Stopped, Denied (the person clicked Deny), Not answered in time
    Answered         a check, gray: a question the person answered (settled by them)

Only these states carry a hue. Backlight Blue (style.ACCENT) fills the one main button of a window and nothing
else, so blue never means a state. Connection is not a state: Connected and Paused take a neutral sign (two arrows,
two bars), Connecting the arrows dim; a reason the person must fix takes the Failed sign.

The signs are small pictures, made by tools/make_signs.py (64 x 64) and shown at SIZE px: typed as text, DaVinci
Resolve 21.1.1 drew the half circles at half size and the diamond as a color emoji that ignores its color (NOL-2876
stage 1, probe 1), while a picture in a label's rich text and on a button drew sharp (probes 2 and 3). Qt reads a
picture only from a file, and the plugin runs from nolgia_resolve.zip, so the pictures are copied once into NOLGIA's
config folder when they are not in a folder already.
"""

import html
import os
import pkgutil

WORKING = "working"
WAITING = "waiting"
FINISHED = "finished"
FAILED = "failed"
STOPPED = "stopped"
ANSWERED = "answered"
CONNECTED = "connected"
CONNECTING = "connecting"
PAUSED = "paused"
SETTINGS_CLOSED = "settings-closed"
SETTINGS_OPEN = "settings-open"

COLORS = {WORKING: "#E6E6E6", WAITING: "#F2C14E", FINISHED: "#7BD88F", FAILED: "#FF7B72", STOPPED: "#B4B4B4",
          ANSWERED: "#B4B4B4", CONNECTED: "#E6E6E6", CONNECTING: "#E6E6E6", PAUSED: "#E6E6E6"}
WORDS = {WORKING: "Working", WAITING: "Waiting for you", FINISHED: "Finished", FAILED: "Failed", STOPPED: "Stopped",
         ANSWERED: "Answered"}
TURNS = 4                 # Working's pictures, a quarter turn apart (working-0 .. working-3)
TURN_SECONDS = 0.25       # each one shows this long: a whole turn a second
SIZE = 13                 # px, beside text of DaVinci Resolve's UI font
NAMES = tuple("working-%d" % k for k in range(TURNS)) + (WAITING, FINISHED, FAILED, STOPPED, ANSWERED, CONNECTED,
                                                          CONNECTING, PAUSED, SETTINGS_CLOSED, SETTINGS_OPEN)

_folder = None


def picture_name(sign, now=None):
    """The picture of a sign: Working's turns with the clock (time.monotonic(), None: the first one)."""
    if sign == WORKING:
        turn = 0 if now is None else int(now / TURN_SECONDS) % TURNS
        return "working-%d" % turn
    return sign


def folder():
    """A folder on disk that holds the pictures, or None when there is none and none could be made."""
    global _folder
    if _folder is not None:
        return _folder
    here = os.path.dirname(os.path.abspath(__file__))
    if all(os.path.isfile(os.path.join(here, name + ".png")) for name in NAMES):
        _folder = here
        return _folder
    try:
        from .. import paths

        target = os.path.join(paths.config_dir(), "signs")
        os.makedirs(target, exist_ok=True)
        for name in NAMES:
            data = pkgutil.get_data(__name__, name + ".png")
            path = os.path.join(target, name + ".png")
            if not data:
                return None
            try:
                with open(path, "rb") as handle:
                    if handle.read() == data:
                        continue
            except OSError:
                pass
            with open(path + ".tmp", "wb") as handle:
                handle.write(data)
            os.replace(path + ".tmp", path)
    except Exception:
        return None
    _folder = target
    return _folder


def path(sign, now=None):
    """The file of a sign's picture (see picture_name), or None."""
    where = folder()
    return os.path.join(where, picture_name(sign, now) + ".png") if where else None


def img(sign, now=None, size=SIZE):
    """The sign as a Label's rich text (an <img>), or "" when its picture is missing: the word still says it."""
    file = path(sign, now)
    if not file:
        return ""
    return '<img src="%s" width="%d" height="%d" align="middle">' % (
        html.escape(file.replace("\\", "/"), quote=True), size, size)


def line_html(sign, word, rest="", now=None):
    """A state as one line of a Label: the sign, the word in bold in the sign's color, then the rest in plain words
    (escaped). A sign of None is a hint: no picture, no color."""
    if sign is None:
        return "<b>%s</b>%s" % (html.escape(word), html.escape(rest))
    return '%s&nbsp;<span style="color:%s"><b>%s</b></span>%s' % (
        img(sign, now), COLORS.get(sign, COLORS[STOPPED]), html.escape(word), html.escape(rest))
