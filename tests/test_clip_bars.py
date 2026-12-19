# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A clip's still read without its black bars (measure.clip_box, NOL-2901): a clip of another shape than the timeline's
comes out of DaVinci Resolve between black bars, and the log test, the correction, the reference match and the finished
picture's check read the picture only. A full frame is read exactly as before. Made TIFFs throughout."""

import os
import random
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)

import camera_footage as F
from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import camera as K
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import engine, measure as M, reference as R, scopes as S
from test_grading import FakeItem, FakeOps, W, H, as_if_on, inside_picture, scene, write_tiff

BLACK = (0.0, 0.0, 0.0)


def framed(w, h, pixels, left=0, right=0, top=0, bottom=0, bar=BLACK):
    """(width, height, pixels): a w x h picture (pixels row by row) with bars around it."""
    out = []
    for y in range(h + top + bottom):
        for x in range(w + left + right):
            inside = top <= y < top + h and left <= x < left + w
            out.append(pixels[(y - top) * w + (x - left)] if inside else bar)
    return w + left + right, h + top + bottom, out


def old_still(path):
    """scopes.read_still as it read every still before: the whole frame."""
    with open(path, "rb") as handle:
        data = handle.read()
    layout = M.tiff_layout(data)
    return {"grid": M.grid_of(data, layout), "ends": S.channel_ends(data, layout),
            "pixels": layout["width"] * layout["height"]}


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-bars-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.n = 0

    def tiff(self, w, h, pixels, bits=16):
        self.n += 1
        path = os.path.join(self.dir, "s%d.tif" % self.n)
        write_tiff(path, w, h, pixels, bits)
        return path

    def box(self, path):
        with open(path, "rb") as handle:
            data = handle.read()
        return M.clip_box(data, M.tiff_layout(data))


class FullFrameTest(Folder):
    def test_a_full_frame_reads_as_before_value_for_value(self):
        """No bars: the same grid as read_tiff_grid, the same finished-picture still, no inset."""
        rnd = random.Random(7)
        noisy = [[rnd.random() for _ in range(3)] for _ in range(192 * 108)]
        slog3 = F.record(F.scene("day", 192, 108), "slog3", -2, "video")
        night = F.record(F.scene("night", 192, 108), "bt709", -2)
        sky = [BLACK] * (192 * 20) + night[192 * 20:]  # a picture's own black, crushed in full rows at one edge
        white = [(1.0, 1.0, 1.0)] * (192 * 12) + night[192 * 12:-192 * 12] + [(1.0, 1.0, 1.0)] * (192 * 12)
        cases = [(64, 36, scene(), 16), (192, 108, noisy, 16), (192, 108, noisy, 8), (192, 108, slog3, 16),
                 (192, 108, sky, 16), (192, 108, white, 16), (W, H, inside_picture(), 16)]
        for w, h, pixels, bits in cases:
            path = self.tiff(w, h, pixels, bits)
            self.assertIsNone(self.box(path))
            grid, box = M.read_clip(path)
            self.assertIsNone(box)
            self.assertEqual(grid, M.read_tiff_grid(path))
            self.assertEqual(M.read_clip_grid(path), M.read_tiff_grid(path))
            self.assertEqual(S.read_still(path), old_still(path))
            self.assertEqual(S.read_still(path, None), old_still(path))

    def test_a_frame_all_one_color_is_read_whole(self):
        for color in (BLACK, (0.2, 0.2, 0.2)):
            path = self.tiff(32, 18, [color] * (32 * 18))
            self.assertIsNone(self.box(path))
            self.assertEqual(M.read_clip_grid(path), M.read_tiff_grid(path))

    def test_content_box_for_reference_pictures_is_as_it_was(self):
        """Reference pictures keep their reader: any even edge, any color, a 1% inset on every side."""
        w, h, pixels = framed(100, 100, [(0.6, 0.4, 0.2) if i % 3 else (0.5, 0.45, 0.3) for i in range(10000)],
                              left=46, right=46, bar=(0.9, 0.9, 0.9))
        path = self.tiff(w, h, pixels)
        with open(path, "rb") as handle:
            data = handle.read()
        layout = M.tiff_layout(data)
        self.assertEqual(M.content_box(data, layout), (47, 1, 145, 99))
        self.assertIsNone(M.clip_box(data, layout))  # white bars are no clip's bars


class BarsTest(Folder):
    def test_bars_left_and_right(self):
        """A 9:16 S-Log3 clip on a 16:9 timeline: the bars made the log test say "not log"; without them it is log."""
        picture = F.record(F.scene("day", 152, 270), "slog3", -2, "video")
        w, h, pixels = framed(152, 270, picture, left=164, right=164)
        path = self.tiff(w, h, pixels)
        self.assertEqual(self.box(path), (165, 0, 315, 270))  # 1% of the picture's width inside each bar
        grid = M.read_clip_grid(path)
        self.assertEqual(len(grid), M.GRID[0] * M.GRID[1])
        self.assertFalse(any(p == BLACK for p in grid))
        before = K.log_verdict(K.picture_stats(M.read_tiff_grid(path)))
        self.assertEqual(before[0], "not log")
        self.assertIn("deeper than any log curve's black", before[1])
        self.assertEqual(K.log_verdict(K.picture_stats(grid))[0], "log")
        self.assertEqual(K.log_verdict(K.picture_stats(picture))[0], "log")

    def test_bars_top_and_bottom(self):
        """A scope clip (2.4:1) on a 16:9 timeline: letterboxed."""
        picture = F.record(F.scene("day", 480, 200), "slog3", -1, "video")
        w, h, pixels = framed(480, 200, picture, top=35, bottom=35)
        path = self.tiff(w, h, pixels)
        self.assertEqual(self.box(path), (0, 37, 480, 233))
        self.assertEqual(K.log_verdict(K.picture_stats(M.read_tiff_grid(path)))[0], "not log")
        self.assertEqual(K.log_verdict(K.picture_stats(M.read_clip_grid(path)))[0], "log")

    def test_bars_lifted_by_a_grade_still_count(self):
        """Through the grade's nodes the bars can come out lifted (an offset), still even and dark."""
        picture = scene(w=64, h=36)
        w, h, pixels = framed(64, 36, picture, left=16, right=16, bar=(0.06, 0.06, 0.06))
        path = self.tiff(w, h, pixels)
        self.assertEqual(self.box(path), (16, 0, 80, 36))
        self.assertEqual(M.read_clip_grid(path), M.read_tiff_grid(self.tiff(64, 36, picture)))

    def test_bars_of_two_sizes_leave_out_the_smaller(self):
        """The part left out is what both sides have: a crushed band beside one bar stays in the picture."""
        picture = F.record(F.scene("night", 192, 80), "bt709", 0)
        picture = [BLACK] * (192 * 10) + picture[192 * 10:]  # its own black, crushed in full rows at the top
        w, h, pixels = framed(192, 80, picture, top=14, bottom=14)
        path = self.tiff(w, h, pixels)
        self.assertEqual(self.box(path), (0, 14, 192, 94))  # 80 rows: 1% is 0
        self.assertTrue(any(p == BLACK for p in M.read_clip_grid(path)))

    def test_a_crushed_band_at_one_edge_or_inside_is_read(self):
        night = F.record(F.scene("night", 192, 108), "bt709", 0)
        top = [BLACK] * (192 * 30) + night[192 * 30:]
        middle = night[:192 * 40] + [BLACK] * (192 * 20) + night[192 * 60:]
        rnd = random.Random(3)
        grainy = [[max(0.0, rnd.gauss(0.0, 0.004)) for _ in range(3)] for _ in range(192 * 15)]
        noisy_bars = grainy + night[192 * 15:-192 * 15] + grainy  # dark but not even: the picture's own
        for pixels in (top, middle, noisy_bars):
            self.assertIsNone(self.box(self.tiff(192, 108, pixels)))

    def test_rec709_clips_with_crushed_bars_baked_in_never_read_as_log(self):
        """Every made Rec.709 picture (three kinds, six scenes, five exposures), with black bars baked into the file
        at the top and bottom and, turned upright, at the sides: read without them, each says what the picture alone
        says (never "log"); each made log picture between bars says "log" or "unclear", never "not log"."""
        counts = {}
        for kind in F.SCENES:
            for upright in (False, True):
                pw, ph = (27, 48) if upright else (48, 27)
                light = F.scene(kind, pw, ph)
                for how in F.NOT_LOG + ("slog3", "logc4", "vlog"):
                    for s in F.STOPS if how in F.NOT_LOG else (-2, 0, 2):
                        picture = F.record(light, how, s, "video" if how in C.CAMERAS else "code")
                        sides = dict(left=29, right=29) if upright else dict(top=6, bottom=6)
                        w, h, pixels = framed(pw, ph, picture, **sides)
                        path = self.tiff(w, h, pixels)
                        alone = K.log_verdict(K.picture_stats(picture))[0]
                        now = K.log_verdict(K.picture_stats(M.read_clip(path, pw, ph)[0]))[0]
                        was = K.log_verdict(K.picture_stats(M.read_tiff_grid(path, w, h)))[0]
                        self.assertEqual(now, alone, (kind, how, s, upright))
                        truth = "not log" if how in F.NOT_LOG else "log"
                        self.assertNotIn(now, [v for v in ("log", "not log") if v != truth], (kind, how, s, upright))
                        counts[(truth, was, now)] = counts.get((truth, was, now), 0) + 1
        self.assertEqual(sum(v for (t, was, _), v in counts.items() if t == "log" and was != "not log"), 0)
        self.assertGreater(sum(v for (t, _, now), v in counts.items() if t == "log" and now == "log"), 10)

    def test_a_crushed_black_at_both_edges_is_read_like_bars(self):
        """A Rec.709 picture's own black crushed to one value in full rows at the top and the bottom looks like bars
        baked into the file, and is left out. The numbers docs/camera-detect.md gives."""
        w, h = 48, 27
        counts = {}
        for kind in F.SCENES:
            light = F.scene(kind, w, h)
            for how in F.NOT_LOG:
                for s in F.STOPS:
                    picture = F.record(light, how, s)
                    for rows in (2, 5, 8):
                        crushed = [BLACK] * (rows * w) + picture[rows * w:(h - rows) * w] + [BLACK] * (rows * w)
                        path = self.tiff(w, h, crushed)
                        self.assertEqual(self.box(path), (0, rows, w, h - rows))
                        was = K.log_verdict(K.picture_stats(M.read_tiff_grid(path, w, h)))[0]
                        now = K.log_verdict(K.picture_stats(M.read_clip(path, w, h - 2 * rows)[0]))[0]
                        counts[(was, now)] = counts.get((was, now), 0) + 1
                        if now == "log":
                            self.assertEqual((kind, how, rows), ("night", "filmic", 8))
                            self.assertIn(s, (1, 2))
        self.assertEqual(counts, {("not log", "not log"): 97, ("not log", "unclear"): 171, ("not log", "log"): 2})


class FinishedPictureTest(Folder):
    def test_the_check_reads_the_picture_not_its_bars(self):
        """The bars sat at the very bottom of the range: the clipping and shadows rows flagged every such clip."""
        w, h, pixels = framed(W, H, inside_picture(), left=60, right=60)
        path = self.tiff(w, h, pixels)
        was = S.check([old_still(path)], None, None)
        self.assertIn("clipping", was["outside"])
        self.assertIn("shadows", was["outside"])
        still = S.read_still(path)
        self.assertEqual(still["pixels"], (W - 2) * H)  # the picture, 1% inside its bars
        now = S.check([still], None, None)
        self.assertEqual(now["outside"], [])
        self.assertEqual((now["rows"]["clipping"]["value"], now["rows"]["shadows"]["status"]), (0.0, "inside"))


class BarredItem(FakeItem):
    """A clip of another shape: DaVinci Resolve exports it between black bars, 16 pixels each side."""

    def frame(self):
        w, h, pixels = FakeItem.frame(self)
        return framed(w, h, pixels, left=16, right=16)


class EngineTest(unittest.TestCase):
    def setUp(self):
        as_if_on(self, "win32")
        self.root = tempfile.mkdtemp(prefix="nolgia-bars-grade-")
        self.addCleanup(shutil.rmtree, self.root, True)
        patch = mock.patch.object(engine.Grader, "user_luts", lambda grader, args: [])
        patch.start()
        self.addCleanup(patch.stop)

    def clip(self, kind, name, shot="slog3", props=None, gains=(1.0, 1.0, 1.0), stops=0.0, start=0):
        item = kind(name, start, start + 48, gains, stops)
        item.shot, item.props = shot, {} if props is None else props
        return item

    def run_grade(self, items, args):
        return engine.Grader(FakeOps(self.root, items)).run(engine.validate_args(args))

    def as_before(self):
        """Every clip still read whole, as before NOL-2901."""
        whole = M.read_tiff_grid
        for p in (mock.patch.object(M, "read_clip", lambda path, cols=M.GRID[0], rows=M.GRID[1]:
                                    (whole(path, cols, rows), None)),
                  mock.patch.object(M, "read_clip_grid", whole),
                  mock.patch.object(S, "read_still", lambda path, box=None: old_still(path))):
            p.start()
            self.addCleanup(p.stop)

    def test_a_log_clip_between_bars_measures_as_log(self):
        named = lambda kind: self.clip(kind, "A_SLOG3.mov")  # its name says S-Log3; the picture must agree
        out = self.run_grade([named(BarredItem)], {"correct": False})
        self.assertEqual((out["clips"][0]["camera"], out["clips"][0]["camera_sure"]), ("slog3", True))
        self.assertIn("the picture measures as log", out["clips"][0]["camera_found_by"])
        # Nothing names it: it asks which log, and never calls it Rec.709.
        with self.assertRaises(CommandError) as caught:
            self.run_grade([self.clip(BarredItem, "clip.mov")], {"correct": False})
        need = caught.exception.result["needs_camera"]
        self.assertIn("the picture measures as log", need[0]["camera_found_by"])
        self.as_before()
        out = self.run_grade([self.clip(BarredItem, "clip.mov")], {"correct": False})
        self.assertEqual((out["clips"][0]["camera"], out["clips"][0]["camera_sure"]), ("rec709", True))
        self.assertIn("the picture measures as not log", out["clips"][0]["camera_found_by"])

    def test_a_log_verdict_between_bars_is_never_sure_by_itself(self):
        """A maker with one log (Apple): log from the picture settles a full frame, but between bars it asks, Rec.709
        among the choices: a Rec.709 picture's own crushed black at two edges looks like bars."""
        apple = {"Camera Manufacturer": "Apple"}
        out = self.run_grade([self.clip(FakeItem, "IMG_0001.MOV", props=apple)], {"correct": False})
        self.assertEqual((out["clips"][0]["camera"], out["clips"][0]["camera_sure"]), ("applelog", True))
        self.assertIn("the picture measures as log:", out["clips"][0]["camera_found_by"])
        with self.assertRaises(CommandError) as caught:
            self.run_grade([self.clip(BarredItem, "IMG_0001.MOV", props=apple)], {"correct": False})
        need = caught.exception.result["needs_camera"]
        self.assertEqual(need[0]["camera_choices"], ["applelog", "rec709"])
        self.assertIn("but black bars were left out of it, so the picture alone does not settle it",
                      need[0]["camera_found_by"])
        self.assertIn("Which is clip 1 (IMG_0001.MOV): Apple Log / Rec.2020 (applelog) or Rec.709 (not log) (rec709)?",
                      str(caught.exception))
        # A name that names the log still settles it between bars.
        out = self.run_grade([self.clip(BarredItem, "IMG_0001_SLOG3.MOV", props=apple)], {"correct": False})
        self.assertEqual((out["clips"][0]["camera"], out["clips"][0]["camera_sure"]), ("slog3", True))

    def correction(self, kind, before=False):
        if before:
            self.as_before()
        items = [self.clip(kind, "A_SLOG3.mov", gains=(0.86, 1.0, 1.18), stops=-0.8),
                 self.clip(kind, "B_SLOG3.mov", gains=(1.0, 1.12, 0.97), stops=0.5, start=48)]
        out = self.run_grade(items, {"cameras": {"1": "slog3", "2": "slog3"}})
        return [dict((k, c.get(k)) for k in ("balance_stops", "exposure_stops", "measured", "finished_picture"))
                for c in out["clips"]]

    def test_the_correction_between_bars_is_the_full_frame_correction(self):
        """The bars' 16 pixels each side are left out, and the 64 pixel picture is read on the same points as the
        same clip in a full frame: every number of the correction and of the finished picture's check is the same."""
        full = self.correction(FakeItem)
        self.assertTrue(full[0]["measured"] and full[0]["finished_picture"]["read"])
        self.assertEqual(self.correction(BarredItem), full)

    def test_a_full_frame_correction_is_as_before(self):
        now = self.correction(FakeItem)
        self.assertEqual(self.correction(FakeItem, before=True), now)

    def test_the_reference_match_reads_the_clip_without_its_bars(self):
        """still_grids, the clip side of the reference match (measured_grids): the same grids as the full frame's."""
        patch = mock.patch.object(R, "SETTLE_PAUSE", 0.0)
        patch.start()
        self.addCleanup(patch.stop)
        grids = {}
        for kind in (FakeItem, BarredItem):
            item = self.clip(kind, "A_SLOG3.mov", gains=(0.86, 1.0, 1.18), stops=-0.8)
            ops = FakeOps(self.root, [item])
            grader = engine.Grader(ops)
            facts = ops.timeline_facts(ops.tl)
            grids[kind] = grader.still_grids(ops, ops.tl, facts, grader.frame_offsets(item, facts, 2), self.root)
        self.assertEqual(len(grids[FakeItem]), 2)
        self.assertEqual(grids[BarredItem], grids[FakeItem])
        self.as_before()
        item = self.clip(BarredItem, "A_SLOG3.mov", gains=(0.86, 1.0, 1.18), stops=-0.8)
        ops = FakeOps(self.root, [item])
        grader = engine.Grader(ops)
        facts = ops.timeline_facts(ops.tl)
        self.assertNotEqual(grader.still_grids(ops, ops.tl, facts, grader.frame_offsets(item, facts, 2), self.root),
                            grids[FakeItem])

    def test_before_the_bars_moved_the_correction(self):
        full = self.correction(FakeItem)
        self.assertNotEqual(self.correction(BarredItem, before=True), full)


if __name__ == "__main__":
    unittest.main()
