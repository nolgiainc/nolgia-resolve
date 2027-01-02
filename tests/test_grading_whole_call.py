# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The grade as one: the command kind `grade_scenes` (what NOLGIA's API sends a call with `scenes`, `per_clip`,
`balance_trim` or `grain`), and the whole call an agent sends for a timeline of three places under a film print look,
in one apply, run against the stand-in Resolve of test_grading with test_grading_grain's Fusion compositions."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)
import fake_resolve as fake
import test_grading as G
from test_grading_grain import FILM_GRAIN, FusionItem, changing, grain_tool
from test_grading_per_clip import lut, stops

from nolgia_resolve.core.commands import CAPABILITIES, Command, CommandError, validate
from nolgia_resolve.core.mainthread import Ticket
from nolgia_resolve.grading import drx, engine
from nolgia_resolve.ops import Ops
from nolgia_resolve.runtime import Controller

# The call an agent sends for a timeline with three places under a film print look: a dark forest (clips 1 and 2,
# hero 1), a sunlit snow field (clips 3 to 6, hero 5) and a low sun shot that is its own light (clip 7, left as shot),
# a close-up a third of a stop up, the snow hero's own sky, and the light grain.
WHOLE = {"action": "apply", "camera": "rec709", "lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
         "scenes": [{"clips": [1, 2], "match": 1}, {"clips": [3, 4, 5, 6], "match": 5},
                    {"clips": [7], "correct": False}],
         "per_clip": {"2": {"exposure_trim": 0.3}, "5": {"sky": {}}}, "grain": "light"}

# What the person reads before the Grade clips click, every line, in order.
APPROVAL = [
    "Clips: clips 1, 2, 3, 4, 5, 6, 7.",
    "Colour management: CST IN from the camera (Rec.709 (not log)) to DaVinci Wide Gamut / Intermediate, CST OUT to "
    "Rec.709, output gamma Gamma 2.4 (the default on Windows, where DaVinci Resolve runs).",
    "CST IN and CST OUT are DaVinci Resolve's own Color Space Transform, tone mapping DaVinci.",
    "If the LUT ends on a display picture (a print, or a camera LUT to Rec.709), CST OUT is NOLGIA's display DCTL, the "
    "transform it is taken back through.",
    "Correction: white balance and exposure measured from each clip, scene by scene, each scene on its own (3 "
    "scenes):",
    "Scene 1, clips 1 and 2: matched to clip 1, its hero.",
    "Scene 2, clips 3, 4, 5 and 6: matched to clip 5, its hero.",
    "Scene 3, clip 7: balance and exposure left as shot, as asked; the look and the other steps still apply.",
    "A clip whose white is too far off to trust is left as it was shot and named, for you to balance by eye.",
    "A clip whose level sits more than a stop from its hero's (with no hero, from the median of its scene's clips) is "
    "taken as shot in another light: its exposure is kept and named.",
    "Recipe: film print (the settings it fills: contrast, halation, the top of the range held, saturation against "
    "luma, saturation, vignette).",
    "Contrast 0.90, saturation 0.95.",
    "Under the look: saturation against luma, a -0.25 stop vignette, halation 0.15.",
    "A shot's own settings, in place of the ones above for that clip only:",
    "Clip 2: exposure trim +0.30 stop.",
    "Clip 5: its own sky gradient (-0.40 stop).",
    "If the LUT is a film print look (it takes Cineon log), Rec.709 clips come in with the top of the range held, so "
    "a clipped highlight cannot turn pure yellow under the print.",
    "Look: the LUT Rec709 Kodak 2383 D65 on this computer at 100% (NOLGIA points at your file and never copies it).",
    "Every step lands as labelled nodes you can adjust. Each clip gets a new color version, \"NOLGIA grade\"; your "
    "own grade stays in the clip's Versions menu.",
    "Grain: Fusion's own Film Grain at MasterStrength 0.0100 (light: the grain measured on a Rec.709 clip under a "
    "film print grade), in a Fusion composition named \"NOLGIA grain\" added to each clip; a clip that already has "
    "NOLGIA's gets the new strength, never a second one.",
    "The grain sits under the whole grade, not on a node (the Fusion page feeds the Color page), so the grade shapes "
    "it; node 14 GRAIN stays empty for grain you add by hand. It is on the clip, outside its color versions, so its "
    "other versions show it too.",
    "Last, unless the project is colour managed, it reads each clip's finished picture, every node on, against the "
    "scopes' table (shadows, highlights, clipping, skin) and names what sits outside it, for you to look at; that "
    "check changes nothing.",
    "The grading runs in DaVinci Resolve on this computer and costs no NOLGIA credits; the NOLGIA Agent turn that "
    "asked for it is billed as usual.",
]

# Argument names a person should not have to read where plain words do.
NAMES = ("per_clip", "balance_trim", "exposure_trim", "hold_top", "luma_sat", "hue_bands", "correct: false",
         "recipe_filled", "neutral_hero")


def timeline():
    """Seven Rec.709 clips in three lights, each with a camera's own small mistakes."""
    return [FusionItem("A_forest.mov", 0, 40, (0.92, 1.0, 1.08), -2.4),
            FusionItem("B_forest.mov", 40, 80, (1.0, 1.05, 0.96), -2.2),
            FusionItem("C_snow.mov", 80, 120, (0.95, 1.0, 1.06), 0.2),
            FusionItem("D_snow.mov", 120, 160, (1.04, 1.0, 0.97), -0.1),
            FusionItem("E_snow.mov", 160, 200, (1.0, 1.0, 1.0), 0.0),
            FusionItem("F_snow.mov", 200, 240, (0.97, 1.0, 1.03), 0.3),
            FusionItem("G_low_sun.mov", 240, 280, (1.15, 1.0, 0.8), -0.5)]


class StandIn(unittest.TestCase):
    """A LUT folder with Resolve's own Rec709 Kodak 2383 D65 (it takes Cineon log), as test_grading's UserLutsTest."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-whole-")
        self.cfg = tempfile.mkdtemp(prefix="nolgia-whole-cfg-")
        self.env = dict(os.environ)
        os.environ["NOLGIA_LUT_DIR"] = self.root
        os.environ["NOLGIA_CONFIG_DIR"] = self.cfg
        path = os.path.join(self.root, "Film Looks", "Rec709 Kodak 2383 D65.cube")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as handle:
            handle.write("# Resolve Film Look LUT\n#   Input: Cineon Log\nLUT_3D_SIZE 2\n" + "\n".join(
                "%d %d %d" % (r, g, b) for b in (0, 1) for g in (0, 1) for r in (0, 1)) + "\n")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.cfg, ignore_errors=True)

    def ops(self, items):
        ops = G.FakeOps(self.root, items)
        ops.lut_folder = lambda: os.path.join(self.root, "NOLGIA")
        ops.log = lambda message: None
        return ops


# ------------------------------------------------------------------ the kind

class GradeScenesKindTest(StandIn):
    def test_the_kind_is_listed(self):
        self.assertIn("grade_scenes", CAPABILITIES)  # NOLGIA's API sends such a call only to a plugin with this kind
        self.assertEqual([k for k in CAPABILITIES if k.startswith("grade")],
                         ["grade", "grade_lut", "grade_fx", "grade_ref", "grade_scenes"])
        self.assertTrue(callable(getattr(Ops, "do_grade_scenes", None)))

    def test_every_grade_kind_reads_every_field(self):
        args = validate("grade_scenes", WHOLE)
        self.assertEqual((args["lut"], args["recipe"], args["camera"], args["grain"]),
                         ("Rec709 Kodak 2383 D65", "film print", "rec709", {"mode": "light", "strength": 0.01}))
        self.assertEqual([(s["clips"], s["match"], s["correct"]) for s in args["scenes"]],
                         [([1, 2], 1, None), ([3, 4, 5, 6], 5, None), ([7], None, False)])
        self.assertEqual(sorted(args["per_clip"]), [2, 5])
        self.assertEqual(args["per_clip"][2], {"exposure_trim": 0.3})
        self.assertEqual(args["clips"], [1, 2, 3, 4, 5, 6, 7])
        # grade and grade_lut read the same fields the same way (a person's own agent may send them there).
        for kind in ("grade", "grade_lut"):
            self.assertEqual(validate(kind, WHOLE), args, kind)
        self.assertEqual(validate("grade_scenes", {"balance_trim": [0.02, 0, -0.02]})["balance_trim"],
                         (0.02, 0.0, -0.02))
        # And a plain grade still goes through grade_scenes as it does through grade.
        self.assertEqual(validate("grade_scenes", {"match": 3}), validate("grade", {"match": 3}))

    def test_a_grade_scenes_command_is_asked_and_run_as_grade(self):
        tmp = tempfile.mkdtemp(prefix="nolgia-kind-")
        self.addCleanup(shutil.rmtree, tmp, True)
        controller = Controller(fake.sample(), env={"NOLGIA_CONFIG_DIR": tmp, "NOLGIA_KEEPER": "0"}, log=lambda m: None)
        asked, ran = {}, {}
        for kind in ("grade", "grade_lut", "grade_scenes"):
            command = Command({"id": "cmd-" + kind, "kind": kind, "args": validate(kind, WHOLE), "timeout_seconds": 60,
                               "caller": "NOLGIA Agent"})
            ticket = Ticket(command)
            with mock.patch.object(controller.ops, "grade_approval", wraps=controller.ops.grade_approval) as approval:
                request = controller._needs_approval(ticket)
            approval.assert_called_once_with(command)
            self.assertEqual(request.approve_label, "Grade clips")  # the same window and the same click
            asked[kind] = (request.title, request.lines, request.headless_error)
            with mock.patch.object(engine.Grader, "run", autospec=True, return_value={"graded": kind}) as run:
                ok, result, error = controller._run_ticket(ticket)
            self.assertEqual((ok, result, error), (True, {"graded": kind}, None))
            ran[kind] = run.call_args[0][1]  # (grader, args): the engine gets the call's every field
        self.assertEqual(asked["grade_scenes"], asked["grade"])
        self.assertEqual(asked["grade_lut"], asked["grade"])
        self.assertEqual(ran["grade_scenes"], validate("grade", WHOLE))
        self.assertEqual(ran["grade_lut"], ran["grade_scenes"])
        self.assertEqual(ran["grade"], ran["grade_scenes"])
        for key in ("lut", "scenes", "per_clip", "grain", "recipe"):
            self.assertTrue(ran["grade_scenes"].get(key), key)

    def test_a_grade_scenes_command_reaches_the_engine(self):
        items = timeline()
        ops = self.ops(items)
        args = validate("grade_scenes", WHOLE)
        result = Ops.do_grade_scenes(ops, args, None, None)
        self.assertEqual(result["lut"]["name"], "Rec709 Kodak 2383 D65")
        self.assertEqual([s["clips"] for s in result["scenes"]], [[1, 2], [3, 4, 5, 6], [7]])
        self.assertEqual(result["steps"]["per_clip"], [2, 5])
        self.assertEqual(result["grain"]["added"], [1, 2, 3, 4, 5, 6, 7])

    def test_an_unknown_kind_is_still_refused(self):
        with self.assertRaises(CommandError) as caught:
            validate("grade_everything", WHOLE)
        self.assertEqual(str(caught.exception),
                         "This NOLGIA plugin for DaVinci Resolve cannot do \"grade_everything\". It can do: info, run, "
                         "preview, import_asset, export, save, open, dit, grade, grade_lut, grade_fx, grade_ref, "
                         "grade_scenes, sync, transcribe, subtitles, scene_cuts. Updating the plugin may add it.")
        tmp = tempfile.mkdtemp(prefix="nolgia-kind-")
        self.addCleanup(shutil.rmtree, tmp, True)
        controller = Controller(fake.sample(), env={"NOLGIA_CONFIG_DIR": tmp, "NOLGIA_KEEPER": "0"}, log=lambda m: None)
        ticket = Ticket(Command({"id": "cmd-x", "kind": "grade_everything", "args": WHOLE, "timeout_seconds": 60}))
        self.assertIsNone(controller._needs_approval(ticket))
        self.assertEqual(controller._run_ticket(ticket), (False, None, "This plugin cannot do grade_everything."))


# ------------------------------------------------------------------ the whole call

class WholeCallTest(StandIn):
    def grade(self, call, items=None):
        items = items if items is not None else timeline()
        return engine.Grader(self.ops(items)).run(validate("grade_scenes", call)), items

    def test_what_the_person_reads_before_the_click(self):
        G.as_if_on(self, "win32")  # CST OUT's output gamma follows the system DaVinci Resolve runs on
        items = timeline()
        ops = self.ops(items)

        class Asked(object):
            caller_label = "NOLGIA Agent"
            args = validate("grade_scenes", WHOLE)
        request = Ops.grade_approval(ops, Asked())
        self.assertEqual(request.title, "NOLGIA Agent wants to grade clips in DaVinci Resolve")
        self.assertEqual(request.approve_label, "Grade clips")
        self.assertEqual(request.lines, APPROVAL)
        for item in items:  # the clips' compositions were read, and nothing changed
            self.assertIn("GetFusionCompCount", item.fusion_calls)
            self.assertEqual(changing(item), [])
            self.assertEqual(item.versions, ["Version 1"])
        for line in request.lines:
            for name in NAMES:
                self.assertNotIn(name, line)

    def test_one_apply_grades_the_three_places(self):
        result, items = self.grade(WHOLE)
        plain, plain_items = self.grade(dict(WHOLE, per_clip=None, grain=None))
        rows = {c["clip"]: c for c in result["clips"]}
        plain_rows = {c["clip"]: c for c in plain["clips"]}
        # The correction is measured without the trims and before the grain: the same as the call without them.
        for n in range(1, 8):
            for key in ("balance_stops", "exposure_stops", "matched_on", "measured", "residual_after_first_pass",
                        "second_pass", "left_as_shot", "exposure_kept", "scene", "hero"):
                self.assertEqual(rows[n].get(key), plain_rows[n].get(key), (n, key))
        # Each scene's clips are matched to its own hero; the third scene is left as shot and not measured.
        self.assertEqual([(r["clip"], r["scene"], r.get("hero")) for r in result["clips"]],
                         [(1, 1, 1), (2, 1, 1), (3, 2, 5), (4, 2, 5), (5, 2, 5), (6, 2, 5), (7, 3, None)])
        for hero in (1, 5):
            self.assertEqual((rows[hero]["balance_stops"], rows[hero]["exposure_stops"]), ([0.0, 0.0, 0.0], 0.0))
        for n in (2, 3, 4, 6):
            self.assertNotEqual(rows[n]["balance_stops"], [0.0, 0.0, 0.0], n)
            self.assertLess(abs(rows[n]["exposure_stops"]), 1.0, n)
            self.assertIn("residual_after_first_pass", rows[n])  # checked after the first pass, on its scene's hero
        self.assertEqual((rows[7]["balance_stops"], rows[7]["exposure_stops"]), ([0.0, 0.0, 0.0], 0.0))
        self.assertNotIn("measured", rows[7])
        self.assertFalse(any(e[0] == "export" and not e[1] for e in items[6].events))  # nothing measured on clip 7
        self.assertEqual(result["scenes"], [
            {"scene": 1, "clips": [1, 2], "hero": 1, "correct": True, "matched": 1, "kept": 0, "left_as_shot": 0},
            {"scene": 2, "clips": [3, 4, 5, 6], "hero": 5, "correct": True, "matched": 3, "kept": 0, "left_as_shot": 0},
            {"scene": 3, "clips": [7], "hero": None, "correct": False, "matched": 0, "kept": 0, "left_as_shot": 0}])
        self.assertIsNone(result["hero"])
        self.assertFalse({"left_as_shot", "exposure_kept", "note", "warning"} & set(result))

        # Each clip's nodes and trims.
        film = {"LUMA SAT", "VIGNETTE", "HALATION"}  # the recipe's steps, on every clip
        for n, item in zip(range(1, 8), items):
            self.assertEqual(item.versions, ["Version 1", "NOLGIA grade"])
            self.assertEqual([x["label"] for x in item.nodes], list(engine.LABELS), n)
            self.assertTrue(all(x["on"] for x in item.nodes), n)
            self.assertEqual(lut(item, "CST IN"), "NOLGIA Grade\\CST IN\\Rec.709 top held (NOLGIA display).dctl")
            trim = 0.3 if n == 2 else 0.0
            for got, want in zip(stops(item, "BALANCE"), rows[n]["balance_stops"]):
                self.assertAlmostEqual(got, want, delta=6e-4, msg=n)
            for got in stops(item, "EXPOSURE"):
                self.assertAlmostEqual(got, rows[n]["exposure_stops"] + trim, delta=6e-4, msg=n)
            self.assertAlmostEqual(G.node(item, "CONTRAST")["params"][drx.CONTRAST], 0.9, places=6)
            self.assertAlmostEqual(G.node(item, "SAT")["params"][drx.SATURATION], 0.95, places=6)
            for label in film:
                self.assertEqual(lut(item, label), lut(items[0], label))
                self.assertTrue(lut(item, label).endswith(".dctl"), (n, label))
            self.assertTrue(lut(item, "SKIN").endswith(".dctl"), n)
            self.assertEqual(G.node(item, "HUE")["params"], {})
            self.assertEqual(G.node(item, "GRAIN")["params"], {})  # node 12 stays empty: the grain is Fusion's
            self.assertTrue(lut(item, "LOOK").endswith("Rec709 Kodak 2383 D65 100%.dctl"), n)
            if n == 5:
                self.assertTrue(lut(item, "SKY").startswith("NOLGIA Grade\\Steps\\Sky "), lut(item, "SKY"))
            else:
                self.assertEqual(G.node(item, "SKY")["params"], {}, n)
            self.assertEqual(rows[n]["steps_on"], ["LUMA SAT", "VIGNETTE", "SKY", "HALATION"] if n == 5
                             else ["LUMA SAT", "VIGNETTE", "HALATION"])
            self.assertEqual(rows[n].get("exposure_trim_stops"), 0.3 if n == 2 else None)
            self.assertNotIn("balance_trim_stops", rows[n])
            # The grain on every graded clip, made after every node is set; the finished picture read last.
            self.assertEqual([name for name, _ in item.comps], [engine.GRAIN_COMP])
            self.assertEqual(grain_tool(item).inputs, dict(FILM_GRAIN, MasterStrength=0.01))
            self.assertEqual(rows[n]["grain"]["done"], "added")
            names = [e[0] for e in item.events]
            added = names.index("AddFusionComp")
            self.assertLess(max(i for i, e in enumerate(names) if e == "ApplyGradeFromDRX"), added)
            self.assertLess(max([i for i, e in enumerate(item.events) if e == ("export", False)] or [-1]), added)
            self.assertLess(added, item.events.index(("export", True)))
            self.assertTrue(rows[n]["finished_picture"]["read"], n)
        self.assertIn("correct was off", rows[7]["finished_picture"]["rows"]["skin"]["why"])

        # The answer.
        self.assertEqual(result["steps"], {"on": ["LUMA SAT", "VIGNETTE", "SKY", "HALATION"], "held_top": True,
                                           "exposure_trim_stops": 0.0, "per_clip": [2, 5]})
        grain = result["grain"]
        self.assertEqual((grain["asked"], grain["strength"], grain["added"], grain["updated"], grain["left"],
                          grain["failed"]), ("light", 0.01, [1, 2, 3, 4, 5, 6, 7], [], [], []))
        self.assertEqual(grain["say"], "Fusion's own Film Grain at MasterStrength 0.0100 is on clips 1, 2, 3, 4, 5, 6 "
                                       "and 7, under the grade. " + engine.GRAIN_WEB)
        self.assertEqual(result["recipe"], {"name": "film print", "filled": ["contrast", "halation", "hold_top",
                                                                             "luma_sat", "saturation", "vignette"],
                                            "grain": "not filled by the recipe; given with the grade: MasterStrength "
                                                     "0.0100"})
        finished = result["finished_picture"]
        self.assertTrue({"outside", "unread", "say", "table"} <= set(finished))
        self.assertEqual(finished["unread"], [])
        self.assertEqual(result["lut"]["name"], "Rec709 Kodak 2383 D65")
        for said in [grain["say"], finished["say"]]:
            for name in NAMES:
                self.assertNotIn(name, said)
        json.dumps(result)

    def test_grain_with_per_clip_alone_and_with_scenes_alone(self):
        """Either one with the grain: every clip gets it, and the nodes are the nodes of the same call without it."""
        log = [FusionItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8), FusionItem("B_SLOG3.mov", 48, 96),
               FusionItem("C_SLOG3.mov", 96, 144, (1.0, 1.12, 0.97), 0.5)]
        for call, items in (({"camera": "slog3", "match": 2, "grain": 0.006,
                              "per_clip": {"1": {"exposure_trim": -0.2}, "3": {"balance_trim": [0.03, 0, -0.03]}}},
                             log),
                            ({"camera": "rec709", "grain": "light", "look": "kodak-2383-print",
                              "scenes": [{"clips": [1, 2], "match": 2}, {"clips": [3], "correct": False}]},
                             [FusionItem(i.name, i.start, i.end, i.gains, i.stops) for i in log])):
            result, _ = self.grade(call, items)
            plain, plain_items = self.grade(dict(call, grain=None),
                                             [FusionItem(i.name, i.start, i.end, i.gains, i.stops) for i in items])
            self.assertEqual(result["grain"]["added"], [1, 2, 3], call)
            for item, plain_item in zip(items, plain_items):
                self.assertEqual(item.nodes, plain_item.nodes, call)
                self.assertEqual(grain_tool(item).inputs["MasterStrength"], call["grain"] if call["grain"] != "light"
                                 else engine.GRAIN_LIGHT)
                self.assertEqual(plain_item.comps, [])


# ------------------------------------------------------------------ the copy

class CopyTest(unittest.TestCase):
    def test_skin_alone_says_shows_a_face(self):
        alone = lambda n: {"clip": n, "exposure_kept": {"why": engine.SKIN_ALONE[len("exposure kept: "):],
                                                        "from": "clip 1's", "skin_stops": 0.4}}
        self.assertIn("If clip 2 shows a face, exposure: \"match\" takes its skin reading all the same (at most 2 "
                      "stops); or set it by eye on 03 EXPOSURE.", engine._exposure_kept_say([alone(2)]))
        self.assertIn("If clips 2 and 3 show a face, exposure: \"match\" takes their skin reading all the same (at "
                      "most 2 stops); or set them by eye on 03 EXPOSURE.",
                      engine._exposure_kept_say([alone(2), alone(3)]))

    def test_the_recipe_says_what_it_fills_in_words(self):
        lines = engine.describe(engine.validate_args({"lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
                                                      "contrast": 1.0}))[1]
        self.assertIn("Recipe: film print (the settings it fills: halation, the top of the range held, saturation "
                      "against luma, saturation, vignette).", lines)
        self.assertEqual(engine.validate_args({"lut": "x", "recipe": "film print"})["recipe_filled"],
                         ["contrast", "halation", "hold_top", "luma_sat", "saturation", "vignette"])  # the names stay


if __name__ == "__main__":
    unittest.main()
