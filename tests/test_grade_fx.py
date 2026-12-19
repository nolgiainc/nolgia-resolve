# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The grade's action fx (a Resolve FX put on a node, the Color Space Transform first), the Zstandard reader it
needs to read a grade back from a gallery still, and inspect's Resolve FX, against a stand-in Resolve that grabs
and exports stills the way DaVinci Resolve does (ids renumbered, nodes in a row joined by links)."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)

from nolgia_resolve import ops as ops_module
from nolgia_resolve.core.commands import CAPABILITIES, CommandError, validate
from nolgia_resolve.grading import cst, drx, engine, fx, zstd
from test_grading import FakeGraph, FakeItem, FakeOps, FakeTimeline, as_if_on

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture():
    with open(os.path.join(FIXTURES, "resolve_grade_still_21_1_1.json"), encoding="utf-8") as handle:
        return json.load(handle)


def plain_text(n, seed):
    """The text the fixture's Zstandard frames were made of."""
    x, out = seed, bytearray()
    words = [b"node ", b"CST IN ", b"DaVinci Wide Gamut ", b"\x00\x01\x02", b"grade "]
    while len(out) < n:
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out += words[x % 5] if x & 0x100 else bytes([(x >> 16) & 0xFF])
    return bytes(out[:n])


def still_text(body_hex):
    """A .drx around one clip grade body, as Resolve exports a still."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Gallery::GyStill DbId="x">\n <pClipFullVer>\n'
            '  <ListMgt::LmVersion DbId="y">\n   <Body>%s</Body>\n  </ListMgt::LmVersion>\n </pClipFullVer>\n'
            '</Gallery::GyStill>\n' % body_hex)


def resolve_like(text):
    """The .drx the plugin wrote, as Resolve exports it again: node ids from 15 on, a stamp on every node, an empty
    node's grade without its parameters message."""
    message = drx.read_still(text)
    top = drx.decode(message)
    graph = [v for f, w, v in top if f == 1][0]
    shift = 14
    out = []
    for f, w, v in drx.decode(graph):
        fields = drx.decode(v) if w == 2 else None
        if f == 7:
            new = []
            for ff, ww, vv in fields:
                if ff == 1:
                    vv += shift
                if ff == 9 and not drx._grade_params(vv):
                    vv = drx.encode([(2, 2, drx.GRADE_TAIL)])
                new.append((ff, ww, vv))
            new.append((12, 0, 3674451))
            out.append((f, w, drx.encode(new)))
        elif f == 8:
            out.append((f, w, drx.encode([(ff, ww, vv + shift if ff in (1, 3) else vv) for ff, ww, vv in fields])))
        elif f in (9, 10):
            new = []
            for ff, ww, vv in fields:
                if ff == 3:
                    vv = drx.encode([(a, b, c + shift if a == 4 else c) for a, b, c in drx.decode(vv)])
                new.append((ff, ww, vv))
            out.append((f, w, drx.encode(new)))
        else:
            out.append((f, w, v))
    body = drx.encode([(1, 2, drx.encode(out))] + [(f, w, v) for f, w, v in top if f != 1])
    return still_text((b"\x81" + drx.zstd_stored(body)).hex())


# ------------------------------------------------------------------ a stand-in Resolve with versions and stills

class FxGraph(FakeGraph):
    def ApplyGradeFromDRX(self, path, mode):
        self.item.events.append(("ApplyGradeFromDRX", os.path.basename(path)))
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        nodes = []
        for node in drx.read_tree(drx.read_still(text)):
            params = dict(node.params())
            ofx = node.ofx()
            if ofx:
                params["ofx"] = ofx
            nodes.append({"label": node.label, "params": params, "on": True})
        self.item.nodes = nodes
        self.item.grades[self.item.current] = (nodes, resolve_like(text))
        return True

    def GetToolsInNode(self, i):
        if self.item.ignore_ofx:
            return []
        params = self.item.nodes[i - 1]["params"]
        if params.get("ofx", {}).get("plugin") == cst.PLUGIN:
            return ["OFX: Color Space Transform"]
        return ["LUT: x"] if params.get(drx.LUT_PATH) else None


class FxItem(FakeItem):
    def __init__(self, *a):
        FakeItem.__init__(self, *a)
        self.grades = {}
        self.ignore_ofx = False

    def GetNodeGraph(self):
        return FxGraph(self)

    def LoadVersionByName(self, name, kind):
        if name not in self.versions:
            return False
        self.current = name
        self.nodes = list(self.grades.get(name, ([], None))[0])
        return True

    def DeleteVersionByName(self, name, kind):
        self.versions.remove(name)
        self.grades.pop(name, None)
        return True


class FxStill(object):
    def __init__(self, item):
        self.item = item


class FxAlbum(object):
    def __init__(self, ops):
        self.ops = ops
        self.stills = []

    def ExportStills(self, stills, folder, prefix, kind):
        assert kind == "drx"
        for k, still in enumerate(stills, start=1):
            text = still.item.grades.get(still.item.current, ([], None))[1]
            if text is None or self.ops.refuse_export:
                return False
            with open(os.path.join(folder, "%s_1.1.%d.drx" % (prefix, k)), "w", encoding="utf-8") as handle:
                handle.write(text)
        return True

    def DeleteStills(self, stills):
        for still in stills:
            self.stills.remove(still)
        return True


class FxTimeline(FakeTimeline):
    def __init__(self, items, ops):
        FakeTimeline.__init__(self, items)
        self.ops = ops

    def GrabStill(self):
        item = self.at()
        if self.ops.grab_other is not None:
            item = self.ops.grab_other
        still = FxStill(item)
        self.ops.album.stills.append(still)
        return still


class FxOps(FakeOps):
    def __init__(self, root, items):
        FakeOps.__init__(self, root, items)
        self.tl = FxTimeline(items, self)
        self.album = FxAlbum(self)
        self.refuse_export = False
        self.grab_other = None

    def GetGallery(self):
        return self

    def GetCurrentStillAlbum(self):
        return self.album


def labels(item):
    return [n["label"] for n in item.nodes]


def node(item, label):
    found = [n for n in item.nodes if n["label"] == label]
    assert len(found) == 1, (label, labels(item))
    return found[0]


# ------------------------------------------------------------------ Zstandard

class ZstdTest(unittest.TestCase):
    def test_frames_of_the_zstandard_library(self):
        for vector in fixture()["zstd"]:
            text = plain_text(*vector["plain"])
            self.assertEqual(hashlib.sha256(text).hexdigest(), vector["plain_sha256"])
            self.assertEqual(zstd.decompress(bytes.fromhex(vector["hex"])), text, vector["level"])

    def test_resolves_own_still(self):
        """The grade inside a still DaVinci Resolve 21.1.1 exported: compressed Zstandard, read the same as the
        zstandard library reads it."""
        still = fixture()["stills"]["slog3_native_cst"]
        message = drx.read_still(still_text(still["body_hex"]))
        self.assertEqual(len(message), still["message_len"])
        self.assertEqual(hashlib.sha256(message).hexdigest(), still["message_sha256"])

    def test_stored_frames_and_refusals(self):
        for data in (b"", b"a", bytes(range(256)) * 700):
            self.assertEqual(zstd.decompress(drx.zstd_stored(data)), data)
        rle = bytes.fromhex("28b52ffd2005") + bytes([1 | (1 << 1) | (5 << 3), 0, 0]) + b"z"  # a last RLE block of 5
        self.assertEqual(zstd.decompress(rle), b"zzzzz")
        for bad, why in ((b"not a frame", "not a Zstandard frame"),
                         (bytes.fromhex("28b52ffd2101aa") + bytes(4), "dictionary"),
                         (bytes.fromhex("28b52ffd2009") + bytes([1 | (3 << 1), 0, 0]), "reserved block")):
            with self.assertRaises(zstd.ZstdError) as caught:
                zstd.decompress(bad)
            self.assertIn(why, str(caught.exception))


# ------------------------------------------------------------------ reading a grade back

class ReadTreeTest(unittest.TestCase):
    def test_resolves_own_still(self):
        nodes = drx.read_tree(drx.read_still(still_text(fixture()["stills"]["slog3_native_cst"]["body_hex"])))
        # graded before REF TONE and REF COLOR came (NOL-2878): the tree of that time
        self.assertEqual([n.label for n in nodes], [l for l in engine.LABELS if l not in engine.REF_LABELS])
        self.assertEqual(nodes[0].ofx(), dict(cst.cst_in("slog3").ofx.params, plugin=cst.PLUGIN))
        self.assertEqual(nodes[-1].ofx(), dict(cst.cst_out().ofx.params, plugin=cst.PLUGIN))
        self.assertEqual(nodes[7].lut(), "NOLGIA Grade\\Corrections\\Skin.dctl")
        self.assertEqual([n.lut() for n in nodes if n.label != "SKIN"], [""] * 13)

    def test_carried_nodes_write_back_as_they_were(self):
        """Read from Resolve's own still and written again: every field of every node as it was, but its place, its
        Resolve FX instance name and Resolve's stamp."""
        nodes = drx.read_tree(drx.read_still(still_text(fixture()["stills"]["slog3_native_cst"]["body_hex"])))
        again = drx.read_tree(drx.read_still(drx.drx_text(nodes)))
        for a, b in zip(nodes, again):
            keep = lambda n: [(f, w, v) for f, w, v in n.raw if f not in (1, 2, 4, 5, 10, 12)]
            self.assertEqual(keep(a), keep(b), a.label)
            self.assertEqual(a.ofx(), b.ofx(), a.label)
            if a.ofx():
                old = [v for s, v in drx._settings_of(a.settings) if s == drx.OFX_INSTANCE][0]
                new = [v for s, v in drx._settings_of(b.settings) if s == drx.OFX_INSTANCE][0]
                self.assertNotEqual(old, new)
                self.assertTrue(drx.decode(new)[0][2].endswith(b"_%d" % (again.index(b) + 1)))

    def test_a_dctl_swapped_for_the_color_space_transform(self):
        written = [drx.Node("CST IN", lut="NOLGIA Grade/CST IN/Sony S-Log3 - S-Gamut3.Cine.dctl", offset=(0.1, 0, 0)),
                   drx.Node("SAT", saturation=1.2)]
        nodes = drx.read_tree(drx.read_still(resolve_like(drx.drx_text(written))))
        self.assertEqual([n.label for n in nodes], ["CST IN", "SAT"])
        nodes[0].drop_lut()
        nodes[0].set_ofx(cst.cst_in("slog3").ofx)
        back = drx.read_tree(drx.read_still(drx.drx_text(nodes)))
        self.assertEqual(back[0].lut(), "")
        self.assertEqual([pid for pid, _ in back[0].params()], [drx.OFFSET[0]])  # the wheel stays, the DCTL goes
        self.assertEqual(back[0].ofx()["inputGamma"], "SONY_SLOG3_GAMMA")
        self.assertAlmostEqual(dict(back[1].params())[drx.SATURATION], 1.2, places=6)
        back[0].set_ofx(None)
        self.assertEqual(drx.read_tree(drx.read_still(drx.drx_text(back)))[0].ofx(), {})

    def test_only_a_single_row_of_nodes(self):
        message = drx.read_still(drx.drx_text([drx.Node("A"), drx.Node("B"), drx.Node("C")]))
        top = drx.decode(message)
        graph = drx.decode([v for f, w, v in top if f == 1][0])
        forked = graph + [(8, 2, drx.encode([(1, 0, 1), (3, 0, 3), (5, 0, 64), (6, 0, 64), (7, 0, 9)]))]
        with self.assertRaises(drx.DrxError) as caught:
            drx.read_tree(drx.encode([(1, 2, drx.encode(forked))]))
        self.assertIn("single row", str(caught.exception))
        mixer = [(f, w, drx.encode([(ff, ww, 45 if ff == 8 else vv) for ff, ww, vv in drx.decode(v)]) if f == 7 else v)
                 for f, w, v in graph]
        with self.assertRaises(drx.DrxError) as caught:
            drx.read_tree(drx.encode([(1, 2, drx.encode(mixer))]))
        self.assertIn("not a corrector node", str(caught.exception))


# ------------------------------------------------------------------ arguments

class FxArgsTest(unittest.TestCase):
    def test_kind_and_action(self):
        self.assertIn("grade_fx", CAPABILITIES)
        args = validate("grade_fx", {"action": "fx", "fx": "Color Space Transform", "place": "cst_in_and_out"})
        self.assertEqual(args["fx"], {"name": "Color Space Transform", "place": "cst_in_and_out", "after": None,
                                      "label": None, "settings": {}})
        with self.assertRaises(CommandError):
            validate("grade_fx", {"action": "apply"})
        with self.assertRaises(CommandError):
            validate("grade", {"action": "fx", "fx": "cst", "place": "cst_in"})
        self.assertTrue(callable(getattr(ops_module.Ops, "do_grade_fx", None)))

    def test_it_waits_for_the_grade_clips_click(self):
        class Command(object):
            caller_label = "NOLGIA Agent"
            args = engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_out"})

        request = ops_module.Ops.grade_approval(None, Command())
        self.assertIsNotNone(request)
        self.assertEqual(request.approve_label, "Grade clips")
        self.assertIn("Color Space Transform", request.title)
        Command.args = engine.validate_args({"action": "inspect"})
        self.assertIsNone(ops_module.Ops.grade_approval(None, Command()))

    def test_plain_settings(self):
        args = engine.validate_args({"action": "fx", "fx": "cst", "place": "after", "after": "SAT",
                                     "settings": {"input_color_space": "DaVinci Wide Gamut",
                                                  "input_gamma": "DaVinci Intermediate",
                                                  "output_color_space": "ARRI Wide Gamut 3", "output_gamma": "logc3",
                                                  "tone_mapping": "none", "max_output_nits": 100,
                                                  "forward_ootf": False}})
        self.assertEqual(args["fx"]["settings"], {
            "input_color_space": "davinci_wide_gamut", "input_gamma": "davinci_intermediate",
            "output_color_space": "awg3", "output_gamma": "logc3", "tone_mapping": "none", "max_output_nits": 100.0,
            "forward_ootf": False})
        self.assertEqual(args["fx"]["label"], "CST")
        params = fx.MAPPED[0].params(args["fx"]["settings"])
        self.assertEqual(params, {"resolvefxVersion": "3.2", "inputColorSpace": "DWG_COLORSPACE",
                                  "inputGamma": "DAV_INTER_OETF_GAMMA", "outputColorSpace": "ALEXA3_COLORSPACE",
                                  "outputGamma": "LOGC_EI800_GAMMA", "tmType": "TM_NONE",
                                  "isDstLumMaxCustomEnabled": True, "dstLumMax": 100.0, "doFwdOOTF": False})
        self.assertEqual(fx.MAPPED[0].plain(params), dict(args["fx"]["settings"]))
        # Every value goes in the field Resolve's schema has for it: text, bool, double.
        self.assertEqual({type(v) for v in params.values()}, {str, bool, float})

    def test_refusals(self):
        refused = {
            "Sharpen": ({"fx": "Sharpen", "place": "cst_in"}, "Color Space Transform. 'Sharpen' is not mapped"),
            "no place": ({"fx": "cst"}, "`place` is where"),
            "a guessed setting": ({"fx": "cst", "place": "cst_out", "settings": {"sat_knee": 0.5}}, "never guesses"),
            "an unmapped name": ({"fx": "cst", "place": "cst_in", "settings": {"input_gamma": "HLG"}},
                                 "`settings.input_gamma` is one of"),
            "a half new node": ({"fx": "cst", "place": "after", "after": "SAT",
                                 "settings": {"input_color_space": "rec709"}}, "never guesses what it converts"),
            "no after": ({"fx": "cst", "place": "after", "settings": {}}, "needs `after`"),
            "CST IN out of DWG": ({"fx": "cst", "place": "cst_in", "settings": {"output_gamma": "gamma_2_4"}},
                                  "its output is that"),
            "CST OUT from Rec.709": ({"fx": "cst", "place": "cst_out", "settings": {"input_color_space": "rec709"}},
                                     "its input is that"),
            "both with settings": ({"fx": "cst", "place": "both", "settings": {"tone_mapping": "none"}},
                                   "one at a time"),
            "nits": ({"fx": "cst", "place": "cst_out", "settings": {"max_input_nits": "a lot"}}, "number of nits"),
            "a look too": ({"fx": "cst", "place": "cst_in", "look": "kodak-2383-print"}, "changes nothing else"),
            "after on cst_in": ({"fx": "cst", "place": "cst_in", "after": "SAT"}, "go with `place` after"),
        }
        for name, (given, words) in refused.items():
            with self.assertRaises(CommandError, msg=name) as caught:
                engine.validate_args(dict(given, action="fx"))
            self.assertIn(words, str(caught.exception), name)
        with self.assertRaises(CommandError) as caught:
            engine.validate_args({"action": "apply", "place": "cst_in"})
        self.assertIn("go with action", str(caught.exception))

    def test_output_gamma_goes_with_cst_out(self):
        for place in ("cst_out", "cst_in_and_out"):
            args = engine.validate_args({"action": "fx", "fx": "cst", "place": place, "output_gamma": "Rec.709-A"})
            self.assertEqual(args["output_gamma"], "rec709-a")
        args = engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_out", "output_gamma": "rec709-a",
                                     "settings": {"output_gamma": "rec709_a"}})
        self.assertEqual(args["fx"]["settings"], {"output_gamma": "rec709_a"})
        refused = {
            "after": ({"place": "after", "after": "SAT", "settings": {
                "input_color_space": "davinci_wide_gamut", "input_gamma": "davinci_intermediate",
                "output_color_space": "rec709", "output_gamma": "gamma_2_4"}}, "settings.output_gamma."),
            "cst_in": ({"place": "cst_in"}, "leaves CST OUT as it is"),
            "two gammas": ({"place": "cst_out", "settings": {"output_gamma": "gamma_2_4"}}, "give one"),
        }
        for name, (given, words) in refused.items():
            with self.assertRaises(CommandError, msg=name) as caught:
                engine.validate_args(dict(given, action="fx", fx="cst", output_gamma="rec709-a"))
            self.assertIn(words, str(caught.exception), name)

    def test_the_approval_says_the_output_gamma(self):
        as_if_on(self, "darwin")
        lines = engine.describe(engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_in_and_out"}))[1]
        self.assertIn("CST OUT's output gamma: Rec.709-A (the default on macOS, where DaVinci Resolve runs).", lines)
        lines = engine.describe(engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_out"}))[1]
        self.assertIn("CST OUT's output gamma: the one it has if it is DaVinci Resolve's own Color Space Transform "
                      "already, else Rec.709-A (the default on macOS, where DaVinci Resolve runs).", lines)
        lines = engine.describe(engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_out",
                                                      "output_gamma": "gamma 2.4"}))[1]
        self.assertIn("CST OUT's output gamma: Gamma 2.4 (asked).", lines)
        lines = engine.describe(engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_out",
                                                      "settings": {"output_gamma": "gamma_2_4"}}))[1]
        self.assertFalse([l for l in lines if "output gamma" in l])  # the settings line says it
        lines = engine.describe(engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_in"}))[1]
        self.assertFalse([l for l in lines if "output gamma" in l])

    def test_the_approval_says_where_and_what(self):
        args = engine.validate_args({"action": "fx", "fx": "cst", "place": "cst_in_and_out", "clips": [2]})
        title, lines = engine.describe(args)
        self.assertEqual(title, "NOLGIA Agent wants to put DaVinci Resolve's Color Space Transform on clips")
        text = " ".join(lines)
        for words in ("Clips: clip 2.", "CST IN and CST OUT become DaVinci Resolve's own Color Space Transform",
                      "converted once", "Versions menu", "costs no NOLGIA credits"):
            self.assertIn(words, text)
        args = engine.validate_args({"action": "fx", "fx": "cst", "place": "after", "after": "SAT", "label": "TO AWG",
                                     "settings": {"input_color_space": "davinci_wide_gamut",
                                                  "input_gamma": "davinci_intermediate",
                                                  "output_color_space": "awg3", "output_gamma": "logc3"}})
        self.assertIn("A new node labelled TO AWG after the node labelled SAT, with DaVinci Resolve's own Color Space "
                      "Transform: from DaVinci Wide Gamut / DaVinci Intermediate to ARRI Wide Gamut 3 / ARRI LogC3 "
                      "(EI 800).", engine.describe(args)[1])


# ------------------------------------------------------------------ the action

class FxGraderTest(unittest.TestCase):
    def setUp(self):
        as_if_on(self, "win32")  # CST OUT's output gamma follows the system: Gamma 2.4 unless a test says otherwise
        self.root = tempfile.mkdtemp(prefix="nolgia-fx-")
        self.items = [FxItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                      FxItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5)]
        self.ops = FxOps(self.root, self.items)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_fx(self, **given):
        return engine.Grader(self.ops).run(engine.validate_args(dict(given, action="fx", fx="Color Space Transform")))

    def graded_with_dctls(self):
        engine.Grader(self.ops).run(engine.validate_args({"transform": "dctl", "match": 2}))
        for item in self.items:
            self.assertTrue(node(item, "CST IN")["params"][drx.LUT_PATH].startswith("NOLGIA Grade\\CST IN\\"))
            self.assertNotIn("ofx", node(item, "CST IN")["params"])

    def test_the_dctl_pair_swapped_for_resolves_own(self):
        self.graded_with_dctls()
        balance = [dict(node(i, "BALANCE")["params"]) for i in self.items]
        self.assertTrue(any(balance))
        out = self.run_fx(place="cst_in_and_out")
        self.assertEqual(out["skipped"], [])
        for item, before, clip in zip(self.items, balance, out["changed"]):
            self.assertEqual(item.current, "NOLGIA grade 2")
            self.assertEqual(item.versions, ["Version 1", "NOLGIA grade", "NOLGIA grade 2"])
            self.assertEqual(clip["your_version"], "NOLGIA grade")
            self.assertEqual(clip["from"], "the nodes of NOLGIA grade")
            self.assertEqual(labels(item), list(engine.LABELS))
            self.assertEqual(node(item, "CST IN")["params"], {"ofx": dict(cst.cst_in("slog3").ofx.params,
                                                                          plugin=cst.PLUGIN)})
            self.assertEqual(node(item, "CST OUT")["params"], {"ofx": dict(cst.cst_out().ofx.params,
                                                                           plugin=cst.PLUGIN)})
            # Everything else as it was: the measured balance, SKIN's DCTL.
            self.assertEqual(node(item, "BALANCE")["params"], before)
            self.assertEqual(node(item, "SKIN")["params"][drx.LUT_PATH], "NOLGIA Grade\\Corrections\\Skin.dctl")
            self.assertEqual([c["was"] for c in clip["changed"]], [
                "DCTL: NOLGIA Grade\\CST IN\\Sony S-Log3 - S-Gamut3.Cine.dctl",
                "DCTL: NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl"])
            self.assertEqual(clip["conversions"], [
                {"node": 1, "label": "CST IN", "by": "Color Space Transform", "converts": "in",
                 "read_back": {"lut": "", "fx": "Color Space Transform"}},
                {"node": len(engine.LABELS), "label": "CST OUT", "by": "Color Space Transform", "converts": "out",
                 "read_back": {"lut": "", "fx": "Color Space Transform"}}])
            self.assertFalse(clip["double_conversion"])
            # The still is gone from the gallery.
        self.assertEqual(self.ops.album.stills, [])
        self.assertNotIn("say", out)

    def test_cst_out_output_gamma(self):
        """A CST OUT that fx makes follows the system DaVinci Resolve runs on, as a new grade's does; one that is the
        Color Space Transform already keeps its own; output_gamma or settings.output_gamma wins."""
        as_if_on(self, "darwin")
        self.graded_with_dctls()
        self.assertEqual(node(self.items[0], "CST OUT")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\CST OUT\\DWG to Rec.709-A (NOLGIA display).dctl")
        mac = "the default on macOS, where DaVinci Resolve runs"

        def gamma_of(clip=0):
            return node(self.items[clip], "CST OUT")["params"]["ofx"]["outputGamma"]

        out = self.run_fx(place="cst_in_and_out", clips=[1])
        clip = out["changed"][0]
        self.assertEqual(node(self.items[0], "CST OUT")["params"], {"ofx": dict(cst.cst_out("rec709-a").ofx.params,
                                                                                plugin=cst.PLUGIN)})
        self.assertEqual(clip["output_gamma"], {"used": "Rec.709-A", "chosen_by": mac})
        self.assertEqual(clip["changed"][1]["was"], "DCTL: NOLGIA Grade\\CST OUT\\DWG to Rec.709-A (NOLGIA display).dctl")
        self.assertIn("to Rec.709 / Rec.709-A", clip["changed"][1]["now"])
        # On Windows now: a CST OUT that is the Color Space Transform keeps its gamma when another setting changes.
        as_if_on(self, "win32")
        out = self.run_fx(place="cst_out", clips=[1], settings={"tone_mapping": "none"})
        self.assertEqual((gamma_of(), node(self.items[0], "CST OUT")["params"]["ofx"]["tmType"]),
                         ("REC709_APPLE_GAMMA", "TM_NONE"))
        self.assertEqual(out["changed"][0]["output_gamma"], {"used": "Rec.709-A",
                                                             "chosen_by": "kept: the output gamma CST OUT had"})
        out = self.run_fx(place="cst_out", clips=[1], output_gamma="gamma 2.4")
        self.assertEqual((gamma_of(), node(self.items[0], "CST OUT")["params"]["ofx"]["tmType"]),
                         ("TWOPOINTFOUR_GAMMA", "TM_NONE"))
        self.assertEqual(out["changed"][0]["output_gamma"], {"used": "Gamma 2.4", "chosen_by": "asked"})
        out = self.run_fx(place="cst_out", clips=[1], settings={"output_gamma": "Rec.709-A"})
        self.assertEqual(gamma_of(), "REC709_APPLE_GAMMA")
        self.assertEqual(out["changed"][0]["output_gamma"], {"used": "Rec.709-A", "chosen_by": "asked"})
        # cst_in leaves CST OUT, and says nothing of its gamma.
        out = self.run_fx(place="cst_in", clips=[1], settings={"tone_mapping": "none"})
        self.assertNotIn("output_gamma", out["changed"][0])
        self.assertEqual(gamma_of(), "REC709_APPLE_GAMMA")
        # A clip with no NOLGIA grade gets a new tree, its CST OUT by the system, also under place cst_in.
        as_if_on(self, "darwin")
        self.items[1].nodes = []  # clip 2's own grade, not NOLGIA's
        out = self.run_fx(place="cst_in", clips=[2], camera="slog3")
        self.assertEqual(gamma_of(1), "REC709_APPLE_GAMMA")
        self.assertEqual(out["changed"][0]["output_gamma"], {"used": "Rec.709-A", "chosen_by": mac})

    def test_cst_in_takes_the_camera_from_its_dctl(self):
        self.graded_with_dctls()
        self.items[0].name = "interview.mov"  # nothing in the name or metadata says S-Log3 now
        out = self.run_fx(place="cst_in", clips=[1])
        item = self.items[0]
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputGamma"], "SONY_SLOG3_GAMMA")
        self.assertTrue(node(item, "CST OUT")["params"][drx.LUT_PATH].endswith("(NOLGIA display).dctl"))
        self.assertEqual(out["changed"][0]["changed"][0]["now"], (
            "Color Space Transform: from Sony S-Gamut3.Cine / Sony S-Log3 to DaVinci Wide Gamut / DaVinci "
            "Intermediate, tone mapping DaVinci, gamut mapping None, Max. Output 1000 nits"))

    def test_cst_in_settings_over_its_own(self):
        self.graded_with_dctls()
        self.run_fx(place="cst_in_and_out", clips=[1])
        self.run_fx(place="cst_in", clips=[1], settings={"tone_mapping": "none"})
        params = node(self.items[0], "CST IN")["params"]["ofx"]
        self.assertEqual(params, dict(cst.cst_in("slog3").ofx.params, tmType="TM_NONE", plugin=cst.PLUGIN))
        self.assertEqual(self.items[0].current, "NOLGIA grade 3")

    def test_a_clip_with_no_nolgia_grade(self):
        out = self.run_fx(place="cst_in_and_out", clips=[2])
        item = self.items[1]
        self.assertEqual(labels(item), list(engine.LABELS))
        self.assertIn("the clip had no NOLGIA grade", out["changed"][0]["from"])
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputColorSpace"], "SGAMUT3CINE_COLORSPACE")
        self.assertEqual([n["params"] for n in item.nodes[1:-1]], [{}] * (len(engine.LABELS) - 2))  # SKIN too

    def test_a_new_node_after_a_label(self):
        self.graded_with_dctls()
        settings = {"input_color_space": "davinci_wide_gamut", "input_gamma": "davinci_intermediate",
                    "output_color_space": "awg3", "output_gamma": "logc3", "tone_mapping": "none"}
        out = self.run_fx(place="after", after="sat", label="TO LOGC3", settings=settings, clips=[1])
        item = self.items[0]
        self.assertEqual(labels(item)[5:9], ["CONTRAST", "SAT", "TO LOGC3", "LUMA SAT"])
        self.assertEqual(node(item, "TO LOGC3")["params"]["ofx"]["outputGamma"], "LOGC_EI800_GAMMA")
        self.assertEqual(out["changed"][0]["changed"][0]["was"], "a new node")
        self.assertEqual(out["left_to_resolve"]["gamut_mapping"], "None")
        self.assertNotIn("tone_mapping", out["left_to_resolve"])
        self.assertEqual([c["converts"] for c in out["changed"][0]["conversions"]], ["in", "out", "out"])
        self.assertTrue(out["changed"][0]["double_conversion"])  # DWG to LogC3 and CST OUT both leave DWG
        self.assertIn("more than once", out["say"])

    def test_a_missing_label_is_skipped_and_nothing_changed_fails(self):
        self.graded_with_dctls()
        settings = {k: v for k, v in fx.WORKING.items()}
        settings.update(output_color_space="rec709", output_gamma="gamma_2_4")
        with self.assertRaises(CommandError) as caught:
            self.run_fx(place="after", after="PRINT", settings=settings)
        self.assertIn("has no node labelled PRINT", str(caught.exception))
        self.assertEqual(len(caught.exception.result["skipped"]), 2)
        self.assertEqual([i.current for i in self.items], ["NOLGIA grade"] * 2)

    def test_what_reads_back_wrong_is_undone(self):
        self.graded_with_dctls()
        self.items[0].ignore_ofx = True  # Resolve took the .drx but shows no Resolve FX on the node
        out = self.run_fx(place="cst_in_and_out")
        self.assertEqual([c["clip"] for c in out["changed"]], [2])
        self.assertIn("reads back with no Resolve FX", out["skipped"][0]["why"])
        self.assertIn("it is back on NOLGIA grade", out["skipped"][0]["why"])
        self.assertEqual(self.items[0].current, "NOLGIA grade")
        self.assertEqual(self.items[0].versions, ["Version 1", "NOLGIA grade"])
        self.assertTrue(node(self.items[0], "CST IN")["params"][drx.LUT_PATH].endswith(".dctl"))

    def test_a_still_of_another_clip_is_not_used(self):
        self.graded_with_dctls()
        engine.Grader(self.ops).run(engine.validate_args({"action": "fx", "fx": "cst", "place": "after",
                                                          "after": "SAT", "clips": [2], "settings": dict(
                                                              fx.WORKING, output_color_space="rec709",
                                                              output_gamma="gamma_2_4")}))
        self.ops.grab_other = self.items[1]  # 15 nodes: not clip 1's grade
        with self.assertRaises(CommandError) as caught:
            self.run_fx(place="cst_in", clips=[1])
        self.assertIn("is not A_SLOG3.mov's grade", str(caught.exception))

    def test_a_colour_managed_project_refuses_cst_in(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        with self.assertRaises(CommandError) as caught:
            self.run_fx(place="cst_in")
        self.assertIn("convert it twice", str(caught.exception))

    def test_rec709_one_sided_and_a_display_look_are_said(self):
        engine.Grader(self.ops).run(engine.validate_args({"camera": "rec709", "transform": "dctl", "clips": [1],
                                                          "look": "kodak-2383-print"}))
        out = self.run_fx(place="cst_out", clips=[1])
        self.assertIn("Clip 1 is Rec.709", out["say"])
        self.assertIn("Kodak 2383 print (NOLGIA), which ends on a display picture", out["say"])

    def test_inspect_lists_the_resolve_fx_and_their_settings(self):
        self.graded_with_dctls()
        self.run_fx(place="cst_in_and_out", clips=[1])
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "inspect"}))
        first, second = out["clips"]
        self.assertEqual(first["nodes"][0]["fx"], "Color Space Transform")
        self.assertEqual(first["nodes"][0]["fx_settings"], {
            "input_color_space": "sgamut3cine", "input_gamma": "slog3", "output_color_space": "davinci_wide_gamut",
            "output_gamma": "davinci_intermediate", "tone_mapping": "davinci", "gamut_mapping": "none",
            "max_output_nits": 1000.0})
        self.assertIn("read from a gallery still", first["fx_settings"])
        self.assertEqual([c["converts"] for c in first["conversions"]], ["in", "out"])
        self.assertNotIn("fx_settings", second)
        self.assertEqual([(c["by"], c["converts"]) for c in second["conversions"]],
                         [("NOLGIA's DCTL", "in"), ("NOLGIA's DCTL", "out")])
        self.assertIn("cannot read its settings", out["fx_note"])
        self.assertEqual(self.ops.album.stills, [])


class RunHintTest(unittest.TestCase):
    def test_the_two_mistakes(self):
        names = ["__builtins__", "fusion", "media_pool", "project", "project_manager", "resolve", "result", "timeline"]
        said = ops_module.run_hint("Traceback ...\nNameError: name 'graph' is not defined", names)
        self.assertIn("Each run starts afresh with only these names set: fusion, media_pool, project, "
                      "project_manager, resolve, result, timeline.", said)
        said = ops_module.run_hint("  File \"<nolgia run>\", line 3\nSyntaxError: 'return' outside function", names)
        self.assertIn("set `result` to what you want back instead of `return`", said)
        self.assertEqual(ops_module.run_hint("ZeroDivisionError: division by zero", names),
                         "ZeroDivisionError: division by zero")


if __name__ == "__main__":
    unittest.main()
