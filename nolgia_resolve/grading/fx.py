# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The Resolve FX (OFX) the grade's `fx` action puts on a node, by name, with their settings in plain values.

A Resolve FX goes on a node only through a .drx (drx.Ofx); each one here is mapped from the names Resolve keeps its
parameters and choices under, read from DaVinci Resolve Studio 21.1.1 and checked by rendering a chart through them
(docs/resolve-fx.md). A Resolve FX, a setting or a choice not mapped here is refused by name: its values have not
been read from Resolve, and a value written in the wrong field crashes Resolve on applying the .drx.
"""

from . import cst

# place -> what it does. cst_in and cst_out replace the grade's own node (its DCTL goes, so the picture is converted
# once); cst_in_and_out both, with NOLGIA's own settings; after puts a new node after the node with a given label.
PLACES = ("cst_in", "cst_out", "cst_in_and_out", "after")
MAX_LABEL = 32


def _key(text):
    return "".join(c for c in str(text).lower() if c.isalnum())


class Choice(object):
    """A choice parameter: our plain id -> (Resolve's name, the words a person reads)."""

    def __init__(self, items):
        self.items = items  # [(id, resolve name, words)]
        self.by_key = {}
        for plain, name, words in items:
            for alias in (plain, name, words):
                self.by_key[_key(alias)] = plain
        self.resolve = dict((plain, name) for plain, name, _ in items)
        self.words = dict((plain, words) for plain, _, words in items)
        self.plain = dict((name, plain) for plain, name, _ in items)

    def ids(self):
        return [plain for plain, _, _ in self.items]

    def find(self, value):
        return self.by_key.get(_key(value)) if isinstance(value, str) and value.strip() else None


# Each was rendered in Resolve 21.1.1 (docs/resolve-fx.md, "Color spaces and gammas").
COLOR_SPACES = Choice([
    ("davinci_wide_gamut", cst.DWG, "DaVinci Wide Gamut"),
    ("rec709", cst.REC709, "Rec.709"),
    ("rec2020", "REC2020_COLORSPACE", "Rec.2020"),
    ("sgamut3cine", "SGAMUT3CINE_COLORSPACE", "Sony S-Gamut3.Cine"),
    ("awg3", "ALEXA3_COLORSPACE", "ARRI Wide Gamut 3"),
    ("awg4", "ARRI_LOGC4_COLORSPACE", "ARRI Wide Gamut 4"),
    ("vgamut", "VLOG_COLORSPACE", "Panasonic V-Gamut"),
    ("cinema_gamut", "CANONLOG2_COLORSPACE", "Canon Cinema Gamut"),
    ("bmd_wide_gamut", "BMDPOCKET4KFILM_COLORSPACE", "Blackmagic Wide Gamut Gen 4/5"),
    ("fgamut_c", "FGAMUT_C_COLORSPACE", "Fujifilm F-Gamut C"),
    ("dgamut", "DGAMUT_COLORSPACE", "DJI D-Gamut"),
    ("sgamut3", "SGAMUT3_COLORSPACE", "Sony S-Gamut3"),
    ("rwg", "RWG_COLORSPACE", "REDWideGamutRGB"),
])
GAMMAS = Choice([
    ("davinci_intermediate", cst.DI, "DaVinci Intermediate"),
    ("gamma_2_4", "TWOPOINTFOUR_GAMMA", "Gamma 2.4"),
    ("rec709_a", "REC709_APPLE_GAMMA", "Rec.709-A"),
    ("slog3", "SONY_SLOG3_GAMMA", "Sony S-Log3"),
    ("logc3", "LOGC_EI800_GAMMA", "ARRI LogC3 (EI 800)"),
    ("logc4", "LOGC4_EI800_GAMMA", "ARRI LogC4"),
    ("vlog", "PANASONIC_VLOG_GAMMA", "Panasonic V-Log"),
    ("clog2", "CANONLOG2_GAMMA", "Canon Log 2"),
    ("clog3", "CANONLOG3_GAMMA", "Canon Log 3"),
    ("bmdfilm5", "BMDFILMV5_GAMMA", "Blackmagic Film Gen 5"),
    ("applelog", "APPLE_LOG_GAMMA", "Apple Log"),
    ("flog", "FLOG_OETF_GAMMA", "Fujifilm F-Log"),
    ("flog2", "FLOG2_OETF_GAMMA", "Fujifilm F-Log2"),
    ("dlog", "DJI_DLOG_GAMMA", "DJI D-Log"),
    ("nlog", "NLOG_OETF_GAMMA", "Nikon N-Log"),
    ("log3g10", "RED_LOG3G10_GAMMA", "RED Log3G10"),
])
TONE_MAPPING = Choice([("davinci", cst.TONE_DAVINCI, "DaVinci"), ("none", cst.TONE_NONE, "None")])
GAMUT_MAPPING = Choice([("none", cst.GAMUT_NONE, "None"),
                        ("saturation_compression", cst.GAMUT_SAT_COMPRESSION, "Saturation Compression")])
NITS = (1.0, 10000.0)

# setting -> (kind, what it takes, Resolve's parameters). A choice writes one text parameter; nits write the custom
# flag on and the number (a double); a flag writes a bool.
SETTINGS = {
    "input_color_space": ("choice", COLOR_SPACES, "inputColorSpace"),
    "input_gamma": ("choice", GAMMAS, "inputGamma"),
    "output_color_space": ("choice", COLOR_SPACES, "outputColorSpace"),
    "output_gamma": ("choice", GAMMAS, "outputGamma"),
    "tone_mapping": ("choice", TONE_MAPPING, "tmType"),
    "gamut_mapping": ("choice", GAMUT_MAPPING, "gmType"),
    "max_input_nits": ("nits", NITS, ("isSrcLumMaxCustomEnabled", "srcLumMax")),
    "max_output_nits": ("nits", NITS, ("isDstLumMaxCustomEnabled", "dstLumMax")),
    "forward_ootf": ("flag", None, "doFwdOOTF"),
    "inverse_ootf": ("flag", None, "doInvOOTF"),
}
COLOR_FIELDS = ("input_color_space", "input_gamma", "output_color_space", "output_gamma")
# What Resolve gives a setting left out, as on a Color Space Transform just dragged onto a node (docs/resolve-fx.md).
RESOLVE_DEFAULTS = {
    "tone_mapping": "DaVinci", "gamut_mapping": "None", "max_input_nits": "automatic, from the input gamma",
    "max_output_nits": "automatic, from the output gamma", "forward_ootf": "off", "inverse_ootf": "off",
}
WORKING = {"input_color_space": "davinci_wide_gamut", "input_gamma": "davinci_intermediate"}


class FxError(ValueError):
    pass


class ColorSpaceTransform(object):
    name = "Color Space Transform"
    plugin = cst.PLUGIN
    label = "CST"
    aliases = ("colorspacetransform", "cst", "resolvecst", "resolvefxcolorspacetransform", cst.PLUGIN)

    def check(self, settings, place):
        """The settings the call gives, in plain values, checked -> {setting: plain id, number or bool}."""
        if settings in (None, ""):
            settings = {}
        if not isinstance(settings, dict):
            raise FxError("`settings` is an object of the Color Space Transform's settings: %s." % ", ".join(SETTINGS))
        unknown = sorted(k for k in settings if k not in SETTINGS)
        if unknown:
            raise FxError("The Color Space Transform's settings NOLGIA can write are %s; not %s. A setting not "
                          "listed has not been read from DaVinci Resolve, and NOLGIA never guesses one."
                          % (", ".join(SETTINGS), ", ".join(unknown)))
        out = {}
        for key, value in settings.items():
            if value is None:
                continue
            kind, takes, _ = SETTINGS[key]
            if kind == "choice":
                found = takes.find(value)
                if found is None:
                    raise FxError("`settings.%s` is one of: %s (%r is not mapped yet)." % (
                        key, ", ".join(takes.ids()), value))
                out[key] = found
            elif kind == "nits":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not takes[0] <= value <= takes[1]:
                    raise FxError("`settings.%s` is a number of nits from %g to %g." % (key, takes[0], takes[1]))
                out[key] = float(value)
            else:
                if not isinstance(value, bool):
                    raise FxError("`settings.%s` is true or false." % key)
                out[key] = value
        if place == "cst_in_and_out" and out:
            raise FxError("`place` cst_in_and_out puts NOLGIA's own CST IN (from each clip's camera) and CST OUT; "
                          "give settings with cst_in or cst_out, one at a time.")
        if place == "after":
            missing = [k for k in COLOR_FIELDS if k not in out]
            if missing:
                raise FxError("A new Color Space Transform needs %s: NOLGIA never guesses what it converts from or "
                              "to." % ", ".join(missing))
        if place == "cst_in" and any(out.get(k, v) != v for k, v in (("output_color_space", "davinci_wide_gamut"),
                                                                     ("output_gamma", "davinci_intermediate"))):
            raise FxError("CST IN converts into the grade's working space, DaVinci Wide Gamut / DaVinci "
                          "Intermediate, where every node after it works: its output is that. Use `place` after for "
                          "another conversion.")
        if place == "cst_out" and any(out.get(k, v) != v for k, v in WORKING.items()):
            raise FxError("CST OUT converts from the grade's working space, DaVinci Wide Gamut / DaVinci "
                          "Intermediate: its input is that. Use `place` after for another conversion.")
        return out

    def params(self, settings, base=None):
        """Resolve's parameters for these plain settings, over base (the grade's own CST IN or CST OUT)."""
        params = dict(base or {"resolvefxVersion": cst.RESOLVEFX_VERSION})
        for key, value in settings.items():
            kind, takes, names = SETTINGS[key]
            if kind == "choice":
                params[names] = takes.resolve[value]
            elif kind == "nits":
                params[names[0]] = True
                params[names[1]] = float(value)
            else:
                params[names] = bool(value)
        return params

    def plain(self, params):
        """Resolve's parameters -> the plain settings (a name not mapped is given as Resolve keeps it)."""
        out = {}
        for key, (kind, takes, names) in SETTINGS.items():
            if kind == "choice" and names in params:
                value = params[names]
                out[key] = takes.plain.get(value, value)
            elif kind == "nits" and params.get(names[0]) and names[1] in params:
                out[key] = params[names[1]]
            elif kind == "flag" and names in params:
                out[key] = bool(params[names])
        known = set(["plugin", "resolvefxVersion"])
        for _kind, _takes, names in SETTINGS.values():
            known.update(names if isinstance(names, tuple) else (names,))
        other = dict((k, v) for k, v in params.items() if k not in known)
        if other:
            out["other"] = other
        return out

    def words(self, settings):
        """The settings in words, for the person."""
        def pair(keys):
            return " / ".join(SETTINGS[k][1].words.get(settings[k], settings[k]) for k in keys if k in settings)

        way = []
        if "input_color_space" in settings or "input_gamma" in settings:
            way.append("from %s" % pair(("input_color_space", "input_gamma")))
        if "output_color_space" in settings or "output_gamma" in settings:
            way.append("to %s" % pair(("output_color_space", "output_gamma")))
        parts = [" ".join(way)] if way else []
        if "tone_mapping" in settings:
            parts.append("tone mapping %s" % TONE_MAPPING.words[settings["tone_mapping"]])
        if "gamut_mapping" in settings:
            parts.append("gamut mapping %s" % GAMUT_MAPPING.words[settings["gamut_mapping"]])
        for key, what in (("max_input_nits", "Max. Input"), ("max_output_nits", "Max. Output")):
            if key in settings:
                parts.append("%s %g nits" % (what, settings[key]))
        for key, what in (("forward_ootf", "Apply Forward OOTF"), ("inverse_ootf", "Apply Inverse OOTF")):
            if key in settings:
                parts.append("%s %s" % (what, "on" if settings[key] else "off"))
        return ", ".join(parts)

    def converts(self, params):
        """Which way a node with these parameters converts: "in" (into the working space), "out" (from it) or
        "other"."""
        into = params.get("outputColorSpace") == cst.DWG and params.get("outputGamma") == cst.DI
        out_of = params.get("inputColorSpace") == cst.DWG and params.get("inputGamma") == cst.DI
        if params.get("invertTransform"):
            into, out_of = out_of, into
        if into and not out_of:
            return "in"
        if out_of and not into:
            return "out"
        return "other"


MAPPED = [ColorSpaceTransform()]
BY_KEY = {}
for _fx in MAPPED:
    for _alias in (_fx.name,) + _fx.aliases:
        BY_KEY[_key(_alias)] = _fx
BY_PLUGIN = dict((f.plugin, f) for f in MAPPED)


def names():
    return [f.name for f in MAPPED]


def find(value):
    """The Resolve FX by name (or plugin id), or FxError saying which are mapped."""
    found = BY_KEY.get(_key(value)) if isinstance(value, str) and value.strip() else None
    if found is None:
        raise FxError("NOLGIA can put these Resolve FX on a node: %s. %s is not mapped yet: its parameters have not "
                      "been read from DaVinci Resolve, and NOLGIA never guesses them." % (
                          ", ".join(names()), "That one" if not value else repr(value)))
    return found


def tool_name(tools):
    """GetToolsInNode's list -> the Resolve FX on the node by Resolve's own name ("OFX: Color Space Transform"), or
    None."""
    for tool in tools or []:
        if isinstance(tool, str) and tool.startswith("OFX:"):
            return tool[4:].strip()
    return None


def place_key(value):
    key = "_".join(str(value or "").strip().lower().replace("-", " ").replace("_", " ").split())
    return {"cst_in_and_cst_out": "cst_in_and_out", "both": "cst_in_and_out"}.get(key, key)
