# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""`grain` on the grade: Fusion's own Film Grain in a Fusion composition on each clip, under the grade, run against
the stand-in Resolve of test_grading with stand-ins for Resolve's Fusion compositions, tools and inputs. An old call,
without `grain`, is unchanged and makes no Fusion call."""

import copy
import json
import shutil
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import test_grading as G

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import drx, engine
from nolgia_resolve.grading import steps as T

# Fusion's Film Grain as Resolve Studio 21.1.1 read it back in the probe (the inputs the grade sets, and two it does
# not). `Strength` is not among them.
FILM_GRAIN = {"MasterStrength": 0.1, "MasterXSize": 1.0, "MasterYSize": 1.0, "MasterRoughness": 0.15,
              "MasterOffset": 0.01, "Monochrome": 1.0, "LogProcessing": 1.0, "TimeLockSeed": 0.0}


class FakeInput(object):
    def __init__(self, tool):
        self.tool = tool
        self.source = None

    def ConnectTo(self, output):
        if "ConnectTo" in self.tool.comp.item.fail:
            return False
        self.source = output
        return True


class FakeOutput(object):
    def __init__(self, tool):
        self.tool = tool


class FakeTool(object):
    def __init__(self, comp, reg_id, name, inputs=None):
        self.comp, self.reg_id, self.Name = comp, reg_id, name
        self.inputs = dict(inputs or {})
        self.passed = False
        self.Input, self.Output = FakeInput(self), FakeOutput(self)

    def GetAttrs(self):
        return {"TOOLS_RegID": self.reg_id, "TOOLS_Name": self.Name, "TOOLB_PassThrough": self.passed}

    def SetAttrs(self, attrs):
        self.comp.item.events.append(("SetAttrs", self.Name, dict(attrs)))
        if "TOOLS_Name" in attrs:
            self.Name = attrs["TOOLS_Name"]
        if "TOOLB_PassThrough" in attrs and "PassThrough" not in self.comp.item.fail:
            self.passed = bool(attrs["TOOLB_PassThrough"])
        return True

    def SetInput(self, key, value):
        self.comp.item.events.append(("SetInput", self.Name, key, value))
        if "SetInput" in self.comp.item.fail:
            raise RuntimeError("Fusion is busy")
        if key in self.inputs and key not in self.comp.item.ignore:  # Fusion takes an unknown input and does nothing
            self.inputs[key] = value
        return None

    def GetInput(self, key):
        return self.inputs.get(key)


class FakeComp(object):
    def __init__(self, item, extra=()):
        self.item = item
        self.tools = [FakeTool(self, "MediaIn", "MediaIn1"), FakeTool(self, "MediaOut", "MediaOut1")]
        self.tools[1].Input.source = self.tools[0].Output
        for reg_id, name in extra:
            self.tools.append(FakeTool(self, reg_id, name))
        self.locks = 0

    def Lock(self):
        if "Lock" in self.item.fail:
            raise RuntimeError("the composition is open in another window")
        self.locks += 1

    def Unlock(self):
        self.locks -= 1

    def AddTool(self, reg_id, x, y):
        self.item.events.append(("AddTool", reg_id, x, y))
        if "AddTool" in self.item.fail:
            return None
        tool = FakeTool(self, reg_id, reg_id + "1", FILM_GRAIN if reg_id == "FilmGrain" else {})
        self.tools.append(tool)
        return tool

    def FindTool(self, name):
        return next((t for t in self.tools if t.Name == name), None)

    def GetToolList(self, selected):
        return dict((float(i), t) for i, t in enumerate(self.tools, start=1))

    def tool_names(self):
        return sorted("%s:%s" % (t.reg_id, t.Name) for t in self.tools)


class FusionItem(G.FakeItem):
    """A timeline item with Fusion compositions: [name, composition] in Resolve's order."""

    def __init__(self, name, start, end, gains=(1.0, 1.0, 1.0), stops=0.0, notes=None):
        G.FakeItem.__init__(self, name, start, end, gains, stops)
        self.comps = []
        self.notes = notes          # the clip's Gamma Notes, for the camera found by itself
        self.fail = set()           # Fusion calls that fail on this clip
        self.ignore = set()         # inputs Fusion takes and does not change (a read-back that differs)
        self.fusion_calls = []

    def GetMediaPoolItem(self):
        media = G.FakeMediaItem(self.name)
        if self.notes:
            props = media.GetClipProperty()
            props["Gamma Notes"] = self.notes
            media.GetClipProperty = lambda key=None: props
        return media

    def _called(self, name):
        self.fusion_calls.append(name)
        self.events.append((name,))

    def GetFusionCompCount(self):
        self._called("GetFusionCompCount")
        return len(self.comps)

    def GetFusionCompNameList(self):
        self._called("GetFusionCompNameList")
        return [name for name, _ in self.comps]

    def GetFusionCompByName(self, name):
        self._called("GetFusionCompByName")
        return next((comp for n, comp in self.comps if n == name), None)

    def AddFusionComp(self):
        self._called("AddFusionComp")
        if "AddFusionComp" in self.fail:
            return None
        comp = FakeComp(self)
        self.comps.append(["Composition %d" % (len(self.comps) + 1), comp])
        return comp

    def RenameFusionCompByName(self, old, new):
        self._called("RenameFusionCompByName")
        if "Rename" in self.fail:
            return False
        for entry in self.comps:
            if entry[0] == old:
                entry[0] = new
                return True
        return False

    def DeleteFusionCompByName(self, name):
        self._called("DeleteFusionCompByName")
        if "Delete" in self.fail:
            return False
        before = len(self.comps)
        self.comps = [entry for entry in self.comps if entry[0] != name]
        return len(self.comps) < before

    def own_comp(self, name="Composition 1", extra=(("Blur", "Blur1"),)):
        """A composition the person made."""
        comp = FakeComp(self, extra)
        self.comps.append([name, comp])
        return comp

    def comp(self, name):
        return next((comp for n, comp in self.comps if n == name), None)


def grain_tool(item):
    return item.comp(engine.GRAIN_COMP).FindTool(engine.GRAIN_TOOL)


def changing(item):
    """The Fusion calls on a clip that change something."""
    return [c for c in item.fusion_calls if c in ("AddFusionComp", "RenameFusionCompByName", "DeleteFusionCompByName")]


class GrainArgsTest(unittest.TestCase):
    def refusal(self, args):
        with self.assertRaises(CommandError) as caught:
            engine.validate_args(args)
        return str(caught.exception)

    def test_not_given_is_none(self):
        for args in ({}, {"grain": None}, {"grain": ""}):
            self.assertIsNone(engine.validate_args(args)["grain"], args)

    def test_light_a_number_and_off(self):
        self.assertEqual(engine.validate_args({"grain": "light"})["grain"], {"mode": "light", "strength": 0.01})
        self.assertEqual(engine.validate_args({"grain": " Light "})["grain"]["mode"], "light")
        self.assertEqual(engine.validate_args({"grain": "light", "camera": "rec709"})["grain"]["strength"],
                         engine.GRAIN_LIGHT)
        for value, strength in ((0.002, 0.002), (0.05, 0.05), ("0.012", 0.012), (0.0075, 0.0075)):
            self.assertEqual(engine.validate_args({"grain": value})["grain"], {"mode": "number", "strength": strength})
        for value in (False, 0, 0.0, "off", "none", "0"):
            self.assertEqual(engine.validate_args({"grain": value})["grain"], {"mode": "off"}, value)

    def test_bounds_and_bad_values(self):
        bounds = "`grain` must be from 0.002 to 0.05 (Fusion's MasterStrength; \"light\" is 0.0100)."
        for value in (0.0019, 0.051, 0.1, 1, -0.01, float("nan"), float("inf"), "0.2"):
            self.assertEqual(self.refusal({"grain": value}), bounds, value)
        for value in (True, "heavy", {"amount": 0.003}, [0.01], "light please"):
            self.assertEqual(self.refusal({"grain": value}), engine.GRAIN_SHAPE, value)
        self.assertIn("\"light\"", engine.GRAIN_SHAPE)
        self.assertIn("false (NOLGIA's grain taken off)", engine.GRAIN_SHAPE)

    def test_only_with_apply(self):
        for action in ("look", "inspect", "looks"):
            args = {"action": action, "grain": "light", "look": "none"}
            self.assertEqual(self.refusal(args), "`grain` goes with action \"apply\": it is made on each clip the "
                                                 "grade grades.")
            # As before: a false grain elsewhere is nothing.
            self.assertIsNone(engine.validate_args(dict(args, grain=False))["grain"])
            self.assertIsNone(engine.validate_args(dict(args, grain=0))["grain"])

    def test_light_is_refused_for_a_log_camera_given(self):
        said = self.refusal({"grain": "light", "camera": "slog3"})
        self.assertEqual(said, "`grain: \"light\"` is measured on Rec.709 clips only, and `camera` is Sony S-Log3 / "
                               "S-Gamut3.Cine: there the grain goes in before CST IN, which enlarges it by an amount "
                               "nobody has measured, so give `grain` a number instead (Fusion's MasterStrength, 0.002 "
                               "to 0.05; start below light's 0.0100, at 0.005 for example) and judge it at full size.")
        self.assertEqual(said.count(". "), 0)  # one sentence
        # A number is always allowed.
        self.assertEqual(engine.validate_args({"grain": 0.005, "camera": "slog3"})["grain"]["strength"], 0.005)


class GrainDescribeTest(unittest.TestCase):
    def lines(self, args, fusion=None):
        return engine.describe(engine.validate_args(args), fusion=fusion)[1]

    def test_light(self):
        lines = self.lines({"grain": "light", "camera": "rec709"})
        self.assertIn("Grain: Fusion's own Film Grain at MasterStrength 0.0100 (light: the grain measured on a Rec.709 "
                      "clip under a film print grade), in a Fusion composition named \"NOLGIA grain\" added to each "
                      "clip; a clip that already has NOLGIA's gets the new strength, never a second one.", lines)
        self.assertIn(engine.GRAIN_UNDER + " It is on the clip, outside its color versions, so its other versions show "
                      "it too.", lines)
        self.assertNotIn(engine.GRAIN_LOG, lines)
        self.assertIn("A clip that already has a Fusion composition of its own is left exactly as it is, with no "
                      "grain, and the answer names it.", lines)
        # The grain lines sit after the nodes' line and before the finished picture's.
        text = "\n".join(lines)
        self.assertLess(text.index("labelled nodes you can adjust"), text.index("Grain: "))
        self.assertLess(text.index("Grain: "), text.index("finished picture"))

    def test_a_number_says_how_it_reads_on_a_log_clip(self):
        lines = self.lines({"grain": 0.006, "camera": "slog3"})
        self.assertIn("MasterStrength 0.0060 (the strength asked for)", next(l for l in lines if l.startswith("Grain: ")))
        self.assertIn(engine.GRAIN_LOG, lines)
        self.assertIn("under the whole grade", " ".join(lines))

    def test_the_clips_left_by_number(self):
        fusion = {"ours": [3], "theirs": {2: ["Composition 1"], 3: ["Sky fix"]}, "unread": [5]}
        lines = self.lines({"grain": "light", "camera": "rec709"}, fusion)
        self.assertIn("Clip 2 already has a Fusion composition of its own (\"Composition 1\"): it is left exactly as "
                      "it is, with no grain.", lines)
        self.assertIn("Clip 3 has a Fusion composition of its own (\"Sky fix\") beside NOLGIA's: both are left "
                      "exactly as they are.", lines)
        self.assertIn("The Fusion compositions of clip 5 could not be read before the click: a composition of the "
                      "clip's own found there is left exactly as it is, and the answer says so.", lines)
        self.assertFalse(any("answer names it" in l for l in lines))
        many = self.lines({"grain": 0.01}, {"ours": [], "theirs": dict((n, ["C"]) for n in range(1, 13)), "unread": []})
        self.assertIn("Clips 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11 and 12 already have Fusion compositions of their own: "
                      "they are left exactly as they are, with no grain.", many)

    def test_off(self):
        off = "Grain: off. NOLGIA's own grain composition (\"NOLGIA grain\") is taken off each clip that has one; " \
              "any other Fusion composition is left exactly as it is."
        self.assertIn(off, self.lines({"grain": False}))
        self.assertIn("Clips 1 and 3 have it.", self.lines({"grain": False}, {"ours": [1, 3], "theirs": {}, "unread": []}))
        self.assertIn("None of these clips has it, so nothing changes.",
                      self.lines({"grain": 0}, {"ours": [], "theirs": {2: ["C"]}, "unread": []}))
        self.assertNotIn("None of these clips has it, so nothing changes.",
                         self.lines({"grain": 0}, {"ours": [], "theirs": {}, "unread": [2]}))

    def test_one_click_covers_it(self):
        title, lines = engine.describe(engine.validate_args({"grain": "light"}))
        self.assertEqual(title, "NOLGIA Agent wants to grade clips in DaVinci Resolve")
        for line in lines:  # no second approval asked for, and no guessed pronoun
            self.assertNotIn("approve", line.lower())
            for word in (" he ", " she ", " his ", " her "):
                self.assertNotIn(word, " %s " % line.lower())


class GrainGradeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-grain-")
        self.items = [FusionItem("A_take.mov", 0, 48), FusionItem("B_take.mov", 48, 96),
                      FusionItem("C_take.mov", 96, 144)]
        self.ops = G.FakeOps(self.root, self.items)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def grade(self, args, ops=None):
        return engine.Grader(ops or self.ops).run(engine.validate_args(args))

    LIGHT = {"grain": "light", "camera": "rec709", "correct": False, "skin": False}

    def assertOurs(self, item, strength):
        self.assertEqual([name for name, _ in item.comps], ["NOLGIA grain"])
        comp = item.comp("NOLGIA grain")
        self.assertEqual(comp.tool_names(), ["FilmGrain:NolgiaGrain", "MediaIn:MediaIn1", "MediaOut:MediaOut1"])
        grain, media_in, media_out = comp.FindTool("NolgiaGrain"), comp.FindTool("MediaIn1"), comp.FindTool("MediaOut1")
        self.assertIs(grain.Input.source, media_in.Output)  # MediaIn1 -> grain -> MediaOut1
        self.assertIs(media_out.Input.source, grain.Output)
        self.assertEqual(comp.locks, 0)
        self.assertFalse(grain.passed)
        self.assertEqual(grain.inputs, dict(FILM_GRAIN, MasterStrength=strength))

    # .............................................................. an old call is unchanged

    OLD_CALLS = (
        {"match": 3, "look": "kodak-2383-print-warm", "strength": 0.6, "camera": "slog3"},
        {"camera": "rec709", "correct": False, "skin": False, "exposure_trim": -0.2, "vignette": -0.25},
        {"camera": "slog3", "exposure": "even", "trust_white": [1], "halation": 0.15},
    )

    def test_an_old_call_writes_the_same_nodes_and_answer_and_makes_no_fusion_call(self):
        for call in self.OLD_CALLS:
            answers, trees, texts = [], [], []
            for extra in ({}, {"grain": None}, {"grain": ""}):
                items = [FusionItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                         FusionItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                         FusionItem("C_SLOG3.mov", 96, 144)]
                items[1].own_comp()
                result = self.grade(dict(call, **extra), G.FakeOps(self.root, items))
                result.pop("seconds")
                answers.append(result)
                trees.append([i.nodes for i in items])
                texts.append(engine.describe(engine.validate_args(dict(call, **extra))))
                for item in items:
                    self.assertEqual(item.fusion_calls, [], call)  # not even a read
                self.assertNotIn("grain", result)
                for clip in result["clips"]:
                    self.assertNotIn("grain", clip)
            for other in answers[1:]:
                self.assertEqual(other, answers[0], call)
            for other in trees[1:]:
                self.assertEqual(other, trees[0], call)
            for other in texts[1:]:
                self.assertEqual(other, texts[0], call)
            self.assertFalse(any("Grain" in line for line in texts[0][1]), call)

    def test_no_grain_given_leaves_nolgias_grain_as_it_is(self):
        self.grade(self.LIGHT)
        before = [copy.deepcopy(grain_tool(item).inputs) for item in self.items]
        for item in self.items:
            del item.fusion_calls[:]
        result = self.grade({"camera": "rec709", "correct": False, "skin": False})
        self.assertNotIn("grain", result)
        for item, inputs in zip(self.items, before):
            self.assertEqual(item.fusion_calls, [])
            self.assertEqual(grain_tool(item).inputs, inputs)
            self.assertOurs(item, 0.01)

    # .............................................................. light, a number

    def test_light_on_rec709(self):
        result = self.grade(dict(self.LIGHT, look="kodak-2383-print"))
        for item, clip in zip(self.items, result["clips"]):
            self.assertOurs(item, 0.01)
            self.assertEqual(clip["grain"], {"done": "added", "composition": "NOLGIA grain", "strength": 0.01,
                                             "passed_through": False,
                                             "inputs": {"MasterStrength": 0.01, "MasterXSize": 1.0,
                                                        "MasterRoughness": 0.15, "MasterOffset": 0.01,
                                                        "Monochrome": 1.0, "LogProcessing": 1.0}})
            self.assertEqual(G.node(item, "GRAIN")["params"], {})  # node 12 stays empty
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            # The grain is added after every node is set, and the finished picture is read after it.
            names = [e[0] for e in item.events]
            self.assertLess(max(i for i, e in enumerate(names) if e == "ApplyGradeFromDRX"), names.index("AddFusionComp"))
            self.assertLess(names.index("AddFusionComp"), names.index("export"))
            self.assertEqual(item.events[names.index("AddTool")], ("AddTool", "FilmGrain", -32768, -32768))
        summary = result["grain"]
        self.assertEqual((summary["asked"], summary["strength"], summary["added"], summary["updated"],
                          summary["left"], summary["failed"]), ("light", 0.01, [1, 2, 3], [], [], []))
        self.assertEqual(summary["say"], "Fusion's own Film Grain at MasterStrength 0.0100 is on clips 1, 2 and 3, "
                                         "under the grade. " + engine.GRAIN_WEB)
        self.assertIn("under the whole grade", summary["how"])
        self.assertEqual(summary["grain_node"], T.GRAIN_REFUSED)
        json.dumps(result)

    def test_light_with_the_camera_found_by_itself(self):
        for item in self.items:
            item.notes = "Rec.709"
        result = self.grade({"grain": "light", "correct": False})
        self.assertEqual([c["camera"] for c in result["clips"]], ["rec709"] * 3)
        self.assertEqual(result["grain"]["added"], [1, 2, 3])

    def test_a_number_on_a_log_clip(self):
        items = [FusionItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8), FusionItem("C_SLOG3.mov", 48, 96)]
        result = self.grade({"grain": 0.006, "match": 2}, G.FakeOps(self.root, items))
        for item in items:
            self.assertOurs(item, 0.006)
        self.assertEqual(result["grain"]["asked"], "number")
        self.assertIn(engine.GRAIN_LOG, result["grain"]["say"])
        self.assertEqual([c["grain"]["strength"] for c in result["clips"]], [0.006, 0.006])

    def test_the_correction_is_measured_before_the_grain(self):
        items = [FusionItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8), FusionItem("C_SLOG3.mov", 48, 96)]
        result = self.grade({"grain": 0.01, "match": 2}, G.FakeOps(self.root, items))
        plain = self.grade({"match": 2}, G.FakeOps(self.root, [FusionItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                                                                FusionItem("C_SLOG3.mov", 48, 96)]))
        for a, b in zip(result["clips"], plain["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"], a["nodes"]),
                             (b["balance_stops"], b["exposure_stops"], b["nodes"]))
        names = [e[0] for e in items[0].events]
        measured = [i for i, e in enumerate(items[0].events) if e == ("export", False)]
        self.assertTrue(measured)
        self.assertLess(max(measured), names.index("AddFusionComp"))

    # .............................................................. the log camera rule

    def test_light_is_refused_for_a_log_clip_before_anything_changes(self):
        items = [FusionItem("A_take.mov", 0, 48, notes="Rec.709"), FusionItem("B_SLOG3.mov", 48, 96),
                 FusionItem("C_LOGC4.mov", 96, 144)]
        with self.assertRaises(CommandError) as caught:  # the cameras said, as the camera read asks for them
            self.grade({"grain": "light", "cameras": {"2": "slog3", "3": "logc4"}}, G.FakeOps(self.root, items))
        self.assertEqual(str(caught.exception),
                         "`grain: \"light\"` is measured on Rec.709 clips only, and clip 2 (B_SLOG3.mov) is Sony "
                         "S-Log3 / S-Gamut3.Cine and clip 3 (C_LOGC4.mov) is ARRI LogC4 / ARRI Wide Gamut 4: there the "
                         "grain goes in before CST IN, which enlarges it by an amount nobody has measured, so give "
                         "`grain` a number instead (Fusion's MasterStrength, 0.002 to 0.05; start below light's "
                         "0.0100, at 0.005 for example) and judge it at full size.")
        for item in items:
            self.assertEqual(item.versions, ["Version 1"])
            self.assertEqual(item.fusion_calls, [])

    def test_light_needs_a_known_rec709_clip_in_a_colour_managed_project(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        with self.assertRaises(CommandError) as caught:
            self.grade({"grain": "light", "clips": [2]})
        self.assertIn("clip 2 (B_take.mov) has a camera NOLGIA cannot tell", str(caught.exception))
        self.assertEqual(self.items[1].versions, ["Version 1"])
        result = self.grade({"grain": "light", "clips": [2], "camera": "rec709"})
        self.assertEqual(result["grain"]["added"], [2])

    # .............................................................. the person's own composition

    def test_a_composition_of_the_persons_own_is_left_exactly_as_it_is(self):
        theirs = self.items[1].own_comp()
        renamed = self.items[2].own_comp(engine.GRAIN_COMP)  # our name, but with a tool of the person's
        before = [(c.tool_names(), dict((t.Name, dict(t.inputs)) for t in c.tools)) for c in (theirs, renamed)]
        result = self.grade(self.LIGHT)
        self.assertOurs(self.items[0], 0.01)
        for item, comp, (tools, inputs) in ((self.items[1], theirs, before[0]), (self.items[2], renamed, before[1])):
            self.assertEqual(len(item.comps), 1)
            self.assertEqual((comp.tool_names(), dict((t.Name, t.inputs) for t in comp.tools)), (tools, inputs))
            self.assertEqual(changing(item), [])
            self.assertFalse([e for e in item.events if e[0] in ("SetInput", "SetAttrs", "AddTool")])
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[2]["grain"], {"done": "left as it is", "why": "the clip has a Fusion composition of its "
                                             "own", "theirs": ["Composition 1"]})
        self.assertEqual(clips[3]["grain"]["theirs"], ["NOLGIA grain"])
        self.assertEqual((result["grain"]["added"], result["grain"]["left"]), ([1], [2, 3]))
        self.assertIn("Clips 2 and 3 have a Fusion composition of their own, so they were left exactly as they are: "
                      "no grain was added there.", result["grain"]["say"])

    def test_the_approval_names_the_clips_left_before_the_click(self):
        from nolgia_resolve.ops import Ops

        class Command(object):
            caller_label = "NOLGIA Agent"

        self.items[1].own_comp()
        self.grade(dict(self.LIGHT, clips=[3]))
        for item in self.items:
            del item.fusion_calls[:]
        Command.args = engine.validate_args(dict(self.LIGHT))
        self.ops.log = lambda message: None
        request = Ops.grade_approval(self.ops, Command())
        self.assertEqual(request.approve_label, "Grade clips")
        self.assertIn("Clip 2 already has a Fusion composition of its own (\"Composition 1\"): it is left exactly as "
                      "it is, with no grain.", request.lines)
        for item in self.items:  # the reading before the click changes nothing
            self.assertEqual(changing(item), [])
        # Without grain, nothing is read before the click and the lines are the old ones.
        Command.args = engine.validate_args({"camera": "rec709"})
        for item in self.items:
            del item.fusion_calls[:]
        request = Ops.grade_approval(self.ops, Command())
        self.assertEqual(request.lines, engine.describe(Command.args)[1])
        self.assertEqual([item.fusion_calls for item in self.items], [[], [], []])
        # Off says which clips have NOLGIA's grain.
        Command.args = engine.validate_args({"grain": False, "camera": "rec709"})
        self.assertIn("Clip 3 has it.", Ops.grade_approval(self.ops, Command()).lines)

    # .............................................................. again, and off

    def test_a_second_grade_updates_and_never_adds_a_second(self):
        self.grade(self.LIGHT)
        grain_tool(self.items[0]).passed = True  # passed through by hand since
        result = self.grade(dict(self.LIGHT, grain=0.02))
        for item, clip in zip(self.items, result["clips"]):
            self.assertOurs(item, 0.02)
            self.assertEqual(item.fusion_calls.count("AddFusionComp"), 1)
            self.assertEqual((clip["grain"]["done"], clip["grain"]["strength"]), ("updated", 0.02))
        self.assertEqual((result["grain"]["added"], result["grain"]["updated"]), ([], [1, 2, 3]))

    def test_off_takes_nolgias_off_and_only_nolgias(self):
        self.grade(self.LIGHT)
        theirs = self.items[1].own_comp("Sky fix")  # the person's own, added beside ours since
        self.items[1].fusion_calls = []
        result = self.grade(dict(self.LIGHT, grain=False, clips=[2, 3]))
        self.assertOurs(self.items[0], 0.01)  # not graded by this call: left as it is
        self.assertEqual([[n for n, _ in item.comps] for item in self.items[1:]], [["Sky fix"], []])
        self.assertIs(self.items[1].comp("Sky fix"), theirs)
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[2]["grain"], {"done": "taken off", "compositions": ["NOLGIA grain"],
                                             "theirs": ["Sky fix"]})
        self.assertEqual(clips[3]["grain"], {"done": "taken off", "compositions": ["NOLGIA grain"]})
        self.assertEqual((result["grain"]["asked"], result["grain"]["taken_off"]), ("off", [2, 3]))
        self.assertEqual(result["grain"]["say"], "NOLGIA's grain was taken off clips 2 and 3.")
        again = self.grade(dict(self.LIGHT, grain=0, clips=[3]))
        self.assertEqual(again["clips"][0]["grain"], {"done": "nothing to take off"})
        self.assertEqual(again["grain"]["say"], "No clip had NOLGIA's grain, so nothing changed.")

    def test_off_passes_the_grain_through_when_resolve_keeps_the_composition(self):
        self.grade(self.LIGHT)
        self.items[0].fail = {"Delete"}
        result = self.grade(dict(self.LIGHT, grain="off", clips=[1]))
        self.assertTrue(grain_tool(self.items[0]).passed)
        self.assertEqual(result["clips"][0]["grain"], {"done": "passed through", "compositions": ["NOLGIA grain"]})
        self.assertIn("DaVinci Resolve kept NOLGIA's grain composition on clip 1, so its grain is passed through "
                      "(off).", result["grain"]["say"])
        self.items[0].fail = {"Delete", "PassThrough"}
        grain_tool(self.items[0]).passed = False
        result = self.grade(dict(self.LIGHT, grain="off", clips=[1]))
        self.assertEqual(result["grain"]["failed"], [1])
        self.assertEqual(result["clips"][0]["grain"]["left"], "NOLGIA's grain composition, with its grain on")

    # .............................................................. failures stay on their clip

    def test_a_failing_fusion_call_on_one_clip(self):
        self.items[1].fail = {"AddTool"}
        self.items[2].fail = {"Lock"}
        result = self.grade(dict(self.LIGHT, look="kodak-2383-print"))
        self.assertOurs(self.items[0], 0.01)
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[2]["grain"], {"done": "failed", "why": "Fusion did not add its Film Grain tool",
                                             "left": "nothing"})
        self.assertEqual(clips[3]["grain"], {"done": "failed", "why": "Fusion raised an error: the composition is "
                                             "open in another window", "left": "nothing"})
        for item in self.items[1:]:
            self.assertEqual(item.comps, [])  # what the plugin added is taken off again
        # The rest of the grade is done.
        for item, clip in zip(self.items, result["clips"]):
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertTrue(clip["finished_picture"]["read"])
        self.assertEqual((result["grain"]["added"], result["grain"]["failed"]), ([1], [2, 3]))
        self.assertIn("Clip 2: the grain was not made (Fusion did not add its Film Grain tool); on the clip now: "
                      "nothing.", result["grain"]["say"])

    def test_a_clip_resolve_says_nothing_about(self):
        items = [FusionItem("A_take.mov", 0, 48), G.FakeItem("B_take.mov", 48, 96, (1.0, 1.0, 1.0), 0.0)]
        result = self.grade(self.LIGHT, G.FakeOps(self.root, items))
        self.assertEqual(result["clips"][1]["grain"], {
            "done": "failed", "why": "DaVinci Resolve did not say how many Fusion compositions the clip has",
            "left": "nothing changed by NOLGIA"})
        self.assertEqual(result["grain"]["added"], [1])

    def test_a_rename_or_a_wire_that_fails_takes_the_new_composition_off(self):
        self.items[0].fail = {"Rename"}
        self.items[1].fail = {"ConnectTo"}
        self.items[2].fail = {"Rename", "Delete"}
        result = self.grade(self.LIGHT)
        clips = {c["clip"]: c["grain"] for c in result["clips"]}
        self.assertEqual(clips[1]["why"], "DaVinci Resolve did not rename its new Fusion composition \"Composition 1\" "
                                          "to \"NOLGIA grain\"")
        self.assertEqual((clips[1]["left"], self.items[0].comps), ("nothing", []))
        self.assertEqual(clips[2]["why"], "Fusion did not wire MediaIn1 to the grain and the grain to MediaOut1")
        self.assertEqual(self.items[1].comps, [])
        self.assertEqual(clips[3]["left"], "the Fusion composition \"Composition 1\" the plugin added could not be "
                                           "taken off again: delete it on the clip's Fusion page")

    def test_a_read_back_that_differs(self):
        self.items[0].ignore = {"MasterStrength"}  # Fusion takes it and keeps its default
        result = self.grade(self.LIGHT)
        grain = result["clips"][0]["grain"]
        self.assertEqual(grain["done"], "failed")
        self.assertEqual(grain["differs"], {"MasterStrength": {"asked": 0.01, "read": 0.1}})
        self.assertEqual(grain["why"], "Fusion read back other settings than it was given (MasterStrength)")
        self.assertEqual((grain["left"], self.items[0].comps), ("nothing", []))  # never left at a strength not asked
        self.assertEqual(result["grain"]["failed"], [1])
        self.assertEqual(result["grain"]["added"], [2, 3])
        # The same on an update: NOLGIA's grain is taken off rather than left at a strength nobody asked for.
        self.items[1].ignore = {"MasterStrength"}
        again = self.grade(dict(self.LIGHT, grain=0.02, clips=[2]))
        self.assertEqual(again["clips"][0]["grain"]["differs"], {"MasterStrength": {"asked": 0.02, "read": 0.01}})
        self.assertEqual((again["clips"][0]["grain"]["left"], self.items[1].comps), ("nothing", []))
        # A pass through that does not take is a read-back that differs too.
        self.items[2].fail = {"PassThrough"}
        grain_tool(self.items[2]).passed = True
        third = self.grade(dict(self.LIGHT, clips=[3]))
        self.assertEqual(third["clips"][0]["grain"]["differs"], {"TOOLB_PassThrough": {"asked": False, "read": True}})

    # .............................................................. inspect, the recipe

    def test_inspect_reports_the_grain_per_clip(self):
        self.grade(dict(self.LIGHT, clips=[1]))
        self.items[1].own_comp()
        before = [(len(changing(item)), len(item.events)) for item in self.items]
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "inspect"}))
        for item, (changed, events) in zip(self.items, before):  # inspect only reads
            self.assertEqual(len(changing(item)), changed)
            self.assertFalse([e for e in item.events[events:] if e[0] in ("SetInput", "SetAttrs", "AddTool")])
        grain = [c["grain"] for c in out["clips"]]
        self.assertEqual(grain[0], {"read": True, "compositions": ["NOLGIA grain"], "ours": True, "strength": 0.01,
                                    "passed_through": False, "inputs": {"MasterStrength": 0.01, "MasterXSize": 1.0,
                                                                        "MasterRoughness": 0.15, "MasterOffset": 0.01,
                                                                        "Monochrome": 1.0, "LogProcessing": 1.0}})
        self.assertEqual(grain[1], {"read": True, "compositions": ["Composition 1"], "ours": False,
                                    "theirs": ["Composition 1"]})
        self.assertEqual(grain[2], {"read": True, "compositions": [], "ours": False})
        plain = engine.Grader(G.FakeOps(self.root, [G.FakeItem("A.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)])).run(
            engine.validate_args({"action": "inspect"}))
        self.assertEqual(plain["clips"][0]["grain"], {"read": False, "why": "DaVinci Resolve did not say how many "
                                                                            "Fusion compositions the clip has"})

    def test_the_recipe_says_grain_is_given_apart(self):
        recipe = {"lut": "Rec709 Kodak 2383 D65", "recipe": "film print"}
        self.assertEqual(engine._recipe_grain(None), "not filled by the recipe: `grain: \"light\"` adds it, Fusion's "
                                                     "own Film Grain at MasterStrength 0.0100 (measured on a Rec.709 "
                                                     "clip under this grade), under the grade")
        self.assertEqual(engine._recipe_grain(engine.validate_args(dict(recipe, grain="light"))["grain"]),
                         "not filled by the recipe; given with the grade: MasterStrength 0.0100")
        self.assertNotIn("grain", engine.validate_args(recipe)["recipe_filled"])
        self.assertIsNone(engine.validate_args(recipe)["grain"])


if __name__ == "__main__":
    unittest.main()
