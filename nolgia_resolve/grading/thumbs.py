# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Pictures of the looks (NOL-2859): each look on one small frame, made on this computer by the plugin.

A picture is what the grade would show: the frame in DaVinci Wide Gamut / Intermediate (after CST IN), the look at a
strength mixed with it in that space (as the LOOK node's DCTL does), then CST OUT to Rec.709 at the grade's output
gamma, in 8 bits. CST IN and CST OUT are the grade's own (NOL-2886): DaVinci Resolve's Color Space Transform read
from Resolve as a lattice, or NOLGIA's DCTL math where the grade uses a DCTL (lattice.py chooses and reads them).

  * The frame: the clip under the playhead as DaVinci Resolve exports it (frame_from_tiff, code values), taken into
    DWG/DI by the clip's CST IN (converted), or, with no clip, a reference frame made by code (reference_frame:
    neutral grays, skin tones, a sky and saturated colors), so the list never shows empty.
  * The look: anything that takes DWG/DI to DWG/DI. NOLGIA's own looks (look_source) go through the same 33 point
    cube DaVinci Resolve is given (looks.cube_text), read between its points the way Resolve reads a cube (trilinear);
    a .cube on disk (cube_source: Resolve's own LUTs, the person's, or any file such as a shared film look) goes
    through userluts.wrap_python, the Python twin of the DCTL that puts such a LUT on the LOOK node; a chain of either
    (chain_source) for a look laid as several files, each at its own strength; or any function (function_source),
    such as the Python twin of a DCTL that lays a look its own way.
  * Made in small steps (Painter.step) on Resolve's own thread, a few milliseconds at a time, so the window stays
    usable; cached on disk by the frame, the look, the strength, the size and the plugin's version (Cache), so a
    picture is made once.

Standard library only: Resolve's Python has no numpy or Pillow.
"""

import array
import collections
import hashlib
import math
import os
import struct
import time

from .. import still
from . import colour as C
from .lattice import Convert

SIZE = (160, 90)          # a thumbnail, as the window shows it
PNG_SCALE = 3             # the file is three times that (framed): see framed()
CUBE_POINTS = 33          # NOLGIA's looks are given to DaVinci Resolve as 33 point cubes (library.install_look)
ROWS_PER_STEP = 6         # rows of a picture made in one step
CUBE_LINES_PER_STEP = 6000
CACHE_FILES = 3000        # pictures kept on disk; the oldest go first
LOOKED_KEPT = 120         # looks whose answers on the frame are kept, for another strength (about 350 KB each)
# CST OUT as NOLGIA's DCTL at Gamma 2.4 (colour.dwg_to_display): what a picture is drawn with when nothing else is said
DISPLAY = Convert("dctl-out:gamma 2.4", C.dwg_to_display, "NOLGIA's DCTL DWG to Rec.709 (NOLGIA display).dctl")


# ------------------------------------------------------------------ frames

class Frame(object):
    """A frame in DaVinci Wide Gamut / Intermediate: width x height (r, g, b) code values, rows top to bottom.
    `what` says in words what it is (the window shows it); `key` names its pixels for the cache."""

    def __init__(self, width, height, pixels, what, key=None, source=None):
        self.width, self.height, self.pixels, self.what = width, height, pixels, what
        self.source = source or {}
        if key is None:
            digest = hashlib.sha1(("%dx%d|" % (width, height)).encode("ascii"))
            packed = array.array("H", (max(0, min(65535, int(round(c * 65535.0)))) for p in pixels for c in p))
            digest.update(packed.tobytes())
            key = digest.hexdigest()[:20]
        self.key = key

    @property
    def size(self):
        return self.width, self.height


def fit(src_w, src_h, box=SIZE):
    """(w, h) of a picture of a src_w x src_h frame that fills the box's width or height, keeping its shape, and
    never larger than the frame."""
    bw, bh = box
    if src_w <= 0 or src_h <= 0:
        return box
    scale = min(1.0, bw / float(src_w), bh / float(src_h))
    return max(8, int(round(src_w * scale))), max(8, int(round(src_h * scale)))


# The reference frame's scene, in scene linear Rec.709 (mid gray 0.18): what a colorist looks at to judge a look.
SKY_TOP = (0.050, 0.105, 0.300)
SKY_HORIZON = (0.400, 0.470, 0.600)
SUN = (2.6, 2.0, 1.3)        # a glow above the horizon: highlights over white, for a look's roll off
GROUND_NEAR = (0.040, 0.050, 0.022)
GROUND_FAR = (0.090, 0.105, 0.055)
SKIN = ((0.460, 0.300, 0.215), (0.300, 0.180, 0.110), (0.120, 0.068, 0.042))  # light, medium, deep
HAIR = (0.020, 0.014, 0.010)
CHIPS = ((0.420, 0.030, 0.030), (0.560, 0.200, 0.020), (0.560, 0.480, 0.040), (0.050, 0.280, 0.060),
         (0.030, 0.300, 0.400), (0.030, 0.055, 0.380), (0.360, 0.040, 0.300))  # red to magenta
WEDGE = (-5.0, -4.0, -3.0, -2.0, -1.0, 0.0, 1.0, 2.5)  # neutral grays, stops from 18%
HORIZON = 0.44


def _scene(u, v, px):
    """Scene linear Rec.709 at (u, v), both 0..1 (v down); px is one pixel in v's units, for soft edges."""
    def soft(d):  # 1 inside (d < 0), 0 outside, over about a pixel
        return min(1.0, max(0.0, 0.5 - d / (1.5 * px)))

    aspect = 16.0 / 9.0
    if v < HORIZON:
        t = (v / HORIZON) ** 0.8
        rgb = [a + (b - a) * t for a, b in zip(SKY_TOP, SKY_HORIZON)]
        d = math.hypot((u - 0.84) * aspect, v - 0.30)
        glow = math.exp(-(d / 0.07) ** 2)
        rgb = [c + s * glow for c, s in zip(rgb, SUN)]
    else:
        t = (v - HORIZON) / (1.0 - HORIZON)
        rgb = [a + (b - a) * t for a, b in zip(GROUND_FAR, GROUND_NEAR)]
    # three faces (light, medium, deep skin), lit from the left, with dark hair above
    for i, skin in enumerate(SKIN):
        cx, cy, r = 0.11 + 0.15 * i, 0.62, 0.13
        dx, dy = (u - cx) * aspect, v - cy
        hair = soft(math.hypot(dx, (dy + 0.035) * 0.95) - r * 1.04) * (1.0 if dy < -0.02 else 0.0)
        face = soft(math.hypot(dx * 1.12, dy) - r)
        if hair or face:
            light = 1.0 - 0.45 * max(0.0, min(1.0, (dx / r + 1.0) / 2.0))
            col = [c * (0.75 + 0.5 * light) for c in skin]
            rgb = [a + (h - a) * hair for a, h in zip(rgb, HAIR)]
            rgb = [a + (f - a) * face for a, f in zip(rgb, col)]
    # a gray wedge and a row of saturated colors, on the right
    if 0.52 <= u <= 0.98:
        k = (u - 0.52) / 0.46
        if 0.58 <= v <= 0.72:
            step = WEDGE[min(len(WEDGE) - 1, int(k * len(WEDGE)))]
            rgb = [0.18 * 2.0 ** step] * 3
        elif 0.76 <= v <= 0.92:
            rgb = list(CHIPS[min(len(CHIPS) - 1, int(k * len(CHIPS)))])
    return rgb


def reference_frame(width=SIZE[0], height=SIZE[1]):
    """The built-in frame: a small scene made by code (a sky with a bright sun glow, three skin tones, a gray wedge
    from 5 stops under to 2.5 stops over mid gray, seven saturated colors, the ground), in DWG/DI. The same pixels
    every time, so its pictures are cached for good."""
    m = C.REC709_TO_DWG
    px = 1.0 / height
    pixels = []
    for y in range(height):
        v = (y + 0.5) / height
        for x in range(width):
            lin = _scene((x + 0.5) / width, v, px)
            pixels.append(tuple(C.di_encode(max(c, 0.0)) for c in C.mat_vec(m, lin)))
    return Frame(width, height, pixels, "the built-in test frame (grays, skin tones, a sky, saturated colors)",
                 key="reference-v1-%dx%d" % (width, height), source={"kind": "reference"})


def _rows_16(data, layout, y):
    """One row of the TIFF as unsigned numbers (16 or 8 bit), in the machine's order."""
    width, spp, bits = layout["width"], layout["spp"], layout["bits"]
    step = bits // 8
    stride = width * spp * step
    start = layout["start"] + y * stride
    row = array.array("H" if step == 2 else "B")
    row.frombytes(data[start:start + stride])
    if step == 2 and (layout["order"] == "<") != (struct.pack("=H", 1) == b"\x01\x00"):
        row.byteswap()
    return row


def frame_from_tiff(path, to_dwg, width=None, height=None, what="", source=None, box=SIZE):
    """A frame from the still DaVinci Resolve exports (ExportCurrentFrameAsStill, an uncompressed 8 or 16 bit RGB
    TIFF), scaled down with a box filter (up to 4 x 4 taps a pixel) and taken through to_dwg (CST IN, such as
    colour.camera_to_dwg; None keeps the code values as they are, for converted)."""
    from . import measure as M
    with open(path, "rb") as handle:
        data = handle.read()
    lay = M.tiff_layout(data)
    sw, sh, spp = lay["width"], lay["height"], lay["spp"]
    if width is None or height is None:
        width, height = fit(sw, sh, box)
    scale = float((1 << lay["bits"]) - 1)
    taps_x = max(1, min(4, int(sw / width)))
    taps_y = max(1, min(4, int(sh / height)))
    cols = [[min(sw - 1, int((x + (t + 0.5) / taps_x) * sw / width)) * spp for t in range(taps_x)] for x in range(width)]
    count = float(taps_x * taps_y)
    pixels = []
    for y in range(height):
        rows = [_rows_16(data, lay, min(sh - 1, int((y + (t + 0.5) / taps_y) * sh / height))) for t in range(taps_y)]
        for taps in cols:
            r = g = b = 0
            for row in rows:
                for p in taps:
                    r += row[p]
                    g += row[p + 1]
                    b += row[p + 2]
            code = (r / count / scale, g / count / scale, b / count / scale)
            pixels.append(code if to_dwg is None else tuple(to_dwg(code)))
    return Frame(width, height, pixels, what, source=dict(source or {}, still=[sw, sh]))


def converted(frame, cst_in):
    """A frame of code values taken into DWG/DI through CST IN (a lattice.Convert; None: it is in DWG/DI already),
    as a Frame named by both, with the same words and source."""
    if cst_in is None:
        return frame
    return Frame(frame.width, frame.height, [tuple(cst_in(p)) for p in frame.pixels], frame.what,
                 key="%s|%s" % (frame.key, cst_in.key), source=frame.source)


# ------------------------------------------------------------------ looks as functions

class Source(object):
    """Something that takes DWG/DI to DWG/DI. `key` names it for the cache (it changes when the look does);
    prepare() is a generator that does the slow part (reading a .cube file) a step at a time; call() is the look on
    one pixel once prepared."""

    key = ""
    ready = True

    def prepare(self):
        return iter(())

    def __call__(self, rgb):
        raise NotImplementedError


def trilinear(table, n, rgb):
    """A cube of n points a side (flat r, g, b values, red fastest) read at rgb, between its points, the way DaVinci
    Resolve reads a cube on a node: each channel clamped to the cube's 0..1, then trilinear."""
    m = n - 1
    fr = min(max(rgb[0], 0.0), 1.0) * m
    fg = min(max(rgb[1], 0.0), 1.0) * m
    fb = min(max(rgb[2], 0.0), 1.0) * m
    i, j, k = min(int(fr), m - 1), min(int(fg), m - 1), min(int(fb), m - 1)
    tr, tg, tb = fr - i, fg - j, fb - k
    nn = n * n
    base = (i + j * n + k * nn) * 3
    dx, dy, dz = 3, n * 3, nn * 3
    out = [0.0, 0.0, 0.0]
    w00 = (1 - tg) * (1 - tb)
    w10 = tg * (1 - tb)
    w01 = (1 - tg) * tb
    w11 = tg * tb
    for c in range(3):
        a = base + c
        v00 = table[a] + (table[a + dx] - table[a]) * tr
        v10 = table[a + dy] + (table[a + dy + dx] - table[a + dy]) * tr
        v01 = table[a + dz] + (table[a + dz + dx] - table[a + dz]) * tr
        v11 = table[a + dy + dz] + (table[a + dy + dz + dx] - table[a + dy + dz]) * tr
        out[c] = v00 * w00 + v10 * w10 + v01 * w01 + v11 * w11
    return out


class LookSource(Source):
    """One of NOLGIA's own looks (looks.Look), through the 33 point cube DaVinci Resolve is given for it (the same
    numbers as looks.cube_text: the look at each point, clamped to 0..1, six decimals), read between its points.
    A point is worked out the first time a pixel needs it, so a frame costs only the part of the cube it touches."""

    def __init__(self, look, points=CUBE_POINTS):
        from ..core import PLUGIN_VERSION
        self.look, self.points = look, points
        self.key = "look:%s:%d:%s" % (look.slug, points, PLUGIN_VERSION)
        self.table = array.array("d", [float("nan")]) * (points ** 3 * 3)
        self.filled = 0

    def _fill(self, at):
        n = self.points
        q = at // 3
        r, g, b = q % n, (q // n) % n, q // (n * n)
        out = self.look.function([r / (n - 1.0), g / (n - 1.0), b / (n - 1.0)])
        for c in range(3):
            self.table[at + c] = round(min(1.0, max(0.0, out[c])), 6)
        self.filled += 1

    def __call__(self, rgb):
        n = self.points
        m = n - 1
        i = min(int(min(max(rgb[0], 0.0), 1.0) * m), m - 1)
        j = min(int(min(max(rgb[1], 0.0), 1.0) * m), m - 1)
        k = min(int(min(max(rgb[2], 0.0), 1.0) * m), m - 1)
        base = (i + j * n + k * n * n) * 3
        table = self.table
        for o in (0, 3, n * 3, n * 3 + 3, n * n * 3, n * n * 3 + 3, n * n * 3 + n * 3, n * n * 3 + n * 3 + 3):
            if table[base + o] != table[base + o]:  # not worked out yet (NaN)
                self._fill(base + o)
        return trilinear(table, n, rgb)


class CubeSource(Source):
    """A .cube file that takes `space` (userluts.INPUTS: rec709, cineon, dwg, acescct or a camera log), on the LOOK
    node the way NOLGIA lays someone's own LUT: the working space taken to what the LUT expects, the LUT, and back
    (userluts.wrap_python, the Python twin of dctl.lut_at_strength)."""

    def __init__(self, path, space, name=None):
        self.path, self.space, self.name = path, space, name or os.path.basename(path)
        try:
            st = os.stat(path)
            stamp = "%d:%d" % (st.st_size, int(st.st_mtime))
        except OSError:
            stamp = "missing"
        self.key = "cube:%s:%s:%s" % (path, space, stamp)
        self.fn = None

    @property
    def ready(self):
        return self.fn is not None

    def prepare(self):
        from . import userluts
        if self.fn is not None:
            return
        reader = read_cube_steps(self.path)
        size = data = None
        for item in reader:
            if item is None:
                yield
            else:
                size, data, lo, hi = item
        if not size or len(data) != size ** 3 * 3:
            raise ValueError("%s is not a 3D LUT NOLGIA can read" % self.path)
        if lo == [0.0, 0.0, 0.0] and hi == [1.0, 1.0, 1.0]:
            def lut(rgb, data=data, size=size):
                return trilinear(data, size, rgb)
        else:
            def lut(rgb, data=data, size=size, lo=lo, hi=hi):
                return trilinear(data, size, [(c - a) / (b - a) for c, a, b in zip(rgb, lo, hi)])
        self.fn = userluts.wrap_python(lut, self.space, 1.0)

    def __call__(self, rgb):
        return self.fn(rgb)


def read_cube_steps(path):
    """A .cube read a part at a time: yields None while reading, then (size, flat values, domain min, domain max)."""
    size, lo, hi = None, [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]
    data = array.array("d")
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for count, line in enumerate(handle):
            s = line.strip()
            if not s or s[0] == "#":
                continue
            c = s[0]
            if c.isdigit() or c in "-.":
                parts = s.split()
                if len(parts) == 3:
                    data.extend((float(parts[0]), float(parts[1]), float(parts[2])))
            elif s.startswith("LUT_3D_SIZE"):
                size = int(s.split()[1])
            elif s.startswith("DOMAIN_MIN"):
                lo = [float(v) for v in s.split()[1:4]]
            elif s.startswith("DOMAIN_MAX"):
                hi = [float(v) for v in s.split()[1:4]]
            elif s.startswith("LUT_3D_INPUT_RANGE"):
                a, b = (float(v) for v in s.split()[1:3])
                lo, hi = [a] * 3, [b] * 3
            if count % CUBE_LINES_PER_STEP == 0:
                yield None
    yield size, data, lo, hi


class ChainSource(Source):
    """Several looks in order, each mixed at its own strength with what the one before left (a look laid as a
    camera's conversion and then a look at a strength, as NOLGIA's shared film looks are). steps: [(Source, mix)]."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.key = "chain(%s)" % ",".join("%s@%.3f" % (s.key, m) for s, m in self.steps)

    @property
    def ready(self):
        return all(s.ready for s, _ in self.steps)

    def prepare(self):
        for s, _ in self.steps:
            for item in s.prepare():
                yield item

    def __call__(self, rgb):
        for s, m in self.steps:
            out = s(rgb)
            rgb = [a + (b - a) * m for a, b in zip(rgb, out)] if m != 1.0 else out
        return rgb


class FunctionSource(Source):
    """Any look given as a function from DWG/DI to DWG/DI (a list of three numbers in, three out), named by `key`
    (the key must change when the function does). For a look whose strength is part of the function (a mix that is
    not the LOOK node's working space mix), draw it at strength 1.0."""

    def __init__(self, key, fn, name=None):
        self.key, self.fn, self.name = key, fn, name or key

    def __call__(self, rgb):
        return self.fn(rgb)


class NoLook(Source):
    key = "none"

    def __call__(self, rgb):
        return rgb


def look_source(look):
    return LookSource(look)


def cube_source(path, space, name=None):
    return CubeSource(path, space, name)


def chain_source(steps):
    return ChainSource(steps)


def function_source(key, fn, name=None):
    return FunctionSource(key, fn, name)


# ------------------------------------------------------------------ pictures

def display_pixel(rgb_di, looked, strength, out=DISPLAY):
    """One pixel as the grade shows it: the look mixed in the working space at the strength (the LOOK node's DCTL:
    p + (look(p) - p) * strength), then CST OUT (out: a lattice.Convert), in 8 bits."""
    if strength >= 1.0:
        mixed = looked
    elif strength <= 0.0:
        mixed = rgb_di
    else:
        mixed = [a + (b - a) * strength for a, b in zip(rgb_di, looked)]
    return [int(round(min(1.0, max(0.0, c)) * 255.0)) for c in out(mixed)]


def picture(frame, source, strength=1.0, out=DISPLAY):
    """The whole picture at once (tests, and anything that does not mind the wait): a still.Image."""
    for _ in source.prepare():
        pass
    rows = []
    w = frame.width
    for y in range(frame.height):
        row = bytearray()
        for p in frame.pixels[y * w:(y + 1) * w]:
            row.extend(display_pixel(p, source(p), strength, out))
        rows.append(bytes(row))
    return still.Image(frame.width, frame.height, rows)


def framed(image, box=SIZE, scale=PNG_SCALE):
    """The picture as the window's list is given it: in the middle of a box sized frame (black bars beside or above a
    frame of another shape, as a viewer shows it), each pixel made scale x scale.

    Why larger: DaVinci Resolve's list (a Tree with IconSize) draws a picture smaller than its place on the screen as
    a stretched square, and a picture larger than its place shrunk to fit with its shape kept (seen in Resolve 21.1.1
    on Windows 11 at 125% scaling, 2026-12-18). Three times the size keeps it larger than its place on screens scaled
    up to 300%."""
    bw, bh = box
    left, top = (bw - image.width) // 2, (bh - image.height) // 2
    black = b"\x00\x00\x00"
    blank = black * (bw * scale)
    rows = []
    for y in range(bh):
        sy = y - top
        if 0 <= sy < image.height:
            src = image.rows[sy]
            row = (black * (left * scale) + b"".join(src[i:i + 3] * scale for i in range(0, len(src), 3))
                   + black * ((bw - left - image.width) * scale))
        else:
            row = blank
        rows.extend([row] * scale)
    return still.Image(bw * scale, bh * scale, rows)


# ------------------------------------------------------------------ the cache on disk

def cache_key(frame_key, source_key, strength, size, version=None, out_key=DISPLAY.key):
    """The name of one picture in the cache: the frame (with the CST IN it went through), the look, the strength
    (whole percent), the size, the plugin's version (a new version may draw a look differently, so its pictures are
    made again) and CST OUT (out_key: a lattice read from DaVinci Resolve, or NOLGIA's DCTL at a gamma)."""
    if version is None:
        from ..core import PLUGIN_VERSION
        version = PLUGIN_VERSION
    pct = int(round(max(0.0, min(1.0, strength)) * 100))
    text = "%s|%s|%d|%dx%d|%s|%s" % (frame_key, source_key, pct, size[0], size[1], version, out_key)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


class Cache(object):
    """The pictures (PNG files), in a folder of their own under NOLGIA's settings folder."""

    def __init__(self, folder):
        self.folder = folder

    def path(self, key):
        return os.path.join(self.folder, key[:2], key + ".png")

    def get(self, key):
        path = self.path(key)
        return path if os.path.isfile(path) else None

    def put(self, key, image):
        path = self.path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        still.write_png(image, tmp)
        os.replace(tmp, path)
        return path

    def prune(self, keep=CACHE_FILES):
        """The oldest pictures go once there are more than `keep`; returns how many went."""
        found = []
        try:
            for sub in os.listdir(self.folder):
                folder = os.path.join(self.folder, sub)
                if len(sub) != 2 or not os.path.isdir(folder):
                    continue
                for name in os.listdir(folder):
                    if name.endswith(".png"):
                        path = os.path.join(folder, name)
                        try:
                            found.append((os.path.getmtime(path), path))
                        except OSError:
                            pass
        except OSError:
            return 0
        if len(found) <= keep:
            return 0
        found.sort()
        gone = 0
        for _, path in found[:len(found) - keep]:
            try:
                os.remove(path)
                gone += 1
            except OSError:
                pass
        return gone


def default_cache():
    from .. import paths
    return Cache(os.path.join(paths.config_dir(), "look pictures"))


# ------------------------------------------------------------------ making pictures a step at a time

class Painter(object):
    """Pictures to make, in order, a few milliseconds at a time (step), on the thread that calls it.

    add(tag, frame, source, strength, out) asks for one (out: CST OUT, a lattice.Convert); a picture already in the
    cache is answered at once. A look is shared by every row that shows it, and its answers on a frame are kept, so
    the same look at another strength costs only the mix and CST OUT."""

    def __init__(self, cache, log=lambda message: None, size=SIZE, scale=PNG_SCALE):
        self.cache, self.log, self.size, self.scale = cache, log, size, scale
        self.queue = collections.deque()
        self.looked = {}  # (frame key, source key): the look's answer for each pixel, flat r, g, b (array "d")
        self.failed = {}  # source key: why
        self.made = 0
        self.cached = 0
        self.seconds = 0.0
        self._current = None

    @property
    def busy(self):
        return bool(self.queue) or self._current is not None

    def clear(self):
        self.queue.clear()
        self._current = None

    def keep_frame(self, frame_key):
        """Forget the looks' answers on every other frame (a new frame was read); the frame taken through any CST IN
        (converted: its key starts with the frame's) is the same frame."""
        for lk in [lk for lk in self.looked if lk[0] != frame_key and not lk[0].startswith(frame_key + "|")]:
            del self.looked[lk]

    def add(self, tag, frame, source, strength=1.0, out=DISPLAY):
        """(path or None): the picture's file when it is already made; else it is queued and step() answers it."""
        key = cache_key(frame.key, source.key, strength, (self.size[0] * self.scale, self.size[1] * self.scale),
                        out_key=out.key)
        path = self.cache.get(key) if self.cache is not None else None
        if path:
            self.cached += 1
            return path
        if source.key in self.failed:
            return None
        self.queue.append((tag, frame, source, strength, key, out))
        return None

    def step(self, budget=0.03):
        """Work for about `budget` seconds; [(tag, path or None, why)] for the pictures finished meanwhile."""
        start = time.monotonic()
        done = []
        while time.monotonic() - start < budget:
            if self._current is None:
                if not self.queue:
                    break
                job = self.queue.popleft()
                self._current = (job, self._make(*job[1:]))
            job, work = self._current
            try:
                result = next(work)
            except StopIteration:
                result = ("done", None)
            except Exception as err:  # a look that cannot be drawn gives no picture, never a wrong one
                key = job[2].key
                self.failed[key] = str(err)
                self.log("No picture for %s: %s" % (getattr(job[2], "name", key), err))
                self._current = None
                done.append((job[0], None, str(err)))
                continue
            if result is not None:
                self._current = None
                done.append((job[0], result[1], None))
        self.seconds += time.monotonic() - start
        return done

    def _make(self, frame, source, strength, key, out=DISPLAY):
        """A generator: yields None while it works, then ("done", the picture's path)."""
        for item in source.prepare():
            yield None
        cached = self.cache.get(key) if self.cache is not None else None
        if cached:  # made meanwhile, for another row with the same look
            self.cached += 1
            yield ("done", cached)
            return
        lk = (frame.key, source.key)
        looked = self.looked.get(lk)
        w = frame.width
        if looked is None:
            looked = array.array("d")
            for y in range(0, frame.height, ROWS_PER_STEP):
                for p in frame.pixels[y * w:min(frame.height, y + ROWS_PER_STEP) * w]:
                    looked.extend(source(p))
                yield None
            self.looked[lk] = looked
            if len(self.looked) > LOOKED_KEPT:
                self.looked.pop(next(iter(self.looked)))
        rows = []
        for y in range(frame.height):
            row = bytearray()
            at = y * w * 3
            for x, p in enumerate(frame.pixels[y * w:(y + 1) * w]):
                row.extend(display_pixel(p, looked[at + 3 * x:at + 3 * x + 3], strength, out))
            rows.append(bytes(row))
            if y % (ROWS_PER_STEP * 3) == 0:
                yield None
        yield None
        image = framed(still.Image(frame.width, frame.height, rows), self.size, self.scale)
        path = self.cache.put(key, image) if self.cache is not None else None
        self.made += 1
        yield ("done", path)
