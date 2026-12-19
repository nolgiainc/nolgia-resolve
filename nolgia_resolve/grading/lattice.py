# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""DaVinci Resolve's own Color Space Transform, read as a lattice, for the look pictures and the clip preview
(NOL-2886).

Since NOL-2864 a grade converts with Resolve's own Color Space Transform (cst.py): CST IN from the camera to DaVinci
Wide Gamut / Intermediate and CST OUT back to Rec.709 at the output gamma, both with DaVinci tone mapping. That math is
Resolve's own and is not published, and NOLGIA's own (colour.py, the DCTL path) differs from it on saturated colors.
So the plugin asks Resolve once: it grades a small clip with one such node and has Resolve bake the grade into a 3D LUT
(TimelineItem.ExportLUT, which is Generate LUT in the Color page), a lattice of code values in and out. A picture then
converts between the lattice's points (tetrahedral).

  * Which conversion a picture needs is the grade's own choice (engine.Grader.transforms): Resolve's Color Space
    Transform unless `transform` is "dctl", with NOLGIA's display DCTL as CST OUT under a look that ends on a display.
    A DCTL is converted with its own math (colour.py), which is the DCTL's to the digit.
  * Where the lattice is made (make): a timeline of its own in the open project, with one small clip in a bin of its
    own, both deleted when the lattices are read; the timeline, the page, the playhead and the bin the person had are
    put back. NOLGIA does it once for each version of Resolve and of the plugin, when the pictures first need it.
  * Kept on disk (Store), named by Resolve's version, the node's settings (so CST OUT's output gamma) and the
    plugin's version.
  * Until a lattice is read, the pictures use NOLGIA's DCTL math in its place and say they are approximate (Colors).

Standard library only.
"""

import array
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import time

from . import colour as C
from . import cst
from . import drx
from . import library

# Points a side. CST OUT is steep near black (a display gamma), so it needs the finer lattice to stay within a level
# (8-bit) between the points; CST IN goes from one log to another and is smooth.
POINTS_OUT = 65
POINTS_IN = 33
FORMAT = 1                 # the files' layout; a new one is made again
HIDDEN = "NOLGIA color transforms (temporary)"
FOLDER_NAME = "color transforms"   # under the look pictures' folder


# ------------------------------------------------------------------ conversions

class Convert(object):
    """A conversion of one pixel's code values (three numbers in, three out), named by `key` for the caches of
    pictures; `what` says it in words."""

    exact = True

    def __init__(self, key, fn, what=""):
        self.key, self.fn, self.what = key, fn, what

    def __call__(self, rgb):
        return self.fn(rgb)


def tetrahedral(table, n, rgb):
    """A lattice of n points a side (flat r, g, b values, red fastest) read at rgb between its points: each channel
    clamped to 0..1, then tetrahedral (the four points of the tetrahedron around rgb). A gray between gray points
    stays gray, and on a conversion such as CST OUT it lands half as far from the conversion as trilinear does
    (measured on NOLGIA's own CST OUT at 33 and 65 points)."""
    m = n - 1
    fr = min(max(rgb[0], 0.0), 1.0) * m
    fg = min(max(rgb[1], 0.0), 1.0) * m
    fb = min(max(rgb[2], 0.0), 1.0) * m
    i, j, k = min(int(fr), m - 1), min(int(fg), m - 1), min(int(fb), m - 1)
    r, g, b = fr - i, fg - j, fb - k
    x, y, z = 3, n * 3, n * n * 3
    lo = (i + j * n + k * n * n) * 3
    hi = lo + x + y + z
    if r > g:
        if g > b:
            a1, a2, w0, w1, w2, w3 = lo + x, lo + x + y, 1 - r, r - g, g - b, b
        elif r > b:
            a1, a2, w0, w1, w2, w3 = lo + x, lo + x + z, 1 - r, r - b, b - g, g
        else:
            a1, a2, w0, w1, w2, w3 = lo + z, lo + x + z, 1 - b, b - r, r - g, g
    elif b > g:
        a1, a2, w0, w1, w2, w3 = lo + z, lo + y + z, 1 - b, b - g, g - r, r
    elif b > r:
        a1, a2, w0, w1, w2, w3 = lo + y, lo + y + z, 1 - g, g - b, b - r, r
    else:
        a1, a2, w0, w1, w2, w3 = lo + y, lo + x + y, 1 - g, g - r, r - b, b
    t = table
    return [w0 * t[lo] + w1 * t[a1] + w2 * t[a2] + w3 * t[hi],
            w0 * t[lo + 1] + w1 * t[a1 + 1] + w2 * t[a2 + 1] + w3 * t[hi + 1],
            w0 * t[lo + 2] + w1 * t[a1 + 2] + w2 * t[a2 + 2] + w3 * t[hi + 2]]


class Lattice(Convert):
    """A conversion read from DaVinci Resolve as n x n x n points (flat r, g, b values in an array, red fastest),
    read between its points (tetrahedral)."""

    def __init__(self, n, table, key="", what=""):
        if len(table) != n ** 3 * 3:
            raise ValueError("a lattice of %d points a side has %d values, not %d" % (n, n ** 3 * 3, len(table)))
        self.n, self.table, self.key, self.what = n, table, key, what

    def __call__(self, rgb):
        return tetrahedral(self.table, self.n, rgb)

    @classmethod
    def from_function(cls, fn, n, key="", what=""):
        """The lattice of a function (tests, and a stand-in where Resolve cannot be asked)."""
        table = array.array("f")
        for b in range(n):
            for g in range(n):
                for r in range(n):
                    table.extend(fn([r / (n - 1.0), g / (n - 1.0), b / (n - 1.0)]))
        return cls(n, table, key, what)

    @classmethod
    def read_cube(cls, path, key="", what=""):
        """A .cube DaVinci Resolve wrote (ExportLUT): LUT_3D_SIZE and n^3 lines of three numbers, red fastest. Its
        input range must be 0..1, as Resolve's own are."""
        size = None
        table = array.array("f")
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                s = line.strip()
                if not s or s[0] == "#":
                    continue
                c = s[0]
                if c.isdigit() or c in "-.":
                    parts = s.split()
                    if len(parts) == 3:
                        table.extend((float(parts[0]), float(parts[1]), float(parts[2])))
                elif s.startswith("LUT_3D_SIZE"):
                    size = int(s.split()[1])
                elif s.startswith(("DOMAIN_MIN", "DOMAIN_MAX", "LUT_3D_INPUT_RANGE")):
                    values = [float(v) for v in s.split()[1:]]
                    want = 1.0 if "MAX" in s else 0.0
                    if s.startswith("LUT_3D_INPUT_RANGE"):
                        ok = values[:2] == [0.0, 1.0]
                    else:
                        ok = all(v == want for v in values)
                    if not ok:
                        raise ValueError("%s: an input range other than 0..1 (%s)" % (path, s))
        if not size:
            raise ValueError("%s has no LUT_3D_SIZE: not a 3D LUT" % path)
        return cls(size, table, key, what)

    def write(self, path):
        """The lattice as raw 32-bit floats (little endian), written whole or not at all."""
        table = array.array("f", self.table)
        if sys.byteorder != "little":
            table.byteswap()
        tmp = path + ".part"
        with open(tmp, "wb") as handle:
            handle.write(table.tobytes())
        os.replace(tmp, path)

    @classmethod
    def read(cls, path, n, key="", what=""):
        table = array.array("f")
        with open(path, "rb") as handle:
            table.frombytes(handle.read())
        if sys.byteorder != "little":
            table.byteswap()
        return cls(n, table, key, what)


# ------------------------------------------------------------------ the nodes a grade uses

def node_settings(node):
    """{"plugin", "params"} of a node with a Resolve FX on it (Resolve's own Color Space Transform), else None."""
    ofx = getattr(node, "ofx", None)
    if ofx is None:
        return None
    return {"plugin": ofx.plugin, "params": dict(ofx.params)}


def describe(node):
    """A node's conversion in words: "CST OUT: Rec.709, Gamma 2.4" and so on."""
    settings = node_settings(node)
    if settings is None:
        return "%s: %s" % (node.label, node.lut or "empty")
    p = settings["params"]
    gamma = next((v[1] for v in cst.OUTPUT_GAMMAS.values() if v[0] == p.get("outputGamma")), p.get("outputGamma"))
    if node.label == "CST OUT":
        return "CST OUT: Rec.709, %s" % gamma
    space = p.get("inputColorSpace")
    camera = next((k for k, v in cst.CAMERAS.items() if v == (space, p.get("inputGamma"))), None)
    if camera is None and (space, p.get("inputGamma")) == cst.REC709_IN:
        camera = "rec709"
    return "%s: %s" % (node.label, cst.camera_label(camera) if camera else "%s, %s" % (space, p.get("inputGamma")))


def grade_transforms(camera, display_look, transform="native", output_gamma="auto"):
    """(CST IN node, CST OUT node) the grade lays on a clip from this camera ("rec709" for a clip that is not log)
    under a look that ends on a display picture or not, in a project that is not color managed: the grade engine's
    own choice (engine.Grader.transforms), so the pictures follow it."""
    from . import engine
    grader = engine.Grader.__new__(engine.Grader)  # transforms reads no project: nothing else is needed
    grader.ops, grader.resolve, grader.log = None, None, lambda message: None
    node_in, node_out, _ = grader.transforms(camera, "yrgb", {"transform": transform, "output_gamma": output_gamma},
                                             {"display_look": bool(display_look)})
    return node_in, node_out


def _dctl_twins():
    """{the DCTL's path as a node holds it: its math in colour.py}: what the DCTL path converts with, to the digit."""
    twins = {}
    for camera in C.CAMERAS:
        twins[library.rel(library.CAMERA_FILES[camera])] = (C.camera_to_dwg(camera), "dctl-in:" + camera)
    twins[library.rel(library.CAMERA_FILES["rec709"])] = (C.display_to_dwg, "dctl-in:rec709")
    twins[library.rel(library.HELD_FILE)] = (C.display_to_dwg_held, "dctl-in:rec709-held")
    for key, path in library.CST_OUT_FILES.items():
        exponent = cst.OUTPUT_GAMMAS[key][2]
        twins[library.rel(path)] = (lambda rgb, g=exponent: C.dwg_to_display(rgb, g), "dctl-out:%s" % key)
    return twins


_TWINS = {}


def dctl_twin(node):
    """The Convert for a node with one of NOLGIA's CST DCTLs on it, else None."""
    if not _TWINS:
        _TWINS.update(_dctl_twins())
    path = (getattr(node, "lut", None) or "").replace("\\", "/")
    found = _TWINS.get(path)
    if found is None:
        return None
    fn, key = found
    return Convert(key, fn, "NOLGIA's DCTL %s" % path.rsplit("/", 1)[-1])


# ------------------------------------------------------------------ the lattices on disk

def lattice_key(node, resolve_version, points, plugin_version=None):
    """The name of a node's lattice: Resolve's version, the node's settings, the points and the plugin's version."""
    if plugin_version is None:
        from ..core import PLUGIN_VERSION
        plugin_version = PLUGIN_VERSION
    text = json.dumps({"resolve": resolve_version, "node": node_settings(node), "label": node.label,
                       "points": points, "plugin": plugin_version, "format": FORMAT}, sort_keys=True)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def points_of(node):
    return POINTS_OUT if node.label == "CST OUT" else POINTS_IN


class Store(object):
    """The lattices read from DaVinci Resolve, on disk (a raw file and its JSON) and in memory once read."""

    def __init__(self, folder, resolve_version="", plugin_version=None):
        self.folder, self.resolve_version, self.plugin_version = folder, resolve_version, plugin_version
        self.loaded = {}

    def key(self, node):
        return lattice_key(node, self.resolve_version, points_of(node), self.plugin_version)

    def paths(self, key):
        base = os.path.join(self.folder, key)
        return base + ".lattice", base + ".json"

    def get(self, node):
        """The node's lattice, or None when DaVinci Resolve has not given it yet (or its version is not known)."""
        if not self.resolve_version:
            return None
        key = self.key(node)
        found = self.loaded.get(key)
        if found is not None:
            return found
        data, meta = self.paths(key)
        try:
            with open(meta, encoding="utf-8") as handle:
                info = json.load(handle)
            found = Lattice.read(data, int(info["points"]), key, info.get("what") or describe(node))
        except (OSError, ValueError, KeyError):
            return None
        self.loaded[key] = found
        return found

    def put(self, node, lattice, **facts):
        key = self.key(node)
        os.makedirs(self.folder, exist_ok=True)
        data, meta = self.paths(key)
        lattice.key, lattice.what = key, describe(node)
        lattice.write(data)
        info = dict(facts, points=lattice.n, what=lattice.what, resolve=self.resolve_version,
                    plugin=self.plugin_version or _plugin_version(), node=node_settings(node), format=FORMAT,
                    made=time.strftime("%Y-%m-%d %H:%M:%S"))
        tmp = meta + ".part"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(info, handle, indent=1, sort_keys=True)
        os.replace(tmp, meta)
        self.loaded[key] = lattice
        return lattice


def _plugin_version():
    from ..core import PLUGIN_VERSION
    return PLUGIN_VERSION


def default_store_folder():
    from .. import paths
    return os.path.join(paths.config_dir(), "look pictures", FOLDER_NAME)


# ------------------------------------------------------------------ making them in DaVinci Resolve

def _tiny_tiff(path, width=16, height=16):
    """A small mid gray 16-bit TIFF: the clip the hidden timeline holds (its pixels do not matter to ExportLUT)."""
    body = array.array("H", [32768]) * (width * height * 3)
    if sys.byteorder != "little":
        body.byteswap()
    data = body.tobytes()
    entries = [(256, 4, 1, width), (257, 4, 1, height), (258, 3, 1, 16), (259, 3, 1, 1), (262, 3, 1, 2),
               (273, 4, 1, 8), (277, 3, 1, 3), (278, 4, 1, height), (279, 4, 1, len(data))]
    with open(path, "wb") as handle:
        handle.write(b"II*\x00" + struct.pack("<I", 8 + len(data)))
        handle.write(data)
        handle.write(struct.pack("<H", len(entries)))
        for tag, kind, n, value in entries:
            handle.write(struct.pack("<HHIHH", tag, kind, n, value, 0) if kind == 3 else
                         struct.pack("<HHII", tag, kind, n, value))
        handle.write(struct.pack("<I", 0))


class MakeError(Exception):
    pass


def _call(obj, method, *args, **kw):
    from .engine import call
    return call(obj, method, *args, **kw)


def make(ops, nodes, store, log=lambda message: None):
    """Read each node's lattice from DaVinci Resolve into the store: a timeline of its own in the open project
    (HIDDEN), holding one small clip in a bin of its own, graded with each node in turn and baked with ExportLUT; then
    the timeline, the clip and the bin are deleted and the person's timeline, playhead, bin and page are put back.
    Nothing else in the project is touched. Raises MakeError with the reason when Resolve does not do a step."""
    resolve = ops.resolve
    project = ops.project()
    pool = _call(project, "GetMediaPool")
    root = _call(pool, "GetRootFolder")
    if pool is None or root is None:
        raise MakeError("DaVinci Resolve did not give the project's media pool")
    sizes = {33: "EXPORT_LUT_33PTCUBE", 65: "EXPORT_LUT_65PTCUBE", 17: "EXPORT_LUT_17PTCUBE"}
    started = time.monotonic()
    before_tl = _call(project, "GetCurrentTimeline")
    before_tc = _call(before_tl, "GetCurrentTimecode") if before_tl is not None else None
    before_folder = _call(pool, "GetCurrentFolder")
    page = _call(resolve, "GetCurrentPage")
    folder = tempfile.mkdtemp(prefix="nolgia-cst-")
    sub = tl = None
    clips = []
    made = []
    try:
        tiny = os.path.join(folder, "nolgia-cst.tif")
        _tiny_tiff(tiny)
        sub = _call(pool, "AddSubFolder", root, HIDDEN)
        if sub is None:
            raise MakeError("DaVinci Resolve did not add a bin for it")
        _call(pool, "SetCurrentFolder", sub)
        clips = list(_call(pool, "ImportMedia", [tiny], default=None) or [])
        if not clips:
            raise MakeError("DaVinci Resolve did not import a small clip for it")
        tl = _call(pool, "CreateTimelineFromClips", HIDDEN, clips)
        if tl is None:
            raise MakeError("DaVinci Resolve did not make a timeline for it")
        if before_tl is not None:
            _call(project, "SetCurrentTimeline", before_tl)
        items = _call(tl, "GetItemListInTrack", "video", 1, default=[]) or []
        if not items:
            raise MakeError("the timeline made for it holds no clip")
        item = items[0]
        for k, node in enumerate(nodes):
            n = points_of(node)
            grade = os.path.join(folder, "node%d.drx" % k)
            drx.write(grade, [node])
            graph = _call(item, "GetNodeGraph")
            if graph is None or not _call(graph, "ApplyGradeFromDRX", grade, 0, default=False):
                raise MakeError("DaVinci Resolve did not apply %s to the small clip" % describe(node))
            cube = os.path.join(folder, "node%d.cube" % k)
            kind = getattr(resolve, sizes[n], None)
            if kind is None or not _call(item, "ExportLUT", kind, cube, default=False) or not os.path.isfile(cube):
                raise MakeError("DaVinci Resolve did not bake %s into a LUT (ExportLUT)" % describe(node))
            lattice = Lattice.read_cube(cube)
            if lattice.n != n:
                raise MakeError("DaVinci Resolve baked %s at %d points, not %d" % (describe(node), lattice.n, n))
            made.append(store.put(node, lattice, seconds=round(time.monotonic() - started, 2)))
    finally:
        left = []
        if before_tl is not None and tl is not None:
            _call(project, "SetCurrentTimeline", before_tl)
        if tl is not None and not _call(pool, "DeleteTimelines", [tl], default=False):
            left.append("the timeline %s" % HIDDEN)
        if clips and not _call(pool, "DeleteClips", clips, default=False):
            left.append("its small clip")
        if sub is not None and not _call(pool, "DeleteFolders", [sub], default=False):
            left.append("the bin %s" % HIDDEN)
        if before_folder is not None:
            _call(pool, "SetCurrentFolder", before_folder)
        if before_tl is not None and before_tc and _call(before_tl, "GetCurrentTimecode") != before_tc:
            ops.set_playhead(before_tl, before_tc)
        if page and _call(resolve, "GetCurrentPage") != page:
            _call(resolve, "OpenPage", page)
        shutil.rmtree(folder, ignore_errors=True)
        if left:
            log("Color transforms for the pictures: DaVinci Resolve did not delete %s; delete %s by hand."
                % (" or ".join(left), "it" if len(left) == 1 else "them"))
    log("Read DaVinci Resolve's own Color Space Transform for the pictures (%s) in %.1f s, Resolve %s."
        % ("; ".join(l.what for l in made), time.monotonic() - started, store.resolve_version))
    return made


# ------------------------------------------------------------------ what a picture converts with

class Pair(object):
    """What one picture converts with: CST IN (code values to DWG/DI; None for a frame already in DWG/DI) and CST
    OUT, each a Convert. `waiting`: the nodes whose lattice is not read yet, converted meanwhile with NOLGIA's DCTL
    math (the picture is approximate)."""

    def __init__(self, cst_in, cst_out, waiting):
        self.cst_in, self.cst_out, self.waiting = cst_in, cst_out, waiting

    @property
    def approximate(self):
        return bool(self.waiting)


class Colors(object):
    """The conversions of the pictures, as the grade the window would run uses them: its `transform` ("native" or
    "dctl"), its output gamma ("auto", "gamma 2.4", "rec709-a") and the project's color science ("yrgb" when it is
    not color managed). The lattices come from a Store; make_missing asks DaVinci Resolve for those not read yet."""

    def __init__(self, store, log=lambda message: None, maker=None):
        self.store, self.log, self.maker = store, log, maker  # maker None: make
        self.transform, self.output_gamma, self.science = "native", "auto", "yrgb"
        self.failed = None     # why DaVinci Resolve could not be asked, in this session (asked again on Refresh)

    def gamma(self):
        return cst.output_gamma(self.output_gamma)[0]

    def nodes(self, camera, display_look):
        """(CST IN node or None, CST OUT node) for a clip from `camera` (None: the built-in frame, already in DWG/DI)."""
        node_in, node_out = grade_transforms(camera or "rec709", display_look, self.transform, self.output_gamma)
        return (node_in if camera else None), node_out

    def convert(self, node, side, camera):
        """(Convert, waiting): the node's lattice when it is Resolve's own and read, its DCTL's math when it is one of
        NOLGIA's DCTLs, else NOLGIA's DCTL math for the same conversion with the node as waiting."""
        if node_settings(node) is not None:
            found = self.store.get(node)
            if found is not None:
                return found, None
            waiting = node
        else:
            twin = dctl_twin(node)
            if twin is not None:
                return twin, None
            waiting = node
        # NOLGIA's DCTL path for the same clip and gamma stands in
        dctl_in, dctl_out = grade_transforms(camera or "rec709", True, "dctl", self.output_gamma)
        stand_in = dctl_twin(dctl_out if side == "out" else dctl_in)
        if stand_in is None:  # a camera the DCTL path has no file for: NOLGIA's Rec.709 math, still approximate
            stand_in = Convert("dctl-in:rec709", C.display_to_dwg, "NOLGIA's Rec.709 math")
        return stand_in, waiting

    def pair(self, camera, display_look):
        """The Pair for a picture of a clip from `camera` ("rec709", a camera id, or None for the built-in frame)
        under a look that ends on a display picture or not. In a color managed project the plugin knows no CST: the
        frame is read as Resolve shows it and NOLGIA's Gamma 2.4 math makes the picture, as before NOL-2886."""
        if self.science != "yrgb":
            return Pair(Convert("dctl-in:rec709", C.display_to_dwg) if camera else None,
                        Convert("dctl-out:gamma 2.4", C.dwg_to_display), [])
        node_in, node_out = self.nodes(camera, display_look)
        waiting = []
        cin = None
        if node_in is not None:
            cin, w = self.convert(node_in, "in", camera)
            if w is not None:
                waiting.append(w)
        cout, w = self.convert(node_out, "out", camera)
        if w is not None:
            waiting.append(w)
        return Pair(cin, cout, waiting)

    def needed(self, camera, display_looks=(False, True)):
        """The nodes of Resolve's own that pictures of this frame need and the store has not read: CST IN for the
        camera and CST OUT at both output gammas (a person may switch the menu), for every kind of look."""
        if self.science != "yrgb" or self.transform != "native" or not self.store.resolve_version:
            return []
        out, seen = [], set()
        gammas = [self.output_gamma] + [g for g in cst.OUTPUT_GAMMAS if g != self.gamma()]
        for display in display_looks:
            for gamma in gammas:
                node_in, node_out = grade_transforms(camera or "rec709", display, self.transform, gamma)
                for node in ((node_in if camera else None), node_out):
                    if node is None or node_settings(node) is None:
                        continue
                    key = self.store.key(node)
                    if key not in seen and self.store.get(node) is None:
                        seen.add(key)
                        out.append(node)
        return out

    def make_missing(self, ops, nodes, force=False):
        """Ask DaVinci Resolve for the lattices of these nodes (make). (True, None) when they are all read; (False,
        why) when they are not. A refusal is not asked again in this session unless forced (Refresh)."""
        if not nodes:
            return True, None
        if self.failed and not force:
            return False, self.failed
        try:
            (self.maker or make)(ops, nodes, self.store, self.log)
        except Exception as err:  # the pictures say why and stay approximate; the window never breaks
            self.failed = str(err) if isinstance(err, MakeError) else "DaVinci Resolve raised %r" % err
            self.log("Look pictures: could not read DaVinci Resolve's own Color Space Transform: %s" % self.failed)
            return False, self.failed
        self.failed = None
        return True, None
