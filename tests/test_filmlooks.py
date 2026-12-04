# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""NOLGIA's shared film looks in the grade (NOL-2047 point 1; round two: NOL-2139 point 3).

The packed file's reader, the fetch on first use, the library's group and the Agent's word, and where a shared file
sits in the node tree for each case of the rule (NOL-2039, binding):

  * a log picture from a named camera, with a stock: that camera's stock file, alone and whole;
  * a Rec.709 picture, with a stock: the stock's Rec.709 file, at a strength;
  * a grade: laid after the camera's correction (the set's conversion for a log clip), at a strength;
  * never one in place of the other; correction first; every look starts at 100.

Round two: a strength is offered and laid exactly where the list's plan says so (has_strength), tested with the list
before 2026-12-04 and the list now; NOLGIA's own look of the same stock gives way to the shared one for a new pick only
where the shared one takes a strength on the grade's camera; the window and the grade say what they wait for before
each network call, and every wait has an end.

Every table here is made up (NORTHPAW), packed by the stand-in, served on 127.0.0.1. No real film look file is
fetched or written, and production is never called.
"""

import hashlib
import os
import queue
import shutil
import tempfile
import threading
import time
import unittest

import support  # noqa: F401  (puts the plugin on sys.path)
import filmlooks_standin as S
from test_grading import FakeItem, FakeOps, node

from nolgia_resolve import ops as ops_module
from nolgia_resolve.core.api import ApiClient
from nolgia_resolve.core.commands import ActivityLog, CommandError
from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import dctl, drx, engine, filmlooks, library, looks, userluts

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

    def test_each_file_has_its_own_points_a_side(self):
        # The list from set 2 on (NOL-2160): tables of two sizes, and no list-wide "points".
        stand = S.StandInSet(points=5, stock_points=3, list_points=False)
        listing = stand.listing()
        self.assertNotIn("points", listing)
        film_set = filmlooks.FilmSet(listing)
        sizes = set()
        for entry in film_set.files:
            want = 3 if entry["kind"] == "stock" else 5
            self.assertEqual(entry["points"], want, entry["file"])
            text = filmlooks.open_file(entry, stand.blobs[entry["nlut_sha256"]])
            self.assertEqual(hashlib.sha256(text).hexdigest(), entry["cube_sha256"], entry["file"])
            self.assertIn(("LUT_3D_SIZE %d\n" % want).encode("ascii"), text, entry["file"])
            sizes.add(entry["points"])
        self.assertEqual(sizes, {3, 5})

    def test_a_list_with_one_points_for_all_still_reads(self):
        # Set 1's list: a list-wide "points" beside each file's own. The files' own are the ones read.
        listing = S.StandInSet().listing()
        self.assertEqual(listing["points"], 5)
        film_set = filmlooks.FilmSet(listing)
        self.assertEqual(set(entry["points"] for entry in film_set.files), {5})

    def test_a_file_that_does_not_say_its_points_is_refused(self):
        listing = S.StandInSet(list_points=False).listing()
        listing["files"] = [dict(entry) for entry in listing["files"]]
        del listing["files"][0]["points"]
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            filmlooks.FilmSet(listing)
        self.assertIn("could not be read", str(caught.exception))
        listing["files"][0]["points"] = 1
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            filmlooks.FilmSet(listing)
        self.assertIn("points a side", str(caught.exception))

    def test_a_file_name_windows_cannot_hold_is_refused(self):
        # The list is NOLGIA's own, read over HTTPS; a name is still never taken on trust into a LUT folder.
        for name in ("NUL.cube", "con.cube", "COM1.v2.cube", "Lpt9 .cube", "aux.NORTHPAW.cube", "NORTHPAW Ember .cube",
                     "N" + "o" * 120 + ".cube", "..NORTHPAW.cube", "NORTHPAW/Ember.cube", "NORTHPAW\\Ember.cube"):
            listing = S.StandInSet().listing()
            listing["files"] = [dict(entry) for entry in listing["files"]]
            listing["files"][0]["file"] = name
            with self.assertRaises(filmlooks.FilmLookError, msg=name) as caught:
                filmlooks.FilmSet(listing)
            self.assertIn("could not be read", str(caught.exception), name)
        # Names of the real kind stand: a dot inside ("Rec.709"), a device's letters inside a longer word.
        for name in ("NOLGIA Sony S-Log3 to Rec.709.cube", "NOLGIA Grade NORTHPAW Console.cube", "NORTHPAW Com10.cube"):
            listing = S.StandInSet().listing()
            listing["files"] = [dict(entry) for entry in listing["files"]]
            listing["files"][0]["file"] = name
            self.assertEqual(filmlooks.FilmSet(listing).files[0]["file"], name)

    def test_not_a_packed_file_is_refused(self):
        blob = b"LUT_3D_SIZE 2\n" + b"0 0 0\n" * 8
        entry = dict(self.entry, nlut_bytes=len(blob), nlut_sha256=hashlib.sha256(blob).hexdigest())
        self.assertRefused(entry, blob, ["packed"])


# ------------------------------------------------------------------ the text Resolve takes

class ResolveTakesTheDctlTest(unittest.TestCase):
    """DaVinci Resolve 21.1.1 refuses a film look's DCTL whose transform ends in a bare `return o;`: the picture stays
    as it was, the log says "Error Processing DaVinci CTL" and SetLUT still answers True, so nothing in the plugin can
    see it (found in a run in Resolve, 2026-12-04, NOL-2047). The same text returned through make_float3 is taken.
    Every way a shared film look is laid is pinned here."""

    CASES = (
        ("a stock on Rec.709 at a strength", dict(space="rec709", strength=0.6, mix="display")),
        ("a stock on Rec.709 whole", dict(space="rec709", strength=1.0, whole=True)),
        ("a stock from a camera's log, whole", dict(space="slog3", strength=1.0, whole=True)),
        ("a grade on Rec.709 at a strength", dict(space="rec709", strength=0.5, mix="display")),
        ("a grade after a camera's conversion", dict(space="slog3", strength=0.5, mix="display",
                                                      first="C:/NORTHPAW LUT/NOLGIA Sony S-Log3 to Rec.709.cube")),
    )

    def test_a_film_look_s_transform_returns_through_make_float3(self):
        for what, how in self.CASES:
            how = dict(how)
            text = dctl.lut_at_strength("C:/NORTHPAW LUT/NOLGIA NORTHPAW Dawn 200D.cube", how.pop("space"),
                                        how.pop("strength"), "NORTHPAW Dawn 200D", **how)
            returns = [line.strip() for line in text.splitlines() if line.strip().startswith("return ")]
            self.assertEqual(returns[-1], "return make_float3(o.x, o.y, o.z);", what)
            self.assertNotIn("return o;", text, what)
            self.assertTrue(text.rstrip().endswith("}"), what)
            self.assertEqual(text.count("{"), text.count("}"), what)

    def test_a_person_s_own_lut_keeps_its_own_return(self):
        text = dctl.lut_at_strength("C:/NORTHPAW LUT/own.cube", "rec709", 0.6, "own")
        self.assertIn("return make_float3(r + (o.x - r) * strength, g + (o.y - g) * strength, "
                      "b + (o.z - b) * strength);", text)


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
    """The NOLGIA window as the Grade window sees it. With events, the controller's queue that the window's timer
    drains on Resolve's main thread (runtime.Controller.events)."""

    def __init__(self, api=None, events=None, ops=None):
        import fake_ui
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.log = lambda message: None
        if api is not None or ops is not None:
            if ops is None:
                ops = type("Ops", (), {})()
            ops.film_looks_api = api or (lambda: None)
            self.controller = type("Controller", (), {"ops": ops, "activity": ActivityLog()})()
            if events is not None:
                self.controller.events = events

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

    def test_an_own_look_of_the_same_name_stays_where_the_shared_one_takes_no_strength(self):
        # Round one left NOLGIA's own look out wherever a shared look had its name. Now it gives way only where the
        # shared one takes a strength on the grade's camera (NOL-2139 point 5): here a made-up stock with an own
        # look's name, on the list now (a stock takes a strength on Rec.709 only).
        own = looks.BY_SLUG["golden-hour"]
        named = [dict(l, name=own.name, files_as=l["name"]) if l["id"] == "northpaw-dawn" else l for l in S.LOOKS]
        api = self.start(S.StandInSet(looks=named))
        from nolgia_resolve.gradewin import GradeWindow
        window = GradeWindow(Panel(api))
        window.show()
        self.assertIn((filmlooks.GROUP, own.name), shown_rows(window))
        self.assertIn((own.family, own.name), shown_rows(window))  # the Camera menu says Auto: no camera to judge by
        pick_camera(window, "rec709")
        self.assertNotIn((own.family, own.name), shown_rows(window))
        pick_camera(window, "slog3")
        self.assertIn((own.family, own.name), shown_rows(window))
        self.assertEqual(engine.validate_args({"look": "golden-hour"})["look"], "golden-hour")  # the slug: always its own


# ------------------------------------------------------------------ round two

def shown_rows(window):
    """The Grade window's rows a person sees: (family, name), the ones left out (Hidden) not counted."""
    return [(row.Text[0], row.Text[1]) for row in window.items["Looks"].rows if not getattr(row, "Hidden", False)]


def pick_camera(window, key):
    from nolgia_resolve import gradewin
    window.items["Camera"].CurrentIndex = [k for k, _label in gradewin.CAMERAS].index(key)
    window.win.fire("Camera", "CurrentIndexChanged")


def pick_row(window, family, name):
    tree = window.items["Looks"]
    tree.__dict__["current"] = next(i for i, row in enumerate(tree.rows) if (row.Text[0], row.Text[1]) == (family, name))


class Stand(object):
    """One test's stand-in: NOLGIA's API and storage for a made-up set, its certificate trusted, a LUT folder of its
    own, and a timeline of two clips: 1 in Sony S-Log3, 2 in Rec.709."""

    def __init__(self, case, film_set):
        case.assertIsNotNone(CERTS, NEEDS_TLS)
        self.case, self.set = case, film_set
        self.stand = S.StandIn(film_set, CERTS).start()
        case.addCleanup(self.stand.stop)
        old = filmlooks.tls_context
        filmlooks.tls_context = self.stand.client_context
        case.addCleanup(setattr, filmlooks, "tls_context", old)
        case.addCleanup(filmlooks.forget)
        self.root = tempfile.mkdtemp(prefix="northpaw-grade-")
        case.addCleanup(shutil.rmtree, self.root, True)
        self.items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0),
                      FakeItem("R_REC709.mov", 48, 96, (1.0, 1.0, 1.0), 0.0)]
        self.ops = FakeOps(self.root, self.items)
        self.ops.film_looks_api = self.api
        self.said = []

    def api(self):
        return ApiClient(self.stand.api_url, S.TOKEN)

    def say(self, line):
        self.said.append(line)
        self.stand.calls.append(("say", line))

    def grade(self, **args):
        args.setdefault("correct", False)
        return engine.Grader(self.ops, say=self.say).run(engine.validate_args(args))

    def look_rel(self, clip):
        return node(self.items[clip - 1], "LOOK")["params"][drx.LUT_PATH]

    def text(self, rel):
        return read_rel(self.root, rel)

    def refused(self, words, **args):
        before = [(list(i.versions), [dict(n, params=dict(n["params"])) for n in i.nodes]) for i in self.items]
        with self.case.assertRaises(CommandError) as caught:
            self.grade(**args)
        text = str(caught.exception)
        for word in words:
            self.case.assertIn(word, text)
        self.case.assertIn("Nothing was changed", text)
        self.case.assertEqual([(list(i.versions), i.nodes) for i in self.items], before)  # no clip changed
        return text


def both_lists(case, looks_=None):
    """(which list, its Stand) for the list before 2026-12-04 and the list now, each as a subTest."""
    for which in (S.LIST_BEFORE, S.LIST_NOW):
        with case.subTest(which):
            yield which, Stand(case, S.StandInSet(looks=looks_, which=which))


OWN_250D = looks.BY_SLUG["kodak-vision3-250d-5207"]
OWN_500T = looks.BY_SLUG["kodak-vision3-500t-5219"]


def shared_name(own):
    """The shared set's name for the stock an own look is: its name without "(NOLGIA)" and the stock's code."""
    return " ".join(own.name.replace("(NOLGIA)", "").split()[:-1])


def vision3_looks():
    """A made-up set whose two stocks carry the shared set's two Vision3 names (their tables and files are NORTHPAW)."""
    return [S.LOOKS[0],
            dict(S.LOOKS[1], id="kodak-vision3-250d", name=shared_name(OWN_250D), files_as="NORTHPAW Dawn 200D"),
            dict(S.DUSK, id="kodak-vision3-500t", name=shared_name(OWN_500T), files_as="NORTHPAW Dusk 500T"),
            S.LOOKS[2]]


@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class StrengthFromTheListTest(unittest.TestCase):
    """Point 1: a strength exactly where the list's plan has has_strength, refused elsewhere with a plain sentence;
    the same plugin with the list before 2026-12-04 and the list now."""

    def test_the_four_cases_read_the_plan(self):
        for which, h in both_lists(self):
            fs = filmlooks.Fetcher(h.api(), h.root).read_list()
            now = which == S.LIST_NOW
            self.assertTrue(fs.layout("slog3", "northpaw-dawn").whole)               # a stock from log: whole in both
            self.assertEqual(fs.layout("rec709", "northpaw-dawn").whole, not now)    # a stock on Rec.709: as listed
            self.assertFalse(fs.layout("slog3", "northpaw-ember").whole)             # a grade: a strength in both
            self.assertFalse(fs.layout("rec709", "northpaw-ember").whole)
            self.assertEqual(fs.strength_on(fs.look("northpaw-dawn")), ["rec709"] if now else [])
            self.assertEqual(fs.strength_on(fs.look("northpaw-ember")), ["rec709", "slog3", "vlog"])

    def test_a_stock_on_rec709_takes_a_strength_only_where_the_list_gives_one(self):
        lut_name = "NOLGIA NORTHPAW Dawn 200D Rec.709.cube"
        for which, h in both_lists(self):
            if which == S.LIST_BEFORE:
                text = h.refused(["NORTHPAW Dawn 200D", "laid whole", "clip 2 in Rec.709", "no strength"],
                                 look="northpaw-dawn", clips=[2], strength=60)
                self.assertNotIn("log", text)  # the list says so, not a rule about log
                self.assertEqual(h.stand.storage_requests, [])
                out = h.grade(look="northpaw-dawn", clips=[2])
                rel = h.look_rel(2)
                self.assertEqual(rel, "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Dawn 200D for Rec.709.dctl")
                self.assertNotIn("DEFINE_UI_PARAMS(strength", h.text(rel))
                self.assertEqual(out["clips"][0]["film_look"]["strength"], "whole")
                lut = cube_fn(h.root, lut_name)
                twin = userluts.wrap_python(lut, "rec709", 1.0, whole=True)
                for code in CODES:  # the file's own picture, whole
                    for a, b in zip(C.dwg_to_display(twin(C.display_to_dwg(code))), lut(code)):
                        self.assertAlmostEqual(a, b, delta=2e-5)
            else:
                out = h.grade(look="northpaw-dawn", clips=[2], strength=60)
                rel = h.look_rel(2)
                self.assertEqual(rel, "NOLGIA Grade\\NOLGIA film looks\\Set 7\\NORTHPAW Dawn 200D for Rec.709 60%.dctl")
                self.assertIn("DEFINE_UI_PARAMS(strength, Strength, DCTLUI_SLIDER_FLOAT, 0.60", h.text(rel))
                self.assertEqual(out["clips"][0]["film_look"]["strength"], 0.6)

    def test_a_stock_from_log_is_whole_and_a_grade_takes_a_strength_with_either_list(self):
        for which, h in both_lists(self):
            h.refused(["NORTHPAW Dawn 200D", "laid whole", "clip 1 in Sony S-Log3"], look="northpaw-dawn", clips=[1],
                      strength=60)
            h.grade(look="northpaw-dawn", clips=[1])
            self.assertTrue(h.look_rel(1).endswith("NORTHPAW Dawn 200D for Sony S-Log3.dctl"))
            self.assertNotIn("DEFINE_UI_PARAMS(strength", h.text(h.look_rel(1)))
            out = h.grade(look="northpaw-ember", strength=50)
            for clip, camera in ((1, "Sony S-Log3"), (2, "Rec.709")):
                rel = h.look_rel(clip)
                self.assertTrue(rel.endswith("NORTHPAW Ember for %s 50%%.dctl" % camera), rel)
                self.assertIn("DEFINE_UI_PARAMS(strength, Strength, DCTLUI_SLIDER_FLOAT, 0.50", h.text(rel))
            self.assertEqual([c["film_look"]["strength"] for c in out["clips"]], [0.5, 0.5])

    def test_the_words_say_where_it_takes_a_strength(self):
        for which, h in both_lists(self):
            now = which == S.LIST_NOW
            listing = engine.Grader(h.ops).run(engine.validate_args({"action": "looks"}))
            dawn, ember = listing["film_looks"]
            self.assertEqual(dawn["strength_on"], ["rec709"] if now else [])
            self.assertEqual(ember["strength_on"], ["rec709", "slog3", "vlog"])
            self.assertIn("10 to 100% on a Rec.709 clip" if now else "whole on every clip", dawn["strength"])
            self.assertIn("10 to 100%", ember["strength"])
            fs = filmlooks.last()
            self.assertIn("On a Rec.709 clip: its Rec.709 file, %s." % ("at the strength set" if now else "whole"),
                          fs.row_text(fs.look("northpaw-dawn")))
            self.assertIn("at the strength set", fs.row_text(fs.look("northpaw-ember")))

    def test_a_plan_the_plugin_cannot_lay_is_refused_by_name(self):
        data = S.StandInSet().listing()
        conversion = data["plans"][0]["files"]  # rec709, none: no file
        for plan in data["plans"]:
            if (plan["camera"], plan["look"]) == ("slog3", "northpaw-ember"):
                plan["strength_file"] = plan["files"][0]  # the conversion: this plugin mixes the last file only
            if (plan["camera"], plan["look"]) == ("vlog", "northpaw-dawn"):
                plan["has_strength"], plan["strength_file"] = True, plan["files"][0]  # a stock from log, weaker
        self.assertEqual(conversion, [])
        fs = filmlooks.FilmSet(data)
        for camera, look in (("slog3", "northpaw-ember"), ("vlog", "northpaw-dawn")):
            with self.assertRaises(filmlooks.FilmLookError) as caught:
                fs.layout(camera, look)
            self.assertIn("update NOLGIA for DaVinci Resolve", str(caught.exception))
        self.assertFalse(fs.takes_strength("vlog", "northpaw-dawn"))
        self.assertTrue(fs.layout("slog3", "northpaw-dawn").whole)


@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class OneNameOnePictureTest(unittest.TestCase):
    """Point 2: NOLGIA's own Vision3 250D and 500T and the shared set's two Vision3 stocks."""

    def test_an_own_look_gives_way_only_where_the_shared_one_takes_a_strength(self):
        for which in (S.LIST_BEFORE, S.LIST_NOW):
            fs = filmlooks.FilmSet(S.StandInSet(looks=vision3_looks(), which=which).listing())
            for camera in ("auto", None, "slog3", "vlog", "flog2c", "rec709"):
                left_out = {OWN_250D.slug, OWN_500T.slug} if (which == S.LIST_NOW and camera == "rec709") else set()
                self.assertEqual(filmlooks.hidden_own(fs, looks.LOOKS, camera), left_out, (which, camera))
        self.assertIs(filmlooks.own_of(shared_name(OWN_250D), looks.LOOKS), OWN_250D)
        self.assertIs(filmlooks.own_of("Vision3 250D", looks.LOOKS), OWN_250D)
        self.assertIs(filmlooks.own_of("kodak-vision3-500t", looks.LOOKS), OWN_500T)
        for word in ("Classic", "Print", "250D", "Warm", "Night Blue", "Kodak 2383"):
            self.assertIsNone(filmlooks.own_of(word, looks.LOOKS), word)

    def test_the_library_s_rows_signed_in(self):
        from nolgia_resolve.gradewin import GradeWindow
        for which, h in both_lists(self, vision3_looks()):
            window = GradeWindow(Panel(h.api))
            window.show()
            group = [name for family, name in shown_rows(window) if family == filmlooks.GROUP]
            self.assertEqual(group, [shared_name(OWN_250D), shared_name(OWN_500T), "NORTHPAW Ember"])
            for camera in ("auto", "slog3", "vlog", "rec709", "flog2c", "auto"):
                pick_camera(window, camera)
                rows = shown_rows(window)
                gone = which == S.LIST_NOW and camera == "rec709"
                for own in (OWN_250D, OWN_500T):
                    self.assertEqual((own.family, own.name) in rows, not gone, (which, camera, own.name))
                self.assertEqual(len([r for r in rows if r[0] == filmlooks.GROUP]), 3)

    def test_the_library_s_rows_signed_out(self):
        from nolgia_resolve.gradewin import FILM_SIGN_IN, GradeWindow
        window = GradeWindow(Panel())
        window.show()
        for camera in ("auto", "rec709", "slog3"):
            pick_camera(window, camera)
            rows = shown_rows(window)
            self.assertEqual([name for family, name in rows if family == filmlooks.GROUP], [FILM_SIGN_IN])
            for own in (OWN_250D, OWN_500T):
                self.assertIn((own.family, own.name), rows)

    def test_a_saved_grade_with_an_own_vision3_keeps_its_picture_and_still_applies(self):
        for which, h in both_lists(self, vision3_looks()):
            h.grade(look=OWN_250D.slug, clips=[2], strength=60)  # a grade made before: NOLGIA's own, on Rec.709
            saved = h.look_rel(2)
            self.assertEqual(saved, "NOLGIA Grade\\Looks\\Negative\\Kodak Vision3 250D 5207 NOLGIA 60%.dctl")
            with open(os.path.join(h.root, saved.replace("\\", os.sep)), "rb") as handle:
                before = handle.read()
            # A new pick of the shared stock on the other clip, and the window open on Rec.709.
            h.grade(look="kodak-vision3-250d", clips=[1])
            from nolgia_resolve.gradewin import GradeWindow
            window = GradeWindow(Panel(h.api))
            window.show()
            pick_camera(window, "rec709")
            self.assertEqual(h.look_rel(2), saved)
            with open(os.path.join(h.root, saved.replace("\\", os.sep)), "rb") as handle:
                self.assertEqual(handle.read(), before)
            # Which one each clip holds, as `inspect` says it.
            seen = engine.Grader(h.ops).run(engine.validate_args({"action": "inspect"}))
            self.assertEqual(seen["clips"][1]["look"], {"library": "NOLGIA's own looks", "slug": OWN_250D.slug,
                                                        "name": OWN_250D.name, "strength": 60})
            self.assertEqual(seen["clips"][0]["look"], {"library": filmlooks.GROUP, "name": shared_name(OWN_250D),
                                                        "camera": "Sony S-Log3", "strength": "whole"})
            # Asked for by its own name or slug it still applies, signed in with either list and signed out.
            for api in (h.api, lambda: None):
                h.ops.film_looks_api = api
                for word in (OWN_250D.name, OWN_250D.slug):
                    out = h.grade(look=word, clips=[2], strength=60, action="look")
                    self.assertEqual((out["look"], h.look_rel(2)), (OWN_250D.slug, saved))
                    self.assertNotIn("film_look", out)
            h.ops.film_looks_api = h.api

    def test_the_agent_s_word_for_a_vision3(self):
        for which, h in both_lists(self, vision3_looks()):
            now = which == S.LIST_NOW
            # A Rec.709 clip at 60%: the shared one where the list gives it a strength there, else NOLGIA's own.
            out = h.grade(look="Vision3 250D", clips=[2], strength=60)
            if now:
                self.assertEqual(out["film_look"]["name"], shared_name(OWN_250D))
                self.assertNotIn("look_note", out)
                self.assertTrue(h.look_rel(2).endswith("Kodak Vision3 250D for Rec.709 60%.dctl"))
            else:
                self.assertEqual(out["look"], OWN_250D.slug)
                self.assertNotIn("film_look", out)
                for word in (shared_name(OWN_250D), "no strength", "clip 2 in Rec.709", OWN_250D.name, "60%"):
                    self.assertIn(word, out["look_note"])
                self.assertTrue(h.look_rel(2).endswith("Kodak Vision3 250D 5207 NOLGIA 60%.dctl"))
            # A log clip at 60%: the shared one takes none there with either list, so NOLGIA's own, and it says so.
            out = h.grade(look="Vision3 250D", clips=[1], strength=60)
            self.assertEqual(out["look"], OWN_250D.slug)
            for word in ("no strength", "clip 1 in Sony S-Log3", OWN_250D.name):
                self.assertIn(word, out["look_note"])
            # At 100%: the shared one on both clips.
            out = h.grade(look="vision3 500t")
            self.assertEqual(out["film_look"]["name"], shared_name(OWN_500T))
            self.assertEqual([c["film_look"]["strength"] for c in out["clips"]], ["whole", 1.0 if now else "whole"])
            # Signed out: NOLGIA's own, and it says why.
            h.ops.film_looks_api = lambda: None
            out = h.grade(look="Vision3 250D", clips=[2])
            self.assertEqual(out["look"], OWN_250D.slug)
            self.assertIn("sign in", out["look_note"])
            h.ops.film_looks_api = h.api
            # The Grade window's pick of the shared one is that one only: refused where it takes no strength.
            text = h.refused(["laid whole", "clip 1 in Sony S-Log3"], film_look="kodak-vision3-250d", clips=[1],
                             strength=60)
            self.assertIn(OWN_250D.name, text)  # the refusal names the own one that does take a strength there

    def test_the_agent_s_list_of_looks(self):
        for which, h in both_lists(self, vision3_looks()):
            for camera in ("auto", "slog3", "rec709"):
                listing = engine.Grader(h.ops).run(engine.validate_args({"action": "looks", "camera": camera}))
                slugs = [l["slug"] for l in listing["looks"]]
                gone = which == S.LIST_NOW and camera == "rec709"
                for own in (OWN_250D, OWN_500T):
                    self.assertEqual(own.slug in slugs, not gone, (which, camera))
                pairs = dict((p["own"], p) for p in listing["film_looks_same_stock"])
                self.assertEqual(pairs[OWN_250D.slug]["film_look"], "kodak-vision3-250d")
                self.assertEqual(pairs[OWN_250D.slug]["strength_on"], ["rec709"] if which == S.LIST_NOW else [])
                self.assertIn("film_looks_same_stock_note", listing)


@unittest.skipUnless(S.shutil.which("openssl"), NEEDS_TLS)
class SameStockTest(unittest.TestCase):
    """One stock, one picture, under either form of its maker's name (NOL-2164): the website's Timeline editor
    sets a maker's long or short name aside, and the plugin must call the same two looks one stock."""

    def test_a_maker_s_long_and_short_name_are_one_stock(self):
        same = filmlooks._same_stock
        self.assertTrue(same("Fuji Velvia 50", "Fujifilm Velvia 50"))
        self.assertTrue(same("Fuji Provia 100F", "Fujifilm Provia 100F (NOLGIA)"))
        self.assertTrue(same("Kodachrome 64", "Kodak Kodachrome 64"))
        self.assertTrue(same("Eastman Kodak Vision3 250D 5207", "kodak-vision3-250d"))
        self.assertTrue(same("Fujicolor Pro 400H", "Fujifilm Pro 400H"))

    def test_two_stocks_of_one_maker_stay_two(self):
        same = filmlooks._same_stock
        self.assertFalse(same("Kodak Portra 400", "Kodak Portra 800"))
        self.assertFalse(same("Fuji Eterna Vivid", "Fujifilm Eterna Vivid 500"))
        self.assertFalse(same("Fuji Eterna 3510", "Fujifilm Eterna 500"))
        self.assertFalse(same("Kodak", "Fujifilm"))  # a maker alone names no stock
        self.assertFalse(same("", ""))

    def test_a_word_still_names_a_stock_as_before(self):
        # The Agent's word for a look is another rule (_names_stock) and is not widened by this one.
        names = filmlooks._names_stock
        self.assertTrue(names("Vision3 250D", "Kodak Vision3 250D"))
        self.assertTrue(names("kodak-vision3-250d", "Kodak Vision3 250D 5207 (NOLGIA)"))
        self.assertFalse(names("Print", "Classic Print"))
        self.assertFalse(names("Vivid 500", "Fujifilm Eterna Vivid 500"))


class PauseTest(unittest.TestCase):
    """Point 3: the words before each network call on Resolve's main thread, the list off it where the plugin already
    can, and an end to every wait."""

    def test_the_numbers(self):
        self.assertEqual((filmlooks.NET_TIMEOUT, filmlooks.FILE_SECONDS), (10.0, 30.0))
        self.assertEqual(filmlooks.GETTING, "Getting NOLGIA film looks\u2026")
        self.assertEqual(filmlooks.size_words(1234567), "1.2 MB")
        self.assertEqual(filmlooks.size_words(800), "1 KB")

    def test_the_words_come_before_each_call(self):
        h = Stand(self, S.StandInSet())
        h.grade(look="northpaw-ember")
        calls = h.stand.calls
        self.assertLess(calls.index(("say", filmlooks.GETTING)), calls.index(("api", "/v1/film-looks")))
        fetched = [e for e in h.set.entries if e["file"] in ("NOLGIA Sony S-Log3 to Rec.709.cube",
                                                            "NOLGIA Grade NORTHPAW Ember.cube")]
        self.assertEqual(len(fetched), 2)
        for entry in fetched:
            line = "%s: %s (%s)\u2026" % (filmlooks.GETTING[:-1], entry["file"], filmlooks.size_words(entry["nlut_bytes"]))
            self.assertLess(calls.index(("say", line)), calls.index(("api", "/v1/film-looks/files/" + entry["nlut_sha256"])))
        del calls[:]
        h.grade(look="northpaw-ember")  # the files are there: no file words, no file fetched
        self.assertEqual([c for c in calls if c[0] == "storage" or (c[0] == "say" and c[1] != filmlooks.GETTING)], [])

    def test_the_window_shows_its_words_while_the_list_comes(self):
        from nolgia_resolve.gradewin import FILM_GETTING, GradeWindow
        h = Stand(self, S.StandInSet())
        h.stand.list_delay = 30  # the list does not come until the test lets it
        events = queue.Queue()
        window = GradeWindow(Panel(h.api, events=events))
        window.show()
        self.assertEqual(FILM_GETTING, filmlooks.GETTING)
        group = [name for family, name in shown_rows(window) if family == filmlooks.GROUP]
        self.assertEqual(group, [FILM_GETTING])
        self.assertIn((looks.LOOKS[0].family, looks.LOOKS[0].name), shown_rows(window))  # the rest is there to use
        h.stand.gate.set()
        window.film_thread.join(10)
        self.assertFalse(window.film_thread.is_alive())
        self.assertEqual([name for family, name in shown_rows(window) if family == filmlooks.GROUP], [FILM_GETTING])
        while not events.empty():  # the window's timer on Resolve's main thread
            events.get_nowait()()
        group = [name for family, name in shown_rows(window) if family == filmlooks.GROUP]
        self.assertEqual(group, ["NORTHPAW Dawn 200D", "NORTHPAW Ember"])

    def test_the_window_s_grade_says_each_file_before_it_is_fetched(self):
        from nolgia_resolve.gradewin import GradeWindow
        h = Stand(self, S.StandInSet())
        window = GradeWindow(Panel(h.api, ops=h.ops))
        window.show()
        statuses = []
        window._status = lambda text: (statuses.append(text), h.stand.calls.append(("say", text)))
        pick_row(window, filmlooks.GROUP, "NORTHPAW Ember")
        window.items["Correct"].Checked = False
        listed = len([c for c in h.stand.calls if c == ("api", "/v1/film-looks")])
        relayouts = window.win.relayouts
        window._run("apply")
        self.assertTrue(statuses[-1].startswith("Graded 2 clips"), statuses)
        lines = [t for t in statuses if t.startswith(filmlooks.GETTING[:-1] + ":")]
        self.assertEqual(len(lines), 2, statuses)
        for line in lines:
            entry = next(e for e in h.set.entries if e["file"] in line)
            calls = h.stand.calls
            self.assertLess(calls.index(("say", line)), calls.index(("api", "/v1/film-looks/files/" + entry["nlut_sha256"])))
        self.assertGreater(window.win.relayouts, relayouts + 2)  # each line laid out before the call
        # The grade used the list the window showed: no second read of the list on Resolve's main thread.
        self.assertEqual(len([c for c in h.stand.calls if c == ("api", "/v1/film-looks")]), listed)

    def test_the_agent_s_list_is_read_before_resolve_runs_the_grade(self):
        h = Stand(self, S.StandInSet())
        command = type("Command", (), {"kind": "grade",
                                       "args": engine.validate_args({"look": "northpaw-ember", "correct": False})})()
        box = {}
        worker = threading.Thread(target=lambda: box.update(prepared=ops_module.prepare_grade(command, h.api, h.say)))
        worker.start()  # the worker thread, as runtime.Controller._prepare runs it
        worker.join(30)
        self.assertIn("film_set", box["prepared"])
        listed = len(h.stand.api_requests)
        del h.stand.calls[:]
        out = engine.Grader(h.ops, say=h.say, prepared=box["prepared"]).run(command.args)
        self.assertEqual(out["film_look"]["name"], "NORTHPAW Ember")
        self.assertNotIn(("api", "/v1/film-looks"), h.stand.calls)  # Resolve's main thread never waited on the list
        self.assertNotIn(("say", filmlooks.GETTING), h.stand.calls)
        self.assertGreater(len(h.stand.api_requests), listed)       # the links, one per file
        self.assertIsNone(ops_module.prepare_grade(type("Command", (), {
            "kind": "grade", "args": engine.validate_args({"look": "neutral-film"})})(), h.api, h.say))
        # NOLGIA's own Ops hands what was prepared to the grade it runs on the main thread.
        seen = []

        class Grader(object):
            def __init__(self, ops, log, prepared=None):
                seen.append(prepared)

            def run(self, args):
                return {}

        old = ops_module.grading_engine.Grader
        ops_module.grading_engine.Grader = Grader
        try:
            fake = type("Ops", (), {"log": staticmethod(lambda message: None)})()
            ops_module.Ops.do_grade(fake, command.args, box["prepared"], command)
        finally:
            ops_module.grading_engine.Grader = old
        self.assertEqual(seen, [box["prepared"]])

    def test_the_agent_s_grade_in_resolve_reads_the_list_on_the_worker_and_says_each_file_in_the_nolgia_window(self):
        import fake_resolve
        import fake_ui
        from nolgia_resolve import panel as panel_module
        from nolgia_resolve.runtime import Controller
        h = Stand(self, S.StandInSet())
        config = tempfile.mkdtemp(prefix="northpaw-config-")
        self.addCleanup(shutil.rmtree, config, True)
        env = {"NOLGIA_API_URL": h.stand.api_url, "NOLGIA_CONFIG_DIR": config, "NOLGIA_TOKEN": S.TOKEN,
               "NOLGIA_KEEPER": "0"}
        ctl = Controller(fake_resolve.sample(), has_window=True, env=env, log=lambda message: None)
        self.addCleanup(ctl.shutdown)
        command = type("Command", (), {"kind": "grade", "args": engine.validate_args({"look": "northpaw-dawn"})})()
        prepared = ctl._prepare(command, None)  # the worker thread's hook (core.worker: before Resolve runs it)
        self.assertEqual([l["id"] for l in prepared["film_set"].looks()], ["northpaw-dawn", "northpaw-ember"])
        fusion, bmd = fake_ui.Fusion(), fake_ui.Bmd()
        panel = panel_module.Panel(None, fusion, bmd, controller=ctl)
        win = panel.build()
        relayouts = win.relayouts
        ctl.ops.film_looks_say("Getting NOLGIA film looks: NOLGIA NORTHPAW Dawn 200D Rec.709.cube (1 KB)\u2026")
        self.assertEqual(win.Find("Status").Text,
                         "Getting NOLGIA film looks: NOLGIA NORTHPAW Dawn 200D Rec.709.cube (1 KB)\u2026")
        self.assertGreater(win.relayouts, relayouts)

    def test_a_dead_network_ends_in_a_sentence(self):
        h = Stand(self, S.StandInSet())
        self.addCleanup(setattr, filmlooks, "NET_TIMEOUT", filmlooks.NET_TIMEOUT)
        filmlooks.NET_TIMEOUT = 0.3
        h.stand.list_delay = 30
        started = time.monotonic()
        text = h.refused(["no answer in 0.3 s", "Check the connection"], look="northpaw-ember")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(h.said, [filmlooks.GETTING])
        self.assertNotIn("Traceback", text)

    def test_a_slow_download_is_stopped(self):
        h = Stand(self, S.StandInSet())
        self.addCleanup(setattr, filmlooks, "FILE_SECONDS", filmlooks.FILE_SECONDS)
        filmlooks.FILE_SECONDS = 0.5
        h.stand.trickle = 0.3  # the bytes come, 64 at a time
        fs = filmlooks.Fetcher(h.api(), h.root).read_list()
        entry = h.set.entry("NOLGIA Grade NORTHPAW Ember.cube")
        self.assertGreater(entry["nlut_bytes"], 64 * 2)
        started = time.monotonic()
        with self.assertRaises(filmlooks.FilmLookError) as caught:
            filmlooks.Fetcher(h.api(), h.root).ensure(fs, entry)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("took longer than 0.5 s", str(caught.exception))
        self.assertIn(entry["file"], str(caught.exception))
        self.assertEqual(files_under(h.root), [])  # nothing half-written


if __name__ == "__main__":
    unittest.main()
