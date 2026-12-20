# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The joins of 0.3.8 (NOL-2942): what 0.3.7 does (DaVinci Resolve's own Color Space Transform nodes, the camera read
before grading, black bars left out, a clip dark or bright on its own, the reference match) meeting what the held grade
work adds (scenes, a shot's own settings, grain, the whole picture as a witness). Each rule the merge settled has its
test here. Run against the grading tests' stand-in Resolve."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)
import test_grading as G
from test_clip_bars import BarredItem
from test_exposure_hint import at
from test_grading_grain import FusionItem, grain_tool
from test_grading_per_clip import lut, stops
from test_reference_match import GradeBase as ReferenceBase

from nolgia_resolve import gradewin, progress
from nolgia_resolve.core.commands import CommandError, validate
from nolgia_resolve.grading import camera as K
from nolgia_resolve.grading import cst, drx, engine
from nolgia_resolve.grading import exposurehint as EH
from nolgia_resolve.grading import measure as M


class Folder(unittest.TestCase):
    def setUp(self):
        G.as_if_on(self, "win32")
        self.root = tempfile.mkdtemp(prefix="nolgia-038-")
        self.addCleanup(shutil.rmtree, self.root, True)
        patch = mock.patch.dict(os.environ, {"NOLGIA_CONFIG_DIR": os.path.join(self.root, "config")})
        patch.start()
        self.addCleanup(patch.stop)

    def grade(self, items, kind="grade", **call):
        return engine.Grader(G.FakeOps(self.root, items)).run(validate(kind, call))


# ------------------------------------------------------------------ (a) one rule for a clip's level

class OneRuleForALevelTest(Folder):
    """exposure_kept (#24: more than EXPOSURE_TRUST_STOPS from the hero or the median, taken as another light) and
    exposure_hint (NOL-2894: HINT_STOPS or more from middle gray) are one rule: each figure says what it counts from,
    neither moves a level, and a clip that is both is said once, in one sentence with both figures."""

    def timeline(self):
        # A hero a stop bright (not named: under 1.5 stops), a clip 3 stops under it and 2 dark (kept and named),
        # one 1.6 stops under it and 0.6 dark (kept, not named), and one 0.4 under it (matched).
        return [at("A_SLOG3.mov", 0, 1.0), at("B_SLOG3.mov", 48, -2.0), at("C_SLOG3.mov", 96, -0.6),
                at("D_SLOG3.mov", 144, 0.6)]

    def test_a_clip_both_kept_and_named_is_said_once(self):
        out = self.grade(self.timeline(), match=1)
        rows = {c["clip"]: c for c in out["clips"]}
        self.assertEqual(out["exposure_kept"]["clips"], [2, 3])
        self.assertEqual(out["exposure_hint"]["clips"], [2])
        self.assertEqual([rows[n]["exposure_stops"] for n in (2, 3)], [0.0, 0.0])  # neither moves a level
        hint = rows[2]["exposure_hint"]
        self.assertEqual(hint["kept"], "another light")
        self.assertEqual(hint["grade_with"], {"clips": [2], "exposure": "keep", "exposure_trim": 1.8})
        said = hint["say"]
        self.assertEqual(said, "Clip 2 (B_SLOG3.mov) kept its exposure: its level sits 3.00 stops under clip 1's, so it is "
                               "taken as shot in another light, and it is about 2 stops dark against middle gray; its "
                               "color is still corrected. Nothing was moved for its level. Either way is your call: "
                               "exposure \"match\" takes it to clip 1's level (at most 2 stops), or clips [2], "
                               "exposure \"keep\", exposure_trim 1.8 takes it to middle gray.")
        # The same sentence, once, in both answers; never the two separate sentences of before.
        for say in (out["exposure_kept"]["say"], out["exposure_hint"]["say"]):
            self.assertEqual(say.count(said), 1)
            self.assertEqual(say.count("Clip 2 "), 1)
            self.assertNotIn("Clip 2 (B_SLOG3.mov) is about", say)
            self.assertNotIn("Clips 2 and 3", say)
        # A clip only kept keeps #24's sentence; it is not named against middle gray.
        self.assertTrue(out["exposure_kept"]["say"].startswith(
            "Clip 3 kept its exposure: its level sits 1.60 stops under clip 1's, so it is taken as shot in another "
            "light; its colour is still corrected."), out["exposure_kept"]["say"])
        self.assertNotIn("exposure_hint", rows[3])
        self.assertNotIn("Clip 3", out["exposure_hint"]["say"])
        # The Grade window's status line: the kept clip, and the clip that is both, each once.
        line = gradewin.summary(out, "apply", 2.0)
        self.assertIn("Clip 3 (C_SLOG3.mov) kept its exposure: 1.6 stops under clip 1's, taken as another light. Nothing "
                      "was moved for its level; if that is not meant, set it on its 03 EXPOSURE node, or ask NOLGIA "
                      "in the chat to match it.", line)
        self.assertIn("Clip 2 (B_SLOG3.mov) kept its exposure (3.0 stops under clip 1's, taken as another light) and is "
                      "about 2 stops dark against middle gray; nothing was moved for it. If that is not meant, raise "
                      "it on its 03 EXPOSURE node, or ask NOLGIA in the chat to match it or for an exposure trim of "
                      "+1.8 on it.", line)
        self.assertEqual(line.count("Clip 2 (B_SLOG3.mov)"), 1)
        # The person's own exposure "match" makes the move, and then the clip is neither kept nor named.
        moved = self.grade(self.timeline(), match=1, exposure="match")
        self.assertNotIn("exposure_kept", moved)
        self.assertNotIn(2, (moved.get("exposure_hint") or {}).get("clips", []))

    def test_a_shots_own_trim_is_the_one_its_hint_reads(self):
        """per_clip's exposure_trim is on that clip's 03 EXPOSURE, so its level is read with it, and kept with it."""
        items = [at("A_SLOG3.mov", 0, -2.0), at("B_SLOG3.mov", 48, -2.0)]
        out = self.grade(items, per_clip={"2": {"exposure_trim": 1.8}})
        self.assertEqual(out["exposure_hint"]["clips"], [1])
        self.assertNotIn("exposure_hint", out["clips"][1])
        self.assertEqual(out["clips"][1]["exposure_trim_stops"], 1.8)
        self.assertEqual(EH.kept("A_SLOG3.mov", "NOLGIA grade")["trim"], 0.0)
        self.assertEqual(EH.kept("B_SLOG3.mov", "NOLGIA grade")["trim"], 1.8)
        # The call's own trim still counts for every clip, as in 0.3.7.
        out = self.grade([at("A_SLOG3.mov", 0, -2.0), at("B_SLOG3.mov", 48, -2.0)], exposure_trim=1.8)
        self.assertNotIn("exposure_hint", out)


# ------------------------------------------------------------------ (b) the new readings, bars left out

class BarsLeftOutTest(Folder):
    def test_the_whole_picture_reads_the_stills_without_their_bars(self):
        """The grids the witness gets are the grids the clip is measured on (settled still, read_clip): between bars
        they are the full frame's, and so is every number of the match. test_grading's far clip in its hero's light is
        the one the whole picture acts on."""
        seen, answers = {}, {}
        real = engine.Grader.corrections

        def corrections(grader, clips, stats, args, prefer=None, grids=None):
            if grids:
                seen[kind] = dict((n, [M.unpacked(f) for f in frames]) for n, frames in grids.items())
            return real(grader, clips, stats, args, prefer, grids)
        for kind in (G.FakeItem, BarredItem):
            items = [kind("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                     kind("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                     kind("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0),
                     kind("D_SLOG3.mov", 144, 192, *G.GraderTest.FAR)]
            with mock.patch.object(engine.Grader, "corrections", corrections):
                out = self.grade(items, match=3)
            answers[kind] = [dict((k, c.get(k)) for k in ("balance_stops", "exposure_stops", "matched_on"))
                             for c in out["clips"]]
        self.assertEqual(sorted(seen[G.FakeItem]), [1, 2, 3, 4])
        self.assertEqual(seen[BarredItem], seen[G.FakeItem])
        self.assertEqual(answers[BarredItem], answers[G.FakeItem])
        self.assertEqual(answers[G.FakeItem][3]["matched_on"]["colour"],
                         "white and skin, and the whole picture says the same")

    def test_scenes_and_skin_against_key_read_without_bars(self):
        """Two scenes, each matched to its own hero: between bars every number is the full frame's."""
        def timeline(kind):
            return [kind("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8), kind("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                    kind("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), -2.6), kind("D_SLOG3.mov", 144, 192, (0.95, 1.0, 1.06), -2.2)]
        keys = ("balance_stops", "exposure_stops", "measured", "matched_on", "exposure_kept", "scene", "hero")
        got = {}
        for kind in (G.FakeItem, BarredItem):
            out = self.grade(timeline(kind), scenes=[{"clips": [1, 2], "match": 1}, {"clips": [3, 4], "match": 3}])
            got[kind] = [dict((k, c.get(k)) for k in keys) for c in out["clips"]]
        self.assertEqual([(r["scene"], r["hero"]) for r in got[G.FakeItem]], [(1, 1), (1, 1), (2, 3), (2, 3)])
        self.assertTrue(all(r["measured"] for r in got[G.FakeItem]))
        self.assertEqual(got[BarredItem], got[G.FakeItem])


# ------------------------------------------------------------------ (c) BALANCE and grain on the native tree

class NativeTreeTest(Folder):
    def slog3(self):
        return [G.FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                G.FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                G.FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0)]

    def test_balance_trims_land_on_02_balance_of_the_native_tree(self):
        plain_items, items = self.slog3(), self.slog3()
        plain = self.grade(plain_items, match=3)
        out = self.grade(items, match=3, balance_trim=[0.04, 0, -0.06], per_clip={"2": {"balance_trim": [0.1, 0, 0]}})
        for item in items:
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertEqual(G.node(item, "CST IN")["params"]["ofx"]["plugin"], cst.PLUGIN)  # Resolve's own CST
            self.assertEqual(G.node(item, "CST OUT")["params"]["ofx"]["plugin"], cst.PLUGIN)
        for n, trim in ((1, (0.04, 0.0, -0.06)), (2, (0.1, 0.0, 0.0)), (3, (0.04, 0.0, -0.06))):
            for got, was, t in zip(stops(items[n - 1], "BALANCE"), stops(plain_items[n - 1], "BALANCE"), trim):
                self.assertAlmostEqual(got, was + t, delta=1e-3, msg=n)
            self.assertEqual(stops(items[n - 1], "EXPOSURE"), stops(plain_items[n - 1], "EXPOSURE"))
        for a, b in zip(out["clips"], plain["clips"]):  # measured without the trims
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))
        self.assertEqual(out["clips"][1]["balance_trim_stops"], [0.1, 0.0, 0.0])

    def test_grain_sits_under_the_native_tree_and_is_read_back(self):
        items = [FusionItem("A_take.mov", 0, 48, notes="Rec.709"), FusionItem("B_take.mov", 48, 96, notes="Rec.709")]
        ops = G.FakeOps(self.root, items)
        out = engine.Grader(ops).run(validate("grade_scenes", {"grain": "light", "match": 1}))
        self.assertEqual(out["grain"]["added"], [1, 2])
        for item, clip in zip(items, out["clips"]):
            self.assertEqual(clip["camera"], "rec709")
            self.assertEqual(G.node(item, "CST IN")["params"]["ofx"]["plugin"], cst.PLUGIN)
            self.assertEqual(G.node(item, "GRAIN")["params"], {})  # node 14 stays empty
            self.assertAlmostEqual(grain_tool(item).GetInput("MasterStrength"), engine.GRAIN_LIGHT)
            self.assertTrue(clip["finished_picture"]["read"])
        read = engine.Grader(ops).run(validate("grade", {"action": "inspect"}))
        self.assertEqual([c["grain"]["strength"] for c in read["clips"]], [engine.GRAIN_LIGHT] * 2)


# ------------------------------------------------------------------ (d) each clip of a scene keeps its own camera

class ScenesAndCamerasTest(Folder):
    def test_each_clip_keeps_its_own_camera_in_its_scene(self):
        items = [G.FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                 G.FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                 G.FakeItem("C.mov", 96, 144, (1.0, 1.0, 1.0), 0.0), G.FakeItem("D.mov", 144, 192, (0.95, 1.0, 1.06), 0.2)]
        items[2].shot = items[3].shot = "logc4"
        # One scene with both cameras in it, and one with one: the camera is the clip's, never the scene's.
        out = self.grade(items, cameras={"3": "logc4", "4": "logc4"},
                         scenes=[{"clips": [1, 3], "match": 1}, {"clips": [2, 4], "match": 4}])
        self.assertEqual([(c["clip"], c["camera"], c["scene"]) for c in out["clips"]],
                         [(1, "slog3", 1), (2, "slog3", 2), (3, "logc4", 1), (4, "logc4", 2)])
        for item, camera in zip(items, ("slog3", "slog3", "logc4", "logc4")):
            ofx = G.node(item, "CST IN")["params"]["ofx"]
            self.assertEqual((ofx["inputColorSpace"], ofx["inputGamma"]), cst.CAMERAS[camera])


# ------------------------------------------------------------------ (e) scenes and the reference match

class ScenesAndReferenceTest(ReferenceBase):
    def test_scenes_with_reference_is_refused_before_anything_changes(self):
        call = {"camera": "slog3", "reference": [self.warm],
                "scenes": [{"clips": [1, 2], "match": 1}, {"clips": [3], "match": 3}]}
        for kind in ("grade_scenes", "grade", "grade_ref"):  # the API sends this call as grade_scenes
            with self.assertRaises(CommandError) as caught:
                validate(kind, call)
            self.assertEqual(str(caught.exception), engine.SCENES_AND_REFERENCE, kind)
        self.assertEqual([i.events for i in self.items], [[], [], []])
        self.assertEqual(self.read, [])
        for dash in ("\u2014", "\u2013", " - "):
            self.assertNotIn(dash, engine.SCENES_AND_REFERENCE)

    def test_grade_scenes_takes_reference_with_every_field_of_0_3_7(self):
        call = {"reference": [self.warm], "per_clip": {"2": {"exposure_trim": 0.3}}, "cameras": {"1": "slog3"},
                "transform": "native", "output_gamma": "gamma 2.4", "grain": 0.006}
        args = validate("grade_scenes", call)
        self.assertEqual(args, validate("grade_ref", call))
        self.assertEqual(args, validate("grade", call))
        self.assertEqual((args["reference"], args["transform"], args["per_clip"]),
                         ([self.warm], "native", {2: {"exposure_trim": 0.3}}))
        self.assertTrue(args["cameras"] and args["output_gamma"] and args["grain"])

    def test_a_shots_own_settings_stay_on_under_the_match(self):
        """The reference match lays each clip's tree again with REF TONE and REF COLOR: with the clip's own trims,
        hue bands and sky, not the call's."""
        own = {"2": {"exposure_trim": 0.4, "balance_trim": [0.05, 0, -0.05], "sky": {}}}
        self.grade(per_clip=own)
        plain = [[dict(n, params=dict(n["params"])) for n in item.nodes] for item in self.items]
        out = self.grade(reference=[self.warm], per_clip=own)
        self.assertTrue(all(c["reference_match"]["matched"] for c in out["clips"]))
        for label in ("BALANCE", "EXPOSURE", "SKY", "HUE", "LOOK", "CST IN", "CST OUT"):
            for item, before in zip(self.items, plain):
                self.assertEqual(G.node(item, label)["params"],
                                 next(n for n in before if n["label"] == label)["params"], (item.name, label))
        self.assertTrue(lut(self.items[1], "SKY"))
        self.assertFalse(lut(self.items[0], "SKY"))
        self.assertEqual(out["clips"][1]["exposure_trim_stops"], 0.4)


# ------------------------------------------------------------------ grain "light" and the cameras of 0.3.7

class LightGrainCamerasTest(Folder):
    def test_every_camera_is_named_in_a_sentence(self):
        """dlogm and omlog400 come in through their maker's LUT and are not in colour.CAMERAS: the refusal still
        names them (it used to look them up there)."""
        for camera in ("dlogm", "omlog400", "slog3sg3", "log3g10", "slog3"):
            with self.assertRaises(CommandError) as caught:
                engine.validate_args({"grain": "light", "camera": camera})
            self.assertIn("`camera` is %s: there the grain goes in before CST IN" % K.label(camera),
                          str(caught.exception))
        a, b = G.FakeItem("DJI_0001.MP4", 0, 48, (1, 1, 1), 0), G.FakeItem("x.mov", 48, 96, (1, 1, 1), 0)
        said = engine._light_refused_clips([(1, a, "dlogm"), (2, b, None)])
        self.assertIn("clip 1 (DJI_0001.MP4) is DJI D-Log M and clip 2 (x.mov) has a camera NOLGIA cannot tell", said)

    def test_light_after_the_camera_read_takes_back_the_version_it_made(self):
        """A clip with a grade is measured for its camera in its new version; when "light" is then refused, that
        version is taken back and the clip's own is current again, as when the camera read asks."""
        graded = FusionItem("A_SLOG3.mov", 0, 48)
        graded.nodes = [{"label": "", "params": {drx.LUT_PATH: "Their look.cube"}, "on": True}]
        graded.props = {}
        with self.assertRaises(CommandError) as caught:
            self.grade([graded, FusionItem("B_take.mov", 48, 96, notes="Rec.709")], grain="light")
        self.assertIn("clip 1 (A_SLOG3.mov) is Sony S-Log3 / S-Gamut3.Cine", str(caught.exception))
        self.assertEqual((graded.versions, graded.current), (["Version 1"], "Version 1"))
        self.assertEqual(graded.fusion_calls, [])


# ------------------------------------------------------------------ the kind and its words

class KindTest(unittest.TestCase):
    def test_fx_takes_no_shot_settings(self):
        for given in ({"per_clip": {"1": {"exposure_trim": 0.3}}}, {"balance_trim": [0.1, 0, 0]}):
            with self.assertRaises(CommandError) as caught:
                engine.validate_args(dict(given, action="fx", fx="cst", place="cst_in"))
            self.assertIn("action \"fx\" puts one Resolve FX on a node and changes nothing else", str(caught.exception))

    def test_grade_scenes_reads_as_a_grade(self):
        self.assertEqual(progress.DOING["grade_scenes"], progress.DOING["grade"])
        self.assertEqual(progress.DONE["grade_scenes"], progress.DONE["grade"])
        self.assertEqual(progress.ASKS["grade_scenes"], progress.ASKS["grade"])

    def test_no_dashes_in_the_new_words(self):
        rows = [{"clip": 2, "name": "B.mov", "exposure_kept": {"why": why, "gap_stops": 1.4, "side": "under",
                                                               "from": "clip 1's", "skin_stops": 1.1, "key_stops": 0.2}}
                for why in ("another light", "the readings disagree")]
        hint = EH.hint(2, "B.mov", EH.MIDDLE_GRAY * 2 ** -4.2)
        for r in rows:
            for text in (engine._kept_and_named_say(2, "B.mov", r["exposure_kept"], hint), gradewin._kept_why(r)):
                for dash in ("\u2014", "\u2013", " - "):
                    self.assertNotIn(dash, text)
        self.assertNotIn(" - ", json.dumps(engine.SCENES_AND_REFERENCE))


if __name__ == "__main__":
    unittest.main()
