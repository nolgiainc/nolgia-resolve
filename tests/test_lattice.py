# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The look pictures and the preview follow the grade's own CST IN and CST OUT (NOL-2886): a lattice read from a
.cube DaVinci Resolve wrote, its name on disk, the choice between Resolve's own transform and NOLGIA's DCTL math, the
making in DaVinci Resolve (a fake), and the words that say the pictures are approximate."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401
from test_grading import FakeItem, FakeOps, as_if_on
from test_preview import pick, run_preview
from test_thumbs import Folder, Panel, picture_pixels, run_ticks

from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import cst, lattice, library, looks, thumbs


def cube_text(fn, n, title="NOLGIA test"):
    """A .cube as DaVinci Resolve's Generate LUT writes one: a title, the size, then n^3 lines, red fastest."""
    lines = ['TITLE "%s"' % title, "LUT_3D_SIZE %d" % n, ""]
    for b in range(n):
        for g in range(n):
            for r in range(n):
                lines.append("%.6f %.6f %.6f" % tuple(fn([r / (n - 1.0), g / (n - 1.0), b / (n - 1.0)])))
    return "\n".join(lines) + "\n"


# Stand-ins for DaVinci Resolve's own transforms: anything that is not NOLGIA's DCTL math, so a test sees which one
# a picture went through.
def resolve_out(rgb, gamma=2.4):
    return [min(1.0, max(0.0, c)) ** (2.0 / gamma) for c in C.dwg_to_display(rgb, gamma)]


def resolve_in(camera):
    to_dwg = C.display_to_dwg if camera == "rec709" else C.camera_to_dwg(camera)
    return lambda rgb: [c * 0.97 + 0.01 for c in to_dwg(rgb)]


def stand_in(node):
    """The function a fake DaVinci Resolve bakes for one of its Color Space Transform nodes."""
    p = node.ofx.params
    if node.label == "CST OUT":
        return lambda rgb: resolve_out(rgb, 1.961 if p["outputGamma"] == "REC709_APPLE_GAMMA" else 2.4)
    camera = next((k for k, v in cst.CAMERAS.items() if v == (p["inputColorSpace"], p["inputGamma"])), "rec709")
    return resolve_in(camera)


def fake_make(calls):
    """lattice.make as DaVinci Resolve would answer it, with the stand-ins, at small sizes (quick)."""
    def make(ops, nodes, store, log=lambda message: None):
        calls.append([n.label + " " + lattice.describe(n) for n in nodes])
        return [store.put(n, lattice.Lattice.from_function(stand_in(n), 9)) for n in nodes]
    return make


def same(test, got, want, msg=None):
    """Two pictures' pixels equal (assertEqual's diff of such long lists takes minutes)."""
    test.assertTrue(got == want, msg or "the pictures differ (%d of %d pixels)" % (
        sum(1 for a, b in zip(got, want) if a != b), len(want)))


class LatticeTest(Folder):
    def test_read_a_cube_resolve_wrote_and_write_it_raw(self):
        path = os.path.join(self.dir, "out.cube")
        with open(path, "w") as handle:
            handle.write("# DaVinci Resolve\n" + cube_text(C.dwg_to_display, 5))
        lat = lattice.Lattice.read_cube(path)
        self.assertEqual((lat.n, len(lat.table)), (5, 5 ** 3 * 3))
        # each point is the transform at that code value (six decimals, as the file has them)
        for p in ([0, 0, 0], [1, 1, 1], [0.25, 0.5, 1.0], [1.0, 0.0, 0.75]):
            for got, want in zip(lat(p), C.dwg_to_display(p)):
                self.assertAlmostEqual(got, want, places=5)
        raw = os.path.join(self.dir, "out.lattice")
        lat.write(raw)
        again = lattice.Lattice.read(raw, 5)
        self.assertEqual(list(again.table), list(lat.table))
        self.assertEqual(os.path.getsize(raw), 5 ** 3 * 3 * 4)
        with self.assertRaises(ValueError):
            lattice.Lattice.read(raw, 6)
        # a cube of another input range or without its size is refused, never read wrong
        for head in ("LUT_3D_SIZE 2\nDOMAIN_MAX 2 2 2\n", "LUT_3D_SIZE 2\nLUT_3D_INPUT_RANGE 0 4\n", "TITLE \"x\"\n"):
            bad = os.path.join(self.dir, "bad.cube")
            with open(bad, "w") as handle:
                handle.write(head + "0 0 0\n" * 8)
            with self.assertRaises(ValueError):
                lattice.Lattice.read_cube(bad)

    def test_between_the_points(self):
        # exact on a linear conversion, gray stays gray, and NOLGIA's own CST OUT at 65 points within a level
        lin = lattice.Lattice.from_function(lambda p: [0.2 * p[0] + 0.7 * p[1], p[2] * 0.5, 0.1 + p[0] * 0.3], 5)
        for p in ([0.13, 0.77, 0.4], [0.9, 0.1, 0.55], [0.5, 0.5, 0.5]):
            for got, want in zip(lin(p), [0.2 * p[0] + 0.7 * p[1], p[2] * 0.5, 0.1 + p[0] * 0.3]):
                self.assertAlmostEqual(got, want, places=6)
        out = lattice.Lattice.from_function(C.dwg_to_display, 65)
        for v in (0.05, 0.2, 0.37, 0.61, 0.9):
            g = out([v, v, v])
            self.assertAlmostEqual(g[0], g[1], places=6)
            self.assertAlmostEqual(g[1], g[2], places=6)
        frame = thumbs.reference_frame()
        worst = max(abs(a - b) for p in frame.pixels for a, b in zip(out(p), C.dwg_to_display(p)))
        self.assertLess(worst * 255, 1.0)
        # outside 0..1 each channel is clamped, as a node reads a LUT
        self.assertEqual(out([1.4, 1.2, 2.0]), out([1.0, 1.0, 1.0]))


class StoreTest(Folder):
    def test_named_by_resolve_gamma_and_plugin_version(self):
        out24, out709a = cst.cst_out("gamma 2.4"), cst.cst_out("rec709-a")
        key = lattice.lattice_key
        base = key(out24, "21.1.1.10", 65, "0.3.6")
        self.assertEqual(base, key(cst.cst_out("gamma 2.4"), "21.1.1.10", 65, "0.3.6"))  # the same every time
        self.assertNotEqual(base, key(out24, "21.1.2.3", 65, "0.3.6"))   # another Resolve
        self.assertNotEqual(base, key(out709a, "21.1.1.10", 65, "0.3.6"))  # another output gamma
        self.assertNotEqual(base, key(out24, "21.1.1.10", 65, "0.3.7"))  # another plugin
        self.assertNotEqual(base, key(out24, "21.1.1.10", 33, "0.3.6"))  # another size
        self.assertNotEqual(key(cst.cst_in("slog3"), "21.1.1.10", 33, "0.3.6"),
                            key(cst.cst_in("logc3"), "21.1.1.10", 33, "0.3.6"))  # another camera

    def test_put_and_get(self):
        folder = os.path.join(self.dir, "transforms")
        store = lattice.Store(folder, "21.1.1.10", "0.3.6")
        node = cst.cst_out("rec709-a")
        self.assertIsNone(store.get(node))
        made = store.put(node, lattice.Lattice.from_function(C.dwg_to_display, 5), seconds=1.5)
        self.assertEqual(made.what, "CST OUT: Rec.709, Rec.709-A")
        data, meta = store.paths(store.key(node))
        with open(meta) as handle:
            info = json.load(handle)
        self.assertEqual((info["resolve"], info["plugin"], info["points"], info["what"], info["seconds"]),
                         ("21.1.1.10", "0.3.6", 5, "CST OUT: Rec.709, Rec.709-A", 1.5))
        self.assertEqual(info["node"]["params"]["outputGamma"], "REC709_APPLE_GAMMA")
        # another session reads it from disk
        again = lattice.Store(folder, "21.1.1.10", "0.3.6").get(node)
        self.assertEqual((again.n, list(again.table)), (5, list(made.table)))
        self.assertEqual(again.key, store.key(node))
        # not for another Resolve, nor when Resolve's version is not known
        self.assertIsNone(lattice.Store(folder, "21.2.0.1", "0.3.6").get(node))
        self.assertIsNone(lattice.Store(folder, "", "0.3.6").get(node))
        self.assertEqual(lattice.describe(cst.cst_in("slog3")), "CST IN: Sony S-Log3 / S-Gamut3.Cine")
        self.assertEqual(lattice.describe(cst.cst_in("rec709")), "CST IN: Rec.709, Gamma 2.4")


class ChoiceTest(Folder):
    def setUp(self):
        super().setUp()
        as_if_on(self, "win32")
        self.store = lattice.Store(os.path.join(self.dir, "t"), "21.1.1.10", "0.3.6")
        self.colors = lattice.Colors(self.store)

    def fill(self, *nodes):
        for node in nodes:
            self.store.put(node, lattice.Lattice.from_function(stand_in(node), 9))

    def test_native_by_default_with_resolves_own_lattices(self):
        self.fill(cst.cst_in("slog3"), cst.cst_out("gamma 2.4"))
        pair = self.colors.pair("slog3", False)
        self.assertFalse(pair.approximate)
        self.assertEqual(pair.cst_in.key, self.store.key(cst.cst_in("slog3")))
        self.assertEqual(pair.cst_out.key, self.store.key(cst.cst_out("gamma 2.4")))
        p = [0.4, 0.3, 0.2]
        lat = lattice.Lattice.from_function(stand_in(cst.cst_out("gamma 2.4")), 9)
        self.assertEqual(pair.cst_out(p), lat(p))
        # the built-in frame is in DWG/DI already: CST OUT only
        self.assertIsNone(self.colors.pair(None, False).cst_in)

    def test_waiting_for_a_lattice_is_approximate_with_the_dctl_math(self):
        pair = self.colors.pair("slog3", False)
        self.assertTrue(pair.approximate)
        self.assertEqual([n.label for n in pair.waiting], ["CST IN", "CST OUT"])
        p = [0.4, 0.3, 0.2]
        self.assertEqual(pair.cst_in(p), C.camera_to_dwg("slog3")(p))
        self.assertEqual(pair.cst_out(p), C.dwg_to_display(p))
        self.colors.output_gamma = "rec709-a"
        self.assertEqual(self.colors.pair("slog3", False).cst_out(p), C.dwg_to_display(p, C.REC709A_GAMMA))

    def test_a_look_that_ends_on_a_display_keeps_the_dctl_cst_out(self):
        self.fill(cst.cst_in("slog3"))
        p = [0.4, 0.3, 0.2]
        for gamma, exponent in (("auto", 2.4), ("gamma 2.4", 2.4), ("rec709-a", C.REC709A_GAMMA)):
            self.colors.output_gamma = gamma
            pair = self.colors.pair("slog3", True)
            self.assertFalse(pair.approximate, gamma)  # the DCTL is what the grade uses: its math is exact
            self.assertEqual(pair.cst_in.key, self.store.key(cst.cst_in("slog3")))  # CST IN stays Resolve's own
            self.assertEqual(pair.cst_out(p), C.dwg_to_display(p, exponent))
        # a Rec.709 clip under such a look comes in through the DCTL too (the exact inverse of that rendering)
        pair = self.colors.pair("rec709", True)
        self.assertEqual((pair.cst_in(p), pair.approximate), (C.display_to_dwg(p), False))

    def test_transform_dctl_is_the_dctl_path(self):
        self.colors.transform = "dctl"
        p = [0.4, 0.3, 0.2]
        for camera, to_dwg in (("slog3", C.camera_to_dwg("slog3")), ("rec709", C.display_to_dwg)):
            pair = self.colors.pair(camera, False)
            self.assertFalse(pair.approximate)
            self.assertEqual(pair.cst_in(p), to_dwg(p))
            self.assertEqual(pair.cst_out(p), C.dwg_to_display(p))
        self.assertEqual(self.colors.needed("slog3"), [])

    def test_a_color_managed_project_is_as_before(self):
        self.colors.science = "rcm"
        pair = self.colors.pair("rec709", False)
        p = [0.4, 0.3, 0.2]
        self.assertEqual((pair.cst_in(p), pair.cst_out(p), pair.approximate),
                         (C.display_to_dwg(p), C.dwg_to_display(p), False))
        self.assertEqual(self.colors.needed("rec709"), [])

    def test_what_is_needed(self):
        needed = [lattice.describe(n) for n in self.colors.needed("slog3")]
        self.assertEqual(needed, ["CST IN: Sony S-Log3 / S-Gamut3.Cine", "CST OUT: Rec.709, Gamma 2.4", "CST OUT: Rec.709, Rec.709-A"])
        self.assertEqual([lattice.describe(n) for n in self.colors.needed(None)],
                         ["CST OUT: Rec.709, Gamma 2.4", "CST OUT: Rec.709, Rec.709-A"])
        self.fill(cst.cst_out("gamma 2.4"), cst.cst_out("rec709-a"))
        self.assertEqual([lattice.describe(n) for n in self.colors.needed("rec709")], ["CST IN: Rec.709, Gamma 2.4"])
        self.assertEqual(lattice.Colors(lattice.Store(self.dir, "")).needed("slog3"), [])  # Resolve's version unknown

    def test_a_refusal_is_said_once_and_asked_again_when_forced(self):
        calls = []

        def refuse(ops, nodes, store, log):
            calls.append(len(nodes))
            raise lattice.MakeError("DaVinci Resolve did not bake CST OUT into a LUT (ExportLUT)")

        colors = lattice.Colors(self.store, maker=refuse)
        nodes = colors.needed("slog3")
        self.assertEqual(colors.make_missing(None, nodes), (False, "DaVinci Resolve did not bake CST OUT into a LUT "
                                                                  "(ExportLUT)"))
        self.assertFalse(colors.make_missing(None, nodes)[0])
        self.assertEqual(calls, [3])  # not asked again in this session
        colors.make_missing(None, nodes, force=True)
        self.assertEqual(calls, [3, 3])
        colors.maker = fake_make([])
        self.assertEqual(colors.make_missing(None, nodes, force=True), (True, None))
        self.assertFalse(colors.pair("slog3", False).approximate)


# ------------------------------------------------------------------ making them (a fake DaVinci Resolve)

class Pool(object):
    def __init__(self, resolve):
        self.resolve = resolve
        self.root = {"name": "Master", "subs": []}
        self.current = self.root

    def GetRootFolder(self):
        return self.root

    def GetCurrentFolder(self):
        return self.current

    def AddSubFolder(self, parent, name):
        sub = {"name": name, "subs": []}
        parent["subs"].append(sub)
        self.resolve.steps.append("AddSubFolder " + name)
        return sub

    def SetCurrentFolder(self, folder):
        self.current = folder
        return True

    def ImportMedia(self, paths):
        self.resolve.steps.append("ImportMedia")
        self.resolve.clips = [{"file": p} for p in paths]
        return list(self.resolve.clips)

    def CreateTimelineFromClips(self, name, clips):
        tl = Timeline(name, [Item(self.resolve)])
        self.resolve.timelines.append(tl)
        self.resolve.current = tl  # Resolve makes the new timeline the current one
        self.resolve.steps.append("CreateTimelineFromClips")
        return tl

    def DeleteTimelines(self, timelines):
        for tl in timelines:
            self.resolve.timelines.remove(tl)
        self.resolve.steps.append("DeleteTimelines")
        return True

    def DeleteClips(self, clips):
        self.resolve.clips = []
        self.resolve.steps.append("DeleteClips")
        return True

    def DeleteFolders(self, folders):
        for f in folders:
            self.root["subs"].remove(f)
        self.resolve.steps.append("DeleteFolders")
        return True


class Timeline(object):
    def __init__(self, name, items):
        self.name, self.items, self.tc = name, items, "01:00:00:00"

    def GetName(self):
        return self.name

    def GetItemListInTrack(self, kind, index):
        return list(self.items)

    def GetCurrentTimecode(self):
        return self.tc

    def SetCurrentTimecode(self, tc):
        self.tc = tc
        return True


class Graph(object):
    def __init__(self, item):
        self.item = item

    def ApplyGradeFromDRX(self, path, mode):
        from test_grading import decode_drx
        with open(path) as handle:
            self.item.graded = decode_drx(handle.read())
        self.item.resolve.steps.append("ApplyGradeFromDRX")
        return True


class Item(object):
    def __init__(self, resolve):
        self.resolve, self.graded = resolve, None

    def GetNodeGraph(self):
        return Graph(self)

    def ExportLUT(self, kind, path):
        n = {33: 33, 65: 65}[kind]
        node = self.resolve.nodes[len([s for s in self.resolve.steps if s.startswith("ExportLUT")])]
        self.resolve.steps.append("ExportLUT %d" % n)
        if self.resolve.refuse_lut:
            return False
        with open(path, "w") as handle:
            handle.write(cube_text(stand_in(node), n))
        return True


class FakeResolve(object):
    EXPORT_LUT_33PTCUBE = 33
    EXPORT_LUT_65PTCUBE = 65

    def __init__(self, nodes):
        self.nodes, self.steps, self.timelines, self.clips = nodes, [], [], []
        self.person = Timeline("Scene 4", [])
        self.person.tc = "01:00:03:07"
        self.timelines.append(self.person)
        self.current = self.person
        self.page = "edit"
        self.refuse_lut = False
        self.pool = Pool(self)

    # resolve
    def GetCurrentPage(self):
        return self.page

    def OpenPage(self, page):
        self.page = page
        return True

    # project
    def GetMediaPool(self):
        return self.pool

    def GetCurrentTimeline(self):
        return self.current

    def SetCurrentTimeline(self, tl):
        self.current = tl
        self.steps.append("SetCurrentTimeline " + tl.name)
        return True


class MakeOps(object):
    def __init__(self, resolve):
        self.resolve = resolve

    def project(self):
        return self.resolve

    def set_playhead(self, tl, text):
        tl.tc = text
        return True


class MakeTest(Folder):
    def test_a_timeline_of_its_own_then_everything_put_back(self):
        nodes = [cst.cst_in("slog3"), cst.cst_out("gamma 2.4")]
        resolve = FakeResolve(nodes)
        store = lattice.Store(os.path.join(self.dir, "t"), "21.1.1.10", "0.3.6")
        logged = []
        made = lattice.make(MakeOps(resolve), nodes, store, logged.append)
        self.assertEqual([m.n for m in made], [33, 65])
        self.assertEqual(resolve.steps, [
            "AddSubFolder " + lattice.HIDDEN, "ImportMedia", "CreateTimelineFromClips", "SetCurrentTimeline Scene 4",
            "ApplyGradeFromDRX", "ExportLUT 33", "ApplyGradeFromDRX", "ExportLUT 65",
            "SetCurrentTimeline Scene 4", "DeleteTimelines", "DeleteClips", "DeleteFolders"])
        # the project as it was: its timelines, the current one, the bin, the page; no file left behind
        self.assertEqual((resolve.timelines, resolve.current, resolve.clips), ([resolve.person], resolve.person, []))
        self.assertEqual((resolve.pool.root["subs"], resolve.pool.current, resolve.page),
                         ([], resolve.pool.root, "edit"))
        # each lattice is the node's own, in the store, by Resolve's version
        for node in nodes:
            got = store.get(node)
            p = [0.3, 0.45, 0.6]
            want = stand_in(node)(p)
            self.assertLess(max(abs(a - b) for a, b in zip(got(p), want)), 0.02, node.label)
        self.assertIn("Read DaVinci Resolve's own Color Space Transform for the pictures (CST IN: Sony S-Log3 / S-Gamut3.Cine; "
                      "CST OUT: Rec.709, Gamma 2.4)", logged[-1])

    def test_a_refusal_still_puts_everything_back(self):
        nodes = [cst.cst_out("gamma 2.4")]
        resolve = FakeResolve(nodes)
        resolve.refuse_lut = True
        store = lattice.Store(os.path.join(self.dir, "t"), "21.1.1.10", "0.3.6")
        with self.assertRaises(lattice.MakeError) as caught:
            lattice.make(MakeOps(resolve), nodes, store)
        self.assertIn("did not bake CST OUT: Rec.709, Gamma 2.4 into a LUT", str(caught.exception))
        self.assertEqual((resolve.timelines, resolve.current, resolve.clips, resolve.pool.root["subs"]),
                         ([resolve.person], resolve.person, [], []))
        self.assertIsNone(store.get(nodes[0]))


# ------------------------------------------------------------------ the window and the preview

class VersionedOps(FakeOps):
    def app_version(self):
        return "21.1.1.10"


class WindowTest(Folder):
    def setUp(self):
        super().setUp()
        as_if_on(self, "win32")
        self.calls = []
        patch = mock.patch.object(lattice, "make", fake_make(self.calls))
        patch.start()
        self.addCleanup(patch.stop)

    def window(self, ops):
        from nolgia_resolve.gradewin import GradeWindow
        window = GradeWindow(Panel(ops))
        window.show()
        run_ticks(window)
        return window

    def row_picture(self, window, slug):
        tag = next(i for i, (row, s) in enumerate(window.picture_rows) if s.key.startswith("look:%s:" % slug))
        return picture_pixels(window.pictures[tag])[2]

    def expected(self, window, slug, cst_in, cst_out):
        if cst_in is not None and not isinstance(cst_in, lattice.Convert):
            cst_in = lattice.Convert("x", cst_in)
        frame = thumbs.converted(window.frame, cst_in)
        image = thumbs.framed(thumbs.picture(frame, thumbs.look_source(looks.BY_SLUG[slug]), 1.0,
                                             lattice.Convert("x", cst_out)))
        return [tuple(row[3 * x:3 * x + 3]) for row in image.rows for x in range(image.width)]

    def test_pictures_through_resolves_own_transforms(self):
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        window = self.window(VersionedOps(os.path.join(self.dir, "luts"), items))
        self.assertEqual(self.calls, [["CST IN CST IN: Sony S-Log3 / S-Gamut3.Cine", "CST OUT CST OUT: Rec.709, Gamma 2.4",
                                       "CST OUT CST OUT: Rec.709, Rec.709-A"]])
        line = window.items["PicturesFrom"].Text
        self.assertNotIn("approximate", line)
        self.assertFalse(window.approximate)
        self.assertEqual(len(window.pictures), len(window.picture_rows))
        store = window.colors.store
        lat_in, lat_out = store.get(cst.cst_in("slog3")), store.get(cst.cst_out("gamma 2.4"))
        # a look that does not end on a display: Resolve's CST IN and CST OUT
        same(self, self.row_picture(window, "kodak-vision3-250d-5207"),
             self.expected(window, "kodak-vision3-250d-5207", lat_in, lat_out))
        # one that ends on a display: Resolve's CST IN, NOLGIA's display DCTL as CST OUT
        same(self, self.row_picture(window, "kodak-2383-print"),
             self.expected(window, "kodak-2383-print", lat_in, C.dwg_to_display))
        # nothing in the project changed
        self.assertEqual((items[0].versions, items[0].nodes), (["Version 1"], []))
        # the Output gamma menu: the pictures follow it, from the lattice read already (no new reading)
        from nolgia_resolve.gradewin import GAMMAS
        window.items["Gamma"].CurrentIndex = [k for k, _ in GAMMAS].index("rec709-a")
        window.win.fire("Gamma", "CurrentIndexChanged")
        run_ticks(window)
        self.assertEqual(len(self.calls), 1)
        lat_a = store.get(cst.cst_out("rec709-a"))
        same(self, self.row_picture(window, "kodak-vision3-250d-5207"),
             self.expected(window, "kodak-vision3-250d-5207", lat_in, lat_a))
        same(self, self.row_picture(window, "kodak-2383-print"),
             self.expected(window, "kodak-2383-print", lat_in, lambda p: C.dwg_to_display(p, C.REC709A_GAMMA)))
        # opened again later: the lattices come from disk, Resolve is not asked again
        again = self.window(VersionedOps(os.path.join(self.dir, "luts"), items))
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(again.approximate)

    def test_approximate_until_the_lattice_is_read(self):
        from nolgia_resolve.gradewin import GradeWindow
        # no DaVinci Resolve to ask: NOLGIA's DCTL math, and the line under the list says so
        window = GradeWindow(Panel())
        window.show()
        run_ticks(window)
        line = window.items["PicturesFrom"].Text
        self.assertTrue(window.approximate)
        self.assertIn("They are approximate: NOLGIA has not read DaVinci Resolve's own Color Space Transform "
                      "(NOLGIA is not connected to DaVinci Resolve), so NOLGIA's own color math stands in for it.",
                      line)
        same(self, self.row_picture(window, "kodak-vision3-250d-5207"),
             self.expected(window, "kodak-vision3-250d-5207", None, C.dwg_to_display))
        # Resolve refuses: the reason, and Refresh asks again
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = VersionedOps(os.path.join(self.dir, "luts"), items)

        def refuse(ops, nodes, store, log):
            self.calls.append("refused")
            raise lattice.MakeError("DaVinci Resolve did not make a timeline for it")

        with mock.patch.object(lattice, "make", refuse):
            window = self.window(ops)
            self.assertIn("(DaVinci Resolve did not make a timeline for it)", window.items["PicturesFrom"].Text)
            self.assertTrue(window.approximate)
            same(self, self.row_picture(window, "kodak-vision3-250d-5207"),
                 self.expected(window, "kodak-vision3-250d-5207", C.camera_to_dwg("slog3"), C.dwg_to_display))
        window.refresh_pictures()
        run_ticks(window)
        self.assertEqual(self.calls[-1][0], "CST IN CST IN: Sony S-Log3 / S-Gamut3.Cine")
        self.assertFalse(window.approximate)
        self.assertNotIn("approximate", window.items["PicturesFrom"].Text)

    def test_not_asked_while_resolve_shows_its_project_manager(self):
        # right after DaVinci Resolve starts there is no page, and Resolve imports nothing: NOLGIA waits
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = VersionedOps(os.path.join(self.dir, "luts"), items)
        ops.GetCurrentPage = lambda: None
        window = self.window(ops)
        self.assertEqual(self.calls, [])
        self.assertTrue(window.approximate)
        self.assertIn("(DaVinci Resolve shows its Project Manager: open a project)", window.items["PicturesFrom"].Text)

    def test_not_asked_in_a_project_with_no_timeline(self):
        # Resolve's empty Untitled Project: a temporary timeline would leave it with unsaved changes, so NOLGIA
        # waits for a timeline (the lattice is kept on disk after, for every project)
        ops = VersionedOps(os.path.join(self.dir, "luts"), [])
        ops.timeline = lambda project: None
        window = self.window(ops)
        self.assertEqual(self.calls, [])
        self.assertTrue(window.approximate)
        self.assertEqual(window.frame.source.get("kind"), "reference")
        self.assertIn("(it is read when a timeline is open)", window.items["PicturesFrom"].Text)

    def test_the_preview_follows_too(self):
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        window = self.window(VersionedOps(os.path.join(self.dir, "luts"), items))
        look = looks.BY_SLUG["kodak-vision3-250d-5207"]
        window.win.fire("PreviewClip")
        pick(window, look.name)
        run_preview(window)
        preview = window.preview
        store = window.colors.store
        frame = thumbs.converted(preview.frame, store.get(cst.cst_in("slog3")))
        from nolgia_resolve.previewwin import SIZE
        want = thumbs.framed(thumbs.picture(frame, thumbs.look_source(look), 1.0, store.get(cst.cst_out("gamma 2.4"))),
                             SIZE, 1)
        same(self, picture_pixels(preview.shown["after"])[2],
             [tuple(row[3 * x:3 * x + 3]) for row in want.rows for x in range(want.width)])
        self.assertNotIn("approximate", preview.items["PreviewLine"].Text)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
