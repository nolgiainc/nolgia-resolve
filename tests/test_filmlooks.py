# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""NOLGIA's shared film looks in the grade (NOL-2047 point 1).

The packed file's reader, the fetch on first use, the library's group and the Agent's word, and where a shared file
sits in the node tree for each case of the rule (NOL-2039, binding):

  * a log picture from a named camera, with a stock: that camera's stock file, alone and whole;
  * a Rec.709 picture, with a stock: the stock's Rec.709 file, at a strength;
  * a grade: laid after the camera's correction (the set's conversion for a log clip), at a strength;
  * never one in place of the other; correction first; every look starts at 100.

Every table here is made up (NORTHPAW), packed by the stand-in, served on 127.0.0.1. No real film look file is
fetched or written, and production is never called.
"""

import hashlib
import os
import shutil
import tempfile
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import filmlooks_standin as S
from test_grading import FakeItem, FakeOps, node

from nolgia_resolve.core.api import ApiClient
from nolgia_resolve.core.commands import CommandError
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import drx, engine, filmlooks, library, looks, userluts

CERTS = None
_CERT_DIR = None
NEEDS_TLS = "the stand-in's storage host needs openssl to make a test certificate"
# The camera inputs NOLGIA's list carries today (nolgia-api internal/filmlooks words, set 1): Rec.709 and 16 logs.
SET_CAMERAS = ("rec709", "slog3", "slog2", "clog3", "clog2", "logc4", "logc3", "log3g10", "vlog", "flog2", "flog",
               "nlog", "dlog", "bmdfilm5", "bmdfilm4", "applelog", "acescct")


def setUpModule():
    global CERTS, _CERT_DIR
    _CERT_DIR = tempfile.mkdtemp(prefix="northpaw-tls-")
    try:
        CERTS = S.make_certificates(_CERT_DIR)
    except Exception:
        CERTS = None


def tearDownModule():
    shutil.rmtree(_CERT_DIR, ignore_errors=True)
    filmlooks.forget()


def files_under(root):
    return sorted(os.path.relpath(os.path.join(base, f), root).replace("\\", "/")
                  for base, _dirs, names in os.walk(root) for f in names)


# ------------------------------------------------------------------ the packed file's reader

class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.set = S.StandInSet()
        self.entry = self.set.entry("NOLGIA Grade NORTHPAW Ember.cube")
        self.blob = self.set.blobs[self.entry["nlut_sha256"]]

    def test_a_made_up_table_round_trip(self):
        for name, points, values in (("NORTHPAW Identity", 17, S.identity(17)), ("NORTHPAW Tint", 17, S.tinted(17)),
                                     ("NORTHPAW Small", 2, S.tinted(2))):
            blob = S.pack(name, points, values)
            self.assertEqual(filmlooks.unpack(blob, name, points), values, name)
            text = filmlooks.cube_text(name, points, values)
            self.assertEqual(text, S.cube_text(name, points, values), name)
            self.assertEqual(hashlib.sha256(text).digest(), blob[8:40], name)

    def test_the_cube_written_is_the_table(self):
        text = filmlooks.open_file(self.entry, self.blob)
        self.assertEqual(hashlib.sha256(text).hexdigest(), self.entry["cube_sha256"])
        folder = tempfile.mkdtemp(prefix="northpaw-cube-")
        try:
            path = os.path.join(folder, self.entry["file"])
            with open(path, "wb") as handle:
                handle.write(text)
            size, data, lo, hi = userluts.read_cube(path)
            values = self.set.tables[self.entry["file"]]
            self.assertEqual(size, self.set.points)
            for got, i in zip(data, range(0, len(values), 3)):
                for k in range(3):
                    self.assertAlmostEqual(got[k], values[i + k] / 65535.0, delta=1e-6)
        finally:
            shutil.rmtree(folder)

    def assertRefused(self, entry, blob, words):
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            filmlooks.open_file(entry, blob)
        text = str(caught.exception)
        self.assertIn(entry["file"], text)
        for word in words:
            self.assertIn(word, text)
        return text

    def test_a_wrong_hash_is_refused(self):
        other = dict(self.entry, nlut_sha256="0" * 64)
        self.assertRefused(other, self.blob, ["SHA-256"])
        self.assertRefused(dict(self.entry, cube_sha256="1" * 64), self.blob, [".cube text"])

    def test_a_truncated_file_is_refused(self):
        short = self.blob[:-9]
        self.assertRefused(self.entry, short, ["size"])
        # The list made for the cut file (its size and hash), so only the unpacking can tell.
        cut = dict(self.entry, nlut_bytes=len(short), nlut_sha256=hashlib.sha256(short).hexdigest())
        self.assertRefused(cut, short, ["unpack"])

    def test_a_table_size_the_list_does_not_say_is_refused(self):
        blob = S.pack("NORTHPAW Nine", 9, S.identity(9))
        entry = dict(self.entry, file="NORTHPAW Nine.cube", points=self.set.points, nlut_bytes=len(blob),
                     nlut_sha256=hashlib.sha256(blob).hexdigest())
        self.assertRefused(entry, blob, ["9", "5"])

    def test_not_a_packed_file_is_refused(self):
        blob = b"LUT_3D_SIZE 2\n" + b"0 0 0\n" * 8
        entry = dict(self.entry, nlut_bytes=len(blob), nlut_sha256=hashlib.sha256(blob).hexdigest())
        self.assertRefused(entry, blob, ["packed"])


# ------------------------------------------------------------------ the camera in one place

class CameraTest(unittest.TestCase):
    def test_the_sixteen_cameras_against_the_plugin_s_inputs(self):
        covered = [c for c in SET_CAMERAS if c in filmlooks.CAMERAS.values()]
        self.assertEqual(sorted(set(SET_CAMERAS) - set(covered)), ["acescct", "bmdfilm4", "log3g10", "slog2"])
        self.assertEqual(len(covered), 13)  # Rec.709 and 12 of the 16 logs
        # Every camera the plugin's CST IN knows maps to the set's camera of the same input, but F-Log2 C (another
        # gamut than F-Log2's file is made for), and every plugin camera is one CST IN has.
        for plugin_camera, set_camera in filmlooks.CAMERAS.items():
            self.assertIn(plugin_camera, list(C.CAMERAS) + ["rec709"])
            self.assertEqual(plugin_camera, set_camera)
        self.assertEqual(sorted(set(C.CAMERAS) - set(filmlooks.CAMERAS)), ["flog2c"])
        # The input a LUT takes is never read from a file name here: the list's camera decides it.
        self.assertEqual(filmlooks.CAMERAS["slog3"], "slog3")


# ------------------------------------------------------------------ the fetch

@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class FetchTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(CERTS, NEEDS_TLS)
        self.set = S.StandInSet()
        self.stand = S.StandIn(self.set, CERTS).start()
        self.old_tls = filmlooks.tls_context
        filmlooks.tls_context = self.stand.client_context
        self.root = tempfile.mkdtemp(prefix="northpaw-luts-")
        self.lines = []
        self.fetcher = filmlooks.Fetcher(ApiClient(self.stand.api_url, S.TOKEN), self.root, log=self.lines.append)

    def tearDown(self):
        filmlooks.tls_context = self.old_tls
        self.stand.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def names(self, layout):
        return [e["file"] for e in layout.files]

    def test_the_files_each_pick_needs(self):
        fs = self.fetcher.read_list()
        self.assertEqual([l["name"] for l in fs.looks()], ["NORTHPAW Dawn 200D", "NORTHPAW Ember"])
        stock_log = fs.layout("slog3", "northpaw-dawn")
        self.assertEqual(self.names(stock_log), ["NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube"])
        self.assertTrue(stock_log.whole)
        stock_709 = fs.layout("rec709", "northpaw-dawn")
        self.assertEqual(self.names(stock_709), ["NOLGIA NORTHPAW Dawn 200D Rec.709.cube"])
        self.assertFalse(stock_709.whole)
        grade_log = fs.layout("vlog", "northpaw-ember")
        self.assertEqual(self.names(grade_log), ["NOLGIA Panasonic V-Log to Rec.709.cube", "NOLGIA Grade NORTHPAW Ember.cube"])
        self.assertFalse(grade_log.whole)
        self.assertEqual(self.names(fs.layout("rec709", "northpaw-ember")), ["NOLGIA Grade NORTHPAW Ember.cube"])
        for camera in ("flog2c", "bmdfilm4", None):
            with self.assertRaises(filmlooks.FilmLookError):
                fs.layout(camera, "northpaw-dawn")
        self.assertEqual(self.stand.storage_requests, [])  # reading the list fetches no file

    def test_fetched_once_and_checked(self):
        fs = self.fetcher.read_list()
        entry = self.set.entry("NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube")
        path, fetched = self.fetcher.ensure(fs, entry)
        self.assertEqual(fetched, entry["nlut_bytes"])
        self.assertEqual(path, os.path.join(self.root, "NOLGIA Grade", "NOLGIA film looks", "Set 7", entry["file"]))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), S.cube_text(entry["file"][:-5], 5, self.set.tables[entry["file"]]))
        self.assertEqual(len(self.stand.storage_requests), 1)
        self.assertEqual(self.fetcher.ensure(fs, entry), (path, 0))  # there with the right hash: not fetched again
        self.assertEqual(len(self.stand.storage_requests), 1)
        with open(path, "ab") as handle:  # changed on disk: fetched again, and right again
            handle.write(b"0.1 0.1 0.1\n")
        self.assertEqual(self.fetcher.ensure(fs, entry), (path, entry["nlut_bytes"]))
        self.assertEqual(len(self.stand.storage_requests), 2)
        self.assertEqual([f for f in files_under(self.root) if f.endswith(".part")], [])

    def test_no_token_on_the_download_and_the_link_never_shown(self):
        fs = self.fetcher.read_list()
        self.fetcher.ensure(fs, self.set.entry("NOLGIA Grade NORTHPAW Ember.cube"))
        self.assertTrue(self.stand.api_requests)
        self.assertTrue(all(auth == "Bearer " + S.TOKEN for _path, auth in self.stand.api_requests))
        self.assertEqual(len(self.stand.storage_requests), 1)
        for _path, headers in self.stand.storage_requests:
            self.assertNotIn("authorization", [k.lower() for k in headers])
            self.assertNotIn(S.TOKEN, " ".join(headers.values()))
        self.assertTrue(self.lines)
        self.assertNotIn("northpaw-secret", "\n".join(self.lines))

    def refused(self, entry, words):
        fs = self.fetcher.read_list()
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            self.fetcher.ensure(fs, entry)
        text = str(caught.exception)
        for word in words:
            self.assertIn(word, text)
        self.assertNotIn("northpaw-secret", text + "\n".join(self.lines))
        self.assertNotIn("/o/", text)
        self.assertEqual(files_under(self.root), [])  # nothing half-written is left
        return text

    def test_a_refused_route_says_so(self):
        entry = self.set.entry("NOLGIA Grade NORTHPAW Ember.cube")
        self.stand.not_stored.add(entry["nlut_sha256"])
        self.refused(entry, ["not in NOLGIA's storage yet"])
        self.stand.not_stored.clear()
        self.stand.link_status = 503
        self.refused(entry, ["503"])
        self.assertEqual(self.stand.storage_requests, [])

    def test_a_redirect_to_another_host_is_refused(self):
        entry = self.set.entry("NOLGIA Grade NORTHPAW Ember.cube")
        sha = entry["nlut_sha256"]
        self.stand.redirect[sha] = "https://localhost:%d/o/%s.nlut" % (self.stand.storage_port, sha)
        self.refused(entry, ["another address"])
        self.stand.redirect[sha] = "http://127.0.0.1:%d/o/%s.nlut" % (self.stand.plain_port, sha)
        self.refused(entry, ["another address"])
        self.assertEqual(len(self.stand.storage_requests), 2)  # the two first answers; neither redirect was followed

    def test_a_link_that_is_not_https_is_refused(self):
        self.stand.link_scheme = "http"
        self.refused(self.set.entry("NOLGIA Grade NORTHPAW Ember.cube"), ["HTTPS"])
        self.assertEqual(self.stand.storage_requests, [])

    def test_bytes_that_are_not_the_list_s_are_refused(self):
        entry = self.set.entry("NOLGIA Grade NORTHPAW Ember.cube")
        other = self.set.entry("NOLGIA Sony S-Log3 to Rec.709.cube")
        self.stand.serve_instead[entry["nlut_sha256"]] = self.set.blobs[other["nlut_sha256"]]
        self.refused(entry, [entry["file"]])
        self.stand.serve_instead[entry["nlut_sha256"]] = self.set.blobs[entry["nlut_sha256"]][:-20]
        self.refused(entry, ["size"])

    def test_signed_out_says_what_to_do(self):
        fetcher = filmlooks.Fetcher(ApiClient(self.stand.api_url, None), self.root)
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            fetcher.read_list()
        self.assertIn("Sign in", str(caught.exception))


# ------------------------------------------------------------------ the grade: the rule in the node tree

def cube_fn(root, name):
    return userluts.cube_function(os.path.join(root, "NOLGIA Grade", "NOLGIA film looks", "Set 7", name))


def read_rel(root, rel):
    with open(os.path.join(root, rel.replace("\\", os.sep)), encoding="utf-8") as handle:
        return handle.read()


CODES = ((0.2, 0.4, 0.6), (0.5, 0.5, 0.5), (0.35, 0.62, 0.25), (0.8, 0.3, 0.1))


@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class GradeTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(CERTS, NEEDS_TLS)
        self.set = S.StandInSet()
        self.stand = S.StandIn(self.set, CERTS).start()
        self.old_tls = filmlooks.tls_context
        filmlooks.tls_context = self.stand.client_context
        self.root = tempfile.mkdtemp(prefix="northpaw-grade-")
        self.items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0),
                      FakeItem("R_REC709.mov", 48, 96, (1.0, 1.0, 1.0), 0.0)]
        self.ops = self.make_ops(self.items)

    def make_ops(self, items):
        ops = FakeOps(self.root, items)
        ops.film_looks_api = lambda: ApiClient(self.stand.api_url, S.TOKEN)
        return ops

    def tearDown(self):
        filmlooks.tls_context = self.old_tls
        self.stand.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def grade(self, **args):
        args.setdefault("correct", False)
        return engine.Grader(self.ops).run(engine.validate_args(args))

    def look_rel(self, item):
        return node(item, "LOOK")["params"][drx.LUT_PATH]

    def assertUnchanged(self, items=None):
        for item in items or self.items:
            self.assertEqual(item.versions, ["Version 1"], item.name)
            self.assertEqual(item.nodes, [], item.name)

    def test_a_stock_from_log_is_that_camera_s_file_whole(self):
        out = self.grade(look="northpaw-dawn", clips=[1])
        item = self.items[0]
        self.assertEqual([n["label"] for n in item.nodes], list(engine.LABELS))
        self.assertTrue(node(item, "CST IN")["params"][drx.LUT_PATH].endswith("Sony S-Log3 - S-Gamut3.Cine.dctl"))
        self.assertEqual(node(item, "CST OUT")["params"][drx.LUT_PATH], "NOLGIA Grade\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")
        rel = self.look_rel(item)
        self.assertEqual(rel, "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Dawn 200D for Sony S-Log3.dctl")
        text = read_rel(self.root, rel)
        cube = os.path.join(self.root, "NOLGIA Grade", "NOLGIA film looks", "Set 7",
                            "NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube").replace("\\", "/")
        self.assertIn("DEFINE_LUT(lut, %s)" % cube, text)
        self.assertEqual(text.count("DEFINE_LUT("), 1)
        self.assertNotIn("DEFINE_UI_PARAMS(strength", text)  # strength is never offered on a stock from log
        self.assertEqual(text.count("{"), text.count("}"))
        self.assertEqual([f for f in files_under(self.root) if "Dawn 200D for Sony S-Log3" in f],
                         ["NOLGIA Grade/NOLGIA film looks/Set 7/NORTHPAW Dawn 200D for Sony S-Log3.dctl"])
        # The picture: an untouched clip through CST IN, LOOK and CST OUT is the camera's own stock file.
        lut = cube_fn(self.root, "NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube")
        twin = userluts.wrap_python(lut, "slog3", 1.0, whole=True)
        for code in CODES:
            got = C.dwg_to_display(twin(C.camera_to_dwg("slog3")(code)))
            for a, b in zip(got, lut(code)):
                self.assertAlmostEqual(a, b, delta=2e-5)
        film = out["film_look"]
        self.assertEqual((film["id"], film["name"], film["set"]), ("northpaw-dawn", "NORTHPAW Dawn 200D", 7))
        entry = self.set.entry("NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube")
        self.assertEqual(film["files"], [{"file": entry["file"], "bytes": entry["nlut_bytes"], "fetched": True}])
        self.assertEqual(film["downloaded_bytes"], entry["nlut_bytes"])
        self.assertEqual(out["clips"][0]["film_look"], {"files": [entry["file"]], "strength": "whole"})
        # A second pick fetches nothing.
        again = self.grade(look="NORTHPAW Dawn 200D", clips=[1])
        self.assertEqual(again["film_look"]["downloaded_bytes"], 0)
        self.assertEqual(len(self.stand.storage_requests), 1)

    def test_a_stock_on_rec709_takes_the_strength(self):
        self.grade(look="northpaw-dawn", clips=[2], strength=60)
        item = self.items[1]
        rel = self.look_rel(item)
        self.assertEqual(rel, "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Dawn 200D for Rec.709 60%.dctl")
        text = read_rel(self.root, rel)
        self.assertIn("DEFINE_UI_PARAMS(strength, Strength, DCTLUI_SLIDER_FLOAT, 0.60", text)
        self.assertEqual(text.count("DEFINE_LUT("), 1)
        steps = [f for f in files_under(self.root) if "Dawn 200D for Rec.709" in f]
        self.assertEqual(len(steps), 10)  # 10% to 100%, to pick from the node's LUT menu
        lut = cube_fn(self.root, "NOLGIA NORTHPAW Dawn 200D Rec.709.cube")
        twin = userluts.wrap_python(lut, "rec709", 0.6, mix="display")
        for code in CODES:
            got = C.dwg_to_display(twin(C.display_to_dwg(code)))
            for a, b, x in zip(got, lut(code), code):
                self.assertAlmostEqual(a, x + (b - x) * 0.6, delta=2e-5)

    def test_a_grade_is_laid_after_the_camera_s_conversion(self):
        out = self.grade(look="northpaw-ember", strength=0.5)
        log, rec = self.items
        self.assertEqual(self.look_rel(log), "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Ember for Sony S-Log3 50%.dctl")
        self.assertEqual(self.look_rel(rec), "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Ember for Rec.709 50%.dctl")
        text = read_rel(self.root, self.look_rel(log))
        first = text.index("DEFINE_LUT(first, ")
        second = text.index("DEFINE_LUT(lut, ")
        self.assertLess(first, second)
        self.assertIn("NOLGIA Sony S-Log3 to Rec.709.cube)", text[first:second])
        self.assertIn("NOLGIA Grade NORTHPAW Ember.cube)", text[second:])
        self.assertEqual(read_rel(self.root, self.look_rel(rec)).count("DEFINE_LUT("), 1)
        conv = cube_fn(self.root, "NOLGIA Sony S-Log3 to Rec.709.cube")
        ember = cube_fn(self.root, "NOLGIA Grade NORTHPAW Ember.cube")
        twin = userluts.wrap_python(ember, "slog3", 0.5, first=conv, mix="display")
        for code in CODES:
            got = C.dwg_to_display(twin(C.camera_to_dwg("slog3")(code)))
            base = conv(code)
            for a, b, x in zip(got, ember(base), base):
                self.assertAlmostEqual(a, x + (b - x) * 0.5, delta=2e-5)
        self.assertEqual(sorted(f["file"] for f in out["film_look"]["files"]),
                         ["NOLGIA Grade NORTHPAW Ember.cube", "NOLGIA Sony S-Log3 to Rec.709.cube"])
        self.assertEqual(out["clips"][0]["film_look"]["files"],
                         ["NOLGIA Sony S-Log3 to Rec.709.cube", "NOLGIA Grade NORTHPAW Ember.cube"])

    def test_strength_is_never_offered_on_a_stock_from_log(self):
        with self.assertRaises(CommandError) as caught:
            self.grade(look="northpaw-dawn", strength=60)
        text = str(caught.exception)
        self.assertIn("whole", text)
        self.assertIn("clip 1", text)
        self.assertUnchanged()
        self.assertEqual(self.stand.storage_requests, [])
        listing = engine.Grader(self.ops).run(engine.validate_args({"action": "looks"}))
        dawn = next(l for l in listing["film_looks"] if l["id"] == "northpaw-dawn")
        self.assertIn("whole", dawn["strength"])

    def test_a_camera_the_set_cannot_name_gets_no_stock_from_log(self):
        items = [FakeItem("F_FLOG2C.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)]
        self.ops = self.make_ops(items)
        for look in ("northpaw-dawn", "northpaw-ember"):
            with self.assertRaises(CommandError) as caught:
                self.grade(look=look)
            self.assertIn("Fujifilm F-Log2 C", str(caught.exception))
            self.assertIn("clip 1", str(caught.exception))
        self.assertUnchanged(items)

    def test_signed_out_says_what_to_do_and_changes_nothing(self):
        for api in (lambda: None, None):
            if api is None:
                del self.ops.film_looks_api
            else:
                self.ops.film_looks_api = api
            with self.assertRaises(CommandError) as caught:
                self.grade(look="northpaw-dawn")
            self.assertIn("Sign in", str(caught.exception))
            self.assertUnchanged()

    def test_a_refused_route_changes_nothing_and_never_falls_back(self):
        self.stand.not_stored.add(self.set.entry("NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube")["nlut_sha256"])
        with self.assertRaises(CommandError) as caught:
            self.grade(look="northpaw-dawn")
        self.assertIn("NOLGIA NORTHPAW Dawn 200D Sony S-Log3.cube", str(caught.exception))
        self.assertUnchanged()

    def test_a_colour_managed_project_is_refused(self):
        self.ops.science = "davinciYRGBColorManagedv2"
        with self.assertRaises(CommandError) as caught:
            self.grade(look="northpaw-ember")
        self.assertIn("colour managed", str(caught.exception))
        self.assertUnchanged()

    def test_an_unknown_look_is_refused_before_anything_changes(self):
        args = engine.validate_args({"look": "Kodak 2383", "correct": False})
        with self.assertRaises(CommandError) as caught:
            engine.Grader(self.ops).run(args)
        self.assertIn("There is no look called 'Kodak 2383'", str(caught.exception))
        self.assertUnchanged()

    def test_change_look_takes_each_clip_s_camera_from_its_cst_in(self):
        self.grade(look="neutral-film")
        out = engine.Grader(self.ops).run(engine.validate_args({"action": "look", "look": "northpaw-dawn"}))
        self.assertEqual(len(out["changed"]), 2)
        self.assertTrue(self.look_rel(self.items[0]).endswith("NORTHPAW Dawn 200D for Sony S-Log3.dctl"))
        self.assertTrue(self.look_rel(self.items[1]).endswith("NORTHPAW Dawn 200D for Rec.709 100%.dctl"))

    def test_describe_says_the_look_is_fetched_on_first_use(self):
        text = " ".join(engine.describe(engine.validate_args({"look": "northpaw-dawn"}))[1])
        self.assertIn("NOLGIA film looks", text)
        self.assertIn("first use", text)


# ------------------------------------------------------------------ the library: the group, the names, the word

class Panel(object):
    def __init__(self, api=None):
        import fake_ui
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.log = lambda message: None
        if api is not None:
            ops = type("Ops", (), {})()
            ops.film_looks_api = api
            self.controller = type("Controller", (), {"ops": ops})()

    def _guard(self, fn):
        return fn

    def _click(self, element_id, fn):
        return fn


class LibraryTest(unittest.TestCase):
    def test_signed_out_the_group_is_there_and_says_what_to_do(self):
        from nolgia_resolve.gradewin import GradeWindow, NO_LOOK
        window = GradeWindow(Panel())
        window.show()
        tree = window.items["Looks"]
        self.assertEqual(tree.rows[0].Text[1], NO_LOOK)
        self.assertEqual(tree.rows[1].Text[0], filmlooks.GROUP)
        self.assertIn("Sign in", tree.rows[1].Text[2])
        self.assertEqual(tree.rows[2].Text[1], looks.LOOKS[0].name)  # NOLGIA's own library below the group
        tree.__dict__["current"] = 1
        with self.assertRaises(CommandError) as caught:
            window.args("apply")
        self.assertIn("Sign in", str(caught.exception))

    def test_signed_out_the_agent_reads_why(self):
        ops = FakeOps(tempfile.mkdtemp(prefix="northpaw-"), [])
        try:
            listing = engine.Grader(ops).run(engine.validate_args({"action": "looks"}))
        finally:
            shutil.rmtree(ops.root, ignore_errors=True)
        self.assertEqual(listing["film_looks"], [])
        self.assertIn("Sign in", listing["film_looks_note"])


@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class SignedInLibraryTest(unittest.TestCase):
    def start(self, film_set):
        self.assertIsNotNone(CERTS, NEEDS_TLS)
        self.set = film_set
        self.stand = S.StandIn(film_set, CERTS).start()
        self.addCleanup(self.stand.stop)
        old = filmlooks.tls_context
        filmlooks.tls_context = self.stand.client_context
        self.addCleanup(setattr, filmlooks, "tls_context", old)
        self.addCleanup(filmlooks.forget)
        return lambda: ApiClient(self.stand.api_url, S.TOKEN)

    def test_the_group_above_nolgia_s_own_with_the_list_s_names(self):
        from nolgia_resolve.gradewin import GradeWindow
        api = self.start(S.StandInSet())
        window = GradeWindow(Panel(api))
        window.show()
        tree = window.items["Looks"]
        group = [row for row in tree.rows if row.Text[0] == filmlooks.GROUP]
        self.assertEqual([row.Text[1] for row in group], ["NORTHPAW Dawn 200D", "NORTHPAW Ember"])
        self.assertEqual(tree.rows[1].Text[1], "NORTHPAW Dawn 200D")  # first, above NOLGIA's own looks
        self.assertEqual(tree.rows[3].Text[1], looks.LOOKS[0].name)
        self.assertIn("Made-up daylight stock", group[0].Text[2])
        self.assertIn("MB", group[0].Text[2])
        tree.__dict__["current"] = 2
        window.items["Strength"].Value = 40
        args = engine.validate_args(window.args("apply"))
        self.assertEqual((args["film_look"], args["look"], args["strength"]), ("northpaw-ember", None, 0.4))

    def test_the_agent_names_a_look_by_the_list_s_word(self):
        api = self.start(S.StandInSet())
        ops = FakeOps(tempfile.mkdtemp(prefix="northpaw-"), [])
        self.addCleanup(shutil.rmtree, ops.root, True)
        ops.film_looks_api = api
        listing = engine.Grader(ops).run(engine.validate_args({"action": "looks"}))
        self.assertEqual([(l["id"], l["name"], l["kind"]) for l in listing["film_looks"]],
                         [("northpaw-dawn", "NORTHPAW Dawn 200D", "stock"), ("northpaw-ember", "NORTHPAW Ember", "grade")])
        self.assertEqual(listing["film_looks_group"], filmlooks.GROUP)
        self.assertIn("Sony S-Log2", listing["film_look_cameras"]["not_covered"])
        self.assertIn("Sony S-Log3", listing["film_look_cameras"]["covered"])
        for word in ("northpaw-ember", "NORTHPAW Ember", "northpaw ember".upper()):
            self.assertEqual(engine.validate_args({"look": word})["film_look"], "northpaw-ember", word)

    def test_one_name_is_one_picture(self):
        # A made-up set whose stock carries a name NOLGIA's own library has: a new pick gets the shared file, a
        # saved grade keeps the file it points at.
        own = looks.BY_SLUG["golden-hour"]
        named = [dict(l, name=own.name) if l["id"] == "northpaw-dawn" else l for l in S.LOOKS]
        api = self.start(S.StandInSet(looks=named))
        root = tempfile.mkdtemp(prefix="northpaw-")
        self.addCleanup(shutil.rmtree, root, True)
        saved = library.install_look(root, own, 1.0, "dwg", 5)
        with open(os.path.join(root, saved.replace("/", os.sep)), "rb") as handle:
            before = handle.read()
        from nolgia_resolve.gradewin import GradeWindow
        window = GradeWindow(Panel(api))
        window.show()
        rows = [(row.Text[0], row.Text[1]) for row in window.items["Looks"].rows]
        self.assertIn((filmlooks.GROUP, own.name), rows)
        self.assertNotIn((own.family, own.name), rows)
        self.assertEqual(engine.validate_args({"look": own.name})["film_look"], "northpaw-dawn")
        self.assertEqual(engine.validate_args({"look": "golden-hour"})["look"], "golden-hour")  # the slug: a saved pick
        with open(os.path.join(root, saved.replace("/", os.sep)), "rb") as handle:
            self.assertEqual(handle.read(), before)


if __name__ == "__main__":
    unittest.main()
