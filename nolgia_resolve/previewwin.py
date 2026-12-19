# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The look preview (NOL-2861): a large frame of the clip under the playhead, without a look on the left and with
the look picked in the NOLGIA Grade window on the right, at the Strength dial's value. It follows the pick and the
dial as they change.

It only reads the project. DaVinci Resolve exports the frame under the playhead, as the look pictures do
(gradewin.clip_frame, NOL-2859), and the plugin draws the look on it in Python (thumbs): no color version, no node.
CST IN and CST OUT are the grade's own, as in the look pictures (GradeWindow.picture_input, NOL-2886).
"""

import html

from . import style
from .core.commands import CommandError
from .grading import thumbs
from .gradewin import READING_CST

PREVIEW_ID = "com.nolgia.resolve.preview"
PREVIEW_TITLE = "NOLGIA Preview"
SIZE = (448, 252)       # each of the two pictures, as the window shows them
BUDGET = 0.03           # seconds of work in one tick of the NOLGIA window's timer
AGAIN = "Read the clip under the playhead again"
NO_FOCUS = {"NoFocus": True}


def picture_html(path, caption, size=SIZE):
    """A Label's text that shows a picture with its caption above (Label rich text with <img>: seen showing in
    DaVinci Resolve 21.1.1's UIManager on Windows 11, 2026-12-18)."""
    src = html.escape(path.replace("\\", "/"), quote=True)
    return '<p align="center">%s<br><img src="%s" width="%d" height="%d"></p>' % (
        html.escape(caption), src, size[0], size[1])


class PreviewWindow(object):
    def __init__(self, grade):
        self.grade = grade
        self.panel = grade.panel
        self.ui, self.disp = grade.ui, grade.disp
        self.win = None
        self.visible = False
        self.frame = None
        self.note = None          # why the built-in frame is shown, when it is
        self.painter = None
        self.name = None          # the look picked, in words (None: nothing that has a picture is picked)
        self.source = None
        self.strength = 1.0
        self.shown = {}           # "before", "after": the file each label shows
        self.approximate = False  # a picture shown uses NOLGIA's DCTL math in place of Resolve's own (NOL-2886)

    # ......................................................... the window

    def build(self):
        ui = self.ui
        self.win = self.disp.AddWindow(
            {"ID": PREVIEW_ID, "WindowTitle": PREVIEW_TITLE, "Geometry": [460, 120, 2 * SIZE[0] + 60, SIZE[1] + 170]},
            ui.VGroup({"Spacing": 6}, [
                ui.HGroup({"Weight": 1, "Spacing": 12}, [
                    ui.Label({"ID": "Before", "Text": ""}),
                    ui.Label({"ID": "After", "Text": ""}),
                ]),
                ui.Label({"ID": "PreviewLine", "Text": "", "WordWrap": True, "Weight": 0, "MinimumSize": [0, 54]}),
                ui.HGroup({"Weight": 0}, [
                    ui.Button({"ID": "PreviewAgain", "Text": AGAIN, "Weight": 0, "FocusPolicy": NO_FOCUS}),
                ]),
            ]))
        self.items = self.win.GetItems()
        on = self.win.On
        on.PreviewAgain.Clicked = self.panel._click("PreviewAgain", lambda ev: self.read())
        on[PREVIEW_ID].Close = self.panel._guard(lambda ev: self.hide())

    def show(self):
        if self.win is None:
            self.build()
        self.win.Show()
        self.visible = True
        try:
            self.win.Raise()
        except Exception:
            pass

    def hide(self):
        self.visible = False
        if self.painter is not None:
            self.painter.clear()
        if self.win is not None:
            try:
                self.win.Hide()
            except Exception:
                pass

    # ......................................................... what it shows

    def read(self):
        """The frame of the clip under the playhead (else the built-in frame, with the reason), and both pictures of
        it again."""
        from .gradewin import clip_frame
        frame, why = None, None
        ops = getattr(getattr(self.panel, "controller", None), "ops", None)
        if ops is None:
            why = "NOLGIA is not connected to DaVinci Resolve"
        else:
            self._line("Reading the frame under the playhead from DaVinci Resolve...")
            try:
                frame = clip_frame(ops, self.grade.camera(), self.panel.log, box=SIZE,
                                   clips=self.grade.frame_cameras() if hasattr(self.grade, "frame_cameras") else None)
            except CommandError as err:
                why = str(err)
            except Exception as err:  # the preview never breaks the window
                why = "DaVinci Resolve did not give the frame (%s)" % err
                self.panel.log("Preview: could not read the frame under the playhead: %r" % err)
        if frame is None:
            frame = thumbs.reference_frame(*SIZE)
        self.frame, self.note = frame, why
        # DaVinci Resolve's own Color Space Transform for this clip's camera, read now if it is not yet (a click)
        needed = self.grade.lattices_needed(frame, ops)
        if needed:
            self._line(READING_CST)
            self.grade.read_lattices(needed, force=True)
        if self.painter is None:
            self.painter = thumbs.Painter(self.grade._cache(), self.panel.log, SIZE, scale=1)
        self.painter.keep_frame(frame.key)
        self.shown = {}
        self._queue()

    def follow(self, name, source, strength):
        """The look picked in the Grade window (name None: a row with no picture, or none) at a strength, 0 to 1."""
        self.name, self.source, self.strength = name, source, strength
        if self.frame is not None:
            self._queue()

    def _queue(self):
        self.painter.clear()
        self.approximate = False
        for tag, source, strength in (("before", thumbs.NoLook(), 1.0), ("after", self.source, self.strength)):
            if source is None:
                self.shown.pop(tag, None)
                self._set(tag, None)
                continue
            # the reference match (NOL-2878) is on the right only, at the dial's strength as the grade lays it
            frame, out, pair = self.grade.picture_input(self.frame, source,
                                                        match=strength if tag == "after" else None)
            self.approximate = self.approximate or pair.approximate
            path = self.painter.add(tag, frame, source, strength, out)
            if path:
                self._set(tag, path)
        self._line()

    def tick(self):
        """From the NOLGIA window's timer: work on the pictures for about BUDGET seconds. True when there was work."""
        if not self.visible or self.painter is None or not self.painter.busy:
            return False
        for tag, path, why in self.painter.step(BUDGET):
            self._set(tag, path, why)
        self._line()
        return True

    def _set(self, tag, path, why=None):
        if self.win is None:
            return
        label = self.items["Before" if tag == "before" else "After"]
        if path:
            self.shown[tag] = path
            caption = "Without a look" if tag == "before" else "%s at %d%%" % (self.name, round(self.strength * 100))
            if getattr(self.grade, "ref_stats", None) is not None:
                caption = ("Without a look or the reference match" if tag == "before" else
                           "%s, matched to the reference, at %d%%" % (self.name, round(self.strength * 100)))
            label.Text = picture_html(path, caption)
        elif tag == "after" and self.source is None:
            label.Text = "Pick a look or a LUT in the Grade window to see it here."
        elif why:
            label.Text = "No picture of %s: %s" % (self.name, html.escape(why))

    def _line(self, text=None):
        """The words under the pictures. For a clip, two lines (NOL-2876): the clip, the time and the camera; then,
        small, how NOLGIA knows (what it measured) and that nothing in the project changes."""
        if text is None:
            if self.frame is None:
                text = ""
            else:
                source = self.frame.source
                if source.get("short"):
                    first, second = "The frame: %s." % source["short"], _sentence(source.get("how") or "")
                    if source.get("graded"):
                        second += " The clip has %s already, so the look shows on top of it." % source["graded"]
                else:
                    first, second = "The frame: %s." % self.frame.what, ""
                    if self.note and source.get("kind") == "reference":
                        first = "The frame: %s: %s." % (self.frame.what, self.note.rstrip("."))
                second += self.grade.approximate_note(self.approximate, "It is")
                if self.painter is not None and self.painter.busy:
                    second += " Drawing the preview..."
                else:
                    second += " NOLGIA draws it here: nothing in the project changes."
                text = '%s<br><span style="color:%s; font-size:small">%s</span>' % (
                    html.escape(first), style.SECONDARY, html.escape(second.strip()))
        if self.win is not None:
            try:
                self.items["PreviewLine"].Text = text
            except Exception:
                pass


def _sentence(text):
    """How NOLGIA knows, as a sentence: its first letter up, one stop at the end."""
    text = text.strip().rstrip(".")
    return (text[:1].upper() + text[1:] + ".") if text else ""
