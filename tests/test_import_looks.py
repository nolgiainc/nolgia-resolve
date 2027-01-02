# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The person's own looks (NOL-2862): .cube files and folders imported in place, each read whole before it is listed,
what each LUT is made for (read, or set by the person and kept), Remove from the list, and the same pictures, preview,
Strength dial and grade as NOLGIA's looks."""

import json
import os
import unittest

import support  # noqa: F401
from test_grading import FakeItem, FakeOps, node
from test_preview import pick, run_preview, shown
from test_thumbs import Folder, Panel, picture_pixels, run_ticks

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import drx, engine, lattice, thumbs, userluts


def write_cube(path, size=3, fn=None, header="", rows=None):
    """A made-up 3D .cube: fn takes (r, g, b) in 0..1 to the LUT's output (default: a warm look)."""
    fn = fn or (lambda r, g, b: (min(1.0, r * 1.08 + 0.02), g, b * 0.9))
    n = size - 1
    lines = ["%.6f %.6f %.6f" % fn(r / n, g / n, b / n) for b in range(size) for g in range(size) for r in range(size)]
    if rows is not None:
        lines = lines[:rows]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(header + "LUT_3D_SIZE %d\n" % size + "\n".join(lines) + "\n")
    return path


def slog3_to_709(r, g, b):
    """A made-up log to Rec.709 LUT: S-Log3 / S-Gamut3.Cine in, a plain display picture out."""
    lin = C.mat_vec(C.gamut_matrix("sgamut3cine", "rec709"), [C.slog3_decode(v) for v in (r, g, b)])
    return tuple(min(1.0, max(0.0, v / (v + 0.6) * 1.6)) ** (1 / 2.4) if v > 0 else 0.0 for v in lin)


class FakeFusion(object):
    """fusion.RequestFile and fusion.RequestDir as DaVinci Resolve's Workflow Integrations example reads them."""

    def __init__(self):
        self.files = None
        self.folder = None
        self.asked = []

    def RequestFile(self, path, name, options):
        self.asked.append(("file", path, name, dict(options)))
        if isinstance(self.files, Exception):
            raise self.files
        return self.files

    def RequestDir(self, path, options):
        self.asked.append(("dir", path, dict(options)))
        return self.folder


class CheckCubeTest(Folder):
    def test_a_good_cube_and_every_reason_to_refuse_one(self):
        d = os.path.join(self.dir, "c")
        good = write_cube(os.path.join(d, "Good.cube"), 33, header='TITLE "A warm look"\n# made here\n')
        facts, why = userluts.check_cube(good)
        self.assertIsNone(why)
        self.assertEqual((facts["points"], facts["rows"], facts["title"]), (33, 33 ** 3, "A warm look"))

        def refused(name, text, expect):
            path = os.path.join(d, name)
            with open(path, "w") as handle:
                handle.write(text)
            facts, why = userluts.check_cube(path)
            self.assertIsNone(facts, name)
            self.assertIn(expect, why, name)

        rows8 = "0 0 0\n" * 8
        refused("One D.cube", "LUT_1D_SIZE 4\n" + "0 0 0\n" * 4, "it is a 1D LUT, and a look needs a 3D one")
        refused("Shaper.cube", "LUT_1D_SIZE 2\nLUT_3D_SIZE 2\n" + "0 0 0\n" * 10, "1D shaper")
        refused("No size.cube", rows8, "it has no LUT_3D_SIZE line, so it is not a 3D cube")
        refused("Short.cube", "LUT_3D_SIZE 2\n" + "0 0 0\n" * 7, "a cube of 2 points needs 8 rows and it has 7")
        refused("Two numbers.cube", "LUT_3D_SIZE 2\n" + "0 0\n" + "0 0 0\n" * 7, "line 2 has 2 numbers")
        refused("Words.cube", "LUT_3D_SIZE 2\n" + "0 0 x\n" + "0 0 0\n" * 7, "line 2 is not three numbers (\"0 0 x\")")
        refused("NaN.cube", "LUT_3D_SIZE 2\n" + "0 0 0\n" * 7 + "1e999 0 0\n", "not finite")
        refused("Huge.cube", "LUT_3D_SIZE 300\n", "NOLGIA reads 2 to 129")
        refused("Size word.cube", "LUT_3D_SIZE many\n" + rows8, "its LUT_3D_SIZE line (line 1)")
        refused("Domain.cube", "LUT_3D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 0 1\n" + rows8, "DOMAIN_MAX")
        refused("Binary.cube", "LUT_3D_SIZE 2\n\x00\x01\x02\n", "not a text file")
        refused("Look.3dl", "LUT_3D_SIZE 2\n" + rows8, "not a .cube file")
        refused("Pack (2024), v2.cube", "LUT_3D_SIZE 2\n" + rows8, "bracket, comma")
        self.assertIn("could not be read", userluts.check_cube(os.path.join(d, "missing.cube"))[1])

    def test_a_byte_order_mark_is_refused_only_where_resolve_loses_the_look(self):
        # Read from DaVinci Resolve Studio 21.1.1's own stills (NOL-3117): with the mark right before the size or the
        # input range the clip looks as if it had no LUT; before any other first line the look is right.
        mark, size, rows = b"\xef\xbb\xbf", b"LUT_3D_SIZE 2\n", b"0 0 0\n" * 8

        def check(data):
            path = os.path.join(self.dir, "Marked.cube")
            with open(path, "wb") as handle:
                handle.write(data)
            return userluts.check_cube(path)

        facts, why = check(mark + b'TITLE "A warm look"\r\n' + size + rows)
        self.assertEqual((why, facts["title"]), (None, "A warm look"))
        for first in (b"# made here\n", b"\r\n", b"MAKER_NOTE 1\n", b"DOMAIN_MAX 1 1 1\n"):
            self.assertIsNone(check(mark + first + size + rows)[1], first)
        for data in (size + rows, b"LUT_3D_INPUT_RANGE 0.0 1.0\n" + size + rows):
            self.assertIsNone(check(data)[1], data[:24])
            facts, why = check(mark + data)
            self.assertIsNone(facts, data[:24])
            self.assertIn("UTF-8 without BOM", why)
        self.assertIn("1D LUT", check(mark + b"LUT_1D_SIZE 4\n" + b"0 0 0\n" * 4)[1])  # its own reason comes first

    def test_a_refusal_from_older_rules_is_read_again(self):
        good = write_cube(os.path.join(self.dir, "k", "Look.cube"))
        bad = write_cube(os.path.join(self.dir, "k", "Short.cube"), rows=7)
        checks = userluts.Checks()
        checks.data = {userluts.same_path(p): {"stamp": userluts._stamp(p), "facts": None, "why": "an older reason"}
                       for p in (good, bad)}
        self.assertIsNone(checks.check(good)[1])
        self.assertIn("needs 27 rows and it has 7", checks.check(bad)[1])
        real, userluts.check_cube = userluts.check_cube, None  # both are kept now: nothing is read a third time
        try:
            self.assertIsNone(checks.check(good)[1])
            self.assertIn("needs 27 rows", checks.check(bad)[1])
        finally:
            userluts.check_cube = real

    def test_checks_are_kept_by_size_and_time(self):
        path = write_cube(os.path.join(self.dir, "k", "Look.cube"))
        calls = []
        real = userluts.check_cube

        def counted(p):
            calls.append(p)
            return real(p)

        userluts.check_cube = counted
        try:
            first = userluts.Checks()
            self.assertIsNone(first.check(path)[1])
            first.save()
            checks = userluts.Checks()
            checks.check(path)
            checks.save()
            self.assertEqual(len(calls), 1)  # the second read came from lut-checks.json
            write_cube(path, rows=7)  # the file changed: read again, and now refused
            os.utime(path, (2000, 2000))
            self.assertIn("needs 27 rows and it has 7", userluts.Checks().check(path)[1])
            self.assertEqual(len(calls), 2)
        finally:
            userluts.check_cube = real


class ImportTest(Folder):
    def setUp(self):
        Folder.setUp(self)
        self.mine = os.path.join(self.dir, "my looks")
        self.warm = write_cube(os.path.join(self.mine, "TEST warm look.cube"), 5)
        self.log = write_cube(os.path.join(self.mine, "TEST SLog3 to 709.cube"), 5, slog3_to_709)
        self.bad = write_cube(os.path.join(self.mine, "TEST cut short.cube"), 5, rows=100)
        self.resolve = os.environ["NOLGIA_LUT_DIR"]
        self.film = write_cube(os.path.join(self.resolve, "Film Looks", "Rec709 Kodak 2383 D65.cube"), 3,
                               header="#   Input: Cineon Log\n")

    def listed(self):
        return dict((e["name"], e) for e in userluts.index())

    def test_files_are_read_whole_listed_in_place_and_refused_by_name(self):
        report = userluts.import_paths([self.warm, '"%s"' % self.log, self.bad, os.path.join(self.dir, "nowhere.cube")])
        self.assertEqual(report["added"], [self.warm, self.log])
        refused = dict(report["refused"])
        self.assertIn("a cube of 5 points needs 125 rows and it has 100", refused[self.bad])
        self.assertIn("no such file or folder", refused[os.path.join(self.dir, "nowhere.cube")])
        found = self.listed()
        self.assertEqual(found["TEST warm look"]["group"], userluts.YOURS)
        self.assertEqual(found["TEST warm look"]["imported"], "file")
        self.assertEqual(found["TEST warm look"]["input"], "rec709")  # nothing names a log: a Rec.709 look
        self.assertEqual(found["TEST SLog3 to 709"]["input"], "slog3")
        self.assertEqual(found["TEST SLog3 to 709"]["facts"]["points"], 5)
        self.assertNotIn("TEST cut short", found)
        self.assertEqual(found["TEST warm look"]["path"], self.warm)  # the person's own file, where it is
        with open(os.path.join(os.environ["NOLGIA_CONFIG_DIR"], "lut-folders.json")) as handle:
            self.assertEqual(json.load(handle)["files"], [self.warm, self.log])
        # again: already there
        self.assertEqual(userluts.import_paths([self.warm])["already"], [self.warm])
        # nothing was copied anywhere
        self.assertEqual(sorted(os.listdir(self.mine)), ["TEST SLog3 to 709.cube", "TEST cut short.cube",
                                                         "TEST warm look.cube"])

    def test_a_folder_lists_its_good_files_and_refuses_the_bad(self):
        report = userluts.import_paths([self.mine])
        self.assertEqual(report["folders"], [{"folder": self.mine, "luts": 2, "refused": 1, "found": 3}])
        self.assertEqual([p for p, _ in report["refused"]], [self.bad])
        found = self.listed()
        self.assertEqual(found["TEST SLog3 to 709"]["imported"], "folder")
        self.assertNotIn("TEST cut short", found)
        self.assertEqual(userluts.extra_folders(), [self.mine])
        # the bad file fixed later is listed the next time (read again: its size and time changed)
        write_cube(self.bad, 5)
        os.utime(self.bad, (3000, 3000))
        self.assertIn("TEST cut short", self.listed())

    def test_made_for_is_kept_and_wins(self):
        userluts.import_paths([self.warm, self.log])
        userluts.set_made_for(self.warm, "cineon")
        found = self.listed()
        self.assertEqual((found["TEST warm look"]["input"], found["TEST warm look"]["input_found_by"],
                          found["TEST warm look"]["read_as"]), ("cineon", userluts.CHOSEN, "rec709"))
        self.assertEqual(userluts.find(self.warm, [])["input"], "cineon")  # by its path, not listed
        userluts.set_made_for(self.warm, "dwg")
        self.assertEqual((self.listed()["TEST warm look"]["input"], self.listed()["TEST warm look"]["output"]),
                         ("dwg", "dwg"))
        userluts.set_made_for(self.warm, "auto")  # forgotten: read from the file again
        self.assertEqual(self.listed()["TEST warm look"]["input"], "rec709")
        with self.assertRaises(ValueError):
            userluts.set_made_for(self.warm, "hlg")
        # a LUT NOLGIA cannot read the input of: listed (the person imported it), made for set by the person
        dlogm = write_cube(os.path.join(self.mine, "TEST DLogM to 709.cube"), 3)
        userluts.import_paths([dlogm])
        self.assertEqual(self.listed()["TEST DLogM to 709"]["input"], "unsupported")
        userluts.set_made_for(dlogm, "dlog")
        entry = self.listed()["TEST DLogM to 709"]
        self.assertEqual(entry["input"], "dlog")
        self.assertNotIn("note", entry)
        # Resolve's own LUTs take a choice too
        userluts.set_made_for(self.film, "rec709")
        self.assertEqual(self.listed()["Rec709 Kodak 2383 D65"]["input"], "rec709")

    def test_remove_never_touches_the_file(self):
        userluts.import_paths([self.warm, self.log])
        self.assertEqual(userluts.remove(self.warm), [])
        self.assertNotIn("TEST warm look", self.listed())
        self.assertTrue(os.path.isfile(self.warm))
        self.assertEqual(userluts.import_paths([self.warm])["added"], [self.warm])  # brought back
        self.assertIn("TEST warm look", self.listed())
        # Resolve's own LUT: hidden from the list, the file stays
        userluts.remove(self.film)
        self.assertNotIn("Rec709 Kodak 2383 D65", self.listed())
        self.assertTrue(os.path.isfile(self.film))
        # a folder: its last LUT on the list takes the folder off too
        os.remove(self.bad)
        userluts.import_paths([self.mine])
        self.assertEqual(userluts.remove(self.log), [])
        self.assertEqual(userluts.remove(self.warm), [self.mine])
        self.assertEqual(userluts.extra_folders(), [])
        self.assertNotIn("TEST SLog3 to 709", self.listed())

    def test_the_agent_grades_with_an_imported_look_by_name_at_its_made_for(self):
        userluts.import_paths([self.log])
        items = [FakeItem("C_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = FakeOps(self.resolve, items)
        ops.lut_folder = lambda: os.path.join(self.resolve, "NOLGIA")
        listing = engine.Grader(ops).run(engine.validate_args({"action": "looks"}))
        brief = next(e for e in listing["your_luts"] if e["name"] == "TEST SLog3 to 709")
        self.assertEqual((brief["input"], brief["input_found_by"]), ("slog3", "its file name"))
        out = engine.Grader(ops).run(engine.validate_args({"lut": "TEST SLog3 to 709", "strength": 50}))
        self.assertEqual((out["lut"]["name"], out["lut"]["input"]), ("TEST SLog3 to 709", "slog3"))
        look = node(items[0], "LOOK")["params"][drx.LUT_PATH]
        self.assertTrue(look.endswith("TEST SLog3 to 709 50%.dctl"), look)
        userluts.set_made_for(self.log, "logc3")
        out = engine.Grader(ops).run(engine.validate_args({"lut": self.log, "action": "look"}))
        self.assertEqual(out["user_lut"]["input"], "logc3")


class WindowImportTest(Folder):
    def setUp(self):
        Folder.setUp(self)
        self.mine = os.path.join(self.dir, "my looks")
        self.warm = write_cube(os.path.join(self.mine, "TEST warm look.cube"), 5)
        self.log = write_cube(os.path.join(self.mine, "TEST SLog3 to 709.cube"), 5, slog3_to_709)
        self.bad = write_cube(os.path.join(self.mine, "TEST cut short.cube"), 5, rows=100)
        self.resolve = os.environ["NOLGIA_LUT_DIR"]
        write_cube(os.path.join(self.resolve, "Film Looks", "Rec709 Kodak 2383 D65.cube"), 3,
                   header="#   Input: Cineon Log\n")

    def window(self, ops=None):
        from nolgia_resolve.gradewin import GradeWindow
        panel = Panel(ops)
        panel.fusion = FakeFusion()
        window = GradeWindow(panel)
        window.show()
        run_ticks(window)
        return window

    def rows(self, window):
        return [(r.Text[0], r.Text[1]) for r in window.items["Looks"].rows]

    def test_import_a_look_lists_them_beside_nolgias_with_pictures(self):
        from nolgia_resolve.gradewin import PICK_DIALOG
        window = self.window()
        fusion = window.panel.fusion
        fusion.files = {"Path": self.mine + os.sep, 1.0: "TEST warm look.cube", 2.0: "TEST SLog3 to 709.cube",
                        3.0: "TEST cut short.cube"}
        made = window.last_fill["made"]
        window.win.fire("ImportLook")
        self.assertEqual(fusion.asked[0], ("file", "", "", {"FReqB_Multi": True, "FReqS_Title": PICK_DIALOG}))
        status = window.items["GradeStatus"].Text
        self.assertIn("Imported 2 looks under Your LUTs. TEST warm look: made for Rec.709 (a look for a normal "
                      "picture). TEST SLog3 to 709: made for Sony S-Log3 / S-Gamut3.Cine.", status)
        self.assertIn("Not imported: TEST cut short.cube: a cube of 5 points needs 125 rows and it has 100",
                      status)
        rows = self.rows(window)
        mine = [i for i, (group, _) in enumerate(rows) if group == userluts.YOURS]
        installed = [i for i, (group, _) in enumerate(rows) if group == userluts.INSTALLED]
        self.assertEqual([rows[i][1] for i in mine], ["TEST SLog3 to 709", "TEST warm look"])
        self.assertLess(max(mine), min(installed))  # beside NOLGIA's looks, before Resolve's own
        self.assertEqual(mine[0], 1 + len([r for r in rows if r[0] not in (userluts.YOURS, userluts.INSTALLED,
                                                                           "Free from the maker", "")]))
        run_ticks(window)
        self.assertEqual(window.last_fill["made"], 2)  # only the two new pictures are made
        self.assertGreater(made, 20)
        tree = window.items["Looks"]
        for i in mine:
            self.assertTrue(os.path.isfile(tree.rows[i].Icon[1]["File"]))
        text = tree.rows[mine[0]].Text[2]
        self.assertEqual(text, "Made for Sony S-Log3 / S-Gamut3.Cine, read from its file name. 5 point 3D LUT. "
                               "Your file: %s" % self.log)
        # the picture is the LUT on the frame, as the grade lays it (the built-in frame, in DWG/DI)
        tag = next(t for t, (row, _s) in enumerate(window.picture_rows) if row is tree.rows[mine[0]])
        source = window.picture_rows[tag][1]
        self.assertEqual(source.key.split(":")[0], "cube")
        expected = thumbs.framed(thumbs.picture(window.frame, thumbs.cube_source(self.log, "slog3"), 1.0,
                                                window.picture_input(window.frame, source)[1]))
        self.assertEqual(picture_pixels(window.pictures[tag])[2],
                         [tuple(r[3 * x:3 * x + 3]) for r in expected.rows for x in range(expected.width)])

    def test_import_a_folder_cancel_and_no_dialog(self):
        window = self.window()
        fusion = window.panel.fusion
        fusion.folder = self.mine + "/"
        window.win.fire("ImportFolder")
        status = window.items["GradeStatus"].Text
        self.assertIn("Added the folder %s: 2 LUTs under Your LUTs." % self.mine, status)
        self.assertIn("Not imported: TEST cut short.cube", status)
        self.assertIn("TEST warm look", [n for _, n in self.rows(window)])
        fusion.folder = None
        window.win.fire("ImportFolder")
        self.assertEqual(window.items["GradeStatus"].Text, "Nothing was imported: no folder was picked.")
        fusion.files = None
        window.win.fire("ImportLook")
        self.assertEqual(window.items["GradeStatus"].Text, "Nothing was imported: no file was picked.")
        fusion.files = RuntimeError("no dialog")
        window.win.fire("ImportLook")
        self.assertIn("Paste the path of the file or the folder in the box below, then Add.",
                      window.items["GradeStatus"].Text)
        # pasted: a single file
        window.items["Folder"].Text = '"%s"' % self.log
        window.win.fire("AddFolder")
        self.assertIn("Already in the list: TEST SLog3 to 709.", window.items["GradeStatus"].Text)
        window.items["Folder"].Text = os.path.join(self.dir, "nowhere")
        window.win.fire("AddFolder")
        self.assertIn("there is no such file or folder", window.items["GradeStatus"].Text)
        self.assertEqual(window.items["Folder"].Text, os.path.join(self.dir, "nowhere"))  # kept, to fix it

    def test_made_for_in_the_window(self):
        from nolgia_resolve.gradewin import MADE_FOR, NOT_KNOWN
        userluts.import_paths([self.warm, self.log])
        dlogm = write_cube(os.path.join(self.mine, "TEST DLogM to 709.cube"), 3)
        userluts.import_paths([dlogm])
        window = self.window()
        combo = window.items["MadeFor"]
        self.assertEqual(combo.rows, [NOT_KNOWN] + [label for _, label in MADE_FOR])
        self.assertFalse(combo.Enabled)
        pick(window, "TEST warm look")
        self.assertTrue(combo.Enabled)
        keys = [k for k, _ in MADE_FOR]
        self.assertEqual(combo.CurrentIndex, keys.index("rec709") + 1)
        window._made_for_changed()  # Resolve's own event for that change: nothing happens
        self.assertEqual(userluts.settings()["made_for"], {})
        # the person sets it: kept, the row and its picture follow
        combo.CurrentIndex = keys.index("cineon") + 1
        window.win.fire("MadeFor", "CurrentIndexChanged")
        self.assertIn("TEST warm look is made for Cineon log (film print LUTs) now", window.items["GradeStatus"].Text)
        row = next(r for r in window.items["Looks"].rows if r.Text[1] == "TEST warm look")
        self.assertTrue(row.Text[2].startswith("Made for Cineon log (film print LUTs), your choice."), row.Text[2])
        run_ticks(window)
        self.assertEqual(window.last_fill["made"], 1)
        tag = next(t for t, (r, _s) in enumerate(window.picture_rows) if r is row)
        self.assertEqual(window.picture_rows[tag][1].space, "cineon")
        self.assertEqual(userluts.settings()["made_for"], {self.warm: "cineon"})
        # opened again: kept
        again = self.window()
        pick(again, "TEST warm look")
        self.assertEqual(again.items["MadeFor"].CurrentIndex, keys.index("cineon") + 1)
        # a LUT NOLGIA cannot tell: listed, no picture, Not known, and the grade asks for Made for first
        pick(window, "TEST DLogM to 709")
        self.assertEqual(combo.CurrentIndex, 0)
        row = next(r for r in window.items["Looks"].rows if r.Text[1] == "TEST DLogM to 709")
        self.assertEqual(row.Icon, {})
        self.assertIn("Made for: not known", row.Text[2])
        with self.assertRaises(CommandError) as err:
            window.args("look")
        self.assertIn("pick it under Made for first", str(err.exception))
        combo.CurrentIndex = keys.index("dlog") + 1
        window.win.fire("MadeFor", "CurrentIndexChanged")
        run_ticks(window)
        self.assertTrue(os.path.isfile(row.Icon[1]["File"]))
        self.assertEqual(window.args("look")["lut"], dlogm)
        # Made for is off for a row that is not a LUT
        pick(window, "No look (correction only)")
        self.assertFalse(combo.Enabled)
        # importing a LUT NOLGIA cannot tell says so, by name
        other = write_cube(os.path.join(self.mine, "TEST DLogM second.cube"), 3)
        window._import([other])
        self.assertIn("Imported 1 look under Your LUTs. TEST DLogM second: NOLGIA cannot tell what it is made for, so "
                      "pick it under Made for.", window.items["GradeStatus"].Text)

    def test_remove_from_the_list(self):
        userluts.import_paths([self.warm])
        window = self.window()
        window.win.fire("RemoveLook")
        self.assertIn("Pick one of Your LUTs", window.items["GradeStatus"].Text)
        pick(window, "TEST warm look")
        window.win.fire("RemoveLook")
        self.assertIn("Removed TEST warm look from the list. The file stays where it is (%s)" % self.warm,
                      window.items["GradeStatus"].Text)
        self.assertNotIn("TEST warm look", [n for _, n in self.rows(window)])
        self.assertTrue(os.path.isfile(self.warm))

    def test_preview_and_grade_at_the_strength_dial(self):
        from nolgia_resolve.previewwin import SIZE
        userluts.import_paths([self.log])
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = FakeOps(self.resolve, items)
        ops.lut_folder = lambda: os.path.join(self.resolve, "NOLGIA")
        window = self.window(ops)
        window.items["Strength"].Value = 50
        window.win.fire("Strength", "ValueChanged")
        pick(window, "TEST SLog3 to 709")
        window.win.fire("PreviewClip")
        run_preview(window)
        self.assertIn("TEST SLog3 to 709 at 50%", window.preview.items["After"].Text)
        frame = thumbs.converted(window.preview.frame, lattice.Convert("dctl-in:slog3", C.camera_to_dwg("slog3")))
        expected = thumbs.framed(thumbs.picture(frame, thumbs.cube_source(self.log, "slog3"), 0.5), SIZE, 1)
        self.assertEqual(picture_pixels(shown(window.preview.items["After"]))[2],
                         [tuple(r[3 * x:3 * x + 3]) for r in expected.rows for x in range(expected.width)])
        args = engine.validate_args(window.args("look"))
        self.assertEqual((args["lut"], args["strength"]), (self.log, 0.5))


class PickedPathsTest(unittest.TestCase):
    def test_what_the_dialog_gives(self):
        from nolgia_resolve.gradewin import picked_paths
        self.assertEqual(picked_paths(None), [])
        self.assertEqual(picked_paths(""), [])
        self.assertEqual(picked_paths("/a/b.cube"), ["/a/b.cube"])
        self.assertEqual(picked_paths({"Path": "/a/", 2.0: "c.cube", 1.0: "b.cube"}), ["/a/b.cube", "/a/c.cube"])
        self.assertEqual(picked_paths({"Path": "/a", 1: "b.cube"}), ["/a/b.cube"])
        self.assertEqual(picked_paths(["/a/b.cube", None]), ["/a/b.cube"])

        class Table(object):  # a table that comes through as text, as the example's eval(str(...)) reads it
            def __str__(self):
                return "{'Path': '/x/', 1.0: 'y.cube'}"

        self.assertEqual(picked_paths(Table()), ["/x/y.cube"])


if __name__ == "__main__":
    unittest.main()
