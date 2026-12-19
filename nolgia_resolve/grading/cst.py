# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""DaVinci Resolve's own Color Space Transform (Resolve FX) as the grade's CST IN and CST OUT.

A colorist starts a grade with a Color Space Transform from the camera's color space and gamma to DaVinci
Wide Gamut / DaVinci Intermediate, works every other node there, and ends with a second one back to Rec.709.
The plugin writes both into its .drx (drx.Ofx). Each name below is the one Resolve keeps the choice under,
read from Resolve Studio 21.1.1 and checked by rendering a chart through it in Resolve against colour.py and
Resolve's own color management; docs/resolve-fx.md has the names and the numbers.
"""

import sys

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
    "clog2": ("CANONLOG2_COLORSPACE", "CANONLOG2_GAMMA"),  # Cinema Gamut (CANONLOG_ and CANONLOG3_ are not it)
    "clog3": ("CANONLOG2_COLORSPACE", "CANONLOG3_GAMMA"),
    "bmdfilm5": ("BMDPOCKET4KFILM_COLORSPACE", "BMDFILMV5_GAMMA"),  # Blackmagic Wide Gamut Gen 4/5
    # Apple Log's primaries are Rec.2020's. APPLE_WG_COLORSPACE gives another picture (up to 96 levels in 8 bits on
    # the test chart), not the one Resolve's own color management gives Apple Log.
    "applelog": ("REC2020_COLORSPACE", "APPLE_LOG_GAMMA"),
    "flog": ("REC2020_COLORSPACE", "FLOG_OETF_GAMMA"),
    "flog2": ("REC2020_COLORSPACE", "FLOG2_OETF_GAMMA"),
    "flog2c": ("FGAMUT_C_COLORSPACE", "FLOG2_OETF_GAMMA"),
    "dlog": ("DGAMUT_COLORSPACE", "DJI_DLOG_GAMMA"),
    "nlog": ("REC2020_COLORSPACE", "NLOG_OETF_GAMMA"),
    "slog3sg3": ("SGAMUT3_COLORSPACE", "SONY_SLOG3_GAMMA"),  # S-Gamut3, not S-Gamut3.Cine (NOL-2868)
    "log3g10": ("RWG_COLORSPACE", "RED_LOG3G10_GAMMA"),  # REDWideGamutRGB / Log3G10 (NOL-2868)
}
# A Rec.709 clip comes in through the inverse of CST OUT: the same transform with input and output swapped.
REC709_IN = (REC709, "TWOPOINTFOUR_GAMMA")

# Resolve's own color management tone maps through a working luminance: 1000 nits in a Custom project (HDR 1000).
# Its DaVinci output transform is this plugin with DaVinci tone mapping from 1000 nits and the forward OOTF: CST OUT
# written so gives the very picture Resolve's own color management gives (0.00 levels apart on the test chart).
WORKING_NITS = 1000.0

# CST OUT's output gamma: the choice -> (Resolve's name, the label a person reads, the gamma it encodes with).
# Rec.709-A is the output gamma DaVinci Resolve offers for a Mac: the same light as Gamma 2.4, encoded with gamma
# 1.961 (colour.REC709A_GAMMA, measured in Resolve 21.1.1). A colorist who tested the plugin picks it on macOS and
# Gamma 2.4 on Windows, so the default follows the system DaVinci Resolve runs on (default_output_gamma).
OUTPUT_GAMMAS = {
    "gamma 2.4": ("TWOPOINTFOUR_GAMMA", "Gamma 2.4", 2.4),
    "rec709-a": ("REC709_APPLE_GAMMA", "Rec.709-A", C.REC709A_GAMMA),
}
# A person's or an agent's word for one -> its key ("auto": by the system). Compared without case, spaces or
# punctuation, so "Rec.709-A", "rec709-a" and "rec709_a" (action fx's name) are one.
GAMMA_WORDS = {"auto": "auto", "automatic": "auto", "default": "auto", "system": "auto", "os": "auto",
               "gamma24": "gamma 2.4", "24": "gamma 2.4", "g24": "gamma 2.4", "twopointfourgamma": "gamma 2.4",
               "rec709a": "rec709-a", "rec709applegamma": "rec709-a", "709a": "rec709-a"}


def node(label, in_space, in_gamma, out_space, out_gamma, tone=TONE_DAVINCI, gamut=GAMUT_NONE, **more):
    """A node with a Color Space Transform on it. The settings not named here keep Resolve's defaults, as a
    Color Space Transform dragged onto a node has them."""
    params = {"inputColorSpace": in_space, "inputGamma": in_gamma, "outputColorSpace": out_space,
              "outputGamma": out_gamma, "tmType": tone, "gmType": gamut, "resolvefxVersion": RESOLVEFX_VERSION}
    params.update(more)
    return drx.Node(label, ofx=drx.Ofx(PLUGIN, params))


def camera_label(camera):
    return "Rec.709, Gamma 2.4" if camera == "rec709" else C.CAMERAS[camera][0]


def cst_in(camera, label="CST IN"):
    """The camera's color space and gamma to DaVinci Wide Gamut / Intermediate, DaVinci tone mapping into the working
    luminance. A Rec.709 clip comes in through CST OUT's exact inverse (the inverse OOTF), so an untouched grade
    gives it back."""
    if camera == "rec709":
        space, gamma = REC709_IN
        return node(label, space, gamma, DWG, DI, doInvOOTF=True, isDstLumMaxCustomEnabled=True,
                    dstLumMax=WORKING_NITS)
    space, gamma = CAMERAS[camera]
    return node(label, space, gamma, DWG, DI, isDstLumMaxCustomEnabled=True, dstLumMax=WORKING_NITS)


def cst_out(output_gamma="gamma 2.4", label="CST OUT"):
    """DaVinci Wide Gamut / Intermediate to Rec.709, as Resolve's own color management renders it: DaVinci tone
    mapping from the working luminance, the forward OOTF, no gamut mapping; output_gamma a key of OUTPUT_GAMMAS."""
    return node(label, DWG, DI, REC709, OUTPUT_GAMMAS[output_gamma][0], doFwdOOTF=True,
                isSrcLumMaxCustomEnabled=True, srcLumMax=WORKING_NITS)


def running_on():
    """sys.platform of the Python DaVinci Resolve runs the plugin in, which is the system Resolve runs on."""
    return sys.platform


def system_name(platform=None):
    platform = running_on() if platform is None else platform
    if platform == "darwin":
        return "macOS"
    if platform.startswith("win") or platform == "cygwin":
        return "Windows"
    if platform.startswith("linux"):
        return "Linux"
    return platform


def default_output_gamma(platform=None):
    """CST OUT's output gamma when none is asked for: Rec.709-A when DaVinci Resolve runs on macOS, Gamma 2.4 on
    Windows and Linux (and any other system)."""
    return "rec709-a" if (running_on() if platform is None else platform) == "darwin" else "gamma 2.4"


def gamma_choice(value):
    """A word for CST OUT's output gamma -> "auto", "gamma 2.4" or "rec709-a"; None when it is none of them. Nothing
    given is "auto"."""
    if value in (None, ""):
        return "auto"
    if not isinstance(value, str):
        return None
    return GAMMA_WORDS.get("".join(c for c in value.lower() if c.isalnum()))


def output_gamma(asked="auto", platform=None):
    """(the key CST OUT uses, why): the one asked for, else the default for the system DaVinci Resolve runs on."""
    if asked not in (None, "", "auto"):
        return asked, "asked"
    return default_output_gamma(platform), "the default on %s, where DaVinci Resolve runs" % system_name(platform)


def gamma_of_params(params):
    """The key of a Color Space Transform's output gamma (its parameters), or None when it is not one of ours."""
    name = (params or {}).get("outputGamma")
    return next((k for k, v in OUTPUT_GAMMAS.items() if v[0] == name), None)
