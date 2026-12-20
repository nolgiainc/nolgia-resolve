# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The whole picture as a second witness of a matched clip's colour (engine.whole_witness, WHOLE_ALIKE_STOPS), on
frames made here and against the stand-in Resolve of test_grading.

Two scenes, each a hero and a second framing of it (other proportions, other places on the frame): darks, mids, a
grey stone, skin, a white thing and bright things that are warm (lit sand) or cool (snow in the shade). A camera's
warm or cool error is a gain per channel on the second framing. Every answer the rule does not act on is pinned to
the answer the code gives with stats alone (no grids), which is the code before this change: the rest of the suite
pins that path."""

import json
import math
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)
import test_grading as G

from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import drx, engine
from nolgia_resolve.grading import measure as M

W, H = M.GRID
BLACK, ROCK, LEAF, STONE = (0.006, 0.006, 0.006), (0.040, 0.032, 0.024), (0.10, 0.12, 0.07), (0.20, 0.19, 0.17)
SKIN = (0.50, 0.31, 0.21)
WHITE = (0.52, 0.52, 0.52)
SAND = (0.70, 0.58, 0.36)    # warm bright things: a cool error makes them look neutral, and the white picks them
SNOW = (0.40, 0.52, 0.70)    # cool bright things: so does a warm error
BRICK = (0.15, 0.07, 0.05)   # mids of another colour than the hero's foliage


def parts(bright, skin=0.06, white=0.08, lit=0.22, stone=0.18, mids=LEAF):
    """(share, linear Rec.709 colour, spread in stops either way, lit by the scene's light on the bright things)."""
    return [(0.08, BLACK, 0.3, False), (0.12, ROCK, 0.3, False), (0.25, mids, 0.4, False), (stone, STONE, 0.3, False),
            (skin, SKIN, 0.15, False), (lit, bright, 0.3, True), (white, WHITE, 0.05, True)]


SCENES = {"warm": (parts(SAND), parts(SAND, skin=0.05, white=0.07, lit=0.24, stone=0.17)),
          "cool": (parts(SNOW), parts(SNOW, skin=0.05, white=0.07, lit=0.24, stone=0.17))}


def frame(spec, error=(0.0, 0.0, 0.0), stops=0.0, shift=0, tops=(0.0, 0.0, 0.0)):
    """A frame on the measuring grid in DaVinci Intermediate, as a 16-bit still holds it: the scene times a camera's
    error (stops per channel, on every point) and its exposure; tops (stops per channel) only on the lit things."""
    total = W * H
    weight = sum(p[0] for p in spec)
    points = []
    for share, rgb, spread, lit in spec:
        n = int(round(share / weight * total))
        lin = C.mat_vec(C.REC709_TO_DWG, rgb)
        light = [2.0 ** (e + stops + (t if lit else 0.0)) for e, t in zip(error, tops)]
        for i in range(n):
            f = 2.0 ** (((i * 7919) % n / float(max(n - 1, 1)) - 0.5) * 2 * spread)
            points.append([v * f * k for v, k in zip(lin, light)])
    points = (points + [points[-1]] * total)[:total]
    points = points[shift:] + points[:shift]
    code = lambda v: round(min(max(C.di_encode(max(v, 0.0)), 0.0), 1.0) * 65535.0) / 65535.0  # noqa: E731
    return [tuple(code(v) for v in p) for p in points]


def frames(spec, error=(0.0, 0.0, 0.0), stops=0.0, start=0, tops=(0.0, 0.0, 0.0)):
    return [frame(spec, error, stops, start + 1231 * k, tops) for k in range(3)]


def warm(stops):
    """A camera's warm (plus) or cool (minus) error: red up and blue down by half the stops each."""
    return (stops / 2.0, 0.0, -stops / 2.0)


def still(grid, balance=(0.0, 0.0, 0.0), exposure=0.0):
    """The frame as exported through 02 BALANCE and 03 EXPOSURE: offsets in DaVinci Intermediate, held to 0..1."""
    d = [(b + exposure) * C.DI_STOP for b in balance]
    return [tuple(min(max(v + dv, 0.0), 1.0) for v, dv in zip(p, d)) for p in grid]


def stats(grids, balance=(0.0, 0.0, 0.0), exposure=0.0):
    out = []
    for grid in grids:
        st = M.measure(still(grid, balance, exposure))
        st.pop("skin_at", None)
        out.append(st)
    return M.combine(out)


GRADER = engine.Grader.__new__(engine.Grader)  # its arithmetic needs no Resolve
gap = lambda v: max(v) - min(v)  # noqa: E731


def grade(clip_frames, call, grids=True, keep=None):
    """One apply's arithmetic as Grader.apply and Grader.verify do it: the first pass (with the measured grids kept as
    apply keeps them, packed, for the clips of a scene with a hero; none with grids False), the check pass on the
    clips measured again through their balance and exposure, and verify's settling. keep: which clips' grids are at
    hand (default: those apply keeps). Returns (corrections, {clip: (final balance, final exposure)})."""
    args = engine.validate_args(dict({"action": "apply", "camera": "rec709"}, **call))
    numbers = args["clips"]
    clips = [(n, None) for n in numbers]
    groups = engine.scene_groups(numbers, args)
    first = dict((n, stats(clip_frames[n])) for g in groups if g["correct"] for n in g["clips"])
    if grids:
        held = [n for g in groups if g["correct"] and g["match"] for n in g["clips"]] if keep is None else keep
        corr = GRADER.corrections(clips, first, args, grids=dict((n, [M.packed(f) for f in clip_frames[n]]) for n in held))
    else:
        corr = GRADER.corrections(clips, first, args)
    after = dict((n, stats(clip_frames[n], corr[n][0], corr[n][1])) for n in corr)
    residuals = GRADER.second_pass(clips, after, args, corr)
    final = {}
    for n in corr:
        bal, exp = list(corr[n][0]), corr[n][1]
        if n in residuals:
            rb, re_, _ = residuals[n]
            if max(abs(b) for b in rb) > 0.03 or abs(re_) > 0.03:
                bal = [max(-engine.MAX_BALANCE_STOPS, min(engine.MAX_BALANCE_STOPS, b + r)) for b, r in zip(bal, rb)]
                exp = max(-engine.MAX_EXPOSURE_STOPS, min(engine.MAX_EXPOSURE_STOPS, exp + re_))
        final[n] = (bal, exp)
    return corr, final


def left(error, got, clean):
    """What is left of a known error (stops, the widest gap between two channels) when the clip got `got` (its
    corrections entry and final) and got `clean` with no error; None when it was left as shot."""
    (c, f), (c0, f0) = got, clean
    if c[2].get("left_as_shot"):
        return None
    return gap([e + b - b0 for e, b, b0 in zip(error, f[0], f0[0])])


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


CALL = {"clips": [1, 2], "match": 1}


class WholeWitnessTest(unittest.TestCase):
    """Clip 1 is the hero, clip 2 the second framing."""

    @classmethod
    def setUpClass(cls):
        cls.hero = dict((name, frames(spec[0])) for name, spec in SCENES.items())

    def pair(self, scene, clip, call=CALL, grids=True, **kw):
        corr, final = grade({1: self.hero[scene], 2: clip}, call, grids, **kw)
        return corr, final

    def both(self, scene, clip, call=CALL, **kw):
        """(with the grids, with stats alone) for clip 2."""
        a, fa = self.pair(scene, clip, call, True, **kw)
        b, fb = self.pair(scene, clip, call, False)
        return (a.get(2), fa.get(2)), (b.get(2), fb.get(2)), (a, b)

    def clean(self, scene, call=CALL):
        return self.both(scene, frames(SCENES[scene][1], start=50), call)

    def test_with_no_error_the_answer_is_the_one_before_exactly(self):
        for scene in SCENES:
            new, old, (a, b) = self.clean(scene)
            self.assertTrue(same(a, b), scene)          # every clip's first pass, what it matched on, nothing added
            self.assertTrue(same(new[1], old[1]), scene)  # and the final balance and exposure, to the last bit
            self.assertNotIn("whole_picture", new[0][2])

    def test_a_warm_or_cool_error_is_taken_back(self):
        """White and skin see part of a camera's cast (it changes which points look neutral) and leave more than 0.3
        stop of it, or leave the clip as shot; with the whole picture less than 0.1 stop is left. Cool errors on the
        warm scene, warm errors on the cool one: the bright things the error makes look neutral."""
        for scene, errors in (("warm", (-0.6, -0.9)), ("cool", (0.6, 0.9))):
            clean_new, clean_old, _ = self.clean(scene)
            for e in errors:
                new, old, _ = self.both(scene, frames(SCENES[scene][1], warm(e), start=50))
                today = left(warm(e), old, clean_old)
                self.assertTrue(today is None or today > 0.3, (scene, e, today))     # the defect
                fixed = left(warm(e), new, clean_new)
                self.assertIsNotNone(fixed, (scene, e))
                self.assertLess(fixed, 0.1, (scene, e))                               # the fix
                on = new[0][2]
                self.assertTrue(on["colour"].startswith("the whole picture, then white"), on["colour"])
                self.assertAlmostEqual(gap(on["whole_picture"]["move_stops"]), abs(e), delta=0.05)
                self.assertLessEqual(on["whole_picture"]["bands_apart_stops"], engine.WHOLE_ALIKE_STOPS)
                self.assertEqual(new[0][1], old[0][1], (scene, e))  # the first pass's exposure: as before

    def test_a_cast_past_the_bound_in_every_band_is_corrected_not_left_as_shot(self):
        """Warm errors on the warm scene and cool on the cool one: white and skin see all of a 0.9 stop error, past
        BALANCE_TRUST_STOPS, so the clip was left as shot; the whole picture says the same, so the move is made."""
        for scene, e in (("warm", 0.9), ("cool", -0.9)):
            clean_new, _, _ = self.clean(scene)
            new, old, _ = self.both(scene, frames(SCENES[scene][1], warm(e), start=50))
            self.assertIn("left_as_shot", old[0][2])
            self.assertNotIn("left_as_shot", new[0][2])
            self.assertTrue(new[0][2]["colour"].endswith(", and the whole picture says the same"), new[0][2]["colour"])
            self.assertLess(left(warm(e), new, clean_new), 0.1, scene)
            # It is white and skin's own move, made; its exposure is what a clip in its hero's light gets.
            s = stats(frames(SCENES[scene][1], warm(e), start=50))
            exp, _ = engine.Grader.level_match(s, stats(self.hero[scene]))
            self.assertEqual(new[0][1], exp)

    def test_the_tops_moved_and_the_rest_not_is_left_as_shot_as_before(self):
        """The dust insert's shape: warm light on the bright things only, the darks and mids where the hero's are."""
        new, old, (a, b) = self.both("warm", frames(SCENES["warm"][1], start=50, tops=warm(0.9)))
        self.assertIn("left_as_shot", old[0][2])
        self.assertTrue(same(a, b))
        self.assertTrue(same(new, old))

    def test_another_light_is_as_before(self):
        """The same cool error with the clip more than a stop under the hero: another place's light also moves
        every band, so the whole picture is not believed. At the hero's level it would act."""
        moved, kept, _ = self.both("warm", frames(SCENES["warm"][1], warm(-0.6), start=50))
        self.assertIn("whole_picture", moved[0][2])
        new, old, (a, b) = self.both("warm", frames(SCENES["warm"][1], warm(-0.6), stops=-1.5, start=50))
        self.assertTrue(same(a, b))
        self.assertTrue(same(new, old))
        self.assertIn("exposure_kept", old[0][2])  # and its exposure is kept as another light, as before

    def test_bands_that_disagree_are_as_before(self):
        """The second framing's mids are another thing (brick, not foliage): the bands ask for different moves."""
        spec = parts(SAND, skin=0.05, white=0.07, lit=0.24, stone=0.17, mids=BRICK)
        new, old, (a, b) = self.both("warm", frames(spec, warm(-0.6), start=50))
        self.assertTrue(same(a, b))
        self.assertTrue(same(new, old))

    def test_trust_white_no_hero_correct_false_and_no_grids_are_as_before(self):
        clip = frames(SCENES["warm"][1], warm(-0.6), start=50)
        changed, _, _ = self.both("warm", clip)
        self.assertIn("whole_picture", changed[0][2])  # the rule acts on this clip ...
        for call in ({"clips": [1, 2], "match": 1, "trust_white": [2]},            # ... but not when it is trusted,
                     {"clips": [1, 2]},                                             # in a group with no hero,
                     {"scenes": [{"clips": [1, 2], "match": 1, "correct": False}]},  # in a scene not corrected,
                     {"scenes": [{"clips": [1], "match": 1}, {"clips": [2]}]}):    # in a scene of its own
            new, old, (a, b) = self.both("warm", clip, call)
            self.assertTrue(same(a, b), call)
            self.assertTrue(same(new, old), call)
            self.assertNotIn("whole_picture", json.dumps(a))
        # nor with no grid at hand for the clip or for its hero (an old caller, a test that passes stats only)
        for keep in ([], [2], [1]):
            new, old, (a, b) = self.both("warm", clip, keep=keep)
            self.assertTrue(same(a, b), keep)

    def test_the_hero_and_neutral_hero(self):
        """The hero itself is never moved by the rule; with neutral_hero its own correction is added on top, as
        before."""
        clip = frames(SCENES["warm"][1], warm(-0.6), start=50)
        hero = frames(SCENES["warm"][0], (0.05, 0.0, -0.05))
        a, _ = grade({1: hero, 2: clip}, CALL)
        b, _ = grade({1: hero, 2: clip}, dict(CALL, neutral_hero=True))
        old, _ = grade({1: hero, 2: clip}, dict(CALL, neutral_hero=True), grids=False)
        self.assertTrue(same(b[1], old[1]))  # the hero: as before
        hero_bal = M.cast_stops(stats(hero)["white"])
        self.assertIn("whole_picture", b[2][2])
        for got, plain, h in zip(b[2][0], a[2][0], hero_bal):
            self.assertAlmostEqual(got, plain + h, places=12)

    def test_a_clip_left_as_shot_after_the_whole_picture_says_so(self):
        """The whole move goes on and white and skin, read again, still sit past the bound: left as shot, named
        with the rest of the picture matched, nothing moved (its hero's own correction only)."""
        real = engine.read_with

        def far_white(frames_, balance):  # white and skin read again: the white 1.4 stops further (red against blue)
            st = real(frames_, balance)
            st["white"] = [w * 2.0 ** -r for w, r in zip(st["white"], (0.7, 0.0, -0.7))]
            return st
        with mock.patch.object(engine, "read_with", far_white):
            corr, final = grade({1: self.hero["warm"], 2: frames(SCENES["warm"][1], warm(-0.6), start=50)}, CALL)
        c = corr[2]
        self.assertEqual((c[0], c[1]), ([0.0, 0.0, 0.0], 0.0))
        self.assertTrue(c[2]["left_as_shot"]["whole_picture_matched"])
        self.assertEqual(c[2]["left_as_shot"]["from"], "clip 1's")
        self.assertGreater(c[2]["left_as_shot"]["gap_stops"], engine.BALANCE_TRUST_STOPS)
        self.assertIn("with the rest of the picture matched", c[2]["colour"])
        self.assertIn("whole_picture", c[2])
        self.assertEqual(final[2], ([0.0, 0.0, 0.0], 0.0))  # the check pass leaves it alone

    def test_the_white_is_read_again_with_the_balance_on(self):
        """read_with is the BALANCE node's offset in DaVinci Intermediate, C.DI_STOP a stop, on the clip's own grids."""
        grid = frame(SCENES["warm"][1])
        bal = (0.25, -0.05, -0.2)
        a = engine.read_with([M.packed(grid)], bal)
        b = M.combine([dict((k, v) for k, v in M.measure(still(grid, bal)).items() if k != "skin_at")])
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))


class PackedGridTest(unittest.TestCase):
    def test_a_still_is_kept_exactly(self):
        tmp = tempfile.mkdtemp()
        try:
            for bits in (16, 8):
                path = tmp + "/s%d.tif" % bits
                pixels = [((i * 37) % 256 / 255.0, (i * 91) % 256 / 255.0, (i * 13) % 997 / 996.0) for i in range(W * H)]
                G.write_tiff(path, W, H, pixels, bits=bits)
                grid = M.read_tiff_grid(path)
                kept = M.packed(grid)
                self.assertEqual(M.unpacked(kept), grid, bits)
                self.assertEqual((len(kept), kept.itemsize), (3 * W * H, 2))  # two bytes a value
        finally:
            shutil.rmtree(tmp)

    def test_a_grid_that_is_not_packed_is_given_back_as_it_is(self):
        grid = [(0.1, 0.2, 0.3)]
        self.assertIs(M.unpacked(grid), grid)


# ------------------------------------------------------------------ one apply in the stand-in Resolve

class SceneItem(G.FakeItem):
    """A clip of the stand-in Resolve whose picture is one of the frames above, through its BALANCE and EXPOSURE."""

    def __init__(self, name, start, end, spec, error=(0.0, 0.0, 0.0), shift=0):
        G.FakeItem.__init__(self, name, start, end, (1.0, 1.0, 1.0), 0.0)
        self.picture = frame(spec, error, shift=shift)

    def frame(self):
        add = [0.0, 0.0, 0.0]
        for node in self.nodes:
            if node["on"]:
                for k, pid in enumerate(drx.OFFSET):
                    add[k] += node["params"].get(pid, 0.0) * drx.OFFSET_CODE
        graded = [[v + a for v, a in zip(p, add)] for p in self.picture]
        if self.all_on():
            return W, H, [C.dwg_to_display(p) for p in graded]
        return W, H, graded


class WitnessGradeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-witness-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def grade(self, error, plain=False):
        items = [SceneItem("HERO.mov", 0, 48, SCENES["warm"][0]),
                 SceneItem("SECOND.mov", 48, 96, SCENES["warm"][1], warm(error), shift=50)]
        lines = []
        grader = engine.Grader(G.FakeOps(self.root, items), log=lines.append)
        args = engine.validate_args({"camera": "rec709", "match": 1, "frames": 1})
        if plain:  # the code before: no grid kept
            real = engine.Grader.still_stats
            with mock.patch.object(engine.Grader, "still_stats",
                                   lambda self, project, tl, facts, offsets, folder, keep=None:
                                   real(self, project, tl, facts, offsets, folder)):
                result = grader.run(args)
        else:
            result = grader.run(args)
        return result, grader, lines

    def test_a_cool_error_through_the_stand_in_resolve(self):
        """Through real stills (16-bit, every export through the BALANCE node) and the real check pass: the error is
        taken back, where white and skin alone leave most of it."""
        clean, _, _ = self.grade(0.0)
        clean_plain, _, _ = self.grade(0.0, plain=True)
        self.assertEqual(json.dumps(clean["clips"], sort_keys=True, default=str),
                         json.dumps(clean_plain["clips"], sort_keys=True, default=str))
        got, _, _ = self.grade(-0.6)
        today, _, _ = self.grade(-0.6, plain=True)
        rest = lambda r, c: gap([e + b - b0 for e, b, b0 in zip(warm(-0.6), r["clips"][1]["balance_stops"],  # noqa: E731
                                                                   c["clips"][1]["balance_stops"])])
        self.assertGreater(rest(today, clean), 0.3)
        self.assertLess(rest(got, clean), 0.1)
        row = got["clips"][1]
        self.assertTrue(row["matched_on"]["colour"].startswith("the whole picture, then white"))
        self.assertEqual(sorted(row["matched_on"]["whole_picture"]), ["bands_apart_stops", "move_stops"])

    def far_timeline(self):
        """test_grading's timeline and its far clip (clip 4: every pixel 1.1 stops red against blue, 1.2 stops under,
        0.96 stop under clip 3 by its white: in the same light)."""
        items = [G.FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                 G.FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                 G.FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0),
                 G.FakeItem("D_SLOG3.mov", 144, 192, *G.GraderTest.FAR)]
        return G.FakeOps(self.root, items)

    def test_test_gradings_far_clip_matched_in_its_heros_light_is_corrected(self):
        """Its cast is in every band, so it is a camera's and the move is made (before: left as shot)."""
        result = engine.Grader(self.far_timeline()).run(engine.validate_args({"match": 3}))
        far = {c["clip"]: c for c in result["clips"]}[4]
        self.assertNotIn("left_as_shot", far)
        self.assertNotIn("left_as_shot", result)
        self.assertEqual(far["matched_on"]["colour"], "white and skin, and the whole picture says the same")
        logs = [-math.log2(g) for g in G.GraderTest.FAR[0]]
        for got, want in zip(far["balance_stops"], [v - sum(logs) / 3 for v in logs]):
            self.assertAlmostEqual(got, want, delta=0.03)

    def test_a_clip_matched_to_a_far_hero_in_its_light_takes_the_heros_cast(self):
        """neutral_hero with a hero too far from neutral to trust: the hero is kept as before, and a clip in its light
        whose whole picture differs from it by one gain is matched to it (before: left as shot)."""
        result = engine.Grader(self.far_timeline()).run(engine.validate_args({"clips": [3, 4], "match": 4,
                                                                              "neutral_hero": True}))
        rows = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(rows[4]["balance_stops"], [0.0, 0.0, 0.0])
        self.assertEqual(rows[4]["left_as_shot"]["from"], "neutral")
        self.assertNotIn("left_as_shot", rows[3])
        logs = [math.log2(g) for g in G.GraderTest.FAR[0]]
        for got, want in zip(rows[3]["balance_stops"], [v - sum(logs) / 3 for v in logs]):
            self.assertAlmostEqual(got, want, delta=0.03)

    def test_left_as_shot_after_the_whole_picture_is_said_so(self):
        real = engine.read_with

        def far_white(frames_, balance):  # as in WholeWitnessTest: white and skin still far with the whole move on
            st = real(frames_, balance)
            st["white"] = [w * 2.0 ** -r for w, r in zip(st["white"], (0.7, 0.0, -0.7))]
            return st
        with mock.patch.object(engine, "read_with", far_white):
            result, _, _ = self.grade(-0.6)
        row = result["clips"][1]
        self.assertEqual((row["balance_stops"], row["exposure_stops"]), ([0.0, 0.0, 0.0], 0.0))
        self.assertTrue(row["left_as_shot"]["whole_picture_matched"])
        self.assertEqual(result["left_as_shot"]["clips"], [2])
        say = result["left_as_shot"]["say"]
        self.assertIn("Clip 2 was left as shot: clip 2's white is %.2f stops from clip 1's with the rest of the "
                      "picture matched." % row["left_as_shot"]["gap_stops"], say)
        self.assertIn("trust_white: [2]", say)
        self.assertNotIn("\u2014", say)  # an em dash

    def test_no_grid_reaches_an_answer_or_a_log_line(self):
        result, grader, lines = self.grade(-0.6)

        def walk(value, path="answer"):
            if isinstance(value, dict):
                for k, v in value.items():
                    self.assertNotIn("grid", str(k).lower(), path)
                    walk(v, "%s.%s" % (path, k))
            elif isinstance(value, (list, tuple)):
                self.assertLess(len(value), 100, path)  # a grid has W x H points
                for i, v in enumerate(value):
                    walk(v, "%s[%d]" % (path, i))
            else:
                self.assertNotIsInstance(value, (bytes, bytearray, memoryview), path)
        walk(result)
        self.assertLess(len(json.dumps(result, default=str)), engine.RESULT_ROOM // 20)
        self.assertTrue(all(len(str(line)) < 2000 for line in lines))
        for name, value in vars(grader).items():  # nothing of the frames is kept on the grader after the apply
            if name == "maker_cst_in":  # 0.3.7's CST IN files of cameras that come in through their maker's LUT
                walk(value, name)
                continue
            self.assertNotIsInstance(value, (list, dict, tuple), name)


if __name__ == "__main__":
    unittest.main()
