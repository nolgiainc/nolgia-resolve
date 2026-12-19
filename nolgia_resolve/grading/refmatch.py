# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Match a clip to one or more reference pictures (NOL-2878), in plain Python.

Everything is read and fitted in DaVinci Wide Gamut / DaVinci Intermediate (DI) code values, on the measure grid
(measure.GRID), after CST IN:

  * tone: per channel, the 2nd, 50th and 98th percentile (black, mid, white);
  * colour: chroma u = b - y and v = r - y (y: DWG luma of the code values, as measure.skin_points reads it), its
    mean and spread (2 x 2 covariance) in three soft bands of luma (shadows, mids, highlights), the band edges at the
    reference's own 33rd and 67th luma percentiles;
  * skin: the median chroma of the pixels measure.measure takes as skin.

Several references are pooled as one sample, each picture weighted equally (each gives the same grid).

The match is two nodes, after BALANCE and EXPOSURE:

  REF TONE   three monotone curves, one per channel, through the clip's black, mid and white and the reference's
             (cubic Hermite with Fritsch-Butland slopes, straight lines past the ends);
  REF COLOR  per band, the 2 x 2 map that takes the clip's chroma mean and spread to the reference's (the linear
             Monge-Kantorovich map), blended between bands by luma; luma is left as it is. With skin in both, the
             clip's skin chroma is pulled to the reference's around it.

The colour map is fitted on the clip as REF TONE leaves it, so the two together take the clip to the reference.
Moves are capped (MAX_MOVE_STOPS, SLOPES, GAINS, MAX_SHIFT, SKIN_MAX). Each node's DCTL holds its numbers and the
strength (the Strength dial, as the LOOK node's DCTL does): out = in + (match(in) - in) * strength. The Python twins
(tone_python, color_python) are the same math, for the pictures and the tests.
"""

import json
import math

from . import colour as C
from . import dctl
from . import measure as M
from .steps import WB, WG, WR, _file, _num

PCTS = (0.02, 0.50, 0.98)
BANDS = ("shadows", "mids", "highlights")
EDGES = (1.0 / 3.0, 2.0 / 3.0)
MAX_MOVE_STOPS = 2.0                    # a REF TONE point moves at most this far, as EXPOSURE's cap
MAX_MOVE = MAX_MOVE_STOPS * C.DI_STOP
SLOPES = (0.33, 3.0)                    # REF TONE's slope between two points
GAINS = (0.5, 2.0)                      # REF COLOR: how far a band's chroma spread may be squeezed or stretched
MAX_SHIFT = 0.08                        # REF COLOR: how far a band's chroma mean may move, DI code
SKIN_MAX = 0.04                         # how far skin chroma is pulled, DI code
SKIN_SIGMA = 0.025                      # how wide around the skin chroma the pull reaches
SKIN_SIGMA_Y = 0.08                     # ... and around its luma
SOFT = 0.03                             # half the width of the blend between two bands, DI luma
REG = 0.004 ** 2                        # added to each spread, so a grey clip gives a sane map
MIN_SHARE = 0.02                        # a band with less of the picture than this is left alone
CLIPPED = 0.995


# ------------------------------------------------------------------ small math

def luma(rgb):
    return WR * rgb[0] + WG * rgb[1] + WB * rgb[2]


def _pct(sorted_values, q):
    return M._percentile(sorted_values, q)


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3.0 - 2.0 * t)


def weights(y, edges):
    """The share of shadows, mids and highlights a pixel of DI luma y takes (they add to 1)."""
    e1, e2 = edges
    h = max(1e-4, min(SOFT, (e2 - e1) / 3.0))
    shadows = 1.0 - _smooth((y - (e1 - h)) / (2.0 * h))
    highs = _smooth((y - (e2 - h)) / (2.0 * h))
    return shadows, max(0.0, 1.0 - shadows - highs), highs


def _sqrtm(m):
    """The square root of a symmetric positive definite 2 x 2 matrix (a, b, c) = [[a, b], [b, c]]."""
    a, b, c = m
    s = math.sqrt(max(a * c - b * b, 0.0))
    t = math.sqrt(max(a + c + 2.0 * s, 1e-18))
    return ((a + s) / t, b / t, (c + s) / t)


def _inv(m):
    a, b, c = m
    det = a * c - b * b
    return (c / det, -b / det, a / det)


def _full(m):
    return (m[0], m[1], m[1], m[2])


def _mul(p, q):
    """Two 2 x 2 matrices (a, b, c, d) = [[a, b], [c, d]] multiplied."""
    return (p[0] * q[0] + p[1] * q[2], p[0] * q[1] + p[1] * q[3], p[2] * q[0] + p[3] * q[2], p[2] * q[1] + p[3] * q[3])


def _sym(full):
    a, b, c, d = full
    return (a, 0.5 * (b + c), d)


def _mkl(source, target):
    """The symmetric map A that takes a spread `source` to `target`: A source A = target (Monge-Kantorovich)."""
    sh = _full(_sqrtm(source))
    shi = _full(_inv(_sqrtm(source)))
    middle = _full(_sqrtm(_sym(_mul(_mul(sh, _full(target)), sh))))
    return _sym(_mul(_mul(shi, middle), shi))


def _clamp_gains(m, lo, hi):
    """A symmetric 2 x 2 map with its eigenvalues held between lo and hi."""
    a, b, c = m
    mean, half = 0.5 * (a + c), math.sqrt(0.25 * (a - c) ** 2 + b * b)
    l1, l2 = mean + half, mean - half
    if abs(b) > 1e-12:
        vx, vy = b, l1 - a
    elif a >= c:
        vx, vy = 1.0, 0.0
    else:
        vx, vy = 0.0, 1.0
    norm = math.hypot(vx, vy) or 1.0
    vx, vy = vx / norm, vy / norm
    k1, k2 = min(hi, max(lo, l1)), min(hi, max(lo, l2))
    # A = k1 v v' + k2 w w', w perpendicular to v
    return (k1 * vx * vx + k2 * vy * vy, (k1 - k2) * vx * vy, k1 * vy * vy + k2 * vx * vx)


# ------------------------------------------------------------------ measuring

def stats(grids, edges=None):
    """The reference numbers of one picture or several pooled (grids: lists of DI (r, g, b) of the same size, each
    picture or frame weighted equally). edges: the band edges in DI luma (default: the picture's own 33rd and 67th
    luma percentiles)."""
    pixels = [p for g in grids for p in g]
    if len(pixels) < 50:
        return {"ok": False, "why": "the picture is too small to read"}
    channels = []
    for k in range(3):
        values = sorted(p[k] for p in pixels)
        channels.append([_pct(values, q) for q in PCTS])
    ys = sorted(luma(p) for p in pixels)
    if edges is None:
        edges = (_pct(ys, EDGES[0]), _pct(ys, EDGES[1]))
        if edges[1] - edges[0] < 0.02:
            mid = 0.5 * (edges[0] + edges[1])
            edges = (mid - 0.01, mid + 0.01)
    acc = [[0.0] * 6 for _ in BANDS]  # weight, sum u, sum v, sum uu, sum uv, sum vv
    used = 0
    for p in pixels:
        if max(p) >= CLIPPED:
            continue
        y = luma(p)
        u, v = p[2] - y, p[0] - y
        used += 1
        for a, w in zip(acc, weights(y, edges)):
            if w:
                a[0] += w
                a[1] += w * u
                a[2] += w * v
                a[3] += w * u * u
                a[4] += w * u * v
                a[5] += w * v * v
    bands = []
    for a in acc:
        n = a[0]
        if n <= 0:
            bands.append({"share": 0.0, "mean": [0.0, 0.0], "cov": [0.0, 0.0, 0.0]})
            continue
        mu, mv = a[1] / n, a[2] / n
        bands.append({"share": n / float(max(used, 1)), "mean": [mu, mv],
                      "cov": [a[3] / n - mu * mu, a[4] / n - mu * mv, a[5] / n - mv * mv]})
    out = {"ok": True, "channels": channels, "luma": [_pct(ys, q) for q in PCTS], "edges": list(edges),
           "bands": bands, "samples": len(pixels), "pictures": len(grids)}
    skin = []
    for g in grids:
        st = M.measure(g)
        for i in st.get("skin_at") or []:
            r, gg, b = g[i]
            y = luma(g[i])
            skin.append((b - y, r - y, y))
    out["skin_share"] = len(skin) / float(len(pixels))
    if len(skin) >= max(30, len(pixels) * 0.01):
        out["skin"] = [M._median([s[0] for s in skin]), M._median([s[1] for s in skin])]
        out["skin_y"] = M._median([s[2] for s in skin])
    return out


def numbers(st):
    """A measurement as the answer gives it: black, mid and white per channel (r, g, b) and of luma, the luma band
    edges, chroma (u = b - y, v = r - y) mean per band, and skin chroma when there is skin. DI code values."""
    if not st.get("ok"):
        return {"read": False, "why": st.get("why")}
    r4 = lambda xs: [round(x, 4) for x in xs]
    out = {"black": r4([c[0] for c in st["channels"]]), "mid": r4([c[1] for c in st["channels"]]),
           "white": r4([c[2] for c in st["channels"]]), "luma": r4(st["luma"]), "band_edges": r4(st["edges"]),
           "chroma": dict((name, r4(b["mean"])) for name, b in zip(BANDS, st["bands"]))}
    if "skin" in st:
        out["skin"] = r4(st["skin"])
    return out


def gap(st, ref):
    """How far a measurement is from the reference: tone, the largest difference in luma's black, mid or white; chroma,
    the largest chroma mean difference over the bands (DI code values). Tone is luma's, not each channel's: a cast is
    chroma, and REF COLOR moves chroma with luma kept, so the two do not count one difference twice. (Each channel's
    black, mid and white still differ where the pictures' colors do: two pictures of different colors pooled have
    the bluer one's whites in blue's 98th percentile and the warmer one's in red's.)"""
    if not (st.get("ok") and ref.get("ok")):
        return None
    tone = max(abs(a - b) for a, b in zip(st["luma"], ref["luma"]))
    color = max(math.hypot(a["mean"][0] - b["mean"][0], a["mean"][1] - b["mean"][1])
                for a, b in zip(st["bands"], ref["bands"]))
    out = {"tone": round(tone, 4), "chroma": round(color, 4)}
    if "skin" in st and "skin" in ref:
        out["skin"] = round(math.hypot(st["skin"][0] - ref["skin"][0], st["skin"][1] - ref["skin"][1]), 4)
    return out


# ------------------------------------------------------------------ REF TONE

def tone_fit(clip, ref):
    """{"curves": three (x0, x1, x2, y0, y1, y2, m0, m1, m2), "capped": channels whose move was held}: each channel's
    black, mid and white taken to the reference's, held to MAX_MOVE and SLOPES."""
    curves, capped = [], []
    for k in range(3):
        x = list(clip["channels"][k])
        y = list(ref["channels"][k])
        held = False
        x[1] = max(x[1], x[0] + 1e-3)
        x[2] = max(x[2], x[1] + 1e-3)
        for i in range(3):
            move = y[i] - x[i]
            if abs(move) > MAX_MOVE:
                y[i] = x[i] + math.copysign(MAX_MOVE, move)
                held = True
        d0 = (y[1] - y[0]) / (x[1] - x[0])
        d1 = (y[2] - y[1]) / (x[2] - x[1])
        c0, c1 = min(SLOPES[1], max(SLOPES[0], d0)), min(SLOPES[1], max(SLOPES[0], d1))
        if c0 != d0 or c1 != d1:
            held = True
            y[0] = y[1] - c0 * (x[1] - x[0])  # the mid stays where the reference has it
            y[2] = y[1] + c1 * (x[2] - x[1])
        m1 = 2.0 * c0 * c1 / (c0 + c1)
        curves.append((x[0], x[1], x[2], y[0], y[1], y[2], c0, m1, c1))
        if held:
            capped.append("rgb"[k])
    return {"curves": curves, "capped": capped}


def _curve(x, k):
    x0, x1, x2, y0, y1, y2, m0, m1, m2 = k
    if x <= x0:
        return y0 + m0 * (x - x0)
    if x >= x2:
        return y2 + m2 * (x - x2)
    if x < x1:
        xa, xb, ya, yb, ma, mb = x0, x1, y0, y1, m0, m1
    else:
        xa, xb, ya, yb, ma, mb = x1, x2, y1, y2, m1, m2
    h = xb - xa
    t = (x - xa) / h
    t2 = t * t
    t3 = t2 * t
    return ((2.0 * t3 - 3.0 * t2 + 1.0) * ya + (t3 - 2.0 * t2 + t) * h * ma + (3.0 * t2 - 2.0 * t3) * yb
            + (t3 - t2) * h * mb)


def tone_python(rgb, fit, strength=1.0):
    out = [_curve(c, k) for c, k in zip(rgb, fit["curves"])]
    if strength == 1.0:
        return out
    return [a + (b - a) * strength for a, b in zip(rgb, out)]


CURVE = """__DEVICE__ float curve(float x, float x0, float x1, float x2, float y0, float y1, float y2, float m0, float m1,
                         float m2)
{
    if (x <= x0) return y0 + m0 * (x - x0);
    if (x >= x2) return y2 + m2 * (x - x2);
    float xa = x0, xb = x1, ya = y0, yb = y1, ma = m0, mb = m1;
    if (x >= x1) { xa = x1; xb = x2; ya = y1; yb = y2; ma = m1; mb = m2; }
    float h = xb - xa;
    float t = (x - xa) / h;
    float t2 = t * t;
    float t3 = t2 * t;
    return (2.0f * t3 - 3.0f * t2 + 1.0f) * ya + (t3 - 2.0f * t2 + t) * h * ma + (3.0f * t2 - 2.0f * t3) * yb
           + (t3 - t2) * h * mb;
}
"""


FIT_LINE = "// Fit: "


def _fit_line(kind, fit, strength):
    """The node's numbers as one line of JSON in its header, which read_fit reads back (the tests' stand-in
    Resolve, and anything that needs the match a clip carries)."""
    keep = dict((k, v) for k, v in fit.items() if k != "capped")
    return FIT_LINE + json.dumps({"node": kind, "strength": strength, "fit": keep}, separators=(",", ":"))


def read_fit(text):
    """(node "tone" or "color", its fit, its strength) from a REF TONE or REF COLOR DCTL's text; None if it has none."""
    for line in text.splitlines():
        if line.startswith(FIT_LINE):
            data = json.loads(line[len(FIT_LINE):])
            return data["node"], data["fit"], data["strength"]
    return None


def _about(about):
    return "; ".join(about) if isinstance(about, (list, tuple)) else str(about)


def tone_dctl(fit, strength, about):
    """(file name under NOLGIA Grade, DCTL text) of REF TONE. about: the reference pictures, in words."""
    calls = []
    said = []
    for name, src, k in zip("rgb", ("p_R", "p_G", "p_B"), fit["curves"]):
        calls.append("    float %s = curve(%s, %s);\n" % (name, src, ", ".join(dctl.f(v) for v in k)))
        said.append("%s: black %s to %s, mid %s to %s, white %s to %s" % (
            name.upper(), _num(k[0]), _num(k[3]), _num(k[1]), _num(k[4]), _num(k[2]), _num(k[5])))
    body = CURVE + """
__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, float p_R, float p_G, float p_B)
{
""" + "".join(calls) + """    float s = %s;
    return make_float3(p_R + (r - p_R) * s, p_G + (g - p_G) * s, p_B + (b - p_B) * s);
}
""" % dctl.f(strength)
    settings = "%s; strength %d%%; reference: %s\n%s" % ("; ".join(said), round(strength * 100), _about(about),
                                                         _fit_line("tone", fit, strength))
    return _file("Ref tone", "The clip's black, mid and white per channel taken to the reference pictures', in "
                 "DaVinci Wide Gamut / Intermediate (NOLGIA reference match).", settings, body)


# ------------------------------------------------------------------ REF COLOR

def color_fit(clip, ref):
    """{"edges", "bands": per band (a, b, c) symmetric map, clip mean (u, v), reference mean (u, v), "skin": None or
    (clip skin u, v after the map, its luma, the pull u, v), "capped": bands held}: fitted on the clip as REF TONE
    leaves it (measured with the reference's band edges)."""
    bands, capped = [], []
    for name, c, r in zip(BANDS, clip["bands"], ref["bands"]):
        if c["share"] < MIN_SHARE or r["share"] < MIN_SHARE:
            bands.append(((1.0, 0.0, 1.0), (0.0, 0.0), (0.0, 0.0)))
            continue
        src = (c["cov"][0] + REG, c["cov"][1], c["cov"][2] + REG)
        dst = (r["cov"][0] + REG, r["cov"][1], r["cov"][2] + REG)
        a = _mkl(src, dst)
        held = _clamp_gains(a, GAINS[0], GAINS[1])
        shift = (r["mean"][0] - c["mean"][0], r["mean"][1] - c["mean"][1])
        size = math.hypot(*shift)
        target = r["mean"]
        if size > MAX_SHIFT:
            target = [c["mean"][0] + shift[0] * MAX_SHIFT / size, c["mean"][1] + shift[1] * MAX_SHIFT / size]
        if max(abs(x - y) for x, y in zip(held, a)) > 1e-9 or size > MAX_SHIFT:
            capped.append(name)
        bands.append((held, tuple(c["mean"]), tuple(target)))
    fit = {"edges": tuple(clip["edges"]), "bands": bands, "skin": None, "capped": capped}
    if "skin" in clip and "skin" in ref:
        y = clip["skin_y"]
        mapped = _map_chroma(clip["skin"][0], clip["skin"][1], y, fit)
        pull = (ref["skin"][0] - mapped[0], ref["skin"][1] - mapped[1])
        size = math.hypot(*pull)
        if size > SKIN_MAX:
            pull = (pull[0] * SKIN_MAX / size, pull[1] * SKIN_MAX / size)
            capped.append("skin")
        fit["skin"] = (mapped[0], mapped[1], y, pull[0], pull[1])
    return fit


def _map_chroma(u, v, y, fit):
    ws = weights(y, fit["edges"])
    nu = nv = 0.0
    for w, (a, m, t) in zip(ws, fit["bands"]):
        du, dv = u - m[0], v - m[1]
        nu += w * (a[0] * du + a[1] * dv + t[0])
        nv += w * (a[1] * du + a[2] * dv + t[1])
    return nu, nv


def color_python(rgb, fit, strength=1.0):
    r, g, b = rgb
    y = luma(rgb)
    nu, nv = _map_chroma(b - y, r - y, y, fit)
    if fit["skin"] is not None:
        su, sv, sy, pu, pv = fit["skin"]
        k = math.exp(-((nu - su) ** 2 + (nv - sv) ** 2) / (2.0 * SKIN_SIGMA ** 2)
                     - (y - sy) ** 2 / (2.0 * SKIN_SIGMA_Y ** 2))
        nu += pu * k
        nv += pv * k
    nr, nb = y + nv, y + nu
    out = [nr, (y - WR * nr - WB * nb) / WG, nb]
    if strength == 1.0:
        return out
    return [a + (c - a) * strength for a, c in zip(rgb, out)]


def color_dctl(fit, strength, about):
    """(file name under NOLGIA Grade, DCTL text) of REF COLOR."""
    e1, e2 = fit["edges"]
    h = max(1e-4, min(SOFT, (e2 - e1) / 3.0))
    lines, said = "", []
    for i, (name, (a, m, t)) in enumerate(zip(BANDS, fit["bands"])):
        lines += ("    du = u - %s; dv = v - %s;\n"
                  "    nu += w%d * (%s * du + %s * dv + %s);\n"
                  "    nv += w%d * (%s * du + %s * dv + %s);\n") % (
            dctl.f(m[0]), dctl.f(m[1]), i, dctl.f(a[0]), dctl.f(a[1]), dctl.f(t[0]),
            i, dctl.f(a[1]), dctl.f(a[2]), dctl.f(t[1]))
        said.append("%s: mean (%s, %s) to (%s, %s), map %s %s %s" % (
            name, _num(m[0]), _num(m[1]), _num(t[0]), _num(t[1]), _num(a[0]), _num(a[1]), _num(a[2])))
    skin = ""
    if fit["skin"] is not None:
        su, sv, sy, pu, pv = fit["skin"]
        skin = ("    float k = _expf(-((nu - %s) * (nu - %s) + (nv - %s) * (nv - %s)) / %s - (Y - %s) * (Y - %s) / %s);\n"
                "    nu += %s * k;\n    nv += %s * k;\n") % (
            dctl.f(su), dctl.f(su), dctl.f(sv), dctl.f(sv), dctl.f(2.0 * SKIN_SIGMA ** 2), dctl.f(sy), dctl.f(sy),
            dctl.f(2.0 * SKIN_SIGMA_Y ** 2), dctl.f(pu), dctl.f(pv))
        said.append("skin (%s, %s) at luma %s pulled by (%s, %s)" % (_num(su), _num(sv), _num(sy), _num(pu), _num(pv)))
    body = """__DEVICE__ float smooth(float t)
{
    t = _saturatef(t);
    return t * t * (3.0f - 2.0f * t);
}

__DEVICE__ float3 transform(int p_Width, int p_Height, int p_X, int p_Y, float p_R, float p_G, float p_B)
{
    float Y = %s * p_R + %s * p_G + %s * p_B;
    float u = p_B - Y;
    float v = p_R - Y;
    float w0 = 1.0f - smooth((Y - %s) / %s);
    float w2 = smooth((Y - %s) / %s);
    float w1 = _fmaxf(0.0f, 1.0f - w0 - w2);
    float du, dv, nu = 0.0f, nv = 0.0f;
""" % (dctl.f(WR), dctl.f(WG), dctl.f(WB), dctl.f(e1 - h), dctl.f(2.0 * h), dctl.f(e2 - h), dctl.f(2.0 * h)) \
        + lines + skin + """    float r = Y + nv;
    float b = Y + nu;
    float g = (Y - %s * r - %s * b) / %s;
    float s = %s;
    return make_float3(p_R + (r - p_R) * s, p_G + (g - p_G) * s, p_B + (b - p_B) * s);
}
""" % (dctl.f(WR), dctl.f(WB), dctl.f(WG), dctl.f(strength))
    settings = "bands at DI luma %s and %s; %s; strength %d%%; reference: %s\n%s" % (
        _num(e1), _num(e2), "; ".join(said), round(strength * 100), _about(about), _fit_line("color", fit, strength))
    return _file("Ref color", "The clip's chroma, its mean and spread in shadows, mids and highlights, taken to the "
                 "reference pictures', luma kept, in DaVinci Wide Gamut / Intermediate (NOLGIA reference match).",
                 settings, body)


# ------------------------------------------------------------------ the whole match

def fit(clip_grids, ref):
    """The match of a clip (its frames as the grade has them before REF TONE: DI grids) to the reference stats:
    {"tone", "color", "clip": the clip's stats, "toned": after REF TONE, "predicted": after both}."""
    clip = stats(clip_grids, edges=ref["edges"])
    if not clip.get("ok"):
        return {"ok": False, "why": clip.get("why"), "clip": clip}
    tone = tone_fit(clip, ref)
    toned_grids = [[tone_python(p, tone) for p in g] for g in clip_grids]
    toned = stats(toned_grids, edges=ref["edges"])
    color = color_fit(toned, ref)
    predicted = stats([[color_python(p, color) for p in g] for g in toned_grids], edges=ref["edges"])
    return {"ok": True, "tone": tone, "color": color, "clip": clip, "toned": toned, "predicted": predicted}


def match_python(rgb, result, strength=1.0):
    """Both nodes on one DI pixel, each mixed at the strength as its DCTL mixes."""
    return color_python(tone_python(rgb, result["tone"], strength), result["color"], strength)
