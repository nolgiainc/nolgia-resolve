# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Which camera shot each clip (grading/camera.py): every signal on made-up metadata and made-up MP4 and QuickTime
boxes, the log or not rule on made frames, the maker's LUT, and the grade that asks instead of guessing."""

import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)

from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import camera as K
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import cst, drx, engine, userluts
from test_grading import FakeItem, FakeOps, as_if_on, node

import camera_footage


def box(kind, payload=b""):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def full(kind, payload=b""):
    return box(kind, b"\0\0\0\0" + payload)


def qt_text(kind, text):
    """A QuickTime user data text (16-bit length, 16-bit language, the text)."""
    data = text.encode("utf-8")
    return box(kind, struct.pack(">HH", len(data), 0x55C4) + data)


def mp4_text(kind, text):
    """An MP4 writer's user data text: a data box inside."""
    return box(kind, box(b"data", struct.pack(">II", 1, 0) + text.encode("utf-8")))


def apple_keys(pairs):
    """moov/meta with Apple's metadata keys (QuickTime style: no version before the children)."""
    hdlr = full(b"hdlr", b"\0\0\0\0mdta" + b"\0" * 12 + b"\0")
    keys = full(b"keys", struct.pack(">I", len(pairs)) + b"".join(
        struct.pack(">I4s", 8 + len(k), b"mdta") + k.encode("utf-8") for k, _ in pairs))
    ilst = box(b"ilst", b"".join(
        box(struct.pack(">I", i), box(b"data", struct.pack(">II", 1, 0) + v.encode("utf-8")))
        for i, (_, v) in enumerate(pairs, start=1)))
    return box(b"meta", hdlr + keys + ilst)


def sony_xml(gamma="s-log3-cine", primaries="S-Gamut3.Cine", model="ILME-FX3"):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:'
            'nonRealTimeMeta:ver.2.20">\n<Device manufacturer="Sony" modelName="%s" serialNo="0000000"/>\n'
            '<AcquisitionRecord><Group name="CameraUnitMetadataSet">\n'
            '<Item name="CaptureGammaEquation" value="%s"/>\n<Item name="CaptureColorPrimaries" value="%s"/>\n'
            '</Group></AcquisitionRecord>\n</NonRealTimeMeta>\n' % (model, gamma, primaries))


def sony_box(xml):
    """moov/meta (an ISO full box) with a handler and the XML in an xml box, as Sony's files carry it."""
    return full(b"meta", full(b"hdlr", b"\0\0\0\0nrtm" + b"\0" * 12 + b"\0") + full(b"xml ", xml.encode("utf-8")))


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nolgia-camera-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def file(self, name, *boxes, media=4096):
        """A tiny file: ftyp, a media box of `media` bytes, then the boxes."""
        path = os.path.join(self.dir, name)
        with open(path, "wb") as handle:
            handle.write(box(b"ftyp", b"isom\0\0\0\0isom") + box(b"mdat", b"\0" * media) + b"".join(boxes))
        return path


class WordsTest(unittest.TestCase):
    def test_logs_named_in_text(self):
        for text, want in (("D-Log M", "dlogm"), ("DJI D-Log M to Rec709", "dlogm"), ("dlogm", "dlogm"),
                           ("D-Log", "dlog"), ("D-LOG / D-Gamut", "dlog"), ("S-Log3", "slog3"),
                           ("S-Log3/S-Gamut3.Cine", "slog3"), ("SLog3SGamut3", "slog3sg3"), ("S-Log3 S-Gamut3", "slog3sg3"),
                           ("Log3G10", "log3g10"), ("REDWideGamutRGB Log3G10", "log3g10"), ("LogC4", "logc4"),
                           ("Log C3", "logc3"), ("ARRI LogC", "logc3"), ("Canon Log 3", "clog3"), ("C-Log2", "clog2"),
                           ("F-Log2 C", "flog2c"), ("F-Log2", "flog2"), ("F-Log", "flog"), ("V-Log", "vlog"),
                           ("N-Log", "nlog"), ("Apple Log", "applelog"), ("Blackmagic Design Film Gen 5", "bmdfilm5"),
                           ("OM-Log400", "omlog400"), ("A001_C002_SLOG3.MXF", "slog3")):
            self.assertEqual(K.log_in_text(text), ("camera", want), text)
        for text, want in (("S-Log2", "Sony S-Log2"), ("L-Log", "Leica L-Log"), ("Samsung Log", "Samsung Log"),
                           ("HLG", "HLG"), ("Canon Log", "Canon Log"), ("canonlog", "Canon Log"),
                           ("REDlogFilm", "REDlogFilm")):
            self.assertEqual(K.log_in_text(text), ("unmapped", want), text)
        for text in ("interview.mov", "", "Rec.709", "dialog take 3", "C0077.MP4", "DJI_0001.MP4", "logcat",
                     "Fred log"):
            self.assertEqual(K.log_in_text(text), (None, None), text)
        # The engine's old helper keeps its answers.
        self.assertEqual(engine.camera_from_text("A001_C002_SLOG3.MXF"), "slog3")
        self.assertEqual(engine.camera_from_text("D-Log M"), "dlogm")
        self.assertEqual(engine.camera_from_text("BT.709"), "rec709")

    def test_makers_and_names(self):
        self.assertEqual(K.maker_of("DJI")[0], "DJI")
        self.assertEqual(K.maker_of("SONY")[0], "Sony")
        self.assertEqual(K.maker_of("OM Digital Solutions")[0], "OM System")
        self.assertIsNone(K.maker_of("Redmond")[0])  # a word that starts like a maker is not one
        for name, maker in (("DJI_0001.MP4", "DJI"), ("DJI_20250101120000_0001_D.MP4", "DJI"), ("C0077.MP4", "Sony"),
                            ("clip.braw", "Blackmagic Design"), ("A001_C002.R3D", "RED"), ("interview.mov", None)):
            self.assertEqual(K.name_hint("/media/" + name)[0], maker, name)
        maker, words = K.name_hint("/media/A001C002_250101_R1AB.mov")
        self.assertIsNone(maker)
        self.assertIn("cinema camera", words)

    def test_sony_xml(self):
        facts = K.sony_xml(sony_xml())
        self.assertEqual((facts["make"], facts["model"], facts["gamma"], facts["primaries"]),
                         ("Sony", "ILME-FX3", "s-log3-cine", "S-Gamut3.Cine"))
        self.assertEqual(K.sony_camera(facts)[0], "slog3")
        self.assertEqual(K.sony_camera(K.sony_xml(sony_xml("s-log3", "S-Gamut3")))[0], "slog3sg3")
        self.assertEqual(K.sony_camera(K.sony_xml(sony_xml("s-log2", "S-Gamut")))[0], ("unmapped", "Sony S-Log2"))
        self.assertEqual(K.sony_camera(K.sony_xml(sony_xml("rec709", "rec709")))[0], "rec709")
        self.assertEqual(K.sony_camera(K.sony_xml(sony_xml("s-cinetone", "rec709")))[0], "rec709")
        self.assertEqual(K.sony_camera({}), (None, None))


class BoxesTest(Folder):
    def test_quicktime_user_data(self):
        path = self.file("A.MOV", box(b"moov", box(b"udta", qt_text(b"\xa9mak", "DJI") + qt_text(b"\xa9mod", "OSMO POCKET 3"))))
        facts = K.container_facts(path)
        self.assertEqual((facts["make"], facts["model"]), ("DJI", "OSMO POCKET 3"))

    def test_mp4_user_data(self):
        path = self.file("B.MP4", box(b"moov", box(b"udta", mp4_text(b"\xa9mak", "Panasonic"))))
        self.assertEqual(K.container_facts(path)["make"], "Panasonic")

    def test_apple_keys(self):
        path = self.file("C.MOV", box(b"moov", apple_keys([("com.apple.quicktime.make", "RED"),
                                                           ("com.apple.quicktime.model", "KOMODO"),
                                                           ("com.apple.quicktime.camera.gamma", "Log3G10")])))
        facts = K.container_facts(path)
        self.assertEqual((facts["make"], facts["model"]), ("RED", "KOMODO"))
        self.assertEqual(facts["keys"]["com.apple.quicktime.camera.gamma"], "Log3G10")

    def test_sony_xml_in_the_file(self):
        path = self.file("C0001.MP4", box(b"moov", full(b"mvhd", b"\0" * 96) + sony_box(sony_xml())))
        facts = K.container_facts(path)
        self.assertIn("CaptureGammaEquation", facts["xml"])
        self.assertEqual(facts["make"], "Sony")

    def test_only_the_metadata_is_read(self):
        """A file of a megabyte of media: the media is skipped, never read."""
        path = self.file("D.MOV", box(b"moov", box(b"udta", qt_text(b"\xa9mak", "Sony"))), media=1024 * 1024)
        facts = K.container_facts(path)
        self.assertEqual(facts["make"], "Sony")
        self.assertLess(facts["read"], 200)
        # A cap on what one file may cost, and a broken file says so instead of failing.
        self.assertIsNone(K.container_facts(path, limit=10)["make"])
        broken = os.path.join(self.dir, "broken.mov")
        with open(broken, "wb") as handle:
            handle.write(struct.pack(">I4s", 99999, b"moov") + b"\xa9mak")
        self.assertIsNone(K.container_facts(broken)["make"])
        self.assertIn("error", K.container_facts(os.path.join(self.dir, "missing.mov")))


class IdentifyTest(Folder):
    def answer(self, props=None, name="clip.mov", path=None):
        path = path or os.path.join(self.dir, name)
        return K.identify_from(dict({"Clip Name": name, "File Path": path}, **(props or {})), path, name)

    def test_resolves_properties_name_the_log(self):
        a = self.answer({"Gamma Notes": "D-Log M", "Camera Manufacturer": "DJI"})
        self.assertEqual((a["camera"], a["sure"], a["maker"]), ("dlogm", True, "DJI"))
        self.assertIn("Gamma Notes: D-Log M", a["found_by"])
        a = self.answer({"Camera Type": "RED KOMODO 6K", "Color Space Notes": "REDWideGamutRGB/Log3G10"})
        self.assertEqual((a["camera"], a["sure"]), ("log3g10", True))
        a = self.answer({"Gamma Notes": "Rec.709"})
        self.assertEqual((a["camera"], a["sure"]), ("rec709", True))

    def test_a_log_nolgia_has_no_cst_in_for_is_refused_by_name(self):
        a = self.answer({"Gamma Notes": "S-Log2"})
        self.assertEqual((a["camera"], a["sure"], a["unmapped"]), (None, False, "Sony S-Log2"))

    def test_the_files_own_boxes(self):
        path = self.file("C0001.MP4", box(b"moov", sony_box(sony_xml())))
        a = self.answer(path=path, name="C0001.MP4")
        self.assertEqual((a["camera"], a["sure"], a["maker"], a["model"]), ("slog3", True, "Sony", "ILME-FX3"))
        self.assertIn("the file's own XML (Sony): CaptureGammaEquation s-log3-cine", a["found_by"])
        path = self.file("A001.MOV", box(b"moov", apple_keys([("com.apple.quicktime.make", "RED"),
                                                              ("com.apple.quicktime.camera.gamma", "Log3G10")])))
        a = self.answer(path=path, name="A001.MOV")
        self.assertEqual((a["camera"], a["sure"], a["maker"]), ("log3g10", True, "RED"))

    def test_a_sony_sidecar(self):
        path = os.path.join(self.dir, "C0002.MP4")
        with open(os.path.join(self.dir, "C0002M01.XML"), "w") as handle:
            handle.write(sony_xml("s-log3", "S-Gamut3"))
        a = self.answer(path=path, name="C0002.MP4")
        self.assertEqual((a["camera"], a["sure"]), ("slog3sg3", True))
        self.assertIn("sidecar", a["found_by"])

    def test_a_maker_without_a_log_named_needs_the_picture(self):
        path = self.file("DJI_0004.MP4", box(b"moov", box(b"udta", qt_text(b"\xa9mak", "DJI") + qt_text(b"\xa9mod", "FC3582"))))
        a = self.answer(path=path, name="DJI_0004.MP4")
        self.assertEqual((a["camera"], a["sure"], a["measure"], a["choices"]), (None, False, True, ["dlogm", "dlog", "rec709"]))
        self.assertIn("a DJI camera (FC3582)", a["found_by"])
        # Its picture: not log is sure; log leaves two of DJI's logs, so it asks which.
        a2 = K.decide(a, "not log", "deep blacks")
        self.assertEqual((a2["camera"], a2["sure"]), ("rec709", True))
        a3 = K.decide(a, "log", "lifted blacks")
        self.assertEqual((a3["sure"], a3["choices"]), (False, ["dlogm", "dlog"]))
        self.assertEqual(a3["ask"], "Which is this clip: DJI D-Log M (dlogm) or DJI D-Log / D-Gamut (dlog)?")
        a4 = K.decide(a, "unclear", "could be either")
        self.assertEqual((a4["sure"], a4["choices"]), (False, ["dlogm", "dlog", "rec709"]))

    def test_an_osmo_records_d_log_m(self):
        path = self.file("DJI_0002.MP4", box(b"moov", box(b"udta", qt_text(b"\xa9mak", "DJI") + qt_text(b"\xa9mod", "OSMO POCKET 3"))))
        a = self.answer(path=path, name="DJI_0002.MP4")
        self.assertEqual((a["camera"], a["sure"], a["choices"]), ("dlogm", False, ["dlogm", "rec709"]))
        self.assertEqual(K.decide(a, "log", "lifted")["camera"], "dlogm")
        self.assertTrue(K.decide(a, "log", "lifted")["sure"])

    def test_a_log_between_black_bars_asks(self):
        """bars: the frames had black bars left out. Log from the picture alone then never settles a camera; a name
        that names the log still does, and not log is as without bars."""
        path = self.file("DJI_0002.MP4", box(b"moov", box(b"udta", qt_text(b"\xa9mak", "DJI") + qt_text(b"\xa9mod", "OSMO POCKET 3"))))
        a = self.answer(path=path, name="DJI_0002.MP4")
        self.assertEqual(K.decide(a, "log", "lifted"), K.decide(a, "log", "lifted", bars=False))
        b = K.decide(a, "log", "lifted", bars=True)
        self.assertEqual((b["camera"], b["sure"], b["choices"]), ("dlogm", False, ["dlogm", "rec709"]))
        self.assertEqual(b["ask"], "Which is this clip: DJI D-Log M (dlogm) or Rec.709 (not log) (rec709)?")
        self.assertIn("but black bars were left out of it", b["found_by"])
        self.assertEqual(K.decide(a, "not log", "deep", bars=True), K.decide(a, "not log", "deep"))
        a = self.answer(name="A_SLOG3.mov")
        self.assertEqual(K.decide(a, "log", "lifted", bars=True), K.decide(a, "log", "lifted"))
        self.assertTrue(K.decide(a, "log", "lifted", bars=True)["sure"])

    def test_a_file_name_is_a_hint_the_picture_must_confirm(self):
        a = self.answer(name="A_SLOG3.mov")
        self.assertEqual((a["camera"], a["sure"], a["choices"]), ("slog3", False, ["slog3", "rec709"]))
        self.assertTrue(K.decide(a, "log", "lifted")["sure"])
        self.assertEqual(K.decide(a, "log", "lifted")["camera"], "slog3")
        # A picture that is not log against a name that says log: it asks.
        self.assertFalse(K.decide(a, "not log", "deep blacks")["sure"])
        # A maker's name pattern alone says the maker, never the gamma.
        a = self.answer(name="DJI_0003.MP4")
        self.assertEqual((a["camera"], a["sure"], a["maker"]), (None, False, "DJI"))
        a = self.answer(name="interview.mov")
        self.assertEqual((a["camera"], a["sure"], a["choices"]), (None, False, ["rec709"]))
        self.assertEqual(K.decide(a, "log", "lifted")["choices"], list(C.CAMERAS) + list(K.MAKER_LUTS))


class PictureTest(unittest.TestCase):
    def test_no_made_picture_is_called_wrong(self):
        """Every made picture (camera_footage: six scenes, three exposures here, every log both ways Resolve reads
        it, and three kinds that are not log): what the rule cannot tell it calls unclear, never the other."""
        counts, wrong = camera_footage.table(stops=(-2, 0, 2), w=48, h=27)
        self.assertEqual(wrong, [])
        self.assertGreater(counts[("log", "log")], 150)
        self.assertGreater(counts[("not log", "not log")], 15)

    def test_what_it_says(self):
        px = camera_footage.scene("interior", 48, 27)
        verdict, why = K.log_verdict(K.picture_stats(camera_footage.record(px, "slog3", 0)))
        self.assertEqual(verdict, "log")
        self.assertIn("lifted blacks, a low top and little color for its contrast", why)
        verdict, why = K.log_verdict(K.picture_stats(camera_footage.record(px, "bt709", 0)))
        self.assertEqual(verdict, "not log")
        self.assertIn("deeper than any log curve's black", why)
        fog = camera_footage.scene("fog", 48, 27)
        self.assertEqual(K.log_verdict(K.picture_stats(camera_footage.record(fog, "slog3", 0)))[0], "unclear")


def cube(path, size=2):
    with open(path, "w") as handle:
        handle.write("TITLE \"made for a test\"\nLUT_3D_SIZE %d\n" % size)
        for b in range(size):
            for g in range(size):
                for r in range(size):
                    handle.write("%f %f %f\n" % (r / (size - 1.0), g / (size - 1.0), b / (size - 1.0)))


def entry(path, group=userluts.INSTALLED, folder="DJI"):
    name = os.path.splitext(os.path.basename(path))[0]
    return {"id": name, "name": name, "path": path, "folder": folder, "group": group, "input": "unsupported"}


class MakerLutTest(Folder):
    def test_found_by_name_resolves_own_first(self):
        om = entry("/luts/Olympus/Olympus OM-Log400_to_BT.709_v1.0.cube", folder="Olympus")
        x5 = entry("/luts/DJI/DJI_X5_DLog_to_Rec709.cube")
        mine = entry("/mine/DJI D-Log M to Rec.709 TEST.cube", userluts.YOURS, "")
        self.assertIs(K.maker_lut("omlog400", [x5, om, mine]), om)
        self.assertIsNone(K.maker_lut("dlogm", [x5, om]))  # D-Log is not D-Log M
        self.assertIs(K.maker_lut("dlogm", [x5, om, mine]), mine)
        creative = entry("/mine/D-Log M teal look.cube", userluts.YOURS, "")
        self.assertIsNone(K.maker_lut("dlogm", [creative]))  # a conversion LUT names Rec.709
        text = K.refusal("dlogm")
        self.assertIn("DJI D-Log M is not in DaVinci Resolve's Color Space Transform", text)
        self.assertIn("DJI's own D-Log M to Rec.709 LUT", text)


class GradeTest(Folder):
    def setUp(self):
        Folder.setUp(self)
        as_if_on(self, "win32")
        self.luts = []
        patch = mock.patch.object(engine.Grader, "user_luts", lambda grader, args: list(self.luts))
        patch.start()
        self.addCleanup(patch.stop)

    def ops(self, *items):
        self.items = list(items)
        return FakeOps(os.path.join(self.dir, "root"), self.items)

    def clip(self, name, start, shot, props):
        item = FakeItem(name, start, start + 48, (1.0, 1.0, 1.0), 0.0)
        item.shot, item.props = shot, props
        return item

    def test_a_clip_not_sure_asks_and_nothing_changes(self):
        ops = self.ops(self.clip("A_SLOG3.mov", 0, "slog3", {}),
                       self.clip("DJI_0004.MP4", 48, "dlog", {"Camera Manufacturer": "DJI"}))
        with self.assertRaises(CommandError) as caught:
            engine.Grader(ops).run(engine.validate_args({"correct": False}))
        need = caught.exception.result["needs_camera"]
        self.assertEqual([(n["clip"], n["name"], n["camera_choices"]) for n in need],
                         [(2, "DJI_0004.MP4", ["dlogm", "dlog"])])
        self.assertIn("the picture measures as log", need[0]["camera_found_by"])
        self.assertIn("Which is clip 2 (DJI_0004.MP4): DJI D-Log M (dlogm) or DJI D-Log / D-Gamut (dlog)?",
                      str(caught.exception))
        for item in self.items:
            self.assertEqual((item.versions, item.current, item.nodes), (["Version 1"], "Version 1", []))
        # Said for that clip, it grades: CST IN is DaVinci Resolve's D-Log CST, read back from the node.
        out = engine.Grader(ops).run(engine.validate_args({"correct": False, "cameras": {"2": "dlog"}}))
        clips = dict((c["clip"], c) for c in out["clips"])
        self.assertEqual((clips[1]["camera"], clips[1]["camera_sure"]), ("slog3", True))
        self.assertIn("the picture measures as log", clips[1]["camera_found_by"])
        self.assertEqual((clips[2]["camera"], clips[2]["camera_found_by"]), ("dlog", "given for this clip (`cameras`)"))
        ofx = node(self.items[1], "CST IN")["params"]["ofx"]
        self.assertEqual((ofx["inputColorSpace"], ofx["inputGamma"]), cst.CAMERAS["dlog"])

    def test_a_graded_clip_is_measured_in_its_new_version(self):
        item = self.clip("A_SLOG3.mov", 0, "slog3", {})
        item.nodes = [{"label": "", "params": {drx.LUT_PATH: "Their look.cube"}, "on": True}]
        ops = self.ops(item)
        out = engine.Grader(ops).run(engine.validate_args({"correct": False}))
        self.assertEqual((out["clips"][0]["camera"], out["clips"][0]["camera_sure"]), ("slog3", True))
        self.assertEqual(item.versions, ["Version 1", "NOLGIA grade"])  # one version: measured in it, graded in it
        # Not sure in its new version: the version is taken back and the clip's own is loaded again.
        item = self.clip("interview.mov", 0, "rec709", {})
        item.nodes = [{"label": "", "params": {drx.LUT_PATH: "Their look.cube"}, "on": True}]
        item.gains = (1.0, 1.0, 1.0)
        ops = self.ops(item)
        with self.assertRaises(CommandError):
            engine.Grader(ops).run(engine.validate_args({"correct": False}))
        self.assertEqual((item.versions, item.current), (["Version 1"], "Version 1"))

    def test_d_log_m_comes_in_through_the_makers_lut(self):
        ops = self.ops(self.clip("DJI_0002.MP4", 0, "dlog", {"Gamma Notes": "D-Log M"}),
                       self.clip("C0001.MP4", 48, "slog3", {"Gamma Notes": "S-Log3"}))
        with self.assertRaises(CommandError) as caught:
            engine.Grader(ops).run(engine.validate_args({"correct": False}))
        self.assertEqual(caught.exception.result, {"needs_lut": "dlogm", "clips": [1]})
        self.assertIn("Clip 1 (DJI_0002.MP4) was recorded in DJI D-Log M: DJI D-Log M is not in DaVinci Resolve's",
                      str(caught.exception))
        self.assertEqual(self.items[0].versions, ["Version 1"])
        path = os.path.join(self.dir, "DJI D-Log M to Rec.709 TEST.cube")
        cube(path)
        self.luts = [entry(path, userluts.YOURS, "")]
        out = engine.Grader(ops).run(engine.validate_args({"correct": False}))
        clip = out["clips"][0]
        self.assertEqual((clip["camera"], clip["camera_sure"]), ("dlogm", True))
        dctl = "NOLGIA Grade/CST IN/Maker LUTs/DJI D-Log M to Rec.709 TEST.dctl"
        self.assertEqual(node(self.items[0], "CST IN")["params"][drx.LUT_PATH].replace("\\", "/"), dctl)
        with open(os.path.join(self.dir, "root", dctl)) as handle:
            text = handle.read()
        self.assertIn("DEFINE_LUT(lut, %s)" % path.replace("\\", "/"), text)
        # Resolve 21.1.1 did not compile a node's DCTL whose result came from the pixel only through APPLY_LUT.
        self.assertIn("return make_float3(o.x + 0.0f * p_R, o.y + 0.0f * p_G, o.z + 0.0f * p_B);", text)
        self.assertIn("has no DJI D-Log M", clip["cst_in_why"])
        # Its CST OUT is NOLGIA's display rendering, the exact inverse of how CST IN came back; the S-Log3 clip
        # keeps DaVinci Resolve's own.
        self.assertEqual(node(self.items[0], "CST OUT")["params"][drx.LUT_PATH].replace("\\", "/"),
                         "NOLGIA Grade/CST OUT/DWG to Rec.709 (NOLGIA display).dctl")
        self.assertIn("maker's LUT", clip["cst_out"]["why"])
        self.assertIn("ofx", node(self.items[1], "CST OUT")["params"])
        self.assertEqual(out["cst_out"]["node"], "Color Space Transform: DaVinci Wide Gamut / Intermediate to Rec.709, "
                                                 "Gamma 2.4")

    def test_a_makers_dctl_written_in_the_call_is_in_resolves_lut_list_before_it_is_used(self):
        # NOL-2942: DaVinci Resolve 21.1.1 reads a node's DCTL from its LUT list. A maker's DCTL written after the
        # call's refresh was not in it, and CST IN passed the picture through with no error (37.78 levels off the
        # maker's LUT, read back on Windows). The DCTL is written, then the list refreshed, then the nodes laid.
        item = self.clip("DJI_0002.MP4", 0, "dlog", {"Gamma Notes": "D-Log M"})
        ops = self.ops(item)
        path = os.path.join(self.dir, "DJI D-Log M to Rec.709 TEST.cube")
        cube(path)
        self.luts = [entry(path, userluts.YOURS, "")]
        dctl = os.path.join(self.dir, "root", "NOLGIA Grade", "CST IN", "Maker LUTs", "DJI D-Log M to Rec.709 TEST.dctl")
        seen = []  # at each refresh: (the maker's DCTL is on disk, nodes laid on the clip yet)
        ops.RefreshLUTList = lambda: seen.append((os.path.exists(dctl), any(n.get("label") for n in item.nodes)))
        out = engine.Grader(ops).run(engine.validate_args({"correct": False}))
        self.assertEqual(out["clips"][0]["camera"], "dlogm")
        self.assertTrue(os.path.exists(dctl))
        self.assertIn((True, False), seen, seen)

    def test_a_log_nolgia_cannot_convert_is_refused_by_name(self):
        ops = self.ops(self.clip("A.mov", 0, "slog3", {"Gamma Notes": "S-Log2"}))
        with self.assertRaises(CommandError) as caught:
            engine.Grader(ops).run(engine.validate_args({}))
        self.assertIn("was recorded in Sony S-Log2", str(caught.exception))
        self.assertEqual(caught.exception.result["needs_camera"][0]["camera_unmapped"], "Sony S-Log2")

    def test_inspect_shows_each_clips_answer_and_changes_nothing(self):
        graded = self.clip("B_SLOG3.mov", 48, "slog3", {})
        graded.nodes = [{"label": "", "params": {}, "on": True}, {"label": "", "params": {}, "on": True}]
        ops = self.ops(self.clip("A_SLOG3.mov", 0, "slog3", {}), graded,
                       self.clip("C0003.MP4", 96, "slog3", {"Gamma Notes": "S-Log3"}),
                       self.clip("DJI_0002.MP4", 144, "dlog", {"Gamma Notes": "D-Log M"}))
        before = [(i.versions, list(i.nodes)) for i in self.items]
        out = engine.Grader(ops).run(engine.validate_args({"action": "inspect"}))
        clips = dict((c["clip"], c) for c in out["clips"])
        self.assertEqual((clips[1]["camera"], clips[1]["camera_sure"]), ("slog3", True))
        self.assertEqual(clips[1]["camera_measured"]["verdict"], "log")
        self.assertEqual((clips[2]["camera"], clips[2]["camera_sure"]), ("slog3", False))
        self.assertIn("not measured: the clip has a grade (2 nodes)", clips[2]["camera_found_by"])
        self.assertIn("Which is clip 2 (B_SLOG3.mov)", clips[2]["camera_ask"])
        self.assertEqual(clips[3]["camera_cst_in"], "Color Space Transform: Sony S-Log3 / S-Gamut3.Cine to DaVinci "
                                                    "Wide Gamut / Intermediate")
        self.assertTrue(clips[4]["camera_cst_in"].startswith("refused: DJI D-Log M is not in"))
        self.assertIn("Ask the person only about clips where it is false", out["cameras_note"])
        self.assertEqual([(i.versions, i.nodes) for i in self.items], before)
        self.assertFalse(ops.changed)


class Activity(object):
    def __init__(self):
        self.seen = []

    def add(self, *a):
        self.seen.append(("add",) + a)

    def update(self, *a):
        self.seen.append(("update",) + a)


class WindowTest(GradeTest):
    """The Grade window's list under Camera: each clip's camera before grading, and one clip's camera set there."""

    def window(self, ops):
        import test_thumbs
        from nolgia_resolve.gradewin import GradeWindow
        os.environ["NOLGIA_LUT_DIR"] = os.path.join(self.dir, "luts")
        os.makedirs(os.environ["NOLGIA_LUT_DIR"], exist_ok=True)
        panel = test_thumbs.Panel(ops)
        panel.controller.activity = Activity()
        window = GradeWindow(panel)
        window.show()
        test_thumbs.run_ticks(window)
        return window

    def setUp(self):
        GradeTest.setUp(self)
        self.env = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.env)))

    def test_find_then_set_one_clips_camera(self):
        from nolgia_resolve.gradewin import CAMERAS, CAMERAS_HINT
        ops = self.ops(self.clip("C0001.MP4", 0, "slog3", {"Gamma Notes": "S-Log3"}),
                       self.clip("DJI_0004.MP4", 48, "dlog", {"Camera Manufacturer": "DJI"}))
        window = self.window(ops)
        tree = window.items["ClipCameras"]
        self.assertEqual(tree.rows[0].Text[2], CAMERAS_HINT)
        before = [(i.versions, list(i.nodes)) for i in self.items]
        window.win.fire("FindCameras")
        self.assertEqual([r.Text[0] for r in tree.rows], ["1  C0001.MP4", "2  DJI_0004.MP4"])
        self.assertEqual(tree.rows[0].Text[1], "Sony S-Log3 / S-Gamut3.Cine")
        self.assertEqual(tree.rows[1].Text[1], "Not sure: DJI D-Log M or DJI D-Log / D-Gamut")
        self.assertIn("the picture measures as log", tree.rows[1].Text[2])
        self.assertIn("not sure of clip 2", window.items["GradeStatus"].Text)
        self.assertEqual([(i.versions, i.nodes) for i in self.items], before)  # finding changes nothing
        # A grade now asks, and the list says which clip.
        window.win.fire("Apply")
        self.assertIn("Which is clip 2 (DJI_0004.MP4)", window.items["GradeStatus"].Text)
        # Set clip 2 to D-Log there, and grade.
        tree.__dict__["current"] = 1
        window.items["ClipCamera"].CurrentIndex = [k for k, _ in CAMERAS[1:]].index("dlog")
        window.win.fire("SetClipCamera")
        self.assertEqual(window.clip_cameras, {2: "dlog"})
        self.assertEqual(tree.rows[1].Text[1], "DJI D-Log / D-Gamut (set by you)")
        self.assertEqual(window.args("apply")["cameras"], {"2": "dlog"})
        # The pictures read each clip as the list has it: clip 1 as found, clip 2 as set.
        self.assertEqual(window.frame_cameras()[2], ("dlog", "set for this clip in the Camera list"))
        self.assertEqual(window.frame_cameras()[1][0], "slog3")
        window.items["Looks"].__dict__["current"] = 0  # No look
        self.assertNotIn("cameras", window.args("look"))
        window.win.fire("Apply")
        self.assertTrue(window.items["GradeStatus"].Text.startswith("Graded 2 clips"), window.items["GradeStatus"].Text)
        ofx = node(self.items[1], "CST IN")["params"]["ofx"]
        self.assertEqual((ofx["inputColorSpace"], ofx["inputGamma"]), cst.CAMERAS["dlog"])


class FrameCameraTest(GradeTest):
    """The look pictures' frame (gradewin.clip_frame) takes the clip's camera from the Camera row's list."""

    def test_the_list_over_the_clips_metadata(self):
        from nolgia_resolve import gradewin
        ops = self.ops(self.clip("DJI_0004.MP4", 0, "dlog", {"Camera Manufacturer": "DJI"}))
        frame = gradewin.clip_frame(ops, "auto", clips={1: ("dlog", "set for this clip in the Camera list")})
        self.assertEqual(frame.source["camera"], "dlog")
        self.assertIn("set for this clip in the Camera list", frame.what)
        # A log only its maker's LUT converts is read as Rec.709 for the pictures, and says so.
        frame = gradewin.clip_frame(ops, "auto", clips={1: ("dlogm", "set for this clip in the Camera list")})
        self.assertEqual(frame.source["camera"], "rec709")
        self.assertIn("the pictures read it as Rec.709", frame.what)


class ArgsTest(unittest.TestCase):
    def test_cameras(self):
        args = engine.validate_args({"cameras": {"3": "D-Log M", "5": "rec709"}})
        self.assertEqual(args["cameras"], {3: "dlogm", 5: "rec709"})
        args = engine.validate_args({"cameras": [{"clip": 2, "camera": "log3g10"}]})
        self.assertEqual(args["cameras"], {2: "log3g10"})
        self.assertEqual(engine.validate_args({})["cameras"], {})
        self.assertEqual(engine.validate_args({"camera": "S-Log3 S-Gamut3"})["camera"], "slog3sg3")
        for bad in ({"cameras": {"0": "slog3"}}, {"cameras": {"x": "slog3"}}, {"cameras": {"2": "auto"}},
                    {"cameras": {"2": "s-log2"}}, {"cameras": "slog3"}, {"cameras": [{"clip": 1}]},
                    {"cameras": {"2": "slog3"}, "action": "looks"}):
            with self.assertRaises(CommandError, msg=bad):
                engine.validate_args(bad)
        title, lines = engine.describe(engine.validate_args({"cameras": {"3": "dlogm"}}))
        self.assertIn("Cameras given: clip 3 DJI D-Log M.", lines)
        self.assertTrue(any("never a guess" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
