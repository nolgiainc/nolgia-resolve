# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Grade clips to match reference pictures (NOL-2878): the measure, the fit, REF TONE and REF COLOR with their Python
twins, the pictures kept on this computer, the grade's `reference` and the NOLGIA Grade window's row."""

import math
import os
import random
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401
from test_grading import FakeItem, FakeOps, as_if_on, node, write_tiff

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import drx, engine, measure
from nolgia_resolve.grading import reference as R
from nolgia_resolve.grading import refmatch as RM


def made_picture(kind, seed=1, w=160, h=90):
    """A made-up picture in DaVinci Intermediate code values: a sky, a wall, a face and a dark ground, lit and
    tinted by kind ("warm low key", "cool high key", "flat" (a plain clip), "green")."""
    rnd = random.Random(seed)
    lift, gain, tint, sat = {"warm low key": (0.10, 0.34, (0.035, -0.002, -0.04), 0.9),
                             "cool high key": (0.30, 0.30, (-0.03, 0.004, 0.035), 0.7),
                             "flat": (0.22, 0.30, (0.0, 0.0, 0.0), 0.6),
                             "green": (0.18, 0.32, (-0.01, 0.03, -0.015), 0.8)}[kind]
    out = []
    for y in range(h):
        for x in range(w):
            t = (h - y) / float(h) * 0.55 + rnd.random() * 0.45
            if y < h // 3:
                base = (0.50, 0.55, 0.62)      # sky
            elif x < w // 3:
                base = (0.58, 0.55, 0.50)      # wall
            elif x < 2 * w // 3:
                base = (0.62, 0.48, 0.40)      # face
            else:
                base = (0.30, 0.31, 0.28)      # ground
            level = lift + gain * t
            mean = sum(base) / 3.0
            out.append(tuple(min(0.99, max(0.0, level + (b - mean) * sat + tc)) for b, tc in zip(base, tint)))
    return out


class MathTest(unittest.TestCase):
    def test_the_colour_map_takes_one_spread_to_the_other(self):
        source, target = (0.004, 0.001, 0.002), (0.001, -0.0005, 0.003)
        a = RM._mkl(source, target)
        f = RM._full
        got = RM._sym(RM._mul(RM._mul(f(a), f(source)), f(a)))
        for x, y in zip(got, target):
            self.assertAlmostEqual(x, y, places=12)
        held = RM._clamp_gains((3.0, 0.5, 0.2), 0.5, 2.0)
        trace, det = held[0] + held[2], held[0] * held[2] - held[1] ** 2
        half = math.sqrt(trace * trace / 4 - det)
        self.assertAlmostEqual(trace / 2 + half, 2.0, places=9)
        self.assertAlmostEqual(trace / 2 - half, 0.5, places=9)

    def test_the_tone_curve_goes_through_its_points_and_never_turns_back(self):
        clip = RM.stats([made_picture("flat")])
        ref = RM.stats([made_picture("warm low key")])
        fit = RM.tone_fit(clip, ref)
        for k, curve in enumerate(fit["curves"]):
            x0, x1, x2, y0, y1, y2 = curve[:6]
            for x, y in ((x0, y0), (x1, y1), (x2, y2)):
                self.assertAlmostEqual(RM._curve(x, curve), y, places=12)
            ys = [RM._curve(i / 200.0, curve) for i in range(-20, 241)]
            self.assertTrue(all(b > a for a, b in zip(ys, ys[1:])), k)

    def test_moves_are_held(self):
        clip = {"channels": [[0.1, 0.2, 0.3]] * 3}
        far = {"channels": [[0.6, 0.7, 0.9]] * 3}
        fit = RM.tone_fit(clip, far)
        self.assertEqual(fit["capped"], ["r", "g", "b"])
        for curve in fit["curves"]:
            self.assertLessEqual(abs(curve[4] - curve[1]), RM.MAX_MOVE + 1e-12)
            self.assertTrue(RM.SLOPES[0] <= curve[6] <= RM.SLOPES[1] and RM.SLOPES[0] <= curve[8] <= RM.SLOPES[1])


class FitTest(unittest.TestCase):
    def check_closes(self, clip_kind, ref_kinds):
        ref = RM.stats([made_picture(k, seed=7 + i) for i, k in enumerate(ref_kinds)])
        fit = RM.fit([made_picture(clip_kind, seed=3)], ref)
        self.assertTrue(fit["ok"])
        before, after = RM.gap(fit["clip"], ref), RM.gap(fit["predicted"], ref)
        self.assertLess(after["tone"], before["tone"] / 4, (before, after))
        self.assertLess(after["chroma"], max(0.006, before["chroma"] / 4), (before, after))
        return ref, fit, before, after

    def test_a_warm_low_key_reference(self):
        ref, fit, before, after = self.check_closes("flat", ["warm low key"])
        mid = RM.numbers(fit["predicted"])["mid"]
        self.assertGreater(mid[0], mid[2])  # red over blue in the mids, as the reference has it
        self.assertLess(RM.numbers(fit["predicted"])["mid"][1], RM.numbers(fit["clip"])["mid"][1])  # darker

    def test_a_cool_high_key_reference(self):
        ref, fit, before, after = self.check_closes("flat", ["cool high key"])
        mid = RM.numbers(fit["predicted"])["mid"]
        self.assertGreater(mid[2], mid[0])
        self.assertGreater(mid[1], RM.numbers(fit["clip"])["mid"][1])  # brighter

    def test_two_pictures_are_one_sample_each_weighted_the_same(self):
        a, b = made_picture("warm low key"), made_picture("cool high key")
        pooled = RM.stats([a, b])
        self.assertEqual(pooled["pictures"], 2)
        self.assertEqual(pooled["channels"], RM.stats([a + b])["channels"])
        for k in range(3):
            lo, hi = sorted((RM.stats([a])["channels"][k][1], RM.stats([b])["channels"][k][1]))
            self.assertTrue(lo <= pooled["channels"][k][1] <= hi)
        self.check_closes("green", ["warm low key", "cool high key"])

    def test_strength_mixes_each_node(self):
        ref = RM.stats([made_picture("warm low key")])
        fit = RM.fit([made_picture("flat")], ref)
        p = (0.3, 0.35, 0.4)
        self.assertEqual(RM.match_python(p, fit, 0.0), list(p))
        full = RM.tone_python(p, fit["tone"])
        half = RM.tone_python(p, fit["tone"], 0.5)
        for a, b, c in zip(p, full, half):
            self.assertAlmostEqual(c, a + (b - a) * 0.5, places=12)

    def test_luma_is_kept_by_the_colour_node(self):
        ref = RM.stats([made_picture("cool high key")])
        fit = RM.fit([made_picture("flat")], ref)
        for p in made_picture("flat")[::997]:
            self.assertAlmostEqual(RM.luma(RM.color_python(p, fit["color"])), RM.luma(p), places=12)

    def test_the_dctls_hold_their_numbers_and_read_back(self):
        ref = RM.stats([made_picture("warm low key")])
        fit = RM.fit([made_picture("flat")], ref)
        name, text = RM.tone_dctl(fit["tone"], 0.8, ["warm.png"])
        self.assertTrue(name.startswith("Steps/Ref tone ") and name.endswith(".dctl"))
        self.assertIn("strength 80%; reference: warm.png", text)
        self.assertIn("__DEVICE__ float3 transform(", text)
        self.assertIn("GPL-3.0-or-later", text)
        kind, back, strength = RM.read_fit(text)
        self.assertEqual((kind, strength), ("tone", 0.8))
        cname, ctext = RM.color_dctl(fit["color"], 0.8, ["warm.png"])
        self.assertTrue(cname.startswith("Steps/Ref color "))
        ckind, cback, _ = RM.read_fit(ctext)
        self.assertEqual(ckind, "color")
        for p in made_picture("flat")[::1301]:
            self.assertEqual(RM.tone_python(p, back), RM.tone_python(p, fit["tone"]))
            self.assertEqual(RM.color_python(p, cback), RM.color_python(p, fit["color"]))
        # each number the DCTL computes with is written into it
        for v in fit["tone"]["curves"][0]:
            self.assertIn(RM.dctl.f(v), text)
        # the same fit and strength give the same file; another strength another
        self.assertEqual(RM.tone_dctl(fit["tone"], 0.8, ["warm.png"])[0], name)
        self.assertNotEqual(RM.tone_dctl(fit["tone"], 0.5, ["warm.png"])[0], name)


class ContentBoxTest(unittest.TestCase):
    def test_the_bars_around_a_picture_of_another_shape_are_left_out(self):
        folder = tempfile.mkdtemp(prefix="nolgia-box-")
        self.addCleanup(shutil.rmtree, folder, True)
        w, h = 192, 108
        pixels = []
        for y in range(h):
            for x in range(w):
                inside = 48 <= x < 144  # a square picture, pillarboxed
                pixels.append((0.6, 0.4, 0.2) if inside and (x + y) % 3 else (0.5, 0.45, 0.3) if inside
                              else (0.0425, 0.0425, 0.0425))
        path = os.path.join(folder, "still.tif")
        write_tiff(path, w, h, pixels)
        with open(path, "rb") as handle:
            data = handle.read()
        layout = measure.tiff_layout(data)
        x0, y0, x1, y1 = measure.content_box(data, layout)
        self.assertTrue(48 <= x0 < 52 and 140 < x1 <= 144, (x0, x1))
        grid = measure.grid_of(data, layout, box=(x0, y0, x1, y1))
        self.assertFalse(any(abs(p[0] - 0.0425) < 0.001 for p in grid))
        self.assertEqual(len(grid), measure.GRID[0] * measure.GRID[1])
        write_tiff(path, 8, 8, [(0.2, 0.2, 0.2)] * 64)
        with open(path, "rb") as handle:
            data = handle.read()
        self.assertIsNone(measure.content_box(data, measure.tiff_layout(data)))


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-ref-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.dict(os.environ, {"NOLGIA_CONFIG_DIR": os.path.join(self.dir, "config")})
        patch.start()
        self.addCleanup(patch.stop)

    def picture(self, name):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as handle:
            handle.write(b"made up")
        return path


class KeptTest(Settings):
    def test_pictures_are_kept_by_path_once_each(self):
        a, b = self.picture("warm.png"), self.picture("cool.jpg")
        self.assertEqual(R.kept(), [])
        self.assertEqual(R.keep([a, b, a]), [a, b])
        self.assertEqual(R.kept(), [a, b])
        good, refused = R.check([a, os.path.join(self.dir, "gone.png"), self.picture("notes.txt"), "  "])
        self.assertEqual(good, [a])
        self.assertEqual([why for _, why in refused], ["there is no such file on this computer",
                                                      refused[1][1]])
        self.assertIn("not a picture", refused[1][1])

    def test_the_argument(self):
        a = self.picture("warm.png")
        self.assertEqual(R.validate(a), [a])
        self.assertEqual(R.validate([a, a]), [a, a])
        self.assertEqual(R.validate(None), [])
        for bad in (5, [5], [""] , [a] * (R.MAX_PICTURES + 1), os.path.join(self.dir, "gone.png")):
            with self.assertRaises(CommandError, msg=bad):
                R.validate(bad)
        args = engine.validate_args({"reference": a})
        self.assertEqual(args["reference"], [a])
        self.assertEqual(engine.validate_args({"action": "inspect", "reference": [a]})["reference"], [a])
        with self.assertRaises(CommandError):
            engine.validate_args({"action": "look", "look": "none", "reference": a})
        lines = " ".join(engine.describe(args)[1])
        self.assertIn("Reference picture: warm.png. DaVinci Resolve reads it on this computer", lines)
        self.assertIn("each clip is matched to the picture on the REF TONE and REF COLOR nodes", lines)
        hero = " ".join(engine.describe(engine.validate_args({"reference": a, "match": 2, "strength": 60}))[1])
        self.assertIn("clip 2 is matched to the picture", hero)
        self.assertIn("every clip gets the same match, at 60%", hero)

    def test_a_read_picture_is_kept_until_it_changes(self):
        a = self.picture("warm.png")
        grid = made_picture("warm low key")
        self.assertIsNone(R.cached(a, "native|gamma 2.4"))
        R.store(a, "native|gamma 2.4", grid)
        back = R.cached(a, "native|gamma 2.4")
        self.assertEqual(len(back), len(grid))
        self.assertLess(max(abs(x - y) for p, q in zip(back, grid) for x, y in zip(p, q)), 1.0 / 65535)
        self.assertIsNone(R.cached(a, "native|rec709-a"))
        key = R.key_of([a], "native|gamma 2.4")
        with open(a, "ab") as handle:
            handle.write(b" and changed")
        self.assertNotEqual(R.key_of([a], "native|gamma 2.4"), key)
        self.assertIsNone(R.cached(a, "native|gamma 2.4"))


class KindTest(Settings):
    def test_the_api_sends_a_reference_grade_as_grade_ref_and_it_waits_for_the_click(self):
        import fake_resolve as fake
        from nolgia_resolve import progress
        from nolgia_resolve.core.commands import CAPABILITIES, Command, validate
        from nolgia_resolve.core.mainthread import Ticket
        from nolgia_resolve.ops import Ops
        from nolgia_resolve.runtime import Controller
        a = self.picture("warm.png")
        self.assertIn("grade_ref", CAPABILITIES)  # NOLGIA's API sends `reference` only to a plugin with this kind
        self.assertEqual(validate("grade_ref", {"reference": a})["reference"], [a])
        self.assertEqual(validate("grade", {"reference": a})["reference"], [a])  # the Grade window's own grade
        with self.assertRaises(CommandError):
            validate("grade_ref", {"action": "apply"})
        self.assertTrue(callable(getattr(Ops, "do_grade_ref", None)))
        self.assertEqual(progress.done_note("grade_ref", {"clips": [1, 2]}), "graded 2 clips")
        controller = Controller(fake.sample(), env={"NOLGIA_CONFIG_DIR": os.path.join(self.dir, "c"),
                                                    "NOLGIA_KEEPER": "0"}, log=lambda message: None)
        for action, waits in (("apply", True), ("inspect", False)):
            command = Command({"id": "cmd-1", "kind": "grade_ref", "args": {"action": action, "reference": a},
                               "timeout_seconds": 60})
            command.args = validate("grade_ref", command.args)
            request = controller._needs_approval(Ticket(command))
            self.assertEqual(request is not None, waits, action)
            if waits:
                self.assertEqual(request.approve_label, "Grade clips")
                self.assertIn("Reference picture: warm.png.", " ".join(request.lines))

# ------------------------------------------------------------ the grade, with a stand-in Resolve

class RefItem(FakeItem):
    """A clip whose REF TONE and REF COLOR, when on, work as their DCTLs say (read back from the files)."""
    root = None

    def frame(self):
        w, h, pixels = FakeItem.frame(self)
        if self.all_on():
            return w, h, pixels
        for label in engine.REF_LABELS:
            n = next((n for n in self.nodes if n["label"] == label), None)
            path = n and n["on"] and n["params"].get(drx.LUT_PATH)
            if not path:
                continue
            with open(os.path.join(self.root, *path.split("\\")), encoding="utf-8") as handle:
                kind, fit, strength = RM.read_fit(handle.read())
            fn = RM.tone_python if kind == "tone" else RM.color_python
            pixels = [fn(p, fit, strength) for p in pixels]
        return w, h, pixels


class GradeBase(Settings):
    def setUp(self):
        Settings.setUp(self)
        as_if_on(self, "win32")
        self.root = os.path.join(self.dir, "luts")
        RefItem.root = self.root
        self.items = [RefItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                      RefItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                      RefItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0)]
        self.ops = FakeOps(self.root, self.items)
        self.warm = self.picture("warm.png")
        self.cool = self.picture("cool.png")
        self.made = {self.warm: made_picture("warm low key"), self.cool: made_picture("cool high key")}
        self.read = []

        def read(ops, pictures, cst_in, log=None):
            self.read.append((list(pictures), cst_in.label))
            return [(p, self.made[p]) for p in pictures]
        patch = mock.patch.object(R, "read", read)
        patch.start()
        self.addCleanup(patch.stop)

    def grade(self, **given):
        return engine.Grader(self.ops).run(engine.validate_args(dict({"camera": "slog3"}, **given)))


class GradeTest(GradeBase):
    def test_each_clip_is_matched_on_its_own_nodes(self):
        out = self.grade(reference=[self.warm])
        self.assertEqual(self.read, [([self.warm], "CST IN")])
        ref = out["reference"]
        self.assertEqual(ref["pictures"], [self.warm])
        self.assertEqual(ref["matched"], [1, 2, 3])
        self.assertEqual(ref["numbers"], RM.numbers(RM.stats([self.made[self.warm]])))
        paths = set()
        for item, clip in zip(self.items, out["clips"]):
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertTrue(all(n["on"] for n in item.nodes))
            m = clip["reference_match"]
            self.assertTrue(m["matched"])
            self.assertEqual(m["fitted_on"], "this clip")
            tone = node(item, "REF TONE")["params"][drx.LUT_PATH]
            self.assertTrue(tone.startswith("NOLGIA Grade\\Steps\\Ref tone "), tone)
            self.assertTrue(node(item, "REF COLOR")["params"][drx.LUT_PATH].startswith("NOLGIA Grade\\Steps\\Ref color "))
            paths.add(tone)
            self.assertLess(m["gap_after"]["tone"], m["gap_before"]["tone"])
            self.assertLess(m["gap_after"]["chroma"], m["gap_before"]["chroma"] + 1e-9)
            for key in ("black", "mid", "white", "chroma", "band_edges"):
                self.assertIn(key, m["before"])
                self.assertIn(key, m["after"])
        self.assertEqual(len(paths), 3)  # each clip its own match
        # the correction is as without a reference: BALANCE and EXPOSURE do not take the match
        plain = engine.Grader(self.ops).run(engine.validate_args({"camera": "slog3"}))
        for a, b in zip(out["clips"], plain["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))

    def test_a_hero_gives_every_clip_its_match(self):
        out = self.grade(reference=[self.warm, self.cool], match=3, strength=70)
        tones = set(node(i, "REF TONE")["params"][drx.LUT_PATH] for i in self.items)
        colors = set(node(i, "REF COLOR")["params"][drx.LUT_PATH] for i in self.items)
        self.assertEqual((len(tones), len(colors)), (1, 1))
        self.assertEqual([c["reference_match"]["fitted_on"] for c in out["clips"]], ["clip 3, the hero"] * 3)
        for clip in out["clips"]:  # two pictures of different colors pooled: luma's tone and the chroma both come closer
            m = clip["reference_match"]
            self.assertLess(m["gap_after"]["tone"], m["gap_before"]["tone"])
            self.assertLess(m["gap_after"]["chroma"], m["gap_before"]["chroma"])
            self.assertEqual(len(m["after"]["luma"]), 3)
        self.assertEqual(out["reference"]["strength"], 0.7)
        with open(os.path.join(self.root, *tones.pop().split("\\")), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("strength 70%; reference: warm.png; cool.png", text)
        self.assertEqual(len(out["reference"]["each"]), 2)

    def test_a_colour_managed_project_is_refused_before_anything_changes(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        with self.assertRaises(CommandError) as caught:
            self.grade(reference=[self.warm])
        self.assertIn("not colour managed", str(caught.exception))
        self.assertEqual([i.events for i in self.items], [[], [], []])
        self.assertEqual(self.read, [])

    def test_a_picture_resolve_cannot_read_stops_before_anything_changes(self):
        def refuse(ops, pictures, cst_in, log=None):
            raise CommandError("DaVinci Resolve did not import the reference picture (warm.png)")
        with mock.patch.object(R, "read", refuse):
            with self.assertRaises(CommandError):
                self.grade(reference=[self.warm])
        self.assertEqual([i.events for i in self.items], [[], [], []])

    def test_without_a_reference_the_nodes_are_empty(self):
        out = self.grade()
        for item in self.items:
            self.assertEqual(node(item, "REF TONE")["params"], {})
            self.assertEqual(node(item, "REF COLOR")["params"], {})
        self.assertNotIn("reference", out)
        self.assertNotIn("reference_match", out["clips"][0])

    def test_inspect_reads_the_pictures_numbers(self):
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "inspect", "reference": [self.cool]}))
        self.assertTrue(out["reference"]["read"])
        self.assertEqual(out["reference"]["numbers"], RM.numbers(RM.stats([self.made[self.cool]])))
        self.assertEqual([i.events for i in self.items], [[], [], []])


# ------------------------------------------------------------ the NOLGIA Grade window's row

class LateItem(RefItem):
    """A clip whose REF TONE and REF COLOR are drawn only from the `late`th frame on (Resolve compiles a new DCTL
    the first time it draws it, and shows the frame without it until then)."""
    late = 0

    def frame(self):
        if not self.all_on() and any(n["on"] and n["params"].get(drx.LUT_PATH) for n in self.nodes
                                     if n["label"] in engine.REF_LABELS) and self.late > 0:
            self.late -= 1
            return FakeItem.frame(self)
        return RefItem.frame(self)


class SettleTest(GradeBase):
    def setUp(self):
        GradeBase.setUp(self)
        self.items = [LateItem(i.name, i.start, i.end, i.gains, i.stops) for i in self.items]
        self.ops = FakeOps(self.root, self.items)
        patch = mock.patch.object(engine, "TWIN_WAIT", 0.0)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_still_is_kept_once_two_exports_in_a_row_are_the_same(self):
        class Ops(object):
            def __init__(self, frames):
                self.frames, self.exports = list(frames), 0

            def _export_still(self, project, path):
                self.exports += 1
                if not self.frames:
                    return False
                with open(path, "wb") as handle:
                    handle.write(self.frames.pop(0) if len(self.frames) > 1 else self.frames[0])
                return True
        path = os.path.join(self.dir, "still.tif")
        ops = Ops([b"before", b"drawn", b"drawn"])
        self.assertEqual((R.settled_still(ops, None, path), ops.exports), (b"drawn", 3))
        ops = Ops([b"drawn"])
        self.assertEqual((R.settled_still(ops, None, path), ops.exports), (b"drawn", 2))
        self.assertIsNone(R.settled_still(Ops([]), None, path))

    def test_the_frames_after_are_read_again_until_resolve_draws_the_match(self):
        for item in self.items:
            item.late = 4  # more than one settled still: the first reading after shows the clip without the match
        out = self.grade(reference=[self.warm])
        for item, clip in zip(self.items, out["clips"]):
            m = clip["reference_match"]
            self.assertNotIn("after_note", m)
            self.assertLess(m["gap_after"]["tone"], m["gap_before"]["tone"])
            self.assertEqual(item.late, 0)

    def test_a_match_resolve_never_draws_is_said(self):
        for item in self.items:
            item.late = 10 ** 6
        out = self.grade(reference=[self.warm])
        for clip in out["clips"]:
            m = clip["reference_match"]
            self.assertIn("the numbers after may not be the match's", m["after_note"])
            self.assertEqual(m["after"], m["before"])

class WindowTest(Settings):
    def setUp(self):
        Settings.setUp(self)
        as_if_on(self, "win32")
        lut_dir = os.path.join(self.dir, "luts")
        os.makedirs(lut_dir)
        patch = mock.patch.dict(os.environ, {"NOLGIA_LUT_DIR": lut_dir})
        patch.start()
        self.addCleanup(patch.stop)
        self.warm = self.picture("warm.png")
        self.cool = self.picture("cool.jpg")
        self.made = {self.warm: made_picture("warm low key"), self.cool: made_picture("cool high key")}
        self.read = []

        def read(ops, pictures, cst_in, log=None):
            self.read.append(list(pictures))
            return [(p, self.made[p]) for p in pictures]
        patch = mock.patch.object(R, "read", read)
        patch.start()
        self.addCleanup(patch.stop)
        self.ops = FakeOps(lut_dir, [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)])

    def window(self):
        from test_import_looks import FakeFusion
        from test_thumbs import Panel, run_ticks
        from nolgia_resolve.gradewin import GradeWindow
        panel = Panel(self.ops)
        panel.fusion = FakeFusion()
        window = GradeWindow(panel)
        window.show()
        run_ticks(window)
        return window

    def test_add_from_the_dialog_and_the_box_then_remove(self):
        from test_thumbs import run_ticks
        from nolgia_resolve.gradewin import NO_REF, PICK_REF_DIALOG
        window = self.window()
        self.assertEqual(window.items["RefPictures"].rows, [NO_REF])
        self.assertNotIn("reference", window.args("apply"))
        fusion = window.panel.fusion
        fusion.files = {"Path": self.dir + os.sep, 1.0: "warm.png", 2.0: "notes.txt"}
        self.picture("notes.txt")
        window.win.fire("AddRef")
        self.assertEqual(fusion.asked[0], ("file", "", "", {"FReqB_Multi": True, "FReqS_Title": PICK_REF_DIALOG}))
        status = window.items["GradeStatus"].Text
        self.assertIn("Reference picture added: warm.png. Correct and grade matches the clips to it on the REF TONE "
                      "and REF COLOR nodes.", status)
        self.assertIn("Not added: notes.txt: it is not a picture DaVinci Resolve reads", status)
        self.assertEqual(R.kept(), [self.warm])
        self.assertEqual(window.items["RefPictures"].rows, ["warm.png"])
        self.assertEqual(self.read, [[self.warm]])  # read once, by DaVinci Resolve
        window.items["RefPath"].Text = '"%s"' % self.cool
        window.win.fire("AddRefPath")
        self.assertEqual(R.kept(), [self.warm, self.cool])
        self.assertEqual(window.items["RefPath"].Text, "")
        self.assertEqual(self.read, [[self.warm], [self.cool]])  # warm.png came from this computer's copy
        args = engine.validate_args(window.args("apply"))
        self.assertEqual(args["reference"], [self.warm, self.cool])
        from test_preview import pick
        from nolgia_resolve.gradewin import NO_LOOK
        pick(window, NO_LOOK)
        self.assertNotIn("reference", window.args("look"))
        # the pictures follow: each is drawn on the frame as REF TONE and REF COLOR leave it
        run_ticks(window)
        self.assertIn("Matched to warm.png, cool.jpg.", window.items["PicturesFrom"].Text)
        source = window.picture_rows[0][1]
        frame = window.picture_input(window.frame, source)[0]
        matched = window.picture_input(window.frame, source, match=1.0)[0]
        self.assertNotEqual(frame.key, matched.key)
        fit = RM.fit([frame.pixels[::max(1, len(frame.pixels) // 16000)]], RM.stats(
            [self.made[self.warm], self.made[self.cool]]))
        for a, b in zip(matched.pixels[5], RM.match_python(frame.pixels[5], fit, 1.0)):
            self.assertAlmostEqual(a, b, places=5)  # the window's copy of warm.png is kept in 16 bits
        # a new session: the window reads them from this computer, DaVinci Resolve is not asked again
        again = self.window()
        self.assertIsNotNone(again.ref_stats)
        self.assertEqual(len(self.read), 2)
        window.items["RefPictures"].CurrentIndex = 0
        window.win.fire("RemoveRef")
        self.assertIn("Removed warm.png from the reference pictures. The file stays where it is.",
                      window.items["GradeStatus"].Text)
        self.assertEqual(R.kept(), [self.cool])
        self.assertTrue(os.path.isfile(self.warm))

    def test_the_preview_shows_the_match_on_the_right_only(self):
        from test_preview import pick, run_preview
        from nolgia_resolve.gradewin import NO_LOOK
        R.keep([self.warm])
        window = self.window()
        pick(window, NO_LOOK)
        window.win.fire("PreviewClip")
        run_preview(window)
        self.assertIn("Without a look or the reference match", window.preview.items["Before"].Text)
        self.assertIn("matched to the reference, at 100%", window.preview.items["After"].Text)
        before = window.picture_input(window.preview.frame, window.sources["none"])[0]
        after = window.picture_input(window.preview.frame, window.sources["none"], match=1.0)[0]
        self.assertNotEqual(before.pixels[100], after.pixels[100])
        window.items["Strength"].Value = 40
        window.win.fire("Strength", "ValueChanged")
        run_preview(window)
        self.assertIn("matched to the reference, at 40%", window.preview.items["After"].Text)


if __name__ == "__main__":
    unittest.main()
