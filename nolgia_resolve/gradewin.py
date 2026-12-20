# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The "NOLGIA Grade" window: the film look library and one-click correction, run
by the person in this DaVinci Resolve (no agent, no NOLGIA credits).

It runs the same `grade` command an agent sends (grading/engine.py), on
Resolve's main thread, from the person's own click. A click that waited while
Resolve was busy does nothing, as everywhere in the NOLGIA window.
"""

import os
import shutil
import tempfile
import time
import uuid

from . import bringback, signs, style
from .core.commands import CommandError
from .grading import camera as K
from .grading import colour as C
from .grading import engine, lattice, looks, reference, refmatch, thumbs, userluts

GRADE_ID = "com.nolgia.resolve.grade"
GRADE_TITLE = "NOLGIA Grade"
NO_FOCUS = {"NoFocus": True}
CAMERAS = [("auto", "Auto (from each clip)")] + [(k, K.label(k)) for k in engine.CAMERA_CHOICES]
# Each clip's camera before grading (NOL-2868): the list Find each clip's camera fills, and one clip's camera set there.
FIND_CAMERAS = "Find each clip's camera"
SET_CLIP_CAMERA = "Use for the selected clip"
CAMERAS_HINT = "Find each clip's camera to see, before grading, what NOLGIA reads each clip as and how it knows."
# CST OUT's output gamma (NOL-2865). Automatic: Rec.709-A when DaVinci Resolve runs on macOS, else Gamma 2.4.
GAMMAS = [("auto", "Automatic"), ("gamma 2.4", "Gamma 2.4"), ("rec709-a", "Rec.709-A")]
SCOPES = [("all", "All clips on the timeline"), ("selected", "Selected clips"), ("current", "The clip under the playhead")]
NO_LOOK = "No look (correction only)"
PICTURE = thumbs.SIZE  # each row's picture (NOL-2859): Tree.IconSize and TreeItem.Icon, in DaVinci Resolve 21.1.1
# Each row's picture as the list shows it in the look column (NOL-2876): smaller than PICTURE, so DaVinci Resolve
# shrinks the picture to fit with its shape kept, and more looks show at once.
ICON = (112, 63)
REFRESH = "Refresh pictures from the clip under the playhead"
FOLLOW = "Pictures follow the Strength dial"
PREVIEW_CLIP = "Preview on this clip"
# The person's own looks (NOL-2862): .cube files picked with DaVinci Resolve's own file dialog (fusion.RequestFile, as in
# Resolve's Workflow Integrations example) or a folder (fusion.RequestDir), read in place, never copied.
IMPORT_LOOK = "Import a look"
IMPORT_FOLDER = "Import a folder"
REMOVE_LOOK = "Remove from the list"
ADD_PATH = "Add"
MADE_FOR = userluts.made_for_choices()
NOT_KNOWN = "Pick what it is made for"
PICK_DIALOG = "Import a look: pick one or more .cube files"
PICK_FOLDER_DIALOG = "Import a folder of looks (.cube files)"
ADD_REF = "Add pictures"
REMOVE_REF = "Remove picture"
NO_REF = "None: no reference match"
PICK_REF_DIALOG = "Match to pictures: pick one or more pictures"
REF_FIT_PIXELS = 16000  # the pixels of a frame the pictures' reference match is fitted on (every nth)
PICTURE_BUDGET = 0.03  # seconds of picture work in one tick of the NOLGIA window's timer (every 50 ms)
# The transform the window's grade uses (engine: Resolve's own Color Space Transform), so the pictures' too (NOL-2886).
TRANSFORM = "native"
READING_CST = ("Reading DaVinci Resolve's own Color Space Transform for the pictures (once for this version of "
               "DaVinci Resolve)...")
FOOT = ("Runs in DaVinci Resolve on this computer: no NOLGIA credits. Each clip gets a new color version, "
        "NOLGIA grade, with labeled nodes you can adjust; your own grade stays in the clip's Versions menu.")
HINT = "Pick a look, or none, then Correct and grade."
# The window (NOL-2876): two columns, each control's label this wide; the window is never narrower than its widest
# row (UIManager), which sets its smallest width, not MIN_WIDTH.
LABEL_WIDTH = 100
MIN_WIDTH = 620
# The height the two columns need. DaVinci Resolve 21.1.1 let the window be made shorter (551 px, NOL-2876), and the
# camera list then spilled under the row below it, so each tick puts the window back to this height (_keep_height).
MIN_HEIGHT = 660
# The band's status: a sign and its word by what happened (signs.py). A hint carries no sign.
WORKING, FINISHED, FAILED = signs.WORKING, signs.FINISHED, signs.FAILED


class GradeWindow(object):
    def __init__(self, panel):
        self.panel = panel
        self.ui = panel.ui
        self.disp = panel.disp
        self.win = None
        # The pictures (NOL-2859): the frame they show, what makes them, and each row's look.
        self.frame = None   # the clip's frame in its code values as DaVinci Resolve exports it, or the built-in frame
        self.want_frame = False
        self.painter = None
        self.sources = {}
        self.display = {}   # a look's Source key: whether the look ends on a display picture (its CST OUT, NOL-2886)
        self.picture_rows = []
        self.pictures = {}  # the row's place in picture_rows: the picture's file
        self.painting_since = None
        self.preview = None  # the look preview (NOL-2861), made on the first Preview on this clip
        self.clip_answers = {}  # clip number: its camera answer, shown in ClipCameras (NOL-2868)
        self.clip_cameras = {}  # clip number: the camera the person set for it there, sent as `cameras`
        # CST IN and CST OUT as the grade uses them (NOL-2886): Resolve's own read as lattices, else the DCTL math.
        self.colors = None
        self.frames = {}          # (frame key, CST IN key): the frame in DWG/DI
        self.want_lattice = None  # the nodes to read from DaVinci Resolve on the next tick
        self.lattice_why = None   # why they are not read, in words
        self.approximate = False  # some picture shown uses NOLGIA's DCTL math in place of Resolve's own
        self.force_lattice = False  # Refresh asks DaVinci Resolve again after a refusal
        # The reference pictures (NOL-2878): kept on this computer (reference.kept), read by DaVinci Resolve once.
        self.ref_stats = None     # their numbers pooled (refmatch.stats), None until read
        self.ref_key = None       # names the pictures and the CST IN they were read through
        self.ref_why = None       # why they are not read, in words
        self.ref_fits = {}        # (frame key, ref_key): the match fitted on that frame
        self.ref_frames = {}      # (frame key, ref_key, strength): the frame as REF TONE and REF COLOR leave it
        self._height_check_off = False

    def show(self):
        """Open the window, or bring it back when it is open: out of the Dock
        or taskbar, onto a screen, in front (bringback.py)."""
        if self.win is None:
            self.build()
        bringback.bring_back(self.win, GRADE_TITLE)

    def hide(self):
        if self.preview is not None:
            self.preview.hide()
        if self.win is not None:
            try:
                self.win.Hide()
            except Exception:
                pass

    def build(self):
        ui = self.ui
        small = ui.Font({"PointSize": style.SMALL_PT})
        small_bold = ui.Font({"PointSize": style.SMALL_PT, "Bold": True})
        title = ui.Font({"PointSize": 10, "Bold": True})

        def label(text, width=LABEL_WIDTH):
            return ui.Label({"Text": text, "Weight": 0, "MinimumSize": [width, 0]})

        def quiet(element_id, text):
            return ui.Button({"ID": element_id, "Text": text, "Weight": 0, "FocusPolicy": NO_FOCUS,
                              "StyleSheet": style.QUIET_BUTTON})

        def heading(text):
            return ui.Label({"Text": text, "Weight": 0, "Font": small_bold, "StyleSheet": style.SECTION_LABEL})

        # Two columns in the order of the work (NOL-2876): 1 Clips and camera, then 2 Look; one band under them with
        # what happened and the buttons that grade, Correct and grade the one filled button.
        clips = ui.VGroup({"Weight": 1, "Spacing": 8}, [
            ui.Label({"Text": "1  Clips and camera", "Font": title, "Weight": 0}),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [label("Clips"), ui.ComboBox({"ID": "Clips", "FocusPolicy": NO_FOCUS})]),
            # Each button under its menu, not beside it: a camera name and a button on one row set the window's
            # smallest width (measured in DaVinci Resolve 21.1.1: 971 px with them beside, NOL-2876).
            ui.HGroup({"Weight": 0, "Spacing": 4}, [label("Camera"), ui.ComboBox({"ID": "Camera", "FocusPolicy": NO_FOCUS})]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [label(""), quiet("FindCameras", FIND_CAMERAS), ui.HGap(0, 1)]),
            ui.Tree({"ID": "ClipCameras", "Weight": 1, "MinimumSize": [0, 96], "RootIsDecorated": False,
                     "AlternatingRowColors": True, "SelectionMode": "SingleSelection", "FocusPolicy": NO_FOCUS}),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                label("Selected"),
                ui.ComboBox({"ID": "ClipCamera", "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [label(""), quiet("SetClipCamera", SET_CLIP_CAMERA), ui.HGap(0, 1)]),
            ui.VGap(8, 0),
            heading("CORRECTION"),
            ui.CheckBox({"ID": "Correct", "Text": "Balance and expose each clip", "Checked": True,
                         "FocusPolicy": NO_FOCUS, "Weight": 0}),
            ui.CheckBox({"ID": "Skin", "Text": "Skin line", "Checked": True, "FocusPolicy": NO_FOCUS, "Weight": 0}),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                label("Match to clip"),
                ui.SpinBox({"ID": "Hero", "Minimum": 0, "Maximum": 999, "Value": 0, "FocusPolicy": NO_FOCUS,
                            "SpecialValueText": "none (balance each clip)"}),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                label("Match to pictures"),
                ui.ComboBox({"ID": "RefPictures", "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                label(""),
                quiet("AddRef", ADD_REF),
                quiet("RemoveRef", REMOVE_REF),
                ui.LineEdit({"ID": "RefPath", "PlaceholderText": "Or paste the path of a picture",
                             "FocusPolicy": {"ClickFocus": True}}),
                quiet("AddRefPath", ADD_PATH),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [label("Output gamma"), ui.ComboBox({"ID": "Gamma", "FocusPolicy": NO_FOCUS})]),
        ])
        look = ui.VGroup({"Weight": 1, "Spacing": 8}, [
            ui.Label({"Text": "2  Look", "Font": title, "Weight": 0}),
            # Three lines of small type, the column's width: the frame, the camera and how NOLGIA knows.
            ui.Label({"ID": "PicturesFrom", "Text": "", "WordWrap": True, "Weight": 0, "MinimumSize": [0, 44],
                      "Font": small, "StyleSheet": style.NOTE_LABEL, "Alignment": {"AlignTop": True, "AlignLeft": True}}),
            ui.HGroup({"Weight": 0}, [quiet("RefreshPictures", REFRESH), ui.HGap(0, 1)]),
            ui.Tree({"ID": "Looks", "Weight": 1, "RootIsDecorated": False, "AlternatingRowColors": True,
                     "SelectionMode": "SingleSelection", "FocusPolicy": NO_FOCUS, "IconSize": list(ICON)}),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                label("Strength", 64),
                ui.Slider({"ID": "Strength", "Minimum": 0, "Maximum": 100, "Value": 100, "Orientation": "Horizontal",
                           "FocusPolicy": NO_FOCUS}),
                ui.Label({"ID": "StrengthValue", "Text": "100%", "Weight": 0, "MinimumSize": [44, 0]}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.CheckBox({"ID": "FollowStrength", "Text": FOLLOW, "Checked": False, "FocusPolicy": NO_FOCUS}),
                quiet("PreviewClip", PREVIEW_CLIP),
            ]),
            ui.VGap(8, 0),
            heading("YOUR LUTS"),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                quiet("ImportLook", IMPORT_LOOK),
                quiet("ImportFolder", IMPORT_FOLDER),
                quiet("RemoveLook", REMOVE_LOOK),
                ui.HGap(0, 1),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                ui.Label({"Text": "Made for", "Weight": 0, "Alignment": {"AlignLeft": True, "AlignVCenter": True},
                          "MinimumSize": [64, 0]}),
                ui.ComboBox({"ID": "MadeFor", "FocusPolicy": NO_FOCUS, "Enabled": False}),
            ]),
            ui.HGroup({"Weight": 0, "Spacing": 4}, [
                ui.LineEdit({"ID": "Folder", "PlaceholderText": "Or paste the path of a .cube file or a folder of them",
                             "FocusPolicy": {"ClickFocus": True}}),
                quiet("AddFolder", ADD_PATH),
                quiet("OpenPage", "Open download page"),
            ]),
        ])
        layout = ui.VGroup({"Spacing": 8}, [
            ui.HGroup({"Weight": 1, "Spacing": 24}, [clips, look]),
            ui.Label({"Text": "", "Weight": 0, "StyleSheet": style.RULE, "MinimumSize": [10, 1],
                      "MaximumSize": style.RULE_MAX}),
            # The band: what happened, with its sign, then the buttons, Correct and grade filled and last.
            ui.HGroup({"Weight": 0, "Spacing": 8}, [
                ui.Label({"ID": "GradeSign", "Text": "", "Weight": 0,
                          "Alignment": {"AlignTop": True, "AlignLeft": True}}),
                ui.Label({"ID": "GradeStatus", "Text": HINT, "WordWrap": True, "MinimumSize": [0, 36],
                          "Alignment": {"AlignTop": True, "AlignLeft": True}}),
                # At their own height, at the top of the band (a button in a row grows to the row's height).
                ui.VGroup({"Weight": 0, "Spacing": 0}, [
                    ui.HGroup({"Weight": 0, "Spacing": 8}, [
                        quiet("InstallAll", "Add all looks to the LUT list"),
                        ui.Button({"ID": "LookOnly", "Text": "Change look only", "Weight": 0, "FocusPolicy": NO_FOCUS}),
                        ui.Button({"ID": "Apply", "Text": "Correct and grade", "Weight": 0, "FocusPolicy": NO_FOCUS,
                                   "StyleSheet": style.MAIN_BUTTON}),
                    ]),
                    ui.VGap(0, 1),
                ]),
            ]),
            ui.Label({"Text": FOOT, "WordWrap": True, "Weight": 0, "MinimumSize": [0, 30], "Font": small,
                      "StyleSheet": style.NOTE_LABEL, "Alignment": {"AlignTop": True, "AlignLeft": True}}),
            ui.Label({"ID": "NamesNote", "Text": looks.NON_AFFILIATION, "WordWrap": True, "Weight": 0,
                      "MinimumSize": [0, 30], "Font": small, "StyleSheet": style.NOTE_LABEL,
                      "Alignment": {"AlignTop": True, "AlignLeft": True}}),
        ])
        self.win = self.disp.AddWindow({"ID": GRADE_ID, "WindowTitle": GRADE_TITLE,
                                        "Geometry": [420, 80, 1040, 760], "MinimumSize": [MIN_WIDTH, MIN_HEIGHT]},
                                       layout)
        items = self.items = self.win.GetItems()
        _show(items["GradeSign"], False)  # a hint first: no sign
        tree = items["Looks"]
        tree.ColumnCount = 3
        tree.SetHeaderLabels(["Family", "Look", "What it does"])
        for column, width in enumerate((70, ICON[0] + 190, 420)):  # the look column's half of the window
            tree.ColumnWidth[column] = width
        # The first tick after the window shows reads the frame (the clip under the playhead, else the built-in one),
        # so the window is on screen before DaVinci Resolve exports it.
        self.want_frame = True
        self._fill_tree()
        items["MadeFor"].AddItem(NOT_KNOWN)
        for _key, label in MADE_FOR:
            items["MadeFor"].AddItem(label)
        for _key, label in CAMERAS:
            items["Camera"].AddItem(label)
        for _key, label in CAMERAS[1:]:
            items["ClipCamera"].AddItem(label)
        clip_tree = items["ClipCameras"]
        clip_tree.ColumnCount = 3
        clip_tree.SetHeaderLabels(["Clip", "Camera", "How NOLGIA knows"])
        for column, width in enumerate((150, 190, 520)):
            clip_tree.ColumnWidth[column] = width
        self._show_cameras({})
        self._fill_refs()
        for _key, label in SCOPES:
            items["Clips"].AddItem(label)
        auto = engine.cst.output_gamma()[0]
        for key, label in GAMMAS:
            items["Gamma"].AddItem("%s (%s on %s)" % (label, engine.cst.OUTPUT_GAMMAS[auto][1],
                                                      engine.cst.system_name()) if key == "auto" else label)
        on = self.win.On
        click = self.panel._click
        on.Strength.ValueChanged = self.panel._guard(self._on_strength)
        on.Apply.Clicked = click("Apply", lambda ev: self._run("apply"))
        on.LookOnly.Clicked = click("LookOnly", lambda ev: self._run("look"))
        on.InstallAll.Clicked = click("InstallAll", lambda ev: self._install_all())
        on.AddFolder.Clicked = click("AddFolder", lambda ev: self._add_folder())
        on.ImportLook.Clicked = click("ImportLook", lambda ev: self.import_looks())
        on.ImportFolder.Clicked = click("ImportFolder", lambda ev: self.import_folder())
        on.RemoveLook.Clicked = click("RemoveLook", lambda ev: self.remove_look())
        on.MadeFor.CurrentIndexChanged = self.panel._guard(lambda ev: self._made_for_changed())
        on.OpenPage.Clicked = click("OpenPage", lambda ev: self._open_page())
        on.RefreshPictures.Clicked = click("RefreshPictures", lambda ev: self.refresh_pictures())
        on.FollowStrength.Clicked = self.panel._guard(lambda ev: self._queue_pictures())
        on.PreviewClip.Clicked = click("PreviewClip", lambda ev: self.preview_on_clip())
        on.FindCameras.Clicked = click("FindCameras", lambda ev: self.find_cameras())
        on.SetClipCamera.Clicked = click("SetClipCamera", lambda ev: self.set_clip_camera())
        on.AddRef.Clicked = click("AddRef", lambda ev: self.add_refs())
        on.RemoveRef.Clicked = click("RemoveRef", lambda ev: self.remove_ref())
        on.AddRefPath.Clicked = click("AddRefPath", lambda ev: self._add_ref_path())
        on.Looks.CurrentItemChanged = self.panel._guard(lambda ev: self._picked())
        on.Gamma.CurrentIndexChanged = self.panel._guard(lambda ev: self._gamma_changed())
        on[GRADE_ID].Close = self.panel._guard(lambda ev: self.hide())
        return self.win

    # ......................................................... reading the form

    def _on_strength(self, ev):
        self.items["StrengthValue"].Text = "%d%%" % int(self.items["Strength"].Value)
        if self.items["FollowStrength"].Checked:
            self._queue_pictures()  # each look's answers on the frame are kept: only the mix and CST OUT again
        self._follow_preview()

    def _fill_tree(self):
        """NOLGIA's looks, then Resolve's own LUTs and the person's, then the makers' free LUTs."""
        tree = self.items["Looks"]
        tree.Clear()
        self.picture_rows = []
        row = tree.NewItem()
        row.Text[0] = ""
        row.Text[1] = NO_LOOK
        row.Text[2] = "Color management and correction, no look."
        tree.AddTopLevelItem(row)
        self.rows = [("none", None)]
        self._picture_row(row, self._source_key("none", None), thumbs.NoLook, False)
        for look in looks.LOOKS:
            row = tree.NewItem()
            row.Text[0] = look.family
            row.Text[1] = look.name
            row.Text[2] = look.description
            row.ToolTip[2] = look.description
            tree.AddTopLevelItem(row)
            self.rows.append(("look", look.slug))
            self._picture_row(row, self._source_key("look", look.slug), lambda look=look: thumbs.look_source(look),
                              look.ends_on_display)
        self._add_lut_rows()
        self._queue_pictures()

    def _add_lut_rows(self, entries=None):
        """The person's LUTs first, beside NOLGIA's looks (NOL-2862), then Resolve's own, under their own names, then
        the makers' free LUTs to download. A LUT the person imported or added with a folder is listed even when NOLGIA
        cannot tell what it is made for (no picture until they pick it under Made for)."""
        tree = self.items["Looks"]
        if entries is None:
            try:
                entries = userluts.index()
            except Exception as err:  # a folder that cannot be read never breaks the window
                self.panel.log("Could not list the LUTs on this computer: %s" % err)
                entries = []
        self.lut_rows = {}
        mine = [e for e in entries if e["group"] == userluts.YOURS]
        for e in mine + [e for e in entries if e["group"] != userluts.YOURS]:
            if e.get("output") == "dci-p3" or (e["input"] == "unsupported" and not e.get("imported")):
                continue
            row = tree.NewItem()
            row.Text[0] = e["group"]
            row.Text[1] = e["name"]
            row.Text[2] = lut_words(e)
            row.ToolTip[2] = row.Text[2]
            tree.AddTopLevelItem(row)
            self.rows.append(("lut", e))
            self.lut_rows[userluts.same_path(e["path"])] = row
            self._lut_picture(row, e)
        for item in userluts.OFFICIAL:
            row = tree.NewItem()
            row.Text[0] = "Free from the maker"
            row.Text[1] = item["name"]
            row.Text[2] = "%s Opens %s's own page. NOLGIA is not affiliated with %s." % (item["what"], item["maker"], item["maker"])
            row.ToolTip[2] = item["url"]
            tree.AddTopLevelItem(row)
            self.rows.append(("official", item))

    # ......................................................... pictures (NOL-2859)

    def _cache(self):
        if getattr(self, "cache", None) is None:
            self.cache = thumbs.default_cache()
        return self.cache

    @staticmethod
    def _source_key(kind, value):
        """The name a row's look has in self.sources: one Source per look, for its row and the preview."""
        if kind == "none":
            return "none"
        if kind == "look":
            return "look:" + value
        if kind == "lut":
            return "lut:%s:%s" % (value["path"], value["input"])
        return None

    def _lut_picture(self, row, e):
        """A LUT row's picture, as the grade lays the LUT: anything but a working space LUT ends on a display picture
        (engine.look_path). None while NOLGIA cannot tell what the LUT is made for."""
        if e["input"] == "unsupported":
            return
        self._picture_row(row, self._source_key("lut", e),
                          lambda e=dict(e): thumbs.cube_source(e["path"], e["input"], e["name"]),
                          e["input"] not in ("dwg", "acescct"))

    def _picture_row(self, row, key, make, display):
        """A row that gets a picture: its look (one Source per look, shared by every picture of it), and whether the
        look ends on a display picture, which keeps NOLGIA's display DCTL as the grade's CST OUT."""
        source = self.sources.get(key)
        if source is None:
            source = self.sources[key] = make()
        self.display[source.key] = bool(display)
        self.picture_rows.append((row, source))

    # ......................................................... CST IN and CST OUT (NOL-2886)

    def _colors(self):
        if self.colors is None:
            self.colors = lattice.Colors(lattice.Store(lattice.default_store_folder()), self.panel.log)
        return self.colors

    def picture_gamma(self):
        """The output gamma the window's grade uses: the Output gamma menu ("auto": by the system)."""
        if self.win is None:
            return "auto"
        return GAMMAS[max(0, min(len(GAMMAS) - 1, int(self.items["Gamma"].CurrentIndex)))][0]

    def _frame_camera(self, frame):
        """The camera whose CST IN the frame needs: its own for a clip ("rec709" when it is not log, or when the
        project is color managed and the frame is as Resolve shows it), None for the built-in frame (in DWG/DI)."""
        if frame is None or frame.source.get("kind") != "clip":
            return None
        return frame.source.get("camera") or "rec709"

    def picture_input(self, frame, source, match=None):
        """(the frame in DWG/DI, CST OUT, lattice.Pair) for a picture of `frame` with `source`'s look, as the grade
        would convert it; with `match` (a strength, 0 to 1) and reference pictures read, the frame as REF TONE and
        REF COLOR at that strength leave it."""
        colors = self._colors()
        colors.transform, colors.output_gamma = TRANSFORM, self.picture_gamma()
        pair = colors.pair(self._frame_camera(frame), self.display.get(source.key, False))
        key = (frame.key, pair.cst_in.key if pair.cst_in is not None else "")
        converted = self.frames.get(key)
        if converted is None:
            converted = thumbs.converted(frame, pair.cst_in)
            if len(self.frames) > 4:
                self.frames.pop(next(iter(self.frames)))
            self.frames[key] = converted
        if match is not None:
            converted = self._matched(converted, match)
        return converted, pair.cst_out, pair

    def lattices_needed(self, frame, ops):
        """The nodes of DaVinci Resolve's own the pictures of this frame need and NOLGIA has not read; sets why they
        cannot be read when that is so."""
        colors = self._colors()
        colors.transform, colors.output_gamma = TRANSFORM, self.picture_gamma()
        self.lattice_why = None
        if ops is None:
            self.lattice_why = "NOLGIA is not connected to DaVinci Resolve"
            return []
        try:
            project = ops.project()
        except CommandError as err:
            self.lattice_why = str(err).rstrip(".")
            return []
        except Exception as err:
            self.lattice_why = "DaVinci Resolve did not give the project (%s)" % err
            return []
        colors.science = engine.Grader(ops).project_science(project)[0]
        if engine.call(ops.resolve, "GetCurrentPage") is None:
            # right after DaVinci Resolve starts: no page, and Resolve imports nothing (ops.require_page)
            self.lattice_why = "DaVinci Resolve shows its Project Manager: open a project"
            return []
        try:
            timeline = ops.timeline(project)  # CommandError when there is none
        except Exception:
            timeline = None
        if timeline is None:
            # an empty project (Resolve's Untitled Project at start): its temporary timeline would leave it with
            # unsaved changes, and Resolve could ask to save it when the person opens their own. A lattice is kept
            # on disk, so the first project with a timeline reads it once for every project after.
            self.lattice_why = "it is read when a timeline is open"
            return []
        try:
            colors.store.resolve_version = ops.app_version()
        except Exception:
            colors.store.resolve_version = ""
        if not colors.store.resolve_version:
            self.lattice_why = "DaVinci Resolve did not say its version"
            return []
        return colors.needed(self._frame_camera(frame))

    def read_lattices(self, nodes, force=False):
        """Ask DaVinci Resolve for these nodes' lattices now (lattice.make: a timeline of its own, deleted after)."""
        ops = getattr(getattr(self.panel, "controller", None), "ops", None)
        ok, why = self._colors().make_missing(ops, nodes, force=force)
        if not ok:
            self.lattice_why = why

    def _gamma_changed(self):
        """The Output gamma menu changed: the pictures and the preview follow it (CST OUT)."""
        if self.win is None or self.frame is None:
            return
        if reference.kept():
            self._read_refs()  # the pictures come in through the CST IN for this gamma
        ops = getattr(getattr(self.panel, "controller", None), "ops", None)
        needed = self.lattices_needed(self.frame, ops)
        if needed:
            self.want_lattice = needed
            self._pictures_line(READING_CST)
            return
        self._queue_pictures()
        self._follow_preview()

    def _queue_pictures(self):
        """Ask for every row's picture of the frame: from the cache at once, else made a step at a time (tick)."""
        self.pictures = {}
        if self.frame is None or self.win is None:
            return
        if self.painter is None:
            self.painter = thumbs.Painter(self._cache(), self.panel.log)
        self.painter.clear()
        self.painter.keep_frame(self.frame.key)
        self.painter.made = self.painter.cached = 0
        self.painter.seconds = 0.0
        self.painting_since = time.monotonic()
        self.first_picture = None
        self.approximate = False
        for tag, (row, source) in enumerate(self.picture_rows):
            frame, out, pair = self.picture_input(self.frame, source, match=self.picture_strength())
            self.approximate = self.approximate or pair.approximate
            path = self.painter.add(tag, frame, source, self.picture_strength(), out)
            if path:
                self._set_picture(tag, path)
        if not self.painter.busy:
            self._pictures_done()
        self._pictures_line()

    def _pictures_done(self):
        seconds = time.monotonic() - self.painting_since if self.painting_since else 0.0
        self.last_fill = {"rows": len(self.picture_rows), "pictures": len(self.pictures), "seconds": round(seconds, 2),
                          "first_seconds": self.first_picture, "made": self.painter.made, "cached": self.painter.cached}
        strength = self.picture_strength()
        if strength < 1.0 and not self.painter.made:
            return  # the dial moved over pictures already made: nothing to note each time
        self.panel.log("Look pictures: %d of %d rows (%d made, %d from the cache) in %.1f s, at %d%%, of %s." % (
            len(self.pictures), len(self.picture_rows), self.painter.made, self.painter.cached, seconds,
            round(strength * 100), self.frame.what))

    def picture_strength(self):
        """The strength the pictures show: the Strength dial's when Pictures follow the Strength dial is ticked."""
        if self.win is not None and self.items["FollowStrength"].Checked:
            return int(self.items["Strength"].Value) / 100.0
        return 1.0

    def _set_picture(self, tag, path):
        row = self.picture_rows[tag][0]
        row.Icon[1] = self.ui.Icon({"File": path})
        self.pictures[tag] = path
        if getattr(self, "first_picture", None) is None and self.painting_since is not None:
            self.first_picture = round(time.monotonic() - self.painting_since, 2)

    def tick(self):
        """From the NOLGIA window's timer, on Resolve's main thread: read the frame when asked, then make pictures for
        about PICTURE_BUDGET seconds."""
        if self.win is None:
            return
        self._keep_height()
        if self.want_frame:
            self.want_frame = False
            self._read_frame()
            if reference.kept() and self.ref_stats is None:
                self._read_refs()
            if self.want_lattice:
                self._pictures_line(READING_CST)  # shown while the next tick reads them
            else:
                self._queue_pictures()
            return
        if self.want_lattice:
            nodes, self.want_lattice = self.want_lattice, None
            self.read_lattices(nodes, force=getattr(self, "force_lattice", False))
            self.force_lattice = False
            self._queue_pictures()
            self._follow_preview()
            return
        if self.preview is not None and self.preview.tick():
            return  # the preview first: it is what the person is looking at
        if self.painter is None or not self.painter.busy:
            return
        for tag, path, _why in self.painter.step(PICTURE_BUDGET):
            if path and tag < len(self.picture_rows):
                self._set_picture(tag, path)
        if not self.painter.busy:
            self._pictures_done()
        self._pictures_line()

    def refresh_pictures(self):
        """The Refresh button: the frame of the clip under the playhead again, and every picture of it (and DaVinci
        Resolve's own Color Space Transform asked for again, if it could not be read before)."""
        self.force_lattice = True
        self._read_frame()
        if self.want_lattice:
            self._pictures_line(READING_CST)
            return
        self.force_lattice = False
        self._queue_pictures()

    def _read_frame(self):
        """The frame the pictures show: the clip under the playhead when a project and a timeline are open (as the
        grade would show it: CST IN for its camera), else the built-in frame, with the reason."""
        frame, why = None, None
        ops = getattr(getattr(self.panel, "controller", None), "ops", None)
        if ops is not None:
            self._pictures_line("Reading the frame under the playhead from DaVinci Resolve...")
            try:
                frame = clip_frame(ops, self.camera(), self.panel.log, clips=self.frame_cameras())
            except CommandError as err:
                why = str(err)
            except Exception as err:  # the pictures never break the window
                why = "DaVinci Resolve did not give the frame (%s)" % err
                self.panel.log("Look pictures: could not read the frame under the playhead: %r" % err)
        if frame is None:
            frame = self._reference()
        self.frame, self.frame_note = frame, why
        self.frames = {}
        self.want_lattice = self.lattices_needed(frame, ops) or None
        self._pictures_line()

    # ......................................................... the preview (NOL-2861)

    def preview_on_clip(self):
        """Preview on this clip: the preview window, with the clip under the playhead and the look picked."""
        from .previewwin import PreviewWindow
        if self.preview is None:
            self.preview = PreviewWindow(self)
        self.preview.show()
        self._follow_preview()
        self.preview.read()

    def _follow_preview(self):
        """The preview, when it is open, follows the look picked in the list and the Strength dial."""
        if self.preview is None or not self.preview.visible:
            return
        sel = self._selected_row()
        name = source = None
        if sel is not None and sel[0] != "official":
            kind, value = sel
            source = self.sources.get(self._source_key(kind, value))
            if kind == "none":
                name = "No look"
            elif kind == "look":
                name = looks.BY_SLUG[value].name
            else:
                name = value["name"]
        self.preview.follow(name if source is not None else None, source, int(self.items["Strength"].Value) / 100.0)

    def _reference(self):
        if getattr(self, "reference", None) is None:
            self.reference = thumbs.reference_frame(*PICTURE)
        return self.reference

    def camera(self):
        return CAMERAS[max(0, int(self.items["Camera"].CurrentIndex))][0]

    def frame_cameras(self):
        """{clip number: (camera, how)} for the pictures: a camera set for a clip in the Camera row's list, else the
        one Find each clip's camera is sure of (NOL-2868)."""
        out = dict((n, (a["camera"], a.get("camera_found_by") or "found by Find each clip's camera"))
                   for n, a in self.clip_answers.items() if a.get("camera_sure") and a.get("camera"))
        out.update((n, (cam, "set for this clip in the Camera list")) for n, cam in self.clip_cameras.items())
        return out

    def approximate_note(self, approximate=None, subject="They are"):
        """The words that say the pictures (subject) are approximate, and why (NOL-2886); "" when they are not."""
        if not (self.approximate if approximate is None else approximate):
            return ""
        why = self.lattice_why or "it is read when the pictures are made with a project open"
        return (" %s approximate: NOLGIA has not read DaVinci Resolve's own Color Space Transform (%s), so "
                "NOLGIA's own color math stands in for it." % (subject, why.rstrip(".")))

    def _pictures_line(self, text=None):
        if text is None:
            if self.frame is None:
                text = "Pictures: reading the frame..."
            else:
                text = "Pictures show %s." % self.frame.what
                if getattr(self, "frame_note", None) and self.frame.source.get("kind") == "reference":
                    text = "Pictures show %s: %s." % (self.frame.what, self.frame_note.rstrip("."))
                text += self.approximate_note()
                text += self.ref_words()
                if self.painter is not None and self.painter.busy:
                    text += " Making them: %d of %d." % (len(self.pictures), len(self.picture_rows))
        try:
            self.items["PicturesFrom"].Text = text
        except Exception:
            pass

    def _selected_row(self):
        row = self.items["Looks"].CurrentItem()
        if row is None:
            return None
        name, family = row.Text[1], row.Text[0]
        if name == NO_LOOK:
            return ("none", None)
        luts = [value for kind, value in self.rows if kind == "lut" and value["name"] == name and value["group"] == family]
        if len(luts) > 1:  # two LUTs of one name (in two folders): the row's words name its file
            luts = [v for v in luts if v["path"] in (row.Text[2] or "")] or luts
        for kind, value in self.rows:
            if kind == "look" and looks.BY_SLUG[value].name == name:
                return kind, value
            if kind == "lut" and luts and value is luts[0]:
                return kind, value
            if kind == "official" and value["name"] == name and family == "Free from the maker":
                return kind, value
        return None

    def selected_look(self):
        sel = self._selected_row()
        if sel is None:
            return None
        kind, value = sel
        if kind == "none":
            return "none"
        if kind == "look":
            return value
        if kind == "lut":
            return {"lut": value["path"], "unknown": value["name"] if value["input"] == "unsupported" else None}
        return {"official": value}

    def args(self, action):
        it = self.items
        out = {"action": action,
               "clips": SCOPES[max(0, int(it["Clips"].CurrentIndex))][0],
               "camera": CAMERAS[max(0, int(it["Camera"].CurrentIndex))][0],
               "correct": bool(it["Correct"].Checked),
               "skin": bool(it["Skin"].Checked),
               "strength": int(it["Strength"].Value) / 100.0}
        hero = int(it["Hero"].Value)
        if hero:
            out["match"] = hero
        refs = reference.kept()
        if refs and action == "apply":
            out["reference"] = refs
        if action == "apply":
            out["output_gamma"] = GAMMAS[max(0, int(it["Gamma"].CurrentIndex))][0]
            if self.clip_cameras:
                out["cameras"] = dict((str(n), cam) for n, cam in self.clip_cameras.items())
        look = self.selected_look()
        if isinstance(look, dict) and "official" in look:
            raise CommandError("%s is a maker's free download: Open download page, save it, then %s (or %s), and "
                               "pick it under Your LUTs." % (look["official"]["name"], IMPORT_FOLDER, IMPORT_LOOK))
        if isinstance(look, dict):
            if look.get("unknown"):
                raise CommandError("NOLGIA cannot tell what %s is made for: pick it under Made for first."
                                   % look["unknown"])
            out["lut"] = look["lut"]
        elif look:
            out["look"] = look
        elif action == "look":
            raise CommandError("Pick a look in the list first (or No look).")
        return out

    def _add_folder(self):
        """Add: the path pasted in the box, a .cube file or a folder of them (as Import a look and Import a folder)."""
        given = userluts.clean_path(self.items["Folder"].Text)
        if not given:
            self._status("Paste the path of a .cube file or a folder of them in the box, then Add. Or use Import a "
                         "look.")
            return
        if self._import([given]):
            self.items["Folder"].Text = ""

    # ......................................................... the person's own looks (NOL-2862)

    def import_looks(self):
        """Import a look: one or more .cube files picked in DaVinci Resolve's own file dialog."""
        picked = self._request(IMPORT_LOOK, lambda fusion: fusion.RequestFile("", "", {"FReqB_Multi": True,
                                                                                      "FReqS_Title": PICK_DIALOG}))
        if picked is None:
            return
        if not picked:
            self._status("Nothing was imported: no file was picked.")
            return
        self._import(picked)

    def import_folder(self):
        """Import a folder: every .cube in a folder (and the folders in it), picked in DaVinci Resolve's own dialog."""
        picked = self._request(IMPORT_FOLDER, lambda fusion: fusion.RequestDir("", {"FReqS_Title": PICK_FOLDER_DIALOG}))
        if picked is None:
            return
        if not picked:
            self._status("Nothing was imported: no folder was picked.")
            return
        self._import(picked[:1])

    def _request(self, what, ask):
        """DaVinci Resolve's own file dialog, as fusion gives it; the paths picked ([] for none), or None when there is
        no dialog (said in the status, with the way round it)."""
        fusion = getattr(self.panel, "fusion", None)
        started = time.monotonic()
        try:
            got = ask(fusion)
        except Exception as err:
            self.panel.log("%s: DaVinci Resolve's file dialog did not open: %r" % (what, err))
            self._status("DaVinci Resolve did not open its file dialog (%s). Paste the path of the file or the folder in "
                         "the box below, then Add." % err, FAILED)
            return None
        paths = picked_paths(got)
        self.panel.log("%s: the file dialog gave %d path%s in %.1f s (as %s)." % (
            what, len(paths), "" if len(paths) == 1 else "s", time.monotonic() - started, type(got).__name__))
        return paths

    def _import(self, given):
        """Read each file whole, list the good ones under Your LUTs (in place, never copied), and say what came in and
        what was refused, by name, with the reason. True when something came in."""
        self._status("Reading %s..." % (os.path.basename(given[0].rstrip("/\\")) or given[0] if len(given) == 1
                                         else "%d files" % len(given)), WORKING)
        try:
            self.win.RecalcLayout()
        except Exception:
            pass
        try:
            report = userluts.import_paths(given)
        except Exception as err:  # shown, logged, never raised into Resolve
            self._status("NOLGIA could not import that: %s" % err, FAILED)
            self.panel.log("Import a look raised: %r" % err)
            return False
        self._fill_tree()
        text = import_words(report, dict((userluts.same_path(v["path"]), v) for k, v in self.rows if k == "lut"))
        added = bool(report["added"] or any(f["luts"] for f in report["folders"]))
        self._status(text, FINISHED if added else (FAILED if report["refused"] else None))
        self.panel.log("Import a look: %s" % text)
        for path, why in report["refused"][3:]:
            self.panel.log("Import a look: not imported: %s: %s" % (path, why))
        return bool(report["added"] or any(f["luts"] for f in report["folders"]))

    def remove_look(self):
        """Remove from the list: the LUT picked in the list goes off it. The file stays where it is."""
        sel = self._selected_row()
        if sel is None or sel[0] != "lut":
            self._status("Pick one of Your LUTs (or one installed with DaVinci Resolve) in the list first, then %s."
                         % REMOVE_LOOK)
            return
        e = sel[1]
        try:
            gone = userluts.remove(e["path"])
        except Exception as err:
            self._status("NOLGIA could not change its list: %s" % err, FAILED)
            return
        self._fill_tree()
        text = ("Removed %s from the list. The file stays where it is (%s): %s or Add brings it back."
                % (e["name"], e["path"], IMPORT_LOOK))
        for folder in gone:
            text += " It was the last LUT listed from %s, so that folder is off the list too." % folder
        self._status(text, FINISHED)
        self.panel.log(text)

    def _picked(self):
        """A row was picked in the list: the preview follows it and Made for shows what that LUT is made for."""
        self._follow_preview()
        self._show_made_for()

    def _show_made_for(self):
        combo = self.items["MadeFor"]
        sel = self._selected_row()
        if sel is None or sel[0] != "lut":
            combo.Enabled = False
            return
        combo.Enabled = True
        keys = [k for k, _ in MADE_FOR]
        at = keys.index(sel[1]["input"]) + 1 if sel[1]["input"] in keys else 0
        if int(combo.CurrentIndex) != at:
            combo.CurrentIndex = at  # DaVinci Resolve sends CurrentIndexChanged for this too: it changes nothing

    def _made_for_changed(self):
        """Made for: what the picked LUT is made for, as the person sets it. Kept (userluts.set_made_for) for the list,
        its picture, the preview, the grade and an agent's `lut`. An event from the window's own change (the row
        picked) finds the LUT made for that already and does nothing."""
        sel = self._selected_row()
        at = int(self.items["MadeFor"].CurrentIndex)
        if sel is None or sel[0] != "lut" or at <= 0 or at > len(MADE_FOR):
            return
        e, space = sel[1], MADE_FOR[at - 1][0]
        if space == e["input"]:
            return
        try:
            userluts.set_made_for(e["path"], space)
        except Exception as err:
            self._status("NOLGIA could not keep that: %s" % err, FAILED)
            return
        userluts._choice(e, {userluts.same_path(e["path"]): space})  # the same as the list will read it next time
        row = self.lut_rows.get(userluts.same_path(e["path"]))
        if row is not None:
            row.Text[2] = lut_words(e)
            row.ToolTip[2] = row.Text[2]
            self.picture_rows = [(r, s) for r, s in self.picture_rows if r is not row]
            self._lut_picture(row, e)
            self._queue_pictures()
        self._follow_preview()
        self._status("%s is made for %s now: its picture, the preview and the grade use that, and NOLGIA keeps it."
                     % (e["name"], userluts.input_label(space)), FINISHED)

    # ......................................................... reference pictures (NOL-2878)

    def _fill_refs(self):
        combo = self.items["RefPictures"]
        combo.Clear()
        pictures = reference.kept()
        if not pictures:
            combo.AddItem(NO_REF)
        for p in pictures:
            combo.AddItem(os.path.basename(p))
        try:
            combo.ToolTip = "\n".join(pictures) if pictures else NO_REF
        except Exception:
            pass

    def add_refs(self):
        """Add pictures: one or more pictures picked in DaVinci Resolve's own file dialog."""
        picked = self._request(ADD_REF, lambda fusion: fusion.RequestFile("", "", {"FReqB_Multi": True,
                                                                                  "FReqS_Title": PICK_REF_DIALOG}))
        if picked is None:
            return
        if not picked:
            self._status("No reference picture was added: no file was picked.")
            return
        self._add_refs(picked)

    def _add_ref_path(self):
        given = reference.clean(self.items["RefPath"].Text)
        if not given:
            self._status("Paste the path of a picture in the box, then %s. Or use %s." % (ADD_PATH, ADD_REF))
            return
        if self._add_refs([given]):
            self.items["RefPath"].Text = ""

    def _add_refs(self, given):
        """Keep the pictures that are pictures on this computer (their paths, never the files), say what was not, and
        read them. True when one came in."""
        good, refused = reference.check(given)
        before = reference.kept()
        kept = reference.keep(before + good) if good else before
        added = [p for p in kept if p not in before]
        text = ""
        if added:
            text = "Reference picture%s added: %s. Correct and grade matches the clips to %s on the REF TONE and " \
                   "REF COLOR nodes." % ("" if len(added) == 1 else "s", ", ".join(reference.names(added)),
                                         "it" if len(kept) == 1 else "the %d pictures" % len(kept))
        elif good:
            text = "%s %s already in the list." % (", ".join(reference.names(good)), "is" if len(good) == 1 else "are")
        if len(before) + len(good) > reference.MAX_PICTURES:
            text += " NOLGIA keeps up to %d pictures." % reference.MAX_PICTURES
        if refused:
            text += " Not added: %s." % "; ".join("%s: %s" % (os.path.basename(p) or p, why) for p, why in refused[:3])
        if added:
            self._refs_changed()
            if self.ref_why:
                text += " They are not read yet (%s): the pictures show no match until they are." % self.ref_why
        self._status(text.strip(), FINISHED if added else (FAILED if refused else None))
        self.panel.log("Reference pictures: %s" % text.strip())
        return bool(added)

    def remove_ref(self):
        """Remove picture: the picture shown in the list goes off it. The file stays where it is."""
        pictures = reference.kept()
        index = int(self.items["RefPictures"].CurrentIndex)
        if not pictures or not 0 <= index < len(pictures):
            self._status("There is no reference picture to remove.")
            return
        gone = pictures.pop(index)
        reference.keep(pictures)
        self._refs_changed()
        self._status("Removed %s from the reference pictures. The file stays where it is.%s" % (
            os.path.basename(gone), "" if pictures else " The grade is not matched to pictures now."), FINISHED)

    def _refs_changed(self):
        self._fill_refs()
        self._read_refs()
        if self.frame is not None:
            self._queue_pictures()
        self._follow_preview()

    def _read_refs(self):
        """The kept pictures' numbers for the pictures and the preview: from this computer's cache, else DaVinci
        Resolve reads them (reference.read) through the CST IN a Rec.709 clip gets in this window's grade."""
        pictures = reference.kept()
        self.ref_fits, self.ref_frames = {}, {}
        self.ref_stats = self.ref_key = self.ref_why = None
        if not pictures:
            return
        gamma = self.picture_gamma()
        tag = "%s|%s" % (TRANSFORM, engine.cst.output_gamma(gamma)[0])
        grids = dict((p, reference.cached(p, tag)) for p in pictures)
        missing = [p for p in pictures if grids[p] is None]
        if missing:
            ops = getattr(getattr(self.panel, "controller", None), "ops", None)
            if ops is None:
                self.ref_why = "NOLGIA is not connected to DaVinci Resolve to read them"
                return
            grader = engine.Grader(ops, self.panel.log)
            try:
                project = ops.project()
                science, mode = grader.project_science(project)
                if science != "yrgb":
                    self.ref_why = "the project is color managed (%s)" % mode
                    return
                self._status("Reading the reference picture%s in DaVinci Resolve..." % ("" if len(missing) == 1 else "s"), WORKING)
                node_in = grader.transforms("rec709", science, {"transform": TRANSFORM, "output_gamma": gamma}, {})[0]
                for path, grid in reference.read(ops, missing, node_in, self.panel.log):
                    grids[path] = grid
                    reference.store(path, tag, grid)
            except CommandError as err:
                self.ref_why = str(err)
                self._status("NOLGIA could not read the reference pictures: %s" % err, FAILED)
                return
            except Exception as err:  # the pictures never break the window
                self.ref_why = "DaVinci Resolve raised an error (%s)" % err
                self.panel.log("Reference pictures: reading them raised: %r" % err)
                return
        stats = refmatch.stats([grids[p] for p in pictures])
        if not stats.get("ok"):
            self.ref_why = stats.get("why")
            return
        self.ref_stats = stats
        self.ref_key = reference.key_of(pictures, tag)

    def _matched(self, frame, strength):
        """The frame (in DWG/DI) as REF TONE and REF COLOR at `strength` would leave it: the match fitted on this
        frame to the kept pictures, as the grade fits it on a clip. The frame itself when there is no match."""
        if self.ref_stats is None or strength <= 0.0:
            return frame
        fit = self.ref_fits.get((frame.key, self.ref_key))
        if fit is None:
            every = max(1, len(frame.pixels) // REF_FIT_PIXELS)
            fit = refmatch.fit([frame.pixels[::every]], self.ref_stats)
            if len(self.ref_fits) > 4:
                self.ref_fits.pop(next(iter(self.ref_fits)))
            self.ref_fits[(frame.key, self.ref_key)] = fit
        if not fit.get("ok"):
            return frame
        key = (frame.key, self.ref_key, round(strength, 3))
        matched = self.ref_frames.get(key)
        if matched is None:
            matched = thumbs.Frame(frame.width, frame.height,
                                   [tuple(refmatch.match_python(p, fit, strength)) for p in frame.pixels], frame.what,
                                   key="%s|ref %s at %.3f" % (frame.key, self.ref_key, strength), source=frame.source)
            if len(self.ref_frames) > 6:
                self.ref_frames.pop(next(iter(self.ref_frames)))
            self.ref_frames[key] = matched
        return matched

    def ref_words(self):
        """What the pictures say of the reference match, "" when there are no reference pictures."""
        pictures = reference.kept()
        if not pictures:
            return ""
        if self.ref_stats is None:
            return " Not matched to the reference picture%s: %s." % (
                "" if len(pictures) == 1 else "s", (self.ref_why or "not read yet").rstrip("."))
        return " Matched to %s." % (", ".join(reference.names(pictures)))

    def _open_page(self):
        sel = self._selected_row()
        if not sel or sel[0] != "official":
            self._status("Pick one of the makers' free LUTs in the list first (Free from the maker).")
            return
        opener = getattr(self.panel, "_open", None)
        if opener:
            opener(sel[1]["url"])
        self._status("Opened %s in your browser. Save the LUTs, then bring them in here with %s or %s."
                     % (sel[1]["url"], IMPORT_FOLDER, IMPORT_LOOK), FINISHED)

    # ......................................................... running

    def _keep_height(self):
        """Put the window back to MIN_HEIGHT when it was made shorter (see MIN_HEIGHT); as the NOLGIA window does
        (panel.py). A UIManager that cannot tell the window's size or resize it turns the check off."""
        if self._height_check_off:
            return
        from .panel import _window_size
        try:
            geometry = None
            try:
                geometry = self.win.GetGeometry()
            except Exception:
                pass
            if _window_size(geometry) is None:
                geometry = self.win.Geometry
            size = _window_size(geometry)
            if size is None or size[1] >= MIN_HEIGHT:
                return
            self.win.Resize([max(size[0], MIN_WIDTH), MIN_HEIGHT])
        except Exception:
            self._height_check_off = True

    def _status(self, text, sign=None):
        """The band's status: what happened in words, with its sign and word beside it (signs.py: Working, Finished,
        Failed, Waiting for you). A hint carries no sign (sign None)."""
        self.items["GradeStatus"].Text = text
        mark = self.items["GradeSign"]
        mark.Text = signs.line_html(sign, signs.WORDS[sign], ":") if sign else ""
        if _show(mark, bool(sign)):
            try:
                self.win.RecalcLayout()
            except Exception:
                pass

    def _run(self, action):
        ops = self.panel.controller.ops
        activity = self.panel.controller.activity
        record = "local-" + uuid.uuid4().hex[:8]
        try:
            args = engine.validate_args(self.args(action))
        except CommandError as err:
            self._status(str(err), FAILED)
            return
        activity.add(record, "grade", "you")
        activity.update(record, "running", "Correct and grade" if action == "apply" else "Change look")
        if hasattr(self.panel, "refresh"):
            self.panel.refresh()  # the NOLGIA window's request line says Working before the grade holds Resolve
        self._status("Grading... DaVinci Resolve is busy for a few seconds per clip.", WORKING)
        try:
            self.win.RecalcLayout()
        except Exception:
            pass
        started = time.time()
        try:
            result = engine.Grader(ops, self.panel.log).run(args)
        except CommandError as err:
            activity.update(record, "failed", str(err)[:200])
            asked = (getattr(err, "result", None) or {}).get("needs_camera")
            if asked:
                merged = dict(self.clip_answers)
                merged.update((a["clip"], a) for a in asked)
                self._show_cameras(merged)
            self._status(str(err) + (" Pick each one in the list under Camera, then %s." % SET_CLIP_CAMERA
                                     if asked else ""), FAILED)
            self.panel.log("Grade from the NOLGIA Grade window failed: %s" % err)
            return
        except Exception as err:  # shown, logged, never raised into Resolve
            activity.update(record, "failed", str(err)[:200])
            self._status("DaVinci Resolve raised an error: %s" % err, FAILED)
            self.panel.log("Grade from the NOLGIA Grade window raised: %r" % err)
            return
        text = summary(result, action, time.time() - started)
        activity.update(record, "succeeded", text[:200])
        self._status(text, FINISHED)
        self.panel.log("Grade from the NOLGIA Grade window: %s" % text)

    # ......................................................... each clip's camera (NOL-2868)

    def find_cameras(self):
        """Fills the list under Camera: each clip's camera, how NOLGIA knows, and whether it is sure (Grader.
        clip_cameras: the clips' metadata, then the picture of an ungraded clip; nothing in the project changes)."""
        ops = self.panel.controller.ops
        try:
            project = ops.project()
            tl = ops.timeline(project)
            grader = engine.Grader(ops, self.panel.log)
            clips = grader.clips(tl, SCOPES[max(0, int(self.items["Clips"].CurrentIndex))][0])
            science = grader.project_science(project)[0]
            answers = grader.clip_cameras(project, tl, clips, {"camera": "auto"}, science)
        except CommandError as err:
            self._status(str(err), FAILED)
            return
        shown = dict((n, dict({"name": a.get("name")}, **engine.Grader.camera_fields(a))) for n, a in answers.items())
        self._show_cameras(shown)
        unsure = [n for n, a in sorted(shown.items()) if not a["camera_sure"]]
        # A clip NOLGIA is not sure of waits for the person to pick its camera: the diamond, Waiting for you.
        self._status("Found the camera of %d clip%s%s." % (
            len(shown), "" if len(shown) == 1 else "s",
            "; not sure of clip%s %s: pick each in the list, then %s" % (
                "" if len(unsure) == 1 else "s", ", ".join(str(n) for n in unsure), SET_CLIP_CAMERA) if unsure else ""),
            signs.WAITING if unsure else FINISHED)

    def _show_cameras(self, answers):
        """answers: {clip: its fields as a grade result has them (camera, camera_found_by, camera_sure, ...)}."""
        self.clip_answers = dict(answers)
        tree = self.items["ClipCameras"]
        tree.Clear()
        self.camera_rows = []
        if not answers and not self.clip_cameras:
            row = tree.NewItem()
            row.Text[0] = ""
            row.Text[1] = ""
            row.Text[2] = CAMERAS_HINT
            tree.AddTopLevelItem(row)
            return
        for n in sorted(set(answers) | set(self.clip_cameras)):
            a = answers.get(n) or {}
            row = tree.NewItem()
            row.Text[0] = "%d  %s" % (n, a.get("name") or "")
            if n in self.clip_cameras:
                row.Text[1] = "%s (set by you)" % K.label(self.clip_cameras[n])
            elif a.get("camera_unmapped"):
                row.Text[1] = "%s: no CST IN for it" % a["camera_unmapped"]
            elif a.get("camera_sure"):
                row.Text[1] = K.label(a.get("camera"))
            else:
                row.Text[1] = "Not sure: %s" % " or ".join(K.label(c) for c in a.get("camera_choices") or ())
            row.Text[2] = a.get("camera_found_by") or ""
            row.ToolTip[2] = row.Text[2]
            tree.AddTopLevelItem(row)
            self.camera_rows.append(n)

    def set_clip_camera(self):
        """Sets the camera of the clip selected in the list to the one picked beside it; the next grade sends it."""
        row = self.items["ClipCameras"].CurrentItem()
        if row is None or not self.camera_rows:
            self._status("Pick a clip in the list under Camera first (%s fills it)." % FIND_CAMERAS)
            return
        try:
            n = int(str(row.Text[0]).split()[0])
        except (ValueError, IndexError):
            return
        camera = CAMERAS[1:][max(0, int(self.items["ClipCamera"].CurrentIndex))][0]
        self.clip_cameras[n] = camera
        self._show_cameras(self.clip_answers)
        self._status("Clip %d: %s, set by you. The next Correct and grade uses it." % (n, K.label(camera)), FINISHED)

    def _install_all(self):
        from .grading import library
        try:
            root = engine.Grader(self.panel.controller.ops).lut_root()
            library.install_base(root)
            paths = library.install_all_looks(root)
            project = self.panel.controller.ops.project()
            project.RefreshLUTList()
        except CommandError as err:
            self._status(str(err), FAILED)
            return
        self._status("Added %d looks (and their 10%% strength steps) to Resolve's LUT list, under NOLGIA Grade > "
                     "Looks." % len(paths), FINISHED)


def lut_words(e):
    """A LUT row's words: what it is made for and how NOLGIA knows, what it is, and where the file is."""
    space, how = e["input"], e.get("input_found_by") or ""
    if space == "unsupported":
        made = "Made for: not known (%s). Pick what it is made for under Made for" % (
            e.get("note") or "it names a log NOLGIA cannot convert yet")
    elif how == userluts.CHOSEN:
        made = "Made for %s, your choice" % userluts.input_label(space)
    elif how.startswith("assumed"):
        made = "Made for %s, as nothing in it names a log" % userluts.input_label(space)
    else:
        made = "Made for %s, read from %s" % (userluts.input_label(space), how or "it")
    facts = e.get("facts") or {}
    size = " %d point 3D LUT." % facts["points"] if facts.get("points") else ""
    where = e["folder"] if e["group"] == userluts.INSTALLED else ""
    return "%s%s.%s %s: %s" % (where + ". " if where else "", made, size,
                                "Your file" if e["group"] == userluts.YOURS else "File", e["path"])


def picked_paths(got):
    """The paths DaVinci Resolve's file dialog gave: one path (a string), or with FReqB_Multi a table of the folder
    ("Path") and the file names under 1, 2, 3 ... (as Resolve's Workflow Integrations example reads it). [] when the
    dialog was closed with nothing picked."""
    if not got:
        return []
    if isinstance(got, str):
        return [got]
    if isinstance(got, (list, tuple)):
        return [str(p) for p in got if p]
    if not isinstance(got, dict):
        import ast
        try:
            got = ast.literal_eval(str(got))
        except (ValueError, SyntaxError):
            return [str(got)]
        return picked_paths(got)
    base = str(got.get("Path") or "")

    def order(key):
        try:
            return (0, float(key))
        except (TypeError, ValueError):
            return (1, str(key))

    names = [str(got[k]) for k in sorted((k for k in got if k != "Path"), key=order) if got[k]]
    if not names and base:
        return [base]
    return [n if os.path.isabs(n) or not base else os.path.join(base, n) for n in names]


def import_words(report, listed):
    """In words for the Grade window, what Import a look did (userluts.import_paths' report). listed: the LUTs now in
    the list by userluts.same_path."""
    def name(path):
        return os.path.splitext(os.path.basename(path.rstrip("/\\")))[0] or path

    def made(path):
        e = listed.get(userluts.same_path(path))
        if e is None:
            return name(path)
        if e["input"] == "unsupported":
            return "%s: NOLGIA cannot tell what it is made for, so pick it under Made for" % e["name"]
        return "%s: made for %s" % (e["name"], userluts.input_label(e["input"]))

    parts = []
    added = report.get("added") or []
    if added:
        parts.append("Imported %d look%s under %s. %s." % (len(added), "" if len(added) == 1 else "s", userluts.YOURS,
                                                          ". ".join(made(p) for p in added)))
    for f in report.get("folders") or []:
        if f["luts"]:
            parts.append("Added the folder %s: %d LUT%s under %s." % (f["folder"], f["luts"],
                                                                     "" if f["luts"] == 1 else "s", userluts.YOURS))
        elif not f["refused"]:
            parts.append("%s has no .cube files." % f["folder"])
    already = report.get("already") or []
    if already:
        parts.append("Already in the list: %s." % ", ".join(name(p) for p in already))
    refused = report.get("refused") or []
    if refused:
        shown = "; ".join("%s: %s" % (os.path.basename(p) or p, why) for p, why in refused[:3])
        more = " And %d more (named in the NOLGIA log)." % (len(refused) - 3) if len(refused) > 3 else ""
        parts.append("Not imported: %s.%s" % (shown, more))
    return " ".join(parts) or "Nothing was imported."


def grade_on(item, tl):
    """In words, the grade the clip (or its timeline) already has, or None when it has none. The still DaVinci Resolve
    exports shows that grade, and the scripting API cannot read whether a node is on, so NOLGIA does not switch nodes
    off to look under it (it could not put them back as they were): the window says so instead."""
    from .grading import camera
    from .ops import call
    return camera.grade_on(item, tl, call, engine.LABELS)


def clip_frame(ops, camera="auto", log=lambda message: None, box=thumbs.SIZE, clips=None):
    """The frame under the playhead as the grade starts from it: the still DaVinci Resolve exports
    (ExportCurrentFrameAsStill), in its code values, as a small thumbs.Frame whose source names the camera ("rec709"
    when it is not log; None in a color managed project, where the frame is as Resolve shows it). The pictures take it
    into DWG/DI with the grade's CST IN (GradeWindow.picture_input). Nothing in the project changes. A clip that has a
    grade already is exported with it (grade_on), and `what` says so. Raises CommandError (in words for the window)
    when there is no clip to read. clips: {clip number: (camera, how)} from the Camera row's list (NOL-2868), used
    with camera "auto" for the clip under the playhead (GradeWindow.frame_cameras)."""
    import contextlib
    page = getattr(ops, "playhead_page", None)  # the Media and Fusion pages have no playhead for scripts
    with page() if page is not None else contextlib.ExitStack():
        return _clip_frame(ops, camera, log, box, clips or {})


def _clip_frame(ops, camera, log, box, clips):
    from .ops import call
    project = ops.project()
    tl = ops.timeline(project)
    item = ops.current_item(tl)
    if item is None:
        raise CommandError("there is no clip under the playhead")
    grader = engine.Grader(ops, log)
    number = next((n for n, other in grader.clips(tl, "all")
                   if call(other, "GetUniqueId") == call(item, "GetUniqueId")), None)
    here = call(tl, "GetCurrentTimecode", default="") or ""
    name = call(item, "GetName", default="") or "the clip"
    science, mode = grader.project_science(project)
    if science == "yrgb":
        if camera == "auto" and number in clips:
            camera, how = clips[number]
        elif camera == "auto":
            camera, how = engine.detect_camera(item)
            camera = camera or "rec709"
        else:
            how = "the Camera menu"
        if camera in K.MAKER_LUTS:
            # NOLGIA has no formula for a log only its maker's LUT converts: the pictures read it as Rec.709.
            how = "%s; the pictures read it as Rec.709, the grade through the maker's LUT" % K.label(camera)
            camera = "rec709"
        label = "Rec.709" if camera == "rec709" else C.CAMERAS[camera][0]
        read = "read as %s (%s)" % (label, how)
        short_read = "read as %s" % label
    else:
        camera = None
        how = "the project is color managed, %s" % mode
        read = "as DaVinci Resolve shows it (%s)" % how
        short_read = "as DaVinci Resolve shows it"
    folder = tempfile.mkdtemp(prefix="nolgia-pictures-")
    try:
        path = os.path.join(folder, "frame.tif")
        if not ops._export_still(project, path):
            raise CommandError("DaVinci Resolve exported no frame")
        what = "clip %s, %s, at %s, %s" % (number or "?", name, here or "the playhead", read)
        # The Preview window's two lines (NOL-2876): the clip, the time and the camera; then how NOLGIA knows.
        short = "clip %s, %s, at %s, %s" % (number or "?", name, here or "the playhead", short_read)
        graded = grade_on(item, tl)
        if graded:
            what += ". The clip has %s already, so each picture shows the look on top of it" % graded
        return thumbs.frame_from_tiff(path, None, what=what, box=box, source={
            "kind": "clip", "clip": number, "name": name, "timecode": here, "camera": camera, "science": science,
            "item": call(item, "GetUniqueId"), "graded": graded, "short": short, "how": how})
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def summary(result, action, seconds):
    if action == "look":
        n = len(result.get("changed") or [])
        look = looks.BY_SLUG.get(result.get("look") or "")
        what = "%s at %d%%" % (look.name, round((result.get("strength") or 1) * 100)) if look else "no look"
        if result.get("user_lut"):
            what = "%s at %d%%" % (result["user_lut"]["name"], round((result.get("strength") or 1) * 100))
        text = "Set %s on %d clip%s." % (what, n, "" if n == 1 else "s")
        if result.get("skipped"):
            text += " Skipped %d: %s." % (len(result["skipped"]), result["skipped"][0].get("why"))
        if result.get("say"):
            text += " " + result["say"]
        return text
    clips = result.get("clips") or []
    look = looks.BY_SLUG.get(result.get("look") or "")
    parts = ["Graded %d clip%s in %.0f s" % (len(clips), "" if len(clips) == 1 else "s", seconds)]
    if result.get("hero"):
        parts.append("matched to clip %d" % result["hero"])
    if look:
        parts.append("%s at %d%%" % (look.name, round((result.get("strength") or 1) * 100)))
    elif result.get("lut"):
        parts.append("%s at %d%%" % (result["lut"]["name"], round((result.get("strength") or 1) * 100)))
    text = ", ".join(parts) + "."
    if result.get("reference"):
        ref = result["reference"]
        text += " Matched %d clip%s to %s on REF TONE and REF COLOR at %d%%." % (
            len(ref.get("matched") or []), "" if len(ref.get("matched") or []) == 1 else "s",
            ", ".join(os.path.basename(p) for p in ref.get("pictures") or []), round((ref.get("strength") or 1) * 100))
        if ref.get("not_matched"):
            text += " Not matched: clip%s %s." % ("" if len(ref["not_matched"]) == 1 else "s",
                                                  ", ".join(str(n) for n in ref["not_matched"]))
    if result.get("output_gamma"):
        text += " CST OUT: Rec.709, %s (%s)." % (result["output_gamma"]["used"], result["output_gamma"]["chosen_by"])
    moved = ["clip %d: exposure %+.2f stop" % (c["clip"], c.get("exposure_stops") or 0) for c in clips
             if abs(c.get("exposure_stops") or 0) >= 0.05]
    if moved:
        text += " " + "; ".join(moved[:4]) + "."
    if result.get("exposure_kept"):
        text += " " + kept_words(clips)
    if result.get("exposure_hint"):
        text += " " + exposure_words(clips)
    if result.get("note"):
        text += " " + result["note"]
    return text


def _kept_why(clip):
    """Why a clip's level was kept (its exposure_kept), in a few words: "1.4 stops under clip 1's, taken as another
    light"."""
    k = clip["exposure_kept"]
    if k.get("why") == "another light":
        return "%.1f stops %s %s, taken as another light" % (k["gap_stops"], k["side"], k["from"])
    return "its readings of its level disagree" if "key_stops" in k else "only its skin read its level"


def kept_words(clips):
    """The status line's words for the clips whose level the grade kept (exposure_kept, NOL-2942) and did not name
    against middle gray; a clip that is both is said once, in exposure_words."""
    kept = [c for c in clips if c.get("exposure_kept") and not c.get("exposure_hint")]
    if not kept:
        return ""
    if len(kept) == 1:
        c = kept[0]
        return ("Clip %d (%s) kept its exposure: %s. Nothing was moved for its level; if that is not meant, set it on "
                "its 03 EXPOSURE node, or ask NOLGIA in the chat to match it." % (c["clip"], c["name"], _kept_why(c)))
    listed = "; ".join("clip %d (%s) %s" % (c["clip"], c["name"], _kept_why(c)) for c in kept[:3])
    more = " and %d more" % (len(kept) - 3) if len(kept) > 3 else ""
    return ("Exposure kept: %s%s. Nothing was moved for their level; if that is not meant, set each on its 03 "
            "EXPOSURE node, or ask NOLGIA in the chat to match them." % (listed, more))


def exposure_words(clips):
    """The status line's words for the clips a grade named as dark or bright on their own (NOL-2894). A clip whose
    level the grade also kept (exposure_kept) is said once, with both: what it was kept against and middle gray."""
    named = [c for c in clips if c.get("exposure_hint")]
    if not named:
        return ""
    if len(named) == 1:
        c, hint = named[0], named[0]["exposure_hint"]
        kept = c.get("exposure_kept")
        return ("Clip %d (%s) %s %s against middle gray; nothing was moved for it. If that is not meant, %s it on its "
                "03 EXPOSURE node, or ask NOLGIA in the chat %sfor an exposure trim of %+.1f on it." % (
                    c["clip"], c["name"], "kept its exposure (%s) and is" % _kept_why(c) if kept else "is",
                    hint["about"], "raise" if hint["stops"] < 0 else "lower", "to match it or " if kept else "",
                    hint["grade_with"]["exposure_trim"])) + (
                        " That is the most a trim takes; set the rest on the node." if hint.get("trim_cut") else "")
    listed = "; ".join("clip %d (%s) %s%s" % (c["clip"], c["name"], c["exposure_hint"]["about"],
                                             ", its exposure kept (%s)" % _kept_why(c) if c.get("exposure_kept") else "")
                       for c in named[:3])
    more = " and %d more" % (len(named) - 3) if len(named) > 3 else ""
    return ("Against middle gray: %s%s. Nothing was moved for them. If that is not meant, set each on its 03 EXPOSURE "
            "node, or ask NOLGIA in the chat for an exposure trim." % (listed, more))


def _show(element, visible):
    """Show or hide an element. True when that changed its state."""
    try:
        if bool(element.Hidden) == (not visible):
            return False
        element.Hidden = not visible
        return True
    except Exception:
        return False
