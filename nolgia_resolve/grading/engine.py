# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The `grade` command: colour managed, corrected, matched and graded clips, as
labelled nodes a colourist can keep working on.

Every graded clip gets a new local color version (NOLGIA grade, NOLGIA grade 2,
...), so the person's own grade stays in the clip's Versions menu, and in it
this node tree, applied with Graph.ApplyGradeFromDRX:

    01 CST IN    camera log to DaVinci Wide Gamut / Intermediate (a DCTL); Rec.709 clips under a film print
                 look get the version with the top held (dctl.cst_in_rec709_held)
    02 BALANCE   white balance: the Offset wheel, per channel (CDL offset, in log)
    03 EXPOSURE  exposure: the Offset wheel, all channels (one stop = 0.0733 in DI), plus `exposure_trim`
    04 CONTRAST  Primaries Contrast around DI mid grey (pivot 0.336)
    05 SAT       Primaries Saturation
    06 LUMA SAT  saturation against luma (steps.py; empty unless asked)
    07 HUE       hue bands (steps.py; empty unless asked)
    08 SKIN      the skin line DCTL
    09 VIGNETTE  (steps.py; empty unless asked)
    10 SKY       a gradient from the top that only the sky takes (steps.py; empty unless asked)
    11 HALATION  (steps.py; empty unless asked)
    12 GRAIN     always empty: the place for grain added by hand (steps.GRAIN_REFUSED says why)
    13 LOOK      a look from the NOLGIA library at a strength (a DCTL around its LUT)
    14 CST OUT   DWG/DI to Rec.709 gamma 2.4 (a DCTL)

Balance and exposure are measured from the clip's own frames, in scene light,
after CST IN: the white of the least saturated bright pixels, and the key
(the mid-tones' geometric mean brightness). Matching moves each clip's white
and level to the hero clip's. Nodes are found by their labels.

Last, the finished picture: the same frames exported with every node on, as
the viewer shows them, read against the colour standard's table for the final
picture (scopes.py). That only reports: flags for a person, never a move.
"""

import json
import math
import os
import shutil
import tempfile
import time

from ..core.commands import CommandError
from . import colour as C
from . import drx
from . import filmlooks
from . import library
from . import looks as L
from . import measure as M
from . import scopes as S
from . import steps as T
from . import userluts

ACTIONS = ("looks", "inspect", "apply", "look")
CLIP_SCOPES = ("all", "selected", "current")
CAMERA_CHOICES = tuple(C.CAMERAS) + ("rec709",)
EXPOSURE_MODES = ("auto", "match", "even", "keep")
LABELS = ("CST IN", "BALANCE", "EXPOSURE", "CONTRAST", "SAT", "LUMA SAT", "HUE", "SKIN", "VIGNETTE", "SKY",
          "HALATION", "GRAIN", "LOOK", "CST OUT")
MEASURED = ("CST IN", "BALANCE", "EXPOSURE")  # the nodes left on while a clip is measured; the rest are switched off
# A recipe fills the general settings of a grade that was made and approved, each still overridable; a shot's own
# settings (its exposure trim, hue bands, sky) are always given. "film print": golden hour daylight under a film print
# look (a LUT that takes Cineon log, such as DaVinci Resolve's own Rec709 Kodak 2383 D65). Its grain (0.003) is not
# in it: the plugin cannot make grain (steps.GRAIN_REFUSED).
RECIPES = {
    "film print": {"contrast": 0.90, "saturation": 0.95, "hold_top": True, "vignette": -0.25, "halation": 0.15,
                   "luma_sat": {"shadows": 0.75, "shadow_end": 0.20, "top": 0.85, "top_start": 0.52,
                                "top_end": 0.68}},
}
RECIPE_NEEDS = ("The film print recipe is for a film print look: give it with `lut`, a LUT that takes Cineon log "
                "(such as DaVinci Resolve's own Rec709 Kodak 2383 D65)")
VERSION_PREFIX = "NOLGIA grade"
PIVOT_DI = 0.336
MAX_BALANCE_STOPS = 1.5
MAX_EXPOSURE_STOPS = 2.0
# The widest gap between two channels, in stops, of a colour move the correction makes on its own. A camera's white
# balance drifting between two shots of one scene sits under it. Past it the "white" (the least saturated bright
# pixels) is as likely the scene's own colour as a camera's mistake: the ground in late sun, a close-up with nothing
# white in it. No measurement tells those two apart, and a move made on the wrong guess paints the shot, so the shot is
# left as it was shot and named for the person, who can say it is a white with `trust_white`.
BALANCE_TRUST_STOPS = 0.6
# A command's result reaches NOLGIA only under 1 MB (core.commands.MAX_RESULT_BYTES). When a long timeline's answer
# would pass this, each clip's finished picture keeps only the rows outside the table, so the check never fails a grade.
RESULT_ROOM = 900 * 1000


def call(obj, method, *args, **kw):
    default = kw.get("default")
    if obj is None:
        return default
    fn = getattr(obj, method, None)
    if fn is None:
        return default
    try:
        value = fn(*args)
    except Exception:
        return default
    return default if value is None else value


# ------------------------------------------------------------------ arguments

def _number(args, key, lo, hi, default=None, name=None):
    value = args.get(key)
    name = name or key
    if value is None or value == "":
        return default
    try:
        if isinstance(value, bool):
            raise TypeError(value)
        value = float(value)
    except (TypeError, ValueError):
        raise CommandError("`%s` must be a number from %s to %s." % (name, lo, hi))
    if not lo <= value <= hi:
        raise CommandError("`%s` must be from %s to %s." % (name, lo, hi))
    return value


def _fields(value, key, fields, what, also=()):
    """A step's settings: an object whose keys are all in fields {name: (lo, hi, default)} (or in also, checked by
    the caller), checked; a default of None leaves that part off."""
    if not isinstance(value, dict):
        raise CommandError("`%s` is an object: %s." % (key, what))
    unknown = sorted(k for k in value if k not in fields)
    if unknown:
        raise CommandError("`%s` takes %s, not %s." % (key, ", ".join(list(fields) + list(also)), ", ".join(unknown)))
    return dict((name, _number(value, name, lo, hi, default, "%s.%s" % (key, name)))
                for name, (lo, hi, default) in fields.items())


def _luma_sat(value):
    d = T.DEFAULTS["luma_sat"]
    s = _fields(value, "luma_sat", {"shadows": (0.0, 2.0, None), "shadow_end": (0.02, 1.0, d["shadow_end"]),
                                    "top": (0.0, 2.0, None), "top_start": (0.0, 1.0, d["top_start"]),
                                    "top_end": (0.01, 1.5, d["top_end"])},
                "shadows (the saturation at black, 1 is none) and shadow_end (the DI luma where it is back to 1), "
                "top (the saturation at the top) with top_start and top_end (DI luma)")
    if s["shadows"] is None and s["top"] is None:
        raise CommandError("`luma_sat` needs `shadows`, `top` or both.")
    if s["top_end"] <= s["top_start"]:
        raise CommandError("`luma_sat.top_end` must be above `luma_sat.top_start`.")
    return s


def _hue_bands(value):
    if not isinstance(value, (list, tuple)) or not value or len(value) > T.MAX_HUE_BANDS:
        raise CommandError("`hue_bands` is a list of 1 to %d bands, each {centre, width, hue, sat, lum, cmin, cmax}."
                           % T.MAX_HUE_BANDS)
    d = T.DEFAULTS["hue_band"]
    out = []
    for i, band in enumerate(value, start=1):
        key = "hue_bands[%d]" % i
        if not isinstance(band, dict) or band.get("centre") in (None, ""):
            raise CommandError("`%s` needs `centre`: the band's hue angle in degrees, 0 to 360." % key)
        b = _fields(band, key, {"centre": (0.0, 360.0, None), "width": (1.0, 90.0, d["width"]),
                                "hue": (-60.0, 60.0, d["hue"]), "sat": (0.0, 3.0, d["sat"]),
                                "lum": (-2.0, 2.0, d["lum"]), "cmin": (0.0, 0.5, None), "cmax": (0.0, 0.5, None)},
                    "centre and width (degrees), hue (degrees to turn), sat (a factor), lum (stops), cmin and cmax "
                    "(chroma)")
        if b["cmin"] is not None and b["cmax"] is not None and b["cmin"] >= b["cmax"]:
            raise CommandError("`%s.cmin` must be under `%s.cmax`." % (key, key))
        out.append(b)
    return out


def _sky(value):
    d = T.DEFAULTS["sky"]
    what = ("stops (at the top edge), end (share of the height where it is gone), l0 and l1 (DI luma where the sky "
            "starts), cmax (chroma above which it is not sky), tint ([r, g, b] stops)")
    if not isinstance(value, dict):
        raise CommandError("`sky` is an object: %s." % what)
    plain = dict(value)
    tint = plain.pop("tint", None)
    s = _fields(plain, "sky", {"stops": (-2.0, 1.0, d["stops"]), "end": (0.05, 1.0, d["end"]),
                               "l0": (0.0, 1.0, d["l0"]), "l1": (0.0, 1.2, d["l1"]), "cmax": (0.005, 0.5, d["cmax"])},
                what, also=("tint",))
    if s["l1"] <= s["l0"]:
        raise CommandError("`sky.l1` must be above `sky.l0`.")
    if tint in (None, ""):
        s["tint"] = tuple(d["tint"])
    else:
        if (not isinstance(tint, (list, tuple)) or len(tint) != 3
                or not all(isinstance(t, (int, float)) and not isinstance(t, bool) and -1.0 <= t <= 1.0 for t in tint)):
            raise CommandError("`sky.tint` is three numbers [r, g, b], each -1 to 1 stop.")
        s["tint"] = tuple(float(t) for t in tint)
    return s


def validate_args(args):
    """The `grade` command's arguments, checked and with defaults filled in."""
    args = args or {}
    recipe = args.get("recipe")
    filled = []
    if recipe not in (None, "", False):
        recipe = " ".join(str(recipe).strip().lower().replace("-", " ").replace("_", " ").split())
        if recipe not in RECIPES:
            raise CommandError("`recipe` is one of: %s." % ", ".join("\"%s\"" % r for r in RECIPES))
        if args.get("lut") in (None, ""):
            raise CommandError(RECIPE_NEEDS + ".")
        filled = sorted(k for k in RECIPES[recipe] if args.get(k) in (None, ""))
        args = dict(args, **dict((k, RECIPES[recipe][k]) for k in filled))
    else:
        recipe = None
    action = str(args.get("action") or "apply").strip().lower()
    if action not in ACTIONS:
        raise CommandError("`action` must be one of: %s." % ", ".join(ACTIONS))
    out = {"action": action}
    clips = args.get("clips", "all")
    if isinstance(clips, (list, tuple)):
        if not clips or len(clips) > 500 or not all(isinstance(c, int) and not isinstance(c, bool) and c >= 1 for c in clips):
            raise CommandError("`clips` is \"all\", \"selected\", \"current\" or a list of clip numbers (1 is the "
                               "first clip on the timeline, as the Color page numbers them).")
        out["clips"] = list(clips)
    else:
        clips = str(clips or "all").strip().lower()
        if clips not in CLIP_SCOPES:
            raise CommandError("`clips` is \"all\", \"selected\", \"current\" or a list of clip numbers.")
        out["clips"] = clips
    camera = str(args.get("camera") or "auto").strip().lower().replace("-", "").replace(" ", "")
    aliases = {"slog3": "slog3", "logc3": "logc3", "logc": "logc3", "logc4": "logc4", "vlog": "vlog", "clog2": "clog2",
               "canonlog2": "clog2", "clog3": "clog3", "canonlog3": "clog3", "bmdfilm5": "bmdfilm5",
               "bmdfilm": "bmdfilm5", "blackmagicfilm": "bmdfilm5", "applelog": "applelog", "rec709": "rec709",
               "rec.709": "rec709", "auto": "auto", "flog": "flog", "fujiflog": "flog", "flog2": "flog2",
               "dlog": "dlog", "djidlog": "dlog", "nlog": "nlog", "nikonnlog": "nlog", "flog2c": "flog2c"}
    if camera not in aliases:
        raise CommandError("`camera` is auto or one of: %s." % ", ".join(CAMERA_CHOICES))
    out["camera"] = aliases[camera]
    out["correct"] = bool(args.get("correct", action == "apply"))
    match = args.get("match")
    if match not in (None, "", False):
        if isinstance(match, bool) or not isinstance(match, int) or match < 1:
            raise CommandError("`match` is the number of the hero clip to match the others to (1 is the first clip).")
        out["match"] = match
    else:
        out["match"] = None
    exposure = str(args.get("exposure") or "auto").strip().lower()
    if exposure not in EXPOSURE_MODES:
        raise CommandError("`exposure` is one of: %s." % ", ".join(EXPOSURE_MODES))
    out["exposure"] = exposure
    look = args.get("look")
    picked = args.get("film_look")
    out["film_look"], out["film_only"] = None, False
    if picked not in (None, ""):
        # The Grade window's pick of one of NOLGIA's shared film looks, by the list's id: that look only.
        if look not in (None, ""):
            raise CommandError("Give `look` or `film_look`, not both.")
        out["look"], out["film_look"], out["film_only"] = None, str(picked).strip(), True
    elif look not in (None, ""):
        look = str(look).strip()
        if look.lower() in ("none", "off"):
            out["look"] = "none"
        else:
            # NOLGIA's own look by its slug or name is that look (a grade made with it applies as it was). Any other
            # word may be one of NOLGIA's shared film looks: the grade reads the list and decides there, before any
            # clip changes, between the shared look and NOLGIA's own of the same stock (Grader.film_look_paths). So
            # does a name both have, once the list has been read.
            shared = filmlooks.last()
            hit = shared.look(look) if shared is not None else None
            found = L.find(look)
            if found is not None and hit is None:
                out["look"] = found.slug
            else:
                out["look"], out["film_look"] = None, hit["id"] if hit else look
    else:
        out["look"] = None
    lut = args.get("lut")
    out["lut"] = str(lut).strip() if lut not in (None, "") else None
    if out["lut"] and (out["look"] not in (None, "none") or out["film_look"]):
        raise CommandError("Give `look` (NOLGIA's library) or `lut` (a LUT on this computer), not both.")
    lut_input = str(args.get("lut_input") or "auto").strip().lower()
    if lut_input not in userluts.INPUTS:
        raise CommandError("`lut_input` is one of: %s." % ", ".join(userluts.INPUTS))
    out["lut_input"] = lut_input
    folders = args.get("folders") or []
    if not isinstance(folders, list) or not all(isinstance(f, str) and f.strip() for f in folders) or len(folders) > 20:
        raise CommandError("`folders` is a list of up to 20 folders on this computer to look for LUTs in.")
    out["folders"] = [f.strip() for f in folders]
    strength = args.get("strength")
    if strength is not None:
        strength = _number(args, "strength", 0, 100)
        if strength > 1.0:
            strength /= 100.0
    out["strength"] = 1.0 if strength is None else round(strength, 3)
    out["contrast"] = _number(args, "contrast", 0.5, 2.0, 1.0)
    out["saturation"] = _number(args, "saturation", 0.0, 2.0, 1.0)
    out["skin"] = bool(args.get("skin", True))
    out["neutral_hero"] = bool(args.get("neutral_hero", False))
    trust = args.get("trust_white") or []
    if (not isinstance(trust, (list, tuple)) or len(trust) > 500
            or not all(isinstance(c, int) and not isinstance(c, bool) and c >= 1 for c in trust)):
        raise CommandError("`trust_white` is a list of clip numbers whose own white the correction uses even when it "
                           "is far from the others' (1 is the first clip on the timeline).")
    out["trust_white"] = list(trust)
    frames = _number(args, "frames", 1, 5, 3)
    out["frames"] = int(frames)
    # The optional steps (steps.py), each off unless asked.
    out["exposure_trim"] = _number(args, "exposure_trim", -3.0, 3.0, 0.0)
    out["hold_top"] = True if args.get("hold_top") in (None, "") else bool(args["hold_top"])
    out["luma_sat"] = _luma_sat(args["luma_sat"]) if args.get("luma_sat") not in (None, "", False) else None
    out["hue_bands"] = _hue_bands(args["hue_bands"]) if args.get("hue_bands") not in (None, "", False, []) else None
    out["vignette"] = _number(args, "vignette", -2.0, 1.0, 0.0)
    out["sky"] = _sky(args["sky"]) if args.get("sky") not in (None, "", False) else None
    out["halation"] = _number(args, "halation", 0.0, 1.0, 0.0)
    if args.get("grain") not in (None, "", False, 0, 0.0):
        raise CommandError(T.GRAIN_REFUSED)
    out["recipe"] = recipe
    out["recipe_filled"] = filled
    if action == "look" and out["look"] is None and not out["lut"] and not out["film_look"]:
        raise CommandError("action \"look\" needs `look` (a look from the library, or \"none\") or `lut`.")
    return out


def describe(args, caller="NOLGIA Agent"):
    """The lines a person reads before approving a grade."""
    scope = args["clips"]
    if isinstance(scope, list):
        what = "clip%s %s" % ("" if len(scope) == 1 else "s", ", ".join(str(c) for c in scope))
    else:
        what = {"all": "every clip on the current timeline", "selected": "the selected clips",
                "current": "the clip under the playhead"}[scope]
    lines = ["Clips: %s." % what]
    if args["action"] == "apply":
        cam = "found from each clip" if args["camera"] == "auto" else (
            C.CAMERAS[args["camera"]][0] if args["camera"] in C.CAMERAS else "Rec.709")
        lines.append("Colour management: CST IN from the camera (%s) to DaVinci Wide Gamut / Intermediate, CST OUT "
                     "to Rec.709." % cam)
        if args["correct"]:
            if args["match"]:
                lines.append("Correction: white balance and exposure measured from each clip, and matched to clip %d."
                             % args["match"])
            else:
                lines.append("Correction: white balance and exposure measured from each clip.")
            lines.append("A clip whose white is too far off to trust is left as it was shot and named, for you to "
                         "balance by eye.")
            if args.get("trust_white"):
                lines.append("Clip%s %s: balanced on its own white however far off it is, as asked."
                             % ("" if len(args["trust_white"]) == 1 else "s",
                                ", ".join(str(c) for c in args["trust_white"])))
        if args.get("recipe"):
            lines.append("Recipe: %s (%s)." % (args["recipe"], "the settings it fills: %s" % ", ".join(
                args["recipe_filled"]) if args.get("recipe_filled") else "every setting it fills was given"))
        if args.get("exposure_trim"):
            lines.append("Exposure trim: %+.2f stop on top of the exposure the correction sets." % args["exposure_trim"])
        if args["contrast"] != 1.0 or args["saturation"] != 1.0:
            lines.append("Contrast %.2f, saturation %.2f." % (args["contrast"], args["saturation"]))
        film = []
        if args.get("luma_sat"):
            film.append("saturation against luma")
        if args.get("hue_bands"):
            n = len(args["hue_bands"])
            film.append("%d hue band%s" % (n, "" if n == 1 else "s"))
        if args.get("vignette"):
            film.append("a %+.2f stop vignette" % args["vignette"])
        if args.get("sky"):
            film.append("a sky gradient of %+.2f stop from the top" % args["sky"]["stops"])
        if args.get("halation"):
            film.append("halation %.2f" % args["halation"])
        if film:
            lines.append("Under the look: %s." % ", ".join(film))
        if args.get("lut") and args.get("hold_top", True):
            lines.append("If the LUT is a film print look (it takes Cineon log), Rec.709 clips come in with the top "
                         "of the range held, so a clipped highlight cannot turn pure yellow under the print.")
    if args.get("film_look"):
        shared = filmlooks.last()
        word = args["film_look"]
        found = (shared.look(word) or (None if args.get("film_only") else shared.stock(word))) if shared else None
        pct = round(args["strength"] * 100)
        lines.append("Look: %s from %s%s. Each clip gets the file made for its camera, fetched from NOLGIA on first "
                     "use into NOLGIA Grade in DaVinci Resolve's LUT folder; where NOLGIA's list gives it no strength "
                     "on a clip's camera (always a film stock on a log clip) it is laid whole."
                     % (found["name"] if found else word, filmlooks.GROUP, " at %d%%" % pct if pct < 100 else ""))
        own = None if args.get("film_only") else filmlooks.own_of(found["name"] if found else word, L.LOOKS)
        if own is not None:
            lines.append("Signed out, or at %d%% where the shared one takes no strength, NOLGIA's own %s goes on "
                         "instead, and the result says so." % (pct, own.name) if pct < 100 else
                         "Signed out, NOLGIA's own %s goes on instead, and the result says so." % own.name)
    elif args["look"] and args["look"] != "none":
        look = L.BY_SLUG[args["look"]]
        lines.append("Look: %s at %d%% (NOLGIA's own film look library)." % (look.name, round(args["strength"] * 100)))
    elif args.get("lut"):
        lines.append("Look: the LUT %s on this computer at %d%% (NOLGIA points at your file and never copies it)."
                     % (args["lut"], round(args["strength"] * 100)))
    elif args["look"] == "none":
        lines.append("Look: none (the LOOK node is switched off).")
    lines.append("Every step lands as labelled nodes you can adjust. Each clip gets a new color version, "
                 "\"NOLGIA grade\"; your own grade stays in the clip's Versions menu.")
    if args["action"] == "apply":
        lines.append("Last, unless the project is colour managed, it reads each clip's finished picture, every node "
                     "on, against the scopes' table (shadows, highlights, clipping, skin) and names what sits outside "
                     "it, for you to look at; that check changes nothing.")
    if "NOLGIA Agent" in (caller or ""):
        lines.append("The grading runs in DaVinci Resolve on this computer and costs no NOLGIA credits; the NOLGIA "
                     "Agent turn that asked for it is billed as usual.")
    else:
        lines.append("It runs in DaVinci Resolve on this computer and costs no NOLGIA credits.")
    title = "%s wants to grade clips in DaVinci Resolve" % caller
    return title, lines


# ------------------------------------------------------------------ camera

KEYWORDS = (
    ("logc4", ("logc4", "log c4", "logc 4", "awg4")),
    ("logc3", ("logc3", "log c3", "logc", "log-c", "awg3", "alexa")),
    ("slog3", ("s-log3", "slog3", "s-log 3", "slog 3", "sgamut3")),
    ("vlog", ("v-log", "vlog", "v-gamut")),
    ("clog3", ("c-log3", "clog3", "canon log 3", "c-log 3", "canonlog3")),
    ("clog2", ("c-log2", "clog2", "canon log 2", "c-log 2", "canonlog2")),
    ("bmdfilm5", ("blackmagic design film", "film gen 5", "bmdfilm", "bmd film", "blackmagic film")),
    ("applelog", ("apple log", "applelog")),
    ("flog2c", ("f-log2 c", "flog2c", "f-log2c", "f-gamut c")),
    ("flog2", ("f-log2", "flog2", "f-log 2")),
    ("flog", ("f-log", "flog")),
    ("dlog", ("d-log", "dlog")),
    ("nlog", ("n-log", "nlog")),
    ("rec709", ("rec709", "rec.709", "bt.709", "bt709")),
)


def camera_from_text(text):
    text = (text or "").lower()
    for camera, words in KEYWORDS:
        if any(w in text for w in words):
            return camera
    return None


def sony_sidecar(path):
    """The camera's own sidecar next to a Sony clip (NonRealTimeMeta XML)."""
    if not path:
        return ""
    stem, _ = os.path.splitext(path)
    for candidate in (stem + "M01.XML", stem + ".XML", stem + "M01.xml", stem + ".xml"):
        try:
            with open(candidate, "r", encoding="utf-8", errors="replace") as handle:
                return handle.read(200000)
        except OSError:
            continue
    return ""


def detect_camera(item):
    """(camera id or None, how it was found)."""
    mpi = call(item, "GetMediaPoolItem")
    props = call(mpi, "GetClipProperty", default={}) or {}
    if not isinstance(props, dict):
        props = {}
    # A log name anywhere counts first. "Input Color Space" reads Rec.709 (or Project) on every clip of a project
    # that is not colour managed, so Rec.709 only counts from the camera's own notes.
    for key in ("Gamma Notes", "Color Space Notes", "Input Color Space", "Camera Type", "Clip Name", "File Name"):
        camera = camera_from_text(str(props.get(key) or ""))
        if camera and camera != "rec709":
            return camera, "%s: %s" % (key, props.get(key))
    path = str(props.get("File Path") or "")
    side = sony_sidecar(path)
    if side:
        low = side.lower()
        if "s-log3" in low or "slog3" in low:
            return "slog3", "the Sony sidecar XML says S-Log3"
    if path.lower().endswith(".braw"):
        return "bmdfilm5", "a Blackmagic RAW clip, decoded to Blackmagic Film Gen 5"
    camera = camera_from_text(os.path.basename(path))
    if camera:
        return camera, "the file name %s" % os.path.basename(path)
    for key in ("Gamma Notes", "Color Space Notes"):
        if camera_from_text(str(props.get(key) or "")) == "rec709":
            return "rec709", "%s: %s" % (key, props.get(key))
    return None, "no camera log in the clip's metadata, sidecar or name"


# ------------------------------------------------------------------ the grader

class Grader(object):
    def __init__(self, ops, log=lambda message: None, film_set=None, say=None, prepared=None):
        """film_set: NOLGIA's list of film looks as the Grade window showed it, so the grade does not read it again;
        prepared: what ops.prepare_grade read for an Agent's grade on the worker thread ({film_set} or {film_error});
        say: shows one line before each network call on Resolve's main thread (the Grade window's status line; by
        default ops.film_looks_say, the NOLGIA window's)."""
        self.ops = ops
        self.resolve = ops.resolve
        self.log = log
        self.given_film = film_set
        self.prepared = prepared or {}
        self.say = say or getattr(ops, "film_looks_say", None) or (lambda line: None)
        self.own_used = None  # NOLGIA's own look laid in place of a shared one (film_look_paths), for look_note

    # .......................................................... helpers

    def lut_root(self):
        folder = self.ops.lut_folder()  # <LUT>/NOLGIA, proven writable
        return os.path.dirname(folder)

    def project_science(self, project):
        mode = str(call(project, "GetSetting", "colorScienceMode", default="") or "")
        if mode.startswith("aces"):
            return "aces", mode
        if "ColorManaged" in mode:
            return "rcm", mode
        return "yrgb", mode or "davinciYRGB"

    def clips(self, tl, scope):
        items = []
        tracks = int(call(tl, "GetTrackCount", "video", default=0) or 0)
        for index in range(1, tracks + 1):
            for item in call(tl, "GetItemListInTrack", "video", index, default=[]) or []:
                items.append((call(item, "GetStart", default=0), index, item))
        items.sort(key=lambda t: (t[0], t[1]))
        numbered = [(n, item) for n, (_, _, item) in enumerate(items, start=1)]
        if isinstance(scope, list):
            wanted = set(scope)
            missing = [c for c in scope if c > len(numbered)]
            if missing:
                raise CommandError("The timeline has %d clip%s; there is no clip %s." % (
                    len(numbered), "" if len(numbered) == 1 else "s", ", ".join(str(c) for c in missing)))
            return [(n, item) for n, item in numbered if n in wanted]
        if scope == "selected":
            ids = set(call(i, "GetUniqueId") for i in call(tl, "GetSelectedClips", default=[]) or [])
            chosen = [(n, item) for n, item in numbered if call(item, "GetUniqueId") in ids]
            if not chosen:
                raise CommandError("No clips are selected in the timeline. Select clips, or use clips: \"all\".")
            return chosen
        if scope == "current":
            current = self.ops.current_item(tl)
            uid = call(current, "GetUniqueId")
            chosen = [(n, item) for n, item in numbered if call(item, "GetUniqueId") == uid]
            if not chosen:
                raise CommandError("There is no video clip under the playhead.")
            return chosen
        if not numbered:
            raise CommandError("The timeline %s has no video clips." % call(tl, "GetName"))
        return numbered

    def new_version(self, item):
        names = list(call(item, "GetVersionNameList", 0, default=[]) or [])
        name, n = VERSION_PREFIX, 2
        while name in names:
            name = "%s %d" % (VERSION_PREFIX, n)
            n += 1
        before = call(item, "GetCurrentVersion", default={}) or {}
        if not call(item, "AddVersion", name, 0, default=False):
            raise CommandError("DaVinci Resolve did not add a color version to %s." % call(item, "GetName"))
        if not call(item, "LoadVersionByName", name, 0, default=False):
            raise CommandError("DaVinci Resolve did not switch %s to its new version." % call(item, "GetName"))
        return name, before.get("versionName") or ""

    def apply_nodes(self, item, nodes, facts, folder, tag):
        path = os.path.join(folder, "%s.drx" % tag)
        drx.write(path, nodes, facts.get("width") or 1920, facts.get("height") or 1080)
        graph = call(item, "GetNodeGraph")
        if graph is None or not call(graph, "ApplyGradeFromDRX", path, 0, default=False):
            raise CommandError("DaVinci Resolve did not apply the NOLGIA node tree to %s." % call(item, "GetName"))
        return call(item, "GetNodeGraph")

    def read_graph(self, item):
        g = call(item, "GetNodeGraph")
        n = int(call(g, "GetNumNodes", default=0) or 0)
        return [{"node": i, "label": call(g, "GetNodeLabel", i, default=""), "lut": call(g, "GetLUT", i, default=""),
                 "tools": call(g, "GetToolsInNode", i, default=None) or []} for i in range(1, n + 1)]

    def frame_offsets(self, item, facts, count):
        start = int(call(item, "GetStart", default=facts["start"])) - facts["start"]
        end = int(call(item, "GetEnd", default=start + 1)) - facts["start"]
        length = max(1, end - start)
        if count == 1:
            return [start + length // 2]
        return [start + int(length * (i + 1) / (count + 1)) for i in range(count)]

    def still_stats(self, project, tl, facts, offsets, folder):
        stats = []
        skin_at = {}
        for k, offset in enumerate(offsets):
            path = os.path.join(folder, "m%d.tif" % k)
            target = self.ops.offset_timecode(facts, offset)
            if not self.ops.set_playhead(tl, target):
                continue
            if not self.ops._export_still(project, path):
                continue
            try:
                st = M.measure(M.read_tiff_grid(path))
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            if st.get("skin_at"):
                skin_at[k] = st.pop("skin_at")
            stats.append(st)
        out = M.combine(stats) if stats else {"ok": False, "why": "DaVinci Resolve exported no frame"}
        if skin_at:
            out["skin_at"] = skin_at  # {frame's place in offsets: grid points taken as skin}, for finished_picture
        return out

    def tree(self, camera, science, balance=(0, 0, 0), exposure=0.0, args=None, look_path=None, steps=None):
        """The node tree, in LABELS order. steps (film_steps): the optional steps' DCTLs by label, and "held"."""
        args = args or {}
        steps = steps or {}
        managed = science != "yrgb"
        unit = C.DI_STOP / drx.OFFSET_CODE
        if managed:
            cst_in = None
        elif camera == "rec709" and steps.get("held"):
            cst_in = library.rel(library.HELD_FILE)
        else:
            cst_in = library.rel(library.CAMERA_FILES[camera])
        cst_out = None if managed else library.rel(library.CST_OUT_FILE)
        exposure = exposure + (args.get("exposure_trim") or 0.0)
        nodes = {
            "CST IN": drx.Node("CST IN", lut=cst_in),
            "BALANCE": drx.Node("BALANCE", offset=[b * unit for b in balance]),
            "EXPOSURE": drx.Node("EXPOSURE", offset=[exposure * unit] * 3),
            "CONTRAST": drx.Node("CONTRAST", contrast=args.get("contrast", 1.0), pivot=PIVOT_DI),
            "SAT": drx.Node("SAT", saturation=args.get("saturation", 1.0)),
            # The skin DCTL works in DWG/DI: an ACES project's nodes are in ACEScct, so SKIN stays empty there.
            "SKIN": drx.Node("SKIN", lut=library.rel(library.SKIN_FILE) if args.get("skin", True) and science != "aces" else None),
            # A shared film look's file is the clip's camera's (film_look_paths: {camera: path}).
            "LOOK": drx.Node("LOOK", lut=look_path.get(camera) if isinstance(look_path, dict) else look_path),
            "CST OUT": drx.Node("CST OUT", lut=cst_out),
        }
        # The optional steps the same way: a node with its DCTL when asked for, else empty (and empty in ACES).
        return [nodes.get(label) or drx.Node(label, lut=steps.get(label)) for label in LABELS]

    def film_steps(self, root, args, science):
        """{label: the path of its DCTL} for the optional steps args ask for (written into NOLGIA Grade/Steps), and
        "held": whether Rec.709 clips get CST IN with the top held, which is for a film print look (a LUT that takes
        Cineon log) in a project that is not colour managed, unless hold_top is off. Call after look_path."""
        lut = getattr(self, "lut_used", None) or {}
        print_look = lut.get("input") == "cineon"
        if args.get("recipe") and not print_look:
            raise CommandError("%s; %s takes %s." % (RECIPE_NEEDS, lut.get("name") or args.get("lut"),
                                                     lut.get("input") or "something else"))
        out = {"held": print_look and science == "yrgb" and args.get("hold_top", True)}
        if science == "aces":
            return out  # the steps work in DWG/DI, as SKIN does: in ACEScct they stay empty
        for label, (name, text) in T.files(args).items():
            out[label] = library.install_step(root, name, text)
        return out

    def nodes_after_exposure(self, g):
        """The numbers of the nodes a measurement switches off: every node but CST IN, BALANCE and EXPOSURE, found by
        label (by LABELS' order if the labels cannot be read)."""
        count = int(call(g, "GetNumNodes", default=0) or 0)
        labels = [call(g, "GetNodeLabel", i, default="") for i in range(1, count + 1)]
        if not any(label in LABELS for label in labels):
            labels = list(LABELS[:count])
        return [i for i, label in enumerate(labels, start=1) if label not in MEASURED]

    # .......................................................... actions

    def looks(self, args=None):
        luts = self.user_luts(args or {})
        resolve_own = []
        for base in self.ops_lut_dirs():
            folder = os.path.join(base, "Film Looks")
            if os.path.isdir(folder):
                resolve_own = sorted(f for f in os.listdir(folder) if f.lower().endswith(".cube"))
                break
        film = self.film_listing((args or {}).get("camera"))
        hidden = film.pop("_hidden", set())
        out = {
            "looks": [l.as_dict() for l in L.LOOKS if l.slug not in hidden],
            "families": L.FAMILIES,
            "names_note": L.NON_AFFILIATION,
            "strength": "0 to 1 (or a percent); the LOOK node holds the look at that strength, and the same folder has "
                        "10% steps to pick from Resolve's LUT menu.",
            "resolve_film_looks": {"files": resolve_own, "note": "DaVinci Resolve's own Film Looks LUTs, on this "
                                   "computer. They expect Cineon log in and ship with Resolve; NOLGIA only points a "
                                   "node at them, never copies them."},
            "cameras": {k: v[0] for k, v in C.CAMERAS.items()},
            "installed_with_resolve": [_lut_brief(e) for e in luts if e["group"] == userluts.INSTALLED][:300],
            "your_luts": [_lut_brief(e) for e in luts if e["group"] == userluts.YOURS][:300],
            "your_lut_count": sum(1 for e in luts if e["group"] == userluts.YOURS),
            "lut_note": "Give one as `lut` (its id, name or path) with `strength`; NOLGIA points at the file on this "
                        "computer and never copies it. A LUT's input is read from it (Resolve's Film Looks take "
                        "Cineon log); set `lut_input` when it is wrong.",
            "official_free_luts": userluts.OFFICIAL,
            "official_note": userluts.OFFICIAL_NOTE,
        }
        out.update(film)
        return out

    def film_api(self):
        """A client for NOLGIA's API with this window's sign in, or None when signed out (Ops.film_looks_api)."""
        hook = getattr(self.ops, "film_looks_api", None)
        try:
            return hook() if callable(hook) else None
        except Exception:
            return None

    def film_list(self, api):
        """NOLGIA's list of film looks for this grade: the one the Grade window showed, or the one read on the worker
        thread for an Agent's grade (ops.prepare_grade), else read now, on Resolve's main thread, after saying so."""
        if self.given_film is not None:
            filmlooks.remember(self.given_film)
            return self.given_film
        if self.prepared.get("film_set") is not None:
            return self.prepared["film_set"]
        if self.prepared.get("film_error"):
            raise filmlooks.FilmLookError(self.prepared["film_error"])
        return filmlooks.Fetcher(api, None, self.log, say=self.say).read_list()

    def film_listing(self, camera=None):
        """NOLGIA's shared film looks for the `looks` answer, from the list (never names typed in this code); signed
        out or unreachable, an empty list and a sentence saying why. It never fails `looks`. NOLGIA's own looks of
        the same stock as a shared one are named in film_looks_same_stock; those a new pick on `camera` leaves out
        (the shared one takes a strength there) are in "_hidden"."""
        api = self.film_api()
        if api is None:
            return {"film_looks": [], "film_looks_group": filmlooks.GROUP, "film_looks_note": filmlooks.SIGN_IN}
        try:
            film_set = self.film_list(api)
        except filmlooks.FilmLookError as err:
            return {"film_looks": [], "film_looks_group": filmlooks.GROUP, "film_looks_note": str(err)}
        out = film_set.listing()
        pairs = filmlooks.same_stock(film_set, L.LOOKS)
        out["_hidden"] = filmlooks.hidden_own(film_set, L.LOOKS, camera)
        if pairs:
            out["film_looks_same_stock"] = [{"own": own.slug, "own_name": own.name, "film_look": shared["id"],
                                             "name": shared["name"], "strength_on": film_set.strength_on(shared)}
                                            for own, shared in pairs]
            out["film_looks_same_stock_note"] = (
                "NOLGIA's own look and the shared film look of the same stock: a new pick gets the shared one on the "
                "cameras in its strength_on (there it does as much, strength included) and both are offered on every "
                "other camera; a look word that names the stock gets the shared one, or NOLGIA's own when signed out "
                "or when a strength under 100% is asked where the shared one takes none (the result's look_note says "
                "so). NOLGIA's own by its slug or name is always that look, and a grade already made keeps what it "
                "holds.")
        return out

    def film_look_paths(self, root, args, science, cameras):
        """{camera: the LOOK node's path} for one of NOLGIA's shared film looks, cameras {clip: the plugin's camera}.

        The list decides which files each camera gets and where a strength goes (filmlooks.FilmSet.layout); every
        refusal comes before any file is fetched or any clip changes, and nothing ever falls back to another file: a
        colour managed project, a look the list does not have, a camera the list has no file for, a strength where the
        list gives none. A look word that is not the Grade window's pick (film_only) and names a stock NOLGIA's own
        library has too gets NOLGIA's own instead when signed out, or when a strength under 100% is asked where the
        shared one takes none (own_instead returns its path, a string, and the result's look_note says why)."""
        word = args["film_look"]
        own = None if args.get("film_only") else filmlooks.own_of(word, L.LOOKS)
        api = self.film_api()
        if api is None and own is not None:
            return self.own_instead(root, args, science, own, "Signed out of NOLGIA, and NOLGIA film looks come with a "
                                    "NOLGIA sign in, so NOLGIA's own %s was laid" % own.name)
        if science != "yrgb":
            raise CommandError("NOLGIA's film looks go on the LOOK node only in a project that is not colour managed "
                               "(DaVinci YRGB): their files take a camera's log or Rec.709, which NOLGIA's own CST IN "
                               "and CST OUT give them. Nothing was changed.")
        if api is None:
            if L.find(word) is None and word.lower() not in ("none", "off"):
                raise CommandError("There is no look called %r in NOLGIA's own library, and %s" % (
                    word, filmlooks.SIGN_IN[0].lower() + filmlooks.SIGN_IN[1:]))
            raise CommandError(filmlooks.SIGN_IN)
        try:
            film_set = self.film_list(api)
        except filmlooks.FilmLookError as err:
            raise CommandError(_unchanged(str(err)))
        look = film_set.look(word) or (None if args.get("film_only") else film_set.stock(word))
        if look is None:
            if own is not None:
                return self.own_instead(root, args, science, own, "NOLGIA film looks have no look called %r, so "
                                        "NOLGIA's own %s was laid" % (word, own.name))
            raise CommandError("There is no look called %r. Ask with action \"looks\" for the list." % word)
        alt = filmlooks.own_of(look["name"], L.LOOKS)  # NOLGIA's own of the same stock, named in a refusal
        own = None if args.get("film_only") else alt    # ... and laid in its place for a look word (not a pick)
        clips_of = {}
        for n in sorted(cameras):
            clips_of.setdefault(cameras[n], []).append(n)
        name = lambda cam: C.CAMERAS[cam][0] if cam in C.CAMERAS else "Rec.709"
        said = lambda ns, cam: "%s %s in %s" % ("clip" if len(ns) == 1 else "clips", ", ".join(str(n) for n in ns),
                                                name(cam))
        layouts, missing = {}, []
        for cam, ns in clips_of.items():
            try:
                layouts[cam] = film_set.layout(cam, look["id"])
            except filmlooks.FilmLookError as err:
                missing.append("%s: %s" % (said(ns, cam), err))
        if missing:
            raise CommandError("%s cannot be laid on %s. A film stock goes on a log clip only through the file made "
                               "for that camera, and a grade only after that camera's own conversion; nothing stands "
                               "in for either. Grade those clips with another look%s, or leave them out with `clips`. "
                               "Nothing was changed." % (look["name"], "; ".join(missing),
                                                         " (NOLGIA's own %s goes on any camera)" % alt.name if alt else ""))
        whole = [(cam, said(clips_of[cam], cam)) for cam, lay in sorted(layouts.items()) if lay.whole]
        if whole and args["strength"] < 0.995:
            where = "; ".join(words for _cam, words in whole)
            if own is not None:
                return self.own_instead(root, args, science, own, "%s in %s takes no strength on %s (NOLGIA's list "
                                        "lays it whole there), so NOLGIA's own %s was laid at %d%%" % (
                                            look["name"], filmlooks.GROUP, where, own.name,
                                            round(args["strength"] * 100)))
            log = [cam for cam, _words in whole if cam != "rec709"]
            raise CommandError("%s is laid whole on %s: NOLGIA's list gives it no strength there%s. Grade at 100%%, or "
                               "give `clips` with only the clips it takes a strength on%s. Nothing was changed." % (
                                   look["name"], where,
                                   " (a film stock's file made for a camera's log is that camera's own picture)"
                                   if log and look["kind"] == "stock" else "",
                                   ", or pick NOLGIA's own %s, which takes a strength there" % alt.name if alt else ""))
        if len(whole) < len(layouts) and args["strength"] * 100 < film_set.strength_min - 0.5:
            raise CommandError("%s goes from %d%% to %d%%. Nothing was changed." % (
                look["name"], film_set.strength_min, film_set.strength_max))
        fetched, files = {}, []
        fetcher = filmlooks.Fetcher(api, root, self.log, say=self.say)
        for cam in sorted(layouts):
            for entry in layouts[cam].files:
                if entry["file"] in fetched:
                    continue
                try:
                    fetched[entry["file"]] = fetcher.ensure(film_set, entry)
                except filmlooks.FilmLookError as err:
                    raise CommandError(_unchanged(str(err)))
                files.append({"file": entry["file"], "bytes": entry["nlut_bytes"],
                              "fetched": bool(fetched[entry["file"]][1])})
        folder = filmlooks.set_folder(film_set)
        paths = {}
        for cam, lay in layouts.items():
            try:
                paths[cam] = library.install_film_look(root, folder, lay, [fetched[e["file"]][0] for e in lay.files],
                                                       args["strength"])
            except ValueError as err:
                raise CommandError("%s cannot go on the LOOK node: %s. Set NOLGIA_LUT_DIR to a LUT folder without "
                                   "brackets, commas or quotes in its path. Nothing was changed." % (look["name"], err))
        self.film_layouts = layouts
        self.film_used = {"id": look["id"], "name": look["name"], "kind": look["kind"], "set": film_set.version,
                          "folder": os.path.join(root, library.SUBFOLDER, *folder.split("/")), "files": files,
                          "downloaded_bytes": sum(got for _path, got in fetched.values())}
        return paths

    def own_instead(self, root, args, science, own, why):
        """NOLGIA's own look of the stock a look word named, in place of the shared one (film_look_paths says when),
        with the sentence the result carries as look_note."""
        self.own_used = {"slug": own.slug, "note": why + "."}
        return library.install_look(root, own, args["strength"], "acescct" if science == "aces" else "dwg")

    def film_clip(self, camera, strength):
        """A clip's own line about the shared film look it got: its files, and its strength or "whole"."""
        lay = getattr(self, "film_layouts", {}).get(camera)
        if lay is None:
            return None
        return {"files": [e["file"] for e in lay.files], "strength": "whole" if lay.whole else strength}

    def ops_lut_dirs(self):
        from .. import paths
        return paths.lut_dirs()

    def inspect(self, args):
        project = self.ops.project()
        tl = self.ops.timeline(project)
        science, mode = self.project_science(project)
        out = []
        for n, item in self.clips(tl, args["clips"]):
            camera, why = detect_camera(item)
            version = call(item, "GetCurrentVersion", default={}) or {}
            nodes = self.read_graph(item)
            look = next((library.look_on_node(d["lut"]) for d in nodes if d["label"] == "LOOK"), None)
            out.append({"clip": n, "name": call(item, "GetName"), "camera": camera, "camera_found_by": why,
                        "version": version.get("versionName"), "nodes": nodes, "look": look})
        return {"project": call(project, "GetName"), "timeline": call(tl, "GetName"), "color_science": mode,
                "managed": science != "yrgb", "clips": out}

    def run(self, args):
        if args["action"] == "looks":
            return self.looks(args)
        if args["action"] == "inspect":
            return self.inspect(args)
        page = call(self.resolve, "GetCurrentPage")
        if page != "color":
            call(self.resolve, "OpenPage", "color")
        try:
            if args["action"] == "look":
                return self.change_look(args)
            return self.apply(args)
        finally:
            if page and page != "color":
                call(self.resolve, "OpenPage", page)

    def user_luts(self, args):
        return userluts.index(folders=userluts.extra_folders() + args.get("folders", []))

    def lut_entry(self, args):
        entry = userluts.find(args["lut"], self.user_luts(args))
        if entry is None:
            raise CommandError("There is no LUT %r on this computer that NOLGIA can see. Ask with action \"looks\" for "
                               "the list, give its full path, or add its folder with `folders`." % args["lut"])
        return entry

    def look_path(self, root, args, science, cameras=None):
        """The LOOK node's path; for one of NOLGIA's shared film looks, {camera: path} for cameras {clip: camera} (or
        the path of NOLGIA's own look of that stock, when film_look_paths lays it instead: own_used)."""
        self.own_used = None
        if args.get("film_look"):
            return self.film_look_paths(root, args, science, cameras or {})
        if args.get("lut"):
            entry = self.lut_entry(args)
            if not userluts.path_is_safe(entry["path"]):
                raise CommandError("%s: its folder or file name has a bracket, comma, semicolon or quote, and DaVinci "
                                   "Resolve stops with an error on a DCTL that points at such a path. Move or rename it, "
                                   "then try again." % entry["path"])
            space = entry["input"] if args.get("lut_input", "auto") == "auto" else args["lut_input"]
            if space == "unsupported":
                raise CommandError("%s %s." % (entry["name"], entry.get("note", "takes a log NOLGIA cannot convert to yet")))
            if science == "aces" and space != "acescct":
                raise CommandError("In an ACES project the LOOK node works in ACEScct: only a LUT made for ACEScct "
                                   "(lut_input \"acescct\") goes on it. %s takes %s." % (entry["name"], space))
            if science == "aces" or (science == "rcm" and space == "dwg"):
                space = "dwg"  # the node's own working space: the LUT goes on as it is
            elif science == "rcm":
                raise CommandError("In a colour managed project NOLGIA puts only working space LUTs on LOOK; %s "
                                   "takes %s. Use a project that is not colour managed (DaVinci YRGB)." % (entry["name"], space))
            self.lut_used = dict(entry, input=space)
            return library.install_user_lut(root, entry, args["strength"], space)
        if not args["look"] or args["look"] == "none":
            return None
        space = "acescct" if science == "aces" else "dwg"
        return library.install_look(root, L.BY_SLUG[args["look"]], args["strength"], space)

    def change_look(self, args):
        project = self.ops.project()
        tl = self.ops.timeline(project)
        science, _ = self.project_science(project)
        root = self.lut_root()
        clips = self.clips(tl, args["clips"])
        cameras = {}
        if args.get("film_look"):
            # A shared film look's file follows the clip's camera, read from the CST IN the grade put on it.
            for n, item in clips:
                g = call(item, "GetNodeGraph")
                count = int(call(g, "GetNumNodes", default=0) or 0)
                cst = next((i for i in range(1, count + 1) if call(g, "GetNodeLabel", i, default="") == "CST IN"), None)
                camera = library.camera_of_cst_in(call(g, "GetLUT", cst, default="")) if cst else None
                if camera:
                    cameras[n] = camera
        path = self.look_path(root, args, science, cameras)
        call(project, "RefreshLUTList")
        done, skipped = [], []
        for n, item in clips:
            g = call(item, "GetNodeGraph")
            count = int(call(g, "GetNumNodes", default=0) or 0)
            node = next((i for i in range(1, count + 1) if call(g, "GetNodeLabel", i, default="") == "LOOK"), None)
            if node is None:
                skipped.append({"clip": n, "name": call(item, "GetName"), "why": "no node labelled LOOK (grade it first)"})
                continue
            if isinstance(path, dict) and n not in cameras:
                skipped.append({"clip": n, "name": call(item, "GetName"),
                                "why": "its CST IN holds no camera NOLGIA's grade put there, so its film look file "
                                       "cannot be chosen (grade it with NOLGIA first)"})
                continue
            target = path[cameras[n]] if isinstance(path, dict) else path
            if target is None:
                ok = call(g, "SetNodeEnabled", node, False, default=False)
            else:
                call(g, "SetNodeEnabled", node, True)
                ok = call(g, "SetLUT", node, target, default=False)
            (done if ok else skipped).append({"clip": n, "name": call(item, "GetName"), "node": node} if ok else
                                             {"clip": n, "name": call(item, "GetName"), "why": "SetLUT returned false"})
            if ok and isinstance(path, dict):
                done[-1]["film_look"] = self.film_clip(cameras[n], args["strength"])
        self.ops.changed = True
        out = {"look": self.chosen_look(args),
               "user_lut": _lut_brief(self.lut_used) if getattr(self, "lut_used", None) else None,
               "strength": args["strength"], "lut": path, "changed": done, "skipped": skipped}
        if isinstance(path, dict):
            out["film_look"] = self.film_used
        if self.own_used:
            out["look_note"] = self.own_used["note"]
        return out

    def chosen_look(self, args):
        """The slug of NOLGIA's own look the LOOK node got (the one asked for, or the one laid in place of a shared
        film look), else args' look (None or "none")."""
        return self.own_used["slug"] if getattr(self, "own_used", None) else args["look"]

    def apply(self, args):
        started = time.time()
        project = self.ops.project()
        tl = self.ops.timeline(project)
        facts = self.ops.timeline_facts(tl)
        science, mode = self.project_science(project)
        clips = self.clips(tl, args["clips"])
        if args["match"] and args["match"] not in [n for n, _ in clips]:
            clips_all = self.clips(tl, "all")
            hero = [(n, i) for n, i in clips_all if n == args["match"]]
            if not hero:
                raise CommandError("There is no clip %d on the timeline to match to." % args["match"])
            clips = sorted(clips + hero, key=lambda t: t[0])
        cameras = {}
        unknown = []
        for n, item in clips:
            if args["camera"] != "auto":
                cameras[n] = (args["camera"], "given")
            else:
                cam, why = detect_camera(item)
                if cam is None:
                    unknown.append({"clip": n, "name": call(item, "GetName"), "why": why})
                cameras[n] = (cam, why)
        if unknown and science == "yrgb":
            raise CommandError(
                "NOLGIA could not tell which camera log %s recorded in (%s). Say which with `camera`: %s."
                % (", ".join("clip %d (%s)" % (u["clip"], u["name"]) for u in unknown[:6]), unknown[0]["why"],
                   ", ".join(CAMERA_CHOICES)), result={"needs_camera": unknown, "choices": list(CAMERA_CHOICES)})
        root = self.lut_root()
        library.install_base(root)
        look_path = self.look_path(root, args, science, dict((n, c or "rec709") for n, (c, _) in cameras.items()))
        steps = self.film_steps(root, args, science)
        call(project, "RefreshLUTList")
        folder = tempfile.mkdtemp(prefix="nolgia-grade-")
        before_tc = call(tl, "GetCurrentTimecode")
        results = {}
        try:
            stats = {}
            for n, item in clips:
                version, previous = self.new_version(item)
                results[n] = {"clip": n, "name": call(item, "GetName"), "camera": cameras[n][0],
                              "camera_found_by": cameras[n][1], "version": version, "your_version": previous}
                camera = cameras[n][0] or "rec709"
                if args["correct"] and science == "yrgb":
                    # Measured as shot: no trim (and every node after EXPOSURE switched off below).
                    self.apply_nodes(item, self.tree(camera, science, args=dict(args, exposure_trim=0.0), steps=steps),
                                     facts, folder, "measure%d" % n)
                    g = call(item, "GetNodeGraph")
                    for i in self.nodes_after_exposure(g):
                        call(g, "SetNodeEnabled", i, False)
                    stats[n] = self.still_stats(project, tl, facts, self.frame_offsets(item, facts, args["frames"]),
                                                folder)
            corrections = self.corrections(clips, stats, args) if stats else {}
            # The exposure trim goes on last: the check after the first pass measures the correction without it.
            untrimmed = dict(args, exposure_trim=0.0) if corrections and args.get("exposure_trim") else args
            final = {}
            for n, item in clips:
                camera = cameras[n][0] or "rec709"
                bal, exp, matched_on = corrections.get(n, ((0.0, 0.0, 0.0), 0.0, {}))
                final[n] = (bal, exp)
                self.apply_nodes(item, self.tree(camera, science, bal, exp, untrimmed, look_path, steps), facts, folder,
                                 "grade%d" % n)
                results[n]["balance_stops"] = [round(b, 3) for b in bal]
                results[n]["exposure_stops"] = round(exp, 3)
                if matched_on:
                    results[n]["matched_on"] = {k: v for k, v in matched_on.items() if k != "left_as_shot"}
                    if matched_on.get("left_as_shot"):
                        results[n]["left_as_shot"] = matched_on["left_as_shot"]
                if n in stats and stats[n].get("ok"):
                    st = stats[n]
                    results[n]["measured"] = {"white_cast_stops": [round(c, 3) for c in M.cast_stops(st["white"])],
                                              "key": round(st["key"], 4), "white_level": round(st["white_y"], 4),
                                              "skin_share": round(st.get("skin_share", 0.0), 3)}
                    if "skin" in st:
                        results[n]["measured"]["skin_cast_stops"] = [round(c, 3) for c in M.cast_stops(st["skin"])]
                        results[n]["measured"]["skin_level"] = round(st["skin_y"], 4)
                elif n in stats:
                    results[n]["measured"] = {"skipped": stats[n].get("why")}
            if corrections:
                final.update(self.verify(clips, project, tl, facts, folder, results, untrimmed, corrections, cameras,
                                         science, look_path, steps))
            if untrimmed is not args:
                for n, item in clips:
                    bal, exp = final[n]
                    self.apply_nodes(item, self.tree(cameras[n][0] or "rec709", science, bal, exp, args, look_path, steps),
                                     facts, folder, "trim%d" % n)
            order = [n for n, _ in clips]
            try:
                finished = self.finished_pictures(clips, project, tl, facts, folder, args, science, stats)
                finished_summary = S.summary(finished, order)
            except Exception as err:  # the check reports; it never fails the grade
                why = "the check stopped: %s" % err
                finished = dict((n, {"read": False, "why": why}) for n in order)
                finished_summary = {"outside": [], "unread": order, "table": S.TABLE,
                                    "say": "The finished picture was not read (%s). The grade itself is done." % why}
            for n, item in clips:
                results[n]["finished_picture"] = finished[n]
                results[n]["nodes"] = [{"node": d["node"], "label": d["label"], "lut": d["lut"]} for d in self.read_graph(item)]
                if isinstance(look_path, dict):
                    results[n]["film_look"] = self.film_clip(cameras[n][0] or "rec709", args["strength"])
        finally:
            if before_tc:
                self.ops.set_playhead(tl, before_tc)
            shutil.rmtree(folder, ignore_errors=True)
        self.ops.changed = True
        out = {"project": call(project, "GetName"), "timeline": call(tl, "GetName"), "color_science": mode,
               "clips": [results[n] for n, _ in clips], "hero": args["match"], "seconds": round(time.time() - started, 1),
               "look": self.chosen_look(args),
               "strength": args["strength"] if (args["look"] not in (None, "none") or args.get("lut")
                                                or args.get("film_look")) else None,
               "lut": _lut_brief(self.lut_used) if getattr(self, "lut_used", None) else None,
               "lut_folder": os.path.join(root, library.SUBFOLDER), "cost": "free: it ran in DaVinci Resolve",
               "finished_picture": finished_summary}
        if isinstance(look_path, dict):
            out["film_look"] = self.film_used
        if self.own_used:
            out["look_note"] = self.own_used["note"]
        on = [label for label in LABELS if steps.get(label)]
        if on or steps.get("held") or args.get("exposure_trim"):
            out["steps"] = {"on": on, "held_top": bool(steps.get("held")),
                            "exposure_trim_stops": args.get("exposure_trim") or 0.0}
        if args.get("recipe"):
            out["recipe"] = {"name": args["recipe"], "filled": args.get("recipe_filled", []),
                             "grain": "not made: " + T.GRAIN_REFUSED.split(": ", 1)[1]}
        left = [results[n] for n, _ in clips if results[n].get("left_as_shot")]
        if left:
            against = (" against clip %d" % args["match"]) if args["match"] else ""
            out["left_as_shot"] = {
                "clips": [r["clip"] for r in left],
                "say": "%s left as shot: %s. The plugin cannot tell a camera's mistake from the scene's own colour "
                       "at that distance (the ground in late sun, a close-up with nothing white in it), and a wrong "
                       "guess paints the shot. Balance %s by eye%s on the 02 BALANCE and 03 EXPOSURE nodes; or, if "
                       "the palest bright thing in the shot really is white or grey, run again with trust_white: %s."
                       % ("Clip %d was" % left[0]["clip"] if len(left) == 1
                          else "Clips %s were" % ", ".join(str(r["clip"]) for r in left),
                          "; ".join("clip %d's white is %.2f stops from %s" % (
                              r["clip"], r["left_as_shot"]["gap_stops"], r["left_as_shot"]["from"]) for r in left),
                          "it" if len(left) == 1 else "them", against, [r["clip"] for r in left])}
        if science == "rcm":
            space = str(call(project, "GetSetting", "colorSpaceTimeline", default="") or "")
            if space and "DaVinci WG" not in space and "DaVinci Wide Gamut" not in space:
                out["warning"] = ("The timeline colour space is %s. NOLGIA's looks are made for DaVinci WG/Intermediate: "
                                  "set it in Project Settings > Color Management, or use a project that is not colour "
                                  "managed, for the looks to look as they should." % space)
        if science != "yrgb":
            out["note"] = ("The project is colour managed (%s), so CST IN and CST OUT are left to Resolve and "
                           "correction was not measured; the look matches the project's working space%s." % (
                               mode, " (ACEScct), and SKIN and the optional steps are left empty, as they work in "
                               "DaVinci Wide Gamut" if science == "aces" else ""))
        return fit_result(out)

    # .......................................................... the finished picture

    def finished_pictures(self, clips, project, tl, facts, folder, args, science, stats):
        """{clip: finished_picture}: each graded clip's frames with every node on, read against the colour standard's
        table for the final picture (scopes.py). It only reads: no wheel moves and no node is switched.

        No node needs switching: every export before this one has every node after EXPOSURE off (the measurement),
        but a tree applied from a .drx has every node on, and verify switches those back on after its own
        measurement. So the frame exported here is the tree as the grade leaves it, which is also what the viewer
        shows."""
        if science != "yrgb":
            why = ("the project is colour managed, so Resolve's own output transform makes the display picture and "
                   "the plugin does not know the still's colour space; it reads the finished picture only where its "
                   "own CST OUT makes Rec.709")
            return dict((n, {"read": False, "why": why}) for n, _ in clips)
        out = {}
        for n, item in clips:
            try:
                out[n] = self.finished_picture(n, item, project, tl, facts, folder, args, stats.get(n))
            except Exception as err:  # one clip's check never fails the grade
                out[n] = {"read": False, "why": "the check stopped: %s" % err}
        return out

    def finished_picture(self, n, item, project, tl, facts, folder, args, st):
        """One clip: the same frames the grade measured (frame_offsets), no more."""
        skin_at = (st or {}).get("skin_at") or {}
        stills, skin, failed = [], [], None
        for k, offset in enumerate(self.frame_offsets(item, facts, args["frames"])):
            path = os.path.join(folder, "f%d.tif" % k)
            if not self.ops.set_playhead(tl, self.ops.offset_timecode(facts, offset)):
                failed = "DaVinci Resolve did not move the playhead to its frames"
                continue
            if not self.ops._export_still(project, path):
                failed = "DaVinci Resolve exported no frame"
                continue
            still = None
            try:
                still = S.read_still(path)
            except Exception as err:
                failed = "its still could not be read: %s" % err
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            if still is None:
                continue
            stills.append(still)
            grid = still["grid"]
            skin.extend(grid[i] for i in skin_at.get(k, ()) if i < len(grid))
        if not stills:
            return {"read": False, "why": failed or "no frame"}
        if st is None:
            skin_why = "the grade did not measure this clip (correct was off), so it knows no skin in it"
        elif not st.get("ok"):
            skin_why = "the grade could not measure this clip (%s)" % st.get("why")
        else:
            skin_why = "the grade's measurement found no skin in this clip's frames"
        out = S.check(stills, skin, skin_why)
        say = S.sentence(n, out)
        if say:
            out["say"] = say
        return out

    def corrections(self, clips, stats, args, prefer=None):
        """{clip: ((r, g, b) balance stops, exposure stops, what it matched on)}.

        Colour: the clip's white (the least saturated bright pixels) and its skin (found after the white's cast is
        taken out, so a cast cannot change which pixels count), averaged when both are there. Exposure: the median
        of what white, skin and key each say, so one of them caught out by the framing cannot decide alone.
        Matching takes each clip's colour and level to the hero's; the hero keeps its own unless neutral_hero.

        A colour move wider than BALANCE_TRUST_STOPS is not made (see the constant): that clip is left as it was
        shot, with "left_as_shot" in its third value saying how far off its white is and what the move would have
        been. Its level is left too, since its skin was found after taking that same "cast" out. A clip named in
        `trust_white` is corrected whatever the gap."""
        good = {n: s for n, s in stats.items() if s.get("ok")}
        hero = args["match"] if args["match"] in good else None
        mode = args["exposure"]
        if mode == "auto":
            mode = "match" if hero else "even"
        clamp = lambda v, m: max(-m, min(m, v))

        def casts(s):
            out = {"white": M.cast_stops(s["white"])}
            if "skin" in s:
                out["skin"] = M.cast_stops(s["skin"])
            return out

        def levels(s):
            out = {"white": math.log2(max(s["white_y"], 1e-6)), "key": math.log2(max(s["key"], 1e-6))}
            if "skin" in s:
                out["skin"] = math.log2(max(s["skin_y"], 1e-6))
            return out

        trusted = set(args.get("trust_white") or ())
        gap = lambda move: max(move) - min(move)
        far = lambda n, move: gap(move) > BALANCE_TRUST_STOPS and n not in trusted
        zero = [0.0, 0.0, 0.0]
        hero_bal = zero
        if hero and args["neutral_hero"] and not far(hero, M.cast_stops(good[hero]["white"])):
            hero_bal = M.cast_stops(good[hero]["white"])
        # Colour first: each clip's own move, and whether it is one the correction makes on its own.
        colour = {}
        for n, _ in clips:
            s = good.get(n)
            if s is None:
                continue
            if hero and n != hero:
                mine, theirs = casts(s), casts(good[hero])
                keys = [k for k in ("white", "skin") if k in mine and k in theirs]
                move = [sum(mine[k][c] - theirs[k][c] for k in keys) / len(keys) for c in range(3)]
                on, to = "+".join(keys), "clip %s's" % hero
            elif hero:
                move = M.cast_stops(s["white"]) if args["neutral_hero"] else zero
                on, to = "hero (white made neutral)" if args["neutral_hero"] else "hero (kept)", "neutral"
            else:
                move, on, to = M.cast_stops(s["white"]), "white", "neutral"
            if far(n, move):
                colour[n] = (None, on, {"gap_stops": round(gap(move), 2), "from": to,
                                        "would_have_moved_stops": [round(m, 3) for m in move]})
            else:
                colour[n] = (move, on, None)
        whites = sorted(levels(good[n])["white"] for n in colour if colour[n][0] is not None)
        median_white = whites[len(whites) // 2] if whites else 0.0
        out = {}
        for n, _ in clips:
            if n not in colour:
                continue
            s = good[n]
            move, on, left = colour[n]
            if left:
                # Nothing of its own is believed, so nothing of its own is moved; a matched clip still takes the
                # hero's correction (the same camera and light).
                keep = "kept: its white is %.2f stops from %s, too far to trust; set it by eye" % (
                    left["gap_stops"], left["from"])
                bal = hero_bal if (hero and n != hero) else zero
                out[n] = ([clamp(b, MAX_BALANCE_STOPS) for b in bal], 0.0,
                          {"colour": keep, "exposure": "kept: set it by eye", "left_as_shot": left})
                continue
            bal = [move[c] + hero_bal[c] for c in range(3)] if (hero and n != hero) else move
            bal = [clamp(b, MAX_BALANCE_STOPS) for b in bal]
            if mode == "keep" or (hero and n == hero):
                exp, lon = 0.0, "kept"
            elif mode == "match" and hero:
                exp, lon = self.level_match(s, good[hero], (prefer or {}).get(n))
                exp = clamp(exp, MAX_EXPOSURE_STOPS)
            else:  # even: halfway to the clips' median white level, at most a stop
                exp, lon = clamp(0.5 * (median_white - levels(s)["white"]), 1.0), "white, halfway to the clips' median"
            out[n] = (bal, exp, {"colour": on, "exposure": lon})
        return out

    @staticmethod
    def level_match(s, hero, prefer=None):
        """Stops that take clip s to the hero's level. The white leads (bright neutral things are the steadiest
        across framings); skin is averaged in when it agrees within half a stop; the key only when neither white
        is usable, and never when the frame is mostly near black (night), where it reads noise."""
        white_ok = s["white_saturation"] < 0.25 and hero["white_saturation"] < 0.25
        white = math.log2(max(hero["white_y"], 1e-6) / max(s["white_y"], 1e-6))
        skin = None
        if "skin_y" in s and "skin_y" in hero:
            skin = math.log2(hero["skin_y"] / s["skin_y"])
        if prefer:  # the check after a pass measures the way the pass did
            if prefer == "white and skin" and skin is not None:
                return (white + skin) / 2.0, prefer
            if prefer == "skin" and skin is not None:
                return skin, prefer
            if prefer == "key":
                return math.log2(hero["key"] / s["key"]), prefer
            return white, prefer
        if white_ok:
            if skin is not None and abs(skin - white) <= 0.5:
                return (white + skin) / 2.0, "white and skin"
            return white, "white"
        if skin is not None:
            return skin, "skin"
        if min(s["key"], hero["key"]) > 0.01:
            return math.log2(hero["key"] / s["key"]), "key"
        return white, "white (low confidence)"

    def verify(self, clips, project, tl, facts, folder, results, args, corrections, cameras, science, look_path,
               steps=None):
        """Measure each clip again through CST IN, BALANCE and EXPOSURE; correct once more what is left. Returns
        {clip: (balance, exposure)} for the clips it moved again."""
        after = {}
        moved = {}
        for n, item in clips:
            if n not in corrections:
                continue
            g = call(item, "GetNodeGraph")
            off = self.nodes_after_exposure(g)
            for i in off:
                call(g, "SetNodeEnabled", i, False)
            after[n] = self.still_stats(project, tl, facts, self.frame_offsets(item, facts, args["frames"]), folder)
            for i in off:
                call(g, "SetNodeEnabled", i, True)
        target = self.corrections(clips, {n: s for n, s in after.items()}, args,
                                  prefer={n: c[2].get("exposure") for n, c in corrections.items()})
        hero = args["match"]
        for n, item in clips:
            if n not in target or n not in corrections:
                continue
            if corrections[n][2].get("left_as_shot"):
                continue  # nothing of its own was moved, so there is nothing of its own left to correct
            residual_bal, residual_exp, _ = target[n]
            if target[n][2].get("left_as_shot"):
                continue
            if not (hero and args["exposure"] in ("auto", "match")):
                residual_exp = 0.0  # "even" and "keep" set exposure once; only a match has a target to settle on
            if hero and n == hero:
                residual_bal, residual_exp = ((0.0, 0.0, 0.0) if not args["neutral_hero"] else residual_bal), 0.0
            bal, exp, _ = corrections[n]
            results[n]["residual_after_first_pass"] = {"balance_stops": [round(b, 3) for b in residual_bal],
                                                       "exposure_stops": round(residual_exp, 3),
                                                       "matched_on": target[n][2]}
            if after.get(n, {}).get("ok"):
                st = after[n]
                results[n]["residual_after_first_pass"]["measured"] = {
                    "white_level": round(st["white_y"], 4), "white_saturation": round(st["white_saturation"], 3),
                    "skin_level": round(st.get("skin_y", 0), 4), "key": round(st["key"], 4)}
            if max(abs(b) for b in residual_bal) > 0.03 or abs(residual_exp) > 0.03:
                bal = [max(-MAX_BALANCE_STOPS, min(MAX_BALANCE_STOPS, b + r)) for b, r in zip(bal, residual_bal)]
                exp = max(-MAX_EXPOSURE_STOPS, min(MAX_EXPOSURE_STOPS, exp + residual_exp))
                camera = cameras[n][0] or "rec709"
                self.apply_nodes(item, self.tree(camera, science, bal, exp, args, look_path, steps), facts, folder,
                                 "fix%d" % n)
                results[n]["balance_stops"] = [round(b, 3) for b in bal]
                results[n]["exposure_stops"] = round(exp, 3)
                results[n]["second_pass"] = True
                moved[n] = (bal, exp)
        return moved


def _unchanged(text):
    """A refusal's words, ending in "Nothing was changed." once."""
    return text if "Nothing was changed" in text else text + " Nothing was changed."


def fit_result(out):
    """The answer, with each clip's finished picture cut to the rows outside the table if it would be too long."""
    if len(json.dumps(out, separators=(",", ":"), default=str)) <= RESULT_ROOM:
        return out
    for clip in out.get("clips") or []:
        picture = clip.get("finished_picture")
        if picture and picture.get("read"):
            clip["finished_picture"] = {"read": True, "outside": picture.get("outside", [])}
    if out.get("finished_picture"):
        out["finished_picture"]["trimmed"] = (
            "The answer was too long for every clip's numbers: each clip keeps only the rows that sit outside the "
            "table, and say has the first %d clips' sentences." % S.SAY_CLIPS)
    return out


def _lut_brief(entry):
    out = {k: entry.get(k) for k in ("id", "name", "group", "folder", "input", "output", "path")}
    if entry.get("note"):
        out["note"] = entry["note"]
    return out
