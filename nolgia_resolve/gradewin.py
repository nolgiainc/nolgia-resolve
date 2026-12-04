# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The "NOLGIA Grade" window: the film look library and one-click correction, run
by the person in this DaVinci Resolve (no agent, no NOLGIA credits).

It runs the same `grade` command an agent sends (grading/engine.py), on
Resolve's main thread, from the person's own click. A click that waited while
Resolve was busy does nothing, as everywhere in the NOLGIA window.
"""

import threading
import time
import uuid

from .core.commands import CommandError
from .grading import colour as C
from .grading import engine, filmlooks, looks, userluts

GRADE_ID = "com.nolgia.resolve.grade"
FILM_SIGN_IN = "Sign in to use them"
FILM_SIGN_IN_TEXT = ("NOLGIA's film looks come with a NOLGIA sign in: click Sign in in the NOLGIA window, then open "
                     "Grade again to see them here.")
FILM_UNLISTED = "Not listed right now"
FILM_GETTING = filmlooks.GETTING
FILM_GETTING_TEXT = ("NOLGIA's list of film looks is on its way (at most %g s). The rest of this window can be used "
                     "meanwhile." % filmlooks.NET_TIMEOUT)
NO_FOCUS = {"NoFocus": True}
CAMERAS = [("auto", "Auto (from each clip)")] + [(k, v[0]) for k, v in C.CAMERAS.items()] + [("rec709", "Rec.709 (not log)")]
SCOPES = [("all", "All clips on the timeline"), ("selected", "Selected clips"), ("current", "The clip under the playhead")]
NO_LOOK = "No look (correction only)"
FOOT = ("Runs in DaVinci Resolve on this computer: no NOLGIA credits. Each clip gets a new color version, "
        "NOLGIA grade, with labelled nodes you can adjust; your own grade stays in the clip's Versions menu.")


class GradeWindow(object):
    def __init__(self, panel):
        self.panel = panel
        self.ui = panel.ui
        self.disp = panel.disp
        self.win = None
        # NOLGIA film looks: "signed-out", "loading", "listed" (film_set) or "failed" (film_note).
        self.film_state = "signed-out"
        self.film_set = None
        self.film_note = None
        self.film_thread = None
        self.own_rows = {}

    def show(self):
        if self.win is None:
            self.build()
        self.win.Show()
        try:
            self.win.Raise()
        except Exception:
            pass
        self._load_film()

    def hide(self):
        if self.win is not None:
            try:
                self.win.Hide()
            except Exception:
                pass

    def build(self):
        ui = self.ui
        bold = ui.Font({"Bold": True})
        layout = ui.VGroup({"Spacing": 6}, [
            ui.Label({"Text": "Film look library", "Font": bold, "Weight": 0}),
            ui.Tree({"ID": "Looks", "Weight": 1, "RootIsDecorated": False, "AlternatingRowColors": True,
                     "SelectionMode": "SingleSelection", "FocusPolicy": NO_FOCUS}),
            ui.HGroup({"Weight": 0}, [
                ui.LineEdit({"ID": "Folder", "PlaceholderText": "Add a folder of your LUTs (paste its path)",
                             "FocusPolicy": {"ClickFocus": True}}),
                ui.Button({"ID": "AddFolder", "Text": "Add folder", "Weight": 0, "FocusPolicy": NO_FOCUS}),
                ui.Button({"ID": "OpenPage", "Text": "Open download page", "Weight": 0, "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Strength", "Weight": 0, "MinimumSize": [90, 0]}),
                ui.Slider({"ID": "Strength", "Minimum": 0, "Maximum": 100, "Value": 100, "Orientation": "Horizontal",
                           "FocusPolicy": NO_FOCUS}),
                ui.Label({"ID": "StrengthValue", "Text": "100%", "Weight": 0, "MinimumSize": [44, 0]}),
            ]),
            ui.Label({"Text": "Correction", "Font": bold, "Weight": 0}),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Camera", "Weight": 0, "MinimumSize": [90, 0]}),
                ui.ComboBox({"ID": "Camera", "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Clips", "Weight": 0, "MinimumSize": [90, 0]}),
                ui.ComboBox({"ID": "Clips", "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Match to clip", "Weight": 0, "MinimumSize": [90, 0]}),
                ui.SpinBox({"ID": "Hero", "Minimum": 0, "Maximum": 999, "Value": 0, "FocusPolicy": NO_FOCUS,
                            "SpecialValueText": "none (balance each clip)"}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.CheckBox({"ID": "Correct", "Text": "Balance and expose each clip", "Checked": True,
                             "FocusPolicy": NO_FOCUS}),
                ui.CheckBox({"ID": "Skin", "Text": "Skin line", "Checked": True, "FocusPolicy": NO_FOCUS}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Button({"ID": "Apply", "Text": "Correct and grade", "FocusPolicy": NO_FOCUS}),
                ui.Button({"ID": "LookOnly", "Text": "Change look only", "FocusPolicy": NO_FOCUS}),
                ui.Button({"ID": "InstallAll", "Text": "Add all looks to the LUT list", "FocusPolicy": NO_FOCUS}),
            ]),
            ui.Label({"ID": "GradeStatus", "Text": "Pick a look, or none, then Correct and grade.", "WordWrap": True,
                      "Weight": 0, "MinimumSize": [0, 54]}),
            ui.Label({"Text": FOOT, "WordWrap": True, "Weight": 0, "MinimumSize": [0, 54]}),
            ui.Label({"ID": "NamesNote", "Text": looks.NON_AFFILIATION, "WordWrap": True, "Weight": 0,
                      "MinimumSize": [0, 36]}),
        ])
        self.win = self.disp.AddWindow({"ID": GRADE_ID, "WindowTitle": "NOLGIA Grade",
                                        "Geometry": [480, 80, 860, 760], "MinimumSize": [520, 600]}, layout)
        items = self.items = self.win.GetItems()
        tree = items["Looks"]
        tree.ColumnCount = 3
        tree.SetHeaderLabels(["Family", "Look", "What it does"])
        for column, width in enumerate((200, 230, 600)):
            tree.ColumnWidth[column] = width
        self._fill_tree()
        for _key, label in CAMERAS:
            items["Camera"].AddItem(label)
        for _key, label in SCOPES:
            items["Clips"].AddItem(label)
        on = self.win.On
        click = self.panel._click
        on.Strength.ValueChanged = self.panel._guard(self._on_strength)
        on.Camera.CurrentIndexChanged = self.panel._guard(lambda ev: self._hide_own())
        on.Apply.Clicked = click("Apply", lambda ev: self._run("apply"))
        on.LookOnly.Clicked = click("LookOnly", lambda ev: self._run("look"))
        on.InstallAll.Clicked = click("InstallAll", lambda ev: self._install_all())
        on.AddFolder.Clicked = click("AddFolder", lambda ev: self._add_folder())
        on.OpenPage.Clicked = click("OpenPage", lambda ev: self._open_page())
        on[GRADE_ID].Close = self.panel._guard(lambda ev: self.hide())
        return self.win

    # ......................................................... reading the form

    def _on_strength(self, ev):
        self.items["StrengthValue"].Text = "%d%%" % int(self.items["Strength"].Value)

    def _fill_tree(self):
        """NOLGIA's shared film looks, NOLGIA's own looks, then Resolve's own LUTs and the person's, then the makers'
        free LUTs. No network call: the film looks are what _load_film read."""
        tree = self.items["Looks"]
        tree.Clear()
        row = tree.NewItem()
        row.Text[0] = ""
        row.Text[1] = NO_LOOK
        row.Text[2] = "Colour management and correction, no look."
        tree.AddTopLevelItem(row)
        self.rows = [("none", None)]
        self._add_film_rows()
        self.own_rows = {}
        for look in looks.LOOKS:
            row = tree.NewItem()
            row.Text[0] = look.family
            row.Text[1] = look.name
            row.Text[2] = look.description
            row.ToolTip[2] = look.description
            tree.AddTopLevelItem(row)
            self.rows.append(("look", look.slug))
            self.own_rows[look.slug] = row
        self._hide_own()
        self._add_lut_rows()

    def camera(self):
        return CAMERAS[max(0, int(self.items["Camera"].CurrentIndex))][0]

    def _hide_own(self):
        """One name, one picture (NOL-2139 point 5): NOLGIA's own look of the same stock as a shared one is left out
        for a new pick only where the shared one takes a strength on the camera picked in the Camera menu (with Auto,
        nothing is left out: the camera is each clip's, read when the grade runs). Everywhere else both are offered.
        A grade already made keeps what it holds: this only changes the list."""
        hidden = (filmlooks.hidden_own(self.film_set, looks.LOOKS, self.camera())
                  if self.film_state == "listed" and self.film_set is not None else set())
        for slug, row in self.own_rows.items():
            row.Hidden = slug in hidden

    def _film_api(self):
        controller = getattr(self.panel, "controller", None)
        hook = getattr(getattr(controller, "ops", None), "film_looks_api", None)
        try:
            return hook() if callable(hook) else None
        except Exception:
            return None

    def _load_film(self):
        """NOLGIA's list of film looks, read when the window opens (and again on the next open after it failed, or
        after a sign in). The list is read on a thread of its own, like the NOLGIA window's other network work, and
        handed to Resolve's main thread through the controller's events, which the NOLGIA window's timer drains; the
        group shows FILM_GETTING meanwhile, and the rest of the window can be used. With no controller (the tests'
        window) it is read in place."""
        api = self._film_api()
        if api is None:
            if self.film_state != "signed-out":
                self.film_state, self.film_set, self.film_note = "signed-out", None, None
                self._fill_tree()
            return
        if self.film_state in ("listed", "loading"):
            return
        self.film_state, self.film_note = "loading", None
        self._fill_tree()
        log = self.panel.log

        def read():
            try:
                return filmlooks.Fetcher(api, None, log).read_list()
            except filmlooks.FilmLookError as err:
                return err

        events = getattr(getattr(self.panel, "controller", None), "events", None)
        if events is None:
            self._film_done(read())
            return

        def work():
            result = read()
            events.put(lambda: self._film_done(result))

        self.film_thread = threading.Thread(target=work, name="nolgia-film-looks", daemon=True)
        self.film_thread.start()

    def _film_done(self, result):
        """On Resolve's main thread: the list came (or why not); the tree is filled again with it."""
        picked = self.win is not None and self.items["Looks"].CurrentItem() is not None
        if isinstance(result, filmlooks.FilmLookError):
            self.film_state, self.film_set, self.film_note = "failed", None, str(result)
        else:
            self.film_state, self.film_set, self.film_note = "listed", result, None
        if self.win is None:
            return
        self._fill_tree()
        if picked:
            self._status("NOLGIA film looks are in the list now: pick the look again.")

    def _add_film_rows(self):
        """The group "NOLGIA film looks": the looks as NOLGIA's list names them. While the list comes, one row says so
        (FILM_GETTING); signed out, or when the list could not be read, one row says why and what to do."""
        tree = self.items["Looks"]

        def add(name, what, kind, value):
            row = tree.NewItem()
            row.Text[0] = filmlooks.GROUP
            row.Text[1] = name
            row.Text[2] = what
            row.ToolTip[2] = what
            tree.AddTopLevelItem(row)
            self.rows.append((kind, value))

        if self.film_state == "listed" and self.film_set is not None:
            for look in self.film_set.looks():
                add(look["name"], self.film_set.row_text(look), "film", {"id": look["id"], "name": look["name"]})
        elif self.film_state == "loading":
            add(FILM_GETTING, FILM_GETTING_TEXT, "film-info", "%s %s" % (FILM_GETTING, FILM_GETTING_TEXT))
        elif self.film_state == "failed":
            text = "%s Close Grade and open it again to try again." % self.film_note
            add(FILM_UNLISTED, text, "film-info", text)
        else:
            add(FILM_SIGN_IN, FILM_SIGN_IN_TEXT, "film-info", FILM_SIGN_IN_TEXT)

    def _add_lut_rows(self, entries=None):
        """Resolve's own LUTs and the person's, under their own names, then the makers' free LUTs to download."""
        tree = self.items["Looks"]
        if entries is None:
            try:
                entries = userluts.index()
            except Exception as err:  # a folder that cannot be read never breaks the window
                self.panel.log("Could not list the LUTs on this computer: %s" % err)
                entries = []
        for e in entries:
            if e["input"] == "unsupported" or e.get("output") == "dci-p3":
                continue
            row = tree.NewItem()
            row.Text[0] = e["group"]
            row.Text[1] = e["name"]
            row.Text[2] = "%s. Takes %s. Your file: %s" % (e["folder"] or "LUT", e["input"], e["path"])
            row.ToolTip[2] = row.Text[2]
            tree.AddTopLevelItem(row)
            self.rows.append(("lut", e))
        for item in userluts.OFFICIAL:
            row = tree.NewItem()
            row.Text[0] = "Free from the maker"
            row.Text[1] = item["name"]
            row.Text[2] = "%s Opens %s's own page. NOLGIA is not affiliated with %s." % (item["what"], item["maker"], item["maker"])
            row.ToolTip[2] = item["url"]
            tree.AddTopLevelItem(row)
            self.rows.append(("official", item))

    def _selected_row(self):
        row = self.items["Looks"].CurrentItem()
        if row is None:
            return None
        name, family = row.Text[1], row.Text[0]
        if name == NO_LOOK:
            return ("none", None)
        for kind, value in self.rows:
            if family == filmlooks.GROUP:
                if kind == "film" and value["name"] == name:
                    return kind, value
                if kind == "film-info" and name in (FILM_SIGN_IN, FILM_UNLISTED, FILM_GETTING):
                    return kind, value
                continue
            if kind == "look" and looks.BY_SLUG[value].name == name:
                return kind, value
            if kind == "lut" and value["name"] == name and value["group"] == family:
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
            return {"lut": value["path"]}
        if kind == "film":
            return {"film": value["id"]}
        if kind == "film-info":
            return {"film_info": value}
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
        look = self.selected_look()
        if isinstance(look, dict) and "official" in look:
            raise CommandError("%s is a maker's free download: Open download page, save it, add its folder, then "
                               "pick it under Your LUTs." % look["official"]["name"])
        if isinstance(look, dict) and "film_info" in look:
            raise CommandError(look["film_info"])
        if isinstance(look, dict) and "film" in look:
            out["film_look"] = look["film"]  # that shared look only, by the list's id, as this window's list has it
        elif isinstance(look, dict):
            out["lut"] = look["lut"]
        elif look:
            out["look"] = look
        elif action == "look":
            raise CommandError("Pick a look in the list first (or No look).")
        return out

    def _add_folder(self):
        import os
        folder = (self.items["Folder"].Text or "").strip().strip('"')
        if not folder:
            self._status("Paste the path of a folder with your LUTs in the box, then Add folder.")
            return
        if not os.path.isdir(folder):
            self._status("There is no folder %s on this computer." % folder)
            return
        userluts.save_folders(userluts.extra_folders() + [folder])
        found = userluts.index(lut_dirs=[], folders=[folder])
        self._fill_tree()  # the whole list again, so the makers' rows stay once and at the end
        self.items["Folder"].Text = ""
        self._status("Added %s: %d LUT%s, now under Your LUTs." % (folder, len(found), "" if len(found) == 1 else "s"))

    def _open_page(self):
        sel = self._selected_row()
        if not sel or sel[0] != "official":
            self._status("Pick one of the makers' free LUTs in the list first (Free from the maker).")
            return
        opener = getattr(self.panel, "_open", None)
        if opener:
            opener(sel[1]["url"])
        self._status("Opened %s in your browser. Save the LUTs, then add their folder here." % sel[1]["url"])

    # ......................................................... running

    def _status(self, text):
        self.items["GradeStatus"].Text = text

    def _say(self, line):
        """A grade is about to wait on the network on Resolve's main thread (a film look file's link and download):
        the line in the status, laid out before the call."""
        self._status(line)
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
            self._status(str(err))
            return
        activity.add(record, "grade", "you")
        activity.update(record, "running", "Correct and grade" if action == "apply" else "Change look")
        self._status("Grading... DaVinci Resolve is busy for a few seconds per clip.")
        try:
            self.win.RecalcLayout()
        except Exception:
            pass
        started = time.time()
        try:
            result = engine.Grader(ops, self.panel.log, film_set=self.film_set, say=self._say).run(args)
        except CommandError as err:
            activity.update(record, "failed", str(err)[:200])
            self._status(str(err))
            self.panel.log("Grade from the NOLGIA Grade window failed: %s" % err)
            return
        except Exception as err:  # shown, logged, never raised into Resolve
            activity.update(record, "failed", str(err)[:200])
            self._status("DaVinci Resolve raised an error: %s" % err)
            self.panel.log("Grade from the NOLGIA Grade window raised: %r" % err)
            return
        text = summary(result, action, time.time() - started)
        activity.update(record, "succeeded", text[:200])
        self._status(text)
        self.panel.log("Grade from the NOLGIA Grade window: %s" % text)

    def _install_all(self):
        from .grading import library
        try:
            root = engine.Grader(self.panel.controller.ops).lut_root()
            library.install_base(root)
            paths = library.install_all_looks(root)
            project = self.panel.controller.ops.project()
            project.RefreshLUTList()
        except CommandError as err:
            self._status(str(err))
            return
        self._status("Added %d looks (and their 10%% strength steps) to Resolve's LUT list, under NOLGIA Grade > "
                     "Looks." % len(paths))


def film_words(result):
    """A shared film look in the status line: its name, whole or at a strength, and what was downloaded."""
    film = result["film_look"]
    clips = result.get("clips") or result.get("changed") or []
    whole = [c for c in clips if (c.get("film_look") or {}).get("strength") == "whole"]
    pct = round((result.get("strength") or 1) * 100)
    if whole and len(whole) == len(clips):
        what = "%s, whole" % film["name"]
    elif whole:
        # Where NOLGIA's list gives it no strength (a stock on a log clip; with the list before 2026-12-04 on a
        # Rec.709 clip too) it is whole, and at the strength set on the other clips.
        ns = [c.get("clip") for c in whole]
        what = "%s, whole on clip%s %s and %d%% on the others" % (
            film["name"], "" if len(ns) == 1 else "s", ", ".join(str(n) for n in ns), pct)
    else:
        what = "%s at %d%%" % (film["name"], pct)
    got = film.get("downloaded_bytes") or 0
    if got:
        what += " (fetched %.1f MB from NOLGIA)" % (got / 1e6)
    return what


def summary(result, action, seconds):
    if action == "look":
        n = len(result.get("changed") or [])
        look = looks.BY_SLUG.get(result.get("look") or "")
        what = "%s at %d%%" % (look.name, round((result.get("strength") or 1) * 100)) if look else "no look"
        if result.get("user_lut"):
            what = "%s at %d%%" % (result["user_lut"]["name"], round((result.get("strength") or 1) * 100))
        if result.get("film_look"):
            what = film_words(result)
        text = "Set %s on %d clip%s." % (what, n, "" if n == 1 else "s")
        if result.get("skipped"):
            text += " Skipped %d: %s." % (len(result["skipped"]), result["skipped"][0].get("why"))
        return text
    clips = result.get("clips") or []
    look = looks.BY_SLUG.get(result.get("look") or "")
    parts = ["Graded %d clip%s in %.0f s" % (len(clips), "" if len(clips) == 1 else "s", seconds)]
    if result.get("hero"):
        parts.append("matched to clip %d" % result["hero"])
    if result.get("film_look"):
        parts.append(film_words(result))
    elif look:
        parts.append("%s at %d%%" % (look.name, round((result.get("strength") or 1) * 100)))
    elif result.get("lut"):
        parts.append("%s at %d%%" % (result["lut"]["name"], round((result.get("strength") or 1) * 100)))
    text = ", ".join(parts) + "."
    moved = ["clip %d: exposure %+.2f stop" % (c["clip"], c.get("exposure_stops") or 0) for c in clips
             if abs(c.get("exposure_stops") or 0) >= 0.05]
    if moved:
        text += " " + "; ".join(moved[:4]) + "."
    if result.get("note"):
        text += " " + result["note"]
    return text
