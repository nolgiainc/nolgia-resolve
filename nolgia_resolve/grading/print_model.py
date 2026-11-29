# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""NOLGIA's own Kodak 2383 print model: a print look laid on a graded picture.

The job is the one a print look does on the LOOK node: the graded picture is
printed on Kodak VISION Color Print Film 2383 and the print is projected. The
picture's own channels, written as Cineon film log on Rec.709 primaries, are
the printing densities that expose the print, as a film recorder calibrated in
printing density would write them. There is no camera negative in this chain.

The stages, one function each below:
  E   the picture as printing densities: DWG/DI -> linear Rec.709 -> the CST's
      own gamut compress -> nothing below zero -> Cineon code -> 0.002 density
      a code;
  4   interimage on colour only (zero here: there is no negative);
  5   one neutral printer light, solved so scene 0.18 prints to PRINT_GREY_V
      above Dmin, plus a timing per layer in printer points;
  6   the print: one logistic in equivalent neutral density for all three
      layers, plus a named drift of the R and B layers against G;
  7   dye amounts: each layer's density becomes the amount of its own dye found
      in a visual neutral of that density under the lamp (a table solved once);
  8   the projection, spectral: a 5400 K lamp through the three dyes of
      Kodak's published chart, seen by the CIE 1931 observer, adapted to D65
      (CAT02), as linear Rec.709;
  9   the print's Dmax is the display's black;
  10  the dark-to-dim surround as a per-channel power;
  11  out: display code clipped to its range, then the exact inverse of CST OUT,
      so LOOK then CST OUT shows the print as modelled.
In and out: DaVinci Wide Gamut / DaVinci Intermediate, the LOOK node's space.

Where the numbers come from. The dyes' spectra are Kodak's published "Spectral
Dye Density Curves" chart (KODAK VISION Color Print Film 2383/3383, H-1-2383,
March 2022), digitised by NOLGIA. The observer is the CIE's. The Cineon
encoding, the printer point and the print curve's density range are Kodak's
published figures. Seven global numbers were set by measuring how DaVinci
Resolve's own 2383 film look behaves (its installed "Rec709 Kodak 2383 D65",
"the real look" below; what it set is marked MEASURED): the print curve's
slope (PRINT_K), the surround power (SURROUND_V), the printer light's grey
(PRINT_GREY_V) and the four numbers of the drift (DRIFT_K, DRIFT_X0), each
inside the range the published sources allow; the per-channel surround and the
clipped output were chosen the same way, by comparing with that look. Nothing
is set per colour, and no table or value of that look is stored here.

Plain Python, standard library only (Resolve's own Python has no numpy). A
study in numpy made this model (NOLGIA's print-model study of 2026-11-29,
round 3); tests/test_print_model.py holds its values and checks this module
against them.
"""

import math

from . import colour as C

# ---------------------------------------------------------------- spectral data, 360 to 750 nm every 5 nm
# The dye chart ends at 750 nm and the CIE table starts at 360 nm: the model uses the 79 wavelengths both have.
WAVELENGTHS = tuple(360.0 + 5.0 * i for i in range(79))

# Kodak VISION Color Print Film 2383/3383, Kodak publication H-1-2383 (March 2022), the chart "Spectral Dye Density
# Curves" (F010_0294AC), digitised by NOLGIA from the data sheet's raster chart: axes from the chart's own tick marks,
# each curve traced column by column, resampled to 5 nm (1.6 nm and 0.0046 D per chart pixel; in 420 to 700 nm the
# chart's own visual neutral lies a constant 0.079 D, sd 0.015 D, above the sum of the three). Diffuse spectral
# density; Kodak normalised the three dyes to form a visual neutral of 1.0 for a xenon arc.
DYE_CYAN = (
    0.2594, 0.2647, 0.2717, 0.2788, 0.2868, 0.2927, 0.2916, 0.2934, 0.2846, 0.2703,
    0.2514, 0.2263, 0.1984, 0.1704, 0.1424, 0.1186, 0.0973, 0.0779, 0.0686, 0.0563,
    0.0471, 0.0404, 0.0358, 0.0331, 0.0310, 0.0310, 0.0310, 0.0310, 0.0264, 0.0339,
    0.0381, 0.0428, 0.0506, 0.0595, 0.0717, 0.0862, 0.1045, 0.1268, 0.1514, 0.1792,
    0.2121, 0.2507, 0.2910, 0.3364, 0.3909, 0.4380, 0.4963, 0.5569, 0.6175, 0.6782,
    0.7388, 0.7964, 0.8526, 0.9070, 0.9532, 0.9926, 1.0243, 1.0517, 1.0712, 1.0826,
    1.0879, 1.0861, 1.0781, 1.0609, 1.0374, 1.0060, 0.9669, 0.9222, 0.8731, 0.8192,
    0.7633, 0.7050, 0.6468, 0.5901, 0.5304, 0.4753, 0.4229, 0.3735, 0.3670,
)
DYE_MAGENTA = (
    0.0588, 0.0512, 0.0450, 0.0405, 0.0401, 0.0403, 0.0449, 0.0515, 0.0585, 0.0655,
    0.0710, 0.0746, 0.0797, 0.0889, 0.0947, 0.0852, 0.0729, 0.0748, 0.0753, 0.0893,
    0.1088, 0.1339, 0.1665, 0.2062, 0.2524, 0.3073, 0.3863, 0.4351, 0.5082, 0.5816,
    0.6511, 0.7081, 0.7562, 0.7996, 0.8331, 0.8618, 0.8779, 0.8762, 0.8572, 0.8230,
    0.7693, 0.6990, 0.6181, 0.5325, 0.4475, 0.3759, 0.3073, 0.2507, 0.2047, 0.1660,
    0.1357, 0.1122, 0.0614, 0.0663, 0.0315, 0.0128, 0.0128, 0.0128, 0.0213, 0.0128,
    0.0128, 0.0129, 0.0153, 0.0174, 0.0150, 0.0138, 0.0128, 0.0128, 0.0179, 0.0128,
    0.0128, 0.0110, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105,
)
DYE_YELLOW = (
    0.2334, 0.2101, 0.1929, 0.1924, 0.2067, 0.2340, 0.2758, 0.3265, 0.3833, 0.4458,
    0.5107, 0.5779, 0.6453, 0.7021, 0.7522, 0.7839, 0.8045, 0.8137, 0.8087, 0.7935,
    0.7677, 0.7230, 0.6677, 0.6027, 0.5314, 0.4595, 0.3899, 0.3270, 0.2702, 0.2179,
    0.1757, 0.1411, 0.1127, 0.0899, 0.0744, 0.0621, 0.0536, 0.0476, 0.0429, 0.0382,
    0.0340, 0.0305, 0.0270, 0.0235, 0.0218, 0.0188, 0.0173, 0.0152, 0.0179, 0.0128,
    0.0128, 0.0128, 0.0128, 0.0128, 0.0128, 0.0128, 0.0128, 0.0128, 0.0213, 0.0128,
    0.0128, 0.0129, 0.0153, 0.0174, 0.0150, 0.0138, 0.0128, 0.0128, 0.0179, 0.0128,
    0.0128, 0.0110, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105, 0.0105,
)

# The CIE 1931 2 degree standard observer, the CIE 018:2019 data table (files.cie.co.at, CIE_xyz_1931_2deg.csv).
CIE1931_X = (
    0.0001299, 0.0002321, 0.0004149, 0.0007416, 0.001368, 0.002236, 0.004243, 0.00765,
    0.01431, 0.02319, 0.04351, 0.07763, 0.13438, 0.21477, 0.2839, 0.3285,
    0.34828, 0.34806, 0.3362, 0.3187, 0.2908, 0.2511, 0.19536, 0.1421,
    0.09564, 0.05795001, 0.03201, 0.0147, 0.0049, 0.0024, 0.0093, 0.0291,
    0.06327, 0.1096, 0.1655, 0.2257499, 0.2904, 0.3597, 0.4334499, 0.5120501,
    0.5945, 0.6784, 0.7621, 0.8425, 0.9163, 0.9786, 1.0263, 1.0567,
    1.0622, 1.0456, 1.0026, 0.9384, 0.8544499, 0.7514, 0.6424, 0.5419,
    0.4479, 0.3608, 0.2835, 0.2187, 0.1649, 0.1212, 0.0874, 0.0636,
    0.04677, 0.0329, 0.0227, 0.01584, 0.01135916, 0.008110916, 0.005790346, 0.004109457,
    0.002899327, 0.00204919, 0.001439971, 0.0009999493, 0.0006900786, 0.0004760213, 0.0003323011,
)
CIE1931_Y = (
    3.917e-06, 6.965e-06, 1.239e-05, 2.202e-05, 3.9e-05, 6.4e-05, 0.00012, 0.000217,
    0.000396, 0.00064, 0.00121, 0.00218, 0.004, 0.0073, 0.0116, 0.01684,
    0.023, 0.0298, 0.038, 0.048, 0.06, 0.0739, 0.09098, 0.1126,
    0.13902, 0.1693, 0.20802, 0.2586, 0.323, 0.4073, 0.503, 0.6082,
    0.71, 0.7932, 0.862, 0.9148501, 0.954, 0.9803, 0.9949501, 1.0,
    0.995, 0.9786, 0.952, 0.9154, 0.87, 0.8163, 0.757, 0.6949,
    0.631, 0.5668, 0.503, 0.4412, 0.381, 0.321, 0.265, 0.217,
    0.175, 0.1382, 0.107, 0.0816, 0.061, 0.04458, 0.032, 0.0232,
    0.017, 0.01192, 0.00821, 0.005723, 0.004102, 0.002929, 0.002091, 0.001484,
    0.001047, 0.00074, 0.00052, 0.0003611, 0.0002492, 0.0001719, 0.00012,
)
CIE1931_Z = (
    0.0006061, 0.001086, 0.001946, 0.003486, 0.006450001, 0.01054999, 0.02005001, 0.03621,
    0.06785001, 0.1102, 0.2074, 0.3713, 0.6456, 1.0390501, 1.3856, 1.62296,
    1.74706, 1.7826, 1.77211, 1.7441, 1.6692, 1.5281, 1.28764, 1.0419,
    0.8129501, 0.6162, 0.46518, 0.3533, 0.272, 0.2123, 0.1582, 0.1117,
    0.07824999, 0.05725001, 0.04216, 0.02984, 0.0203, 0.0134, 0.008749999, 0.005749999,
    0.0039, 0.002749999, 0.0021, 0.0018, 0.001650001, 0.0014, 0.0011, 0.001,
    0.0008, 0.0006, 0.00034, 0.00024, 0.00019, 0.0001, 4.999999e-05, 3e-05,
    2e-05, 1e-05, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
    0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
)

# The lamp: a blackbody at LAMP_KELVIN by Planck's law (relative spectral radiance): 5400 K is the projection standard
# Kodak's Cineon papers give (Kennel and Snider, Kodak, "Gray-Scale Transformations of Digital Film Data for Display,
# Conversion, and Film Recording", SMPTE Journal, December 1993). A blackbody, not a measured xenon lamp.
LAMP_KELVIN = 5400.0
PLANCK_C2 = 1.4388e-2  # the second radiation constant, m K


def planck(kelvin, nm):
    lam = nm * 1e-9
    return 1.0 / (lam ** 5 * (math.exp(PLANCK_C2 / (lam * kelvin)) - 1.0))


LAMP = tuple(planck(LAMP_KELVIN, nm) for nm in WAVELENGTHS)

# ---------------------------------------------------------------- the model's numbers
# E, the encoding: Kodak's Cineon printing-density encoding, black at code 95, white (scene 1.0) at 685, 300 codes a
# decade (the plugin's own colour.cineon_encode), 0.002 printing density a code (Kennel and Snider 1993, above: the
# Cineon codes, negative gamma 0.6). It is the input DaVinci Resolve's own film looks take.
CINEON_D_PER_CODE = 0.002
# 4, interimage on colour only: zero. It stood for a camera negative's interlayer effects, and this chain has no
# negative; no source gives the print stock a value of its own.
INTERIMAGE = 0.0
# 5, printer lights: one neutral light that prints scene 0.18 to this visual density above Dmin. Kodak's aim (LAD for
# KODAK VISION Color Print Film, H-61B) prints to a visual density of 1.0 over a Dmin of about 0.05; set at 0.98,
# inside the sources' 0.95 to 1.0, by the measured grey of the real look (MEASURED).
PRINT_GREY_V = 0.98
PRINTER_POINT = 0.025  # log exposure per printer point, the lab's timing step (Kodak, H-61B)
# 6, the print curve: V = Dvmax / (1 + exp(-k (P - x0))) in visual-neutral-equivalent density above Dmin, one curve for
# the three layers (a logistic fitted to Kodak's H-1-2383 characteristic curves gives k 4.1 to 4.6 per layer and a
# density range of 4.1). k 4.6 is the top of that range, set with SURROUND_V by the real look's grey-scale contrast
# and black (MEASURED).
PRINT_K = 4.6
PRINT_DVMAX = 4.1
# The named drift: offsets of the slope k and of the centre x0 (log exposure) of the R and B layers against G, order
# (R, G, B). Zero is Kodak's neutral grey scale. Four numbers, least squares on the real look's grey-scale colour only
# (R-G and B-G from -6 to +4 stops), rounded: cool shadows and mids, warm highlights (MEASURED).
DRIFT_K = (0.13, 0.0, -0.55)
DRIFT_X0 = (-0.02, 0.0, 0.05)
# 7, the dye amounts table: NEUTRAL_ROWS densities from 0 to Dvmax + NEUTRAL_HEADROOM, each solved by Newton on
# log XYZ to NEUTRAL_TOLERANCE in at most NEUTRAL_STEPS steps.
NEUTRAL_ROWS = 881
NEUTRAL_HEADROOM = 0.3
NEUTRAL_TOLERANCE = 1e-10
NEUTRAL_STEPS = 60
# 10, the surround: a print made for a dark theatre seen on a dim display, as display ** v per channel. v 0.83 is the
# top of the 0.70 to 0.83 the sources give (ITU-R BT.2390-11: SDR about 1.2 end to end against 1.6 to 1.8 for movies;
# the W3C PNG gamma tutorial: dark 1.5, dim 1.25), set by the real look's grey; the per-channel form (which lowers
# saturation as it lowers contrast) was chosen by comparing with the real look (MEASURED).
SURROUND_V = 0.83

NEUTRAL_TIMING = (0.0, 0.0, 0.0)  # printer points per layer (R, G, B): the neutral aim

LN10 = math.log(10.0)
M_XYZ_TO_709 = C.mat_inv(C.npm(*C.GAMUTS["rec709"]))


# ---------------------------------------------------------------- stages
def encode(rgb_di):
    """E. DWG/DI -> printing densities (R, G, B): the picture as Cineon film log on Rec.709 primaries, exactly as a
    print look takes it (the CST's gamut compress, nothing below zero, Cineon), 0.002 density a code."""
    lin = C.gamut_compress(C.mat_vec(C.DWG_TO_709, [C.di_decode(c) for c in rgb_di]))
    return [C.cineon_encode(max(v, 0.0)) * 1023.0 * CINEON_D_PER_CODE for v in lin]


def interimage(d):
    """4. D_i += k (D_i - mean D): zero on greys."""
    if not INTERIMAGE:
        return d
    m = (d[0] + d[1] + d[2]) / 3.0
    return [v + INTERIMAGE * (v - m) for v in d]


def grey_density():
    """The G printing density of scene 0.18 grey."""
    grey = [C.di_encode(c) for c in C.mat_vec(C.REC709_TO_DWG, [0.18, 0.18, 0.18])]
    return interimage(encode(grey))[1]


def printer_light():
    """5. The one neutral printer light L (log E) that prints scene 0.18 to PRINT_GREY_V above Dmin."""
    v = PRINT_GREY_V
    return math.log(v / (PRINT_DVMAX - v)) / PRINT_K + grey_density()


def print_curve(pe):
    """6. Print exposures (R, G, B, log E) -> equivalent neutral densities above Dmin, with the drift."""
    out = []
    for i in range(3):
        z = -(PRINT_K + DRIFT_K[i]) * (pe[i] - DRIFT_X0[i])
        out.append(0.0 if z > 700.0 else PRINT_DVMAX / (1.0 + math.exp(z)))
    return out


def _solve3(m, v):
    inv = C.mat_inv(m)
    return C.mat_vec(inv, v)


def _white():
    """The lamp's white (XYZ, no dye)."""
    return [sum(LAMP[w] * cmf[w] for w in range(len(WAVELENGTHS))) for cmf in (CIE1931_X, CIE1931_Y, CIE1931_Z)]


_TABLE = []


def neutral_table():
    """7. N_j(V): the dye amounts (cyan, magenta, yellow, in the units of Kodak's chart) that form a visual neutral of
    density V under the lamp, for NEUTRAL_ROWS values of V; solved once by Newton on log XYZ (three equations, three
    unknowns), each row starting from the one before."""
    if _TABLE:
        return _TABLE[0]
    eps = list(zip(DYE_CYAN, DYE_MAGENTA, DYE_YELLOW))
    cmf = list(zip(CIE1931_X, CIE1931_Y, CIE1931_Z))
    white = _white()
    top = PRINT_DVMAX + NEUTRAL_HEADROOM
    step = top / (NEUTRAL_ROWS - 1)
    vs = [i * step for i in range(NEUTRAL_ROWS)]
    vs[-1] = top
    rows = []
    a = [0.0, 0.0, 0.0]
    for v in vs:
        target = [math.log10(w) - v for w in white]
        for _ in range(NEUTRAL_STEPS):
            xyz = [0.0, 0.0, 0.0]
            jac = [[0.0] * 3 for _ in range(3)]
            for lamp, e, c in zip(LAMP, eps, cmf):
                t = lamp * 10.0 ** -(e[0] * a[0] + e[1] * a[1] + e[2] * a[2])
                for k in range(3):
                    wk = t * c[k]
                    xyz[k] += wk
                    for j in range(3):
                        jac[k][j] += wk * e[j]
            r = [math.log10(xyz[k]) - target[k] for k in range(3)]
            if max(abs(x) for x in r) < NEUTRAL_TOLERANCE:
                break
            jac = [[-jac[k][j] / xyz[k] for j in range(3)] for k in range(3)]  # d log10 XYZ_k / d a_j
            d = _solve3(jac, r)
            a = [a[j] - d[j] for j in range(3)]
        rows.append(tuple(a))
    _TABLE.append((vs, rows, step))
    return _TABLE[0]


def dye_amounts(vd):
    """7. a_j = N_j(V_j): each layer's density becomes the amount of its own dye in a visual neutral of that density
    (R layer -> cyan, G -> magenta, B -> yellow), linear between the table's rows."""
    vs, rows, step = neutral_table()
    last = len(vs) - 1
    out = []
    for j in range(3):
        x = vd[j]
        if x <= vs[0]:
            out.append(rows[0][j])
            continue
        if x >= vs[last]:
            out.append(rows[last][j])
            continue
        i = min(max(int(x / step), 0), last - 1)
        while i > 0 and vs[i] > x:
            i -= 1
        while i < last - 1 and vs[i + 1] <= x:
            i += 1
        f0, f1 = rows[i][j], rows[i + 1][j]
        out.append((f1 - f0) / (vs[i + 1] - vs[i]) * (x - vs[i]) + f0)
    return out


_PROJECTION = []


def projection_weights():
    """8. Per wavelength: ln 10 times each dye's density, and the lamp times the observer taken all the way to linear
    Rec.709 (CAT02 from the lamp white to D65, white Y = 1), so the projection is one sum per point."""
    if _PROJECTION:
        return _PROJECTION[0]
    white = _white()
    s = sum(white)
    m = C.mat_mul(M_XYZ_TO_709, C.cat((white[0] / s, white[1] / s), C.D65))
    tot = [[m[i][k] / white[1] for k in range(3)] for i in range(3)]
    rows = []
    for w in range(len(WAVELENGTHS)):
        lc = (LAMP[w] * CIE1931_X[w], LAMP[w] * CIE1931_Y[w], LAMP[w] * CIE1931_Z[w])
        rgb = [tot[i][0] * lc[0] + tot[i][1] * lc[1] + tot[i][2] * lc[2] for i in range(3)]
        rows.append((LN10 * DYE_CYAN[w], LN10 * DYE_MAGENTA[w], LN10 * DYE_YELLOW[w], rgb[0], rgb[1], rgb[2]))
    _PROJECTION.append(tuple(rows))
    return _PROJECTION[0]


def project(a):
    """8. Dye amounts (cyan, magenta, yellow) -> linear Rec.709 of the projected print: T = lamp 10^-(sum a_j eps_j),
    XYZ = sum T cmf, adapted to D65."""
    a0, a1, a2 = a
    exp = math.exp
    r = g = b = 0.0
    for e0, e1, e2, wr, wg, wb in projection_weights():
        t = exp(-(a0 * e0 + a1 * e1 + a2 * e2))
        r += wr * t
        g += wg * t
        b += wb * t
    return [r, g, b]


BLACK = 10.0 ** -PRINT_DVMAX


def black(rgb):
    """9. (RGB - Tb) / (1 - Tb), Tb = 10^-Dvmax: the print's Dmax is the display's black."""
    return [(c - BLACK) / (1.0 - BLACK) for c in rgb]


def surround(rgb):
    """10. display ** SURROUND_V per channel (the sign kept)."""
    return [math.copysign(abs(c) ** SURROUND_V, c) for c in rgb]


def out(rgb):
    """11. Display linear -> display code clipped to its range -> DWG/DI by the exact inverse of CST OUT."""
    return C.display_to_dwg([min(max(c, 0.0), C.DISPLAY_MAX) ** (1.0 / 2.4) for c in rgb])


# ---------------------------------------------------------------- the whole model
class Print(object):
    """The 2383 print with a timing (printer points per layer, R G B; more light on a layer is more of its dye, so
    less of its colour)."""

    def __init__(self, timing=NEUTRAL_TIMING):
        self.timing = tuple(float(t) for t in timing)
        self._light = None

    def lights(self):
        if self._light is None:
            light = printer_light()
            self._light = [light + t * PRINTER_POINT for t in self.timing]
        return self._light

    def render_display(self, rgb_di):
        """DWG/DI -> the projected print as Rec.709 display linear light, after the surround (before stage 11)."""
        lights = self.lights()
        d = interimage(encode(rgb_di))
        vd = print_curve([lights[i] - d[i] for i in range(3)])
        return surround(black(project(dye_amounts(vd))))

    def __call__(self, rgb_di):
        """The look: DWG/DI -> DWG/DI."""
        return out(self.render_display(rgb_di))


def print_look(timing=NEUTRAL_TIMING):
    """The print as a look function (DWG/DI -> DWG/DI)."""
    return Print(timing)
