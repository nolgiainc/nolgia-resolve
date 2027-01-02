# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The grading package: colour science against Resolve's own colour management,
the DCTLs, the DRX writer, the look library, measuring, and the grade command
run against a stand-in Resolve that reads the DRX it is given."""

import json
import math
import os
import re
import shutil
import struct
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)

from nolgia_resolve.core.commands import CommandError, validate
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import cst, dctl, drx, engine, library, looks, measure
from nolgia_resolve.grading import steps as T

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class ColourTest(unittest.TestCase):
    def test_matches_resolves_own_colour_management(self):
        """Resolve Studio 21.1.1's own input transforms, read on a chart (fixture), within 0.0015 DI."""
        with open(os.path.join(FIXTURES, "resolve_cm_21_1_1.json"), encoding="utf-8") as handle:
            fixture = json.load(handle)
        for camera, data in fixture["cameras"].items():
            f = C.acescct_to_dwg if camera == "acescct" else C.camera_to_dwg(camera)
            worst = max(abs(a - b) for p in data["patches"] for a, b in zip(f(p["in"]), p["resolve_di"]))
            self.assertLess(worst, 0.0016, camera)

    def test_curves_round_trip(self):
        for name, (decode, encode) in C.CURVES.items():
            for x in (0.0005, 0.01, 0.18, 1.0, 12.0):
                self.assertAlmostEqual(decode(encode(x)), x, delta=x * 1e-5 + 1e-7, msg=name)

    def test_working_space_grey(self):
        self.assertAlmostEqual(C.di_encode(0.18), 0.336, places=3)
        self.assertAlmostEqual(C.DI_STOP, 0.07329, places=5)

    def test_display_is_exactly_invertible(self):
        for r in (0.0, 0.1, 0.35, 0.6, 0.95):
            for g in (0.05, 0.5, 0.9):
                for b in (0.2, 0.7):
                    back = C.dwg_to_display(C.display_to_dwg([r, g, b]))
                    self.assertLess(max(abs(x - y) for x, y in zip(back, [r, g, b])), 2e-4)

    def test_display_grey(self):
        self.assertAlmostEqual(C.dwg_to_display([C.di_encode(0.18)] * 3)[1], 0.11 ** (1 / 2.4), places=4)

    def test_rec709a_is_the_same_light(self):
        """Rec.709-A: the Gamma 2.4 picture encoded with gamma 1.961, as DaVinci Resolve's own CST encodes it."""
        for rgb in ([C.di_encode(0.18)] * 3, [0.2, 0.45, 0.6], [0.6, 0.4, 0.3], [0.0, 0.0, 0.0], [0.9, 0.9, 0.9]):
            g24 = C.dwg_to_display(rgb)
            g_a = C.dwg_to_display(rgb, C.REC709A_GAMMA)
            for a, b in zip(g_a, g24):
                self.assertAlmostEqual(a, C.regamma(b, 2.4, C.REC709A_GAMMA), places=12)
                self.assertAlmostEqual(C.regamma(a, C.REC709A_GAMMA, 2.4), b, places=12)
        # A Rec.709-A code value sits below the Gamma 2.4 one for the same light: mid grey 0.399 is 0.324 there.
        grey = C.dwg_to_display([C.di_encode(0.18)] * 3)[1]
        self.assertAlmostEqual(C.regamma(grey, 2.4, C.REC709A_GAMMA), grey ** (2.4 / 1.961), places=12)
        self.assertAlmostEqual(C.regamma(grey, 2.4, C.REC709A_GAMMA), 0.324, places=3)


class DctlTest(unittest.TestCase):
    def test_every_file(self):
        files = dctl.all_files()
        self.assertEqual(len(files), len(C.CAMERAS) + 5)
        for name, text in files.items():
            self.assertIn("__DEVICE__ float3 transform(", text, name)
            self.assertEqual(text.count("{"), text.count("}"), name)

    def test_cst_out_for_rec709a(self):
        """CST OUT's DCTL at Rec.709-A is the Gamma 2.4 one with gamma 1.961 in the last step, and nothing else."""
        files = dctl.all_files()
        g24 = files["CST OUT/DWG to Rec.709 (NOLGIA display).dctl"]
        g_a = files["CST OUT/DWG to Rec.709-A (NOLGIA display).dctl"]
        self.assertEqual(g24.count("1.0f / 2.4f"), 3)
        self.assertNotIn("1.961", g24)
        self.assertEqual(g_a.count("1.0f / 1.961f"), 3)
        body = lambda text: text.split("\n", 2)[2]  # without the two header lines (name, what it does)
        self.assertEqual(body(g_a).replace("1.0f / 1.961f", "1.0f / 2.4f"), body(g24))
        self.assertIn("Rec.709-A", g_a.splitlines()[0])
        self.assertEqual(library.CST_OUT_FILES["rec709-a"], "CST OUT/DWG to Rec.709-A (NOLGIA display).dctl")

    def test_cst_in_carries_the_gamut_matrix(self):
        text = dctl.cst_in("slog3")
        for row in C.gamut_matrix("sgamut3cine", "dwg"):
            for value in row:
                self.assertIn(dctl.f(value), text)

    def test_skin_moves_only_skin(self):
        grey = [0.4, 0.4, 0.4]
        self.assertEqual([round(v, 6) for v in dctl.skin_python(grey)], grey)
        blue = C.display_to_dwg([0.2, 0.3, 0.7])
        self.assertLess(max(abs(a - b) for a, b in zip(dctl.skin_python(blue), blue)), 1e-6)


class FilmStepsTest(unittest.TestCase):
    """The optional steps and CST IN with the top held: each Python twin against numbers from the numpy preview the
    owner approved (the regrade of 2026-11-28, its variant M1), on small fixed inputs; and each DCTL's text."""

    def close(self, got, want, delta=2e-8, msg=None):
        self.assertLess(max(abs(a - b) for p, q in zip(got, want) for a, b in zip(p, q)), delta, msg)
        self.assertEqual(len(got), len(want), msg)

    # The preview's settings (M1), as the grade's arguments.
    M1_LUMA_SAT = {"shadows": 0.75, "shadow_end": 0.2, "top": 0.85, "top_start": 0.52, "top_end": 0.68}
    M1_HUE = [{"centre": 161, "width": 12, "hue": 5, "sat": 0.9, "cmax": 0.13},
              {"centre": 116, "width": 13, "sat": 1.25, "lum": 0.18, "hue": -3}]
    L1_HUE = [{"centre": 161, "width": 12, "hue": 5, "sat": 0.9, "cmax": 0.13},
              {"centre": 169, "width": 14, "hue": -9, "sat": 0.85, "cmin": 0.11},
              {"centre": 116, "width": 13, "sat": 1.25, "lum": 0.18, "hue": -3}]
    M1_SKY = {"stops": -0.6, "end": 0.66, "l0": 0.47, "l1": 0.55, "tint": [-0.24, -0.04, 0.2]}

    def test_held_cst_in_matches_the_preview(self):
        display = [[1.0, 0.780392157, 0.529411765], [0.5, 0.5, 0.5], [1.0, 1.0, 1.0], [0.9, 0.2, 0.05], [0.1, 0.3, 0.8],
                   [0.0, 0.0, 0.0], [0.95, 0.95, 0.4], [0.7, 0.55, 0.3]]
        want = [[0.561013224, 0.517265289, 0.461100509], [0.390984687, 0.390984687, 0.390984687],
                [0.591443426, 0.591443426, 0.591443426], [0.491998042, 0.288578928, 0.270426401],
                [0.314027361, 0.361695236, 0.497934895], [0.0, 0.0, 0.0], [0.553758149, 0.547260106, 0.446731431],
                [0.457608617, 0.410200141, 0.340769417]]
        held = [C.display_to_dwg_held(p) for p in display]
        self.close(held, want)
        # The plain inverse throws the backlit hair's blue to -6.1 and the red's green to -2.7: nothing below zero now.
        self.assertLess(min(C.display_to_dwg(display[0])), -6.0)
        self.assertGreaterEqual(min(min(p) for p in held), 0.0)
        # Display white lands near +3.5 stops over grey, not +6.5.
        self.assertAlmostEqual(math.log2(C.di_decode(held[2][1]) / 0.18), 3.5, delta=0.1)
        # Under the fold it is the plain CST IN to the digit, ...
        for p in ([0.5, 0.5, 0.5], [0.3, 0.2, 0.1], [0.2, 0.35, 0.5], [0.6, 0.6, 0.55], [0.45, 0.3, 0.25]):
            self.assertEqual(C.display_to_dwg_held(p), C.display_to_dwg(p), p)
        # ... but where the gamut step's inverse takes a saturated colour below zero in linear Rec.709, it stops at
        # zero there, as the preview does: that colour comes in a little less saturated.
        self.assertNotEqual(C.display_to_dwg_held([0.05, 0.4, 0.6]), C.display_to_dwg([0.05, 0.4, 0.6]))
        self.assertLess(min(C.gamut_uncompress([C.tone_inverse(v ** 2.4) for v in (0.05, 0.4, 0.6)])), 0.0)

    def test_held_cst_in_dctl(self):
        text = dctl.cst_in_rec709_held()
        self.assertIn("_tanhf(d / 1.0f)", text)
        self.assertIn("if (st <= 1.8f) return x;", text)
        self.assertEqual(text.count("_fmaxf(a - gc_inverse("), 3)  # the floor comes after the gamut step's inverse
        self.assertIn("CST IN/Rec.709 top held (NOLGIA display).dctl", dctl.all_files())
        self.assertEqual(library.HELD_FILE, "CST IN/Rec.709 top held (NOLGIA display).dctl")

    def test_luma_sat_matches_the_preview(self):
        s = engine.validate_args({"luma_sat": self.M1_LUMA_SAT})["luma_sat"]
        di = [[0.05, 0.04, 0.03], [0.12, 0.1, 0.06], [0.3, 0.25, 0.2], [0.45, 0.4, 0.33], [0.6, 0.55, 0.5],
              [0.7, 0.62, 0.52], [0.33, 0.336, 0.34]]
        want = [[0.048735384, 0.040922805, 0.033110225], [0.119107118, 0.101181751, 0.065331019], [0.3, 0.25, 0.2],
                [0.45, 0.4, 0.33], [0.598955917, 0.550761879, 0.502567842], [0.693878598, 0.625189529, 0.539328193],
                [0.33, 0.336, 0.34]]
        self.close([T.luma_sat_python(p, s) for p in di], want)

    HUE_IN = [[0.472476396, 0.433539173, 0.394368969], [0.475881905, 0.425543129, 0.353407417],
              [0.489068179, 0.418552658, 0.336537771], [0.579758809, 0.328769633, 0.312325771],
              [0.542658477, 0.34739897, 0.353647451], [0.410392305, 0.395724486, 0.394],
              [0.520875965, 0.468328348, 0.35145979], [0.430717968, 0.528503428, 0.54],
              [0.411284426, 0.439582524, 0.51961947]]  # hues 158, 165, 161, 116, 108, 120, 172, 300, 355 degrees

    def test_hue_bands_match_the_preview(self):
        m1 = [[0.466777017, 0.435888596, 0.397686898], [0.469994255, 0.428115826, 0.357696247],
              [0.485669123, 0.419962818, 0.338569691], [0.64331886, 0.324465888, 0.315509864],
              [0.559625035, 0.347600684, 0.35685257], [0.41788721, 0.401354509, 0.399715817],
              [0.520875965, 0.468328348, 0.35145979], [0.430717968, 0.528503428, 0.54],
              [0.411284426, 0.439582524, 0.51961947]]
        l1 = [m1[0], m1[1], [0.486835257, 0.419969144, 0.340770604], m1[3], m1[4], m1[5],
              [0.535739152, 0.467619895, 0.374846171], m1[7], m1[8]]
        for bands, want in ((self.M1_HUE, m1), (self.L1_HUE, l1)):
            checked = engine.validate_args({"hue_bands": bands})["hue_bands"]
            self.close([T.hue_python(p, checked) for p in self.HUE_IN], want, msg=len(bands))
        # No band: the picture back as it was.
        self.close([T.hue_python(p, []) for p in self.HUE_IN], self.HUE_IN, delta=1e-12)

    def test_vignette_matches_the_preview(self):
        want = [[0.38167688, 0.383782133, 0.387623889, 0.390645111, 0.391731341, 0.390645111, 0.387623889, 0.383782133],
                [0.385028604, 0.391609311, 0.397070933, 0.399514307, 0.399918906, 0.399514307, 0.397070933, 0.391609311],
                [0.389823065, 0.39740028, 0.4, 0.4, 0.4, 0.4, 0.4, 0.39740028],
                [0.391731341, 0.398941571, 0.4, 0.4, 0.4, 0.4, 0.4, 0.398941571],
                [0.389823065, 0.39740028, 0.4, 0.4, 0.4, 0.4, 0.4, 0.39740028],
                [0.385028604, 0.391609311, 0.397070933, 0.399514307, 0.399918906, 0.399514307, 0.397070933, 0.391609311]]
        got = [[T.vignette_python([0.4, 0.4, 0.4], x, y, 8, 6, -0.25)[0] for x in range(8)] for y in range(6)]
        self.close(got, want)

    def test_sky_matches_the_preview_on_a_flat_frame(self):
        s = engine.validate_args({"sky": self.M1_SKY})["sky"]
        pale = T.sky_python([[0.53, 0.52, 0.535] for _ in range(30)], 6, 5, s)
        self.close([pale[y * 6] for y in range(5)],
                   [[0.487348024, 0.487503256, 0.514689535], [0.496724171, 0.494646987, 0.519154367],
                    [0.515357781, 0.508844023, 0.528027515], [0.529006603, 0.519243126, 0.534526954],
                    [0.53, 0.52, 0.535]])
        self.assertEqual(pale[:6], [pale[0]] * 6)  # a row takes it evenly
        warm = T.sky_python([[0.6, 0.45, 0.3] for _ in range(30)], 6, 5, s)
        self.assertEqual(warm, [[0.6, 0.45, 0.3]] * 30)  # a coloured ground is not sky

    def test_halation_matches_the_preview_on_a_flat_frame(self):
        for value, want in (([0.62, 0.58, 0.50], [0.625638055, 0.582340942, 0.501075398]), ([0.3, 0.3, 0.3], [0.3, 0.3, 0.3]),
                            ([0.3, 0.32, -0.02], [0.3, 0.32, 0.0])):
            out = T.halation_python([list(value) for _ in range(20)], 5, 4, 0.15)
            self.close(out, [want] * 20, msg=value)

    def test_halation_bleeds_red_around_bright_light(self):
        w, h = 600, 40  # its widths are shares of the frame width: 2.4 and 7.2 px here
        dark, lamp = [0.3, 0.3, 0.3], [C.di_encode(4.0)] * 3
        pixels = [lamp if 280 <= x < 320 and 10 <= y < 30 else dark for y in range(h) for x in range(w)]
        out = T.halation_python(pixels, w, h, 0.15)
        near, further, far = out[20 * w + 322], out[20 * w + 330], out[20 * w + 500]
        self.assertGreater(near[0] - 0.3, 3 * (near[2] - 0.3))  # red-orange
        self.assertGreater(near[0], 0.32)
        self.assertGreater(near[0], further[0])
        self.assertGreater(further[0], 0.3)
        self.assertEqual(far, [0.3, 0.3, 0.3])
        self.assertEqual(out[19 * w + 277], out[20 * w + 322])  # opposite pairs: the same bleed a half turn round

    def test_points_sample_a_gaussian(self):
        for points in (T.SKY_POINTS, T.HALATION_NARROW, T.HALATION_WIDE):
            n = float(len(points))
            self.assertLess(abs(sum(x for x, _ in points) / n), 0.05)
            self.assertLess(abs(sum(y for _, y in points) / n), 0.05)
            self.assertAlmostEqual(sum(x * x + y * y for x, y in points) / n / 2.0, 1.0, delta=0.06)
        # Read on a frame, a softened step edge follows a Gaussian's: half way at the edge, about 84% one sigma in.
        w, h, sigma = 120, 120, 8.0
        step = [1.0 if x >= 60 else 0.0 for y in range(h) for x in range(w)]
        soft = T.points_mean(step, w, h, T.offsets(T.SKY_POINTS, sigma))
        row = soft[60 * w:61 * w]
        self.assertAlmostEqual((row[59] + row[60]) / 2.0, 0.5, delta=0.1)
        self.assertAlmostEqual(row[68], 0.84, delta=0.1)
        self.assertEqual((row[30], row[90]), (0.0, 1.0))
        self.assertEqual([T.round_away(v) for v in (0.5, -0.5, 1.49, -2.5)], [1, -1, 1, -3])

    def test_every_step_writes_a_dctl(self):
        args = engine.validate_args({"luma_sat": self.M1_LUMA_SAT, "hue_bands": self.L1_HUE, "vignette": -0.25,
                                     "sky": self.M1_SKY, "halation": 0.15})
        files = T.files(args)
        self.assertEqual(sorted(files), ["HALATION", "HUE", "LUMA SAT", "SKY", "VIGNETTE"])
        for label, (name, text) in files.items():
            self.assertTrue(name.startswith("Steps/") and name.endswith(".dctl"), name)
            self.assertFalse(set(name) & set("(),;\"'"), name)
            self.assertIn("__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, ", text)
            self.assertEqual(text.count("{"), text.count("}"), label)
            self.assertEqual(text.count("("), text.count(")"), label)
            self.assertIn("// Settings: ", text)
        for label in ("SKY", "HALATION"):  # they read the pixels around
            self.assertIn("__TEXTURE__ p_TexR, __TEXTURE__ p_TexG, __TEXTURE__ p_TexB)", files[label][1])
        self.assertIn("for (int i = 0; i < 24; ++i)", files["SKY"][1])
        self.assertIn("for (int i = 0; i < 32; ++i)", files["HALATION"][1])
        self.assertIn("for (int i = 0; i < 48; ++i)", files["HALATION"][1])
        self.assertEqual(files["HUE"][1].count("w = band(h, "), 3)
        self.assertIn("w = band(h, 169.0f, 14.0f) * cw;\n    w *= _saturatef((c - 0.11f) / 0.04f);", files["HUE"][1])
        for word in ("TIMELINE_FRAME_INDEX", "RAND("):  # as a LUT a DCTL has no frame number: nothing relies on one
            self.assertNotIn(word, "".join(t for _, t in files.values()))
        # The same settings, the same file; other settings, another file.
        self.assertEqual(T.files(args)["SKY"][0], files["SKY"][0])
        self.assertNotEqual(T.vignette_dctl(-0.3)[0], files["VIGNETTE"][0])
        self.assertEqual(T.files(engine.validate_args({})), {})


def decode_drx(text):
    """[(label, {param id: value})] from a .drx this plugin wrote."""
    body = re.search(r"<pClipFullVer>.*?<Body>([0-9a-f]+)</Body>", text, re.S).group(1)
    raw = bytes.fromhex(body)
    assert raw[0] == 0x81
    message = drx.unstored(raw[1:])
    graph = dict((f, v) for f, w, v in drx.decode(message) if f == 1)[1]
    nodes = []
    for field, wire, value in drx.decode(graph):
        if field != 7:
            continue
        node = dict((f, v) for f, w, v in drx.decode(value))
        label = node.get(6, b"").decode("utf-8")
        params = {}
        g1 = [v for f, w, v in drx.decode(node[9]) if f == 1][0]
        g6 = [v for f, w, v in drx.decode(g1) if f == 6][0]
        g2 = [v for f, w, v in drx.decode(g6) if f == 2][0]
        for f, w, v in drx.decode(g2):
            if f != 3:
                continue
            p = dict((ff, vv) for ff, ww, vv in drx.decode(v))
            inner = drx.decode(p[2])[0]
            if inner[0] == 1:
                params[p[1]] = struct.unpack("<f", inner[2])[0]
            elif inner[0] == 2:
                params[p[1]] = inner[2]
            else:
                params[p[1]] = inner[2].decode("utf-8")
        ofx = drx.read_ofx(node.get(10, b""))
        if ofx:
            params["ofx"] = ofx
        nodes.append((label, params))
    return nodes


class DrxTest(unittest.TestCase):
    def test_stored_frame_round_trip(self):
        for size in (0, 10, 200 * 1024):
            data = bytes(range(256)) * (size // 256) + bytes(size % 256)
            self.assertEqual(drx.unstored(drx.zstd_stored(data)), data)

    def test_tree_reads_back(self):
        nodes = [drx.Node("CST IN", lut="NOLGIA Grade/CST IN/x.dctl"), drx.Node("BALANCE", offset=[0.1, 0, -0.2]),
                 drx.Node("CONTRAST", contrast=1.2, pivot=0.336), drx.Node("SAT", saturation=0.9),
                 drx.Node("LOOK", lut="NOLGIA Grade/Looks/Print/Warm Print 60%.dctl")]
        out = decode_drx(drx.drx_text(nodes))
        self.assertEqual([label for label, _ in out], ["CST IN", "BALANCE", "CONTRAST", "SAT", "LOOK"])
        self.assertEqual(out[0][1][drx.LUT_PATH], "NOLGIA Grade\\CST IN\\x.dctl")
        self.assertEqual(out[0][1][drx.LUT_KIND], 8)
        self.assertAlmostEqual(out[1][1][drx.OFFSET[0]], 0.1, places=6)
        self.assertNotIn(drx.OFFSET[1], out[1][1])  # zero is not written
        self.assertAlmostEqual(out[2][1][drx.CONTRAST], 1.2, places=6)
        self.assertAlmostEqual(out[3][1][drx.SATURATION], 0.9, places=6)

    def test_a_color_space_transform_node(self):
        """CST IN and CST OUT as Resolve writes the Color Space Transform: its id, a new instance per node, and every
        setting by the name Resolve keeps it under. CST OUT is Resolve's own DaVinci output transform: DaVinci tone
        mapping from the 1000 nit working luminance and the forward OOTF (docs/resolve-fx.md)."""
        out = decode_drx(drx.drx_text([cst.cst_in("slog3"), drx.Node("BALANCE"), cst.cst_out()]))
        self.assertEqual([label for label, _ in out], ["CST IN", "BALANCE", "CST OUT"])
        self.assertEqual(out[0][1]["ofx"], {
            "plugin": "com.blackmagicdesign.resolvefx.colorspacetransformv2", "gmType": "GM_NONE",
            "inputColorSpace": "SGAMUT3CINE_COLORSPACE", "inputGamma": "SONY_SLOG3_GAMMA",
            "outputColorSpace": "DWG_COLORSPACE", "outputGamma": "DAV_INTER_OETF_GAMMA",
            "resolvefxVersion": cst.RESOLVEFX_VERSION, "tmType": "TM_DRT_V2",
            "isDstLumMaxCustomEnabled": True, "dstLumMax": 1000.0})
        self.assertNotIn(drx.LUT_PATH, out[0][1])
        self.assertNotIn("ofx", out[1][1])
        self.assertEqual(out[2][1]["ofx"], {
            "plugin": "com.blackmagicdesign.resolvefx.colorspacetransformv2", "gmType": "GM_NONE",
            "inputColorSpace": "DWG_COLORSPACE", "inputGamma": "DAV_INTER_OETF_GAMMA",
            "outputColorSpace": "REC709_COLORSPACE", "outputGamma": "TWOPOINTFOUR_GAMMA",
            "resolvefxVersion": cst.RESOLVEFX_VERSION, "tmType": "TM_DRT_V2", "doFwdOOTF": True,
            "isSrcLumMaxCustomEnabled": True, "srcLumMax": 1000.0})
        # A Rec.709 clip comes in through CST OUT's inverse.
        back = cst.cst_in("rec709").ofx.params
        self.assertEqual((back["inputColorSpace"], back["inputGamma"], back["doInvOOTF"], back["dstLumMax"]),
                         ("REC709_COLORSPACE", "TWOPOINTFOUR_GAMMA", True, 1000.0))
        text = drx.drx_text([cst.cst_in("slog3"), cst.cst_out()])
        instances = re.findall(r"OfxImageEffectContextFilter_[0-9a-f-]{36}_\d", bytes.fromhex(
            re.search(r"<Body>([0-9a-f]+)</Body>", text).group(1))[1:].decode("latin-1"))
        self.assertEqual(len(set(instances)), 2)
        self.assertTrue(instances[0].endswith("_1") and instances[1].endswith("_2"))

    def test_the_ofx_bytes_are_resolves_own(self):
        """A node written here is byte for byte the node DaVinci Resolve 21.1.1 exported after applying it, all but
        the instance UUID, which Resolve makes its own (fixtures/resolve_cst_21_1_1.json)."""
        with open(os.path.join(FIXTURES, "resolve_cst_21_1_1.json"), encoding="utf-8") as handle:
            nodes = json.load(handle)["nodes"]
        uuid_re = rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        for name, node in nodes.items():
            theirs = bytes.fromhex(node["settings_hex"])
            settings = [(drx.NODE_KIND, [(2, 0, 2)])] + drx.Ofx(cst.PLUGIN, node["params"]).settings(node["node_id"])
            ours = drx.encode([(1, 2, [(1, 0, sid), (2, 2, value)]) for sid, value in settings])
            self.assertEqual(re.sub(uuid_re, b"-", ours), re.sub(uuid_re, b"-", theirs), name)
            self.assertEqual(drx.read_ofx(theirs), dict(node["params"], plugin=cst.PLUGIN), name)

    def test_ofx_values(self):
        """Each kind of value in its own field of Resolve's OFXParamValueType; anything else is refused by name."""
        params = {"on": True, "off": False, "count": 7, "below": -3, "gain": 0.25, "mode": "MODE_A"}
        out = decode_drx(drx.drx_text([drx.Node("FX", ofx=drx.Ofx("com.example.fx", params))]))
        self.assertEqual(out[0][1]["ofx"], dict(params, plugin="com.example.fx"))
        self.assertEqual([type(out[0][1]["ofx"][k]) for k in ("on", "count", "gain")], [bool, int, float])
        self.assertEqual(drx.ofx_value(True), [(3, 0, 1)])
        self.assertEqual(drx.ofx_value(-3), [(1, 0, 5)])  # sint32: zigzag
        self.assertEqual(drx.ofx_value(0.25), [(2, 1, struct.pack("<d", 0.25))])
        self.assertEqual(drx.ofx_value("A"), [(5, 2, b"A")])
        with self.assertRaises(ValueError) as caught:
            drx.Ofx(cst.PLUGIN, {"satKnee": [1]}).settings(1)
        self.assertIn("satKnee", str(caught.exception))

    def test_xml_shape(self):
        text = drx.drx_text([drx.Node("A")], 3840, 2160, "a & b")
        self.assertTrue(text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertIn("<Width>3840</Width>", text)
        self.assertIn("a &amp; b", text)
        self.assertEqual(text.count("<Body>81"), 2)


TRADEMARKS = ("kodak", "fuji", "fujifilm", "ilford", "agfa", "cinestill", "portra", "ektar", "vision3", "eterna", "velvia",
              "provia", "superia", "reala", "tri-x", "hp5", "arri", "alexa", "kodachrome", "2383", "3513", "k1s1")


class LooksTest(unittest.TestCase):
    def test_maker_names_are_marked(self):
        """A look named after a stock or camera says it is NOLGIA's emulation of it, and the library carries the
        non-affiliation line (the industry's style, e.g. a stock's name followed by the plugin's)."""
        self.assertIn("not affiliated with or endorsed by", looks.NON_AFFILIATION)
        for look in looks.LOOKS:
            named = [w for w in TRADEMARKS
                     if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(w), look.name.lower())]
            if named:
                self.assertTrue(look.name.endswith("(NOLGIA)"), look.name)
                self.assertTrue(look.emulates, look.name)
            else:
                self.assertFalse(look.name.endswith("(NOLGIA)"), look.name)
        self.assertIn(looks.NON_AFFILIATION, looks.cube_text(looks.LOOKS[0], size=2))

    def test_library(self):
        self.assertEqual(len(set(look.slug for look in looks.LOOKS)), len(looks.LOOKS))
        self.assertTrue(set(look.family for look in looks.LOOKS) <= set(looks.FAMILIES))

    def test_every_look_is_sane(self):
        tinted = {"kodak-2383-print-warm", "kodak-2383-print-cool", "cross-process", "teal-orange", "day-for-night",
                  "golden-hour", "faded-film", "kodak-portra-400", "classic-print"}
        for look in looks.LOOKS:
            f = look.function
            grey = C.dwg_to_display(f([C.di_encode(0.18)] * 3))
            if look.slug not in tinted:
                self.assertLess(max(grey) - min(grey), 0.02, look.slug)
            if look.slug != "day-for-night":
                self.assertAlmostEqual(grey[1], 0.399, delta=0.04, msg=look.slug)
            lo = C.dwg_to_display(f([C.di_encode(0.18 / 64)] * 3))
            hi = C.dwg_to_display(f([C.di_encode(0.18 * 64)] * 3))
            self.assertLess(max(lo), 0.2, look.slug)
            self.assertGreater(min(hi), 0.75, look.slug)

    def test_cube(self):
        text = looks.cube_text(looks.BY_SLUG["neutral-film"], size=5)
        lines = [l for l in text.splitlines() if l and l[0].isdigit()]
        self.assertEqual(len(lines), 125)
        self.assertIn("LUT_3D_SIZE 5", text)
        self.assertIn("ACEScct", looks.cube_text(looks.BY_SLUG["neutral-film"], 3, "acescct"))


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nolgia-lut-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_install(self):
        self.assertGreater(library.install_base(self.root), 0)
        self.assertEqual(library.install_base(self.root), 0)  # unchanged files are not rewritten
        warm = looks.find("warm-print")
        stem = "Kodak 2383 print warm timing NOLGIA"  # no comma or bracket: a DEFINE_LUT path cannot have them
        path = library.install_look(self.root, warm, 0.6)
        self.assertEqual(path, "NOLGIA Grade/Looks/Print/%s 60%%.dctl" % stem)
        folder = os.path.join(self.root, "NOLGIA Grade", "Looks", "Print")
        names = sorted(os.listdir(folder))
        self.assertIn(stem + ".cube", names)
        self.assertIn(stem + " 10%.dctl", names)
        with open(os.path.join(folder, stem + " 60%.dctl"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("DEFINE_LUT(look, %s.cube)" % stem, text)
        self.assertIn("0.60", text)
        self.assertEqual(library.install_look(self.root, warm, 1.0), "NOLGIA Grade/Looks/Print/%s.cube" % stem)
        self.assertEqual(library.install_look(self.root, warm, 0.37), "NOLGIA Grade/Looks/Print/%s 37%%.dctl" % stem)
        for look in looks.LOOKS:
            self.assertFalse(set(looks.file_stem(look)) & set("(),;"), look.name)


def write_tiff(path, w, h, pixels, bits=16):
    top, fmt = (65535, "<HHH") if bits == 16 else (255, "<BBB")
    data = b"".join(struct.pack(fmt, *(max(0, min(top, int(round(c * top)))) for c in p)) for p in pixels)
    off = 8 + len(data)
    entries = [(256, 4, 1, w), (257, 4, 1, h), (258, 3, 1, bits), (259, 3, 1, 1), (262, 3, 1, 2), (273, 4, 1, 8),
               (277, 3, 1, 3), (278, 4, 1, h), (279, 4, 1, len(data))]
    out = b"II*\x00" + struct.pack("<I", off) + data + struct.pack("<H", len(entries))
    for tag, kind, n, value in entries:
        out += struct.pack("<HHIHH", tag, kind, n, value, 0) if kind == 3 else struct.pack("<HHII", tag, kind, n, value)
    with open(path, "wb") as handle:
        handle.write(out + struct.pack("<I", 0))


def scene(gains=(1.0, 1.0, 1.0), stops=0.0, w=64, h=36):
    """A synthetic frame in DI: a dark background, a white shirt, a lit face, as scene light times gains."""
    k = 2.0 ** stops
    face = C.mat_vec(C.REC709_TO_DWG, [0.52, 0.32, 0.22])
    shirt = C.mat_vec(C.REC709_TO_DWG, [0.55, 0.55, 0.55])
    pixels = []
    for y in range(h):
        for x in range(w):
            if x < w // 3:
                lin = shirt
            elif x < 2 * w // 3 and y < h // 2:
                lin = face
            else:
                lin = [0.004 + 0.0005 * ((x * 7 + y * 3) % 11)] * 3
            pixels.append([C.di_encode(max(v * k * g, 0.0)) for v, g in zip(lin, gains)])
    return pixels


class MeasureTest(unittest.TestCase):
    def test_tiff_reader(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "a.tif")
            write_tiff(path, 4, 2, [(0.1, 0.2, 0.3)] * 4 + [(1.0, 0.5, 0.0)] * 4)
            grid = measure.read_tiff_grid(path, cols=4, rows=2)
            self.assertAlmostEqual(grid[0][2], 0.3, places=4)
            self.assertAlmostEqual(grid[7][0], 1.0, places=4)
        finally:
            shutil.rmtree(tmp)

    def test_a_cast_and_exposure_are_found(self):
        base = measure.measure(scene())
        cool = measure.measure(scene(gains=(0.86, 1.0, 1.18), stops=-0.8))
        shift = [a - b for a, b in zip(measure.cast_stops(cool["white"]), measure.cast_stops(base["white"]))]
        expected = [-math.log2(g) for g in (0.86, 1.0, 1.18)]
        mean = sum(expected) / 3
        for a, b in zip(shift, [e - mean for e in expected]):
            self.assertAlmostEqual(a, b, delta=0.01)
        wr, wg, wb = C.npm(*C.GAMUTS["dwg"])[1]
        self.assertAlmostEqual(math.log2(cool["white_y"] / base["white_y"]), -0.8 + math.log2(wr * 0.86 + wg + wb * 1.18),
                               delta=0.02)

    def test_skin_is_found_whatever_the_cast(self):
        """Skin is picked after the white's cast is taken out, so a cast does not change which pixels count."""
        a = measure.measure(scene())
        b = measure.measure(scene(gains=(0.8, 1.0, 1.25), stops=-1.0))
        self.assertIn("skin", a)
        self.assertIn("skin", b)
        self.assertAlmostEqual(a["skin_share"], b["skin_share"], delta=0.01)

    def test_skin_says_where_it_is(self):
        """The points taken as skin are kept by place, for the finished picture's check to read skin there."""
        grid = scene()
        m = measure.measure(grid)
        self.assertEqual(len(m["skin_at"]), round(m["skin_share"] * len(grid)))
        w = 64
        for i in m["skin_at"]:
            x, y = i % w, i // w
            self.assertTrue(w // 3 <= x < 2 * w // 3 and y < 18, (x, y))  # the face, and nothing else


# ------------------------------------------------------------ the finished picture

W, H = measure.GRID  # a still the size of the grid: every pixel is a grid point, so the numbers are exact


def ramp(lo, hi, count, tint=(1.0, 1.0, 1.0)):
    """count display pixels from lo to hi, grey (or tinted)."""
    return [[(lo + (hi - lo) * i / (count - 1.0)) * t for t in tint] for i in range(count)]


def inside_picture():
    return ramp(0.05, 0.85, W * H)


def clipped_picture():
    """The lowest 81 rows a ramp, the top 9 (a tenth of the frame) a window with its red at the very top."""
    return ramp(0.05, 0.85, W * 81) + [[1.0, 0.98, 0.96]] * (W * 9)


def flat_picture():
    return ramp(0.30, 0.60, W * H)


def warm_tops_picture():
    """A grey ramp, and warm light in the brightest tenth: the tops apart, the bottoms level."""
    return ramp(0.05, 0.70, W * 81) + [[0.88, 0.80, 0.70]] * (W * 9)


def blue_blacks_picture():
    return [[0.02, 0.04, 0.08]] * (W * 9) + ramp(0.10, 0.80, W * 81)


class ScopesTest(unittest.TestCase):
    """scopes.py: scopecheck's reading of a finished picture, on stills with known numbers."""

    def setUp(self):
        from nolgia_resolve.grading import scopes
        self.S = scopes
        self.tmp = tempfile.mkdtemp(prefix="nolgia-scopes-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def still(self, pixels, w=W, h=H, bits=16):
        path = os.path.join(self.tmp, "f.tif")
        write_tiff(path, w, h, pixels, bits)
        return self.S.read_still(path)

    def check(self, pixels, skin=None, why=None):
        return self.S.check([self.still(pixels)], skin, why)

    def test_inside_the_table(self):
        out = self.check(inside_picture())
        self.assertTrue(out["read"])
        self.assertEqual(out["outside"], [])
        rows = out["rows"]
        self.assertEqual(rows["shadows"], {"value": 9.0, "status": "inside"})  # 0.05 + 0.8 * 5%
        self.assertEqual((rows["highlights"]["value"], rows["highlights"]["status"]), (0.0, "inside"))
        self.assertEqual(rows["clipping"]["value"], 0.0)
        self.assertEqual(rows["parade"]["tops"], [84.6, 84.6, 84.6])
        self.assertEqual(rows["parade"]["bottoms"], [5.4, 5.4, 5.4])
        self.assertEqual(rows["parade"]["status"], "reported")
        self.assertEqual(rows["saturation"], {"mean": 0.0, "p95": 0.0, "status": "reported"})
        self.assertEqual(rows["skin"]["status"], "not_read")
        self.assertEqual(out["waveform"]["p50"], 45.0)
        self.assertIsNone(self.S.sentence(3, out))

    def test_clipped(self):
        out = self.check(clipped_picture())
        rows = out["rows"]
        self.assertEqual(out["outside"], ["highlights", "clipping"])
        self.assertEqual(rows["highlights"]["value"], 10.0)
        self.assertEqual(rows["highlights"]["by"], 8.0)
        self.assertEqual(rows["highlights"]["reach"], 98.3)  # the window's level
        self.assertEqual(rows["clipping"]["channels"], {"r": [0.0, 10.0], "g": [0.0, 0.0], "b": [0.0, 0.0]})
        self.assertEqual((rows["clipping"]["value"], rows["clipping"]["by"]), (10.0, 9.9))
        self.assertEqual(rows["clipping"]["pixels"], W * H)
        self.assertEqual(rows["shadows"]["status"], "inside")
        self.assertEqual(rows["parade"]["status"], "reported")
        self.assertEqual(rows["parade"]["tops_apart"], 4.0)  # tops 100, 98, 96
        self.assertEqual(self.S.sentence(3, out),
                         "Clip 3: highlights reach 98%, the table stops near 90 (10% of the frame is over 90%, where "
                         "the sun, lamps, windows and speculars take about 2%); 10% of the red channel is clipped at "
                         "white.")

    def test_low_contrast(self):
        out = self.check(flat_picture())
        self.assertEqual(out["outside"], ["shadows"])
        self.assertEqual(out["rows"]["shadows"], {"value": 31.5, "status": "outside", "side": "over", "by": 21.5})
        self.assertEqual(self.S.sentence(2, out),
                         "Clip 2: the darkest 5% sit at 31.5%, over the 10% where shadows that hold detail sit (a "
                         "lifted or flat picture, unless meant).")

    def test_crushed(self):
        out = self.check([[0.0, 0.0, 0.0]] * (W * 18) + ramp(0.05, 0.85, W * 72))
        rows = out["rows"]
        self.assertEqual(rows["shadows"], {"value": 0.0, "status": "outside", "side": "under", "by": 5.0})
        self.assertEqual(rows["clipping"]["channels"]["g"], [20.0, 0.0])
        self.assertTrue(self.S.sentence(1, out).startswith(
            "Clip 1: the darkest 5% sit at 0%, under the 5 to 10% where shadows hold detail; 20% of the red channel "
            "is clipped at black, 20% of the green at black and 20% of the blue at black."))

    def test_tops_apart_are_reported_not_flagged(self):
        """Warm light that was meant parts the tops; the check cannot tell it from a cast, so it only reports."""
        out = self.check(warm_tops_picture())
        pa = out["rows"]["parade"]
        self.assertEqual(pa["status"], "reported")
        self.assertEqual(out["outside"], [])
        self.assertEqual((pa["tops"], pa["tops_apart"], pa["bottoms_apart"]), ([88.0, 80.0, 70.0], 18.0, 0.0))
        self.assertNotIn("apart", pa)
        self.assertNotIn("by", pa)
        self.assertEqual(out["rows"]["highlights"]["status"], "inside")
        self.assertIsNone(self.S.sentence(4, out))

    def test_bottoms_apart_are_reported_not_flagged(self):
        out = self.check(blue_blacks_picture())
        pa = out["rows"]["parade"]
        self.assertEqual(pa["status"], "reported")
        self.assertEqual(out["outside"], [])
        self.assertEqual((pa["bottoms"], pa["bottoms_apart"]), ([2.0, 4.0, 8.0], 6.0))
        self.assertNotIn("apart", pa)
        self.assertNotIn("by", pa)
        self.assertIsNone(self.S.sentence(5, out))

    def test_tops_apart_with_the_rest_inside_sit_inside_the_table(self):
        out = self.check(warm_tops_picture(), skin=[(0.70, 0.55, 0.45)] * 200)
        self.assertEqual(out["rows"]["parade"]["tops_apart"], 18.0)
        self.assertEqual(dict((r, out["rows"][r]["status"]) for r in self.S.ROWS),
                         {"shadows": "inside", "highlights": "inside", "clipping": "inside", "parade": "reported",
                          "skin": "inside", "saturation": "reported"})
        said = self.S.summary({1: out}, [1])
        self.assertEqual((said["outside"], said["unread"]), ([], []))
        self.assertEqual(said["say"], "The finished picture of the clip sits inside the scopes' table (shadows, "
                                      "highlights, clipping, and skin where the grade found it).")

    def test_clipping_is_counted_on_every_pixel(self):
        """Two one-pixel columns at white, between the grid's points: the grid sees none of it, the count sees all."""
        w, h = 3 * W, 3 * H
        pixels = [[1.0] * 3 if x in (0, 240) else [0.5] * 3 for y in range(h) for x in range(w)]
        still = self.still(pixels, w, h)
        self.assertFalse(any(max(p) > 0.9 for p in still["grid"]))
        out = self.S.check([still])
        self.assertEqual(out["rows"]["highlights"]["value"], 0.0)
        self.assertEqual(out["rows"]["clipping"]["channels"]["r"], [0.0, round(2 * h * 100.0 / (w * h), 3)])
        self.assertEqual(out["rows"]["clipping"]["status"], "outside")
        self.assertEqual(out["points"], W * H)
        self.assertEqual(out["rows"]["clipping"]["pixels"], w * h)

    def test_the_ends_of_an_8_bit_still(self):
        values = [0.0, 1 / 255.0, 2 / 255.0, 0.5, 253 / 255.0, 254 / 255.0, 1.0]
        still = self.still([[v] * 3 for v in values] * 10, 70, 1, bits=8)
        self.assertEqual(still["ends"]["g"], (20, 20))  # 0 and 1, 254 and 255
        still16 = self.still([[v] * 3 for v in values] * 10, 70, 1)
        # 16 bits: 1/255 and 254/255 are codes 257 and 65278, 2 codes past the count's edges (255 and 65280)
        self.assertEqual(still16["ends"]["g"], (10, 10))

    def test_frames_are_pooled(self):
        a, b = self.still(inside_picture()), self.still(clipped_picture())
        out = self.S.check([a, b])
        self.assertEqual(out["frames"], 2)
        self.assertEqual(out["rows"]["highlights"]["value"], 5.0)
        self.assertEqual(out["rows"]["clipping"]["channels"]["r"], [0.0, 5.0])

    def test_skin(self):
        lit = [(0.70, 0.55, 0.45)] * 200
        out = self.check(inside_picture(), skin=lit)
        sk = out["rows"]["skin"]
        self.assertEqual((sk["value"], sk["status"], sk["points"]), (57.5, "inside", 200))
        self.assertEqual(sk["share"], round(200 * 100.0 / (W * H), 2))
        self.assertIsNotNone(sk["hue_off_skin_line_deg"])
        backlit = self.check(inside_picture(), skin=[(0.45, 0.33, 0.27)] * 200)
        sk = backlit["rows"]["skin"]
        self.assertEqual((sk["value"], sk["status"], sk["side"], sk["by"]), (35.1, "outside", "under", 14.9))
        self.assertEqual(self.S.sentence(2, backlit),
                         "Clip 2: skin highlights sit at 35.1%, under the 50 to 75% of one official source (on 200 "
                         "points the grade measured as skin, by colour: check that they are skin).")
        grey = self.check(inside_picture(), skin=[(0.6, 0.6, 0.6)] * 200)["rows"]["skin"]
        self.assertIsNone(grey["hue_off_skin_line_deg"])  # a black and white look: no hue to read
        few = self.check(inside_picture(), skin=[(0.7, 0.55, 0.45)] * 5)["rows"]["skin"]
        self.assertEqual(few["status"], "not_read")

    def test_the_words_never_say_the_grade_is_wrong(self):
        per = {}
        for n, pixels in enumerate((inside_picture(), clipped_picture(), flat_picture(), warm_tops_picture(),
                                    blue_blacks_picture()), start=1):
            per[n] = self.check(pixels)
            say = self.S.sentence(n, per[n])
            if say:
                per[n]["say"] = say
        per[6] = {"read": False, "why": "DaVinci Resolve exported no frame"}
        out = self.S.summary(per, [1, 2, 3, 4, 5, 6])
        self.assertEqual((out["outside"], out["unread"]), ([2, 3], [6]))
        self.assertIn("not targets", out["say"])
        self.assertIn("it changed nothing in the grade", out["say"])
        self.assertIn("The finished picture of clip 6 could not be read (DaVinci Resolve exported no frame), so it was "
                      "not checked. The grade itself is done.", out["say"])
        words = out["say"].lower() + " ".join(out["table"].values()).lower()
        for bad in ("wrong", "error", "mistake", "fix", "should", "must", "bad", "fail"):
            self.assertNotIn(bad, words, bad)
        self.assertEqual(set(out["table"]), set(self.S.ROWS) | {"flags"})
        inside = self.S.summary({1: per[1]}, [1])
        self.assertEqual(inside["outside"], [])
        self.assertIn("sits inside the scopes' table", inside["say"])
        many = dict((n, dict(per[2], say="Clip %d: x." % n)) for n in range(1, 14))
        said = self.S.summary(many, list(range(1, 14)))["say"]
        self.assertIn("Clip 10: x.", said)
        self.assertNotIn("Clip 11: x.", said)
        self.assertIn("Clips 11, 12 and 13 also sit outside the table", said)


class ArgsTest(unittest.TestCase):
    def test_defaults(self):
        args = validate("grade", {})
        self.assertEqual(args["action"], "apply")
        self.assertTrue(args["correct"])
        self.assertEqual(args["clips"], "all")
        self.assertEqual(args["camera"], "auto")
        self.assertEqual(args["strength"], 1.0)

    def test_values(self):
        args = engine.validate_args({"clips": [1, 3], "match": 3, "look": "Kodak 2383 print, warm timing", "strength": 60,
                                     "camera": "S-Log3"})
        self.assertEqual((args["clips"], args["match"], args["look"], args["strength"], args["camera"]),
                         ([1, 3], 3, "kodak-2383-print-warm", 0.6, "slog3"))
        self.assertEqual(engine.validate_args({"look": "warm-print"})["look"], "kodak-2383-print-warm")  # old slug

    def test_grade_lut_kind(self):
        from nolgia_resolve.core.commands import CAPABILITIES
        from nolgia_resolve.ops import Ops
        self.assertIn("grade_lut", CAPABILITIES)  # NOLGIA's API sends a LUT grade only to a plugin with this kind
        args = validate("grade_lut", {"lut": "Rec709 Kodak 2383 D65", "strength": 50})
        self.assertEqual((args["lut"], args["strength"]), ("Rec709 Kodak 2383 D65", 0.5))
        self.assertTrue(callable(getattr(Ops, "do_grade_lut", None)))

    def test_refusals(self):
        for bad in ({"action": "paint"}, {"look": "Kodak 2383"}, {"strength": 300}, {"clips": [0]}, {"match": "3"},
                    {"camera": "red"}, {"action": "look"}, {"contrast": 5}, {"trust_white": "all"},
                    {"trust_white": [0]}, {"transform": "lut"}):
            with self.assertRaises(CommandError, msg=bad):
                engine.validate_args(bad)

    def test_transform(self):
        self.assertEqual(engine.validate_args({})["transform"], "native")
        for word, want in (("Resolve", "native"), ("CST", "native"), ("Color Space Transform", "native"),
                           ("DCTL", "dctl"), ("nolgia", "dctl")):
            self.assertEqual(engine.validate_args({"transform": word})["transform"], want, word)
        said = " ".join(engine.describe(engine.validate_args({}))[1])
        self.assertIn("DaVinci Resolve's own Color Space Transform, tone mapping DaVinci", said)
        said = " ".join(engine.describe(engine.validate_args({"look": "kodak-2383-print"}))[1])
        self.assertIn("Kodak 2383 print (NOLGIA) ends on a display picture, so CST OUT is NOLGIA's display DCTL", said)
        said = " ".join(engine.describe(engine.validate_args({"look": "kodak-vision3-250d-5207"}))[1])
        self.assertNotIn("display DCTL", said)
        said = " ".join(engine.describe(engine.validate_args({"transform": "dctl"}))[1])
        self.assertIn("NOLGIA's own DCTLs, as asked", said)

    def test_which_looks_end_on_a_display(self):
        """Prints, reversals, processes, black and white and the creative looks (all on a print) end on a display
        picture; the negatives are scanned to scene light and work under Resolve's own CST OUT."""
        for look in looks.LOOKS:
            self.assertEqual(look.ends_on_display, look.family != "Negative", look.slug)

    def test_describe_says_what_and_what_it_costs(self):
        title, lines = engine.describe(engine.validate_args({"match": 3, "look": "warm-print", "strength": 0.6}))
        text = " ".join(lines)
        self.assertIn("matched to clip 3", text)
        self.assertIn("Kodak 2383 print, warm timing (NOLGIA) at 60%", text)
        self.assertIn("no NOLGIA credits", text)
        self.assertIn("Versions menu", text)
        self.assertIn("left as it was shot", text)
        self.assertNotIn("however far off", text)
        said = " ".join(engine.describe(engine.validate_args({"match": 3, "trust_white": [4]}))[1])
        self.assertIn("Clip 4: balanced on its own white however far off it is", said)

    def test_the_optional_steps_are_off_unless_asked(self):
        args = engine.validate_args({})
        self.assertEqual((args["luma_sat"], args["hue_bands"], args["vignette"], args["sky"], args["halation"],
                          args["exposure_trim"], args["recipe"], args["hold_top"]), (None, None, 0.0, None, 0.0, 0.0, None, True))
        self.assertNotIn("Under the look", " ".join(engine.describe(args)[1]))
        self.assertTrue(engine.validate_args({"hold_top": None})["hold_top"])  # unset is on

    def test_the_optional_steps_checked(self):
        args = engine.validate_args({"exposure_trim": 0.3, "vignette": -0.25, "halation": "0.15", "hold_top": False,
                                     "luma_sat": {"top": 0.85},
                                     "hue_bands": [{"centre": 116, "sat": 1.25, "lum": 0.18}],
                                     "sky": {"stops": -0.6, "tint": [-0.24, -0.04, 0.2]}})
        self.assertEqual((args["exposure_trim"], args["vignette"], args["halation"], args["hold_top"]),
                         (0.3, -0.25, 0.15, False))
        self.assertEqual(args["luma_sat"], {"shadows": None, "shadow_end": 0.22, "top": 0.85, "top_start": 0.5,
                                            "top_end": 0.66})
        self.assertEqual(args["hue_bands"], [{"centre": 116.0, "width": 30.0, "hue": 0.0, "sat": 1.25, "lum": 0.18,
                                              "cmin": None, "cmax": None}])
        self.assertEqual(args["sky"], {"stops": -0.6, "end": 0.55, "l0": 0.48, "l1": 0.56, "cmax": 0.09,
                                       "tint": (-0.24, -0.04, 0.2)})
        said = " ".join(engine.describe(args)[1])
        self.assertIn("Exposure trim: +0.30 stop on top of the exposure the correction sets.", said)
        self.assertIn("Under the look: saturation against luma, 1 hue band, a -0.25 stop vignette, a sky gradient of "
                      "-0.60 stop from the top, halation 0.15.", said)
        band = {"centre": 161}
        for bad in ({"exposure_trim": 4}, {"vignette": -3}, {"vignette": True}, {"halation": 2}, {"luma_sat": 0.8},
                    {"luma_sat": {}}, {"luma_sat": {"shadows": 3}}, {"luma_sat": {"top": 0.8, "top_start": 0.7, "top_end": 0.6}},
                    {"luma_sat": {"mids": 0.9}}, {"hue_bands": {"centre": 161}}, {"hue_bands": [{"width": 10}]},
                    {"hue_bands": [band] * (T.MAX_HUE_BANDS + 1)}, {"hue_bands": [{"centre": 400}]},
                    {"hue_bands": [{"centre": 161, "cmin": 0.2, "cmax": 0.1}]}, {"hue_bands": [{"centre": 161, "gain": 2}]},
                    {"sky": -0.6}, {"sky": {"l0": 0.6, "l1": 0.5}}, {"sky": {"tint": [0.1, 0.2]}},
                    {"sky": {"tint": [0, 0, 5]}}, {"sky": {"blur": 3}}):
            with self.assertRaises(CommandError, msg=bad):
                engine.validate_args(bad)
        with self.assertRaises(CommandError) as caught:
            engine.validate_args({"sky": {"blur": 3}})
        self.assertIn("tint", str(caught.exception))
        with self.assertRaises(CommandError) as caught:
            engine.validate_args({"hue_bands": [band, {"centre": 116, "sat": "a lot"}]})
        self.assertIn("`hue_bands[2].sat`", str(caught.exception))
        self.assertEqual(len(engine.validate_args({"hue_bands": [band] * T.MAX_HUE_BANDS})["hue_bands"]), T.MAX_HUE_BANDS)

    def test_grain_is_fusions_own_and_the_grain_node_says_why_it_is_empty(self):
        # A DCTL on a node cannot make moving grain, so node 12 stays empty; `grain` is Fusion's own Film Grain
        # (tests/test_grading_grain.py).
        self.assertIn("always reads frame 1", T.GRAIN_REFUSED)
        self.assertIn("Fusion's own Film Grain", T.GRAIN_REFUSED)
        for value in ({"amount": 0.003}, True):
            with self.assertRaises(CommandError) as caught:
                engine.validate_args({"grain": value})
            self.assertIn("\"light\"", str(caught.exception))
        self.assertIsNotNone(engine.validate_args({"grain": 0}))

    def test_the_film_print_recipe(self):
        args = engine.validate_args({"lut": "Rec709 Kodak 2383 D65", "recipe": "Film print"})
        self.assertEqual((args["recipe"], args["contrast"], args["saturation"], args["vignette"], args["halation"],
                          args["hold_top"]), ("film print", 0.9, 0.95, -0.25, 0.15, True))
        self.assertEqual(args["luma_sat"], {"shadows": 0.75, "shadow_end": 0.2, "top": 0.85, "top_start": 0.52,
                                            "top_end": 0.68})
        self.assertIsNone(args["hue_bands"])  # a shot's own settings are never filled
        self.assertIsNone(args["sky"])
        self.assertEqual(args["exposure_trim"], 0.0)
        # Every setting it fills can be given instead.
        mine = engine.validate_args({"lut": "Rec709 Kodak 2383 D65", "recipe": "film_print", "contrast": 1.0,
                                     "vignette": -0.1, "hold_top": False, "luma_sat": {"shadows": 0.9}})
        self.assertEqual((mine["contrast"], mine["vignette"], mine["hold_top"], mine["luma_sat"]["shadows"],
                          mine["luma_sat"]["top"], mine["saturation"]), (1.0, -0.1, False, 0.9, None, 0.95))
        self.assertEqual(mine["recipe_filled"], ["halation", "saturation"])
        self.assertIn("Recipe: film print (the settings it fills: halation, saturation).",
                      " ".join(engine.describe(mine)[1]))
        for bad in ({"recipe": "film print"}, {"recipe": "film print", "look": "kodak-2383-print"},
                    {"recipe": "teal and orange", "lut": "x"}):
            with self.assertRaises(CommandError, msg=bad):
                engine.validate_args(bad)

    def test_camera_words(self):
        self.assertEqual(engine.camera_from_text("A001_C002_SLOG3.MXF"), "slog3")
        self.assertEqual(engine.camera_from_text("LogC4"), "logc4")
        self.assertEqual(engine.camera_from_text("Canon Log 3"), "clog3")
        self.assertEqual(engine.camera_from_text("Apple Log"), "applelog")
        self.assertIsNone(engine.camera_from_text("interview.mov"))


# ------------------------------------------------------------ a stand-in Resolve

def node(item, label):
    """The node of a graded clip with this label (nodes are found by label, never by number)."""
    found = [n for n in item.nodes if n["label"] == label]
    assert len(found) == 1, (label, [n["label"] for n in item.nodes])
    return found[0]


class FakeGraph(object):
    def __init__(self, item):
        self.item = item

    def ApplyGradeFromDRX(self, path, mode):
        self.item.events.append(("ApplyGradeFromDRX", os.path.basename(path)))
        with open(path, encoding="utf-8") as handle:
            self.item.nodes = [{"label": l, "params": p, "on": True} for l, p in decode_drx(handle.read())]
        return True

    def GetNumNodes(self):
        return len(self.item.nodes)

    def GetNodeLabel(self, i):
        return self.item.nodes[i - 1]["label"]

    def GetLUT(self, i):
        return self.item.nodes[i - 1]["params"].get(drx.LUT_PATH, "")

    def GetToolsInNode(self, i):
        return []

    def SetNodeEnabled(self, i, on):
        self.item.events.append(("SetNodeEnabled", i, on))
        self.item.nodes[i - 1]["on"] = on
        return True

    def SetLUT(self, i, path):
        self.item.events.append(("SetLUT", i, path))
        self.item.nodes[i - 1]["params"][drx.LUT_PATH] = path.replace("/", "\\")
        return True


class FakeItem(object):
    def __init__(self, name, start, end, gains, stops):
        self.name, self.start, self.end, self.gains, self.stops = name, start, end, gains, stops
        self.nodes = []
        self.versions = ["Version 1"]
        self.current = "Version 1"
        self.finished = None  # (width, height, display pixels): the finished picture to serve, else CST OUT's
        self.events = []      # node changes and exports, in order
        self.shot = None      # what the camera recorded, else by name (recorded)
        self.props = None     # its clip properties in DaVinci Resolve, else by name (properties)

    def recorded(self):
        """What the camera recorded: a still of the clip with no CST IN (ungraded, or a tree of empty nodes) shows the
        scene in it, as the file's own code values."""
        return self.shot or ("slog3" if "SLOG3" in self.name.upper() else "rec709")

    def properties(self):
        """A clip named for S-Log3 has the camera's own metadata saying so, as DaVinci Resolve reads it."""
        if self.props is not None:
            return self.props
        return {"Gamma Notes": "S-Log3"} if "SLOG3" in self.name.upper() else {}

    def GetName(self):
        return self.name

    def GetStart(self):
        return self.start

    def GetEnd(self):
        return self.end

    def GetUniqueId(self):
        return self.name

    def GetNodeGraph(self):
        return FakeGraph(self)

    def GetVersionNameList(self, kind):
        return list(self.versions)

    def GetCurrentVersion(self):
        return {"versionName": self.current, "versionType": 0}

    def AddVersion(self, name, kind):
        self.versions.append(name)
        return True

    def LoadVersionByName(self, name, kind):
        self.current = name
        self.nodes = []
        return True

    def GetMediaPoolItem(self):
        return FakeMediaItem(self.name, self.properties())

    def DeleteVersionByName(self, name, kind):
        if name not in self.versions or name == self.current:
            return False
        self.versions.remove(name)
        return True

    def all_on(self):
        return len(self.nodes) == len(engine.LABELS) and all(n["on"] for n in self.nodes)

    def frame(self):
        """The clip as exported: scene in DI, through the enabled BALANCE and EXPOSURE offsets. With every node on,
        the finished picture: the test's own, or that through CST OUT (CONTRAST to LOOK are not modelled)."""
        pixels = scene(self.gains, self.stops)
        if not any(n["on"] and n["label"] == "CST IN" and (n["params"].get(drx.LUT_PATH) or n["params"].get("ofx"))
                   for n in self.nodes):
            raw = C.dwg_to_display if self.recorded() == "rec709" else C.dwg_to_camera(self.recorded())
            return 64, 36, [[min(1.0, max(0.0, v)) for v in raw(p)] for p in pixels]
        add = [0.0, 0.0, 0.0]
        for node in self.nodes:
            if not node["on"]:
                continue
            for k, pid in enumerate(drx.OFFSET):
                add[k] += node["params"].get(pid, 0.0) * drx.OFFSET_CODE
        graded = [[v + a for v, a in zip(p, add)] for p in pixels]
        if self.all_on():
            if self.finished is not None:
                return self.finished
            return 64, 36, [C.dwg_to_display(p, self.out_gamma()) for p in graded]
        return 64, 36, graded

    def out_gamma(self):
        """The gamma CST OUT encodes with: Rec.709-A's when its Color Space Transform or its DCTL says Rec.709-A."""
        params = next((n["params"] for n in self.nodes if n["label"] == "CST OUT"), {})
        if (params.get("ofx", {}).get("outputGamma") == "REC709_APPLE_GAMMA"
                or params.get(drx.LUT_PATH, "").endswith("Rec.709-A (NOLGIA display).dctl")):
            return C.REC709A_GAMMA
        return 2.4


class FakeMediaItem(object):
    def __init__(self, name, props=None):
        self.name = name
        self.props = props or {}

    def GetClipProperty(self, key=None):
        return dict({"Clip Name": self.name, "File Path": "/media/" + self.name}, **self.props)


class FakeTimeline(object):
    def __init__(self, items):
        self.items = items
        self.tc = "01:00:00:00"

    def GetName(self):
        return "Scene 4"

    def GetTrackCount(self, kind):
        return 1

    def GetItemListInTrack(self, kind, index):
        return list(self.items)

    def GetCurrentTimecode(self):
        return self.tc

    def at(self):
        h, m, s, f = (int(x) for x in self.tc.split(":"))
        frame = (((h - 1) * 60 + m) * 60 + s) * 24 + f
        return next(i for i in self.items if i.start <= frame < i.end)


class FakeOps(object):
    def __init__(self, root, items):
        self.resolve = self
        self.root = root
        self.tl = FakeTimeline(items)
        self.changed = False
        self.science = "davinciYRGB"
        self.refuse_finished = set()   # clip names whose finished picture Resolve does not export
        self.garble_finished = set()   # ... or exports as a file that is not a TIFF

    # resolve
    def GetCurrentPage(self):
        return "color"

    def OpenPage(self, page):
        return True

    # ops
    def lut_folder(self):
        folder = os.path.join(self.root, "NOLGIA")
        os.makedirs(folder, exist_ok=True)
        return folder

    def project(self):
        return self

    def timeline(self, project):
        return self.tl

    def timeline_facts(self, tl):
        return {"fps": 24.0, "start": 0, "end": 300, "width": 1920, "height": 1080}

    def offset_timecode(self, facts, offset):
        s, f = divmod(offset, 24)
        return "01:00:%02d:%02d" % (s, f)

    def set_playhead(self, tl, text):
        tl.tc = text
        return True

    def _export_still(self, project, path):
        item = self.tl.at()
        finished = item.all_on()
        item.events.append(("export", finished))
        if finished and item.name in self.refuse_finished:
            return False
        if finished and item.name in self.garble_finished:
            with open(path, "wb") as handle:
                handle.write(b"not a still")
            return True
        write_tiff(path, *item.frame())
        return True

    def current_item(self, tl):
        return tl.at()

    # project
    def GetName(self):
        return "Rooftop"

    def GetSetting(self, key):
        return self.science if key == "colorScienceMode" else ""

    def RefreshLUTList(self):
        return True


def as_if_on(test, platform):
    """Run a test as if DaVinci Resolve ran on this system (its sys.platform): CST OUT's output gamma follows it."""
    patch = mock.patch.object(cst, "running_on", lambda: platform)
    patch.start()
    test.addCleanup(patch.stop)


class GraderTest(unittest.TestCase):
    def setUp(self):
        as_if_on(self, "win32")  # every test the same on any computer: Gamma 2.4 unless a test says otherwise
        self.root = tempfile.mkdtemp(prefix="nolgia-grade-")
        self.items = [FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                      FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                      FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0)]
        self.ops = FakeOps(self.root, self.items)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_cst_out_gamma_by_system(self):
        """Rec.709-A when DaVinci Resolve runs on macOS, Gamma 2.4 on Windows and Linux; output_gamma overrides."""
        self.assertEqual(cst.default_output_gamma("darwin"), "rec709-a")
        for platform in ("win32", "cygwin", "linux", "freebsd14"):
            self.assertEqual(cst.default_output_gamma(platform), "gamma 2.4", platform)
        for platform, resolve_name, used, system in (("darwin", "REC709_APPLE_GAMMA", "Rec.709-A", "macOS"),
                                                     ("win32", "TWOPOINTFOUR_GAMMA", "Gamma 2.4", "Windows"),
                                                     ("linux", "TWOPOINTFOUR_GAMMA", "Gamma 2.4", "Linux")):
            as_if_on(self, platform)
            out = engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "correct": False}))
            self.assertEqual(node(self.items[0], "CST OUT")["params"]["ofx"]["outputGamma"], resolve_name, platform)
            self.assertEqual((out["output_gamma"]["used"], out["output_gamma"]["chosen_by"]),
                             (used, "the default on %s, where DaVinci Resolve runs" % system))
            self.assertEqual("finished_picture" in out["output_gamma"], used == "Rec.709-A")
            self.assertEqual(out["cst_out"]["node"], "Color Space Transform: DaVinci Wide Gamut / Intermediate to "
                                                     "Rec.709, %s" % used)
            # Everything else in CST OUT is as before: only the output gamma follows the system.
            self.assertEqual(node(self.items[0], "CST OUT")["params"]["ofx"],
                             dict(cst.cst_out().ofx.params, outputGamma=resolve_name, plugin=cst.PLUGIN))
            # The person's choice wins.
            other = "gamma 2.4" if platform == "darwin" else "rec709-a"
            out = engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "correct": False,
                                                                    "output_gamma": other}))
            self.assertEqual(node(self.items[0], "CST OUT")["params"]["ofx"]["outputGamma"],
                             cst.OUTPUT_GAMMAS[other][0])
            self.assertEqual((out["output_gamma"]["used"], out["output_gamma"]["chosen_by"]),
                             (cst.OUTPUT_GAMMAS[other][1], "asked"))
            # A Rec.709 clip comes in at Gamma 2.4 whatever goes out: its file is Gamma 2.4.
            engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "correct": False, "camera": "rec709"}))
            self.assertEqual(node(self.items[0], "CST IN")["params"]["ofx"]["inputGamma"], "TWOPOINTFOUR_GAMMA")

    def test_cst_out_dctl_on_a_mac(self):
        """NOLGIA's display DCTL as CST OUT (a look that ends on a display picture, or transform dctl): its Rec.709-A
        file on a Mac, so both ways give a Mac the same output gamma."""
        as_if_on(self, "darwin")
        for given in ({"look": "kodak-2383-print"}, {"transform": "dctl"}):
            out = engine.Grader(self.ops).run(engine.validate_args(dict(given, clips=[1], correct=False)))
            self.assertEqual(node(self.items[0], "CST OUT")["params"][drx.LUT_PATH],
                             "NOLGIA Grade\\CST OUT\\DWG to Rec.709-A (NOLGIA display).dctl", given)
            self.assertEqual(out["cst_out"]["node"], "DCTL: NOLGIA display rendering to Rec.709, Rec.709-A")
            self.assertEqual(out["output_gamma"]["chosen_by"], "the default on macOS, where DaVinci Resolve runs")
            self.assertEqual("why" in out["cst_out"], "look" in given)
        with open(os.path.join(self.root, "NOLGIA Grade", "CST OUT", "DWG to Rec.709-A (NOLGIA display).dctl"),
                  encoding="utf-8") as handle:
            self.assertEqual(handle.read(), dctl.cst_out(C.REC709A_GAMMA))
        out = engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "correct": False, "transform": "dctl",
                                                                "output_gamma": "gamma 2.4"}))
        self.assertEqual(node(self.items[0], "CST OUT")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")

    def test_output_gamma_words_and_refusals(self):
        for word, want in (("Rec.709-A", "rec709-a"), ("rec709-a", "rec709-a"), ("rec709_a", "rec709-a"),
                           ("REC709_APPLE_GAMMA", "rec709-a"), ("Gamma 2.4", "gamma 2.4"), ("gamma_2_4", "gamma 2.4"),
                           ("2.4", "gamma 2.4"), (None, "auto"), ("", "auto"), ("Automatic", "auto")):
            self.assertEqual(engine.validate_args({"output_gamma": word})["output_gamma"], want, word)
        for bad in ("2.2", "srgb", "rec709", "gamma 2.6", 2.4, True):
            with self.assertRaises(CommandError, msg=bad) as caught:
                engine.validate_args({"output_gamma": bad})
            self.assertIn("\"rec709-a\"", str(caught.exception))
        for action in ("look", "looks", "inspect"):
            with self.assertRaises(CommandError) as caught:
                engine.validate_args({"action": action, "look": "kodak-2383-print", "output_gamma": "rec709-a"})
            self.assertIn("goes with action \"apply\"", str(caught.exception))
            self.assertEqual(engine.validate_args({"action": action, "look": "kodak-2383-print",
                                                   "output_gamma": "auto"})["output_gamma"], "auto")

    def test_the_approval_says_the_output_gamma(self):
        as_if_on(self, "darwin")
        _, lines = engine.describe(engine.validate_args({}))
        self.assertIn("CST OUT to Rec.709, output gamma Rec.709-A (the default on macOS, where DaVinci Resolve runs).",
                      "\n".join(lines))
        _, lines = engine.describe(engine.validate_args({"output_gamma": "gamma 2.4"}))
        self.assertIn("output gamma Gamma 2.4 (asked).", "\n".join(lines))

    def test_a_rec709a_finished_picture_reads_as_its_light(self):
        """The finished picture's table is in Gamma 2.4 code values: a Rec.709-A still is read as the same light."""
        def finished(**given):
            out = engine.Grader(self.ops).run(engine.validate_args(dict(given, clips=[1], correct=False)))
            return out, out["clips"][0]["finished_picture"]

        _, g24 = finished(output_gamma="gamma 2.4")
        out, g_a = finished(output_gamma="rec709-a")
        self.assertEqual(self.items[0].out_gamma(), C.REC709A_GAMMA)  # the still really was Rec.709-A
        self.assertIn("finished_picture", out["output_gamma"])
        self.assertEqual(sorted(g_a), sorted(g24))

        def close(a, b, path=""):
            if isinstance(a, dict):
                self.assertEqual(sorted(a), sorted(b), path)
                for k in a:
                    close(a[k], b[k], path + "." + k)
            elif isinstance(a, list):
                self.assertEqual(len(a), len(b), path)
                for i, (x, y) in enumerate(zip(a, b)):
                    close(x, y, "%s[%d]" % (path, i))
            elif isinstance(a, float):
                self.assertAlmostEqual(a, b, delta=0.15, msg=path)  # 16-bit stills, numbers to 0.1
            else:
                self.assertEqual(a, b, path)
        close(g_a, g24)
        # Read as it is, without that, the Rec.709-A still's mid tones sit lower.
        with mock.patch.object(C, "regamma", lambda code, a, b: code):
            _, raw = finished(output_gamma="rec709-a")
        self.assertLess(raw["waveform"]["p50"], g24["waveform"]["p50"] - 2)

    def test_a_colour_managed_project_says_output_gamma_was_not_used(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        out = engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "output_gamma": "rec709-a"}))
        self.assertNotIn("output_gamma", out)
        self.assertIn("output_gamma was not used", out["note"])
        out = engine.Grader(self.ops).run(engine.validate_args({"clips": [1]}))
        self.assertNotIn("output_gamma was not used", out["note"])

    def test_correct_match_and_look(self):
        args = engine.validate_args({"match": 3, "look": "kodak-2383-print-warm", "strength": 0.6})
        result = engine.Grader(self.ops).run(args)
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual([c["camera"] for c in result["clips"]], ["slog3"] * 3)
        # The same scene with a camera's mistakes: matching to C takes them out.
        for n, (gains, stops) in ((1, ((0.86, 1.0, 1.18), -0.8)), (2, ((1.0, 1.12, 0.97), 0.5))):
            logs = [-math.log2(g) for g in gains]
            mean = sum(logs) / 3
            for got, want in zip(clips[n]["balance_stops"], [l - mean for l in logs]):
                self.assertAlmostEqual(got, want, delta=0.03, msg=n)
            self.assertAlmostEqual(clips[n]["exposure_stops"], -stops + mean, delta=0.06, msg=n)
        self.assertEqual(clips[3]["balance_stops"], [0.0, 0.0, 0.0])
        self.assertEqual(clips[3]["exposure_stops"], 0.0)
        for item in self.items:
            self.assertEqual(item.current, "NOLGIA grade")
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertTrue(all(n["on"] for n in item.nodes))
            look = node(item, "LOOK")["params"][drx.LUT_PATH]
            self.assertEqual(look, "NOLGIA Grade\\Looks\\Print\\Kodak 2383 print warm timing NOLGIA 60%.dctl")
        self.assertTrue(os.path.isfile(os.path.join(self.root, "NOLGIA Grade", "Looks", "Print",
                                                    "Kodak 2383 print warm timing NOLGIA.cube")))
        self.assertEqual(result["cost"], "free: it ran in DaVinci Resolve")

    # A fourth clip whose "white" is 1.1 stops off (red against blue) and 1.2 stops under: a camera set badly wrong, or
    # a shot with nothing white in it. With no hero the measurement is the same for both, so the correction does not
    # guess. (Matched to a hero in its light, the whole picture tells them apart: test_grading_witness.py.)
    FAR = ((1.5, 1.0, 0.7), -1.2)
    # The same far clip 1.6 stops under: more than EXPOSURE_TRUST_STOPS from the others' level, taken as another
    # light, where the whole picture is not believed and white and skin decide alone, as before.
    FAR_ELSEWHERE = ((1.5, 1.0, 0.7), -1.6)

    def with_a_far_clip(self, far=None):
        self.items.append(FakeItem("D_SLOG3.mov", 144, 192, *(far or self.FAR)))
        self.ops = FakeOps(self.root, self.items)

    def test_a_white_too_far_to_trust_is_left_as_shot(self):
        self.with_a_far_clip(self.FAR_ELSEWHERE)
        result = engine.Grader(self.ops).run(engine.validate_args({"match": 3}))
        clips = {c["clip"]: c for c in result["clips"]}
        far = clips[4]
        self.assertEqual((far["balance_stops"], far["exposure_stops"]), ([0.0, 0.0, 0.0], 0.0))
        self.assertAlmostEqual(far["left_as_shot"]["gap_stops"], math.log2(1.5 / 0.7), delta=0.05)
        self.assertEqual(far["left_as_shot"]["from"], "clip 3's")
        self.assertTrue(far["matched_on"]["colour"].startswith("kept: its white is"))
        self.assertTrue(far["matched_on"]["exposure"].startswith("kept"))
        self.assertNotIn("second_pass", far)
        self.assertNotIn("residual_after_first_pass", far)
        # It still has the labelled nodes, at rest, for the person to set by eye.
        self.assertEqual([n["label"] for n in self.items[3].nodes], list(engine.LABELS))
        self.assertEqual(result["left_as_shot"]["clips"], [4])
        self.assertIn("Clip 4 was left as shot", result["left_as_shot"]["say"])
        self.assertIn("trust_white: [4]", result["left_as_shot"]["say"])
        # The others are corrected as before.
        for n, (gains, stops) in ((1, ((0.86, 1.0, 1.18), -0.8)), (2, ((1.0, 1.12, 0.97), 0.5))):
            logs = [-math.log2(g) for g in gains]
            mean = sum(logs) / 3
            for got, want in zip(clips[n]["balance_stops"], [l - mean for l in logs]):
                self.assertAlmostEqual(got, want, delta=0.03, msg=n)
            self.assertAlmostEqual(clips[n]["exposure_stops"], -stops + mean, delta=0.06, msg=n)
            self.assertNotIn("left_as_shot", clips[n])

    def test_trust_white_corrects_it_all_the_same(self):
        self.with_a_far_clip()
        result = engine.Grader(self.ops).run(engine.validate_args({"match": 3, "trust_white": [4]}))
        far = {c["clip"]: c for c in result["clips"]}[4]
        gains, stops = self.FAR
        logs = [-math.log2(g) for g in gains]
        mean = sum(logs) / 3
        for got, want in zip(far["balance_stops"], [l - mean for l in logs]):
            self.assertAlmostEqual(got, want, delta=0.03)
        self.assertAlmostEqual(far["exposure_stops"], -stops + mean, delta=0.06)
        self.assertNotIn("left_as_shot", far)
        self.assertNotIn("left_as_shot", result)

    def test_with_no_hero_a_far_white_is_not_made_neutral(self):
        self.with_a_far_clip()
        result = engine.Grader(self.ops).run(engine.validate_args({}))
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[4]["balance_stops"], [0.0, 0.0, 0.0])
        self.assertEqual(clips[4]["left_as_shot"]["from"], "neutral")
        self.assertEqual(result["left_as_shot"]["clips"], [4])
        self.assertNotIn(" against clip", result["left_as_shot"]["say"])
        self.assertNotEqual(clips[1]["balance_stops"], [0.0, 0.0, 0.0])  # an ordinary cast is still taken out

    def test_a_far_hero_is_not_made_neutral(self):
        self.with_a_far_clip(self.FAR_ELSEWHERE)
        result = engine.Grader(self.ops).run(engine.validate_args({"clips": [3, 4], "match": 4, "neutral_hero": True}))
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[4]["balance_stops"], [0.0, 0.0, 0.0])
        self.assertEqual(clips[4]["left_as_shot"]["from"], "neutral")
        # ... and nothing is matched to a white that far away either.
        self.assertEqual(clips[3]["balance_stops"], [0.0, 0.0, 0.0])
        self.assertEqual(clips[3]["left_as_shot"]["from"], "clip 4's")
        self.assertEqual(result["left_as_shot"]["clips"], [3, 4])

    def test_a_second_grade_keeps_the_first(self):
        engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False}))
        engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False}))
        self.assertEqual(self.items[2].versions, ["Version 1", "NOLGIA grade", "NOLGIA grade 2"])

    def test_change_look_only(self):
        engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "look": "kodak-2383-print-warm"}))
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "look", "clips": [1], "look": "ilford-hp5-plus",
                                                                "strength": 0.3}))
        self.assertEqual(len(out["changed"]), 1)
        self.assertEqual(node(self.items[0], "LOOK")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\Looks\\Black and white\\Ilford HP5 Plus NOLGIA 30%.dctl")

    def test_change_look_on_a_native_cst_out(self):
        """A look that ends on a display picture, laid on a clip whose CST OUT is Resolve's own Color Space Transform,
        goes on, and the answer says the clip needs a new grade for the look as made; CST IN and CST OUT stay."""
        engine.Grader(self.ops).run(engine.validate_args({"clips": [1, 2], "look": "kodak-vision3-250d-5207"}))
        before = [dict(n["params"]) for n in self.items[0].nodes]
        self.assertIn("ofx", node(self.items[0], "CST OUT")["params"])
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "look", "clips": [1, 2],
                                                                "look": "kodak-2383-print"}))
        self.assertEqual([c["cst_out"] for c in out["changed"]], ["Color Space Transform"] * 2)
        self.assertIn("Clips 1, 2 end on DaVinci Resolve's own Color Space Transform", out["say"])
        after = [dict(n["params"]) for n in self.items[0].nodes]
        for label, a, b in zip(engine.LABELS, before, after):
            if label != "LOOK":
                self.assertEqual(a, b, label)
        # A negative needs no note.
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "look", "clips": [1],
                                                                "look": "kodak-vision3-50d-5203"}))
        self.assertNotIn("say", out)

    def test_a_clip_graded_before_keeps_its_dctl_nodes(self):
        """A clip graded with the DCTLs (0.3.6, or transform dctl) keeps them through a look change: only a new grade
        puts the Color Space Transform on it."""
        engine.Grader(self.ops).run(engine.validate_args({"clips": [1], "transform": "dctl"}))
        item = self.items[0]
        old_in = node(item, "CST IN")["params"][drx.LUT_PATH]
        old_out = node(item, "CST OUT")["params"][drx.LUT_PATH]
        self.assertTrue(old_in.endswith("Sony S-Log3 - S-Gamut3.Cine.dctl"))
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "look", "clips": [1], "look": "kodak-2383-print"}))
        self.assertNotIn("say", out)  # its CST OUT is NOLGIA's display DCTL already
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH], old_in)
        self.assertEqual(node(item, "CST OUT")["params"][drx.LUT_PATH], old_out)
        self.assertNotIn("ofx", node(item, "CST IN")["params"])
        # A new grade does put it on.
        engine.Grader(self.ops).run(engine.validate_args({"clips": [1]}))
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputGamma"], "SONY_SLOG3_GAMMA")
        self.assertEqual(node(item, "CST OUT")["params"]["ofx"]["outputColorSpace"], "REC709_COLORSPACE")

    def test_the_transforms_for_each_case(self):
        g = engine.Grader(self.ops)
        for camera in list(C.CAMERAS) + ["rec709"]:
            node_in, node_out, info = g.transforms(camera, "yrgb", {"transform": "native"}, {})
            self.assertEqual(node_in.ofx.params["outputColorSpace"], "DWG_COLORSPACE", camera)
            self.assertEqual(node_in.ofx.params["outputGamma"], "DAV_INTER_OETF_GAMMA", camera)
            self.assertEqual(node_in.ofx.params["tmType"], "TM_DRT_V2", camera)
            self.assertEqual(node_out.ofx.params["inputColorSpace"], "DWG_COLORSPACE", camera)
            self.assertNotIn("cst_out_why", info)
            node_in, node_out, info = g.transforms(camera, "yrgb", {"transform": "dctl"}, {})
            self.assertIsNone(node_in.ofx)
            self.assertTrue(node_in.lut.startswith("NOLGIA Grade/CST IN/"), camera)
            self.assertEqual(node_out.lut, "NOLGIA Grade/CST OUT/DWG to Rec.709 (NOLGIA display).dctl")
            # Under a look that ends on a display, CST OUT is NOLGIA's; a camera log keeps Resolve's CST IN, a Rec.709
            # clip comes in through the inverse of that CST OUT.
            node_in, node_out, info = g.transforms(camera, "yrgb", {}, {"display_look": True})
            self.assertEqual(node_out.lut, "NOLGIA Grade/CST OUT/DWG to Rec.709 (NOLGIA display).dctl")
            self.assertIn("display picture", info["cst_out_why"])
            self.assertEqual(node_in.ofx is None, camera == "rec709", camera)
        for science in ("rcm", "aces"):
            node_in, node_out, info = g.transforms("slog3", science, {}, {})
            self.assertEqual((node_in.lut, node_in.ofx, node_out.lut, node_out.ofx, info), (None, None, None, None, None))

    def test_unknown_camera_asks(self):
        self.items[0].name = "interview.mov"
        with self.assertRaises(CommandError) as caught:
            engine.Grader(self.ops).run(engine.validate_args({}))
        self.assertIn("needs_camera", caught.exception.result)

    def test_looks_lists_the_library(self):
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "looks"}))
        self.assertEqual(len(out["looks"]), len(looks.LOOKS))

    # .............................................................. the finished picture

    def test_the_finished_picture_says_what_sits_outside(self):
        self.items[0].finished = (W, H, flat_picture())
        self.items[1].finished = (W, H, inside_picture())
        self.items[2].finished = (W, H, clipped_picture())
        result = engine.Grader(self.ops).run(engine.validate_args({"correct": False, "look": "kodak-2383-print"}))
        clips = {c["clip"]: c["finished_picture"] for c in result["clips"]}
        self.assertEqual([clips[n]["outside"] for n in (1, 2, 3)], [["shadows"], [], ["highlights", "clipping"]])
        self.assertEqual(clips[3]["frames"], 3)  # the grade's own frames, no more
        self.assertEqual(clips[3]["rows"]["highlights"]["by"], 8.0)
        self.assertEqual(clips[3]["rows"]["clipping"]["channels"]["r"], [0.0, 10.0])
        self.assertTrue(clips[3]["say"].startswith("Clip 3: highlights reach 98%, the table stops near 90"))
        self.assertNotIn("say", clips[2])
        self.assertIn("correct was off", clips[3]["rows"]["skin"]["why"])
        summary = result["finished_picture"]
        self.assertEqual((summary["outside"], summary["unread"]), ([1, 3], []))
        self.assertTrue(summary["say"].startswith(clips[1]["say"] + " " + clips[3]["say"] + " These are flags"))
        self.assertIn("shadows", summary["table"])
        json.dumps(result)  # plain data for the NOLGIA Agent
        exports = [e for e in self.items[2].events if e[0] == "export"]
        # No measurement with correct off: only the finished frames, each exported until two in a row are the same.
        self.assertEqual(exports, [("export", True)] * 3 * 2)

    def test_skin_is_read_where_the_grade_found_it(self):
        result = engine.Grader(self.ops).run(engine.validate_args({"match": 3}))
        hero = {c["clip"]: c for c in result["clips"]}[3]["finished_picture"]
        skin = hero["rows"]["skin"]
        self.assertNotEqual(skin["status"], "not_read")
        face = C.mat_vec(C.REC709_TO_DWG, [0.52, 0.32, 0.22])
        shown = C.dwg_to_display([C.di_encode(v) for v in face])  # the hero is not moved: its face through CST OUT
        self.assertAlmostEqual(skin["value"], 100 * (0.2126 * shown[0] + 0.7152 * shown[1] + 0.0722 * shown[2]),
                               delta=0.1)
        self.assertGreater(skin["points"], 1000)
        self.assertAlmostEqual(skin["share"], skin["points"] * 100.0 / hero["points"], places=2)
        self.assertEqual(skin["status"], "inside" if 50 <= skin["value"] <= 75 else "outside")

    def test_a_finished_picture_that_cannot_be_read_does_not_fail_the_grade(self):
        clean = engine.Grader(self.ops).run(engine.validate_args({"match": 3}))
        self.ops.refuse_finished = {"A_SLOG3.mov"}
        self.ops.garble_finished = {"B_SLOG3.mov"}
        result = engine.Grader(self.ops).run(engine.validate_args({"match": 3}))
        clips = {c["clip"]: c for c in result["clips"]}
        self.assertEqual(clips[1]["finished_picture"], {"read": False, "why": "DaVinci Resolve exported no frame"})
        self.assertFalse(clips[2]["finished_picture"]["read"])
        self.assertTrue(clips[2]["finished_picture"]["why"].startswith("its still could not be read"))
        self.assertTrue(clips[3]["finished_picture"]["read"])
        self.assertEqual(result["finished_picture"]["unread"], [1, 2])
        self.assertIn("The finished picture of clips 1 and 2 could not be read", result["finished_picture"]["say"])
        self.assertIn("The grade itself is done.", result["finished_picture"]["say"])
        for a, b in zip(clean["clips"], result["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))
        for item in self.items:
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertTrue(all(n["on"] for n in item.nodes))

    def test_the_check_stopping_does_not_fail_the_grade(self):
        def broken(*args, **kwargs):
            raise RuntimeError("a bug")
        for name, why in (("read_still", "its still could not be read: a bug"), ("check", "the check stopped: a bug"),
                          ("summary", "the check stopped: a bug")):
            original = getattr(engine.S, name)
            setattr(engine.S, name, broken)
            try:
                result = engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False}))
            finally:
                setattr(engine.S, name, original)
            self.assertEqual(result["clips"][0]["finished_picture"], {"read": False, "why": why}, name)
            self.assertEqual(result["finished_picture"]["unread"], [3], name)
            self.assertEqual([n["label"] for n in self.items[2].nodes], list(engine.LABELS), name)

    def test_the_check_changes_nothing_in_the_node_tree(self):
        import copy
        seen = {}
        original = engine.Grader.finished_pictures

        def watched(grader, clips, *args):
            seen["before"] = [copy.deepcopy(item.nodes) for item in self.items]
            marks = [len(item.events) for item in self.items]
            out = original(grader, clips, *args)
            seen["after"] = [copy.deepcopy(item.nodes) for item in self.items]
            seen["during"] = [item.events[m:] for item, m in zip(self.items, marks)]
            return out

        engine.Grader.finished_pictures = watched
        try:
            result = engine.Grader(self.ops).run(engine.validate_args({"match": 3, "look": "kodak-2383-print-warm"}))
        finally:
            engine.Grader.finished_pictures = original
        self.assertEqual(seen["before"], seen["after"])
        for during in seen["during"]:
            # Every node on at each export (each frame twice: settled_still), and no node touched.
            self.assertEqual(during, [("export", True)] * 3 * 2)
        # ... and the grade it leaves is the grade without the check.
        trees = [copy.deepcopy(item.nodes) for item in self.items]
        engine.Grader.finished_pictures = lambda grader, clips, *args: dict(
            (n, {"read": False, "why": "off"}) for n, _ in clips)
        try:
            without = engine.Grader(self.ops).run(engine.validate_args({"match": 3, "look": "kodak-2383-print-warm"}))
        finally:
            engine.Grader.finished_pictures = original
        self.assertEqual(trees, [item.nodes for item in self.items])
        for a, b in zip(result["clips"], without["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"], a["nodes"]),
                             (b["balance_stops"], b["exposure_stops"], b["nodes"]))

    def test_a_colour_managed_project_is_not_read(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        result = engine.Grader(self.ops).run(engine.validate_args({"look": "kodak-2383-print"}))
        for clip in result["clips"]:
            self.assertFalse(clip["finished_picture"]["read"])
            self.assertIn("colour managed", clip["finished_picture"]["why"])
        self.assertEqual(result["finished_picture"]["unread"], [1, 2, 3])
        self.assertTrue(result["finished_picture"]["say"].startswith("The finished picture was not read (the project "
                                                                     "is colour managed"))
        self.assertFalse(any(e[0] == "export" for item in self.items for e in item.events))

    def test_a_long_answer_keeps_what_sits_outside(self):
        self.items[2].finished = (W, H, clipped_picture())
        room = engine.RESULT_ROOM
        engine.RESULT_ROOM = 1000
        try:
            result = engine.Grader(self.ops).run(engine.validate_args({"correct": False}))
        finally:
            engine.RESULT_ROOM = room
        self.assertEqual(result["clips"][2]["finished_picture"], {"read": True, "outside": ["highlights", "clipping"]})
        self.assertIn("too long", result["finished_picture"]["trimmed"])
        self.assertIn("Clip 3: highlights reach 98%", result["finished_picture"]["say"])

    def test_the_approval_says_the_check_changes_nothing(self):
        lines = " ".join(engine.describe(engine.validate_args({}))[1])
        self.assertIn("finished picture", lines)
        self.assertIn("that check changes nothing", lines)
        self.assertNotIn("finished picture", " ".join(
            engine.describe(engine.validate_args({"action": "look", "look": "none"}))[1]))

    # .............................................................. the node tree and the optional steps

    def test_the_tree_in_order_with_every_step_a_labelled_node(self):
        self.assertEqual(engine.LABELS, ("CST IN", "BALANCE", "EXPOSURE", "REF TONE", "REF COLOR", "CONTRAST", "SAT",
                                         "LUMA SAT", "HUE", "SKIN", "VIGNETTE", "SKY", "HALATION", "GRAIN", "LOOK",
                                         "CST OUT"))
        args = engine.validate_args({"match": 3, "look": "kodak-2383-print-warm", "exposure_trim": 0.3, "vignette": -0.25,
                                     "luma_sat": {"shadows": 0.75, "shadow_end": 0.2}, "halation": 0.15,
                                     "hue_bands": [{"centre": 116, "sat": 1.25}], "sky": {"stops": -0.6}})
        result = engine.Grader(self.ops).run(args)
        for item, clip in zip(self.items, result["clips"]):
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertEqual([n["label"] for n in clip["nodes"]], list(engine.LABELS))
            self.assertTrue(all(n["on"] for n in item.nodes))
            for label, title in (("LUMA SAT", "Luma sat"), ("HUE", "Hue bands"), ("VIGNETTE", "Vignette"),
                                 ("SKY", "Sky"), ("HALATION", "Halation")):
                path = node(item, label)["params"][drx.LUT_PATH]
                self.assertTrue(path.startswith("NOLGIA Grade\\Steps\\%s " % title), path)
                self.assertTrue(os.path.isfile(os.path.join(self.root, path.replace("\\", os.sep))), path)
            self.assertEqual(node(item, "GRAIN")["params"], {})  # always empty: the place for grain added by hand
            # SKIN keeps its place, between the hue bands and the vignette.
            self.assertEqual(node(item, "SKIN")["params"][drx.LUT_PATH], "NOLGIA Grade\\Corrections\\Skin.dctl")
            # CST IN is Resolve's own Color Space Transform; a print look keeps NOLGIA's display DCTL as CST OUT.
            self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputGamma"], "SONY_SLOG3_GAMMA")
            self.assertNotIn(drx.LUT_PATH, node(item, "CST IN")["params"])
            self.assertEqual(node(item, "CST OUT")["params"][drx.LUT_PATH],
                             "NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")
            self.assertTrue(clip["cst_in"].startswith("Color Space Transform: Sony S-Log3"))
            self.assertTrue(node(item, "LOOK")["params"][drx.LUT_PATH].endswith("Kodak 2383 print warm timing NOLGIA.cube"))
        self.assertEqual(result["transform"], "native")
        self.assertTrue(result["cst_out"]["node"].startswith("DCTL: NOLGIA display"))
        self.assertIn("display picture", result["cst_out"]["why"])
        # The trim sits on EXPOSURE on top of what the correction set, for the hero too.
        for item, clip in zip(self.items, result["clips"]):
            stops = node(item, "EXPOSURE")["params"].get(drx.OFFSET[1], 0.0) * drx.OFFSET_CODE / C.DI_STOP
            self.assertAlmostEqual(stops, clip["exposure_stops"] + 0.3, delta=0.001)
        self.assertEqual(result["steps"], {"on": ["LUMA SAT", "HUE", "VIGNETTE", "SKY", "HALATION"], "held_top": False,
                                           "exposure_trim_stops": 0.3})
        # ... and the correction is the one made without the steps: they are off while a clip is measured.
        plain = engine.Grader(FakeOps(self.root, self.items)).run(engine.validate_args({"match": 3}))
        for a, b in zip(result["clips"], plain["clips"]):
            self.assertEqual((a["balance_stops"], a["exposure_stops"]), (b["balance_stops"], b["exposure_stops"]))

    def test_a_measurement_switches_off_every_node_after_exposure_by_label(self):
        engine.Grader(self.ops).run(engine.validate_args({"match": 3, "vignette": -0.25}))
        item = self.items[0]
        off = [e[1] for e in item.events if e[0] == "SetNodeEnabled" and e[2] is False]
        after = list(range(4, len(engine.LABELS) + 1))
        self.assertEqual(off, after * 2)  # the first measurement and the check after it
        self.assertEqual([e[1] for e in item.events if e[0] == "SetNodeEnabled" and e[2] is True], after)
        measured = [e for e in item.events if e[0] == "export" and not e[1]]
        self.assertEqual(len(measured), 12)  # 3 frames, twice; each still exported until two in a row are the same

        class Unlabelled(object):  # a graph whose labels do not read back: LABELS' own order is used
            def GetNumNodes(self):
                return len(engine.LABELS)

            def GetNodeLabel(self, i):
                return ""
        self.assertEqual(engine.Grader(self.ops).nodes_after_exposure(Unlabelled()), after)

    def test_an_untouched_grade_gives_the_clip_back(self):
        """No look, no steps, Rec.709: CST IN is the exact inverse of CST OUT and every other node is empty or at
        rest, so the picture is the clip's own (as before the optional steps)."""
        result = engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False, "camera": "rec709",
                                                                   "skin": False}))
        item = self.items[2]
        # Resolve's own Color Space Transform both ways: Rec.709 Gamma 2.4 in, the same out.
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputColorSpace"], "REC709_COLORSPACE")
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputGamma"], "TWOPOINTFOUR_GAMMA")
        self.assertEqual(node(item, "CST OUT")["params"]["ofx"]["outputGamma"], "TWOPOINTFOUR_GAMMA")
        self.assertEqual(result["clips"][0]["cst_in"],
                         "Color Space Transform: Rec.709, Gamma 2.4 to DaVinci Wide Gamut / Intermediate")
        # NOLGIA's own DCTLs when asked: CST IN the exact inverse of CST OUT.
        result = engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False, "camera": "rec709",
                                                                   "skin": False, "transform": "dctl"}))
        self.assertEqual(result["transform"], "dctl")
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH], "NOLGIA Grade\\CST IN\\Rec.709 (NOLGIA display).dctl")
        self.assertEqual(node(item, "CST OUT")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")
        for n in item.nodes:
            if n["label"] not in ("CST IN", "CST OUT"):
                self.assertEqual(n["params"], {}, n["label"])
        self.assertNotIn("steps", result)
        worst = 0.0
        for r in (0.0, 0.02, 0.35, 0.8, 1.0):
            for g in (0.0, 0.5, 1.0):
                for b in (0.1, 0.99):
                    back = C.dwg_to_display(C.display_to_dwg([r, g, b]))
                    worst = max(worst, max(abs(x - y) for x, y in zip(back, [r, g, b])))
        self.assertLess(worst, 2e-4)
        # Without a film print look, the held CST IN is never used, whatever hold_top says.
        engine.Grader(self.ops).run(engine.validate_args({"clips": [3], "correct": False, "camera": "rec709",
                                                          "look": "kodak-2383-print", "hold_top": True}))
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH], "NOLGIA Grade\\CST IN\\Rec.709 (NOLGIA display).dctl")

    def test_the_steps_stay_empty_in_aces(self):
        self.ops.science = "acescct"
        result = engine.Grader(self.ops).run(engine.validate_args({"look": "kodak-2383-print", "vignette": -0.25,
                                                                   "halation": 0.15}))
        for item in self.items:
            self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
            self.assertEqual(node(item, "VIGNETTE")["params"], {})
            self.assertEqual(node(item, "HALATION")["params"], {})
        self.assertIn("the optional steps are left empty", result["note"])


class GradeWindowTest(unittest.TestCase):
    def test_builds_and_reads_the_form(self):
        import fake_ui
        from nolgia_resolve.gradewin import GradeWindow, NO_LOOK

        class Panel(object):
            def __init__(self):
                self.ui = fake_ui.UIManager()
                self.disp = fake_ui.Dispatcher(self.ui)
                self.log = lambda message: None

            def other_window_closes(self, hide):
                return lambda ev: hide()

            def _guard(self, fn):
                return fn

            def _click(self, element_id, fn):
                return fn

        window = GradeWindow(Panel())
        window.show()
        tree = window.items["Looks"]
        self.assertEqual(tree.rows[0].Text[1], NO_LOOK)
        from nolgia_resolve.grading import userluts
        self.assertEqual(len(tree.rows), 1 + len(looks.LOOKS) + len(userluts.OFFICIAL))
        tree.__dict__["current"] = 2  # Kodak 2383 print, warm timing
        window.items["Strength"].Value = 60
        window.items["Hero"].Value = 3
        args = engine.validate_args(window.args("apply"))
        self.assertEqual((args["look"], args["strength"], args["match"]), ("kodak-2383-print-warm", 0.6, 3))
        self.assertEqual(args["output_gamma"], "auto")

    def test_output_gamma_combo_and_status_line(self):
        import fake_ui
        from nolgia_resolve.gradewin import GradeWindow, summary

        class Panel(object):
            def __init__(self):
                self.ui = fake_ui.UIManager()
                self.disp = fake_ui.Dispatcher(self.ui)
                self.log = lambda message: None

            def other_window_closes(self, hide):
                return lambda ev: hide()

            def _guard(self, fn):
                return fn

            def _click(self, element_id, fn):
                return fn

        as_if_on(self, "darwin")
        window = GradeWindow(Panel())
        window.show()
        combo = window.items["Gamma"]
        self.assertEqual(combo.rows, ["Automatic (Rec.709-A on macOS)", "Gamma 2.4", "Rec.709-A"])
        window.items["Looks"].__dict__["current"] = 0  # No look
        for index, want in ((0, "auto"), (1, "gamma 2.4"), (2, "rec709-a")):
            combo.CurrentIndex = index
            self.assertEqual(engine.validate_args(window.args("apply"))["output_gamma"], want)
            # Change look only leaves CST OUT as it is: the gamma is not sent.
            self.assertNotIn("output_gamma", window.args("look"))
        text = summary({"clips": [{"clip": 1}], "output_gamma": {"used": "Rec.709-A", "chosen_by": "the default on "
                                                                  "macOS, where DaVinci Resolve runs"}}, "apply", 3)
        self.assertIn("CST OUT: Rec.709, Rec.709-A (the default on macOS, where DaVinci Resolve runs).", text)
        self.assertNotIn("CST OUT", summary({"clips": [{"clip": 1}]}, "apply", 3))


if __name__ == "__main__":
    unittest.main()


class UserLutsTest(unittest.TestCase):
    """0.3.1: the LUTs already on the computer, under their own names, at the strength dial; never copied."""

    def setUp(self):
        from nolgia_resolve.grading import userluts
        self.U = userluts
        self.root = tempfile.mkdtemp(prefix="nolgia-luts-")
        self.cfg = tempfile.mkdtemp(prefix="nolgia-cfg-")
        self.env = dict(os.environ)
        os.environ["NOLGIA_LUT_DIR"] = self.root
        os.environ["NOLGIA_CONFIG_DIR"] = self.cfg

        def cube(rel, header="", size=2):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            n = size - 1
            rows = ["%f %f %f" % (r / n, g / n, b / n) for b in range(size) for g in range(size) for r in range(size)]
            with open(path, "w") as handle:
                handle.write(header + "LUT_3D_SIZE %d\n" % size + "\n".join(rows) + "\n")
            return path
        self.cube = cube
        self.print_lut = cube("Film Looks/Rec709 Kodak 2383 D65.cube", "# Resolve Film Look LUT\n#   Input: Cineon Log\n")
        cube("Film Looks/DCI-P3 Kodak 2383 D65.cube", "#   Input: Cineon Log\n")
        cube("Sony/SLog3SGamut3.CineToLC-709.cube", "TITLE \"SLog3SGamut3.CineToLC_709\"\n")
        cube("VFX IO/Linear to Cineon Log.cube")
        cube("NOLGIA Grade/Looks/Print/x.cube")
        cube("Blackmagic Design/Blackmagic 4.6K Film to Video v4.cube", "BMD_TITLE \"4.6K Film to Video\"\n")
        self.mine = cube("My Pack/Film Emulation 5219.cube")
        self.bad = cube("Pack (2024), v2/Night.cube")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.cfg, ignore_errors=True)

    def test_detects_what_a_lut_takes(self):
        d = self.U.detect_input
        self.assertEqual(d("XH2S_FLog2_to_ETERNA_33grid", "")[0], "flog2")
        self.assertEqual(d("FLog_FGamut_to_PROVIA", "")[0], "flog")
        self.assertEqual(d("GFX100II_FLog2C_to_ETERNA", "")[0], "flog2c")
        self.assertEqual(d("Mavic3_DLogM_to_Rec709", "")[0], "unsupported")
        self.assertEqual(d("LogC4_to_Rec709", "")[0], "logc4")
        self.assertEqual(d("x", "#   Input: Cineon Log\n")[0], "cineon")
        self.assertEqual(d("Teal Summer", "")[0], "rec709")
        self.assertEqual(d("Leica L-Log to Rec.709", "")[0], "unsupported")  # a log with no transform here
        self.assertEqual(d("Olympus OM-Log400_to_BT.709", "")[0], "unsupported")
        self.assertEqual(d("Catalog Warm", "")[0], "rec709")

    def test_index_groups_and_skips(self):
        found = {e["name"]: e for e in self.U.index()}
        self.assertEqual(found["Rec709 Kodak 2383 D65"]["group"], self.U.INSTALLED)
        self.assertEqual(found["Rec709 Kodak 2383 D65"]["input"], "cineon")
        self.assertEqual(found["DCI-P3 Kodak 2383 D65"]["output"], "dci-p3")
        self.assertEqual(found["SLog3SGamut3.CineToLC-709"]["input"], "slog3")
        self.assertEqual(found["Blackmagic 4.6K Film to Video v4"]["input"], "unsupported")
        self.assertEqual(found["Film Emulation 5219"]["group"], self.U.YOURS)
        self.assertNotIn("Linear to Cineon Log", found)
        self.assertEqual(found["Night"]["input"], "unsupported")  # a DCTL cannot point at a path with ( ) or ,
        self.assertIn("bracket", found["Night"]["note"])
        self.assertNotIn("x", found)
        extra = tempfile.mkdtemp(prefix="nolgia-extra-")
        try:
            with open(os.path.join(extra, "A_FLog2_to_ETERNA.cube"), "w") as handle:
                handle.write("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8)
            self.U.save_folders([extra])
            names = {e["name"]: e for e in self.U.index()}
            self.assertEqual(names["A_FLog2_to_ETERNA"]["input"], "flog2")
        finally:
            shutil.rmtree(extra)

    def test_the_wrapper_points_at_the_file_and_never_copies_it(self):
        entry = self.U.find("Rec709 Kodak 2383 D65", self.U.index())
        path = library.install_user_lut(self.root, entry, 0.6)
        self.assertEqual(path, "NOLGIA Grade/LUTs at strength/Installed with DaVinci Resolve/Rec709 Kodak 2383 D65/"
                               "Rec709 Kodak 2383 D65 60%.dctl")
        with open(os.path.join(self.root, path), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("DEFINE_LUT(lut, %s)" % self.print_lut.replace("\\", "/"), text)
        self.assertIn("0.60", text)
        self.assertEqual(text.count("{"), text.count("}"))
        copies = [f for base, _d, files in os.walk(os.path.join(self.root, "NOLGIA Grade")) for f in files
                  if f.endswith(".cube")]
        self.assertEqual(copies, ["x.cube"])  # only the fixture's own file: nothing was copied in

    def test_every_input_space_makes_a_dctl(self):
        for space in self.U.INPUTS:
            if space == "auto":
                continue
            text = dctl.lut_at_strength("C:/LUTs/a b.cube", space, 0.5, "a b")
            self.assertEqual(text.count("{"), text.count("}"), space)
            self.assertIn("DEFINE_LUT(lut, C:/LUTs/a b.cube)", text)

    def test_a_dctl_applies_the_range_resolve_passes_over(self):
        # DaVinci Resolve reads LUT_3D_INPUT_RANGE and not DOMAIN_MIN / DOMAIN_MAX (NOL-3287).
        def cube(head):
            path = os.path.join(self.root, "Range.cube")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(head + "0 0 0\n" * 8)
            return path

        size = "LUT_3D_SIZE 2\n"
        own = ([-0.1, 0.0, 0.0], [1.1, 2.0, 4.0])
        text = "DOMAIN_MIN -0.1 0 0\nDOMAIN_MAX 1.1 2 4\n"
        for head in (size + text, text + size, "\ufeff" + text + size):
            self.assertEqual(self.U.unread_domain(cube(head)), own, head)
        for head in (size, size + "DOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n", size + "LUT_3D_INPUT_RANGE 0.0 2.0\n",
                     size + "DOMAIN_MIN 0 0 0\nDOMAIN_MAX 0 1 1\n", size + "DOMAIN_MAX 2 2\n"):
            self.assertIsNone(self.U.unread_domain(cube(head)), head)
        self.assertIsNone(self.U.unread_domain(os.path.join(self.root, "missing.cube")))

        def texts(domain):
            out = {s: dctl.lut_at_strength("C:/LUTs/a.cube", s, 0.5, "a", domain) for s in self.U.INPUTS if s != "auto"}
            out["maker"] = dctl.maker_lut_cst_in("C:/LUTs/a.cube", "Camera", "a", domain)
            return out

        plain, ranged = texts(None), texts(own)
        for space, text in ranged.items():
            call = text[text.index("APPLY_LUT("):]
            call = call[:call.index("lut);")]
            for lo, scale in ((-0.1, 1 / 1.2), (0.0, 0.5), (0.0, 0.25)):
                self.assertIn("- %s) * %s" % (dctl.f(lo), dctl.f(scale)), call, space)
            self.assertEqual(text.count("("), text.count(")"), space)
            self.assertNotIn(") - ", plain[space][plain[space].index("APPLY_LUT("):].split("lut);")[0], space)

    def test_python_twin(self):
        ident = lambda rgb: list(rgb)
        x = [C.di_encode(0.18), C.di_encode(0.3), C.di_encode(0.05)]
        for space in ("dwg", "rec709"):
            out = self.U.wrap_python(ident, space, 1.0)(x)
            self.assertLess(max(abs(a - b) for a, b in zip(out, x)), 2e-4, space)
        half = self.U.wrap_python(lambda rgb: [v + 0.1 for v in rgb], "dwg", 0.5)(x)
        self.assertAlmostEqual(half[0], x[0] + 0.05, places=6)

    def test_grade_with_a_lut(self):
        items = [FakeItem("C_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = FakeOps(self.root, items)
        ops.lut_folder = lambda: os.path.join(self.root, "NOLGIA")
        out = engine.Grader(ops).run(engine.validate_args({"lut": "Rec709 Kodak 2383 D65", "strength": 0.6}))
        self.assertEqual(out["lut"]["name"], "Rec709 Kodak 2383 D65")
        self.assertEqual(items[0].nodes[len(engine.LABELS) - 2]["label"], "LOOK")
        self.assertTrue(node(items[0], "LOOK")["params"][drx.LUT_PATH].endswith("Rec709 Kodak 2383 D65 60%.dctl"))
        with self.assertRaises(CommandError):
            engine.Grader(ops).run(engine.validate_args({"lut": "Blackmagic 4.6K Film to Video v4"}))
        with self.assertRaises(CommandError):
            engine.Grader(ops).run(engine.validate_args({"lut": "Night"}))
        with self.assertRaises(CommandError):
            engine.validate_args({"lut": "a", "look": "warm-print"})
        listing = engine.Grader(ops).run(engine.validate_args({"action": "looks"}))
        self.assertIn("Rec709 Kodak 2383 D65", [e["name"] for e in listing["installed_with_resolve"]])
        self.assertIn("Film Emulation 5219", [e["name"] for e in listing["your_luts"]])

    M1 = {"lut": "Rec709 Kodak 2383 D65", "camera": "rec709", "correct": False, "skin": False, "recipe": "film print",
          "exposure_trim": 0.3, "hue_bands": [{"centre": 161, "width": 12, "hue": 5, "sat": 0.9, "cmax": 0.13},
                                              {"centre": 116, "width": 13, "sat": 1.25, "lum": 0.18, "hue": -3}],
          "sky": {"stops": -0.6, "end": 0.66, "l0": 0.47, "l1": 0.55, "tint": [-0.24, -0.04, 0.2]}}

    def grade(self, args, name="C_take.mov"):
        items = [FakeItem(name, 0, 48, (1.0, 1.0, 1.0), 0.0)]
        ops = FakeOps(self.root, items)
        ops.lut_folder = lambda: os.path.join(self.root, "NOLGIA")
        return engine.Grader(ops).run(engine.validate_args(args)), items[0]

    def test_a_film_print_look_on_rec709_holds_the_top(self):
        out, item = self.grade(self.M1)
        self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\CST IN\\Rec.709 top held (NOLGIA display).dctl")
        self.assertAlmostEqual(node(item, "EXPOSURE")["params"][drx.OFFSET[1]] * drx.OFFSET_CODE / C.DI_STOP, 0.3, places=4)
        self.assertAlmostEqual(node(item, "CONTRAST")["params"][drx.CONTRAST], 0.9, places=6)
        self.assertAlmostEqual(node(item, "SAT")["params"][drx.SATURATION], 0.95, places=6)
        for label in ("LUMA SAT", "HUE", "VIGNETTE", "SKY", "HALATION"):
            self.assertTrue(node(item, label)["params"][drx.LUT_PATH].endswith(".dctl"), label)
        self.assertEqual(node(item, "GRAIN")["params"], {})
        self.assertEqual(node(item, "SKIN")["params"], {})  # the grade M1 has no skin line step
        self.assertTrue(node(item, "LOOK")["params"][drx.LUT_PATH].endswith("Rec709 Kodak 2383 D65 100%.dctl"))
        self.assertEqual(out["steps"], {"on": ["LUMA SAT", "HUE", "VIGNETTE", "SKY", "HALATION"], "held_top": True,
                                        "exposure_trim_stops": 0.3})
        self.assertEqual(out["recipe"]["name"], "film print")
        self.assertIn("grain: \"light\"", out["recipe"]["grain"])  # the recipe fills no grain; `grain` gives it
        with open(os.path.join(self.root, node(item, "HUE")["params"][drx.LUT_PATH].replace("\\", os.sep)),
                  encoding="utf-8") as handle:
            self.assertIn("centre 161 width 12: hue +5, sat x0.9, +0 stop, chroma under 0.13", handle.read())
        # hold_top off: the plain CST IN, the rest as asked.
        out, item = self.grade(dict(self.M1, hold_top=False))
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH], "NOLGIA Grade\\CST IN\\Rec.709 (NOLGIA display).dctl")
        self.assertFalse(out["steps"]["held_top"])
        # A camera log clip is not a display picture: its own CST IN (Resolve's Color Space Transform), and the print
        # LUT ends on a display, so CST OUT stays NOLGIA's display DCTL.
        out, item = self.grade(dict(self.M1, camera="slog3"))
        self.assertEqual(node(item, "CST IN")["params"]["ofx"]["inputColorSpace"], "SGAMUT3CINE_COLORSPACE")
        self.assertEqual(node(item, "CST OUT")["params"][drx.LUT_PATH],
                         "NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")

    def test_only_a_film_print_look_holds_the_top(self):
        out, item = self.grade({"lut": "Film Emulation 5219", "camera": "rec709", "correct": False})  # a Rec.709 look
        self.assertEqual(node(item, "CST IN")["params"][drx.LUT_PATH], "NOLGIA Grade\\CST IN\\Rec.709 (NOLGIA display).dctl")
        self.assertNotIn("steps", out)
        with self.assertRaises(CommandError) as caught:
            self.grade({"lut": "Film Emulation 5219", "camera": "rec709", "recipe": "film print"})
        self.assertIn("takes rec709", str(caught.exception))

    def test_window_add_folder_lists_once(self):
        import fake_ui
        from nolgia_resolve.gradewin import GradeWindow

        class Panel(object):
            def __init__(self):
                self.ui = fake_ui.UIManager()
                self.disp = fake_ui.Dispatcher(self.ui)
                self.log = lambda message: None

            def other_window_closes(self, hide):
                return lambda ev: hide()

            def _guard(self, fn):
                return fn

            def _click(self, element_id, fn):
                return fn

        window = GradeWindow(Panel())
        window.show()
        tree = window.items["Looks"]
        before = len(tree.rows)
        extra = tempfile.mkdtemp(prefix="nolgia-mine-")
        try:
            with open(os.path.join(extra, "Warm Dusk.cube"), "w") as handle:
                handle.write("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8)
            window.items["Folder"].Text = extra
            window._add_folder()
            families = [row.Text[0] for row in tree.rows]
            self.assertEqual(len(tree.rows), before + 1)
            self.assertEqual(families.count("Free from the maker"), len(self.U.OFFICIAL))
            self.assertEqual(families[-len(self.U.OFFICIAL):], ["Free from the maker"] * len(self.U.OFFICIAL))
            self.assertIn(("Your LUTs", "Warm Dusk"), [(row.Text[0], row.Text[1]) for row in tree.rows])
        finally:
            shutil.rmtree(extra)
