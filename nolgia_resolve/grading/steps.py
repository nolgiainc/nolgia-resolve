# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The grade's optional steps between SAT and LOOK, each a DCTL made from its settings, with its Python twin.

All work in DaVinci Wide Gamut / DaVinci Intermediate (DI), in a colourist's order:

    LUMA SAT   saturation against luma: less in the shadows, less at the very top
    HUE        up to four hue bands, each moving the hue, saturation and level of a band of hues, if asked only
               where the colour is weaker (cmax) or stronger (cmin) than a chroma
    (SKIN      the skin line, dctl.skin: it sits here)
    VIGNETTE   the corners darker or lighter, in stops
    SKY        a gradient from the top edge that only the bright, pale part of the frame takes, its qualifier softened
               by reading the pixels around (about 6 px at 1080p)
    HALATION   in scene light: the brightest light bleeds red-orange around itself (two widths, read around)
    GRAIN      stays empty: a DCTL put on a node as a LUT always reads frame 1 (DaVinci Resolve gives the frame number
               only to its DCTL effect), so grain from one would stand still on every frame. `grain` is made instead
               by Fusion's own Film Grain in a composition on each clip, under the grade (engine.py)

Resolve's scripting cannot set a DCTL's values, so each step's settings are written into its own file, named after
a hash of its text, in NOLGIA Grade/Steps. SKY and HALATION read neighbouring pixels through the texture form of the
transform (DaVinci Resolve's DCTL README: _tex2D on p_TexR, p_TexG, p_TexB). One pass cannot run a true Gaussian
blur at these widths for sane cost, so each reads a fixed set of points that sample a Gaussian (radii from its
radial distribution, angles on the golden angle) and averages them: SKY 24 points, HALATION 32 at its narrow width
and 48 at its wide one, three texture reads a point. The Python twins read the same points.
"""

import hashlib
import math

from . import colour as C
from . import dctl

STOP = C.DI_STOP
WR, WG, WB = dctl.dwg_luma_weights()
MAX_HUE_BANDS = 4
CHROMA_FEATHER = 0.04       # the chroma over which a hue band's cmin or cmax fades in
GREY_CHROMA = 0.02          # a hue band leaves alone what is this near grey (it has no hue to speak of)
VIGNETTE_INNER = 0.45       # where the vignette starts: share of the half diagonal
SKY_SOFTEN = 6.0            # the qualifier's softening, a Gaussian's sigma in px at 1080 lines (scaled to the frame)
SKY_CHROMA_FEATHER = 0.03
HALATION_THRESHOLD = 2.0    # stops over 18% grey, scene light, where light starts to bleed
HALATION_RADIUS = 0.004     # the narrow width's sigma as a share of the frame width; the wide one is three times it
HALATION_TINT = (1.0, 0.28, 0.06)  # red-orange: the light that scatters back through the base exposes red most
HALATION_MIX = (0.6, 0.4)   # narrow, wide
DEFAULTS = {
    "luma_sat": {"shadow_end": 0.22, "top_start": 0.50, "top_end": 0.66},
    "hue_band": {"width": 30.0, "hue": 0.0, "sat": 1.0, "lum": 0.0},
    "sky": {"stops": -0.4, "end": 0.55, "l0": 0.48, "l1": 0.56, "cmax": 0.09, "tint": (0.0, 0.0, 0.0)},
}
# Why node 12 GRAIN stays empty, and where the grade's grain is made instead.
GRAIN_REFUSED = ("Node 12 GRAIN stays empty: the plugin can put a DCTL on a node only as its LUT, and a DCTL used as "
                 "a LUT always reads frame 1 (DaVinci Resolve gives the frame number only to its DCTL effect), so "
                 "grain from one would stand still on every frame like dirt on the lens. The grade makes its grain "
                 "instead with Fusion's own Film Grain, in a Fusion composition on each clip, under the whole grade; "
                 "the empty node, before LOOK, is for grain a person adds by hand.")


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def smooth(t):
    t = clamp(t)
    return t * t * (3.0 - 2.0 * t)


def luma(rgb):
    return WR * rgb[0] + WG * rgb[1] + WB * rgb[2]


def round_away(x):
    """DCTL's _round: half-way cases away from zero (Python's round() rounds them to even)."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


# ---------------------------------------------------------------- points around a pixel

GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))


def gaussian_points(n):
    """n (even) points sampling a Gaussian of sigma 1 evenly, in opposite pairs so nothing shifts: n / 2 radii
    sqrt(-2 ln(1 - u)) at u = (i + 0.5) / (n / 2) (its radial distribution), angle i times the golden angle, each with
    its opposite. Equal weights; the furthest sits near 2.7 sigma for 32 points."""
    out = []
    half = n // 2
    for i in range(half):
        r = math.sqrt(-2.0 * math.log(1.0 - (i + 0.5) / half))
        a = i * GOLDEN_ANGLE
        out += [(r * math.cos(a), r * math.sin(a)), (-r * math.cos(a), -r * math.sin(a))]
    return out


SKY_POINTS = gaussian_points(24)
HALATION_NARROW = gaussian_points(32)
HALATION_WIDE = gaussian_points(48)


def offsets(points, sigma):
    """The whole pixel offsets the DCTL reads at a sigma in pixels: each point scaled and rounded as _round does."""
    return [(round_away(x * sigma), round_away(y * sigma)) for x, y in points]


def points_mean(values, w, h, offs):
    """For every pixel of a w x h frame (values in rows, top row first), the mean of values at pixel + offset, the
    coordinates held inside the frame: what the DCTL's loop over its points reads, summed in the same order."""
    acc = [0.0] * (w * h)
    columns = {}
    for dx, dy in offs:
        xs = columns.get(dx)
        if xs is None:
            xs = columns[dx] = [min(max(x + dx, 0), w - 1) for x in range(w)]
        for y in range(h):
            yy = min(max(y + dy, 0), h - 1)
            row = values[yy * w:(yy + 1) * w]
            base = y * w
            acc[base:base + w] = [a + row[i] for a, i in zip(acc[base:base + w], xs)]
    n = float(len(offs))
    return [a / n for a in acc]


def _constants(name, values):
    return "__CONSTANT__ float %s[%d] = {%s};\n" % (name, len(values), ", ".join(dctl.f(v) for v in values))


def _points(prefix, points):
    return _constants(prefix + "X", [p[0] for p in points]) + _constants(prefix + "Y", [p[1] for p in points])


SMOOTH = """__DEVICE__ float smooth(float t)
{
    t = _saturatef(t);
    return t * t * (3.0f - 2.0f * t);
}
"""


def _luma_line(r="p_R", g="p_G", b="p_B", name="Y"):
    return "    float %s = %s * %s + %s * %s + %s * %s;\n" % (name, dctl.f(WR), r, dctl.f(WG), g, dctl.f(WB), b)


def _file(title, what, settings, body):
    text = dctl.HEADER.format(name=title, what=what) + "// Settings: %s\n\n" % settings + body
    return "Steps/%s %s.dctl" % (title, hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]), text


def _num(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")


# ---------------------------------------------------------------- LUMA SAT

def luma_sat_python(rgb, s):
    """Saturation against luma. s: {shadows: the factor at black or None, shadow_end: DI luma where it is back to 1,
    top: the factor at the top or None, top_start, top_end: DI luma where it fades in}."""
    y = luma(rgb)
    k = 1.0
    if s.get("shadows") is not None:
        k *= 1.0 + smooth(1.0 - y / s["shadow_end"]) * (s["shadows"] - 1.0)
    if s.get("top") is not None:
        k *= 1.0 + smooth((y - s["top_start"]) / (s["top_end"] - s["top_start"])) * (s["top"] - 1.0)
    return [y + (c - y) * k for c in rgb]


def luma_sat_dctl(s):
    lines = ""
    said = []
    if s.get("shadows") is not None:
        lines += "    k *= 1.0f + smooth(1.0f - Y / %s) * (%s - 1.0f);\n" % (dctl.f(s["shadow_end"]), dctl.f(s["shadows"]))
        said.append("x%s at black, back to 1 by DI luma %s" % (_num(s["shadows"]), _num(s["shadow_end"])))
    if s.get("top") is not None:
        lines += "    k *= 1.0f + smooth((Y - %s) / %s) * (%s - 1.0f);\n" % (
            dctl.f(s["top_start"]), dctl.f(s["top_end"] - s["top_start"]), dctl.f(s["top"]))
        said.append("x%s at the top, from DI luma %s to %s" % (_num(s["top"]), _num(s["top_start"]), _num(s["top_end"])))
    body = SMOOTH + """
__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, float p_R, float p_G, float p_B)
{
""" + _luma_line() + "    float k = 1.0f;\n" + lines + """    return make_float3(Y + (p_R - Y) * k, Y + (p_G - Y) * k, Y + (p_B - Y) * k);
}
"""
    return _file("Luma sat", "Saturation against luma, in DaVinci Wide Gamut / Intermediate: less in the shadows and at "
                 "the very top, as a print does, so the look adds its own.", "; ".join(said), body)


# ---------------------------------------------------------------- HUE

def _band(h, centre, width):
    d = abs((h - centre + 180.0) % 360.0 - 180.0)
    return smooth(1.0 - d / width)


def hue_python(rgb, bands):
    """Hue bands on DI's (B - Y, R - Y) plane (hue angle in degrees). bands: [{centre, width, hue (degrees), sat (a
    factor), lum (stops), cmin, cmax (chroma or None)}], applied together."""
    r0, g0, b0 = rgb
    y = luma(rgb)
    u, v = b0 - y, r0 - y
    ch = math.hypot(u, v)
    h = math.degrees(math.atan2(v, u)) % 360.0
    dh, ds, dl = 0.0, 1.0, 0.0
    cw = clamp(ch / GREY_CHROMA)
    for m in bands:
        w = _band(h, m["centre"], m["width"]) * cw
        if m.get("cmin") is not None:
            w *= clamp((ch - m["cmin"]) / CHROMA_FEATHER)
        if m.get("cmax") is not None:
            w *= clamp((m["cmax"] - ch) / CHROMA_FEATHER)
        dh += w * m["hue"]
        ds *= 1.0 + w * (m["sat"] - 1.0)
        dl += w * m["lum"]
    nh = math.radians(h + dh)
    nc = ch * ds
    y2 = y + dl * STOP
    r = y2 + nc * math.sin(nh)
    b = y2 + nc * math.cos(nh)
    return [r, (y2 - WR * r - WB * b) / WG, b]


def hue_dctl(bands):
    lines, said = "", []
    for m in bands:
        lines += "    w = band(h, %s, %s) * cw;\n" % (dctl.f(m["centre"]), dctl.f(m["width"]))
        words = "centre %s width %s: hue %+g, sat x%s, %+g stop" % (
            _num(m["centre"]), _num(m["width"]), m["hue"], _num(m["sat"]), m["lum"])
        if m.get("cmin") is not None:
            lines += "    w *= _saturatef((c - %s) / %s);\n" % (dctl.f(m["cmin"]), dctl.f(CHROMA_FEATHER))
            words += ", chroma over %s" % _num(m["cmin"])
        if m.get("cmax") is not None:
            lines += "    w *= _saturatef((%s - c) / %s);\n" % (dctl.f(m["cmax"]), dctl.f(CHROMA_FEATHER))
            words += ", chroma under %s" % _num(m["cmax"])
        lines += "    dh += w * %s; ds *= 1.0f + w * %s; dl += w * %s;\n" % (
            dctl.f(m["hue"]), dctl.f(m["sat"] - 1.0), dctl.f(m["lum"]))
        said.append(words)
    body = SMOOTH + """
__DEVICE__ float band(float h, float centre, float width)
{
    float d = _fabs(_fmod(h - centre + 540.0f, 360.0f) - 180.0f);
    return smooth(1.0f - d / width);
}

__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, float p_R, float p_G, float p_B)
{
""" + _luma_line() + """    float u = p_B - Y;
    float v = p_R - Y;
    float c = _sqrtf(u * u + v * v);
    float h = _atan2f(v, u) * 57.295779513f;
    if (h < 0.0f) h += 360.0f;
    float cw = _saturatef(c / %s);
    float w, dh = 0.0f, ds = 1.0f, dl = 0.0f;
""" % dctl.f(GREY_CHROMA) + lines + """    float nh = (h + dh) * 0.0174532925f;
    float nc = c * ds;
    float y2 = Y + dl * %s;
    float r = y2 + nc * _sinf(nh);
    float b = y2 + nc * _cosf(nh);
    return make_float3(r, (y2 - %s * r - %s * b) / %s, b);
}
""" % (dctl.f(STOP), dctl.f(WR), dctl.f(WB), dctl.f(WG))
    return _file("Hue bands", "Hue against hue, saturation and level, as soft bands of hue in DaVinci Wide Gamut / "
                 "Intermediate; near greys are left alone.", "; ".join(said), body)


# ---------------------------------------------------------------- VIGNETTE

def vignette_python(rgb, x, y, w, h, stops):
    """The corners darker (stops < 0) or lighter, fading in from VIGNETTE_INNER of the half diagonal. x, y: the pixel,
    the top left one is 0, 0."""
    r = math.hypot((x - w / 2.0) / (w / 2.0), (y - h / 2.0) / (h / 2.0)) / math.sqrt(2.0)
    add = stops * smooth((r - VIGNETTE_INNER) / (1.0 - VIGNETTE_INNER)) * STOP
    return [c + add for c in rgb]


def vignette_dctl(stops):
    body = SMOOTH + """
__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, float p_R, float p_G, float p_B)
{
    float hw = 0.5f * (float)p_Width;
    float hh = 0.5f * (float)p_Height;
    float r = _hypotf(((float)p_X - hw) / hw, ((float)p_Y - hh) / hh) * 0.70710678f;
    float add = %s * smooth((r - %s) / %s);
    return make_float3(p_R + add, p_G + add, p_B + add);
}
""" % (dctl.f(stops * STOP), dctl.f(VIGNETTE_INNER), dctl.f(1.0 - VIGNETTE_INNER))
    return _file("Vignette", "Light shaping in DaVinci Intermediate: the corners %s by %s stop, from %d%% of the half "
                 "diagonal out." % ("darker" if stops < 0 else "lighter", _num(abs(stops)), VIGNETTE_INNER * 100),
                 "%+g stop at the corners" % stops, body)


# ---------------------------------------------------------------- SKY

def sky_qualifier(rgb, s):
    """How much a pixel is sky: bright (DI luma from l0 to l1) and pale (chroma under cmax)."""
    y = luma(rgb)
    c = math.hypot(rgb[2] - y, rgb[0] - y)
    return smooth((y - s["l0"]) / (s["l1"] - s["l0"])) * clamp((s["cmax"] - c) / SKY_CHROMA_FEATHER)


def sky_python(pixels, w, h, s):
    """The SKY DCTL on a w x h frame (pixels in rows, top row first, each [r, g, b] in DI). s: {stops, end (share of
    the height where the gradient has faded out), l0, l1, cmax, tint: stops per channel}."""
    q = points_mean([sky_qualifier(p, s) for p in pixels], w, h, offsets(SKY_POINTS, SKY_SOFTEN * h / 1080.0))
    add = [(s["stops"] + t) * STOP for t in s["tint"]]
    out = []
    for y in range(h):
        g = smooth(1.0 - (y / float(h)) / s["end"])
        for x in range(w):
            p = pixels[y * w + x]
            t = g * q[y * w + x]
            out.append([c + t * a for c, a in zip(p, add)] if g > 0.0 else list(p))
    return out


def sky_dctl(s):
    n = len(SKY_POINTS)
    add = [(s["stops"] + t) * STOP for t in s["tint"]]
    body = SMOOTH + _points("S", SKY_POINTS) + """
__DEVICE__ float qualify(float r, float g, float b)
{
""" + _luma_line("r", "g", "b") + """    float u = b - Y;
    float v = r - Y;
    return smooth((Y - {l0}) / {span}) * _saturatef(({cmax} - _sqrtf(u * u + v * v)) / {cf});
}}

__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, __TEXTURE__ p_TexR, __TEXTURE__ p_TexG, __TEXTURE__ p_TexB)
{{
    float r = _tex2D(p_TexR, p_X, p_Y);
    float g = _tex2D(p_TexG, p_X, p_Y);
    float b = _tex2D(p_TexB, p_X, p_Y);
    // Row 0 is taken as the top of the frame (DaVinci Resolve's README does not say which way p_Y runs).
    float fall = smooth(1.0f - ((float)p_Y / (float)p_Height) / {end});
    if (fall <= 0.0f) return make_float3(r, g, b);
    float sig = {soften} * (float)p_Height / 1080.0f;
    float q = 0.0f;
    for (int i = 0; i < {n}; ++i) {{
        int x = min(max(p_X + (int)_round(SX[i] * sig), 0), p_Width - 1);
        int y = min(max(p_Y + (int)_round(SY[i] * sig), 0), p_Height - 1);
        q += qualify(_tex2D(p_TexR, x, y), _tex2D(p_TexG, x, y), _tex2D(p_TexB, x, y));
    }}
    float t = fall * (q / {nf});
    return make_float3(r + t * {ar}, g + t * {ag}, b + t * {ab});
}}
""".format(l0=dctl.f(s["l0"]), span=dctl.f(s["l1"] - s["l0"]), cmax=dctl.f(s["cmax"]), cf=dctl.f(SKY_CHROMA_FEATHER),
           end=dctl.f(s["end"]), soften=dctl.f(SKY_SOFTEN), n=n, nf=dctl.f(float(n)),
           ar=dctl.f(add[0]), ag=dctl.f(add[1]), ab=dctl.f(add[2]))
    said = "%+g stop and a tint of %s stop from the top edge, gone by %d%% of the height; where DI luma is over %s " \
           "to %s and chroma under %s" % (s["stops"], " / ".join("%+g" % t for t in s["tint"]), round(s["end"] * 100),
                                          _num(s["l0"]), _num(s["l1"]), _num(s["cmax"]))
    return _file("Sky", "A soft gradient from the top edge that only the bright, pale part of the frame takes (the sky), "
                 "in DaVinci Intermediate. Its qualifier is softened by reading %d points around each pixel." % n,
                 said, body)


# ---------------------------------------------------------------- HALATION

def halation_source(lin):
    """How much a pixel bleeds: scene light (DWG luma, linear) over the threshold, softly limited."""
    thr = 0.18 * 2.0 ** HALATION_THRESHOLD
    s = max(WR * lin[0] + WG * lin[1] + WB * lin[2] - thr, 0.0)
    return s / (1.0 + s / (thr * 4.0))


def halation_python(pixels, w, h, amount):
    """The HALATION DCTL on a w x h frame (pixels in rows, top row first, each [r, g, b] in DI). Linear light below
    zero comes back at zero, as in the preview it was made from."""
    lin = [[max(C.di_decode(c), 0.0) for c in p] for p in pixels]
    src = [halation_source(l) for l in lin]
    sigma = HALATION_RADIUS * w
    narrow = points_mean(src, w, h, offsets(HALATION_NARROW, sigma))
    wide = points_mean(src, w, h, offsets(HALATION_WIDE, 3.0 * sigma))
    out = []
    for l, a, b in zip(lin, narrow, wide):
        glow = (HALATION_MIX[0] * a + HALATION_MIX[1] * b) * amount
        out.append([C.di_encode(c + glow * t) for c, t in zip(l, HALATION_TINT)])
    return out


def halation_dctl(amount):
    thr = 0.18 * 2.0 ** HALATION_THRESHOLD
    n1, n2 = len(HALATION_NARROW), len(HALATION_WIDE)
    loop = """    for (int i = 0; i < {n}; ++i) {{
        int x = min(max(p_X + (int)_round({p}X[i] * sig), 0), p_Width - 1);
        int y = min(max(p_Y + (int)_round({p}Y[i] * sig), 0), p_Height - 1);
        {acc} += source(_tex2D(p_TexR, x, y), _tex2D(p_TexG, x, y), _tex2D(p_TexB, x, y));
    }}
"""
    body = dctl.DI_DECODE + "\n" + dctl.DI_ENCODE + "\n" + _points("N", HALATION_NARROW) + _points("W", HALATION_WIDE) + """
__DEVICE__ float source(float r, float g, float b)
{{
    float s = _fmaxf({wr} * _fmaxf(di_decode(r), 0.0f) + {wg} * _fmaxf(di_decode(g), 0.0f) + {wb} * _fmaxf(di_decode(b), 0.0f) - {thr}, 0.0f);
    return s / (1.0f + s / {thr4});
}}

__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, __TEXTURE__ p_TexR, __TEXTURE__ p_TexG, __TEXTURE__ p_TexB)
{{
    float sig = {radius} * (float)p_Width;
    float narrow = 0.0f;
    float wide = 0.0f;
""".format(wr=dctl.f(WR), wg=dctl.f(WG), wb=dctl.f(WB), thr=dctl.f(thr), thr4=dctl.f(thr * 4.0),
           radius=dctl.f(HALATION_RADIUS)) \
        + loop.format(n=n1, p="N", acc="narrow") + "    sig *= 3.0f;\n" + loop.format(n=n2, p="W", acc="wide") + """\
    float glow = ({m1} * (narrow / {n1}) + {m2} * (wide / {n2})) * {amount};
    float R = _fmaxf(di_decode(_tex2D(p_TexR, p_X, p_Y)), 0.0f);
    float G = _fmaxf(di_decode(_tex2D(p_TexG, p_X, p_Y)), 0.0f);
    float B = _fmaxf(di_decode(_tex2D(p_TexB, p_X, p_Y)), 0.0f);
    return make_float3(di_encode(R + glow * {tr}), di_encode(G + glow * {tg}), di_encode(B + glow * {tb}));
}}
""".format(m1=dctl.f(HALATION_MIX[0]), m2=dctl.f(HALATION_MIX[1]), n1=dctl.f(float(n1)), n2=dctl.f(float(n2)),
           amount=dctl.f(amount), tr=dctl.f(HALATION_TINT[0]), tg=dctl.f(HALATION_TINT[1]), tb=dctl.f(HALATION_TINT[2]))
    return _file("Halation", "Film halation in scene light, before the print: light over %s stops above 18%% grey bleeds "
                 "red-orange around itself at two widths (%s and %s of the frame width), read at %d points around "
                 "each pixel." % (_num(HALATION_THRESHOLD), _num(HALATION_RADIUS), _num(3 * HALATION_RADIUS), n1 + n2),
                 "amount %s" % _num(amount), body)


# ---------------------------------------------------------------- the steps a grade asks for

def files(args):
    """{node label: (file name under NOLGIA Grade, DCTL text)} for the steps the grade's arguments turn on."""
    out = {}
    if args.get("luma_sat"):
        out["LUMA SAT"] = luma_sat_dctl(args["luma_sat"])
    if args.get("hue_bands"):
        out["HUE"] = hue_dctl(args["hue_bands"])
    if args.get("vignette"):
        out["VIGNETTE"] = vignette_dctl(args["vignette"])
    if args.get("sky"):
        out["SKY"] = sky_dctl(args["sky"])
    if args.get("halation"):
        out["HALATION"] = halation_dctl(args["halation"])
    return out
