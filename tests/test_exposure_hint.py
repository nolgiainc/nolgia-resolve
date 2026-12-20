# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A clip dark or bright on its own (NOL-2894): named with its stops in the grade's answer, the Grade window's status
line and inspect; nothing is moved for it. Run against the grading tests' stand-in Resolve."""

import json
import math
import os
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401
from test_grading import FakeItem, FakeOps, as_if_on, scene

from nolgia_resolve.grading import engine, measure
from nolgia_resolve.grading import exposurehint as EH

# The stand-in scene's key as shot (scene light), at no gain: a clip made N stops from middle gray is this scene moved
# by the stops that take this key to 0.18 * 2 ** N.
SCENE_KEY = measure.measure(scene())["key"]


def at(name, start, stops, gains=(1.0, 1.0, 1.0)):
    """A clip whose key, as shot, sits `stops` from middle gray (negative: dark)."""
    return FakeItem(name, start, start + 48, gains, stops + math.log2(EH.MIDDLE_GRAY / SCENE_KEY))


class WordsTest(unittest.TestCase):
    def test_about(self):
        self.assertEqual(EH.about(-2.0), "about 2 stops dark")
        self.assertEqual(EH.about(-2.04), "about 2 stops dark")
        self.assertEqual(EH.about(1.64), "about 1.6 stops bright")
        self.assertEqual(EH.about(-1.83), "about 1.8 stops dark")
        self.assertEqual(EH.about(-3.0), "about 3 stops dark")

    def test_the_line_and_the_threshold(self):
        key = EH.MIDDLE_GRAY * 2 ** -2.0
        h = EH.hint(4, "Alley.mov", key)
        self.assertEqual(h["about"], "about 2 stops dark")
        self.assertAlmostEqual(h["stops"], -2.0, places=2)
        self.assertEqual(h["grade_with"], {"clips": [4], "exposure": "keep", "exposure_trim": 1.8})
        self.assertEqual(h["say"], "Clip 4 (Alley.mov) is about 2 stops dark against middle gray. To bring it to "
                                   "middle gray: clips [4], exposure \"keep\", exposure_trim 1.8.")
        self.assertIsNone(EH.hint(1, "a", EH.MIDDLE_GRAY * 2 ** -1.49))
        self.assertIsNotNone(EH.hint(1, "a", EH.MIDDLE_GRAY * 2 ** -1.5))
        self.assertIsNotNone(EH.hint(1, "a", EH.MIDDLE_GRAY * 2 ** 1.5))
        # The level is the key moved by what 03 EXPOSURE carries: the correction's stops and the trim.
        self.assertIsNone(EH.hint(1, "a", key, exposure_stops=1.0, trim=0.6))
        # Through DaVinci Intermediate: 0.4 stop of Offset on a key two stops under leaves it about 1.5 under.
        self.assertEqual(EH.hint(1, "a", key, exposure_stops=0.4)["about"], "about 1.5 stops dark")

    def test_a_raise_past_the_trims_range(self):
        h = EH.hint(2, "Night.mov", EH.MIDDLE_GRAY * 2 ** -4.2)
        self.assertEqual(h["grade_with"]["exposure_trim"], 3.0)
        self.assertIn("That is the most a trim takes; set the rest by hand on its 03 EXPOSURE node.", h["say"])
        self.assertTrue(h["trim_cut"])
        self.assertNotIn("trim_cut", EH.hint(2, "Dark.mov", EH.MIDDLE_GRAY * 2 ** -2.5))
        self.assertEqual(EH.hint(2, "Sun.mov", EH.MIDDLE_GRAY * 2 ** 3.4)["grade_with"]["exposure_trim"], -3.0)

    def test_no_dashes_in_the_words(self):
        h = EH.hint(1, "a", EH.MIDDLE_GRAY * 2 ** -2)
        out = EH.summary({1: h, 2: None}, hero=2, reference=True)
        for text in (h["say"], out["say"]):
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)
            self.assertNotIn(" - ", text)

    def test_a_dark_key_takes_less_than_its_stops(self):
        # 03 EXPOSURE is an Offset in DaVinci Intermediate (log2 of scene light plus 0.0075): on a key two stops
        # under, a trim of 2 lands about 0.17 stop over; the hint's 1.8 lands within 0.05.
        key = EH.MIDDLE_GRAY * 2 ** -2.0
        self.assertAlmostEqual(EH.as_shot(EH.moved(key, 2.0)), 0.17, delta=0.01)
        self.assertAlmostEqual(EH.as_shot(EH.moved(key, EH.trim_for(key)[0])), 0.0, delta=0.05)
        self.assertAlmostEqual(EH.moved(key, 0.0), key, places=9)


class GradeTest(unittest.TestCase):
    def setUp(self):
        as_if_on(self, "win32")
        self.root = tempfile.mkdtemp(prefix="nolgia-hint-")
        patch = mock.patch.dict(os.environ, {"NOLGIA_CONFIG_DIR": os.path.join(self.root, "config")})
        patch.start()
        self.addCleanup(patch.stop)
        self.items = [at("A_SLOG3.mov", 0, -2.0), at("B_SLOG3.mov", 48, -1.4), at("C_SLOG3.mov", 96, 1.6),
                      at("D_SLOG3.mov", 144, 0.0)]
        self.ops = FakeOps(self.root, self.items)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def grade(self, **args):
        return engine.Grader(self.ops).run(engine.validate_args(args))

    def test_the_made_clips_measure_as_made(self):
        for item, want in zip(self.items, (-2.0, -1.4, 1.6, 0.0)):
            self.assertAlmostEqual(EH.as_shot(measure.measure(scene(item.gains, item.stops))["key"]), want, delta=0.01)

    def test_a_lone_clip_two_stops_dark_is_named_and_not_moved(self):
        out = self.grade(clips=[1])
        clip = out["clips"][0]
        self.assertEqual(clip["exposure_stops"], 0.0)  # a lone clip: the correction has nothing to even it against
        hint = clip["exposure_hint"]
        self.assertAlmostEqual(hint["stops"], -2.0, delta=0.02)
        self.assertEqual(hint["about"], "about 2 stops dark")
        self.assertEqual(hint["grade_with"], {"clips": [1], "exposure": "keep", "exposure_trim": 1.8})
        self.assertEqual(out["exposure_hint"]["clips"], [1])
        lines = out["exposure_hint"]["say"].split("\n")
        self.assertEqual(lines[0], "Clip 1 (A_SLOG3.mov) is about 2 stops dark against middle gray. To bring it to "
                                   "middle gray: clips [1], exposure \"keep\", exposure_trim 1.8.")
        self.assertTrue(lines[1].startswith("Nothing was moved for it."))
        self.assertEqual(len(lines), 2)

    def test_one_and_a_half_stops_is_the_line(self):
        out = self.grade(clips=[2])
        self.assertNotIn("exposure_hint", out["clips"][0])
        self.assertNotIn("exposure_hint", out)
        out = self.grade(clips=[3])
        self.assertEqual(out["clips"][0]["exposure_hint"]["about"], "about 1.6 stops bright")
        self.assertEqual(out["clips"][0]["exposure_hint"]["grade_with"]["exposure_trim"], -1.6)

    def use(self, *stops):
        self.items[:] = [at("%s_SLOG3.mov" % "ABCDEFG"[i], 48 * i, s) for i, s in enumerate(stops)]
        self.ops = FakeOps(self.root, self.items)

    def test_mixed_clips_each_read_with_what_its_exposure_carries(self):
        # Evened, a clip within a stop of the clips' median moves halfway to it; one further off is taken as shot in
        # another light and keeps its exposure (NOL-2942, the one rule for a clip's level): A, 3 stops dark, and C,
        # 2.6 bright, are kept, so each is named as shot, in the one sentence that says both.
        self.use(-3.0, -1.4, 2.6, 0.0)
        out = self.grade(clips="all")
        self.assertEqual(out["exposure_hint"]["clips"], [1, 3])
        self.assertEqual([c["exposure_hint"]["about"] for c in out["clips"] if "exposure_hint" in c],
                         ["about 3 stops dark", "about 2.6 stops bright"])
        self.assertEqual([c["exposure_hint"].get("kept") for c in out["clips"] if "exposure_hint" in c],
                         ["another light", "another light"])
        for clip, made in zip(out["clips"], (-3.0, -1.4, 2.6, 0.0)):
            key = EH.MIDDLE_GRAY * 2 ** made
            level = EH.as_shot(EH.moved(key, clip["exposure_stops"]))
            if abs(level) >= EH.HINT_STOPS:
                self.assertAlmostEqual(clip["exposure_hint"]["stops"], level, delta=0.03, msg=clip["clip"])
                # Graded on its own with exposure "keep", the trim counts from the clip as shot and lands it at
                # middle gray (to the trim's one decimal).
                trim = clip["exposure_hint"]["grade_with"]["exposure_trim"]
                self.assertAlmostEqual(EH.as_shot(EH.moved(key, trim)), 0.0, delta=0.06, msg=clip["clip"])
            else:
                self.assertNotIn("exposure_hint", clip, clip["clip"])
        lines = out["exposure_hint"]["say"].split("\n")
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("Clip 1 (A_SLOG3.mov) kept its exposure: its level sits 3.00 stops "
                                            "under the clips' median, so it is taken as shot in another light, and it "
                                            "is about 3 stops dark against middle gray;"), lines[0])
        self.assertTrue(lines[2].startswith("Nothing was moved for them."))
        # Not evened (exposure "keep"), each is named as shot.
        out = self.grade(clips="all", exposure="keep")
        self.assertEqual(out["exposure_hint"]["clips"], [1, 3])
        self.assertEqual(out["clips"][1]["exposure_stops"], 0.0)
        self.use(-2.0, -1.4, 1.6, 0.0)
        out = self.grade(clips="all")  # A and C more than a stop from the median: kept, and named as shot
        self.assertEqual(out["exposure_hint"]["clips"], [1, 3])
        out = self.grade(clips="all", exposure="keep")
        self.assertEqual(out["exposure_hint"]["clips"], [1, 3])

    def test_the_grade_with_its_hint_is_the_grade_without_one(self):
        """The hint only reads: every node of every clip is the same as when no clip is named."""
        self.grade(clips="all", look="kodak-2383-print-warm")
        named = [[dict(n, params=dict(n["params"])) for n in item.nodes] for item in self.items]
        with mock.patch.object(EH, "HINT_STOPS", 99.0):
            out = self.grade(clips="all", look="kodak-2383-print-warm")
        self.assertNotIn("exposure_hint", out)
        self.assertEqual([item.nodes for item in self.items], named)

    def test_the_raise_it_names_brings_the_clip_to_middle_gray(self):
        first = self.grade(clips=[1])
        again = self.grade(**first["clips"][0]["exposure_hint"]["grade_with"])
        self.assertNotIn("exposure_hint", again)
        self.assertAlmostEqual(again["clips"][0]["exposure_stops"], 0.0)
        self.assertEqual(again["steps"]["exposure_trim_stops"], 1.8)
        self.assertEqual(self.items[0].current, "NOLGIA grade 2")

    def test_a_trim_the_person_gave_counts(self):
        out = self.grade(clips=[1], exposure_trim=1.0)
        self.assertNotIn("exposure_hint", out)  # 2 stops dark, raised 1: within the line
        out = self.grade(clips=[1], exposure_trim=-0.5)
        self.assertEqual(out["clips"][0]["exposure_hint"]["about"], "about 2.6 stops dark")
        self.assertEqual(out["clips"][0]["exposure_hint"]["grade_with"]["exposure_trim"], 1.8)

    def test_a_hero_and_a_reference_add_their_words(self):
        # Taken to the dark hero's level: B (0.6 stop over it); C (3.6 stops over) and D (2 over) are in another
        # light and keep their exposure (NOL-2942), so C is named as shot, 1.6 bright, and D, at middle gray, is not.
        out = self.grade(clips="all", match=1)
        self.assertEqual(out["exposure_hint"]["clips"], [1, 2, 3])
        self.assertEqual([c.get("exposure_kept", {}).get("why") for c in out["clips"]],
                         [None, None, "another light", "another light"])
        self.assertIn("not to clip 1's", out["exposure_hint"]["say"])
        self.assertNotIn("REF TONE", out["exposure_hint"]["say"])

    def test_nothing_is_named_when_nothing_was_measured(self):
        self.assertNotIn("exposure_hint", self.grade(clips=[1], correct=False))
        self.ops.science = "davinciYRGBColorManagedv2"
        self.assertNotIn("exposure_hint", self.grade(clips=[1]))

    def test_inspect_says_it_from_the_grade_and_changes_nothing(self):
        self.use(-3.0, -1.4, 2.6, 0.0)
        self.grade(clips="all")
        before = [list(item.events) for item in self.items]
        out = self.grade(action="inspect")
        self.assertEqual([item.events for item in self.items], before)  # no node switched, applied or exported
        clips = {c["clip"]: c for c in out["clips"]}
        self.assertEqual(out["exposure_hint"]["clips"], [1, 3])
        self.assertEqual(clips[1]["exposure_hint"]["about"], "about 3 stops dark")  # kept as shot (another light)
        self.assertIn("NOLGIA's grade that made this color version", clips[1]["exposure_hint"]["from"])
        self.assertNotIn("exposure_hint", clips[2])
        # The person's own version: the level kept is the NOLGIA version's, so nothing is said.
        self.items[0].current = "Version 1"
        out = self.grade(action="inspect", clips=[1])
        self.assertNotIn("exposure_hint", out)

    def test_inspect_of_a_clip_no_grade_kept_says_nothing(self):
        out = self.grade(action="inspect")
        self.assertNotIn("exposure_hint", out)
        self.assertFalse(any("exposure_hint" in c for c in out["clips"]))


class KeptTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-hint-kept-")
        patch = mock.patch.dict(os.environ, {"NOLGIA_CONFIG_DIR": self.dir})
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_kept_by_clip_and_version(self):
        self.assertTrue(EH.keep([("id1", "NOLGIA grade", {"key": 0.045, "exposure_stops": 0.0, "trim": 0.0}),
                                 ("id2", "", {"key": 0.1}), (None, "NOLGIA grade", {"key": 0.1})]))
        self.assertEqual(EH.kept("id1", "NOLGIA grade")["key"], 0.045)
        self.assertIsNone(EH.kept("id1", "NOLGIA grade 2"))
        self.assertIsNone(EH.kept("id2", ""))
        with open(os.path.join(self.dir, EH.LEVELS_FILE)) as handle:
            self.assertEqual(list(json.load(handle)["clips"]), ["id1|NOLGIA grade"])

    def test_the_newest_are_kept(self):
        with mock.patch.object(EH, "KEEP_LEVELS", 3):
            for i in range(5):
                with mock.patch.object(EH.time, "gmtime", return_value=(2026, 12, 18, 10, 0, i, 0, 0, 0)):
                    EH.keep([("id%d" % i, "NOLGIA grade", {"key": 0.1})])
        self.assertEqual([EH.kept("id%d" % i, "NOLGIA grade") is not None for i in range(5)],
                         [False, False, True, True, True])

    def test_a_file_that_cannot_be_read_or_written_never_fails(self):
        with open(os.path.join(self.dir, EH.LEVELS_FILE), "w") as handle:
            handle.write("not json")
        self.assertIsNone(EH.kept("id1", "NOLGIA grade"))
        self.assertTrue(EH.keep([("id1", "NOLGIA grade", {"key": 0.1})]))
        with mock.patch.object(EH, "levels_path", return_value=os.path.join(self.dir, "missing", "\0", "x.json")):
            self.assertFalse(EH.keep([("id1", "NOLGIA grade", {"key": 0.1})]))


class StatusLineTest(unittest.TestCase):
    def clip(self, n, name, stops):
        return {"clip": n, "name": name, "exposure_stops": 0.0,
                "exposure_hint": EH.hint(n, name, EH.MIDDLE_GRAY * 2 ** stops)}

    def test_one_clip(self):
        from nolgia_resolve.gradewin import summary
        result = {"clips": [self.clip(1, "Alley.mov", -2.0)], "exposure_hint": {"clips": [1]}}
        text = summary(result, "apply", 4.0)
        self.assertIn("Clip 1 (Alley.mov) is about 2 stops dark against middle gray; nothing was moved for it. If that "
                      "is not meant, raise it on its 03 EXPOSURE node, or ask NOLGIA in the chat for an exposure "
                      "trim of +1.8 on it.", text)
        result = {"clips": [self.clip(2, "Beach.mov", 1.7)], "exposure_hint": {"clips": [2]}}
        self.assertIn("lower it on its 03 EXPOSURE node, or ask NOLGIA in the chat for an exposure trim of -1.7 on "
                      "it.", summary(result, "apply", 4.0))

    def test_past_the_trims_range(self):
        from nolgia_resolve.gradewin import summary
        result = {"clips": [self.clip(1, "Night.mov", -4.2)], "exposure_hint": {"clips": [1]}}
        self.assertIn("an exposure trim of +3.0 on it. That is the most a trim takes; set the rest on the node.",
                      summary(result, "apply", 4.0))

    def test_several_clips(self):
        from nolgia_resolve.gradewin import summary
        clips = [self.clip(n, "C%d.mov" % n, s) for n, s in ((1, -2.0), (2, 1.6), (3, -1.8), (4, -2.2))]
        clips.append({"clip": 5, "name": "C5.mov", "exposure_stops": 0.0})
        text = summary({"clips": clips, "exposure_hint": {"clips": [1, 2, 3, 4]}}, "apply", 9.0)
        self.assertIn("Against middle gray: clip 1 (C1.mov) about 2 stops dark; clip 2 (C2.mov) about 1.6 stops bright; "
                      "clip 3 (C3.mov) about 1.8 stops dark and 1 more. Nothing was moved for them.", text)

    def test_no_hint_no_words(self):
        from nolgia_resolve.gradewin import summary
        text = summary({"clips": [{"clip": 1, "name": "a", "exposure_stops": 0.0}]}, "apply", 1.0)
        self.assertNotIn("middle gray", text)


if __name__ == "__main__":
    unittest.main()
