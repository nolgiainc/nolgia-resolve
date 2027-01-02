# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The look pictures in the NOLGIA Grade window (NOL-2859): the built-in frame, the cache, a look's picture against
its cube applied by hand, the pictures made a step at a time, and the window with tests/fake_ui.py."""

import math
import os
import shutil
import tempfile
import time
import unittest

import support  # noqa: F401
import fake_ui
from test_grading import FakeItem, FakeOps, write_tiff
from test_still import decode_png

from nolgia_resolve import still
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import looks, measure, thumbs, userluts


def rec709(pixel_di):
    """A DWG/DI pixel as linear Rec.709."""
    return C.mat_vec(C.DWG_TO_709, [C.di_decode(c) for c in pixel_di])


def picture_pixels(path):
    with open(path, "rb") as handle:
        width, height, rows = decode_png(handle.read())
    return width, height, [tuple(row[3 * x:3 * x + 3]) for row in rows for x in range(width)]


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-thumbs-")
        self.env = dict(os.environ)
        os.environ["NOLGIA_CONFIG_DIR"] = os.path.join(self.dir, "config")
        os.environ["NOLGIA_LUT_DIR"] = os.path.join(self.dir, "luts")
        os.makedirs(os.environ["NOLGIA_LUT_DIR"])

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.dir, ignore_errors=True)


class ReferenceFrameTest(unittest.TestCase):
    def test_size_and_key(self):
        frame = thumbs.reference_frame()
        self.assertEqual(frame.size, thumbs.SIZE)
        self.assertEqual(len(frame.pixels), 160 * 90)
        self.assertEqual(frame.key, thumbs.reference_frame().key)
        self.assertNotEqual(frame.key, thumbs.reference_frame(320, 180).key)
        self.assertEqual(frame.source, {"kind": "reference"})
        # the same pixels each time: a frame made from them has the same key as one made from a still
        again = thumbs.Frame(160, 90, list(frame.pixels), "x")
        self.assertEqual(again.key, thumbs.Frame(160, 90, list(frame.pixels), "y").key)

    def test_holds_grays_skin_sky_and_saturated_colors(self):
        frame = thumbs.reference_frame()
        lin = [rec709(p) for p in frame.pixels]
        grays = [l for l in lin if max(l) > 0 and max(l) - min(l) < 1e-6 * max(1.0, max(l))]
        levels = sorted(set(round(math.log2(l[1] / 0.18), 2) for l in grays))
        for stop in thumbs.WEDGE:
            self.assertIn(round(stop, 2), levels)
        # the sky: bluer than red at the top, brighter toward the horizon
        top, horizon = lin[80], lin[int(thumbs.HORIZON * 90 - 2) * 160 + 20]
        self.assertGreater(top[2], top[0] * 2)
        self.assertGreater(sum(horizon), sum(top))
        # a highlight over white for a look's roll off (the sun's glow)
        self.assertGreater(max(max(l) for l in lin), 2.0)
        # skin, as the grade's own measurement finds it
        self.assertGreater(len(measure.skin_pixels(frame.pixels)), 200)
        # seven saturated colors: each far from gray after CST OUT
        sat = 0
        for p in frame.pixels:
            out = C.dwg_to_display(p)
            if max(out) - min(out) > 0.35:
                sat += 1
        self.assertGreater(sat, 600)

    def test_any_size_keeps_its_scene(self):
        small, big = thumbs.reference_frame(), thumbs.reference_frame(640, 360)
        for u, v in ((0.2, 0.62), (0.9, 0.65), (0.6, 0.85), (0.5, 0.1)):
            a = small.pixels[int(v * 90) * 160 + int(u * 160)]
            b = big.pixels[int(v * 360) * 640 + int(u * 640)]
            for x, y in zip(a, b):
                self.assertAlmostEqual(x, y, delta=0.02)

    def test_fit(self):
        self.assertEqual(thumbs.fit(1920, 1080), (160, 90))
        self.assertEqual(thumbs.fit(4096, 1716), (160, 67))
        self.assertEqual(thumbs.fit(1080, 1920), (51, 90))


class FramedTest(unittest.TestCase):
    def test_centered_with_bars_and_each_pixel_tripled(self):
        image = still.Image(2, 2, [bytes((1, 2, 3, 4, 5, 6)), bytes((7, 8, 9, 10, 11, 12))])
        out = thumbs.framed(image, box=(4, 4), scale=3)
        self.assertEqual(out.size, (12, 12))
        self.assertEqual(len(out.rows), 12)
        self.assertTrue(all(len(r) == 36 for r in out.rows))
        self.assertEqual(out.rows[0], bytes(36))  # a bar above
        self.assertEqual(out.rows[3], bytes(9) + bytes((1, 2, 3)) * 3 + bytes((4, 5, 6)) * 3 + bytes(9))
        self.assertEqual(out.rows[3], out.rows[5])
        self.assertEqual(out.rows[6][9:12], bytes((7, 8, 9)))
        self.assertEqual(out.rows[11], bytes(36))  # a bar below


class CacheKeyTest(unittest.TestCase):
    def test_every_part_counts(self):
        base = thumbs.cache_key("frame", "look:a", 1.0, (160, 90), "0.3.6")
        self.assertEqual(base, thumbs.cache_key("frame", "look:a", 1.0, (160, 90), "0.3.6"))
        for other in (("frame2", "look:a", 1.0, (160, 90), "0.3.6"), ("frame", "look:b", 1.0, (160, 90), "0.3.6"),
                      ("frame", "look:a", 0.3, (160, 90), "0.3.6"), ("frame", "look:a", 1.0, (320, 180), "0.3.6"),
                      ("frame", "look:a", 1.0, (160, 90), "0.3.7")):
            self.assertNotEqual(base, thumbs.cache_key(*other), other)

    def test_strength_in_whole_percent(self):
        self.assertEqual(thumbs.cache_key("f", "s", 0.301, (1, 1), "v"), thumbs.cache_key("f", "s", 0.3, (1, 1), "v"))
        self.assertEqual(thumbs.cache_key("f", "s", 1.4, (1, 1), "v"), thumbs.cache_key("f", "s", 1.0, (1, 1), "v"))

    def test_the_plugin_version_by_default(self):
        from nolgia_resolve.core import PLUGIN_VERSION
        self.assertEqual(thumbs.cache_key("f", "s", 1, (1, 1)), thumbs.cache_key("f", "s", 1, (1, 1), PLUGIN_VERSION))

    def test_a_look_source_names_its_look_and_version(self):
        from nolgia_resolve.core import PLUGIN_VERSION
        source = thumbs.look_source(looks.BY_SLUG["kodak-2383-print"])
        self.assertEqual(source.key, "look:kodak-2383-print:33:%s" % PLUGIN_VERSION)


class LookPictureTest(Folder):
    """A picture is the grade: the frame (DWG/DI), the look's cube between its points, mixed at the strength, CST OUT."""

    POINTS = [(0, 0), (40, 20), (25, 56), (120, 66), (100, 80), (150, 45), (5, 89)]

    def cube_by_hand(self, look):
        path = os.path.join(self.dir, "look.cube")
        with open(path, "w") as handle:
            handle.write(looks.cube_text(look, 33))
        return userluts.cube_function(path)

    def check(self, frame, image, f, strength):
        for x, y in self.POINTS:
            p = frame.pixels[y * frame.width + x]
            o = f(p)
            mixed = [a + (b - a) * strength for a, b in zip(p, o)]
            want = [int(round(min(1.0, max(0.0, c)) * 255)) for c in C.dwg_to_display(mixed)]
            got = list(image.rows[y][3 * x:3 * x + 3])
            for g, w in zip(got, want):
                self.assertLessEqual(abs(g - w), 1, (x, y, got, want))

    def test_nolgia_look_against_its_cube(self):
        frame = thumbs.reference_frame()
        for slug in ("kodak-2383-print", "kodak-portra-400", "ilford-ortho-plus-80"):
            look = looks.BY_SLUG[slug]
            f = self.cube_by_hand(look)
            source = thumbs.look_source(look)
            for strength in (1.0, 0.3):
                self.check(frame, thumbs.picture(frame, source, strength), f, strength)

    def test_the_look_shows(self):
        frame = thumbs.reference_frame()
        plain = thumbs.picture(frame, thumbs.NoLook())
        bw = thumbs.picture(frame, thumbs.look_source(looks.BY_SLUG["kodak-tri-x-400"]))
        chips = [(x, 76) for x in range(90, 155, 9)]
        for x, y in chips:
            r, g, b = bw.rows[y][3 * x:3 * x + 3]
            self.assertLessEqual(max(r, g, b) - min(r, g, b), 2)  # black and white
            r, g, b = plain.rows[y][3 * x:3 * x + 3]
            self.assertGreater(max(r, g, b) - min(r, g, b), 60)   # the colors, with no look
        # No look is CST OUT alone
        p = frame.pixels[30 * 160 + 10]
        self.assertEqual(list(plain.rows[30][30:33]),
                         [int(round(min(1.0, c) * 255)) for c in C.dwg_to_display(p)])

    def test_a_cube_on_disk_against_the_dctl_by_hand(self):
        # someone's own Rec.709 LUT: a warm 17 point cube
        path = os.path.join(self.dir, "Warm.cube")
        n = 17
        with open(path, "w") as handle:
            handle.write('TITLE "Warm"\nLUT_3D_SIZE %d\n' % n)
            for b in range(n):
                for g in range(n):
                    for r in range(n):
                        handle.write("%.6f %.6f %.6f\n" % (min(1, r / 16.0 * 1.08), g / 16.0, (b / 16.0) ** 1.15 * 0.92))
        frame = thumbs.reference_frame()
        f = userluts.wrap_python(userluts.cube_function(path), "rec709", 1.0)
        for strength in (1.0, 0.5):
            self.check(frame, thumbs.picture(frame, thumbs.cube_source(path, "rec709"), strength), f, strength)
        # a camera log LUT goes through the camera's curve, as the DCTL does
        f = userluts.wrap_python(userluts.cube_function(path), "slog3", 1.0)
        self.check(frame, thumbs.picture(frame, thumbs.cube_source(path, "slog3"), 1.0), f, 1.0)

    def test_a_chain_of_looks(self):
        # a shared film look laid as two files (a conversion, then a look at a strength): each step mixed in turn
        frame = thumbs.reference_frame(32, 18)
        a = thumbs.look_source(looks.BY_SLUG["kodak-vision3-250d-5207"])
        b = thumbs.look_source(looks.BY_SLUG["kodak-2383-print"])
        chain = thumbs.chain_source([(a, 1.0), (b, 0.6)])
        image = thumbs.picture(frame, chain)
        fa, fb = self.cube_by_hand(looks.BY_SLUG["kodak-vision3-250d-5207"]), self.cube_by_hand(looks.BY_SLUG["kodak-2383-print"])

        def by_hand(p):
            q = fa(p)
            o = fb(q)
            return [x + (y - x) * 0.6 for x, y in zip(q, o)]
        self.POINTS = [(0, 0), (10, 10), (20, 15), (31, 17)]
        self.check(frame, image, by_hand, 1.0)
        self.assertIn("kodak-2383-print", chain.key)
        self.assertIn("@0.600", chain.key)


    def test_any_function(self):
        frame = thumbs.reference_frame(16, 9)

        def warm(rgb):
            return [rgb[0] * 1.1, rgb[1], rgb[2] * 0.9]

        source = thumbs.function_source("warm-v1", warm)
        self.assertEqual(source.key, "warm-v1")
        image = thumbs.picture(frame, source, 1.0)
        for x, y in ((0, 0), (5, 6), (15, 8)):
            p = frame.pixels[y * 16 + x]
            self.assertEqual(list(image.rows[y][3 * x:3 * x + 3]), thumbs.display_pixel(p, warm(p), 1.0))


class FrameFromStillTest(Folder):
    def test_box_filtered_and_taken_into_dwg(self):
        w, h = 64, 36
        pixels = [((x // 32) * 0.5 + 0.2, (y // 18) * 0.5 + 0.1, 0.3 if (x + y) % 2 else 0.5) for y in range(h)
                  for x in range(w)]
        path = os.path.join(self.dir, "still.tif")
        write_tiff(path, w, h, pixels)
        frame = thumbs.frame_from_tiff(path, lambda rgb: list(rgb), 16, 9, "a still")
        self.assertEqual(frame.size, (16, 9))
        self.assertAlmostEqual(frame.pixels[0][0], 0.2, places=3)
        self.assertAlmostEqual(frame.pixels[15][0], 0.7, places=3)
        self.assertAlmostEqual(frame.pixels[8 * 16][1], 0.6, places=3)
        self.assertAlmostEqual(frame.pixels[0][2], 0.4, places=3)  # the checkerboard averaged by the box filter
        slog = thumbs.frame_from_tiff(path, C.camera_to_dwg("slog3"), what="s")
        self.assertEqual(slog.size, (64, 36))  # never larger than the still
        want = C.camera_to_dwg("slog3")([0.2, 0.1, 0.5])
        for got, w_ in zip(slog.pixels[0], want):
            self.assertAlmostEqual(got, w_, places=3)
        eight = os.path.join(self.dir, "eight.tif")
        write_tiff(eight, w, h, pixels, bits=8)
        frame8 = thumbs.frame_from_tiff(eight, lambda rgb: list(rgb), 16, 9)
        self.assertAlmostEqual(frame8.pixels[0][0], 0.2, delta=0.003)


class PainterTest(Folder):
    def test_steps_cache_and_failures(self):
        cache = thumbs.Cache(os.path.join(self.dir, "pictures"))
        logged = []
        painter = thumbs.Painter(cache, logged.append)
        frame = thumbs.reference_frame()
        bad = os.path.join(self.dir, "bad.cube")
        with open(bad, "w") as handle:
            handle.write("LUT_3D_SIZE 4\n0 0 0\n")
        sources = [thumbs.NoLook(), thumbs.look_source(looks.BY_SLUG["teal-orange"]),
                   thumbs.cube_source(bad, "rec709", "Broken")]
        for tag, source in enumerate(sources):
            self.assertIsNone(painter.add(tag, frame, source))
        painter.add(3, frame, sources[1], 0.5)  # the same look at another strength shares its cube
        done, steps, longest = [], 0, 0.0
        while painter.busy:
            started = time.monotonic()
            done.extend(painter.step(0.005))
            longest = max(longest, time.monotonic() - started)
            steps += 1
        self.assertGreater(steps, 10)  # made in many short steps
        self.assertLess(longest, 0.25)  # each about the budget (one row block more at most)
        by_tag = {tag: (path, why) for tag, path, why in done}
        self.assertEqual(sorted(by_tag), [0, 1, 2, 3])
        for tag in (0, 1, 3):
            self.assertTrue(os.path.isfile(by_tag[tag][0]))
            self.assertEqual(picture_pixels(by_tag[tag][0])[:2], (480, 270))  # framed: three times the place
        # the file is the picture of the look, framed
        whole = thumbs.framed(thumbs.picture(frame, thumbs.look_source(looks.BY_SLUG["teal-orange"]), 0.5))
        self.assertEqual(picture_pixels(by_tag[3][0])[2],
                         [tuple(row[3 * x:3 * x + 3]) for row in whole.rows for x in range(whole.width)])
        self.assertIsNone(by_tag[2][0])
        self.assertIn("Broken", logged[0])
        self.assertEqual(painter.made, 3)
        # only the part of the cube the frame needs is worked out
        self.assertLess(sources[1].filled, 33 ** 3 // 4)
        # the looks' answers are kept for the frame, and forgotten when another frame is read
        self.assertIn((frame.key, sources[1].key), painter.looked)
        painter.keep_frame(frame.key)
        self.assertIn((frame.key, sources[1].key), painter.looked)
        painter.keep_frame("another frame")
        self.assertEqual(painter.looked, {})
        # the pictures are answered from the cache at once
        again = thumbs.Painter(cache)
        fresh = thumbs.look_source(looks.BY_SLUG["teal-orange"])
        self.assertEqual(again.add(1, frame, fresh), by_tag[1][0])
        self.assertEqual(again.add(3, frame, fresh, 0.5), by_tag[3][0])
        self.assertFalse(again.busy)
        self.assertEqual(fresh.filled, 0)
        self.assertIsNone(painter.add(2, frame, sources[2]))  # a look that failed is not tried again in a session
        self.assertFalse(painter.busy)

    def test_prune_keeps_the_newest(self):
        cache = thumbs.Cache(os.path.join(self.dir, "pictures"))
        image = thumbs.picture(thumbs.reference_frame(8, 5), thumbs.NoLook())
        paths = [cache.put("%040x" % i, image) for i in range(6)]
        for i, path in enumerate(paths):
            os.utime(path, (1000 + i, 1000 + i))
        self.assertEqual(cache.prune(keep=4), 2)
        self.assertEqual([os.path.exists(p) for p in paths], [False, False, True, True, True, True])


class Panel(object):
    def __init__(self, ops=None):
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.logged = []
        self.log = self.logged.append
        if ops is not None:
            self.controller = type("Controller", (), {"ops": ops})()

    def other_window_closes(self, hide):
        return lambda ev: hide()

    def _guard(self, fn):
        return fn

    def _click(self, element_id, fn):
        return fn


def run_ticks(window, limit=20000):
    for _ in range(limit):
        window.tick()
        if not window.want_frame and not window.want_lattice and not (window.painter and window.painter.busy):
            return
    raise AssertionError("the pictures never finished")


def grade_window_with(ops):
    from nolgia_resolve.gradewin import GradeWindow
    window = GradeWindow(Panel(ops))
    window.show()
    run_ticks(window)
    return window


class WindowTest(Folder):
    def test_pictures_of_the_built_in_frame_with_no_project(self):
        from nolgia_resolve.gradewin import GradeWindow, ICON, PICTURE
        panel = Panel()
        window = GradeWindow(panel)
        window.show()
        tree = window.items["Looks"]
        self.assertEqual(tree.props["IconSize"], list(ICON))  # shown smaller, shape kept (NOL-2876)
        self.assertTrue(window.want_frame)  # read on the first tick, after the window shows
        run_ticks(window)
        rows = [r for r in tree.rows if r.Text[0] != "Free from the maker"]
        self.assertEqual(len(window.picture_rows), len(rows))
        self.assertEqual(len(rows), 1 + len(looks.LOOKS))
        for row in rows:
            path = row.Icon[1]["File"]
            self.assertTrue(os.path.isfile(path), row.Text[1])
            self.assertEqual(picture_pixels(path)[:2], (PICTURE[0] * 3, PICTURE[1] * 3))
        for row in tree.rows:
            if row.Text[0] == "Free from the maker":
                self.assertEqual(row.Icon, {})
        line = window.items["PicturesFrom"].Text
        self.assertTrue(line.startswith("Pictures show the built-in test frame"), line)
        self.assertEqual(window.last_fill["pictures"], len(rows))
        self.assertTrue(any(l.startswith("Look pictures: %d of %d rows" % (len(rows), len(rows))) for l in panel.logged))
        # opened again (a new window, the same frame): every picture from the cache, none made
        again = GradeWindow(Panel())
        again.show()
        run_ticks(again)
        self.assertEqual((again.last_fill["made"], again.last_fill["cached"]), (0, len(rows)))

    def test_lut_rows_get_pictures_and_add_folder_keeps_them(self):
        from nolgia_resolve.gradewin import GradeWindow
        mine = os.path.join(self.dir, "mine")
        os.makedirs(mine)
        with open(os.path.join(mine, "Cool Night.cube"), "w") as handle:
            handle.write("LUT_3D_SIZE 2\n" + "".join("%d %d %d\n" % (r * 0.8, g, b) for b in (0, 1) for g in (0, 1)
                                                      for r in (0, 1)))
        window = GradeWindow(Panel())
        window.show()
        run_ticks(window)
        made = window.last_fill["made"]
        window.items["Folder"].Text = mine
        window._add_folder()
        run_ticks(window)
        self.assertEqual(window.last_fill["made"], 1)  # only the new LUT's picture is made
        row = next(r for r in window.items["Looks"].rows if r.Text[1] == "Cool Night")
        self.assertTrue(os.path.isfile(row.Icon[1]["File"]))
        self.assertGreater(made, 20)

    def test_the_clip_under_the_playhead(self):
        from nolgia_resolve.gradewin import GradeWindow
        items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0),
                 FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.0, 1.0), 0.5)]
        ops = FakeOps(os.path.join(self.dir, "luts"), items)
        ops.tl.tc = "01:00:02:10"  # frame 58: clip 2
        panel = Panel(ops)
        window = GradeWindow(panel)
        window.show()
        run_ticks(window)
        frame = window.frame
        self.assertEqual(frame.source["kind"], "clip")
        self.assertEqual((frame.source["clip"], frame.source["name"], frame.source["camera"]), (2, "B_SLOG3.mov", "slog3"))
        self.assertEqual(frame.size, (64, 36))  # the fake's still is 64 x 36: never made larger
        line = window.items["PicturesFrom"].Text
        self.assertIn("clip 2, B_SLOG3.mov, at 01:00:02:10, read as Sony S-Log3", line)
        self.assertEqual(sum(1 for e in items[1].events if e[0] == "export"), 1)
        self.assertEqual((items[1].versions, items[1].nodes), (["Version 1"], []))  # nothing in the project changed
        # Refresh after the playhead moved: clip 1, read with the camera picked in the Camera menu
        ops.tl.tc = "01:00:00:10"
        from nolgia_resolve.gradewin import CAMERAS
        window.items["Camera"].CurrentIndex = [k for k, _ in CAMERAS].index("rec709")
        window.refresh_pictures()
        run_ticks(window)
        self.assertEqual(window.frame.source["clip"], 1)
        self.assertIn("read as Rec.709 (the Camera menu)", window.items["PicturesFrom"].Text)
        self.assertNotIn("already", window.items["PicturesFrom"].Text)
        self.assertTrue(all(os.path.isfile(p) for p in window.pictures.values()))
        self.assertEqual(len(window.pictures), len(window.picture_rows))

    def test_a_clip_with_a_grade_says_so(self):
        from nolgia_resolve.gradewin import grade_on
        from nolgia_resolve.grading.engine import LABELS
        item = FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)
        self.assertIsNone(grade_on(item, None))
        item.nodes = [{"label": "", "params": {}, "on": True}]  # an ungraded clip: one empty node
        self.assertIsNone(grade_on(item, None))
        item.nodes = [{"label": "", "params": {}, "on": True}, {"label": "", "params": {}, "on": True}]
        self.assertEqual(grade_on(item, None), "a grade (2 nodes)")
        item.nodes = [{"label": l, "params": {}, "on": True} for l in LABELS]
        self.assertEqual(grade_on(item, None), "NOLGIA's grade")
        ops = FakeOps(os.path.join(self.dir, "luts"), [item])
        window = grade_window_with(ops)
        self.assertIn("The clip has NOLGIA's grade already, so each picture shows the look on top of it",
                      window.items["PicturesFrom"].Text)
        self.assertEqual(window.frame.source["graded"], "NOLGIA's grade")

    def test_no_clip_says_why(self):
        from nolgia_resolve.gradewin import GradeWindow
        ops = FakeOps(os.path.join(self.dir, "luts"), [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)])
        ops.current_item = lambda tl: None
        window = GradeWindow(Panel(ops))
        window.show()
        run_ticks(window)
        self.assertEqual(window.frame.source["kind"], "reference")
        self.assertIn("there is no clip under the playhead", window.items["PicturesFrom"].Text)


if __name__ == "__main__":
    unittest.main()
