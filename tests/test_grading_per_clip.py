# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A shot's own settings in one grade call (`per_clip`) and the balance trim (`balance_trim`), run against the
stand-in Resolve of test_grading (it reads every .drx the grade applies). An old call, with neither, is unchanged."""

import json
import os
import re
import shutil
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import test_grading as G

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import drx, engine

BAND_A = {"centre": 161, "width": 12, "hue": 5, "sat": 0.9, "cmax": 0.13}
BAND_B = {"centre": 116, "width": 13, "hue": -3, "sat": 1.25, "lum": 0.18}
BAND_C = {"centre": 40, "sat": 0.9}
SKY = {"stops": -0.6, "end": 0.66, "l0": 0.47, "l1": 0.55, "tint": [-0.24, -0.04, 0.2]}


def stops(item, label):
    """A graded clip's Offset on BALANCE or EXPOSURE, in stops per channel."""
    params = G.node(item, label)["params"]
    return [params.get(pid, 0.0) * drx.OFFSET_CODE / C.DI_STOP for pid in drx.OFFSET]


def lut(item, label):
    return G.node(item, label)["params"].get(drx.LUT_PATH)


def refusal(test, args):
    with test.assertRaises(CommandError) as caught:
        engine.validate_args(args)
    return str(caught.exception)


class PerClipArgsTest(unittest.TestCase):
    def test_balance_trim(self):
        self.assertIsNone(engine.validate_args({})["balance_trim"])
        self.assertEqual(engine.validate_args({"balance_trim": [0.05, 0, "-0.08"]})["balance_trim"], (0.05, 0.0, -0.08))
        self.assertIsNone(engine.validate_args({"balance_trim": [0, 0, 0]})["balance_trim"])  # none
        shape = ("`balance_trim` is three numbers [r, g, b], each -1 to 1 stop, added on 02 BALANCE on top of the "
                 "balance the correction sets.")
        for bad in (0.1, True, [0.1, 0.2], [0.1, 0.2, 0.3, 0.4], {"r": 0.1}, [None, 0, 0]):
            self.assertEqual(refusal(self, {"balance_trim": bad}), shape, bad)
        self.assertEqual(refusal(self, {"balance_trim": [0, 0, 2]}), "`balance_trim[3]` must be from -1.0 to 1.0.")
        self.assertEqual(refusal(self, {"balance_trim": [True, 0, 0]}),
                         "`balance_trim[1]` must be a number from -1.0 to 1.0.")

    def test_per_clip_is_checked_as_the_calls_own(self):
        args = engine.validate_args({"clips": [1, 2, 3], "exposure_trim": 0.1, "per_clip": {
            "3": {"sky": SKY, "balance_trim": [-0.1, 0, 0.1]},
            2: {"exposure_trim": "0.3", "hue_bands": [BAND_A, BAND_B]},
            " 1": {"sky": False, "hue_bands": [], "exposure_trim": 0, "balance_trim": [0, 0, 0]}}})
        own = args["per_clip"]
        self.assertEqual(list(own), [1, 2, 3])  # JSON's string keys and plain integers, in clip order
        self.assertEqual(own[1], {"sky": None, "hue_bands": None, "exposure_trim": 0.0, "balance_trim": None})
        self.assertEqual(own[2], {"exposure_trim": 0.3,
                                  "hue_bands": engine.validate_args({"hue_bands": [BAND_A, BAND_B]})["hue_bands"]})
        self.assertEqual(own[3], {"sky": engine.validate_args({"sky": SKY})["sky"], "balance_trim": (-0.1, 0.0, 0.1)})
        self.assertEqual(args["exposure_trim"], 0.1)  # the call's own stays as given
        for none in (None, "", {}):
            self.assertIsNone(engine.validate_args({"per_clip": none})["per_clip"])
        # The hero a call matches to is graded too, so it can have its own settings.
        self.assertIn(3, engine.validate_args({"clips": [1, 2], "match": 3, "per_clip": {"3": {"sky": SKY}}})["per_clip"])

    def test_every_refusal_names_the_clip(self):
        self.assertEqual(refusal(self, {"clips": [1, 2], "per_clip": {"3": {"exposure_trim": 0.3}}}),
                         "Clip 3 has its own settings in `per_clip`, but this call does not grade it: it grades clips 1 "
                         "and 2. Give settings only for clips the call grades.")
        self.assertEqual(refusal(self, {"clips": [2], "per_clip": {"4": {"sky": SKY}, "5": {"sky": SKY}}}),
                         "Clips 4 and 5 have their own settings in `per_clip`, but this call does not grade them: it "
                         "grades clip 2. Give settings only for clips the call grades.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {"contrast": 1.1, "look": "kodak-2383-print"}}}),
                         "Clip 2's entry in `per_clip` has `contrast` and `look`: a clip's entry takes only a shot's "
                         "own settings, which are exposure_trim, balance_trim, hue_bands and sky. The general "
                         "settings, the look, luma_sat, vignette, halation, contrast and saturation, stay one per call.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {}}}),
                         "Clip 2's entry in `per_clip` is empty: give it one or more of a shot's own settings "
                         "(exposure_trim, balance_trim, hue_bands, sky), or leave the clip out.")
        many = dict((str(n), {"exposure_trim": 0.1}) for n in range(1, engine.MAX_PER_CLIP + 2))
        self.assertEqual(refusal(self, {"per_clip": many}),
                         "`per_clip` gives settings for at most 200 clips; it has 201. Grade the others in another call.")
        self.assertEqual(len(engine.validate_args({"per_clip": dict(list(many.items())[:200])})["per_clip"]), 200)
        self.assertEqual(refusal(self, {"per_clip": {"2": {"exposure_trim": 4}}}),
                         "Clip 2 in `per_clip`: `exposure_trim` must be from -3.0 to 3.0.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {"balance_trim": [0, 0, 2]}}}),
                         "Clip 2 in `per_clip`: `balance_trim[3]` must be from -1.0 to 1.0.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {"sky": {"blur": 3}}}}),
                         "Clip 2 in `per_clip`: `sky` takes stops, end, l0, l1, cmax, tint, not blur.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {"hue_bands": [{"width": 10}]}}}),
                         "Clip 2 in `per_clip`: `hue_bands[1]` needs `centre`: the band's hue angle in degrees, 0 to "
                         "360.")
        self.assertEqual(refusal(self, {"per_clip": {"2": 0.3}}),
                         "Clip 2's entry in `per_clip` is an object of a shot's own settings: exposure_trim, "
                         "balance_trim, hue_bands or sky.")
        self.assertEqual(refusal(self, {"per_clip": {"2": {"sky": SKY}, 2: {"sky": SKY}}}),
                         "`per_clip` gives clip 2 twice.")
        for key, said in (("two", "'two'"), ("0", "'0'"), (0, "0"), ("1.5", "'1.5'")):
            self.assertEqual(refusal(self, {"per_clip": {key: {"sky": SKY}}}),
                             "`per_clip` is keyed by clip number (1 is the first clip on the timeline, as the Color "
                             "page numbers them); %s is not one." % said)
        self.assertEqual(refusal(self, {"per_clip": [{"sky": SKY}]}),
                         "`per_clip` is an object keyed by clip number as the Color page numbers them ({\"2\": {...}, "
                         "\"3\": {...}}), each holding a shot's own settings: exposure_trim, balance_trim, hue_bands, "
                         "sky.")


class PerClipDescribeTest(unittest.TestCase):
    def said(self, args):
        return engine.describe(engine.validate_args(args))[1]

    def test_one_clip(self):
        lines = self.said({"clips": [1, 2, 3], "per_clip": {"2": {"hue_bands": [BAND_A, BAND_B], "sky": SKY,
                                                                   "balance_trim": [0.05, 0, -0.08],
                                                                   "exposure_trim": 0.3}}})
        at = lines.index("A shot's own settings, in place of the ones above for that clip only:")
        self.assertEqual(lines[at + 1], "Clip 2: exposure trim +0.30 stop, balance trim R +0.05 G 0 B -0.08 stop, its "
                                        "own sky gradient (-0.60 stop), 2 hue bands.")
        self.assertTrue(lines[at + 2].startswith("Every step lands as labelled nodes"))

    def test_the_calls_balance_trim_has_its_own_line(self):
        lines = self.said({"exposure_trim": 0.3, "balance_trim": [0.05, 0, -0.08]})
        at = lines.index("Exposure trim: +0.30 stop on top of the exposure the correction sets.")
        self.assertEqual(lines[at + 1], "Balance trim: R +0.05 G 0 B -0.08 stop on top of the balance the correction "
                                        "sets.")
        self.assertFalse(any(l.startswith("A shot's own") for l in lines))

    def test_none_on_a_clip_is_said(self):
        lines = self.said({"sky": SKY, "hue_bands": [BAND_A], "exposure_trim": 0.2, "balance_trim": [0.1, 0, 0],
                           "per_clip": {"2": {"sky": False}, "3": {"hue_bands": [], "exposure_trim": 0,
                                                                   "balance_trim": [0, 0, 0]}}})
        self.assertIn("Clip 2: no sky gradient.", lines)
        self.assertIn("Clip 3: no exposure trim, no balance trim, no hue bands.", lines)

    def test_grouped_clips(self):
        args = {"per_clip": {"2": {"exposure_trim": 0.3}, "3": {"sky": SKY}, "4": {"exposure_trim": 0.3},
                             "5": {"exposure_trim": 0.3}}}
        head = "A shot's own settings, in place of the ones above for that clip only:"
        lines = self.said(args)
        at = lines.index(head)
        self.assertEqual(lines[at + 1:at + 5], ["Clip 2: exposure trim +0.30 stop.",
                                                "Clip 3: its own sky gradient (-0.60 stop).",
                                                "Clip 4: exposure trim +0.30 stop.", "Clip 5: exposure trim +0.30 stop."])
        room = engine.WINDOW_TEXT_ROOM
        engine.WINDOW_TEXT_ROOM = 1000  # a window that cannot show a line a clip
        try:
            lines = self.said(args)
        finally:
            engine.WINDOW_TEXT_ROOM = room
        at = lines.index(head)
        self.assertEqual(lines[at + 1:at + 4], ["Clips 2, 4 and 5: exposure trim +0.30 stop.",
                                                "Clip 3: its own sky gradient (-0.60 stop).",
                                                "Every step lands as labelled nodes you can adjust. Each clip gets a "
                                                "new color version, \"NOLGIA grade\"; your own grade stays in the "
                                                "clip's Versions menu."])
        # The same words with different settings are different settings: never grouped together.
        engine.WINDOW_TEXT_ROOM = 1000
        try:
            lines = self.said({"per_clip": {"2": {"sky": SKY}, "3": {"sky": dict(SKY, tint=[0, 0, 0.1])}}})
        finally:
            engine.WINDOW_TEXT_ROOM = room
        self.assertIn("Clip 2: its own sky gradient (-0.60 stop).", lines)
        self.assertIn("Clip 3: its own sky gradient (-0.60 stop).", lines)

    def test_many_clips(self):
        from nolgia_resolve import panel
        self.assertEqual(engine.WINDOW_TEXT_ROOM, panel.MAX_CODE_CHARS)  # what the request window shows
        # The most a call can give: 200 clips, each with every one of its own settings, all different.
        full = dict((str(n), {"exposure_trim": round((n - 100) / 50.0, 2), "balance_trim": [-0.99, 0.5, 0.99],
                              "sky": dict(SKY, stops=-1.99), "hue_bands": [BAND_A, BAND_B, BAND_C, BAND_A]})
                    for n in range(1, 201))
        lines = self.said({"per_clip": full, "match": 1, "trust_white": [3], "exposure_trim": 0.3,
                           "balance_trim": [0.05, 0, -0.08], "sky": SKY, "lut": "Rec709 Kodak 2383 D65",
                           "recipe": "film print"})
        own = [l for l in lines if re.match(r"Clips? \d", l) and "balanced on its own white" not in l]
        self.assertEqual(len(own), 200)  # one line a clip: they fit the window
        self.assertEqual([int(re.match(r"Clip (\d+):", l).group(1)) for l in own], list(range(1, 201)))
        self.assertEqual(own[0], "Clip 1: exposure trim -1.98 stop, balance trim R -0.99 G +0.50 B +0.99 stop, its own "
                                 "sky gradient (-1.99 stop), 4 hue bands.")
        self.assertLess(len("\n".join(lines)), engine.WINDOW_TEXT_ROOM)
        # Where they would not fit, grouped, and still every clip is named.
        room = engine.WINDOW_TEXT_ROOM
        engine.WINDOW_TEXT_ROOM = 2000
        try:
            half = dict((str(n), {"exposure_trim": 0.3 if n % 2 else -0.3}) for n in range(1, 201))
            lines = self.said({"per_clip": half})
        finally:
            engine.WINDOW_TEXT_ROOM = room
        grouped = [l for l in lines if l.startswith("Clips ")]
        self.assertEqual(len(grouped), 2)  # a line for each distinct setting
        named = set()
        for line in grouped:
            named.update(int(n) for n in re.findall(r"\d+", line.split(":")[0]))
        self.assertEqual(named, set(range(1, 201)))
        self.assertTrue(grouped[0].startswith("Clips 1, 3, 5, 7, "))
        self.assertTrue(grouped[0].endswith(" and 199: exposure trim +0.30 stop."))
        self.assertTrue(grouped[1].endswith(" and 200: exposure trim -0.30 stop."))

    def test_the_example_call(self):
        """COMMANDS.md's example: a hero with a sky gradient, a close-up with a trim, a wide with neither."""
        lines = self.said({"action": "apply", "clips": [1, 2, 3], "match": 1, "camera": "slog3",
                           "lut": "Rec709 Kodak 2383 D65", "recipe": "film print",
                           "per_clip": {"1": {"sky": {"stops": -0.6, "end": 0.66, "tint": [-0.24, -0.04, 0.2]}},
                                        "2": {"exposure_trim": 0.3, "balance_trim": [0.04, 0, -0.06]}}})
        at = lines.index("A shot's own settings, in place of the ones above for that clip only:")
        self.assertEqual(lines[at + 1:at + 3], ["Clip 1: its own sky gradient (-0.60 stop).",
                                                "Clip 2: exposure trim +0.30 stop, balance trim R +0.04 G 0 B -0.06 stop."])
        self.assertFalse(any(l.startswith("Clip 3") for l in lines))


class PerClipGradeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-per-clip-")
        self.items = self.timeline()
        self.ops = G.FakeOps(self.root, self.items)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def timeline():
        return [G.FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                G.FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                G.FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0)]

    def grade(self, args, items=None):
        items = items if items is not None else self.timeline()
        return engine.Grader(G.FakeOps(self.root, items)).run(engine.validate_args(args)), items

    def record(self):
        """Every tree the grade applies, in order: (tag, clip name, [(label, params)])."""
        seen = []
        original = engine.Grader.apply_nodes

        def watched(grader, item, nodes, facts, folder, tag):
            seen.append((tag, item.name, [(n.label, n.params()) for n in nodes]))
            return original(grader, item, nodes, facts, folder, tag)
        engine.Grader.apply_nodes = watched
        self.addCleanup(setattr, engine.Grader, "apply_nodes", original)
        return seen

    def assertStops(self, got, want, msg=None):
        """Within the answer's rounding (3 places) and the .drx's 32 bit floats."""
        for g, w in zip(got, want):
            self.assertAlmostEqual(g, w, delta=6e-4, msg=msg)

    CALL = {"match": 3, "look": "kodak-2383-print-warm", "exposure_trim": 0.1, "hue_bands": [BAND_A],
            "sky": {"stops": -0.4}}
    OWN = {"2": {"exposure_trim": 0.3, "balance_trim": [0.05, 0, -0.08], "hue_bands": [BAND_B, BAND_C]},
           "3": {"sky": SKY, "balance_trim": [-0.1, 0, 0.1]}}

    def test_three_clips_each_with_its_own(self):
        result, items = self.grade(dict(self.CALL, per_clip=self.OWN))
        plain, plain_items = self.grade(self.CALL)
        clips = {c["clip"]: c for c in result["clips"]}
        # The correction is measured without any trim or step: the same as without per_clip.
        for a, b in zip(result["clips"], plain["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))
        # Clip 1 has no entry: its grade is the grade with no per_clip.
        self.assertEqual(items[0].nodes, plain_items[0].nodes)
        trims = {1: ((0, 0, 0), 0.1), 2: ((0.05, 0, -0.08), 0.3), 3: ((-0.1, 0, 0.1), 0.1)}
        for n, item in zip((1, 2, 3), items):
            balance, exposure = trims[n]
            self.assertStops(stops(item, "BALANCE"), [b + t for b, t in zip(clips[n]["balance_stops"], balance)], n)
            self.assertStops(stops(item, "EXPOSURE"), [clips[n]["exposure_stops"] + exposure] * 3, n)
            self.assertEqual([x["label"] for x in item.nodes], list(engine.LABELS))
            self.assertTrue(all(x["on"] for x in item.nodes))
        # Its own HUE and SKY files: each distinct setting is its own DCTL in NOLGIA Grade/Steps.
        call_hue, call_sky = lut(plain_items[0], "HUE"), lut(plain_items[0], "SKY")
        self.assertEqual((lut(items[0], "HUE"), lut(items[0], "SKY")), (call_hue, call_sky))
        self.assertEqual(lut(items[1], "SKY"), call_sky)
        self.assertEqual(lut(items[2], "HUE"), call_hue)
        own_hue, own_sky = lut(items[1], "HUE"), lut(items[2], "SKY")
        self.assertNotEqual(own_hue, call_hue)
        self.assertNotEqual(own_sky, call_sky)
        for path, title, says in ((own_hue, "Hue bands", "centre 116 width 13: hue -3, sat x1.25, +0.18 stop"),
                                  (own_sky, "Sky", "-0.6")):
            self.assertTrue(path.startswith("NOLGIA Grade\\Steps\\%s " % title), path)
            with open(os.path.join(self.root, path.replace("\\", os.sep)), encoding="utf-8") as handle:
                self.assertIn(says, handle.read())
        # The answer: what each shot got.
        self.assertEqual((clips[1]["exposure_trim_stops"], clips[1]["steps_on"]), (0.1, ["HUE", "SKY"]))
        self.assertNotIn("balance_trim_stops", clips[1])
        self.assertEqual((clips[2]["exposure_trim_stops"], clips[2]["balance_trim_stops"]), (0.3, [0.05, 0.0, -0.08]))
        self.assertEqual((clips[3]["exposure_trim_stops"], clips[3]["balance_trim_stops"]), (0.1, [-0.1, 0.0, 0.1]))
        self.assertEqual(result["steps"], {"on": ["HUE", "SKY"], "held_top": False, "exposure_trim_stops": 0.1,
                                           "per_clip": [2, 3]})
        json.dumps(result)
        # A clip graded earlier still points at its own file when a later grade gives it other settings.
        self.grade(dict(self.CALL, clips=[2], match=None, per_clip={"2": {"hue_bands": [BAND_A, BAND_C]}}), items)
        self.assertNotEqual(lut(items[1], "HUE"), own_hue)
        self.assertTrue(os.path.isfile(os.path.join(self.root, own_hue.replace("\\", os.sep))))
        self.assertEqual(lut(items[2], "SKY"), own_sky)

    def test_the_measurement_and_its_check_see_no_trim(self):
        seen = self.record()
        trimmed, items = self.grade({"match": 3, "exposure_trim": 0.2, "balance_trim": [0.02, 0, -0.02],
                                     "per_clip": {"1": {"balance_trim": [0.1, -0.05, 0]},
                                                  "2": {"exposure_trim": -0.3, "balance_trim": [0, 0, 0]}}})
        with_trims = list(seen)
        del seen[:]
        plain, plain_items = self.grade({"match": 3})
        # Every tree a clip is measured or checked with (measure, grade, fix) is the tree of the call with no trims.
        self.assertEqual([t for t in with_trims if not t[0].startswith("trim")], seen)
        # The trims go on last, one tree a clip, after every measurement.
        tags = [t[0] for t in with_trims]
        self.assertEqual(tags[-3:], ["trim1", "trim2", "trim3"])
        self.assertFalse(any(t.startswith("trim") for t in tags[:-3]))
        measured = lambda its: [e for i in its for e in i.events if e[0] == "export" and not e[1]]
        self.assertEqual(len(measured(items)), len(measured(plain_items)))
        for a, b in zip(trimmed["clips"], plain["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))
            self.assertEqual(a.get("residual_after_first_pass"), b.get("residual_after_first_pass"))
        # ... and the final trees carry them: clip 2's own "none" replaces the call's balance trim.
        for item, plain_item, (balance, exposure) in zip(items, plain_items, (((0.1, -0.05, 0), 0.2),
                                                                              ((0, 0, 0), -0.3),
                                                                              ((0.02, 0, -0.02), 0.2))):
            self.assertStops(stops(item, "BALANCE"), [b + t for b, t in zip(stops(plain_item, "BALANCE"), balance)])
            self.assertStops(stops(item, "EXPOSURE"), [e + exposure for e in stops(plain_item, "EXPOSURE")])
        clips = {c["clip"]: c for c in trimmed["clips"]}
        self.assertNotIn("balance_trim_stops", clips[2])
        self.assertEqual(clips[3]["balance_trim_stops"], [0.02, 0.0, -0.02])
        self.assertEqual(trimmed["steps"], {"on": [], "held_top": False, "exposure_trim_stops": 0.2,
                                            "balance_trim_stops": [0.02, 0.0, -0.02], "per_clip": [1, 2]})

    def test_correct_off_with_trims(self):
        seen = self.record()
        result, items = self.grade({"correct": False, "camera": "rec709", "skin": False,
                                    "balance_trim": [0.05, 0, -0.08],
                                    "per_clip": {"2": {"exposure_trim": 0.3}, "3": {"balance_trim": [-0.2, 0.1, 0]}}})
        self.assertEqual([t[0] for t in seen], ["grade1", "grade2", "grade3"])  # nothing measured: set at once
        self.assertStops(stops(items[0], "BALANCE"), [0.05, 0, -0.08])
        self.assertStops(stops(items[0], "EXPOSURE"), [0, 0, 0])
        self.assertStops(stops(items[1], "BALANCE"), [0.05, 0, -0.08])
        self.assertStops(stops(items[1], "EXPOSURE"), [0.3] * 3)
        self.assertStops(stops(items[2], "BALANCE"), [-0.2, 0.1, 0])  # its own in place of the call's
        self.assertEqual([c["balance_stops"] for c in result["clips"]], [[0.0, 0.0, 0.0]] * 3)
        self.assertFalse(any(e[0] == "export" and not e[1] for i in items for e in i.events))

    def test_an_entry_turns_the_calls_step_off_for_one_clip(self):
        result, items = self.grade({"correct": False, "sky": SKY, "hue_bands": [BAND_A],
                                    "per_clip": {"2": {"sky": False}, "3": {"hue_bands": []}}})
        self.assertTrue(lut(items[0], "SKY") and lut(items[0], "HUE"))
        self.assertEqual(G.node(items[1], "SKY")["params"], {})
        self.assertEqual(lut(items[1], "HUE"), lut(items[0], "HUE"))
        self.assertEqual(G.node(items[2], "HUE")["params"], {})
        self.assertEqual(lut(items[2], "SKY"), lut(items[0], "SKY"))
        self.assertEqual([c["steps_on"] for c in result["clips"]], [["HUE", "SKY"], ["HUE"], ["SKY"]])
        self.assertEqual(result["steps"]["on"], ["HUE", "SKY"])  # on for any clip

    def test_aces_leaves_the_steps_empty(self):
        self.ops.science = "acescct"
        result = engine.Grader(self.ops).run(engine.validate_args({
            "look": "kodak-2383-print", "exposure_trim": 0.1,
            "per_clip": {"2": {"sky": SKY, "hue_bands": [BAND_A], "exposure_trim": 0.3, "balance_trim": [0.05, 0, -0.08]}}}))
        for item in self.items:
            self.assertEqual(G.node(item, "HUE")["params"], {})
            self.assertEqual(G.node(item, "SKY")["params"], {})
        self.assertStops(stops(self.items[1], "EXPOSURE"), [0.3] * 3)  # the trims are set, as exposure_trim is
        self.assertStops(stops(self.items[1], "BALANCE"), [0.05, 0, -0.08])
        self.assertStops(stops(self.items[0], "EXPOSURE"), [0.1] * 3)
        self.assertEqual(result["clips"][1]["steps_on"], [])
        self.assertIn("the optional steps are left empty", result["note"])
        self.assertTrue(result["note"].endswith("So are the clips' own hue bands and sky from per_clip; their exposure "
                                                "and balance trims are set as asked."))

    def test_a_clip_the_timeline_does_not_have_is_refused_before_anything_changes(self):
        with self.assertRaises(CommandError) as caught:
            engine.Grader(self.ops).run(engine.validate_args({"per_clip": {"5": {"exposure_trim": 0.3}}}))
        self.assertEqual(str(caught.exception), "Clip 5 has its own settings in `per_clip`, but this call does not "
                                                "grade it: it grades clips 1, 2 and 3. Give settings only for clips "
                                                "the call grades.")
        self.assertEqual([i.versions for i in self.items], [["Version 1"]] * 3)
        # The hero a call matches to is graded with the others, so it may have its own settings.
        result = engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "match": 3,
                                                                   "per_clip": {"3": {"exposure_trim": 0.3}}}))
        self.assertEqual(result["steps"]["per_clip"], [3])

    def test_a_long_answer_keeps_what_each_shot_got(self):
        self.items[2].finished = (G.W, G.H, G.clipped_picture())
        room = engine.RESULT_ROOM
        engine.RESULT_ROOM = 1000
        try:
            result = engine.Grader(self.ops).run(engine.validate_args({
                "correct": False, "sky": SKY, "per_clip": {"3": {"exposure_trim": 0.3, "balance_trim": [0.05, 0, 0]}}}))
        finally:
            engine.RESULT_ROOM = room
        clip = result["clips"][2]
        self.assertEqual(clip["finished_picture"], {"read": True, "outside": ["highlights", "clipping"]})
        self.assertEqual((clip["exposure_trim_stops"], clip["balance_trim_stops"], clip["steps_on"]),
                         (0.3, [0.05, 0.0, 0.0], ["SKY"]))
        self.assertEqual(result["steps"]["per_clip"], [3])
        self.assertIn("too long", result["finished_picture"]["trimmed"])

    # .............................................................. an old call is unchanged

    OLD_CALLS = (
        {"match": 3, "look": "kodak-2383-print-warm", "strength": 0.6},
        {"match": 3, "look": "kodak-2383-print-warm", "exposure_trim": 0.3, "vignette": -0.25,
         "luma_sat": {"shadows": 0.75}, "halation": 0.15, "hue_bands": [BAND_A], "sky": {"stops": -0.6}},
        {"clips": [3], "correct": False, "camera": "rec709", "skin": False, "exposure_trim": -0.2},
        {"exposure": "even", "trust_white": [1]},
    )

    def test_an_old_call_writes_the_same_nodes_and_answer(self):
        seen = self.record()
        for call in self.OLD_CALLS:
            answers, trees = [], []
            for extra in ({}, {"per_clip": None}, {"per_clip": {}}, {"balance_trim": None}, {"balance_trim": [0, 0, 0]}):
                del seen[:]
                result, items = self.grade(dict(call, **extra))
                result.pop("seconds")
                answers.append(result)
                trees.append((list(seen), [i.nodes for i in items]))
                self.assertEqual(engine.describe(engine.validate_args(dict(call, **extra))),
                                 engine.describe(engine.validate_args(call)))
            for other in answers[1:]:
                self.assertEqual(other, answers[0], call)
            for other in trees[1:]:
                self.assertEqual(other, trees[0], call)
            for clip in answers[0]["clips"]:
                for key in ("exposure_trim_stops", "balance_trim_stops", "steps_on"):
                    self.assertNotIn(key, clip)
            if "steps" in answers[0]:
                self.assertEqual(sorted(answers[0]["steps"]), ["exposure_trim_stops", "held_top", "on"])
            # The measurement is made without the exposure trim, and the trim is the last tree, as before.
            if call.get("exposure_trim") and call.get("correct", True):
                tags = [t[0] for t in trees[0][0]]
                self.assertEqual(tags[-3:], ["trim1", "trim2", "trim3"])


if __name__ == "__main__":
    unittest.main()
