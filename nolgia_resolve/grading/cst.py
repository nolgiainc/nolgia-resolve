# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""DaVinci Resolve's own Color Space Transform (Resolve FX) as the grade's CST IN and CST OUT.

A colorist starts a grade with a Color Space Transform from the camera's color space and gamma to DaVinci
Wide Gamut / DaVinci Intermediate, works every other node there, and ends with a second one back to Rec.709.
The plugin writes both into its .drx (drx.Ofx). Each name below is the one Resolve keeps the choice under,
read from Resolve Studio 21.1.1's own exports and checked by rendering a chart through it in Resolve against
colour.py (the numbers are in the pull request that brought this in).
"""

from . import colour as C
from . import drx

PLUGIN = "com.blackmagicdesign.resolvefx.colorspacetransformv2"
RESOLVEFX_VERSION = "3.2"  # what Resolve Studio 21.1.1 writes for this plugin

DWG = "DWG_COLORSPACE"                # DaVinci Wide Gamut
DI = "DAV_INTER_OETF_GAMMA"           # DaVinci Intermediate
REC709 = "REC709_COLORSPACE"

# Tone mapping and gamut mapping, by the names Resolve keeps them under.
TONE_DAVINCI = "TM_DRT_V2"            # "DaVinci"
TONE_NONE = "TM_NONE"
GAMUT_NONE = "GM_NONE"
GAMUT_SAT_COMPRESSION = "GM_RCM_1"    # "Saturation Compression"

# camera id (colour.CAMERAS) -> (input color space, input gamma)
CAMERAS = {
    "slog3": ("SGAMUT3CINE_COLORSPACE", "SONY_SLOG3_GAMMA"),
    "logc3": ("ALEXA3_COLORSPACE", "LOGC_EI800_GAMMA"),
    "logc4": ("ARRI_LOGC4_COLORSPACE", "LOGC4_EI800_GAMMA"),
    "vlog": ("VLOG_COLORSPACE", "PANASONIC_VLOG_GAMMA"),
    "clog2": ("CANONLOG_COLORSPACE", "CANONLOG2_GAMMA"),
    "clog3": ("CANONLOG_COLORSPACE", "CANONLOG3_GAMMA"),
    "bmdfilm5": ("BMDVIDEOV5_COLORSPACE", "BMDFILMV5_GAMMA"),
    "applelog": ("REC2020_COLORSPACE", "APPLE_LOG_GAMMA"),
    "flog": ("REC2020_COLORSPACE", "FLOG_OETF_GAMMA"),
    "flog2": ("REC2020_COLORSPACE", "FLOG2_OETF_GAMMA"),
    "flog2c": ("FGAMUT_C_COLORSPACE", "FLOG2_OETF_GAMMA"),
    "dlog": ("DGAMUT_COLORSPACE", "DJI_DLOG_GAMMA"),
    "nlog": ("REC2020_COLORSPACE", "NLOG_OETF_GAMMA"),
}
# A Rec.709 clip comes in through the inverse of CST OUT: the same transform with input and output swapped.
REC709_IN = (REC709, "TWOPOINTFOUR_GAMMA")

# CST OUT's output gamma: the choice -> (Resolve's name, the label a person reads).
OUTPUT_GAMMAS = {
    "gamma 2.4": ("TWOPOINTFOUR_GAMMA", "Gamma 2.4"),
}


def node(label, in_space, in_gamma, out_space, out_gamma, tone=TONE_DAVINCI, gamut=GAMUT_NONE):
    """A node with a Color Space Transform on it. The settings not named here keep Resolve's defaults, as a
    Color Space Transform dragged onto a node has them."""
    return drx.Node(label, ofx=drx.Ofx(PLUGIN, {
        "inputColorSpace": in_space, "inputGamma": in_gamma,
        "outputColorSpace": out_space, "outputGamma": out_gamma,
        "tmType": tone, "gmType": gamut, "resolvefxVersion": RESOLVEFX_VERSION}))


def camera_label(camera):
    return "Rec.709, Gamma 2.4" if camera == "rec709" else C.CAMERAS[camera][0]


def cst_in(camera, label="CST IN"):
    space, gamma = REC709_IN if camera == "rec709" else CAMERAS[camera]
    return node(label, space, gamma, DWG, DI)


def cst_out(output_gamma="gamma 2.4", label="CST OUT"):
    return node(label, DWG, DI, REC709, OUTPUT_GAMMAS[output_gamma][0], gamut=GAMUT_SAT_COMPRESSION)
