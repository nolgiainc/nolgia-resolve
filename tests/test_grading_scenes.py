# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Scenes in one grade call (`scenes`), the exposure trust gap (EXPOSURE_TRUST_STOPS) and the witnesses of a level
(level_match), run on measurements made up here and against the stand-in Resolve of test_grading. A call with no
scenes corrects exactly as before, except where the trust gap or the witnesses keep an exposure: that is pinned against
a frozen copy of the correction before this change (Before, below)."""

import json
import math
import random
import shutil
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import test_grading as G
from test_grading_per_clip import stops

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import engine
from nolgia_resolve.grading import measure as M

BALANCE_TRUST_STOPS = engine.BALANCE_TRUST_STOPS
MAX_BALANCE_STOPS = engine.MAX_BALANCE_STOPS
MAX_EXPOSURE_STOPS = engine.MAX_EXPOSURE_STOPS


def st(level, cast=(0.0, 0.0, 0.0), sat=0.05, key=None, skin=None, skin_cast=(0.0, 0.0, 0.0), ok=True):
    """A clip's measurement as measure.combine gives it: its white `level` stops (log2 of white_y), the cast that
    cast_stops reads back from the white (zero mean), the white's saturation, the key in stops (1.5 under the white
    unless given) and skin in stops (none unless given)."""
    if not ok:
        return {"ok": False, "why": "the frame is almost all black or clipped"}

    def rgb(lvl, c):
        mean = sum(c) / 3.0
        return [2.0 ** (lvl - (x - mean)) for x in c]
    out = {"ok": True, "white": rgb(level, cast), "white_y": 2.0 ** level, "white_saturation": sat,
           "key": 2.0 ** (level - 1.5 if key is None else key), "clipped": 0.0, "frames": 3}
    if skin is not None:
        out["skin"] = rgb(skin, skin_cast)
        out["skin_y"] = 2.0 ** skin
    return out


def clips_of(numbers):
    return [(n, None) for n in numbers]


GRADER = engine.Grader.__new__(engine.Grader)  # its arithmetic needs no Resolve


def corrections(stats, call, numbers=None):
    args = engine.validate_args(dict({"action": "apply", "camera": "rec709"}, **call))
    numbers = numbers or (args["clips"] if isinstance(args["clips"], list) else sorted(stats))
    return GRADER.corrections(clips_of(numbers), stats, args), args


def refusal(test, args):
    with test.assertRaises(CommandError) as caught:
        engine.validate_args(args)
    return str(caught.exception)


# ------------------------------------------------------------------ the call

class ScenesArgsTest(unittest.TestCase):
    def test_scenes_are_read(self):
        args = engine.validate_args({"scenes": [{"clips": [9, 3, 4], "match": 4}, {"clips": [1, 2], "match": 1},
                                                {"clips": [13], "correct": False}, {"clips": [5, 6], "correct": True}]})
        self.assertEqual(args["clips"], [1, 2, 3, 4, 5, 6, 9, 13])  # no clips: the scenes' clips
        self.assertIsNone(args["match"])
        self.assertEqual(args["scenes"], [{"scene": 1, "clips": [3, 4, 9], "match": 4, "correct": None},
                                          {"scene": 2, "clips": [1, 2], "match": 1, "correct": None},
                                          {"scene": 3, "clips": [13], "match": None, "correct": False},
                                          {"scene": 4, "clips": [5, 6], "match": None, "correct": True}])
        # The call's clips in no scene are one more scene, with no hero.
        args = engine.validate_args({"clips": [1, 2, 3, 7, 8], "scenes": [{"clips": [1, 2], "match": 2}]})
        self.assertEqual(engine.scene_groups(args["clips"], args), [
            {"scene": 1, "clips": [1, 2], "match": 2, "correct": True, "rest": False},
            {"scene": 2, "clips": [3, 7, 8], "match": None, "correct": True, "rest": True}])
        # None given: no scenes, and one group of every clip with the call's hero, as before.
        for none in (None, [], "", ()):
            args = engine.validate_args({"scenes": none, "match": 3})
            self.assertNotIn("scenes", args)
            self.assertEqual(args["clips"], "all")
            self.assertEqual(engine.scene_groups([1, 2, 3], args),
                             [{"scene": None, "clips": [1, 2, 3], "match": 3, "correct": True, "rest": False}])
        self.assertEqual(engine.validate_args({"clips": "all", "scenes": [{"clips": [2]}]})["clips"], "all")

    def test_every_refusal(self):
        self.assertEqual(refusal(self, {"scenes": [{"clips": [1, 2, 4]}, {"clips": [3, 4], "match": 3}]}),
                         "Clip 4 is in scene 1 and in scene 2: a clip is in one scene only, the one whose light it "
                         "was shot in.")
        self.assertEqual(refusal(self, {"scenes": [{"clips": [3, 4, 9], "match": 7}]}),
                         "Scene 1's `match` is clip 7, which is not one of its clips (3, 4, 9): a scene's hero is one "
                         "of its own clips.")
        self.assertEqual(refusal(self, {"match": 4, "scenes": [{"clips": [3, 4, 9], "match": 4}]}),
                         "`scenes` and the call's own `match` do not go together: give each scene its own hero, as "
                         "`match` inside the scene ({\"clips\": [3, 4, 9], \"match\": 4}).")
        for empty in ({"clips": []}, {}, {"match": 2}):
            self.assertEqual(refusal(self, {"scenes": [{"clips": [1]}, empty]}),
                             "Scene 2 is empty: give it its clips, as {\"clips\": [4, 5]}, or leave the scene out.")
        many = [{"clips": [n]} for n in range(1, engine.MAX_SCENES + 2)]
        self.assertEqual(refusal(self, {"scenes": many}),
                         "`scenes` holds at most 100 scenes; it has 101. Grade the others in another call.")
        self.assertEqual(len(engine.validate_args({"scenes": many[:100]})["scenes"]), 100)
        self.assertEqual(refusal(self, {"clips": [1, 2, 3], "scenes": [{"clips": [1, 2]}, {"clips": [3, 12, 13]}]}),
                         "Clips 12 and 13 are in `scenes`, but this call does not grade them: it grades clips 1, 2 and "
                         "3. Every scene's clips must be among the call's clips; leave `clips` out and the call grades "
                         "the scenes' clips.")
        self.assertEqual(refusal(self, {"clips": [1, 2], "scenes": [{"clips": [5]}]}),
                         "Clip 5 is in `scenes`, but this call does not grade it: it grades clips 1 and 2. Every "
                         "scene's clips must be among the call's clips; leave `clips` out and the call grades the "
                         "scenes' clips.")
        shape = engine.SCENE_SHAPE
        for bad in ({"clips": [1]}, 3, "1, 2"):
            self.assertEqual(refusal(self, {"scenes": bad}), shape, bad)
        self.assertEqual(refusal(self, {"scenes": [[1, 2]]}), "Scene 1 is not an object. " + shape)
        self.assertEqual(refusal(self, {"scenes": [{"clips": [1], "look": "kodak-2383-print", "exposure": "keep"}]}),
                         "Scene 1 has `exposure` and `look`: a scene takes only clips, match and correct. Every other "
                         "setting stays one per call, or is a shot's own in `per_clip`.")
        for bad in ([0], [1, True], ["2"], 4, [1.5]):
            self.assertEqual(refusal(self, {"scenes": [{"clips": bad}]}),
                             "Scene 1's `clips` is a list of clip numbers (1 is the first clip on the timeline, as the "
                             "Color page numbers them).", bad)
        self.assertEqual(refusal(self, {"scenes": [{"clips": [1, 2, 1]}]}), "Scene 1 gives clip 1 twice.")
        for bad in ("2", True, -1, 1.0):  # 0, as for the call's own match, is none
            self.assertEqual(refusal(self, {"scenes": [{"clips": [1, 2], "match": bad}]}),
                             "Scene 1's `match` is the number of its hero clip, one of its own clips.", bad)
        self.assertEqual(refusal(self, {"scenes": [{"clips": [1], "correct": "no"}]}),
                         "Scene 1's `correct` is true or false (false leaves its balance and exposure as shot).")
        for action in ("look", "inspect", "looks"):
            self.assertEqual(refusal(self, {"action": action, "look": "kodak-2383-print", "scenes": [{"clips": [1]}]}),
                             "`scenes` goes with action \"apply\": it groups the clips the correction balances and "
                             "matches.")
        # per_clip is checked against the call's clips, which with no `clips` are the scenes'.
        self.assertIn("this call does not grade it", refusal(self, {"scenes": [{"clips": [1, 2]}],
                                                                     "per_clip": {"5": {"exposure_trim": 0.2}}}))
        self.assertEqual(list(engine.validate_args({"scenes": [{"clips": [1, 2]}],
                                                    "per_clip": {"2": {"exposure_trim": 0.2}}})["per_clip"]), [2])

    def test_the_approval_says_every_scene(self):
        """COMMANDS.md's example: a timeline with three scenes, one approval for all of them."""
        call = {"action": "apply", "camera": "rec709", "lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
                "scenes": [{"clips": [1, 2], "match": 1}, {"clips": [3, 4, 5, 6], "match": 5},
                           {"clips": [7], "correct": False}]}
        title, lines = engine.describe(engine.validate_args(call))
        self.assertEqual(title, "NOLGIA Agent wants to grade clips in DaVinci Resolve")
        at = lines.index("Correction: white balance and exposure measured from each clip, scene by scene, each scene "
                         "on its own (3 scenes):")
        self.assertEqual(lines[at + 1:at + 4], [
            "Scene 1, clips 1 and 2: matched to clip 1, its hero.",
            "Scene 2, clips 3, 4, 5 and 6: matched to clip 5, its hero.",
            "Scene 3, clip 7: balance and exposure left as shot, as asked; the look and the other steps still apply."])
        self.assertIn("A clip whose level sits more than a stop from its hero's (with no hero, from the median of its "
                      "scene's clips) is taken as shot in another light: its exposure is kept and named.", lines)
        self.assertEqual(lines[0], "Clips: clips 1, 2, 3, 4, 5, 6, 7.")
        # The clips in no scene, a scene of no hero, and "selected" with scenes.
        lines = engine.describe(engine.validate_args({"clips": [1, 2, 3, 4], "scenes": [{"clips": [1, 2]}]}))[1]
        self.assertIn("Scene 1, clips 1 and 2: each clip's white to neutral and its level evened among the scene's "
                      "clips.", lines)
        self.assertIn("Scene 2, clips 3 and 4 (the call's clips in no scene): each clip's white to neutral and its "
                      "level evened among the scene's clips.", lines)
        lines = engine.describe(engine.validate_args({"clips": "selected", "exposure": "keep",
                                                      "scenes": [{"clips": [4], "match": 4}]}))[1]
        self.assertIn("Scene 1, clip 4: its own hero, nothing else to match to it.", lines)
        self.assertIn("Any other clip the call grades is one more scene, with no hero: each white to neutral.", lines)
        self.assertFalse(any("another light" in l for l in lines))  # exposure "keep" moves no level
        # exposure "match" says it moves every level however far.
        lines = engine.describe(engine.validate_args({"match": 3, "exposure": "match"}))[1]
        self.assertIn("Exposure \"match\", as asked: a clip's level is moved to its hero's however far apart the two "
                      "are, up to 2 stops; only a clip whose readings of its level disagree is kept and named.", lines)


# ------------------------------------------------------------------ the correction, on measurements made up here

# Two places, each in its own light: a dark forest (clips 1, 2, 3) and a sunlit field (4, 5, 6).
PLACES = {1: st(-3.0, (0.04, 0.0, -0.05), skin=-3.4), 2: st(-2.8, (-0.02, 0.01, 0.03), skin=-3.2),
          3: st(-3.3, (0.06, -0.02, -0.03)), 4: st(0.1, (0.03, 0.0, -0.02), skin=-0.4),
          5: st(0.0, (-0.04, 0.02, 0.01), skin=-0.5), 6: st(-0.3, (0.05, -0.01, -0.06))}


class ScenesCorrectionTest(unittest.TestCase):
    def assertSame(self, a, b, msg=None):
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True), msg)

    def test_two_scenes_with_their_own_heroes_are_corrected_each_on_its_own(self):
        both, _ = corrections(PLACES, {"scenes": [{"clips": [1, 2, 3], "match": 2}, {"clips": [4, 5, 6], "match": 5}]})
        forest, _ = corrections(PLACES, {"clips": [1, 2, 3], "match": 2})
        field, _ = corrections(PLACES, {"clips": [4, 5, 6], "match": 5})
        self.assertSame(both, {**forest, **field})  # exactly what two calls would set
        for n in (1, 3, 4, 6):
            self.assertNotIn("exposure_kept", both[n][2])
            self.assertLessEqual(abs(both[n][1]), 0.5 + 1e-9, n)  # within its own light
        # One hero for both places: the forest is taken as another light, its exposure kept, its colour matched.
        one, _ = corrections(PLACES, {"match": 5})
        for n in (1, 2, 3):
            self.assertEqual(one[n][1], 0.0, n)
            self.assertEqual(one[n][2]["exposure_kept"]["why"], "another light")
            self.assertEqual(one[n][2]["exposure_kept"]["from"], "clip 5's")
            self.assertEqual(one[n][2]["exposure_kept"]["side"], "under")
        self.assertEqual(one[1][2]["exposure_kept"]["gap_stops"], 2.95)  # white 3.0 and skin 2.9, averaged
        self.assertSame((one[4], one[6]), (field[4], field[6]))

    def test_a_scene_with_no_hero_evens_among_itself(self):
        both, _ = corrections(PLACES, {"scenes": [{"clips": [1, 2, 3]}, {"clips": [4, 5, 6], "match": 5}]})
        alone, _ = corrections(PLACES, {"clips": [1, 2, 3]})
        median = -3.0  # the forest's own: -3.3, -3.0, -2.8
        for n, level in ((1, -3.0), (2, -2.8), (3, -3.3)):
            self.assertAlmostEqual(both[n][1], 0.5 * (median - level), places=9)
            self.assertEqual(both[n][1], alone[n][1])
            self.assertEqual(both[n][0], alone[n][0])  # each white to neutral
            self.assertEqual(both[n][2]["exposure"], "white, halfway to its scene's median")
        self.assertEqual(alone[1][2]["exposure"], "white, halfway to the clips' median")  # a call with no scenes
        # The six clips evened together: the median is the field's (-0.3), and the forest is kept, not pulled.
        all_six, _ = corrections(PLACES, {})
        for n in (1, 2, 3):
            self.assertEqual(all_six[n][1], 0.0)
            self.assertEqual(all_six[n][2]["exposure_kept"]["from"], "the clips' median")
        self.assertAlmostEqual(all_six[4][1], 0.5 * (-0.3 - 0.1), places=9)

    def test_a_scene_with_correct_false_is_not_corrected(self):
        out, _ = corrections(PLACES, {"scenes": [{"clips": [1, 2, 3], "correct": False},
                                                 {"clips": [4, 5, 6], "match": 5}]})
        self.assertEqual(sorted(out), [4, 5, 6])  # no balance and no exposure for clips 1, 2 and 3
        # ... and a scene may correct when the call does not.
        out, _ = corrections(PLACES, {"correct": False, "scenes": [{"clips": [1, 2, 3], "correct": True},
                                                                   {"clips": [4, 5, 6]}]})
        self.assertEqual(sorted(out), [1, 2, 3])

    # .............................................................. the exposure trust gap

    LIGHTS = {1: st(0.0, skin=-0.5), 2: st(-3.2, (0.05, 0.0, -0.05), skin=-3.6), 3: st(-0.6, skin=-1.1)}

    def test_auto_keeps_a_clip_in_another_light(self):
        out, _ = corrections(self.LIGHTS, {"match": 1})
        bal, exp, on = out[2]
        self.assertEqual(exp, 0.0)
        self.assertEqual(on["exposure_kept"], {"why": "another light", "gap_stops": 3.15, "side": "under",
                                               "from": "clip 1's", "would_have_moved_stops": 3.15})
        self.assertEqual(on["exposure"], "kept: its level is 3.15 stops under clip 1's, taken as another light")
        forced, _ = corrections(self.LIGHTS, {"match": 1, "exposure": "match"})
        self.assertEqual(bal, forced[2][0])  # its colour is matched all the same
        self.assertEqual(on["colour"], "white+skin")
        self.assertAlmostEqual(out[3][1], 0.6, places=9)  # inside the gap: moved as before

    def test_match_given_forces_the_move(self):
        out, _ = corrections(self.LIGHTS, {"match": 1, "exposure": "match"})
        self.assertEqual(out[2][1], MAX_EXPOSURE_STOPS)  # moved, clamped at 2 stops, as before this change
        self.assertNotIn("exposure_kept", out[2][2])
        self.assertEqual(out[2][2]["exposure"], "white and skin")

    def test_even_keeps_a_clip_far_from_the_median(self):
        for call in ({"exposure": "even"}, {}, {"exposure": "even", "match": 1}):
            out, _ = corrections(self.LIGHTS, call)
            self.assertEqual(out[2][1], 0.0, call)
            self.assertEqual(out[2][2]["exposure_kept"], {"why": "another light", "gap_stops": 2.6, "side": "under",
                                                          "from": "the clips' median", "would_have_moved_stops": 1.0})
            if not call.get("match"):
                self.assertAlmostEqual(out[1][1], -0.3, places=9)  # 0.6 over the median: pulled halfway
        out, _ = corrections(self.LIGHTS, {"exposure": "keep", "match": 1})
        self.assertEqual([out[n][1] for n in (1, 2, 3)], [0.0, 0.0, 0.0])
        self.assertFalse(any("exposure_kept" in out[n][2] for n in out))

    def test_the_second_pass_leaves_a_kept_exposure_alone(self):
        first, args = corrections(self.LIGHTS, {"match": 1})
        clips = clips_of([1, 2, 3])
        # Measured again: clip 2 is still 3.2 stops under (its exposure was kept); clip 3 is 0.1 short.
        after = {1: self.LIGHTS[1], 2: st(-3.2, skin=-3.6), 3: st(-0.1, skin=-0.6)}
        residual = GRADER.second_pass(clips, after, args, first)
        self.assertEqual(residual[2][1], 0.0)
        self.assertEqual(residual[2][2]["exposure"], first[2][2]["exposure"])
        self.assertAlmostEqual(residual[3][1], 0.1, places=9)
        self.assertEqual(residual[1][1], 0.0)  # the hero
        # The same with a scene: its own hero, its own check.
        first, args = corrections(self.LIGHTS, {"scenes": [{"clips": [1, 2, 3], "match": 1}]})
        self.assertEqual(GRADER.second_pass(clips, after, args, first)[2][1], 0.0)
        # A forced move is settled like any match (the check's own move clamped at 2 stops, as before).
        first, args = corrections(self.LIGHTS, {"match": 1, "exposure": "match"})
        self.assertEqual(GRADER.second_pass(clips, after, args, first)[2][1], MAX_EXPOSURE_STOPS)

    # .............................................................. the witnesses of a level

    def test_skin_alone_needs_the_key_to_agree(self):
        hero = st(-3.0, sat=0.21, key=-3.8, skin=-2.7)
        # No usable white (saturation 0.33); skin says -0.7 stop, the key +0.7: they disagree.
        firs = st(-3.0, sat=0.33, key=-4.5, skin=-2.0)
        self.assertEqual(engine.Grader.level_match(firs, hero), (0.0, engine.READINGS_DISAGREE))
        self.assertEqual(engine.READINGS_DISAGREE, "exposure kept: the readings disagree")
        # Within half a stop of each other: the skin is used, as before.
        face = st(-3.0, sat=0.33, key=-3.1, skin=-2.0)
        self.assertEqual(engine.Grader.level_match(face, hero), (math.log2(hero["skin_y"] / face["skin_y"]), "skin"))
        # A frame too dark for its key (night): skin has nothing to confirm it.
        night = st(-3.0, sat=0.33, key=-7.0, skin=-2.0)
        self.assertEqual(engine.Grader.level_match(night, hero), (0.0, engine.SKIN_ALONE))
        # A usable white: unchanged, whatever skin and key say.
        white = st(-2.5, sat=0.10, key=-6.0, skin=-1.0)
        got = engine.Grader.level_match(white, hero)
        self.assertEqual(got[1], "white")
        self.assertAlmostEqual(got[0], -0.5, places=9)
        # No skin: the key, as before.
        plain = st(-3.0, sat=0.33, key=-4.5)
        got = engine.Grader.level_match(plain, hero)
        self.assertEqual(got[1], "key")
        self.assertAlmostEqual(got[0], 0.7, places=9)
        # Through the correction: the exposure is kept and says why; the colour is still matched.
        out, args = corrections({1: hero, 2: firs, 3: night}, {"match": 1})
        self.assertEqual(out[2][1], 0.0)
        self.assertEqual(out[2][2]["exposure"], "exposure kept: the readings disagree")
        self.assertEqual(out[2][2]["exposure_kept"], {"why": "the readings disagree", "from": "clip 1's",
                                                      "skin_stops": -0.7, "key_stops": 0.7})
        self.assertEqual(out[3][2]["exposure_kept"], {"why": "the skin reading alone, and the frame too dark for its "
                                                             "key to confirm it", "from": "clip 1's", "skin_stops": -0.7})
        # The check after the pass keeps it kept.
        after = {1: hero, 2: st(-2.0, sat=0.33, key=-4.5, skin=-1.0), 3: night}
        residual = GRADER.second_pass(clips_of([1, 2, 3]), after, args, out)
        self.assertEqual((residual[2][1], residual[3][1]), (0.0, 0.0))
        # The person's own "match": skin alone on the dark frame is taken, as before; readings that disagree are not.
        self.assertEqual(engine.Grader.level_match(night, hero, alone=True),
                         (math.log2(hero["skin_y"] / night["skin_y"]), "skin"))
        self.assertEqual(engine.Grader.level_match(firs, hero, alone=True), (0.0, engine.READINGS_DISAGREE))
        moved, args = corrections({1: hero, 2: firs, 3: night}, {"match": 1, "exposure": "match"})
        self.assertAlmostEqual(moved[3][1], -0.7, places=9)
        self.assertEqual(moved[3][2]["exposure"], "skin")
        self.assertNotIn("exposure_kept", moved[3][2])
        self.assertEqual(moved[2][2]["exposure_kept"]["why"], "the readings disagree")
        self.assertEqual(moved[2][1], 0.0)
        # ... and the check after the pass settles it on skin: measured again 0.1 stop over the hero's skin.
        after = {1: hero, 2: firs, 3: st(-3.7, sat=0.33, key=-7.7, skin=-2.6)}
        residual = GRADER.second_pass(clips_of([1, 2, 3]), after, args, moved)
        self.assertAlmostEqual(residual[3][1], -0.1, places=9)
        self.assertEqual(residual[3][2]["exposure"], "skin")
        self.assertEqual(residual[2][1], 0.0)
        # A frame too dark for its key and a big skin move: clamped at 2 stops, as before.
        far, _ = corrections({1: hero, 3: st(-6.0, sat=0.33, key=-7.5, skin=-5.5)}, {"match": 1, "exposure": "match"})
        self.assertEqual(far[3][1], MAX_EXPOSURE_STOPS)

    def test_the_sentences_for_the_person(self):
        light = lambda n, gap: {"clip": n, "exposure_kept": {"why": "another light", "gap_stops": gap, "side": "under",
                                                             "from": "clip 4's", "would_have_moved_stops": gap}}
        self.assertEqual(engine._exposure_kept_say([light(1, 3.23)]),
                         "Clip 1 kept its exposure: its level sits 3.23 stops under clip 4's, so it is taken as shot in "
                         "another light; its colour is still corrected. Run again with exposure: \"match\" to make the "
                         "move all the same (at most 2 stops), or set it by eye on 03 EXPOSURE.")
        self.assertEqual(engine._exposure_kept_say([light(1, 3.23), light(3, 1.06)]),
                         "Clips 1 and 3 kept their exposure: clip 1's level sits 3.23 stops under clip 4's; clip 3's "
                         "level sits 1.06 stops under clip 4's, so each is taken as shot in another light; their colour "
                         "is still corrected. Run again with exposure: \"match\" to make the move all the same (at most "
                         "2 stops), or set them by eye on 03 EXPOSURE.")
        disagree = {"clip": 2, "exposure_kept": {"why": "the readings disagree", "from": "clip 1's", "skin_stops": -0.68,
                                                 "key_stops": 0.69}}
        alone = {"clip": 7, "exposure_kept": {"why": engine.SKIN_ALONE[len("exposure kept: "):], "from": "clip 1's",
                                              "skin_stops": 0.4}}
        self.assertEqual(engine._exposure_kept_say([disagree, alone]),
                         "Clip 2 kept its exposure because its readings disagree: with no usable white, its skin says "
                         "-0.68 stops to reach clip 1's level and its key +0.69. Clip 7 kept its exposure: with no "
                         "usable white, only its skin says +0.40 stops to reach clip 1's level, and the frame is too "
                         "dark for its key to confirm it. Skin found by colour alone can be foliage or a warm coat on a "
                         "frame with no one in it. Set clip 2 by eye on 03 EXPOSURE. If clip 7 shows a face, exposure: "
                         "\"match\" takes its skin reading all the same (at most 2 stops); or set it by eye on 03 "
                         "EXPOSURE.")


# ------------------------------------------------------------------ a call with no scenes corrects as before

class Before(object):
    """Grader.corrections, level_match and the arithmetic of verify's second pass as they were before scenes, the
    exposure trust gap and the witnesses (the held draft this is stacked on), kept verbatim to pin that nothing else
    moved."""

    def corrections(self, clips, stats, args, prefer=None):
        """{clip: ((r, g, b) balance stops, exposure stops, what it matched on)}.

        Colour: the clip's white (the least saturated bright pixels) and its skin (found after the white's cast is
        taken out, so a cast cannot change which pixels count), averaged when both are there. Exposure: the median
        of what white, skin and key each say, so one of them caught out by the framing cannot decide alone.
        Matching takes each clip's colour and level to the hero's; the hero keeps its own unless neutral_hero.

        A colour move wider than BALANCE_TRUST_STOPS is not made (see the constant): that clip is left as it was
        shot, with "left_as_shot" in its third value saying how far off its white is and what the move would have
        been. Its level is left too, since its skin was found after taking that same "cast" out. A clip named in
        `trust_white` is corrected whatever the gap."""
        good = {n: s for n, s in stats.items() if s.get("ok")}
        hero = args["match"] if args["match"] in good else None
        mode = args["exposure"]
        if mode == "auto":
            mode = "match" if hero else "even"
        clamp = lambda v, m: max(-m, min(m, v))

        def casts(s):
            out = {"white": M.cast_stops(s["white"])}
            if "skin" in s:
                out["skin"] = M.cast_stops(s["skin"])
            return out

        def levels(s):
            out = {"white": math.log2(max(s["white_y"], 1e-6)), "key": math.log2(max(s["key"], 1e-6))}
            if "skin" in s:
                out["skin"] = math.log2(max(s["skin_y"], 1e-6))
            return out

        trusted = set(args.get("trust_white") or ())
        gap = lambda move: max(move) - min(move)
        far = lambda n, move: gap(move) > BALANCE_TRUST_STOPS and n not in trusted
        zero = [0.0, 0.0, 0.0]
        hero_bal = zero
        if hero and args["neutral_hero"] and not far(hero, M.cast_stops(good[hero]["white"])):
            hero_bal = M.cast_stops(good[hero]["white"])
        # Colour first: each clip's own move, and whether it is one the correction makes on its own.
        colour = {}
        for n, _ in clips:
            s = good.get(n)
            if s is None:
                continue
            if hero and n != hero:
                mine, theirs = casts(s), casts(good[hero])
                keys = [k for k in ("white", "skin") if k in mine and k in theirs]
                move = [sum(mine[k][c] - theirs[k][c] for k in keys) / len(keys) for c in range(3)]
                on, to = "+".join(keys), "clip %s's" % hero
            elif hero:
                move = M.cast_stops(s["white"]) if args["neutral_hero"] else zero
                on, to = "hero (white made neutral)" if args["neutral_hero"] else "hero (kept)", "neutral"
            else:
                move, on, to = M.cast_stops(s["white"]), "white", "neutral"
            if far(n, move):
                colour[n] = (None, on, {"gap_stops": round(gap(move), 2), "from": to,
                                        "would_have_moved_stops": [round(m, 3) for m in move]})
            else:
                colour[n] = (move, on, None)
        whites = sorted(levels(good[n])["white"] for n in colour if colour[n][0] is not None)
        median_white = whites[len(whites) // 2] if whites else 0.0
        out = {}
        for n, _ in clips:
            if n not in colour:
                continue
            s = good[n]
            move, on, left = colour[n]
            if left:
                # Nothing of its own is believed, so nothing of its own is moved; a matched clip still takes the
                # hero's correction (the same camera and light).
                keep = "kept: its white is %.2f stops from %s, too far to trust; set it by eye" % (
                    left["gap_stops"], left["from"])
                bal = hero_bal if (hero and n != hero) else zero
                out[n] = ([clamp(b, MAX_BALANCE_STOPS) for b in bal], 0.0,
                          {"colour": keep, "exposure": "kept: set it by eye", "left_as_shot": left})
                continue
            bal = [move[c] + hero_bal[c] for c in range(3)] if (hero and n != hero) else move
            bal = [clamp(b, MAX_BALANCE_STOPS) for b in bal]
            if mode == "keep" or (hero and n == hero):
                exp, lon = 0.0, "kept"
            elif mode == "match" and hero:
                exp, lon = self.level_match(s, good[hero], (prefer or {}).get(n))
                exp = clamp(exp, MAX_EXPOSURE_STOPS)
            else:  # even: halfway to the clips' median white level, at most a stop
                exp, lon = clamp(0.5 * (median_white - levels(s)["white"]), 1.0), "white, halfway to the clips' median"
            out[n] = (bal, exp, {"colour": on, "exposure": lon})
        return out

    @staticmethod
    def level_match(s, hero, prefer=None):
        """Stops that take clip s to the hero's level. The white leads (bright neutral things are the steadiest
        across framings); skin is averaged in when it agrees within half a stop; the key only when neither white
        is usable, and never when the frame is mostly near black (night), where it reads noise."""
        white_ok = s["white_saturation"] < 0.25 and hero["white_saturation"] < 0.25
        white = math.log2(max(hero["white_y"], 1e-6) / max(s["white_y"], 1e-6))
        skin = None
        if "skin_y" in s and "skin_y" in hero:
            skin = math.log2(hero["skin_y"] / s["skin_y"])
        if prefer:  # the check after a pass measures the way the pass did
            if prefer == "white and skin" and skin is not None:
                return (white + skin) / 2.0, prefer
            if prefer == "skin" and skin is not None:
                return skin, prefer
            if prefer == "key":
                return math.log2(hero["key"] / s["key"]), prefer
            return white, prefer
        if white_ok:
            if skin is not None and abs(skin - white) <= 0.5:
                return (white + skin) / 2.0, "white and skin"
            return white, "white"
        if skin is not None:
            return skin, "skin"
        if min(s["key"], hero["key"]) > 0.01:
            return math.log2(hero["key"] / s["key"]), "key"
        return white, "white (low confidence)"

    def residuals(self, clips, after, args, corrections):
        """Grader.verify's second pass, its lines between measuring and setting (verbatim), as arithmetic."""
        out = {}
        target = self.corrections(clips, {n: s for n, s in after.items()}, args,
                                  prefer={n: c[2].get("exposure") for n, c in corrections.items()})
        hero = args["match"]
        for n, item in clips:
            if n not in target or n not in corrections:
                continue
            if corrections[n][2].get("left_as_shot"):
                continue  # nothing of its own was moved, so there is nothing of its own left to correct
            residual_bal, residual_exp, _ = target[n]
            if target[n][2].get("left_as_shot"):
                continue
            if not (hero and args["exposure"] in ("auto", "match")):
                residual_exp = 0.0  # "even" and "keep" set exposure once; only a match has a target to settle on
            if hero and n == hero:
                residual_bal, residual_exp = ((0.0, 0.0, 0.0) if not args["neutral_hero"] else residual_bal), 0.0
            out[n] = (residual_bal, residual_exp, target[n][2])
        return out


class NoScenesIsUnchangedTest(unittest.TestCase):
    def measurements(self, rng, count):
        out = {}
        for n in range(1, count + 1):
            if rng.random() < 0.06:
                out[n] = st(0.0, ok=False)
                continue
            level = rng.uniform(-4.0, 1.0)
            spread = 0.9 if rng.random() < 0.25 else 0.25
            cast = [rng.uniform(-spread, spread) for _ in range(3)]
            key = level - rng.uniform(0.5, 2.5) if rng.random() < 0.85 else -7.5
            skin = level - rng.uniform(-0.6, 1.6) if rng.random() < 0.6 else None
            out[n] = st(level, cast, sat=rng.choice((0.04, 0.12, 0.22, 0.3, 0.4)), key=key, skin=skin,
                        skin_cast=[rng.uniform(-0.4, 0.4) for _ in range(3)])
        return out

    def test_the_same_except_where_the_gap_or_the_witnesses_keep_an_exposure(self):
        """The one exception, by name: a clip whose correction says exposure_kept (its level move past
        EXPOSURE_TRUST_STOPS, or its readings disagreeing) has exposure 0 where the old code moved it, and its exposure
        reason says so. Everything else, every clip's balance and every other clip's exposure and reasons, is equal to
        the last bit, on the first pass and on the check after it."""
        rng = random.Random(20261129)
        before = Before()
        same = kept_gap = kept_witness = 0
        for trial in range(400):
            count = rng.randint(2, 7)
            stats = self.measurements(rng, count)
            call = {"exposure": rng.choice(engine.EXPOSURE_MODES), "neutral_hero": rng.random() < 0.3}
            if rng.random() < 0.8:
                call["match"] = rng.randint(1, count + 1)  # sometimes a hero that was not measured
            if rng.random() < 0.3:
                call["trust_white"] = [rng.randint(1, count)]
            new, args = corrections(stats, call, list(range(1, count + 1)))
            old = before.corrections(clips_of(range(1, count + 1)), stats, args)
            self.assertEqual(sorted(new), sorted(old))
            for n in old:
                kept = new[n][2].get("exposure_kept")
                if not kept:
                    self.assertEqual(json.dumps(new[n]), json.dumps(old[n]), (trial, n))
                    same += 1
                    continue
                self.assertEqual(new[n][0], old[n][0], (trial, n))  # its colour: the same
                self.assertEqual(new[n][1], 0.0)
                self.assertEqual(new[n][2]["colour"], old[n][2]["colour"])
                if kept["why"] == "another light":
                    kept_gap += 1
                    self.assertNotEqual(args["exposure"], "match")  # the person's own match is never gated
                    self.assertGreater(kept["gap_stops"], engine.EXPOSURE_TRUST_STOPS - 0.005)
                    self.assertNotEqual(old[n][1], 0.0)
                else:
                    kept_witness += 1
                    self.assertEqual(old[n][2]["exposure"], "skin")  # the old code believed skin alone
            # The check after the pass, on measurements a little off the first.
            after = dict((n, dict(s, white_y=s["white_y"] * 2 ** rng.uniform(-0.2, 0.2),
                                  white=[w * 2 ** rng.uniform(-0.1, 0.1) for w in s["white"]]) if s.get("ok") else s)
                         for n, s in stats.items())
            new_r = GRADER.second_pass(clips_of(range(1, count + 1)), after, args, new)
            old_r = before.residuals(clips_of(range(1, count + 1)), after, args, old)
            self.assertEqual(sorted(new_r), sorted(old_r), trial)
            for n in old_r:
                if new[n][2].get("exposure_kept"):
                    self.assertEqual(list(new_r[n][0]), list(old_r[n][0]), (trial, n))
                    self.assertEqual(new_r[n][1], 0.0)  # a kept exposure stays kept
                else:
                    self.assertEqual(json.dumps(new_r[n]), json.dumps(old_r[n]), (trial, n))
        # The draw has all three kinds, so the pin means something.
        self.assertGreater(same, 500)
        self.assertGreater(kept_gap, 20)
        self.assertGreater(kept_witness, 10)


# ------------------------------------------------------------------ one apply in the stand-in Resolve

def timeline():
    """Two lights: a dark place (clips 1 and 2) and a lit one (3, 4, 5), each clip with a camera's own mistakes."""
    return [G.FakeItem("A_SLOG3.mov", 0, 48, (0.9, 1.0, 1.1), -2.6),
            G.FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.06, 0.95), -2.3),
            G.FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0),
            G.FakeItem("D_SLOG3.mov", 144, 192, (0.93, 1.0, 1.08), -0.4),
            G.FakeItem("E_SLOG3.mov", 192, 240, (1.04, 1.0, 0.96), 0.3)]


class ScenesGradeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-scenes-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def grade(self, args, items=None):
        items = items if items is not None else timeline()
        return engine.Grader(G.FakeOps(self.root, items)).run(engine.validate_args(args)), items

    LOOK = {"look": "kodak-2383-print-warm"}
    SCENES = [{"clips": [1, 2], "match": 2}, {"clips": [3, 4], "match": 3}, {"clips": [5], "correct": False}]
    KEYS = ("balance_stops", "exposure_stops", "matched_on", "measured", "residual_after_first_pass", "second_pass",
            "left_as_shot", "exposure_kept")

    def test_one_apply_corrects_every_scene_on_its_own(self):
        result, items = self.grade(dict(self.LOOK, scenes=self.SCENES))
        rows = {c["clip"]: c for c in result["clips"]}
        # Each scene's clips get what a call of that scene alone gives them, first pass and second.
        for numbers, hero in (([1, 2], 2), ([3, 4], 3)):
            alone, _ = self.grade(dict(self.LOOK, clips=numbers, match=hero))
            for row in alone["clips"]:
                for key in self.KEYS:
                    self.assertEqual(rows[row["clip"]].get(key), row.get(key), (row["clip"], key))
        self.assertIn("residual_after_first_pass", rows[1])  # the second pass ran, on its scene's hero
        self.assertEqual(rows[2]["exposure_stops"], 0.0)
        self.assertLess(abs(rows[1]["exposure_stops"]), 0.6)
        # Each row says its scene and its hero.
        self.assertEqual([(r["clip"], r["scene"], r.get("hero")) for r in result["clips"]],
                         [(1, 1, 2), (2, 1, 2), (3, 2, 3), (4, 2, 3), (5, 3, None)])
        self.assertIsNone(result["hero"])
        self.assertEqual(result["scenes"], [
            {"scene": 1, "clips": [1, 2], "hero": 2, "correct": True, "matched": 1, "kept": 0, "left_as_shot": 0},
            {"scene": 2, "clips": [3, 4], "hero": 3, "correct": True, "matched": 1, "kept": 0, "left_as_shot": 0},
            {"scene": 3, "clips": [5], "hero": None, "correct": False, "matched": 0, "kept": 0, "left_as_shot": 0}])
        self.assertNotIn("exposure_kept", result)
        # One call: one new version a clip, every clip graded, the look on all of them.
        for item in items:
            self.assertEqual(item.versions, ["Version 1", "NOLGIA grade"])
            self.assertEqual(G.node(item, "LOOK")["params"][G.drx.LUT_PATH],
                             "NOLGIA Grade\\Looks\\Print\\Kodak 2383 print warm timing NOLGIA.cube")
        json.dumps(result)

    def test_a_scene_with_correct_false_is_left_as_shot_and_not_measured(self):
        result, items = self.grade(dict(self.LOOK, scenes=self.SCENES))
        row = result["clips"][4]
        self.assertEqual((row["balance_stops"], row["exposure_stops"]), ([0.0, 0.0, 0.0], 0.0))
        self.assertNotIn("measured", row)
        self.assertEqual(stops(items[4], "BALANCE"), [0.0, 0.0, 0.0])
        self.assertEqual(stops(items[4], "EXPOSURE"), [0.0, 0.0, 0.0])
        self.assertFalse(any(e[0] == "export" and not e[1] for e in items[4].events))  # nothing measured
        self.assertTrue(any(e[0] == "export" and e[1] for e in items[4].events))  # its finished picture is read
        self.assertIn("correct was off", row["finished_picture"]["rows"]["skin"]["why"])

    def test_one_hero_for_two_lights_keeps_the_dark_places_exposure(self):
        result, items = self.grade({"match": 3})
        rows = {c["clip"]: c for c in result["clips"]}
        for n in (1, 2):
            self.assertEqual(rows[n]["exposure_stops"], 0.0)
            self.assertEqual(stops(items[n - 1], "EXPOSURE"), [0.0, 0.0, 0.0])
            kept = rows[n]["exposure_kept"]
            self.assertEqual((kept["why"], kept["side"], kept["from"]), ("another light", "under", "clip 3's"))
            self.assertGreater(kept["gap_stops"], 2.0)
            self.assertNotIn("exposure_kept", rows[n]["matched_on"])
            self.assertEqual(rows[n]["residual_after_first_pass"]["exposure_stops"], 0.0)  # kept by the second pass
            self.assertNotEqual(rows[n]["balance_stops"], [0.0, 0.0, 0.0])  # its colour still matched
        self.assertNotIn("exposure_kept", rows[4])
        self.assertEqual(result["exposure_kept"]["clips"], [1, 2])
        say = result["exposure_kept"]["say"]
        # Both are also about 3 stops dark against middle gray (NOL-2894): each is said once, in one sentence with
        # both figures and both ways to move it, the same in exposure_kept and in its exposure_hint (NOL-2942).
        self.assertEqual(result["exposure_hint"]["clips"], [1, 2])
        for n, name in ((1, "A_SLOG3.mov"), (2, "B_SLOG3.mov")):
            hint = rows[n]["exposure_hint"]
            self.assertEqual(hint["kept"], "another light")
            self.assertTrue(hint["say"].startswith("Clip %d (%s) kept its exposure: its level sits " % (n, name)))
            self.assertIn("stops under clip 3's, so it is taken as shot in another light, and it is about ",
                          hint["say"])
            self.assertIn("stops dark against middle gray; its color is still corrected. Nothing was moved for its "
                          "level. Either way is your call: exposure \"match\" takes it to clip 3's level (at most 2 "
                          "stops), or clips [%d], exposure \"keep\", exposure_trim " % n, hint["say"])
            self.assertEqual(say.count(hint["say"]), 1)
            self.assertIn(hint["say"], result["exposure_hint"]["say"])
        self.assertNotIn("scenes", result)
        self.assertNotIn("scene", rows[1])
        # The person's own "match" makes the move, as before.
        forced, _ = self.grade({"match": 3, "exposure": "match"})
        moved = {c["clip"]: c for c in forced["clips"]}
        self.assertEqual(moved[1]["exposure_stops"], MAX_EXPOSURE_STOPS)
        self.assertNotIn("exposure_kept", forced)
        for n in (3, 4, 5):
            self.assertEqual(moved[n]["exposure_stops"], rows[n]["exposure_stops"])

    def test_the_clips_in_no_scene_are_one_more_scene(self):
        result, _ = self.grade({"clips": "all", "scenes": [{"clips": [1, 2], "match": 1}]})
        rest, _ = self.grade({"clips": [3, 4, 5]})  # no hero: each to neutral, evened among themselves
        rows = {c["clip"]: c for c in result["clips"]}
        for row in rest["clips"]:
            self.assertEqual((rows[row["clip"]]["balance_stops"], rows[row["clip"]]["exposure_stops"]),
                             (row["balance_stops"], row["exposure_stops"]))
            self.assertEqual(rows[row["clip"]]["scene"], 2)
            self.assertNotIn("hero", rows[row["clip"]])
        self.assertEqual(result["scenes"][1], {"scene": 2, "clips": [3, 4, 5], "hero": None, "correct": True,
                                               "matched": 3, "kept": 0, "left_as_shot": 0, "in_no_scene": True})

    def test_a_scene_clip_the_call_does_not_grade_is_refused_before_anything_changes(self):
        items = timeline()
        with self.assertRaises(CommandError) as caught:
            engine.Grader(G.FakeOps(self.root, items)).run(engine.validate_args(
                {"clips": "current", "scenes": [{"clips": [1, 2], "match": 1}]}))
        self.assertEqual(str(caught.exception), "Clip 2 is in `scenes`, but this call does not grade it: it grades "
                                                "clip 1. Every scene's clips must be among the call's clips; leave "
                                                "`clips` out and the call grades the scenes' clips.")
        self.assertEqual([i.versions for i in items], [["Version 1"]] * 5)

    def test_scenes_with_per_clip(self):
        own = {"1": {"exposure_trim": 0.3}, "4": {"balance_trim": [0.05, 0, -0.08], "sky": {"stops": -0.5}}}
        trimmed, items = self.grade(dict(self.LOOK, scenes=self.SCENES, balance_trim=[0.02, 0, -0.02], per_clip=own))
        plain, plain_items = self.grade(dict(self.LOOK, scenes=self.SCENES))
        # The correction is measured without the trims, scene by scene, as a call without per_clip.
        for a, b in zip(trimmed["clips"], plain["clips"]):
            for key in self.KEYS + ("scene", "hero"):
                self.assertEqual(a.get(key), b.get(key), (a["clip"], key))
        # ... and the trims go on top, clip by clip (clip 4's own balance trim in place of the call's).
        for n, (balance, exposure) in ((1, ((0.02, 0, -0.02), 0.3)), (2, ((0.02, 0, -0.02), 0.0)),
                                       (4, ((0.05, 0, -0.08), 0.0)), (5, ((0.02, 0, -0.02), 0.0))):
            item, plain_item = items[n - 1], plain_items[n - 1]
            for got, want in zip(stops(item, "BALANCE"), [b + t for b, t in zip(stops(plain_item, "BALANCE"), balance)]):
                self.assertAlmostEqual(got, want, delta=6e-4, msg=n)
            for got, want in zip(stops(item, "EXPOSURE"), [e + exposure for e in stops(plain_item, "EXPOSURE")]):
                self.assertAlmostEqual(got, want, delta=6e-4, msg=n)
        rows = {c["clip"]: c for c in trimmed["clips"]}
        self.assertEqual((rows[1]["exposure_trim_stops"], rows[4]["balance_trim_stops"], rows[4]["steps_on"]),
                         (0.3, [0.05, 0.0, -0.08], ["SKY"]))
        self.assertEqual(trimmed["steps"]["per_clip"], [1, 4])
        self.assertEqual(trimmed["scenes"], plain["scenes"])

    def test_a_long_answer_keeps_the_scenes(self):
        items = timeline()
        items[2].finished = (G.W, G.H, G.clipped_picture())
        room = engine.RESULT_ROOM
        engine.RESULT_ROOM = 1000
        try:
            result, _ = self.grade({"scenes": [{"clips": [1, 2], "match": 2}, {"clips": [3, 4, 5]}]}, items)
            kept, _ = self.grade({"match": 3}, timeline())
        finally:
            engine.RESULT_ROOM = room
        self.assertIn("too long", result["finished_picture"]["trimmed"])
        cut = result["clips"][2]["finished_picture"]
        self.assertEqual(sorted(cut), ["outside", "read"])
        self.assertTrue({"highlights", "clipping"} <= set(cut["outside"]))
        self.assertEqual([(c["scene"], c.get("hero")) for c in result["clips"]],
                         [(1, 2), (1, 2), (2, None), (2, None), (2, None)])
        self.assertEqual([s["clips"] for s in result["scenes"]], [[1, 2], [3, 4, 5]])
        self.assertEqual(kept["exposure_kept"]["clips"], [1, 2])
        self.assertIn("gap_stops", kept["clips"][0]["exposure_kept"])

    def test_a_call_with_no_scenes_answers_as_before(self):
        """Within the trust gap, no scenes and an empty `scenes` grade and answer the same, with no scene keys."""
        for call in ({"clips": [3, 4, 5], "match": 3}, {"clips": [1, 2], "exposure": "even"},
                     {"clips": [3, 4, 5], "correct": False, "camera": "rec709"}):
            answers = []
            for extra in ({}, {"scenes": None}, {"scenes": []}):
                result, items = self.grade(dict(call, **extra))
                result.pop("seconds")
                answers.append((result, [i.nodes for i in items]))
                self.assertEqual(engine.describe(engine.validate_args(dict(call, **extra))),
                                 engine.describe(engine.validate_args(call)))
            for other in answers[1:]:
                self.assertEqual(other, answers[0], call)
            result = answers[0][0]
            self.assertFalse({"scenes", "exposure_kept"} & set(result), call)
            for clip in result["clips"]:
                self.assertFalse({"scene", "hero", "exposure_kept"} & set(clip), call)


if __name__ == "__main__":
    unittest.main()
