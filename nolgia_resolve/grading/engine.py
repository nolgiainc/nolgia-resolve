# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The `grade` command: colour managed, corrected, matched and graded clips, as
labelled nodes a colourist can keep working on.

Every graded clip gets a new local color version (NOLGIA grade, NOLGIA grade 2,
...), so the person's own grade stays in the clip's Versions menu, and in it
this node tree, applied with Graph.ApplyGradeFromDRX:

    01 CST IN    camera log to DaVinci Wide Gamut / Intermediate: Resolve FX Color Space Transform (cst.py),
                 tone mapping DaVinci; a DCTL with `transform: "dctl"`, and for Rec.709 clips under a look that
                 ends on a display (they get the version with the top held, dctl.cst_in_rec709_held)
    02 BALANCE   white balance: the Offset wheel, per channel (CDL offset, in log), plus `balance_trim`
    03 EXPOSURE  exposure: the Offset wheel, all channels (one stop = 0.0733 in DI), plus `exposure_trim`
    04 REF TONE  the match to reference pictures, black, mid and white per channel (refmatch.py; empty unless
                 `reference`)
    05 REF COLOR the match to reference pictures, chroma in shadows, mids and highlights (refmatch.py; empty
                 unless `reference`)
    06 CONTRAST  Primaries Contrast around DI mid grey (pivot 0.336)
    07 SAT       Primaries Saturation
    08 LUMA SAT  saturation against luma (steps.py; empty unless asked)
    09 HUE       hue bands (steps.py; empty unless asked)
    10 SKIN      the skin line DCTL
    11 VIGNETTE  (steps.py; empty unless asked)
    12 SKY       a gradient from the top that only the sky takes (steps.py; empty unless asked)
    13 HALATION  (steps.py; empty unless asked)
    14 GRAIN     always empty: the place for grain added by hand (steps.GRAIN_REFUSED says why; `grain` is made
                 elsewhere, see below)
    15 LOOK      a look from the NOLGIA library at a strength (a DCTL around its LUT)
    16 CST OUT   DWG/DI to Rec.709: Resolve FX Color Space Transform, tone mapping DaVinci, no gamut mapping;
                 NOLGIA's display rendering (a DCTL) with `transform: "dctl"` and under a look that ends on a
                 display (a print, a reversal, a LUT that ends on Rec.709), which comes back to DWG/DI through that
                 rendering's exact inverse and shows as made only through it. Output gamma Rec.709-A when
                 DaVinci Resolve runs on macOS, Gamma 2.4 on Windows and Linux, unless `output_gamma` says
                 (cst.output_gamma); the DCTL has a Rec.709-A file too

Balance and exposure are measured from the clip's own frames, in scene light,
after CST IN: the white of the least saturated bright pixels, and the key
(the mid-tones' geometric mean brightness). Matching moves each clip's white
and level to the hero clip's, with the whole picture as a second witness of
its colour on the first pass (WHOLE_ALIKE_STOPS); with `scenes`, each scene's
clips to its own hero, all in one call. A level further than EXPOSURE_TRUST_STOPS from its
hero's is taken as another light and kept. Nodes are found by their labels.

Last, the finished picture: the same frames exported with every node on, as
the viewer shows them, read against the colour standard's table for the final
picture (scopes.py). That only reports: flags for a person, never a move.

Grain (`grain`, off unless asked) is not a node: it is Fusion's own Film Grain, in a Fusion composition named
"NOLGIA grain" that the grade adds to each clip (MediaIn1, the tool NolgiaGrain, MediaOut1) after the nodes are set
(the reference match too) and before the finished picture is read. The Fusion page feeds the Color page, so the grain sits under the whole
grade. A clip with a Fusion composition of its own is left as it is. See the end of this file.
"""

import json
import math
import os
import shutil
import tempfile
import time

from ..core.commands import CommandError
from . import camera as K
from . import colour as C
from . import cst
from . import drx
from . import exposurehint as EH
from . import fx as FX
from . import library
from . import looks as L
from . import measure as M
from . import reference as R
from . import refmatch as RM
from . import scopes as S
from . import steps as T
from . import userluts

ACTIONS = ("looks", "inspect", "apply", "look", "fx")
CLIP_SCOPES = ("all", "selected", "current")
# The cameras CST IN converts from: a log Resolve's Color Space Transform has (colour.CAMERAS), one only the maker's
# own LUT converts (camera.MAKER_LUTS), or rec709, a picture that is not log.
CAMERA_CHOICES = tuple(C.CAMERAS) + tuple(K.MAKER_LUTS) + ("rec709",)
CAMERA_ALIASES = {"slog3": "slog3", "logc3": "logc3", "logc": "logc3", "logc4": "logc4", "vlog": "vlog", "clog2": "clog2",
                  "canonlog2": "clog2", "clog3": "clog3", "canonlog3": "clog3", "bmdfilm5": "bmdfilm5",
                  "bmdfilm": "bmdfilm5", "blackmagicfilm": "bmdfilm5", "applelog": "applelog", "rec709": "rec709",
                  "rec.709": "rec709", "auto": "auto", "flog": "flog", "fujiflog": "flog", "flog2": "flog2",
                  "dlog": "dlog", "djidlog": "dlog", "nlog": "nlog", "nikonnlog": "nlog", "flog2c": "flog2c",
                  "slog3sg3": "slog3sg3", "slog3sgamut3": "slog3sg3", "log3g10": "log3g10", "redlog3g10": "log3g10",
                  "dlogm": "dlogm", "djidlogm": "dlogm", "omlog400": "omlog400", "omlog": "omlog400"}
MAX_CLIP_CAMERAS = 500
EXPOSURE_MODES = ("auto", "match", "even", "keep")
# CST IN and CST OUT: Resolve's own Color Space Transform (native) or NOLGIA's DCTLs (dctl), the path before 0.3.7.
TRANSFORMS = {"native": "native", "resolve": "native", "cst": "native", "colorspacetransform": "native",
              "dctl": "dctl", "nolgia": "dctl"}
LABELS = ("CST IN", "BALANCE", "EXPOSURE", "REF TONE", "REF COLOR", "CONTRAST", "SAT", "LUMA SAT", "HUE", "SKIN",
          "VIGNETTE", "SKY", "HALATION", "GRAIN", "LOOK", "CST OUT")
MEASURED = ("CST IN", "BALANCE", "EXPOSURE")  # the nodes left on while a clip is measured; the rest are switched off
REF_LABELS = ("REF TONE", "REF COLOR")
# The frames with REF TONE and REF COLOR on are read again (TWIN_TRIES times, TWIN_WAIT s apart) while their mean
# difference from the nodes' Python twins is over TWIN_GAP (DI code values; the DCTLs and twins agree to ~0.0005).
TWIN_GAP = 0.003
TWIN_TRIES = 4
TWIN_WAIT = 0.5  # the match to reference pictures (NOL-2878): empty when none is given
# A recipe fills the general settings of a grade that was made and approved, each still overridable; a shot's own
# settings (its exposure and balance trims, hue bands, sky; `per_clip` gives them clip by clip) are always given.
# "film print": golden hour daylight under a film print look (a LUT that takes Cineon log, such as DaVinci Resolve's
# own Rec709 Kodak 2383 D65). Its grain (0.003) is not in it: `grain: "light"` is measured to match it, made by
# Fusion's own Film Grain under the grade (GRAIN_LIGHT).
RECIPES = {
    "film print": {"contrast": 0.90, "saturation": 0.95, "hold_top": True, "vignette": -0.25, "halation": 0.15,
                   "luma_sat": {"shadows": 0.75, "shadow_end": 0.20, "top": 0.85, "top_start": 0.52,
                                "top_end": 0.68}},
}
# The settings a recipe fills, as the person reads them before the click (the answer's recipe.filled keeps the names).
FILLED_SAID = {"hold_top": "the top of the range held", "luma_sat": "saturation against luma"}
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
# The widest level move, in stops, the correction makes on its own. Two shots of one scene in one light sit within it
# (a camera's exposure drifting, a cloud, a wider framing). Past it the clip is as likely shot in another light (a dark
# forest against a sunlit one, a snow field against a face in the shade) as badly exposed, and lifting a dark scene to a
# bright one washes it out. So the clip's exposure is kept (its colour is still matched when it is within its own trust)
# and named for the person; `exposure: "match"` makes the move all the same, up to MAX_EXPOSURE_STOPS.
EXPOSURE_TRUST_STOPS = 1.0
# The whole picture as a second witness of a matched clip's colour (gap 3 of the colour standard). White and skin pick
# their points by how they look, and a camera's warm or cool cast changes which points those are: with a real white
# balance difference between two shots of a scene they see only part of it, so the match leaves a third to two thirds
# of it in place, and past BALANCE_TRUST_STOPS the clip is left as shot. Every point of four bands of brightness
# (measure.bands) follows such a cast in full. The
# whole picture is believed only when its bands ask for one move within WHOLE_ALIKE_STOPS (the two frames differ by a
# gain, not by what is in them) and the clip is in its hero's light (within EXPOSURE_TRUST_STOPS by the white and by
# the key): another place's light also moves every band. Believed and further than WHOLE_AGREE_STOPS from what white
# and skin ask, its move goes on first and white and skin, read again with it on, refine it once; believed and
# agreeing, a move past BALANCE_TRUST_STOPS is made, since the cast is in every part of the picture. Anything else is
# white and skin's match, as before. Measured offline on generated Rec.709 footage only (40 clips; the thresholds rest
# on 27 hero pairs): on 110 pairs of shots of a scene with no error none changes (the widest gap between the two
# witnesses there was 0.26 stop), and of 156 known warm or cool errors the clips left with more than 0.3 stop fell
# from 32 to 13 and those left as shot from 43 to 13.
WHOLE_ALIKE_STOPS = 0.30
WHOLE_AGREE_STOPS = 0.30
WHOLE_BANDS_NEEDED = 3  # bands read in both the clip and its hero; fewer, and there is no whole picture to ask
WHOLE_MATCHED = " with the rest of the picture matched"  # a clip left as shot after the whole picture's move was tried
# When no white is usable and skin is the only reading of a clip's level, the key must say the same within this many
# stops: warm foliage or an orange vest passes the skin test on a frame with no person in it.
WITNESS_AGREE_STOPS = 0.5
# A command's result reaches NOLGIA only under 1 MB (core.commands.MAX_RESULT_BYTES). When a long timeline's answer
# would pass this, each clip's finished picture keeps only the rows outside the table, so the check never fails a grade.
RESULT_ROOM = 900 * 1000
# inspect reads the settings of the Resolve FX on this many clips a call (each a gallery still, exported and decoded).
INSPECT_STILLS = 10
CAMERA_FRAMES = 3  # frames read to tell a log picture from one that is not (camera.log_verdict)
CAMERAS_NOTE = ("Each clip's camera_sure says whether NOLGIA knows its camera: from the camera's own metadata, or from "
                "a picture that measures clearly. Ask the person only about clips where it is false (camera_ask has "
                "the question and camera_choices the answers), then grade with their answers as `cameras`.")
FX_NOTE = ("DaVinci Resolve's scripting names the Resolve FX on a node (GetToolsInNode) but cannot read its settings "
           "or add one. NOLGIA reads the settings from a gallery still of the clip's grade, exported as .drx and "
           "decoded (the still is deleted after), and adds a Resolve FX by applying a .drx (action fx).")
# A shot's own settings: what `per_clip` may give one clip in place of the call's own. Everything else (the look, the
# general settings) stays one per call.
SHOT_OWN = ("exposure_trim", "balance_trim", "hue_bands", "sky")
GENERAL = "the look, luma_sat, vignette, halation, contrast and saturation"
MAX_PER_CLIP = 200
# Scenes: groups of clips each corrected on its own, with its own hero (`match`) or none, in one call.
SCENE_KEYS = ("clips", "match", "correct")
MAX_SCENES = 100
SCENE_SHAPE = ("`scenes` is a list of scenes, each {\"clips\": [clip numbers], \"match\": its hero's clip number "
               "(optional), \"correct\": false to leave its balance and exposure as shot (optional)}; 1 is the first "
               "clip on the timeline, as the Color page numbers them.")
# Scenes and reference pictures in one call (NOL-2942): the reference match fits one match on a hero and gives it to
# every clip, or fits each clip on its own; scenes give each place its own hero and light. Which hero's fit a scene
# would take is not defined, so the call is refused before anything is read or changed, with the way to do it.
SCENES_AND_REFERENCE = ("`scenes` and `reference` do not go together in one call: the reference match fits one match "
                        "on a hero and gives it to every clip, and scenes give each place its own hero. Grade each "
                        "scene in its own call, with its clips as `clips`, its hero as `match` and the `reference`.")
# What level_match says when it makes no move: no reading of the level can be trusted.
READINGS_DISAGREE = "exposure kept: the readings disagree"
SKIN_ALONE = "exposure kept: the skin reading alone, and the frame too dark for its key to confirm it"
# The request window shows this many characters of what describe says (panel.MAX_CODE_CHARS) and cuts the rest; the
# per clip lines are grouped before any would be cut.
WINDOW_TEXT_ROOM = 200000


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


def _balance_trim(value):
    """[r, g, b] stops added on 02 BALANCE, each -1 to 1; None when not given or all zero."""
    if value in (None, "", False):
        return None
    shape = ("`balance_trim` is three numbers [r, g, b], each -1 to 1 stop, added on 02 BALANCE on top of the "
             "balance the correction sets.")
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise CommandError(shape)
    trim = []
    for i, v in enumerate(value, start=1):
        t = _number({"v": v}, "v", -1.0, 1.0, name="balance_trim[%d]" % i)
        if t is None:
            raise CommandError(shape)
        trim.append(t)
    return tuple(trim) if any(trim) else None


def _shot_own(args, key):
    """One of a shot's own settings (SHOT_OWN), checked: the call's own, or the same rules on a per_clip entry.
    An exposure trim of 0, a balance trim of None and a hue_bands or sky of None are none."""
    if key == "exposure_trim":
        return _number(args, "exposure_trim", -3.0, 3.0, 0.0)
    if key == "balance_trim":
        return _balance_trim(args.get("balance_trim"))
    if key == "hue_bands":
        return _hue_bands(args["hue_bands"]) if args.get("hue_bands") not in (None, "", False, []) else None
    return _sky(args["sky"]) if args.get("sky") not in (None, "", False) else None


def _clips_said(numbers):
    """"clip 2", "clips 2 and 4", "clips 2, 4 and 5"."""
    return S._clip_list(list(numbers))


def _graded_said(graded):
    """The clips a call grades, in words: all of them up to 12, else how many and the first ten."""
    return _clips_said(graded) if len(graded) <= 12 else "%d clips (%s and %d more)" % (
        len(graded), ", ".join(str(c) for c in graded[:10]), len(graded) - 10)


def _not_graded(missing, graded):
    """The refusal for per_clip clips the call does not grade (graded: the numbers it does grade, in order)."""
    what = _graded_said(graded)
    return ("%s %s own settings in `per_clip`, but this call does not grade %s: it grades %s. Give settings only "
            "for clips the call grades." % (_clips_said(missing).capitalize(), "has its" if len(missing) == 1
                                            else "have their", "it" if len(missing) == 1 else "them", what))


def _per_clip(value, clips, match):
    """{clip number: {setting: value}}, in clip order, for the shots given settings of their own (SHOT_OWN), each
    checked by the rules the call's own setting is. clips: the call's clip numbers when it lists them (then a clip it
    does not grade is refused here), else None (apply checks them against the timeline)."""
    if value in (None, "", False) or value == {}:
        return None
    if not isinstance(value, dict):
        raise CommandError("`per_clip` is an object keyed by clip number as the Color page numbers them "
                           "({\"2\": {...}, \"3\": {...}}), each holding a shot's own settings: exposure_trim, "
                           "balance_trim, hue_bands, sky.")
    if len(value) > MAX_PER_CLIP:
        raise CommandError("`per_clip` gives settings for at most %d clips; it has %d. Grade the others in another "
                           "call." % (MAX_PER_CLIP, len(value)))
    out = {}
    for key, entry in value.items():
        n = key if isinstance(key, int) and not isinstance(key, bool) else None
        if isinstance(key, str) and key.strip().isdigit() and key.strip().isascii():
            n = int(key.strip())
        if n is None or n < 1:
            raise CommandError("`per_clip` is keyed by clip number (1 is the first clip on the timeline, as the "
                               "Color page numbers them); %r is not one." % (key,))
        if n in out:
            raise CommandError("`per_clip` gives clip %d twice." % n)
        if not isinstance(entry, dict):
            raise CommandError("Clip %d's entry in `per_clip` is an object of a shot's own settings: exposure_trim, "
                               "balance_trim, hue_bands or sky." % n)
        if not entry:
            raise CommandError("Clip %d's entry in `per_clip` is empty: give it one or more of a shot's own settings "
                               "(exposure_trim, balance_trim, hue_bands, sky), or leave the clip out." % n)
        unknown = sorted(k for k in entry if k not in SHOT_OWN)
        if unknown:
            raise CommandError("Clip %d's entry in `per_clip` has %s: a clip's entry takes only a shot's own "
                               "settings, which are exposure_trim, balance_trim, hue_bands and sky. The general "
                               "settings, %s, stay one per call." % (n, " and ".join("`%s`" % k for k in unknown),
                                                                     GENERAL))
        own = {}
        for field in SHOT_OWN:
            if field in entry:
                try:
                    own[field] = _shot_own(entry, field)
                except CommandError as err:
                    raise CommandError("Clip %d in `per_clip`: %s" % (n, err))
        out[n] = own
    if clips is not None:
        graded = sorted(set(clips) | ({match} if match else set()))
        missing = sorted(n for n in out if n not in graded)
        if missing:
            raise CommandError(_not_graded(missing, graded))
    return dict(sorted(out.items()))


def _scenes_outside(missing, graded):
    """The refusal for scene clips the call does not grade (graded: the numbers it does grade, in order)."""
    what = _graded_said(graded)
    return ("%s %s in `scenes`, but this call does not grade %s: it grades %s. Every scene's clips must be among the "
            "call's clips; leave `clips` out and the call grades the scenes' clips." % (
                _clips_said(missing).capitalize(), "is" if len(missing) == 1 else "are",
                "it" if len(missing) == 1 else "them", what))


def _no_scenes(value):
    """Whether `scenes` gives no scene: not given, or an empty list."""
    return value in (None, "", False) or (isinstance(value, (list, tuple)) and not value)


def _scenes(value, action, match, clips):
    """[{scene, clips, match, correct}] in the order given (scene counts from 1, clips in timeline order), each checked;
    None when not given. clips: the call's clip numbers when it lists them (then every scene clip must be one), else
    None (apply checks them against the clips it grades). A scene's correct is None unless it gives one."""
    if _no_scenes(value):
        return None
    if not isinstance(value, (list, tuple)):
        raise CommandError(SCENE_SHAPE)
    if action != "apply":
        raise CommandError("`scenes` goes with action \"apply\": it groups the clips the correction balances and "
                           "matches.")
    if match:
        raise CommandError("`scenes` and the call's own `match` do not go together: give each scene its own hero, as "
                           "`match` inside the scene ({\"clips\": [3, 4, 9], \"match\": 4}).")
    if len(value) > MAX_SCENES:
        raise CommandError("`scenes` holds at most %d scenes; it has %d. Grade the others in another call."
                           % (MAX_SCENES, len(value)))
    out, where = [], {}
    for k, scene in enumerate(value, start=1):
        if not isinstance(scene, dict):
            raise CommandError("Scene %d is not an object. %s" % (k, SCENE_SHAPE))
        unknown = sorted(str(key) for key in scene if key not in SCENE_KEYS)
        if unknown:
            raise CommandError("Scene %d has %s: a scene takes only clips, match and correct. Every other setting "
                               "stays one per call, or is a shot's own in `per_clip`."
                               % (k, " and ".join("`%s`" % u for u in unknown)))
        numbers = scene.get("clips")
        if numbers in (None, "", [], ()):
            raise CommandError("Scene %d is empty: give it its clips, as {\"clips\": [4, 5]}, or leave the scene out."
                               % k)
        if (not isinstance(numbers, (list, tuple)) or len(numbers) > 500
                or not all(isinstance(c, int) and not isinstance(c, bool) and c >= 1 for c in numbers)):
            raise CommandError("Scene %d's `clips` is a list of clip numbers (1 is the first clip on the timeline, as "
                               "the Color page numbers them)." % k)
        mine = set()
        for c in numbers:
            if c in mine:
                raise CommandError("Scene %d gives clip %d twice." % (k, c))
            if c in where:
                raise CommandError("Clip %d is in scene %d and in scene %d: a clip is in one scene only, the one whose "
                                   "light it was shot in." % (c, where[c], k))
            mine.add(c)
            where[c] = k
        hero = scene.get("match")
        if hero in (None, "", False):
            hero = None
        elif isinstance(hero, bool) or not isinstance(hero, int) or hero < 1:
            raise CommandError("Scene %d's `match` is the number of its hero clip, one of its own clips." % k)
        elif hero not in mine:
            raise CommandError("Scene %d's `match` is clip %d, which is not one of its clips (%s): a scene's hero is "
                               "one of its own clips." % (k, hero, ", ".join(str(c) for c in sorted(mine))))
        correct = scene.get("correct")
        if correct is not None and not isinstance(correct, bool):
            raise CommandError("Scene %d's `correct` is true or false (false leaves its balance and exposure as shot)."
                               % k)
        out.append({"scene": k, "clips": sorted(mine), "match": hero, "correct": correct})
    if len(where) > 500:
        raise CommandError("`scenes` hold at most 500 clips in all; they have %d." % len(where))
    if clips is not None:
        missing = sorted(c for c in where if c not in clips)
        if missing:
            raise CommandError(_scenes_outside(missing, list(clips)))
    return out


def scene_groups(numbers, args):
    """The groups the correction works on, each on its own: [{scene, clips, match, correct, rest}], clips in the order
    of numbers (the clip numbers graded). With no `scenes`, one group (scene None): every clip, the call's hero. With
    `scenes`, each scene, then the graded clips in no scene as one more scene with no hero (rest true). A scene's
    correct is its own when it gives one, else the call's."""
    scenes = args.get("scenes")
    if not scenes:
        return [{"scene": None, "clips": list(numbers), "match": args.get("match"),
                 "correct": args.get("correct", True), "rest": False}]
    groups, inside = [], set()
    for s in scenes:
        mine = set(s["clips"])
        inside |= mine
        groups.append({"scene": s["scene"], "clips": [n for n in numbers if n in mine], "match": s["match"],
                       "correct": args.get("correct", True) if s["correct"] is None else s["correct"], "rest": False})
    rest = [n for n in numbers if n not in inside]
    if rest:
        groups.append({"scene": len(scenes) + 1, "clips": rest, "match": None, "correct": args.get("correct", True),
                       "rest": True})
    return groups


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
    given_scenes = not _no_scenes(args.get("scenes"))
    if given_scenes and args.get("clips") in (None, ""):
        # With scenes and no clips, the call grades the scenes' clips.
        clips = None
        out["clips"] = None
    elif isinstance(clips, (list, tuple)):
        if not clips or len(clips) > 500 or not all(isinstance(c, int) and not isinstance(c, bool) and c >= 1 for c in clips):
            raise CommandError("`clips` is \"all\", \"selected\", \"current\" or a list of clip numbers (1 is the "
                               "first clip on the timeline, as the Color page numbers them).")
        out["clips"] = list(clips)
    else:
        clips = str(clips or "all").strip().lower()
        if clips not in CLIP_SCOPES:
            raise CommandError("`clips` is \"all\", \"selected\", \"current\" or a list of clip numbers.")
        out["clips"] = clips
    camera = camera_choice(args.get("camera") or "auto")
    if camera is None:
        raise CommandError("`camera` is auto or one of: %s." % ", ".join(CAMERA_CHOICES))
    out["camera"] = camera
    out["cameras"] = _clip_cameras(args.get("cameras"), action)
    transform = str(args.get("transform") or "native").strip().lower().replace(" ", "")
    if transform not in TRANSFORMS:
        raise CommandError("`transform` is \"native\" (CST IN and CST OUT are DaVinci Resolve's own Color Space "
                           "Transform) or \"dctl\" (NOLGIA's own DCTLs).")
    out["transform"] = TRANSFORMS[transform]
    gamma = cst.gamma_choice(args.get("output_gamma"))
    if gamma is None:
        raise CommandError("`output_gamma` is CST OUT's output gamma: \"gamma 2.4\", \"rec709-a\" (Rec.709-A) or "
                           "\"auto\" (the default: Rec.709-A when DaVinci Resolve runs on macOS, Gamma 2.4 on "
                           "Windows and Linux).")
    if gamma != "auto" and action not in ("apply", "fx"):
        raise CommandError("`output_gamma` sets CST OUT's output gamma: it goes with action \"apply\" (a new "
                           "grade) or \"fx\" (CST OUT on a grade already made).")
    out["output_gamma"] = gamma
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
    # Scenes, each corrected on its own with its own hero; only an apply has them, and only when given.
    scenes = _scenes(args.get("scenes"), action, out["match"],
                     out["clips"] if isinstance(out["clips"], list) else None)
    if scenes:
        out["scenes"] = scenes
        if out["clips"] is None:
            out["clips"] = sorted(c for s in scenes for c in s["clips"])
    look = args.get("look")
    if look not in (None, ""):
        look = str(look).strip()
        if look.lower() in ("none", "off"):
            out["look"] = "none"
        else:
            found = L.find(look)
            if found is None:
                raise CommandError("There is no look called %r. Ask with action \"looks\" for the list." % look)
            out["look"] = found.slug
    else:
        out["look"] = None
    lut = args.get("lut")
    out["lut"] = str(lut).strip() if lut not in (None, "") else None
    if out["lut"] and out["look"] not in (None, "none"):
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
    out["exposure_trim"] = _shot_own(args, "exposure_trim")
    out["balance_trim"] = _shot_own(args, "balance_trim")
    out["hold_top"] = True if args.get("hold_top") in (None, "") else bool(args["hold_top"])
    out["luma_sat"] = _luma_sat(args["luma_sat"]) if args.get("luma_sat") not in (None, "", False) else None
    out["hue_bands"] = _shot_own(args, "hue_bands")
    out["vignette"] = _number(args, "vignette", -2.0, 1.0, 0.0)
    out["sky"] = _shot_own(args, "sky")
    out["halation"] = _number(args, "halation", 0.0, 1.0, 0.0)
    out["grain"] = _grain(args.get("grain"), action, out["camera"])
    # A shot's own settings, clip by clip, each in place of the call's own for that clip.
    out["per_clip"] = _per_clip(args.get("per_clip"), out["clips"] if isinstance(out["clips"], list) else None,
                                out["match"])
    out["reference"] = R.validate(args.get("reference"))
    if out["reference"] and action not in ("apply", "inspect"):
        raise CommandError("`reference` goes with action \"apply\" (grade the clips to match the pictures) or "
                           "\"inspect\" (read the pictures' numbers).")
    if out["reference"] and out.get("scenes"):
        raise CommandError(SCENES_AND_REFERENCE)
    out["recipe"] = recipe
    out["recipe_filled"] = filled
    if action == "look" and out["look"] is None and not out["lut"]:
        raise CommandError("action \"look\" needs `look` (a look from the library, or \"none\") or `lut`.")
    if action == "fx":
        out["fx"] = _fx_args(args)
    elif any(args.get(k) not in (None, "", {}) for k in FX_ARGS):
        raise CommandError("`fx`, `place`, `after`, `label` and `settings` go with action \"fx\".")
    return out


def camera_choice(value):
    """A camera's id from a word for it ("S-Log3", "dji d-log m"), else None."""
    word = str(value).strip().lower().replace("-", "").replace(" ", "").replace("_", "")
    return CAMERA_ALIASES.get(word)


def _clip_cameras(value, action):
    """`cameras`: one clip's camera each, over `camera` and what NOLGIA finds: {clip number: camera} (an object whose
    keys are clip numbers) or a list of {"clip": n, "camera": id}. Checked -> {int: id}."""
    if value in (None, "", {}, []):
        return {}
    what = ("`cameras` gives clips their camera, each over what NOLGIA finds: {\"3\": \"dlogm\", \"5\": \"rec709\"} "
            "(clip number: camera) or [{\"clip\": 3, \"camera\": \"dlogm\"}], 1 being the first clip on the "
            "timeline. Cameras: %s." % ", ".join(CAMERA_CHOICES))
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, (list, tuple)) and all(isinstance(v, dict) for v in value):
        pairs = [(v.get("clip"), v.get("camera")) for v in value]
    else:
        raise CommandError(what)
    if len(pairs) > MAX_CLIP_CAMERAS:
        raise CommandError("`cameras` names up to %d clips." % MAX_CLIP_CAMERAS)
    out = {}
    for clip, cam in pairs:
        try:
            if isinstance(clip, bool):
                raise ValueError(clip)
            n = int(clip)
        except (TypeError, ValueError):
            raise CommandError(what)
        chosen = camera_choice(cam) if isinstance(cam, str) else None
        if n < 1 or chosen is None or chosen == "auto":
            raise CommandError(what)
        if n in out and out[n] != chosen:
            raise CommandError("`cameras` gives clip %d two cameras: give one." % n)
        out[n] = chosen
    if out and action not in ("apply", "fx", "inspect"):
        raise CommandError("`cameras` goes with action \"apply\" or \"fx\" (and \"inspect\", which shows each "
                           "clip's camera with them).")
    return out


FX_ARGS = ("fx", "place", "after", "label", "settings")


def _fx_args(args):
    """action fx: the Resolve FX, where it goes and its settings, checked (fx.py)."""
    given = [k for k in ("look", "lut", "recipe", "match", "trust_white", "per_clip", "balance_trim")
             if args.get(k) not in (None, "", [], False, {})]
    if given:
        raise CommandError("action \"fx\" puts one Resolve FX on a node and changes nothing else: %s goes with "
                           "action \"apply\" or \"look\"." % ", ".join("`%s`" % k for k in given))
    try:
        effect = FX.find(args.get("fx"))
        place = FX.place_key(args.get("place"))
        if place not in FX.PLACES:
            raise FX.FxError("`place` is where the %s goes: cst_in (it becomes CST IN, in place of what is there), "
                             "cst_out (the same for CST OUT), cst_in_and_out (both, with NOLGIA's own settings) or "
                             "after (a new node after the node labelled `after`)." % effect.name)
        after = args.get("after")
        label = args.get("label")
        if place == "after":
            if not isinstance(after, str) or not after.strip():
                raise FX.FxError("`place` after needs `after`: the label of the node the new node goes after, as "
                                 "action \"inspect\" lists them (for example SAT).")
            label = effect.label if label in (None, "") else label
            if (not isinstance(label, str) or not label.strip() or len(label.strip()) > FX.MAX_LABEL
                    or any(ord(c) < 32 for c in label)):
                raise FX.FxError("`label` is the new node's label: up to %d characters." % FX.MAX_LABEL)
            label, after = label.strip(), after.strip()
        elif after not in (None, "") or label not in (None, ""):
            raise FX.FxError("`after` and `label` go with `place` after: cst_in and cst_out keep their own nodes "
                             "and labels.")
        settings = effect.check(args.get("settings"), place)
        gamma = cst.gamma_choice(args.get("output_gamma"))
        if gamma != "auto":
            if place == "after":
                raise FX.FxError("`output_gamma` sets CST OUT's output gamma. The new node's gamma is "
                                 "settings.output_gamma.")
            if place == "cst_in":
                raise FX.FxError("`output_gamma` sets CST OUT's output gamma, and place cst_in leaves CST OUT as it "
                                 "is: use place cst_out or cst_in_and_out.")
            if "output_gamma" in settings and cst.gamma_choice(settings["output_gamma"]) != gamma:
                raise FX.FxError("`output_gamma` and settings.output_gamma say two gammas for CST OUT: give one.")
    except FX.FxError as err:
        raise CommandError(str(err))
    return {"name": effect.name, "place": place, "after": after if place == "after" else None,
            "label": label if place == "after" else None, "settings": settings}


def _clips_words(scope):
    if isinstance(scope, list):
        return "clip%s %s" % ("" if len(scope) == 1 else "s", ", ".join(str(c) for c in scope))
    return {"all": "every clip on the current timeline", "selected": "the selected clips",
            "current": "the clip under the playhead"}[scope]


def _cost_line(caller):
    if "NOLGIA Agent" in (caller or ""):
        return ("It runs in DaVinci Resolve on this computer and costs no NOLGIA credits; the NOLGIA Agent turn that "
                "asked for it is billed as usual.")
    return "It runs in DaVinci Resolve on this computer and costs no NOLGIA credits."


def describe_fx(args, caller="NOLGIA Agent"):
    """The lines a person reads before approving action fx."""
    spec = args["fx"]
    effect = FX.find(spec["name"])
    lines = ["Clips: %s." % _clips_words(args["clips"])]
    settings = effect.words(spec["settings"])
    camera = ("found from each clip" if args.get("camera", "auto") == "auto" else
              (C.CAMERAS[args["camera"]][0] if args["camera"] in C.CAMERAS else "Rec.709"))
    if spec["place"] == "after":
        lines.append("A new node labelled %s after the node labelled %s, with DaVinci Resolve's own %s: %s." % (
            spec["label"], spec["after"], effect.name, settings))
    else:
        which = {"cst_in": "CST IN", "cst_out": "CST OUT", "cst_in_and_out": "CST IN and CST OUT"}[spec["place"]]
        lines.append("%s become%s DaVinci Resolve's own %s%s. Whatever DCTL or LUT is on %s now goes, so the picture "
                     "is converted once." % (which, "" if spec["place"] == "cst_in_and_out" else "s", effect.name,
                                             (": " + settings) if settings else ", set as a new NOLGIA grade sets it",
                                             "them" if spec["place"] == "cst_in_and_out" else "it"))
        if spec["place"] in ("cst_in", "cst_in_and_out") and not any(
                k in spec["settings"] for k in ("input_color_space", "input_gamma")):
            lines.append("CST IN converts from the camera's log (%s)." % camera)
        if spec["place"] in ("cst_out", "cst_in_and_out") and "output_gamma" not in spec["settings"]:
            gamma, why = cst.output_gamma(args.get("output_gamma"))
            if why == "asked" or spec["place"] == "cst_in_and_out":
                lines.append("CST OUT's output gamma: %s (%s)." % (cst.OUTPUT_GAMMAS[gamma][1], why))
            else:
                lines.append("CST OUT's output gamma: the one it has if it is DaVinci Resolve's own %s already, else "
                             "%s (%s)." % (effect.name, cst.OUTPUT_GAMMAS[gamma][1], why))
    lines.append("Each clip gets a new color version, \"NOLGIA grade\", holding its NOLGIA nodes as they are now "
                 "with this change; a clip with no NOLGIA grade gets NOLGIA's labelled nodes, empty but for CST IN and "
                 "CST OUT. Your own grade and the earlier versions stay in each clip's Versions menu.")
    lines.append(_cost_line(caller))
    return "%s wants to put DaVinci Resolve's %s on clips" % (caller, effect.name), lines


def describe(args, caller="NOLGIA Agent", fusion=None):
    """The lines a person reads before approving a grade. fusion: Grader.grain_survey's reading of the clips' Fusion
    compositions, for a call with `grain` (None when it was not read)."""
    if args["action"] == "fx":
        return describe_fx(args, caller)
    lines = ["Clips: %s." % _clips_words(args["clips"])]
    if args["action"] == "apply":
        cam = "found from each clip" if args["camera"] == "auto" else K.label(args["camera"])
        gamma, why = cst.output_gamma(args.get("output_gamma"))
        lines.append("Colour management: CST IN from the camera (%s) to DaVinci Wide Gamut / Intermediate, CST OUT "
                     "to Rec.709, output gamma %s (%s)." % (cam, cst.OUTPUT_GAMMAS[gamma][1], why))
        if args.get("cameras"):
            lines.append("Cameras given: %s." % ", ".join("clip %d %s" % (n, K.label(c))
                                                          for n, c in sorted(args["cameras"].items())))
        if args["camera"] == "auto":
            lines.append("Each clip's camera comes from its metadata, then its picture; a clip NOLGIA is not sure of "
                         "stops the grade with a question, never a guess.")
        if args.get("transform", "native") == "dctl":
            lines.append("CST IN and CST OUT are NOLGIA's own DCTLs, as asked.")
        else:
            lines.append("CST IN and CST OUT are DaVinci Resolve's own Color Space Transform, tone mapping DaVinci.")
            look = L.BY_SLUG.get(args.get("look") or "")
            if look is not None and look.ends_on_display:
                lines.append("%s ends on a display picture, so CST OUT is NOLGIA's display DCTL, the transform the "
                             "look was made through." % look.name)
            elif args.get("lut"):
                lines.append("If the LUT ends on a display picture (a print, or a camera LUT to Rec.709), CST OUT is "
                             "NOLGIA's display DCTL, the transform it is taken back through.")
        if args.get("scenes"):
            lines.extend(_scene_lines(args))
        elif args["correct"]:
            if args["match"]:
                lines.append("Correction: white balance and exposure measured from each clip, and matched to clip %d."
                             % args["match"])
            else:
                lines.append("Correction: white balance and exposure measured from each clip.")
        if args["correct"] or any(g["correct"] for g in scene_groups([], args) if not g["rest"]):
            lines.append("A clip whose white is too far off to trust is left as it was shot and named, for you to "
                         "balance by eye.")
            if args["exposure"] == "match":
                lines.append("Exposure \"match\", as asked: a clip's level is moved to its hero's however far apart "
                             "the two are, up to %g stops; only a clip whose readings of its level disagree is kept "
                             "and named." % MAX_EXPOSURE_STOPS)
            elif args["exposure"] != "keep":
                lines.append("A clip whose level sits more than %s from its hero's (with no hero, from the median of "
                             "%s) is taken as shot in another light: its exposure is kept and named."
                             % ("a stop" if EXPOSURE_TRUST_STOPS == 1.0 else "%g stops" % EXPOSURE_TRUST_STOPS,
                                "its scene's clips" if args.get("scenes") else "the clips"))
            if args.get("trust_white"):
                lines.append("Clip%s %s: balanced on its own white however far off it is, as asked."
                             % ("" if len(args["trust_white"]) == 1 else "s",
                                ", ".join(str(c) for c in args["trust_white"])))
        if args.get("reference"):
            pics = R.names(args["reference"])
            lines.append("Reference picture%s: %s. DaVinci Resolve reads %s on this computer (a timeline of its own, "
                         "deleted after); nothing is uploaded." % ("" if len(pics) == 1 else "s", ", ".join(pics),
                                                                   "it" if len(pics) == 1 else "them"))
            if args["match"]:
                lines.append("Reference match: clip %d is matched to the picture%s on the REF TONE and REF COLOR nodes "
                             "(black, mid and white per channel; color in shadows, mids and highlights), and every "
                             "clip gets the same match, at %d%%." % (args["match"], "" if len(pics) == 1 else "s",
                                                                     round(args["strength"] * 100)))
            else:
                lines.append("Reference match: each clip is matched to the picture%s on the REF TONE and REF COLOR "
                             "nodes (black, mid and white per channel; color in shadows, mids and highlights), at "
                             "%d%%." % ("" if len(pics) == 1 else "s", round(args["strength"] * 100)))
        if args.get("recipe"):
            lines.append("Recipe: %s (%s)." % (args["recipe"], "the settings it fills: %s" % ", ".join(
                FILLED_SAID.get(k, k) for k in args["recipe_filled"]) if args.get("recipe_filled")
                else "every setting it fills was given"))
        if args.get("exposure_trim"):
            lines.append("Exposure trim: %+.2f stop on top of the exposure the correction sets." % args["exposure_trim"])
        if args.get("balance_trim"):
            lines.append("Balance trim: %s on top of the balance the correction sets." % _balance_said(args["balance_trim"]))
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
        own_at = len(lines)  # the shots' own settings go here, once the rest is known (see below)
        if args.get("lut") and args.get("hold_top", True):
            lines.append("If the LUT is a film print look (it takes Cineon log), Rec.709 clips come in with the top "
                         "of the range held, so a clipped highlight cannot turn pure yellow under the print.")
    if args["look"] and args["look"] != "none":
        look = L.BY_SLUG[args["look"]]
        lines.append("Look: %s at %d%% (NOLGIA's own film look library)." % (look.name, round(args["strength"] * 100)))
    elif args.get("lut"):
        lines.append("Look: the LUT %s on this computer at %d%% (NOLGIA points at your file and never copies it)."
                     % (args["lut"], round(args["strength"] * 100)))
    elif args["look"] == "none":
        lines.append("Look: none (the LOOK node is switched off).")
    if args["action"] == "inspect" and args.get("reference"):
        lines.append("Reference pictures read for their numbers (DaVinci Resolve reads them on this computer, in a "
                     "timeline of its own, deleted after): %s." % ", ".join(R.names(args["reference"])))
    lines.append("Every step lands as labelled nodes you can adjust. Each clip gets a new color version, "
                 "\"NOLGIA grade\"; your own grade stays in the clip's Versions menu.")
    if args["action"] == "apply" and args.get("grain"):
        lines.extend(_grain_lines(args["grain"], fusion))
    if args["action"] == "apply":
        lines.append("Last, unless the project is colour managed, it reads each clip's finished picture, every node "
                     "on, against the scopes' table (shadows, highlights, clipping, skin) and names what sits outside "
                     "it, for you to look at; that check changes nothing.")
    if "NOLGIA Agent" in (caller or ""):
        lines.append("The grading runs in DaVinci Resolve on this computer and costs no NOLGIA credits; the NOLGIA "
                     "Agent turn that asked for it is billed as usual.")
    else:
        lines.append("It runs in DaVinci Resolve on this computer and costs no NOLGIA credits.")
    if args["action"] == "apply" and args.get("per_clip"):
        lines[own_at:own_at] = _per_clip_lines(args["per_clip"], len("\n".join(lines)))
    title = "%s wants to grade clips in DaVinci Resolve" % caller
    return title, lines


def _stops(value):
    return "0" if value == 0 else "%+.2f" % value


def _balance_said(trim):
    """"R +0.05 G 0 B -0.08 stop"."""
    return "R %s G %s B %s stop" % tuple(_stops(t) for t in trim)


def _own_said(own):
    """A per_clip entry in words, every setting it gives (none of them summarised away)."""
    said = []
    if "exposure_trim" in own:
        said.append("exposure trim %+.2f stop" % own["exposure_trim"] if own["exposure_trim"] else "no exposure trim")
    if "balance_trim" in own:
        said.append("balance trim " + _balance_said(own["balance_trim"]) if own["balance_trim"] else "no balance trim")
    if "sky" in own:
        said.append("its own sky gradient (%+.2f stop)" % own["sky"]["stops"] if own["sky"] else "no sky gradient")
    if "hue_bands" in own:
        n = len(own["hue_bands"] or ())
        said.append("%d hue band%s" % (n, "" if n == 1 else "s") if n else "no hue bands")
    return ", ".join(said)


def _per_clip_lines(per_clip, room_used):
    """What the person reads about the shots' own settings: a line per clip, or, when those lines would pass what
    the request window shows (WINDOW_TEXT_ROOM, with room_used taken by the other lines), a line per distinct
    setting naming every clip that has it. No clip is ever left out."""
    head = "A shot's own settings, in place of the ones above for that clip only:"
    single = ["Clip %d: %s." % (n, _own_said(own)) for n, own in per_clip.items()]
    if room_used + len(head) + sum(len(line) + 2 for line in single) <= WINDOW_TEXT_ROOM:
        return [head] + single
    groups = {}
    for n, own in per_clip.items():
        groups.setdefault(json.dumps(own, sort_keys=True), (own, []))[1].append(n)
    return [head] + ["%s: %s." % (_clips_said(clips).capitalize(), _own_said(own))
                     for own, clips in sorted(groups.values(), key=lambda g: g[1][0])]


def _scene_lines(args):
    """What the person reads about the scenes: a line for the correction, then a line a scene (and, when the call
    lists its clips, the clips in no scene as the last one)."""
    scope = args["clips"]
    listed = isinstance(scope, list)
    numbers = sorted(scope) if listed else sorted(c for s in args["scenes"] for c in s["clips"])
    groups = scene_groups(numbers, args)
    lines = ["Correction: white balance and exposure measured from each clip, scene by scene, each scene on its own "
             "(%d scene%s):" % (len(groups), "" if len(groups) == 1 else "s")]
    level = "" if args["exposure"] == "keep" else " and its level evened among the scene's clips"
    for g in groups:
        what = "Scene %d, %s%s" % (g["scene"], _clips_said(g["clips"]), " (the call's clips in no scene)" if g["rest"]
                                   else "")
        if not g["correct"]:
            lines.append("%s: balance and exposure left as shot, as asked; the look and the other steps still apply."
                         % what)
        elif g["match"] and len(g["clips"]) == 1:
            lines.append("%s: its own hero, nothing else to match to it." % what)
        elif g["match"]:
            lines.append("%s: matched to clip %d, its hero." % (what, g["match"]))
        elif len(g["clips"]) == 1:
            lines.append("%s: its white to neutral." % what)
        else:
            lines.append("%s: each clip's white to neutral%s." % (what, level))
    if not listed:
        lines.append("Any other clip the call grades is one more scene, with no hero: each white to neutral%s."
                     % level.replace("the scene's clips", "those clips"))
    return lines


# ------------------------------------------------------------------ camera

def camera_from_text(text):
    """The camera a text names (camera.log_in_text), "rec709" for Rec.709, else None."""
    kind, camera = K.log_in_text(text)
    if kind == "camera":
        return camera
    return "rec709" if K.says_rec709(text) else None


sony_sidecar = K.sony_sidecar


def detect_camera(item):
    """(camera id or None, how it was found) from the clip's metadata (camera.identify): the camera for a sure answer,
    else the likeliest one with why it is not sure. For callers that only show the camera; the grade itself goes by
    camera.identify and the picture."""
    a = K.identify(item, call)
    if a.get("unmapped"):
        return None, "%s, which NOLGIA has no CST IN for (%s)" % (a["unmapped"], a["found_by"])
    return a.get("camera"), a["found_by"] + ("" if a["sure"] else " (not sure)")


# ------------------------------------------------------------------ the grader

class Grader(object):
    def __init__(self, ops, log=lambda message: None):
        self.ops = ops
        self.resolve = ops.resolve
        self.log = log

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

    def still_stats(self, project, tl, facts, offsets, folder, keep=None):
        """The clip's stats over its frames at offsets. keep: a list that gets each measured frame's grid, packed
        (measure.packed), for the whole picture's witness of the first pass; it is held in memory only."""
        stats = []
        skin_at = {}
        box_at = {}
        for k, offset in enumerate(offsets):
            path = os.path.join(folder, "m%d.tif" % k)
            target = self.ops.offset_timecode(facts, offset)
            if not self.ops.set_playhead(tl, target):
                continue
            if R.settled_still(self.ops, project, path) is None:  # the frame as drawn, not the one before
                continue
            try:
                grid, box_at[k] = M.read_clip(path)  # its black bars left out
                st = M.measure(grid)
                if keep is not None:  # the same grid, bars left out, for the whole picture's witness
                    keep.append(M.packed(grid))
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
        if box_at:
            out["box_at"] = box_at  # {frame's place in offsets: the part read, None for all}, for finished_picture
        return out

    def transforms(self, camera, science, args=None, steps=None):
        """(CST IN, CST OUT, what each is) for one clip. A colour managed project leaves both to Resolve (empty
        nodes, what None says). Otherwise each is Resolve's own Color Space Transform unless args say
        transform "dctl", with one exception, CST OUT under a look that ends on a display picture (a print, a
        reversal, a LUT that ends on Rec.709): such a look comes back to DWG/DI through the exact inverse of NOLGIA's
        display rendering (colour.display_to_dwg), so only that rendering's DCTL as CST OUT shows it as it was made;
        Resolve's CST with DaVinci tone mapping is another curve and would tone map the print a second time. A
        Rec.709 clip's CST IN is the inverse of its CST OUT at Gamma 2.4, so its picture comes back unchanged; with
        CST OUT at Rec.709-A it comes back as the same light, encoded for Rec.709-A. CST OUT's output gamma is
        args' output_gamma, else the default for the system DaVinci Resolve runs on (cst.output_gamma)."""
        args = args or {}
        steps = steps or {}
        if science != "yrgb":
            return drx.Node("CST IN"), drx.Node("CST OUT"), None
        native = args.get("transform", "native") == "native"
        out_native = native and not steps.get("display_look")
        gamma, gamma_why = cst.output_gamma(args.get("output_gamma"))
        shown = cst.OUTPUT_GAMMAS[gamma][1]
        maker = (getattr(self, "maker_cst_in", None) or {}).get(camera) if camera in K.MAKER_LUTS else None
        if camera in K.MAKER_LUTS and maker is None:
            raise CommandError(K.refusal(camera))
        if maker is not None:
            # The maker's LUT ends on a Rec.709 picture: CST IN takes it back to DWG/DI through the exact inverse of
            # NOLGIA's display rendering, so CST OUT is that rendering, as under a look that ends on a display.
            out_native = False
        if camera == "rec709":
            in_native = out_native
        else:
            in_native = native and camera in cst.CAMERAS
        if maker is not None:
            node_in = drx.Node("CST IN", lut=maker["dctl"])
            what_in = ("DCTL: %s, the maker's own LUT (%s), taken back to DaVinci Wide Gamut / Intermediate through the "
                       "exact inverse of NOLGIA's display rendering" % (maker["dctl"], maker["path"]))
        elif in_native:
            node_in = cst.cst_in(camera)
            what_in = "Color Space Transform: %s to DaVinci Wide Gamut / Intermediate" % cst.camera_label(camera)
        else:
            path = library.rel(library.HELD_FILE if camera == "rec709" and steps.get("held")
                               else library.CAMERA_FILES[camera])
            node_in = drx.Node("CST IN", lut=path)
            what_in = "DCTL: %s" % path
        if out_native:
            node_out = cst.cst_out(gamma)
            what_out = "Color Space Transform: DaVinci Wide Gamut / Intermediate to Rec.709, %s" % shown
        else:
            node_out = drx.Node("CST OUT", lut=library.rel(library.CST_OUT_FILES[gamma]))
            what_out = "DCTL: NOLGIA display rendering to Rec.709, %s" % shown
        info = {"cst_in": what_in, "cst_out": what_out, "output_gamma": {"used": shown, "chosen_by": gamma_why}}
        if maker is not None:
            info["cst_in_why"] = ("DaVinci Resolve's Color Space Transform has no %s, so CST IN is the maker's own "
                                  "conversion LUT." % K.MAKER_LUTS[camera]["name"])
            info["cst_out_why"] = ("CST IN is the maker's LUT, which ends on a Rec.709 picture and comes back to DaVinci "
                                   "Wide Gamut through the exact inverse of NOLGIA's display rendering, so CST OUT is "
                                   "that rendering and the clip shows as the maker's LUT makes it.")
        elif native and not out_native:
            info["cst_out_why"] = ("The look ends on a display picture and comes back to DaVinci Wide Gamut through the "
                                   "exact inverse of NOLGIA's display rendering, so CST OUT is that rendering, the one "
                                   "the look shows as made through.")
        return node_in, node_out, info

    def tree(self, camera, science, balance=(0, 0, 0), exposure=0.0, args=None, look_path=None, steps=None):
        """The node tree, in LABELS order. steps (film_steps): the optional steps' DCTLs by label, "held" and
        "display_look"."""
        args = args or {}
        steps = steps or {}
        unit = C.DI_STOP / drx.OFFSET_CODE
        node_in, node_out, _ = self.transforms(camera, science, args, steps)
        exposure = exposure + (args.get("exposure_trim") or 0.0)
        if args.get("balance_trim"):
            balance = [b + t for b, t in zip(balance, args["balance_trim"])]
        nodes = {
            "CST IN": node_in,
            "BALANCE": drx.Node("BALANCE", offset=[b * unit for b in balance]),  # with balance_trim on top
            "EXPOSURE": drx.Node("EXPOSURE", offset=[exposure * unit] * 3),  # with exposure_trim on top
            "CONTRAST": drx.Node("CONTRAST", contrast=args.get("contrast", 1.0), pivot=PIVOT_DI),
            "SAT": drx.Node("SAT", saturation=args.get("saturation", 1.0)),
            # The skin DCTL works in DWG/DI: an ACES project's nodes are in ACEScct, so SKIN stays empty there.
            "SKIN": drx.Node("SKIN", lut=library.rel(library.SKIN_FILE) if args.get("skin", True) and science != "aces" else None),
            "LOOK": drx.Node("LOOK", lut=look_path),
            "CST OUT": node_out,
        }
        # The optional steps the same way: a node with its DCTL when asked for, else empty (and empty in ACES).
        return [nodes.get(label) or drx.Node(label, lut=steps.get(label)) for label in LABELS]

    def film_steps(self, root, args, science):
        """{label: the path of its DCTL} for the optional steps args ask for (written into NOLGIA Grade/Steps), and
        "held": whether Rec.709 clips get CST IN with the top held, which is for a film print look (a LUT that takes
        Cineon log) in a project that is not colour managed, unless hold_top is off; and "display_look": whether the
        look ends on a display picture (look_path says), which keeps NOLGIA's display DCTL as CST OUT (transforms).
        Call after look_path."""
        lut = getattr(self, "lut_used", None) or {}
        print_look = lut.get("input") == "cineon"
        if args.get("recipe") and not print_look:
            raise CommandError("%s; %s takes %s." % (RECIPE_NEEDS, lut.get("name") or args.get("lut"),
                                                     lut.get("input") or "something else"))
        out = {"held": print_look and science == "yrgb" and args.get("hold_top", True),
               "display_look": bool(getattr(self, "look_display", False))}
        if science == "aces":
            return out  # the steps work in DWG/DI, as SKIN does: in ACEScct they stay empty
        for label, (name, text) in T.files(args).items():
            out[label] = library.install_step(root, name, text)
        return out

    def nodes_after_exposure(self, g, keep=MEASURED):
        """The numbers of the nodes a measurement switches off: every node but CST IN, BALANCE and EXPOSURE (or the
        labels in keep), found by label (by LABELS' order if the labels cannot be read)."""
        count = int(call(g, "GetNumNodes", default=0) or 0)
        labels = [call(g, "GetNodeLabel", i, default="") for i in range(1, count + 1)]
        if not any(label in LABELS for label in labels):
            labels = list(LABELS[:count])
        return [i for i, label in enumerate(labels, start=1) if label not in keep]

    # .......................................................... the camera

    def camera_answers(self, clips, args):
        """{clip: its camera answer (camera.identify)} from the clips' metadata, with `cameras` and `camera` over it."""
        given = args.get("cameras") or {}
        out = {}
        for n, item in clips:
            if n in given:
                a = K.given(given[n], "given for this clip (`cameras`)")
            elif args.get("camera", "auto") != "auto":
                a = K.given(args["camera"], "given (`camera`)")
            else:
                a = K.identify(item, call)
            a.update(clip=n, name=call(item, "GetName"))
            if not a["sure"]:
                a["ask"] = K.ask_words(a)
            out[n] = a
        return out

    def picture_verdict(self, project, tl, facts, item, folder):
        """camera.log_verdict on CAMERA_FRAMES frames of the clip as DaVinci Resolve exports them, without their black
        bars: (verdict, why, whether bars were left out), as camera.decide takes them."""
        pixels = []
        bars = False
        for k, offset in enumerate(self.frame_offsets(item, facts, CAMERA_FRAMES)):
            path = os.path.join(folder, "camera%d.tif" % k)
            if not self.ops.set_playhead(tl, self.ops.offset_timecode(facts, offset)):
                continue
            if not self.ops._export_still(project, path):
                continue
            try:
                grid, box = M.read_clip(path)  # its black bars left out: they are no camera's black
                pixels.extend(grid)
                bars = bars or box is not None
            except Exception:  # a still NOLGIA cannot read is a frame less, said below when none is left
                pass
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        if not pixels:
            return "unclear", "DaVinci Resolve exported no frame of it to measure", False
        return K.log_verdict(K.picture_stats(pixels)) + (bars,)

    def measure_cameras(self, answers, clips, project, tl, facts, folder, science, in_version=False):
        """Measures the picture of each clip whose answer asks for it, and decides (camera.decide). A colour managed
        project's clips are not measured: Resolve's own color management takes them in. A clip with a grade shows it
        in every still, so it is measured only in_version (apply measures it in its new version, all nodes empty);
        a timeline grade shows in every still too, so then nothing is measured. Returns the clips left to measure
        in their new version."""
        later = []
        timeline_grade = None
        for n, item in clips:
            a = answers[n]
            if not a.get("measure"):
                continue
            if science != "yrgb":
                answers[n] = K.decide(a, "unclear", "not measured: the project is color managed, so DaVinci Resolve's "
                                                   "color management takes the clip in")
                continue
            on = K.grade_on(item, tl, call, LABELS)
            if on and "a timeline grade" in on:
                timeline_grade = on
            if timeline_grade:
                answers[n] = K.decide(a, "unclear", "not measured: the timeline has a grade, and every still shows it")
            elif on and not in_version:
                later.append(n)
            else:
                answers[n] = K.decide(a, *self.picture_verdict(project, tl, facts, item, folder))
        return later

    def clip_cameras(self, project, tl, clips, args, science):
        """Each clip's camera answer with nothing in the project changed: its metadata, then the picture of each
        ungraded clip that needs it (a still at a few frames; the playhead and the page are put back). A graded clip is
        not measured here: a grade measures it in its new version."""
        answers = self.camera_answers(clips, args)
        if not any(a.get("measure") for a in answers.values()):
            return answers
        page = call(self.resolve, "GetCurrentPage")
        before_tc = call(tl, "GetCurrentTimecode")
        folder = tempfile.mkdtemp(prefix="nolgia-camera-")
        try:
            if science == "yrgb" and page and page != "color":
                call(self.resolve, "OpenPage", "color")
            items = dict(clips)
            for n in self.measure_cameras(answers, clips, project, tl, self.ops.timeline_facts(tl), folder, science):
                answers[n] = K.decide(answers[n], "unclear", "not measured: the clip has %s, and a still shows it "
                                      "(a grade measures it in its new version, every node empty)"
                                      % K.grade_on(items[n], tl, call, LABELS))
        finally:
            if before_tc:
                self.ops.set_playhead(tl, before_tc)
            shutil.rmtree(folder, ignore_errors=True)
            if science == "yrgb" and page and page != "color":
                call(self.resolve, "OpenPage", page)
        return answers

    def maker_luts(self, answers, args, install=True):
        """{camera: {"path", "name", "dctl"}} for the clips whose camera only the maker's LUT converts (MAKER_LUTS),
        each LUT's CST IN DCTL written when install; a camera with no LUT on this computer is left out (transforms
        refuses it)."""
        wanted = dict((a["camera"], a.get("model")) for a in answers.values()
                      if a.get("sure") and a.get("camera") in K.MAKER_LUTS)
        if not wanted:
            return {}
        entries = self.user_luts(args)
        root = None
        out = {}
        for camera, model in sorted(wanted.items()):
            entry = K.maker_lut(camera, entries, model)
            if entry is None:
                continue
            out[camera] = {"path": entry["path"], "name": entry["name"], "group": entry.get("group")}
            if install:
                root = root or self.lut_root()
                out[camera]["dctl"] = library.install_maker_lut(root, entry, K.MAKER_LUTS[camera]["name"])
        return out

    def drop_versions(self, clips, made):
        """Puts back each clip's own version and deletes the one NOLGIA made to measure it ({clip: (made, own)})."""
        for n, item in clips:
            if n in made:
                version, own = made[n]
                if own:
                    call(item, "LoadVersionByName", own, 0)
                call(item, "DeleteVersionByName", version, 0)

    @staticmethod
    def camera_fields(a):
        """A camera answer as a clip's result fields: camera, camera_found_by, camera_sure, and what more it has."""
        out = {"camera": a.get("camera"), "camera_found_by": a.get("found_by"), "camera_sure": bool(a.get("sure"))}
        for key in ("label", "maker", "model", "unmapped", "choices", "ask", "measured"):
            if a.get(key):
                out["camera_" + key] = a[key]
        return out

    @staticmethod
    def camera_refusal(answers, clips):
        """The CommandError for clips whose camera NOLGIA does not know, naming each, its choices and the question."""
        unsure = [(n, answers[n]) for n, _ in clips if not answers[n].get("sure")]
        if not unsure:
            return None
        asks = []
        for n, a in unsure:
            if a.get("unmapped"):
                asks.append("Clip %d (%s) was recorded in %s (%s), which NOLGIA has no CST IN for: grade it apart, or "
                            "say its camera with `cameras` if that is wrong." % (n, a["name"], a["unmapped"], a["found_by"]))
            else:
                asks.append("%s (%s)" % (K.ask_words(a, n), a["found_by"]))
        need = [dict({"clip": n, "name": a["name"]}, **Grader.camera_fields(a)) for n, a in unsure]
        return CommandError(
            "NOLGIA is not sure which camera log %s recorded in, so it asks instead of guessing. %s Say each with "
            "`cameras` ({\"%d\": \"%s\"}), or one for all with `camera`."
            % ("clip %d" % unsure[0][0] if len(unsure) == 1 else "%d clips" % len(unsure), " ".join(asks[:6]),
               unsure[0][0], (unsure[0][1].get("choices") or ["rec709"])[0]),
            result={"needs_camera": need, "choices": list(CAMERA_CHOICES)})

    # .......................................................... actions

    def looks(self, args=None):
        luts = self.user_luts(args or {})
        resolve_own = []
        for base in self.ops_lut_dirs():
            folder = os.path.join(base, "Film Looks")
            if os.path.isdir(folder):
                resolve_own = sorted(f for f in os.listdir(folder) if f.lower().endswith(".cube"))
                break
        return {
            "looks": [l.as_dict() for l in L.LOOKS],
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

    def ops_lut_dirs(self):
        from .. import paths
        return paths.lut_dirs()

    def inspect(self, args):
        """Per clip: the camera, the version and its nodes, each with its label, its LUT or DCTL and the Resolve FX on
        it (scripting names it: GetToolsInNode). Scripting cannot read a Resolve FX's settings, so for the first
        INSPECT_STILLS clips that have one they are read from a gallery still of the clip's grade, exported as .drx
        and decoded; the still is deleted after. With those, each clip says which nodes convert into and out of the
        working space."""
        project = self.ops.project()
        tl = self.ops.timeline(project)
        science, mode = self.project_science(project)
        out = []
        stills = 0
        page = call(self.resolve, "GetCurrentPage")
        before_tc = call(tl, "GetCurrentTimecode")
        folder = None
        clips = self.clips(tl, args["clips"])
        answers = self.clip_cameras(project, tl, clips, args, science)
        hints = {}
        try:
            makers = self.maker_luts(answers, args, install=False) if science == "yrgb" else {}
            for n, item in clips:
                version = call(item, "GetCurrentVersion", default={}) or {}
                nodes = self.read_graph(item)
                for d in nodes:
                    d["fx"] = FX.tool_name(d["tools"])
                clip = dict({"clip": n, "name": call(item, "GetName")}, **self.camera_fields(answers[n]))
                clip.update({"version": version.get("versionName"), "nodes": nodes, "grain": grain_read(item)})
                camera = answers[n].get("camera")
                if science == "yrgb" and answers[n].get("sure") and camera in K.MAKER_LUTS:
                    clip["camera_cst_in"] = ("the maker's LUT %s (%s)" % (makers[camera]["name"], makers[camera]["path"])
                                             if camera in makers else "refused: " + K.refusal(camera))
                elif science == "yrgb" and answers[n].get("sure") and camera:
                    clip["camera_cst_in"] = self.transforms(camera, science, {})[2]["cst_in"]
                if any(d["fx"] for d in nodes):
                    if stills >= INSPECT_STILLS:
                        clip["fx_settings"] = ("not read: the settings of Resolve FX are read for %d clips a call; "
                                               "ask again with `clips` naming this one" % INSPECT_STILLS)
                    else:
                        stills += 1
                        if folder is None:
                            folder = tempfile.mkdtemp(prefix="nolgia-inspect-")
                            if page != "color":
                                call(self.resolve, "OpenPage", "color")
                        try:
                            facts = self.ops.timeline_facts(tl)
                            read = self.grade_nodes(project, tl, facts, item, folder, [d["label"] for d in nodes])
                        except CommandError as err:
                            clip["fx_settings"] = "not read: %s" % err
                        else:
                            for d, node in zip(nodes, read):
                                params = node.ofx()
                                effect = FX.BY_PLUGIN.get(params.get("plugin"))
                                if params:
                                    d["fx_settings"] = (effect.plain(params) if effect else
                                                        dict((k, v) for k, v in params.items() if k != "plugin"))
                            clip["fx_settings"] = "read from a gallery still of the clip's grade, exported as .drx"
                            clip["conversions"] = conversions(read)
                            clip["double_conversion"] = _double(clip["conversions"])
                else:
                    clip["conversions"] = conversions(nodes)
                    clip["double_conversion"] = _double(clip["conversions"])
                hint = self.kept_exposure(n, item, clip)
                if hint:
                    hints[n] = clip["exposure_hint"] = hint
                out.append(clip)
        finally:
            if folder is not None:
                if before_tc:
                    self.ops.set_playhead(tl, before_tc)
                shutil.rmtree(folder, ignore_errors=True)
                if page and page != "color":
                    call(self.resolve, "OpenPage", page)
        result = {"project": call(project, "GetName"), "timeline": call(tl, "GetName"), "color_science": mode,
                  "managed": science != "yrgb", "clips": out, "fx_note": FX_NOTE, "cameras_note": CAMERAS_NOTE}
        if hints:
            result["exposure_hint"] = EH.summary(hints)
        if args.get("reference"):
            if science != "yrgb":
                result["reference"] = {"read": False, "why": "the project is color managed (%s); the reference match "
                                       "works in a project that is not (DaVinci YRGB)" % mode}
            else:
                ref = self.read_references(args, science, {})
                result["reference"] = {"read": True, "pictures": list(args["reference"]),
                                       "numbers": RM.numbers(ref["pooled"]),
                                       "each": [dict(RM.numbers(st), picture=os.path.basename(p))
                                                for p, st in zip(args["reference"], ref["each"])],
                                       "units": "DaVinci Wide Gamut / Intermediate code values after CST IN for "
                                                "Rec.709: black, mid and white per channel (r, g, b), chroma (u, v) = "
                                                "(b - y, r - y) per luma band."}
        return result

    def grain_survey(self, args):
        """Before the person's click, for describe: which clips the grade would grade hold NOLGIA's grain and which
        a Fusion composition of their own ({"ours": [clip], "theirs": {clip: [names]}, "unread": [clip]}). It only
        reads; None when the clips cannot be read (describe then says it in general words)."""
        try:
            tl = self.ops.timeline(self.ops.project())
            clips = self.clips(tl, args["clips"])
            if args["match"] and args["match"] not in [n for n, _ in clips]:
                clips = sorted(clips + [(n, i) for n, i in self.clips(tl, "all") if n == args["match"]],
                               key=lambda t: t[0])
            out = {"ours": [], "theirs": {}, "unread": []}
            for n, item in clips:
                try:
                    comps = _fusion_comps(item)
                except Exception:
                    out["unread"].append(n)
                    continue
                if any(ours for _, _, ours in comps):
                    out["ours"].append(n)
                theirs = [name for name, _, ours in comps if not ours]
                if theirs:
                    out["theirs"][n] = theirs
            return out
        except Exception:
            return None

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
            if args["action"] == "fx":
                return self.fx(args)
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

    def look_path(self, root, args, science):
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
            # Anything but a working space LUT ends on a display picture (dctl.lut_at_strength takes it back).
            self.look_display = space not in ("dwg", "acescct")
            return library.install_user_lut(root, entry, args["strength"], space)
        self.look_display = False
        if not args["look"] or args["look"] == "none":
            return None
        space = "acescct" if science == "aces" else "dwg"
        self.look_display = L.BY_SLUG[args["look"]].ends_on_display
        return library.install_look(root, L.BY_SLUG[args["look"]], args["strength"], space)

    def change_look(self, args):
        project = self.ops.project()
        tl = self.ops.timeline(project)
        science, _ = self.project_science(project)
        root = self.lut_root()
        path = self.look_path(root, args, science)
        call(project, "RefreshLUTList")
        done, skipped = [], []
        for n, item in self.clips(tl, args["clips"]):
            g = call(item, "GetNodeGraph")
            count = int(call(g, "GetNumNodes", default=0) or 0)
            node = next((i for i in range(1, count + 1) if call(g, "GetNodeLabel", i, default="") == "LOOK"), None)
            if node is None:
                skipped.append({"clip": n, "name": call(item, "GetName"), "why": "no node labelled LOOK (grade it first)"})
                continue
            if path is None:
                ok = call(g, "SetNodeEnabled", node, False, default=False)
            else:
                call(g, "SetNodeEnabled", node, True)
                ok = call(g, "SetLUT", node, path, default=False)
            (done if ok else skipped).append({"clip": n, "name": call(item, "GetName"), "node": node} if ok else
                                             {"clip": n, "name": call(item, "GetName"), "why": "SetLUT returned false"})
            if ok and path is not None and science == "yrgb" and getattr(self, "look_display", False):
                # A look that ends on a display picture shows as made only through NOLGIA's display DCTL as CST OUT
                # (transforms); a clip graded with Resolve's own Color Space Transform there has another curve.
                out_node = next((i for i in range(1, count + 1)
                                 if call(g, "GetNodeLabel", i, default="") == "CST OUT"), None)
                if out_node is not None and not call(g, "GetLUT", out_node, default=""):
                    done[-1]["cst_out"] = "Color Space Transform"
        out = {"look": args["look"], "user_lut": _lut_brief(self.lut_used) if getattr(self, "lut_used", None) else None,
               "strength": args["strength"], "lut": path, "changed": done, "skipped": skipped}
        native_out = [d["clip"] for d in done if d.get("cst_out")]
        if native_out:
            out["say"] = ("The look ends on a display picture and is made to show through NOLGIA's display DCTL as CST "
                          "OUT. Clip%s %s end%s on DaVinci Resolve's own Color Space Transform, so the look is on but "
                          "not as it was made there: grade %s again with this look (action \"apply\") to get it as "
                          "made." % ("" if len(native_out) == 1 else "s", ", ".join(str(c) for c in native_out),
                                     "s" if len(native_out) == 1 else "", "it" if len(native_out) == 1 else "them"))
        self.ops.changed = True
        return out

    # .......................................................... action fx

    def grade_nodes(self, project, tl, facts, item, folder, labels):
        """The clip's current grade as drx.Carried nodes, in order. DaVinci Resolve's scripting cannot read a node's
        values or the settings of a Resolve FX, so this grabs a gallery still of the clip (its grade), exports it as
        .drx, deletes the still and decodes the file; the labels must be the ones scripting reads on the clip."""
        name = call(item, "GetName")
        if not self.ops.set_playhead(tl, self.ops.offset_timecode(facts, self.frame_offsets(item, facts, 1)[0])):
            raise CommandError("DaVinci Resolve did not move the playhead onto %s" % name)
        album = call(call(project, "GetGallery"), "GetCurrentStillAlbum")
        if album is None:
            raise CommandError("DaVinci Resolve has no gallery album to grab a still of %s's grade into" % name)
        still = call(tl, "GrabStill")
        if still is None:
            raise CommandError("DaVinci Resolve did not grab a still of %s's grade" % name)
        sub = tempfile.mkdtemp(prefix="still-", dir=folder)
        try:
            ok = call(album, "ExportStills", [still], sub, "nolgia", "drx", default=False)
            files = sorted(f for f in os.listdir(sub) if f.lower().endswith(".drx"))
            if not ok or not files:
                raise CommandError("DaVinci Resolve did not export the still of %s's grade as .drx" % name)
            with open(os.path.join(sub, files[0]), "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        finally:
            call(album, "DeleteStills", [still])
        try:
            nodes = drx.read_tree(drx.read_still(text))
        except drx.DrxError as err:
            raise CommandError("%s's grade: %s" % (name, err))
        if [n.label for n in nodes] != list(labels):
            raise CommandError("the still DaVinci Resolve grabbed is not %s's grade (its nodes are %s, the clip's are "
                               "%s): another clip may be above it at that frame" % (
                                   name, ", ".join(n.label or "?" for n in nodes), ", ".join(l or "?" for l in labels)))
        return nodes

    def fx_camera(self, item, args, node, n=None, picture=None):
        """The camera CST IN converts from: the one given (for this clip in `cameras`, else `camera`), else the one
        NOLGIA's DCTL on CST IN is for, else the clip's own (camera.identify), its picture measured by picture() (an
        ungraded clip's: picture_verdict) when its metadata is not sure. (camera or None, how it was found): None,
        with the question, when it is still not sure."""
        if n in (args.get("cameras") or {}):
            return args["cameras"][n], "given for this clip (`cameras`)"
        if args.get("camera", "auto") != "auto":
            return args["camera"], "given"
        path = _norm(_lut(node))
        for camera, rel_path in sorted(library.CAMERA_FILES.items()) + [("rec709", library.HELD_FILE)]:
            if path and path.lower().endswith(library.rel(rel_path).lower()):
                return camera, "its CST IN DCTL, %s" % path
        a = K.identify(item, call)
        if a.get("measure") and picture is not None:
            a = K.decide(a, *picture())
        if a.get("unmapped"):
            return None, "%s, which NOLGIA has no CST IN for (%s)" % (a["unmapped"], a["found_by"])
        if not a["sure"]:
            return None, "%s; %s" % (a["found_by"], K.ask_words(a, n))
        return a["camera"], a["found_by"]

    def fx_picture(self, item, tl, project, facts, folder, science):
        """picture_verdict for fx on an ungraded clip in a project that is not colour managed; for any other clip
        ("unclear", why it was not measured): a still shows the clip's grade, the timeline's, or Resolve's color
        management."""
        if science != "yrgb":
            return "unclear", "not measured: the project is color managed"
        on = K.grade_on(item, tl, call, LABELS)
        if on:
            return "unclear", "not measured: the clip has %s, and a still shows it" % on
        before = call(tl, "GetCurrentTimecode")
        try:
            return self.picture_verdict(project, tl, facts, item, folder)
        finally:
            if before:
                self.ops.set_playhead(tl, before)

    def fx_cst_in(self, item, args, settings, node, n=None):
        """CST IN's parameters: NOLGIA's for the camera, or the node's own when it is the Color Space Transform
        already, with the settings given over them."""
        effect = FX.find("Color Space Transform")
        given_in = (settings.get("input_color_space"), settings.get("input_gamma"))
        if all(given_in):
            pair = (FX.COLOR_SPACES.resolve[given_in[0]], FX.GAMMAS.resolve[given_in[1]])
            camera = next((c for c, p in cst.CAMERAS.items() if p == pair), "rec709" if pair == cst.REC709_IN else None)
            base = (cst.cst_in(camera).ofx.params if camera else
                    cst.node("CST IN", pair[0], pair[1], cst.DWG, cst.DI, isDstLumMaxCustomEnabled=True,
                             dstLumMax=cst.WORKING_NITS).ofx.params)
            return effect.params(settings, base), camera or "given"
        own = _ofx(node)
        if own.get("plugin") == cst.PLUGIN and args.get("camera", "auto") == "auto":
            return effect.params(settings, dict((k, v) for k, v in own.items() if k != "plugin")), "its own"
        camera, why = self.fx_camera(item, args, node, n)
        if camera in K.MAKER_LUTS:
            raise CommandError("it was recorded in %s (%s), and DaVinci Resolve's Color Space Transform has no %s: its "
                               "CST IN is the maker's own LUT, which action \"apply\" puts there" % (
                                   K.label(camera), why, K.label(camera)))
        if camera is None or (camera != "rec709" and camera not in cst.CAMERAS):
            raise CommandError("NOLGIA could not tell which camera log it recorded in (%s). Say which with `camera` "
                               "or `cameras` (%s), or give settings.input_color_space and settings.input_gamma" % (
                                   why, ", ".join(c for c in CAMERA_CHOICES if c not in K.MAKER_LUTS)))
        return effect.params(settings, cst.cst_in(camera).ofx.params), camera

    def fx(self, args):
        """Put a Resolve FX on a node of each clip's grade, in a new color version (fx.py has what is mapped)."""
        spec = args["fx"]
        effect = FX.find(spec["name"])
        place, settings = spec["place"], spec["settings"]
        project = self.ops.project()
        tl = self.ops.timeline(project)
        facts = self.ops.timeline_facts(tl)
        science, mode = self.project_science(project)
        if science != "yrgb" and place != "after":
            raise CommandError("The project is colour managed (%s): DaVinci Resolve's own colour management converts "
                               "each clip in and out, so a Color Space Transform as CST IN or CST OUT would convert "
                               "it twice. Use a project that is not colour managed (DaVinci YRGB), or put it after a "
                               "node with `place` after." % mode)
        clips = self.clips(tl, args["clips"])
        folder = tempfile.mkdtemp(prefix="nolgia-fx-")
        before_tc = call(tl, "GetCurrentTimecode")
        changed, skipped, say = [], [], []
        try:
            for n, item in clips:
                try:
                    changed.append(self.fx_clip(n, item, args, effect, project, tl, facts, science, folder, say))
                except CommandError as err:
                    skipped.append({"clip": n, "name": call(item, "GetName"), "why": str(err)})
        finally:
            if before_tc:
                self.ops.set_playhead(tl, before_tc)
            shutil.rmtree(folder, ignore_errors=True)
        if changed:
            self.ops.changed = True
        out = {"project": call(project, "GetName"), "timeline": call(tl, "GetName"), "color_science": mode,
               "fx": effect.name, "place": place, "settings": settings, "changed": changed, "skipped": skipped,
               "cost": "free: it ran in DaVinci Resolve"}
        if place == "after":
            out["after"], out["label"] = spec["after"], spec["label"]
            out["left_to_resolve"] = dict((k, v) for k, v in FX.RESOLVE_DEFAULTS.items() if k not in settings)
        if say:
            out["say"] = " ".join(dict.fromkeys(say))
        if not changed:
            raise CommandError("No clip was changed. %s" % "; ".join(
                "Clip %d (%s): %s" % (s["clip"], s["name"], s["why"]) for s in skipped[:6]), result=out)
        return out

    def fx_clip(self, n, item, args, effect, project, tl, facts, science, folder, say):
        spec = args["fx"]
        place, settings = spec["place"], spec["settings"]
        name = call(item, "GetName")
        version_now = (call(item, "GetCurrentVersion", default={}) or {}).get("versionName") or ""
        now = self.read_graph(item)
        labels = [d["label"] for d in now]
        asked = args.get("output_gamma", "auto")
        gamma = None  # (CST OUT's output gamma in words, how it was chosen) when this call writes CST OUT
        if labels.count("CST IN") == 1 and labels.count("CST OUT") == 1:
            nodes = self.grade_nodes(project, tl, facts, item, folder, labels)
            source = "the nodes of %s" % (version_now or "its current version")
            fresh = False
        else:
            camera, why = self.fx_camera(item, args, None, n, picture=lambda: self.fx_picture(item, tl, project, facts,
                                                                                          folder, science))
            if camera is None and place == "cst_in" and all(
                    settings.get(k) for k in ("input_color_space", "input_gamma")):
                camera = "rec709"  # CST IN is replaced by the settings given; the rest of the tree is the same
            if camera is None:
                raise CommandError("it has no NOLGIA grade, and NOLGIA could not tell which camera log it recorded "
                                   "in for a new one (%s). Say which with `camera` or `cameras`" % why)
            if camera in K.MAKER_LUTS:
                self.maker_cst_in = self.maker_luts({n: K.given(camera)}, args)
            nodes = self.tree(camera, science, args={"transform": "native", "skin": False, "output_gamma": asked})
            source = ("a new NOLGIA grade tree: the clip had no NOLGIA grade (its version was %s)"
                      % (version_now or "unnamed"))
            fresh = True
            key, why = cst.output_gamma(asked)
            gamma = (cst.OUTPUT_GAMMAS[key][1], why)
        changes = []
        if place == "after":
            at = [i for i, node in enumerate(nodes) if node.label.lower() == spec["after"].lower()]
            if len(at) != 1:
                raise CommandError("%s node labelled %s (its nodes: %s)" % (
                    "it has no" if not at else "it has more than one", spec["after"],
                    ", ".join(node.label or "?" for node in nodes)))
            params = effect.params(settings)
            nodes.insert(at[0] + 1, drx.Node(spec["label"], ofx=drx.Ofx(effect.plugin, params)))
            changes.append((at[0] + 1, "a new node", params))
        else:
            targets = {"cst_in": ["CST IN"], "cst_out": ["CST OUT"], "cst_in_and_out": ["CST IN", "CST OUT"]}[place]
            for label in targets:
                i = [k for k, node in enumerate(nodes) if node.label == label][0]
                node = nodes[i]
                was = _was(node)
                if label == "CST IN":
                    params, camera = self.fx_cst_in(item, args, settings, node, n)
                else:
                    own = _ofx(node)
                    key, why = cst.output_gamma(asked)
                    if own.get("plugin") == cst.PLUGIN and place == "cst_out" and not fresh:
                        # Its own settings stay, its output gamma too unless one is asked for.
                        base = dict((k, v) for k, v in own.items() if k != "plugin")
                        if why == "asked":
                            base["outputGamma"] = cst.OUTPUT_GAMMAS[key][0]
                        else:
                            why = "kept: the output gamma CST OUT had"
                    else:
                        base = cst.cst_out(key).ofx.params
                    params = effect.params(settings, base)
                    if "output_gamma" in settings:
                        why = "asked"
                    named = params.get("outputGamma")
                    gamma = (FX.GAMMAS.words.get(FX.GAMMAS.plain.get(named), named), why)
                    look = next((m for m in nodes if m.label == "LOOK"), None)
                    shown = _look_on_display(_lut(look)) if look is not None else None
                    if shown:
                        say.append("Clip %d's LOOK node holds %s, which ends on a display picture and is made to show "
                                   "through NOLGIA's display DCTL as CST OUT: with DaVinci Resolve's own Color Space "
                                   "Transform there it is on, but not as it was made." % (n, shown))
                if isinstance(node, drx.Carried):
                    node.drop_lut()
                    node.set_ofx(drx.Ofx(effect.plugin, params))
                else:
                    nodes[i] = drx.Node(label, ofx=drx.Ofx(effect.plugin, params))
                changes.append((i, was, params))
            if place != "cst_in_and_out":
                other = "CST OUT" if place == "cst_in" else "CST IN"
                kept = next(m for m in nodes if m.label == other)
                rec709 = (place == "cst_in" and changes[0][2].get("inputColorSpace") == cst.REC709) or (
                    place == "cst_out" and _norm(_lut(kept)).lower().endswith(
                        library.rel(library.CAMERA_FILES["rec709"]).lower()))
                if rec709 and _lut(kept):
                    say.append("Clip %d is Rec.709: its CST IN is the exact inverse of its CST OUT, so with one of them "
                               "DaVinci Resolve's own Color Space Transform and the other NOLGIA's DCTL it does not "
                               "come back unchanged. Use place cst_in_and_out." % n)
        version, previous = self.new_version(item)
        try:
            self.apply_nodes(item, nodes, facts, folder, "fx%d" % n)
            back = self.read_graph(item)
            for d in back:
                d["fx"] = FX.tool_name(d["tools"])
            problem = None
            if [d["label"] for d in back] != [node.label for node in nodes]:
                problem = "its nodes read back as %s, not %s" % (
                    ", ".join(d["label"] or "?" for d in back), ", ".join(node.label or "?" for node in nodes))
            else:
                for i, _was_, _params in changes:
                    if _norm(back[i]["lut"]):
                        problem = "node %d (%s) still has %s on it" % (i + 1, back[i]["label"], back[i]["lut"])
                    elif back[i]["fx"] != effect.name:
                        problem = "node %d (%s) reads back with %s, not the %s" % (
                            i + 1, back[i]["label"], back[i]["fx"] or "no Resolve FX", effect.name)
        except CommandError as err:
            problem = str(err)
        if problem:
            call(item, "LoadVersionByName", previous, 0)
            call(item, "DeleteVersionByName", version, 0)
            raise CommandError("%s; it is back on %s" % (problem, previous or "its earlier version"))
        listed = conversions(nodes)
        for c in listed:  # the read back confirms each node's LUT and Resolve FX; the way it converts is what was written
            c["read_back"] = {"lut": back[c["node"] - 1]["lut"], "fx": back[c["node"] - 1]["fx"]}
        double = _double(listed)
        if double:
            say.append("Clip %d now converts into or out of the working space more than once (its conversions list "
                       "the nodes): take one of them away." % n)
        out = {"clip": n, "name": name, "version": version, "your_version": previous, "from": source,
               "changed": [{"node": i + 1, "label": nodes[i].label, "was": was,
                            "now": "%s: %s" % (effect.name, effect.words(effect.plain(params)))}
                           for i, was, params in changes],
               "nodes": [{"node": d["node"], "label": d["label"], "lut": d["lut"], "fx": d["fx"]} for d in back],
               "conversions": listed, "double_conversion": double}
        if gamma:
            out["output_gamma"] = {"used": gamma[0], "chosen_by": gamma[1]}
        return out

    def apply_cameras(self, project, tl, facts, clips, args, science):
        """Each clip's camera before the grade: (answers, made). Metadata first (camera_answers); a clip it leaves
        not sure is measured (measure_cameras): an ungraded clip as it is, a graded one in its new version with every
        node empty (made: {clip: (that version, the clip's own)}, which apply goes on in). When a clip is still not
        sure, or the maker's LUT its camera needs is not on this computer, the versions made are taken back and
        NOLGIA asks (camera_refusal) or refuses by name (camera.refusal); nothing else has changed then."""
        answers = self.camera_answers(clips, args)
        made = {}
        self.maker_cst_in = {}
        if science != "yrgb":
            return answers, made  # Resolve's color management takes the clips in: CST IN and CST OUT stay empty
        folder = None
        before_tc = call(tl, "GetCurrentTimecode")
        ok = False
        try:
            if any(a.get("measure") for a in answers.values()):
                folder = tempfile.mkdtemp(prefix="nolgia-camera-")
                later = self.measure_cameras(answers, clips, project, tl, facts, folder, science)
                items = dict(clips)
                for n in later:
                    made[n] = self.new_version(items[n])
                    self.apply_nodes(items[n], [drx.Node(label) for label in LABELS], facts, folder, "camera%d" % n)
                    answers[n] = K.decide(answers[n], *self.picture_verdict(project, tl, facts, items[n], folder))
            refused = self.camera_refusal(answers, clips)
            if refused is None:
                self.maker_cst_in = self.maker_luts(answers, args)
                if self.maker_cst_in:
                    # A maker's DCTL written now is not in DaVinci Resolve's LUT list yet, and a node whose DCTL is
                    # not in the list passes its picture through with no error (Resolve 21.1.1 on Windows).
                    call(project, "RefreshLUTList")
                missing = sorted(set(a["camera"] for a in answers.values() if a.get("camera") in K.MAKER_LUTS)
                                 - set(self.maker_cst_in))
                if missing:
                    which = [(n, a) for n, a in sorted(answers.items()) if a.get("camera") == missing[0]]
                    refused = CommandError("%s %s: %s" % (
                        ", ".join("Clip %d (%s)" % (n, a["name"]) for n, a in which[:6]),
                        "was recorded in %s" % K.label(missing[0]) if len(which) == 1 else "were recorded in %s"
                        % K.label(missing[0]), K.refusal(missing[0])),
                        result={"needs_lut": missing[0], "clips": [n for n, _ in which]})
            if refused is not None:
                raise refused
            ok = True
        finally:
            if not ok:
                self.drop_versions(clips, made)
            if folder is not None:
                if before_tc:
                    self.ops.set_playhead(tl, before_tc)
                shutil.rmtree(folder, ignore_errors=True)
        return answers, made

    def apply(self, args):
        started = time.time()
        project = self.ops.project()
        tl = self.ops.timeline(project)
        facts = self.ops.timeline_facts(tl)
        science, mode = self.project_science(project)
        clips = self.clips(tl, args["clips"])
        if args.get("reference") and science != "yrgb":
            raise CommandError("The reference match works in a project that is not color managed (DaVinci YRGB), as "
                               "the correction does; this project is %s. Use a DaVinci YRGB project, or grade without "
                               "`reference`." % mode)
        if args["match"] and args["match"] not in [n for n, _ in clips]:
            clips_all = self.clips(tl, "all")
            hero = [(n, i) for n, i in clips_all if n == args["match"]]
            if not hero:
                raise CommandError("There is no clip %d on the timeline to match to." % args["match"])
            clips = sorted(clips + hero, key=lambda t: t[0])
        per_clip = args.get("per_clip") or {}
        numbers = [c for c, _ in clips]
        missing = sorted(n for n in per_clip if n not in numbers)
        if missing:  # before anything is changed
            raise CommandError(_not_graded(missing, numbers))
        outside = sorted(c for s in args.get("scenes") or () for c in s["clips"] if c not in numbers)
        if outside:  # before anything is changed: "selected" or "current" without a scene's clip
            raise CommandError(_scenes_outside(outside, numbers))
        groups = scene_groups(numbers, args)
        scene_of = dict((n, g) for g in groups for n in g["clips"])
        # Each clip's settings: the call's own, with its per_clip entry on top (the call's own dict when it has none).
        mine = dict((n, dict(args, **per_clip[n]) if n in per_clip else args) for n, _ in clips)
        root = self.lut_root()
        library.install_base(root)
        look_path = self.look_path(root, args, science)
        steps = self.film_steps(root, args, science)
        # A clip with its own hue bands or sky has its own DCTLs (each distinct setting is its own file in Steps).
        own_steps = dict((n, steps if mine[n] is args else self.film_steps(root, mine[n], science)) for n, _ in clips)
        call(project, "RefreshLUTList")
        # The reference pictures first: when DaVinci Resolve cannot read one, nothing in the project has changed.
        ref = self.read_references(args, science, steps) if args.get("reference") else None
        answers, made = self.apply_cameras(project, tl, facts, clips, args, science)
        cameras = dict((n, (a.get("camera"), a["found_by"])) for n, a in answers.items())
        if (args.get("grain") or {}).get("mode") == "light":
            # Once each clip's camera is known, and before anything else changes: a version made to read a camera
            # is taken back.
            not_709 = [(n, item, cameras[n][0]) for n, item in clips if cameras[n][0] != "rec709"]
            if not_709:
                self.drop_versions(clips, made)
                raise CommandError(_light_refused_clips(not_709))
        folder = tempfile.mkdtemp(prefix="nolgia-grade-")
        before_tc = call(tl, "GetCurrentTimecode")
        results = {}
        cst_out = gamma_info = None
        self.out_gamma = cst.output_gamma(args.get("output_gamma"))[0]  # read by finished_picture
        try:
            stats = {}
            # The grids of the frames measured in a scene with a hero, for the whole picture's witness of the first
            # pass (corrections): in memory only, dropped once it has run; no answer, log line or file holds them.
            # They are the settled stills the clip's stats are measured on, black bars left out (still_stats).
            grids = {}
            for n, item in clips:
                version, previous = made[n] if n in made else self.new_version(item)
                results[n] = dict({"clip": n, "name": call(item, "GetName")}, **self.camera_fields(answers[n]))
                results[n].update({"version": version, "your_version": previous})
                if args.get("scenes"):  # its scene, counted from 1, and that scene's hero when it has one
                    results[n]["scene"] = scene_of[n]["scene"]
                    if scene_of[n]["match"]:
                        results[n]["hero"] = scene_of[n]["match"]
                camera = cameras[n][0] or "rec709"
                if scene_of[n]["correct"] and science == "yrgb":
                    # Measured as shot: no trim (and every node after EXPOSURE switched off below).
                    self.apply_nodes(item, self.tree(camera, science, args=_untrimmed(mine[n]), steps=own_steps[n]),
                                     facts, folder, "measure%d" % n)
                    g = call(item, "GetNodeGraph")
                    for i in self.nodes_after_exposure(g):
                        call(g, "SetNodeEnabled", i, False)
                    frames = [] if scene_of[n]["match"] else None
                    stats[n] = self.still_stats(project, tl, facts, self.frame_offsets(item, facts, args["frames"]),
                                                folder, frames)
                    if frames:
                        grids[n] = frames
            corrections = self.corrections(clips, stats, args, grids=grids) if stats else {}
            grids.clear()
            # The trims (exposure and balance, the call's or a clip's own) go on last: the check after the first pass
            # measures the correction without them.
            untrimmed = dict((n, _untrimmed(mine[n]) if corrections and _trimmed(mine[n]) else mine[n])
                             for n, _ in clips)
            final = {}
            for n, item in clips:
                camera = cameras[n][0] or "rec709"
                bal, exp, matched_on = corrections.get(n, ((0.0, 0.0, 0.0), 0.0, {}))
                final[n] = (bal, exp)
                self.apply_nodes(item, self.tree(camera, science, bal, exp, untrimmed[n], look_path, own_steps[n]),
                                 facts, folder, "grade%d" % n)
                info = self.transforms(camera, science, args, steps)[2]
                if info:
                    results[n]["cst_in"] = info["cst_in"]
                    if info.get("cst_in_why"):
                        results[n]["cst_in_why"] = info["cst_in_why"]
                    gamma_info = info["output_gamma"]
                    this_out = {"node": info["cst_out"]}
                    if info.get("cst_out_why"):
                        this_out["why"] = info["cst_out_why"]
                    if camera in K.MAKER_LUTS:
                        results[n]["cst_out"] = this_out  # this clip's own; the run's is the other clips'
                    else:
                        cst_out = this_out
                results[n]["balance_stops"] = [round(b, 3) for b in bal]
                results[n]["exposure_stops"] = round(exp, 3)
                if matched_on:
                    results[n]["matched_on"] = {k: v for k, v in matched_on.items()
                                                if k not in ("left_as_shot", "exposure_kept")}
                    if matched_on.get("left_as_shot"):
                        results[n]["left_as_shot"] = matched_on["left_as_shot"]
                    if matched_on.get("exposure_kept"):
                        results[n]["exposure_kept"] = matched_on["exposure_kept"]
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
            own = dict((n, (untrimmed[n], own_steps[n])) for n, _ in clips)
            if corrections:
                final.update(self.verify(clips, project, tl, facts, folder, results, args, corrections, cameras,
                                         science, look_path, steps, own=own))
            for n, item in clips:
                if untrimmed[n] is not mine[n]:
                    bal, exp = final[n]
                    self.apply_nodes(item, self.tree(cameras[n][0] or "rec709", science, bal, exp, mine[n], look_path,
                                                     own_steps[n]), facts, folder, "trim%d" % n)
                if args.get("per_clip") or args.get("balance_trim"):
                    # What this shot got: its trims and its optional nodes that are on.
                    if mine[n].get("exposure_trim"):
                        results[n]["exposure_trim_stops"] = mine[n]["exposure_trim"]
                    if mine[n].get("balance_trim"):
                        results[n]["balance_trim_stops"] = list(mine[n]["balance_trim"])
                    results[n]["steps_on"] = [label for label in LABELS if own_steps[n].get(label)]
            if ref is not None:
                # Fitted on each clip as corrected, its own trims on; laid with its own settings and steps.
                matched = self.reference_match(clips, project, tl, facts, folder, args, science, cameras, final,
                                               look_path, steps, ref, root,
                                               own=dict((n, (mine[n], own_steps[n])) for n, _ in clips))
                for n, _ in clips:
                    results[n]["reference_match"] = matched[n]
            order = [n for n, _ in clips]
            if args.get("grain"):
                # After every node is set (the correction and the reference match measured the clips without new
                # grain) and before the finished picture, which is then read with it, as the viewer shows it.
                grain = grain_step(clips, args["grain"])
                for n, _ in clips:
                    results[n]["grain"] = grain["clips"][n]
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
        finally:
            if before_tc:
                self.ops.set_playhead(tl, before_tc)
            shutil.rmtree(folder, ignore_errors=True)
        self.ops.changed = True
        out = {"project": call(project, "GetName"), "timeline": call(tl, "GetName"), "color_science": mode,
               "clips": [results[n] for n, _ in clips], "hero": args["match"], "seconds": round(time.time() - started, 1),
               "transform": args.get("transform", "native") if science == "yrgb" else None,
               "look": args["look"], "strength": args["strength"] if (args["look"] not in (None, "none") or args.get("lut")) else None,
               "lut": _lut_brief(self.lut_used) if getattr(self, "lut_used", None) else None,
               "lut_folder": os.path.join(root, library.SUBFOLDER), "cost": "free: it ran in DaVinci Resolve",
               "finished_picture": finished_summary}
        if science == "yrgb":
            out["cst_out"] = cst_out or next((results[n]["cst_out"] for n, _ in clips if "cst_out" in results[n]), None)
            out["output_gamma"] = gamma_info
            if gamma_info and cst.OUTPUT_GAMMAS[self.out_gamma][2] != 2.4:
                gamma_info["finished_picture"] = ("read as the Gamma 2.4 code values of the same light: the table "
                                                  "is in those")
        on = [label for label in LABELS if any(own_steps[n].get(label) for n, _ in clips)]  # on for any clip
        if on or steps.get("held") or args.get("exposure_trim") or args.get("balance_trim") or args.get("per_clip"):
            out["steps"] = {"on": on, "held_top": bool(steps.get("held")),
                            "exposure_trim_stops": args.get("exposure_trim") or 0.0}
            if args.get("balance_trim"):
                out["steps"]["balance_trim_stops"] = list(args["balance_trim"])
            if args.get("per_clip"):
                out["steps"]["per_clip"] = sorted(args["per_clip"])
        if ref is not None:
            out["reference"] = self.reference_words(args, ref, results, clips)
        if args.get("recipe"):
            out["recipe"] = {"name": args["recipe"], "filled": args.get("recipe_filled", []),
                             "grain": _recipe_grain(args.get("grain"))}
        if args.get("grain"):
            out["grain"] = grain["summary"]
        left = [results[n] for n, _ in clips if results[n].get("left_as_shot")]
        if left:
            against = (" against clip %d" % args["match"]) if args["match"] else ""
            if args.get("scenes"):  # each against its own scene's hero, when it has one
                heroes = set(r.get("hero") for r in left)
                against = ("" if None in heroes else " against clip %d" % heroes.pop() if len(heroes) == 1
                           else " against its scene's hero" if len(left) == 1 else " against their scenes' heroes")
            out["left_as_shot"] = {
                "clips": [r["clip"] for r in left],
                "say": "%s left as shot: %s. The plugin cannot tell a camera's mistake from the scene's own colour "
                       "at that distance (the ground in late sun, a close-up with nothing white in it), and a wrong "
                       "guess paints the shot. Balance %s by eye%s on the 02 BALANCE and 03 EXPOSURE nodes; or, if "
                       "the palest bright thing in the shot really is white or grey, run again with trust_white: %s."
                       % ("Clip %d was" % left[0]["clip"] if len(left) == 1
                          else "Clips %s were" % ", ".join(str(r["clip"]) for r in left),
                          "; ".join("clip %d's white is %.2f stops from %s%s" % (
                              r["clip"], r["left_as_shot"]["gap_stops"], r["left_as_shot"]["from"],
                              WHOLE_MATCHED if r["left_as_shot"].get("whole_picture_matched") else "")
                                    for r in left),
                          "it" if len(left) == 1 else "them", against, [r["clip"] for r in left])}
        # The level, read two ways (see exposure_hints): kept against its hero or its clips' median, and named against
        # middle gray. A clip that is both gets one sentence, the same in both places.
        hint = self.exposure_hints(clips, stats, final, args, results, mine)
        kept = [results[n] for n, _ in clips if results[n].get("exposure_kept")]
        if kept:
            out["exposure_kept"] = {"clips": [r["clip"] for r in kept], "say": _exposure_kept_say(kept)}
        if hint:
            out["exposure_hint"] = hint
        if args.get("scenes"):
            out["scenes"] = [_scene_summary(g, results, corrections) for g in groups]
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
            if science == "aces" and args.get("per_clip"):
                out["note"] += (" So are the clips' own hue bands and sky; their exposure and balance trims are set "
                                "as asked.")
            if args.get("output_gamma", "auto") != "auto":
                out["note"] += (" output_gamma was not used: the project's own color management sets the output "
                                "gamma (Project Settings > Color Management).")
        return fit_result(out)

    # .......................................................... a clip dark or bright on its own (NOL-2894)

    def exposure_hints(self, clips, stats, final, args, results, mine=None):
        """Names in results each measured clip that sits exposurehint.HINT_STOPS or more from middle gray, keeps every
        measured clip's level for inspect, and gives the answer's exposure_hint (None when no clip is named).
        Nothing is moved for it: final holds the (balance, exposure) each clip was graded with, and mine each clip's
        own settings (its per_clip trim is the one its 03 EXPOSURE carries).

        One rule with the correction's exposure_kept (EXPOSURE_TRUST_STOPS): a level is read against two things, and
        each figure says what it counts from. Against the clip's hero (or the median of its clips), more than
        EXPOSURE_TRUST_STOPS apart is taken as another light and the exposure is kept; against middle gray,
        HINT_STOPS or more is named dark or bright. Neither moves a level on its own. A clip that is both gets one
        sentence (_kept_and_named_say) with both figures and both ways to move it: its hint's say is that sentence,
        and so is its part of the answer's exposure_kept.say."""
        hints, levels = {}, []
        mine = mine or {}
        for n, item in clips:
            st = stats.get(n) or {}
            if not st.get("ok"):
                continue
            trim = (mine.get(n) or args).get("exposure_trim") or 0.0
            exposure = final.get(n, ((0.0, 0.0, 0.0), 0.0))[1]
            hints[n] = EH.hint(n, results[n]["name"], st["key"], exposure, trim)
            if hints[n]:
                kept = results[n].get("exposure_kept")
                if kept:
                    hints[n]["kept"] = kept["why"]
                    hints[n]["say"] = _kept_and_named_say(n, results[n]["name"], kept, hints[n])
                results[n]["exposure_hint"] = hints[n]
            levels.append((call(item, "GetUniqueId", default=None), results[n].get("version"),
                           {"key": round(st["key"], 6), "exposure_stops": round(exposure, 4), "trim": trim,
                            "name": results[n]["name"]}))
        if levels:
            EH.keep(levels)
        hero = args["match"]
        if args.get("scenes"):  # each named clip graded against its own scene's hero, when its scene has one
            heroes = set(results[n].get("hero") for n, h in hints.items() if h and results[n].get("hero"))
            hero = heroes.pop() if len(heroes) == 1 else "its scene's hero's" if heroes else None
        return EH.summary(hints, hero, bool(args.get("reference")))

    def kept_exposure(self, n, item, clip):
        """inspect's exposure hint for a clip: from the level NOLGIA's grade of its current color version kept on
        this computer (exposurehint.keep), so nothing is measured and nothing in the project changes."""
        level = EH.kept(call(item, "GetUniqueId", default=None), clip.get("version"))
        return EH.from_kept(n, clip["name"], level) if level else None

    # .......................................................... the reference match (NOL-2878)

    def read_references(self, args, science, steps):
        """{"pooled": the pictures' stats as one sample, "each": [stats of each picture]}: DaVinci Resolve reads the
        pictures through the CST IN a Rec.709 clip gets in this grade (the exact inverse of its CST OUT), so a clip
        that measures like them in DWG/DI shows like them after CST OUT."""
        node_in = self.transforms("rec709", science, args, {"display_look": (steps or {}).get("display_look")})[0]
        read = R.read(self.ops, args["reference"], node_in, self.log)
        grids = [g for _, g in read]
        pooled = RM.stats(grids)
        if not pooled.get("ok"):
            raise CommandError("NOLGIA could not read the reference picture%s: %s" % (
                "" if len(grids) == 1 else "s", pooled.get("why")))
        return {"pooled": pooled, "each": [RM.stats([g]) for g in grids]}

    def still_grids(self, project, tl, facts, offsets, folder):
        """The frames at offsets as DI grids (measure.GRID), as the nodes switched on show them."""
        grids = []
        for k, offset in enumerate(offsets):
            path = os.path.join(folder, "r%d.tif" % k)
            if not self.ops.set_playhead(tl, self.ops.offset_timecode(facts, offset)):
                continue
            if R.settled_still(self.ops, project, path) is None:
                continue
            try:
                grids.append(M.read_clip_grid(path))  # its black bars left out
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        return grids

    def measured_grids(self, item, project, tl, facts, folder, args, keep=MEASURED):
        """The clip's frames with only the nodes labelled in keep on; every node is switched on again after. The
        playhead goes to the clip before its nodes are switched, so the switch is made on the clip Resolve shows."""
        offsets = self.frame_offsets(item, facts, args["frames"])
        self.ops.set_playhead(tl, self.ops.offset_timecode(facts, offsets[0]))
        g = call(item, "GetNodeGraph")
        off = self.nodes_after_exposure(g, keep)
        for i in off:
            call(g, "SetNodeEnabled", i, False)
        try:
            return self.still_grids(project, tl, facts, offsets, folder)
        finally:
            for i in off:
                call(g, "SetNodeEnabled", i, True)

    def reference_match(self, clips, project, tl, facts, folder, args, science, cameras, final, look_path, steps, ref,
                        root, own=None):
        """Fit REF TONE and REF COLOR on each clip as corrected (CST IN, BALANCE and EXPOSURE on), or on the hero
        for every clip when there is one, lay them, and measure again. {clip: what the answer says of it}. own:
        {clip: (its settings, its steps)} when a clip has settings of its own (per_clip), so the tree laid with the
        match keeps its own trims, hue bands and sky; else args and steps."""
        pooled = ref["pooled"]
        about = R.names(args["reference"])
        before = dict((n, self.measured_grids(item, project, tl, facts, folder, args)) for n, item in clips)
        hero = args["match"]
        fits = {}
        if hero:
            fit = RM.fit(before[hero], pooled) if before.get(hero) else {"ok": False, "why": "no frame of the hero"}
            for n, _ in clips:
                fits[n] = fit
        else:
            for n, _ in clips:
                fits[n] = (RM.fit(before[n], pooled) if before[n] else
                           {"ok": False, "why": "DaVinci Resolve exported no frame of it"})
        paths = {}
        for n, _ in clips:
            fit = fits[n]
            if fit.get("ok"):
                tone = RM.tone_dctl(fit["tone"], args["strength"], about)
                color = RM.color_dctl(fit["color"], args["strength"], about)
                paths[n] = {"REF TONE": library.install_step(root, *tone),
                            "REF COLOR": library.install_step(root, *color)}
        if paths:
            call(project, "RefreshLUTList")
        out = {}
        for n, item in clips:
            fit = fits[n]
            if n not in paths:
                out[n] = {"matched": False, "why": "the clip could not be read: %s" % (fit.get("why") or "no frame")}
                continue
            bal, exp = final[n]
            mine, mine_steps = (own or {}).get(n, (args, steps))
            self.apply_nodes(item, self.tree(cameras[n][0] or "rec709", science, bal, exp, mine, look_path,
                                             dict(mine_steps or {}, **paths[n])), facts, folder, "ref%d" % n)
            after, twin_gap = self.matched_grids(item, project, tl, facts, folder, args, before[n], fits[n])
            was = RM.stats(before[n], edges=pooled["edges"])
            now = RM.stats(after, edges=pooled["edges"]) if after else {"ok": False, "why": "no frame exported"}
            out[n] = {"matched": True, "fitted_on": ("clip %d, the hero" % hero) if hero else "this clip",
                      "tone_dctl": paths[n]["REF TONE"], "color_dctl": paths[n]["REF COLOR"],
                      "before": RM.numbers(was), "after": RM.numbers(now),
                      "gap_before": RM.gap(was, pooled), "gap_after": RM.gap(now, pooled)}
            if twin_gap is not None and twin_gap > TWIN_GAP:
                out[n]["after_note"] = ("DaVinci Resolve's frame still differed from the two nodes' own math after "
                                        "%.0f s (mean %.4f), so the numbers after may not be the match's"
                                        % (TWIN_WAIT * TWIN_TRIES, twin_gap))
            capped = {"tone": fit["tone"]["capped"], "color": fit["color"]["capped"]}
            if capped["tone"] or capped["color"]:
                out[n]["capped"] = capped
        return out

    def matched_grids(self, item, project, tl, facts, folder, args, before, fit):
        """(grids, gap): the clip's frames with REF TONE and REF COLOR on, as DaVinci Resolve draws them, and their
        mean difference from the two nodes' Python twins on the same frames before. A new DCTL is compiled the first
        time it is drawn, and until then Resolve can show the frame without it, so the frames are read again, TWIN_WAIT
        seconds apart, while they are further than TWIN_GAP from the twins."""
        predicted = [[RM.match_python(p, fit, args["strength"]) for p in grid] for grid in before]
        after, gap = [], None
        for k in range(TWIN_TRIES + 1):
            if k:
                time.sleep(TWIN_WAIT)
            after = self.measured_grids(item, project, tl, facts, folder, args, MEASURED + REF_LABELS)
            if len(after) != len(predicted):
                return after, None
            diffs = [abs(a - b) for g, h in zip(after, predicted) for p, q in zip(g, h) for a, b in zip(p, q)]
            gap = sum(diffs) / max(1, len(diffs))
            if gap <= TWIN_GAP:
                break
        return after, gap

    def reference_words(self, args, ref, results, clips):
        """The answer's reference part: the pictures, their numbers (pooled and each), and what to read."""
        matched = [n for n, _ in clips if results[n].get("reference_match", {}).get("matched")]
        out = {"pictures": list(args["reference"]), "strength": args["strength"],
               "numbers": RM.numbers(ref["pooled"]),
               "each": [dict(RM.numbers(st), picture=os.path.basename(p))
                        for p, st in zip(args["reference"], ref["each"])],
               "hero": args["match"], "matched": matched,
               "units": ("DaVinci Wide Gamut / Intermediate code values, read after CST IN: black, mid and white are "
                         "each channel's 2nd, 50th and 98th percentile (r, g, b), and luma's; chroma is (u, v) = "
                         "(b - y, r - y) per luma band; gap is the largest difference from the reference (tone over "
                         "luma's black, mid and white; chroma over the bands)."),
               "say": ("REF TONE and REF COLOR hold the match. Switch both off to see the clip as corrected, without "
                       "it. The pictures were read on this computer and nothing was uploaded.")}
        unmatched = [n for n, _ in clips if n not in matched]
        if unmatched:
            out["not_matched"] = unmatched
        return out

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
        """One clip: the same frames the grade measured (frame_offsets), no more, each as DaVinci Resolve has drawn it
        (reference.settled_still): right after the grade, its first export can still hold the frame from before."""
        skin_at = (st or {}).get("skin_at") or {}
        box_at = (st or {}).get("box_at") or {}  # read where the grade measured, so skin_at's points are the same
        stills, skin, failed = [], [], None
        for k, offset in enumerate(self.frame_offsets(item, facts, args["frames"])):
            path = os.path.join(folder, "f%d.tif" % k)
            if not self.ops.set_playhead(tl, self.ops.offset_timecode(facts, offset)):
                failed = "DaVinci Resolve did not move the playhead to its frames"
                continue
            if R.settled_still(self.ops, project, path) is None:  # the frame as drawn, not the one before
                failed = "DaVinci Resolve exported no frame"
                continue
            still = None
            try:
                still = S.read_still(path, box_at[k] if k in box_at else S.BARS)
                gamma = cst.OUTPUT_GAMMAS[getattr(self, "out_gamma", "gamma 2.4")][2]
                if gamma != 2.4:
                    # Rec.709-A code values, read as the Gamma 2.4 code values of the same light: the table's terms.
                    # The ends (code 0 and 1) are the same in both.
                    still["grid"] = [[C.regamma(c, gamma, 2.4) for c in p] for p in still["grid"]]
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

    def corrections(self, clips, stats, args, prefer=None, grids=None):
        """{clip: ((r, g, b) balance stops, exposure stops, what it matched on)}.

        Colour: the clip's white (the least saturated bright pixels) and its skin (found after the white's cast is
        taken out, so a cast cannot change which pixels count), averaged when both are there. Exposure: the median
        of what white, skin and key each say, so one of them caught out by the framing cannot decide alone.
        Matching takes each clip's colour and level to the hero's; the hero keeps its own unless neutral_hero.

        grids ({clip: its measured frames' grids, as still_stats keeps them}): on the first pass, a clip matched to
        a hero whose grids are both at hand also has the whole picture as a witness of its colour (whole_witness,
        WHOLE_ALIKE_STOPS). With none, white and skin alone, as before.

        A colour move wider than BALANCE_TRUST_STOPS is not made (see the constant): that clip is left as it was
        shot, with "left_as_shot" in its third value saying how far off its white is and what the move would have
        been. Its level is left too, since its skin was found after taking that same "cast" out. A clip named in
        `trust_white` is corrected whatever the gap.

        A level move wider than EXPOSURE_TRUST_STOPS is not made either, unless the person gave `exposure: "match"`
        (see the constant): with a hero, the clip keeps its exposure and its colour is still matched; with none
        ("even"), a clip that far from the median is kept, not pulled. Its third value's "exposure_kept" says how far
        and from what. So is a clip whose readings of its level disagree (level_match). The check after a pass
        (prefer given) settles the moves the pass made; it decides nothing of this again.

        With `scenes`, each scene is corrected as its own group (scene_groups): its own hero, its own median, and
        none of it when the scene says `correct: false`. With none, the call's clips are one group, as before."""
        out = {}
        numbers = [n for n, _ in clips]
        for group in scene_groups(numbers, args):
            if group["correct"]:
                out.update(self._group_corrections(group, stats, args, prefer, grids))
        return out

    def _group_corrections(self, group, stats, args, prefer=None, grids=None):
        """corrections for one group of clips (scene_groups), with its own hero (group["match"]) or none."""
        clips = [(n, None) for n in group["clips"]]
        good = {n: s for n, s in stats.items() if s.get("ok")}
        hero = group["match"] if group["match"] in good else None
        mode = args["exposure"]
        if mode == "auto":
            mode = "match" if hero else "even"
        # The trust gap: only the person's own "match" moves a level past it, and only the first pass decides it.
        gated = args["exposure"] != "match" and prefer is None
        median_is = "its scene's median" if group["scene"] else "the clips' median"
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
        whole = {}  # {clip: what the whole picture said, where it changed the match (whole_witness)}
        hero_bands = []  # the hero's whole picture, read once, when a clip asks for it
        for n, _ in clips:
            s = good.get(n)
            if s is None:
                continue
            if hero and n != hero:
                mine, theirs = casts(s), casts(good[hero])
                keys = [k for k in ("white", "skin") if k in mine and k in theirs]
                move = [sum(mine[k][c] - theirs[k][c] for k in keys) / len(keys) for c in range(3)]
                on, to = "+".join(keys), "clip %s's" % hero
                if prefer is None and n not in trusted and grids and grids.get(n) and grids.get(hero):
                    if not hero_bands:
                        hero_bands.append(whole_bands(grids[hero]))
                    said = whole_witness(grids[n], hero_bands[0], s, good[hero], move, keys, to)
                    if said:
                        whole[n] = said
            elif hero:
                move = M.cast_stops(s["white"]) if args["neutral_hero"] else zero
                on, to = "hero (white made neutral)" if args["neutral_hero"] else "hero (kept)", "neutral"
            else:
                move, on, to = M.cast_stops(s["white"]), "white", "neutral"
            if n in whole:
                colour[n] = (whole[n]["move"], whole[n]["on"], whole[n]["left"])
            elif far(n, move):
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
                keep = "kept: its white is %.2f stops from %s%s, too far to trust; set it by eye" % (
                    left["gap_stops"], left["from"], WHOLE_MATCHED if left.get("whole_picture_matched") else "")
                bal = hero_bal if (hero and n != hero) else zero
                out[n] = ([clamp(b, MAX_BALANCE_STOPS) for b in bal], 0.0,
                          {"colour": keep, "exposure": "kept: set it by eye", "left_as_shot": left})
                if n in whole:
                    out[n][2]["whole_picture"] = whole[n]["facts"]
                continue
            bal = [move[c] + hero_bal[c] for c in range(3)] if (hero and n != hero) else move
            bal = [clamp(b, MAX_BALANCE_STOPS) for b in bal]
            kept = None
            if mode == "keep" or (hero and n == hero):
                exp, lon = 0.0, "kept"
            elif mode == "match" and hero:
                # The person's own "match" takes skin alone on a frame too dark for its key (their word, and no
                # reading says otherwise); readings that disagree stay kept in every mode.
                exp, lon = self.level_match(s, good[hero], (prefer or {}).get(n), alone=args["exposure"] == "match")
                if prefer is None and lon in (READINGS_DISAGREE, SKIN_ALONE):
                    kept = {"why": lon[len("exposure kept: "):], "from": "clip %s's" % hero,
                            "skin_stops": round(math.log2(good[hero]["skin_y"] / s["skin_y"]), 2)}
                    if lon == READINGS_DISAGREE:
                        kept["key_stops"] = round(math.log2(good[hero]["key"] / s["key"]), 2)
                elif gated and abs(exp) > EXPOSURE_TRUST_STOPS:
                    kept = {"why": "another light", "gap_stops": round(abs(exp), 2),
                            "side": "under" if exp > 0 else "over", "from": "clip %s's" % hero,
                            "would_have_moved_stops": round(exp, 3)}
                    exp, lon = 0.0, "kept: its level is %.2f stops %s clip %s's, taken as another light" % (
                        abs(kept["would_have_moved_stops"]), kept["side"], hero)
                exp = clamp(exp, MAX_EXPOSURE_STOPS)
            else:  # even: halfway to the clips' median white level, at most a stop
                apart = median_white - levels(s)["white"]
                if gated and abs(apart) > EXPOSURE_TRUST_STOPS:
                    kept = {"why": "another light", "gap_stops": round(abs(apart), 2),
                            "side": "under" if apart > 0 else "over", "from": median_is,
                            "would_have_moved_stops": round(clamp(0.5 * apart, 1.0), 3)}
                    exp, lon = 0.0, "kept: its level is %.2f stops %s %s, taken as another light" % (
                        abs(apart), kept["side"], median_is)
                else:
                    exp = clamp(0.5 * apart, 1.0)
                    lon = "white, halfway to %s" % median_is
            out[n] = (bal, exp, {"colour": on, "exposure": lon})
            if n in whole:
                out[n][2]["whole_picture"] = whole[n]["facts"]
            if kept:
                out[n][2]["exposure_kept"] = kept
        return out

    @staticmethod
    def level_match(s, hero, prefer=None, alone=False):
        """Stops that take clip s to the hero's level. The white leads (bright neutral things are the steadiest
        across framings); skin is averaged in when it agrees within half a stop; the key only when neither white
        is usable, and never when the frame is mostly near black (night), where it reads noise.

        With no usable white, skin alone is not believed: warm foliage or an orange vest passes the skin test on a
        frame with no person in it. It is used only when the key (usable by the rule above) says the same within
        WITNESS_AGREE_STOPS; otherwise no move, and the reason: READINGS_DISAGREE, or SKIN_ALONE when the frame is
        too dark for its key. alone (the person gave `exposure: "match"`): skin with no key to confirm it is taken, as
        before, since nothing contradicts it; readings that disagree are never taken."""
        white_ok = s["white_saturation"] < 0.25 and hero["white_saturation"] < 0.25
        white = math.log2(max(hero["white_y"], 1e-6) / max(s["white_y"], 1e-6))
        skin = None
        if "skin_y" in s and "skin_y" in hero:
            skin = math.log2(hero["skin_y"] / s["skin_y"])
        key_ok = min(s["key"], hero["key"]) > 0.01
        if prefer:  # the check after a pass measures the way the pass did
            if prefer.startswith("kept") or prefer.startswith("exposure kept"):
                return 0.0, prefer  # the pass kept the level: there is nothing to settle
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
            if not key_ok:
                return (skin, "skin") if alone else (0.0, SKIN_ALONE)
            if abs(math.log2(hero["key"] / s["key"]) - skin) > WITNESS_AGREE_STOPS:
                return 0.0, READINGS_DISAGREE
            return skin, "skin"
        if key_ok:
            return math.log2(hero["key"] / s["key"]), "key"
        return white, "white (low confidence)"

    def verify(self, clips, project, tl, facts, folder, results, args, corrections, cameras, science, look_path,
               steps=None, own=None):
        """Measure each clip again through CST IN, BALANCE and EXPOSURE; correct once more what is left. Returns
        {clip: (balance, exposure)} for the clips it moved again. own: {clip: (its settings without the trims, its
        steps)} for the tree a clip is set again with; else args and steps."""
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
        residuals = self.second_pass(clips, after, args, corrections)
        for n, item in clips:
            if n not in residuals:
                continue
            residual_bal, residual_exp, matched = residuals[n]
            bal, exp, _ = corrections[n]
            results[n]["residual_after_first_pass"] = {"balance_stops": [round(b, 3) for b in residual_bal],
                                                       "exposure_stops": round(residual_exp, 3),
                                                       "matched_on": matched}
            if after.get(n, {}).get("ok"):
                st = after[n]
                results[n]["residual_after_first_pass"]["measured"] = {
                    "white_level": round(st["white_y"], 4), "white_saturation": round(st["white_saturation"], 3),
                    "skin_level": round(st.get("skin_y", 0), 4), "key": round(st["key"], 4)}
            if max(abs(b) for b in residual_bal) > 0.03 or abs(residual_exp) > 0.03:
                bal = [max(-MAX_BALANCE_STOPS, min(MAX_BALANCE_STOPS, b + r)) for b, r in zip(bal, residual_bal)]
                exp = max(-MAX_EXPOSURE_STOPS, min(MAX_EXPOSURE_STOPS, exp + residual_exp))
                camera = cameras[n][0] or "rec709"
                mine, mine_steps = (own or {}).get(n, (args, steps))
                self.apply_nodes(item, self.tree(camera, science, bal, exp, mine, look_path, mine_steps), facts, folder,
                                 "fix%d" % n)
                results[n]["balance_stops"] = [round(b, 3) for b in bal]
                results[n]["exposure_stops"] = round(exp, 3)
                results[n]["second_pass"] = True
                moved[n] = (bal, exp)
        return moved

    def second_pass(self, clips, after, args, corrections):
        """What the check after the first pass corrects once more: {clip: (residual balance, residual exposure, what
        the check matched on)}, from after ({clip: its stats measured again through CST IN, BALANCE and EXPOSURE}).
        Arithmetic only, no Resolve, so an offline proof runs the grade's own. Each clip settles on its own group's
        hero (scene_groups). Nothing of a clip left as shot, and no exposure the first pass kept, is moved again."""
        target = self.corrections(clips, after, args, prefer={n: c[2].get("exposure") for n, c in corrections.items()})
        heroes = dict((n, g["match"]) for g in scene_groups([n for n, _ in clips], args) for n in g["clips"])
        out = {}
        for n, _ in clips:
            if n not in target or n not in corrections:
                continue
            if corrections[n][2].get("left_as_shot"):
                continue  # nothing of its own was moved, so there is nothing of its own left to correct
            residual_bal, residual_exp, _ = target[n]
            if target[n][2].get("left_as_shot"):
                continue
            hero = heroes.get(n)
            if not (hero and args["exposure"] in ("auto", "match")):
                residual_exp = 0.0  # "even" and "keep" set exposure once; only a match has a target to settle on
            if corrections[n][2].get("exposure_kept"):
                residual_exp = 0.0  # a kept exposure stays kept
            if hero and n == hero:
                residual_bal, residual_exp = ((0.0, 0.0, 0.0) if not args["neutral_hero"] else residual_bal), 0.0
            out[n] = (residual_bal, residual_exp, target[n][2])
        return out


def whole_bands(frames):
    """A clip's whole picture (measure.bands over its frames, combined), from its grids as still_stats keeps them."""
    return M.combine_bands([M.bands(M.unpacked(frame)) for frame in frames])


def read_with(frames, balance):
    """A clip's stats measured again on its own grids with `balance` ((r, g, b) stops) on 02 BALANCE: an offset in
    DaVinci Intermediate, C.DI_STOP a stop, each code value held to 0..1 as a still holds it. No export from Resolve."""
    dr, dg, db = (b * C.DI_STOP for b in balance)
    stats = []
    for frame in frames:
        st = M.measure([(min(max(r + dr, 0.0), 1.0), min(max(g + dg, 0.0), 1.0), min(max(b + db, 0.0), 1.0))
                        for r, g, b in M.unpacked(frame)])
        st.pop("skin_at", None)
        stats.append(st)
    return M.combine(stats)


def whole_witness(frames, hero_bands, s, hero, move, keys, to):
    """What the whole picture says of a clip matched to its hero, on the first pass (see WHOLE_ALIKE_STOPS).

    frames: the clip's grids; hero_bands: whole_bands of the hero's; s and hero: their stats; move: the colour move
    white and skin ask for (on keys), `to` the hero as the answer names it. None when the match stays white and
    skin's exactly as before: fewer than WHOLE_BANDS_NEEDED bands read in both, the whole picture not believed, or
    believed and within WHOLE_AGREE_STOPS of that move with the move inside BALANCE_TRUST_STOPS. Else {"move" (None
    when the clip is left as shot), "on", "left" (its left_as_shot, or None), "facts" (for the answer)}."""
    gap = lambda v: max(v) - min(v)
    mine = whole_bands(frames)
    apart = [[a - b for a, b in zip(M.cast_stops(m), M.cast_stops(h))] for m, h in zip(mine, hero_bands) if m and h]
    if len(apart) < WHOLE_BANDS_NEEDED:
        return None
    asks = [M._median([d[c] for d in apart]) for c in range(3)]
    mean = sum(asks) / 3.0
    asks = [a - mean for a in asks]
    spread = max(gap([d[c] - asks[c] for c in range(3)]) for d in apart)
    same_light = all(abs(math.log2(max(s[k], 1e-6) / max(hero[k], 1e-6))) <= EXPOSURE_TRUST_STOPS
                     for k in ("white_y", "key"))
    if spread > WHOLE_ALIKE_STOPS or not same_light:
        return None
    facts = {"move_stops": [round(a, 3) for a in asks], "bands_apart_stops": round(spread, 3)}
    said = " and ".join(keys)
    if gap([m - a for m, a in zip(move, asks)]) <= WHOLE_AGREE_STOPS:
        if gap(move) <= BALANCE_TRUST_STOPS:
            return None
        return {"move": move, "on": "%s, and the whole picture says the same" % said, "left": None, "facts": facts}
    # The whole picture's move on first; white and skin read again with it on, and their move added once.
    again = read_with(frames, asks)
    if not again.get("ok"):
        return None
    mine, theirs = {"white": M.cast_stops(again["white"])}, {"white": M.cast_stops(hero["white"])}
    if "skin" in again and "skin" in hero:
        mine["skin"], theirs["skin"] = M.cast_stops(again["skin"]), M.cast_stops(hero["skin"])
    keys = [k for k in ("white", "skin") if k in mine]
    rest = [sum(mine[k][c] - theirs[k][c] for k in keys) / len(keys) for c in range(3)]
    total = [a + r for a, r in zip(asks, rest)]
    if gap(rest) > BALANCE_TRUST_STOPS:
        return {"move": None, "on": None, "facts": facts,
                "left": {"gap_stops": round(gap(rest), 2), "from": to,
                         "would_have_moved_stops": [round(t, 3) for t in total], "whole_picture_matched": True}}
    return {"move": total, "on": "the whole picture, then %s" % " and ".join(keys), "left": None, "facts": facts}


def _untrimmed(args):
    """args without the trims: what a clip is measured, and checked after the first pass, with."""
    return dict(args, exposure_trim=0.0, balance_trim=None)


def _trimmed(args):
    return bool(args.get("exposure_trim") or args.get("balance_trim"))


def _kept_and_named_say(clip, name, kept, hint):
    """The one sentence for a clip whose exposure the correction kept (kept: its exposure_kept) and that is also
    named dark or bright against middle gray (hint: its exposurehint.hint). Each figure says what it counts from, and
    both ways to move it are given; nothing was moved for its level (see Grader.exposure_hints)."""
    to_mid = "clips [%d], exposure \"keep\", exposure_trim %.1f takes %s to middle gray" % (
        clip, hint["grade_with"]["exposure_trim"], "it" if kept["why"] == "another light" else "its key")
    if kept["why"] == "another light":
        said = ("Clip %d (%s) kept its exposure: its level sits %.2f stops %s %s, so it is taken as shot in another "
                "light, and it is %s against middle gray; its color is still corrected." % (
                    clip, name, kept["gap_stops"], kept["side"], kept["from"], hint["about"]))
        if kept["from"].startswith("clip "):
            ways = "exposure \"match\" takes it to %s level (at most %g stops), or %s" % (
                kept["from"], MAX_EXPOSURE_STOPS, to_mid)
        else:
            ways = "a hero with `match` and exposure \"match\" take it to the hero's level, or %s" % to_mid
        said += " Nothing was moved for its level. Either way is your call: %s." % ways
    elif "key_stops" in kept:
        said = ("Clip %d (%s) kept its exposure because its readings disagree: with no usable white, its skin says "
                "%+.2f stops to reach %s level and its key %+.2f. By its key it is %s against middle gray. Nothing "
                "was moved for its level: set it by eye on 03 EXPOSURE, or %s." % (
                    clip, name, kept["skin_stops"], kept["from"], kept["key_stops"], hint["about"], to_mid))
    else:
        said = ("Clip %d (%s) kept its exposure: with no usable white, only its skin says %+.2f stops to reach %s "
                "level, and the frame is too dark for its key to confirm it. By its key it is %s against middle gray. "
                "Nothing was moved for its level. Either way is your call: if it shows a face, exposure \"match\" "
                "takes its skin reading (at most %g stops), or %s." % (
                    clip, name, kept["skin_stops"], kept["from"], hint["about"], MAX_EXPOSURE_STOPS, to_mid))
    if hint.get("trim_cut"):
        said += " That is the most a trim takes; set the rest by hand on its 03 EXPOSURE node."
    return said


def _exposure_kept_say(rows):
    """The sentences for the person about the clips whose exposure the correction kept (rows: their results). A clip
    also named against middle gray (its exposure_hint has kept) is said in its one sentence (_kept_and_named_say),
    after the others."""
    named = [r for r in rows if (r.get("exposure_hint") or {}).get("kept")]
    rows = [r for r in rows if r not in named]
    light = [r for r in rows if r["exposure_kept"]["why"] == "another light"]
    other = [r for r in rows if r["exposure_kept"]["why"] != "another light"]
    said = []
    if light:
        apart = ["%s level sits %.2f stops %s %s" % ("its" if len(light) == 1 else "clip %d's" % r["clip"],
                                                        r["exposure_kept"]["gap_stops"], r["exposure_kept"]["side"],
                                                        r["exposure_kept"]["from"]) for r in light]
        said.append("%s kept %s exposure: %s, so %s taken as shot in another light; %s colour is still corrected."
                    % (_clips_said([r["clip"] for r in light]).capitalize(), "its" if len(light) == 1 else "their",
                       "; ".join(apart), "it is" if len(light) == 1 else "each is",
                       "its" if len(light) == 1 else "their"))
        to_hero = [r for r in light if r["exposure_kept"]["from"].startswith("clip ")]
        if to_hero:
            said.append("Run again with exposure: \"match\" to make the move all the same (at most %g stops), or set "
                        "%s by eye on 03 EXPOSURE." % (MAX_EXPOSURE_STOPS, "it" if len(light) == 1 else "them"))
        else:
            said.append("To move %s all the same, match to a hero with `match` and exposure: \"match\", or set %s by "
                        "eye on 03 EXPOSURE." % (("it", "it") if len(light) == 1 else ("them", "them")))
    for r in other:
        k = r["exposure_kept"]
        if "key_stops" in k:
            said.append("Clip %d kept its exposure because its readings disagree: with no usable white, its skin says "
                        "%+.2f stops to reach %s level and its key %+.2f." % (r["clip"], k["skin_stops"], k["from"],
                                                                             k["key_stops"]))
        else:
            said.append("Clip %d kept its exposure: with no usable white, only its skin says %+.2f stops to reach %s "
                        "level, and the frame is too dark for its key to confirm it." % (r["clip"], k["skin_stops"],
                                                                                        k["from"]))
    if other:
        said.append("Skin found by colour alone can be foliage or a warm coat on a frame with no one in it.")
        disagree = [r["clip"] for r in other if "key_stops" in r["exposure_kept"]]
        alone = [r["clip"] for r in other if "key_stops" not in r["exposure_kept"]]
        if disagree:
            said.append("Set %s by eye on 03 EXPOSURE." % _clips_said(disagree))
        if alone:
            one = len(alone) == 1
            said.append("If %s %s a face, exposure: \"match\" takes %s skin reading all the same (at most %g stops); "
                        "or set %s by eye on 03 EXPOSURE." % (_clips_said(alone), "shows" if one else "show",
                                                              "its" if one else "their", MAX_EXPOSURE_STOPS,
                                                              "it" if one else "them"))
    said.extend(r["exposure_hint"]["say"] for r in named)
    return " ".join(said)


def _scene_summary(group, results, corrections):
    """A scene in the answer: its clips, its hero, and how many of its clips were matched (corrected: to the hero, or
    with none to neutral and the scene's median), kept their exposure (colour still corrected) and were left as
    shot; not_measured when some could not be."""
    rows = [results[n] for n in group["clips"]]
    others = [r for r in rows if r["clip"] != group["match"]]
    out = {"scene": group["scene"], "clips": list(group["clips"]), "hero": group["match"],
           "correct": bool(group["correct"]),
           "matched": sum(1 for r in others if r["clip"] in corrections and not r.get("left_as_shot")
                          and not r.get("exposure_kept")),
           "kept": sum(1 for r in others if r.get("exposure_kept")),
           "left_as_shot": sum(1 for r in rows if r.get("left_as_shot"))}
    unmeasured = sum(1 for r in rows if r["clip"] not in corrections) if group["correct"] else 0
    if unmeasured:
        out["not_measured"] = unmeasured
    if group["rest"]:
        out["in_no_scene"] = True  # the call's clips that no scene named: one more scene, with no hero
    return out


# ------------------------------------------------------------------ nodes, whichever way they were read

def _norm(path):
    return (path or "").replace("\\", "/")


def _lut(node):
    """A node's LUT or DCTL path: a read_graph dict, a drx.Carried or a drx.Node."""
    if node is None:
        return ""
    if isinstance(node, dict):
        return node.get("lut") or ""
    if isinstance(node, drx.Carried):
        return node.lut()
    return node.lut or ""


def _ofx(node):
    """{"plugin": id, parameter: value} of the Resolve FX on a node as written, or {}."""
    if isinstance(node, drx.Carried):
        if hasattr(node, "new_ofx"):
            ofx = node.new_ofx[0]
            return dict(ofx.params, plugin=ofx.plugin) if ofx is not None else {}
        return node.ofx()
    if isinstance(node, drx.Node) and node.ofx is not None:
        return dict(node.ofx.params, plugin=node.ofx.plugin)
    return {}


def _was(node):
    path = _lut(node)
    effect = FX.BY_PLUGIN.get(_ofx(node).get("plugin"))
    if effect is not None:
        return effect.name + (" and %s" % path if path else "")
    if _ofx(node):
        return "the Resolve FX %s" % _ofx(node).get("plugin")
    return ("DCTL: %s" % path if path.lower().endswith(".dctl") else "LUT: %s" % path) if path else "an empty node"


def conversions(nodes):
    """The nodes that convert into the working space (DaVinci Wide Gamut / Intermediate: "in"), out of it ("out") or
    between two other spaces ("other"): NOLGIA's CST IN and CST OUT DCTLs, and the Color Space Transform by its
    settings ("not read" when only scripting saw it)."""
    out = []
    for i, node in enumerate(nodes, start=1):
        label = node["label"] if isinstance(node, dict) else node.label
        path = _norm(_lut(node)).lower()
        params = _ofx(node)
        effect = FX.BY_PLUGIN.get(params.get("plugin"))
        if "nolgia grade/cst in/" in path:
            out.append({"node": i, "label": label, "by": "NOLGIA's DCTL", "converts": "in"})
        elif "nolgia grade/cst out/" in path:
            out.append({"node": i, "label": label, "by": "NOLGIA's DCTL", "converts": "out"})
        if effect is not None:
            out.append({"node": i, "label": label, "by": effect.name, "converts": effect.converts(params)})
        elif isinstance(node, dict) and node.get("fx") in FX.names():
            out.append({"node": i, "label": label, "by": node["fx"], "converts": "not read"})
    return out


def _double(listed):
    return any(sum(1 for c in listed if c["converts"] == way) > 1 for way in ("in", "out"))


def _look_on_display(path):
    """The look on a LOOK node, by its path, when it ends on a display picture: its name, or None."""
    path = _norm(path)
    if not path:
        return None
    if "/Looks" in path:
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        for look in L.LOOKS:
            if stem == L.file_stem(look).lower() or stem.startswith(L.file_stem(look).lower() + " "):
                return look.name if look.ends_on_display else None
    if "/LUTs at strength/" in path:
        return "a LUT of yours (if it ends on a display picture, such as a print or a camera LUT to Rec.709)"
    return None


def fit_result(out):
    """The answer, with each clip's finished picture cut to the rows outside the table if it would be too long.

    Kept on purpose, whatever the length: each clip's exposure_trim_stops, balance_trim_stops, steps_on, scene, hero
    and exposure_kept, and the answer's steps (with steps.per_clip), scenes and exposure_kept. They say what each shot
    got, a few numbers a clip, and a long timeline's answer is too long because of its finished pictures' numbers,
    which are what is cut."""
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
    # how the input is known: from the LUT, or the person's own choice in the Grade window (NOL-2862)
    out["input_found_by"] = entry.get("input_found_by")
    if entry.get("imported"):
        out["imported"] = entry["imported"]
    if entry.get("note"):
        out["note"] = entry["note"]
    return out


# ------------------------------------------------------------------ grain
#
# Grain is made inside DaVinci Resolve by Fusion's own Film Grain, in a Fusion composition the grade adds to each clip:
# Resolve's scripting cannot put a ResolveFX effect on a node, and a DCTL used as a node's LUT always reads frame 1
# (steps.GRAIN_REFUSED), so node 14 GRAIN stays empty. The Fusion page feeds the Color page, so the grain sits under
# the whole grade and its strength in the finished picture depends on the grade and the camera. Run without hands in
# a window-less Resolve Studio 21.1.1 on a copy of a Rec.709 timeline (AddFusionComp, FindTool, Lock, AddTool,
# SetAttrs, ConnectTo, Unlock, SetInput, GetInput, GetToolList): moving grain in Resolve's stills and its render.
# RenameFusionCompByName, GetFusionCompNameList, GetFusionCompByName and DeleteFusionCompByName are in Resolve's
# scripting API but were not in that run.

GRAIN_COMP = "NOLGIA grain"   # the composition's name, and ...
GRAIN_TOOL = "NolgiaGrain"    # ... its tool: NOLGIA's composition is found by both, never by either alone
GRAIN_TOOLS = (("MediaIn", "MediaIn1"), ("FilmGrain", GRAIN_TOOL), ("MediaOut", "MediaOut1"))  # (registry id, name)
GRAIN_LIGHT = 0.0100          # MasterStrength of the light grain, measured on a Rec.709 take under the film print grade
GRAIN_MIN, GRAIN_MAX = 0.002, 0.05
# Film Grain's other inputs as they were when the light grain was measured: each is set, and read back with
# MasterStrength. (`Strength` is not one of its inputs: Fusion takes a value for it and does nothing.)
GRAIN_INPUTS = (("MasterXSize", 1.0), ("MasterRoughness", 0.15), ("MasterOffset", 0.01), ("Monochrome", 1.0),
                ("LogProcessing", 1.0))
GRAIN_SHAPE = ("`grain` is \"light\" (the light grain, measured on Rec.709 clips), a number from %s to %s (Fusion's "
               "MasterStrength; \"light\" is %.4f) or false (NOLGIA's grain taken off)." % (GRAIN_MIN, GRAIN_MAX,
                                                                                            GRAIN_LIGHT))
GRAIN_UNDER = ("The grain sits under the whole grade, not on a node (the Fusion page feeds the Color page), so the "
               "grade shapes it; node 14 GRAIN stays empty for grain you add by hand.")
GRAIN_LOG = ("On a camera log clip CST IN comes after the grain and enlarges it by an amount nobody has measured: "
             "judge it at full size.")
GRAIN_WEB = ("A web copy at 720p and a low bitrate erases light grain, and what is left of it stands still: judge it "
             "at full size, or on a copy at 1080p and a high bitrate.")


class GrainError(Exception):
    """One clip's grain could not be made, changed or taken off. differs: {input: {asked, read}} when Fusion read
    back other values than it was given; left: what of NOLGIA's is on the clip after it."""

    def __init__(self, why, differs=None, left=None):
        Exception.__init__(self, why)
        self.differs = differs
        self.left = left


def _grain(value, action, camera):
    """`grain`, checked: None when it is not given (nothing about grain is done or said), {"mode": "off"} (NOLGIA's
    grain taken off), or {"mode": "light" or "number", "strength": Fusion's MasterStrength}."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        if value:
            raise CommandError(GRAIN_SHAPE)
        value = "off"
    elif isinstance(value, str):
        word = value.strip().lower()
        if word in ("light", "off", "none"):
            value = word
        else:
            try:
                value = float(word)
            except ValueError:
                raise CommandError(GRAIN_SHAPE)
    elif not isinstance(value, (int, float)):
        raise CommandError(GRAIN_SHAPE)
    if value in ("off", "none") or value == 0:
        return {"mode": "off"} if action == "apply" else None  # elsewhere a grain of false or 0 is nothing, as before
    if action != "apply":
        raise CommandError("`grain` goes with action \"apply\": it is made on each clip the grade grades.")
    if value == "light":
        if camera not in ("auto", "rec709"):
            # camera.label names every camera: the Color Space Transform's and the ones that come in through
            # their maker's LUT (dlogm, omlog400), which colour.CAMERAS does not hold.
            raise CommandError(_light_refused("`camera` is %s" % K.label(camera)))
        return {"mode": "light", "strength": GRAIN_LIGHT}
    if not GRAIN_MIN <= value <= GRAIN_MAX:
        raise CommandError("`grain` must be from %s to %s (Fusion's MasterStrength; \"light\" is %.4f)."
                           % (GRAIN_MIN, GRAIN_MAX, GRAIN_LIGHT))
    return {"mode": "number", "strength": float(value)}


def _light_refused(what):
    return ("`grain: \"light\"` is measured on Rec.709 clips only, and %s: there the grain goes in before CST IN, "
            "which enlarges it by an amount nobody has measured, so give `grain` a number instead (Fusion's "
            "MasterStrength, %s to %s; start below light's %.4f, at 0.005 for example) and judge it at full size."
            % (what, GRAIN_MIN, GRAIN_MAX, GRAIN_LIGHT))


def _light_refused_clips(not_709):
    """The refusal of "light" for the clips found not to be Rec.709: [(clip, item, camera or None)]."""
    said = ["clip %d (%s) %s" % (n, call(item, "GetName"), "is " + K.label(camera) if camera
                                 else "has a camera NOLGIA cannot tell") for n, item, camera in not_709[:6]]
    if len(not_709) > 6:
        said.append("%d more clips are not Rec.709" % (len(not_709) - 6))
    return _light_refused(", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else said[0])


def _clips_named(numbers):
    return S._clip_list(sorted(numbers))


def _grain_lines(grain, fusion):
    """What the person reads about the grain before the click. fusion: Grader.grain_survey, or None."""
    if grain["mode"] == "off":
        lines = ["Grain: off. NOLGIA's own grain composition (\"%s\") is taken off each clip that has one; any other "
                 "Fusion composition is left exactly as it is." % GRAIN_COMP]
        if fusion is not None:
            ours = fusion.get("ours") or []
            if ours:
                lines.append("%s %s it." % (_clips_named(ours).capitalize(), "has" if len(ours) == 1 else "have"))
            elif not fusion.get("unread"):
                lines.append("None of these clips has it, so nothing changes.")
        return lines
    light = grain["mode"] == "light"
    lines = ["Grain: Fusion's own Film Grain at MasterStrength %.4f (%s), in a Fusion composition named \"%s\" added "
             "to each clip; a clip that already has NOLGIA's gets the new strength, never a second one."
             % (grain["strength"], "light: the grain measured on a Rec.709 clip under a film print grade" if light
                else "the strength asked for", GRAIN_COMP),
             GRAIN_UNDER + " It is on the clip, outside its color versions, so its other versions show it too."]
    if not light:
        lines.append(GRAIN_LOG)
    if fusion is None:
        lines.append("A clip that already has a Fusion composition of its own is left exactly as it is, with no "
                     "grain, and the answer names it.")
        return lines
    theirs = fusion.get("theirs") or {}
    if len(theirs) > 10:
        lines.append("%s already have Fusion compositions of their own: they are left exactly as they are, with no "
                     "grain." % _clips_named(theirs).capitalize())
    else:
        for n in sorted(theirs):
            names = ", ".join("\"%s\"" % name for name in theirs[n])
            if n in (fusion.get("ours") or []):
                lines.append("Clip %d has a Fusion composition of its own (%s) beside NOLGIA's: both are left exactly "
                             "as they are." % (n, names))
            else:
                lines.append("Clip %d already has a Fusion composition of its own (%s): it is left exactly as it is, "
                             "with no grain." % (n, names))
    if fusion.get("unread"):
        lines.append("The Fusion compositions of %s could not be read before the click: a composition of the clip's "
                     "own found there is left exactly as it is, and the answer says so."
                     % _clips_named(fusion["unread"]))
    return lines


def _recipe_grain(grain):
    """The answer's recipe.grain: the recipe fills no grain; `grain` gives it."""
    if grain and grain.get("mode") in ("light", "number"):
        return "not filled by the recipe; given with the grade: MasterStrength %.4f" % grain["strength"]
    return ("not filled by the recipe: `grain: \"light\"` adds it, Fusion's own Film Grain at MasterStrength %.4f "
            "(measured on a Rec.709 clip under this grade), under the grade" % GRAIN_LIGHT)


def _comp_names(item):
    """The names of a clip's Fusion compositions, in Resolve's order. Raises GrainError when Resolve does not say."""
    count = call(item, "GetFusionCompCount", default=None)
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        raise GrainError("DaVinci Resolve did not say how many Fusion compositions the clip has")
    if int(count) == 0:
        return []
    names = call(item, "GetFusionCompNameList", default=None)
    if isinstance(names, dict):  # a Lua table, should Resolve hand one over
        names = [names[k] for k in sorted(names)]
    if not isinstance(names, (list, tuple)) or len(names) != int(count):
        raise GrainError("DaVinci Resolve did not name the clip's %d Fusion composition%s"
                         % (int(count), "" if int(count) == 1 else "s"))
    return [str(name) for name in names]


def _attrs(obj):
    attrs = call(obj, "GetAttrs", default={})
    return attrs if isinstance(attrs, dict) else {}


def _tool_set(comp):
    """{(registry id, name)} of the tools in a composition; None when Fusion does not list them."""
    tools = call(comp, "GetToolList", False, default=None)
    if not isinstance(tools, dict):
        return None
    return set((str(_attrs(t).get("TOOLS_RegID")), str(getattr(t, "Name", None))) for t in tools.values())


def _fusion_comps(item):
    """[(name, composition, ours)] for each Fusion composition on a clip. Ours: named GRAIN_COMP and holding exactly
    MediaIn1, NolgiaGrain (Film Grain) and MediaOut1; one a person has renamed or added a tool to is theirs."""
    out = []
    for name in _comp_names(item):
        comp = call(item, "GetFusionCompByName", name) if name == GRAIN_COMP else None
        out.append((name, comp, comp is not None and _tool_set(comp) == set(GRAIN_TOOLS)))
    return out


def _grain_readback(comp):
    """{strength, passed_through, inputs}: NOLGIA's Film Grain as Fusion reads it back."""
    tool = call(comp, "FindTool", GRAIN_TOOL)
    if tool is None:
        raise GrainError("Fusion did not find the tool %s in NOLGIA's composition" % GRAIN_TOOL)
    inputs = dict((key, call(tool, "GetInput", key)) for key in ["MasterStrength"] + [k for k, _ in GRAIN_INPUTS])
    return {"strength": inputs["MasterStrength"], "passed_through": _attrs(tool).get("TOOLB_PassThrough"),
            "inputs": inputs}


def _same(read, asked):
    return isinstance(read, (int, float)) and not isinstance(read, bool) and abs(read - asked) <= 1e-6


def _grain_set(comp, strength):
    """Sets NOLGIA's Film Grain to the strength and the measured inputs, on (not passed through), and reads every one
    back. Raises GrainError, with what differs, when Fusion reads back anything else."""
    tool = call(comp, "FindTool", GRAIN_TOOL)
    if tool is None:
        raise GrainError("Fusion did not find the tool %s in NOLGIA's composition" % GRAIN_TOOL)
    want = (("MasterStrength", strength),) + GRAIN_INPUTS
    try:
        tool.SetAttrs({"TOOLB_PassThrough": False})
        for key, value in want:
            tool.SetInput(key, value)
    except Exception as err:
        raise GrainError("Fusion refused a setting of its Film Grain: %s" % err)
    back = _grain_readback(comp)
    differs = dict((key, {"asked": value, "read": back["inputs"].get(key)}) for key, value in want
                   if not _same(back["inputs"].get(key), value))
    if back["passed_through"] is not False:
        differs["TOOLB_PassThrough"] = {"asked": False, "read": back["passed_through"]}
    if differs:
        raise GrainError("Fusion read back other settings than it was given (%s)" % ", ".join(sorted(differs)), differs)
    return back


def _grain_build(comp):
    """Film Grain, named NolgiaGrain, wired between a new composition's MediaIn1 and MediaOut1."""
    media_in, media_out = call(comp, "FindTool", "MediaIn1"), call(comp, "FindTool", "MediaOut1")
    if media_in is None or media_out is None:
        raise GrainError("the new Fusion composition has no MediaIn1 and MediaOut1 to put the grain between")
    comp.Lock()  # no dialog while tools are added
    try:
        tool = comp.AddTool("FilmGrain", -32768, -32768)
        if not tool:
            raise GrainError("Fusion did not add its Film Grain tool")
        tool.SetAttrs({"TOOLS_Name": GRAIN_TOOL})
        wired = bool(tool.Input.ConnectTo(media_in.Output)) and bool(media_out.Input.ConnectTo(tool.Output))
    finally:
        comp.Unlock()
    if not wired:
        raise GrainError("Fusion did not wire MediaIn1 to the grain and the grain to MediaOut1")
    if _tool_set(comp) != set(GRAIN_TOOLS):
        raise GrainError("the new composition does not hold MediaIn1, %s and MediaOut1 alone" % GRAIN_TOOL)


def _grain_add(item, strength):
    """NOLGIA's composition on a clip that has none, set and read back. On any failure the composition it added is
    taken off again (GrainError.left says whether that worked)."""
    comp = call(item, "AddFusionComp")
    if comp is None:
        raise GrainError("DaVinci Resolve did not add a Fusion composition to the clip", left="nothing")
    added = None
    try:
        new = _comp_names(item)
        if len(new) != 1:
            raise GrainError("DaVinci Resolve added a Fusion composition but did not name it alone")
        added = new[0]
        if added != GRAIN_COMP:
            if not call(item, "RenameFusionCompByName", added, GRAIN_COMP, default=False) \
                    or _comp_names(item) != [GRAIN_COMP]:
                raise GrainError("DaVinci Resolve did not rename its new Fusion composition \"%s\" to \"%s\""
                                 % (added, GRAIN_COMP))
            added = GRAIN_COMP
        _grain_build(comp)
        return _grain_set(comp, strength)
    except Exception as err:
        if not isinstance(err, GrainError):
            err = GrainError("Fusion raised an error: %s" % err)
        if added is None:
            err.left = "a Fusion composition the plugin added and could not name: delete it on the clip's Fusion page"
        elif call(item, "DeleteFusionCompByName", added, default=False) and _gone(item, added):
            err.left = "nothing"
        else:
            err.left = ("the Fusion composition \"%s\" the plugin added could not be taken off again: delete it on "
                        "the clip's Fusion page" % added)
        raise err


def _gone(item, name):
    """Whether a composition is no longer on the clip, as Resolve lists them (not known is not gone)."""
    try:
        return name not in _comp_names(item)
    except GrainError:
        return False


def _grain_off(item, comps):
    """Takes NOLGIA's composition off a clip, any other left as it is: (taken off, passed through). When Resolve
    does not delete it, its grain is passed through (off) instead, which shows the picture as it is without it."""
    taken, passed = [], []
    for name, comp, ours in comps:
        if not ours:
            continue
        if call(item, "DeleteFusionCompByName", name, default=False) and _gone(item, name):
            taken.append(name)
            continue
        tool = call(comp, "FindTool", GRAIN_TOOL)
        try:
            tool.SetAttrs({"TOOLB_PassThrough": True})
        except Exception:
            pass
        if _attrs(tool).get("TOOLB_PassThrough") is not True:
            raise GrainError("DaVinci Resolve neither deleted NOLGIA's grain composition nor passed its grain through",
                             left="NOLGIA's grain composition, with its grain on")
        passed.append(name)
    return taken, passed


def _grain_clip(item, grain):
    """What `grain` does on one clip, as its answer says it."""
    comps = _fusion_comps(item)
    theirs = [name for name, _, ours in comps if not ours]
    ours = [(name, comp) for name, comp, mine in comps if mine]
    if grain["mode"] == "off":
        out = {"done": "nothing to take off"}
        if ours:
            taken, passed = _grain_off(item, comps)
            out = {"done": "passed through" if passed else "taken off", "compositions": taken + passed}
        if theirs:
            out["theirs"] = theirs  # left exactly as they are
        return out
    if theirs:
        out = {"done": "left as it is", "why": "the clip has a Fusion composition of its own", "theirs": theirs}
        if ours:
            out["why"] = "the clip has a Fusion composition of its own beside NOLGIA's: both are left as they are"
        return out
    if ours:
        name, comp = ours[0]
        try:
            back = _grain_set(comp, grain["strength"])
        except GrainError as err:
            try:
                taken, passed = _grain_off(item, comps)
                err.left = "nothing" if taken else "NOLGIA's grain composition, with its grain passed through (off)"
            except GrainError as again:
                err.left = again.left
            raise err
        return dict(done="updated", composition=name, **back)
    return dict(done="added", composition=GRAIN_COMP, **_grain_add(item, grain["strength"]))


def grain_read(item):
    """inspect's grain on one clip: its Fusion compositions, and NOLGIA's grain read back when it is there."""
    try:
        comps = _fusion_comps(item)
        out = {"read": True, "compositions": [name for name, _, _ in comps],
               "ours": any(ours for _, _, ours in comps)}
        for name, comp, ours in comps:
            if ours:
                out.update(_grain_readback(comp))
                break
    except Exception as err:
        return {"read": False, "why": str(err)}
    theirs = [name for name, _, ours in comps if not ours]
    if theirs:
        out["theirs"] = theirs
    return out


def grain_step(clips, grain):
    """`grain` on every clip the grade graded: {"clips": {clip: what was done}, "summary": the answer's grain}. A
    failure on one clip is that clip's, never the grade's."""
    per = {}
    for n, item in clips:
        try:
            per[n] = _grain_clip(item, grain)
        except Exception as err:
            failed = {"done": "failed", "why": str(err) if isinstance(err, GrainError) else
                      "Fusion raised an error: %s" % err}
            if getattr(err, "differs", None):
                failed["differs"] = err.differs
            failed["left"] = getattr(err, "left", None) or "nothing changed by NOLGIA"
            per[n] = failed
    return {"clips": per, "summary": _grain_summary(per, [n for n, _ in clips], grain)}


def _grain_summary(per, order, grain):
    """The answer's grain: what was asked, the clips by what was done, and sentences for the person."""
    by = lambda *done: [n for n in order if per[n]["done"] in done]
    out = {"asked": grain["mode"], "strength": grain.get("strength"),
           "how": "Fusion's own Film Grain in a Fusion composition named \"%s\" on each clip, under the whole "
                  "grade (the Fusion page feeds the Color page)" % GRAIN_COMP, "grain_node": T.GRAIN_REFUSED}
    say = []
    if grain["mode"] == "off":
        out.update(taken_off=by("taken off"), passed_through=by("passed through"), failed=by("failed"))
        if out["taken_off"]:
            say.append("NOLGIA's grain was taken off %s." % _clips_named(out["taken_off"]))
        if out["passed_through"]:
            say.append("DaVinci Resolve kept NOLGIA's grain composition on %s, so its grain is passed through (off)."
                       % _clips_named(out["passed_through"]))
        if not (out["taken_off"] or out["passed_through"] or out["failed"]):
            say.append("No clip had NOLGIA's grain, so nothing changed.")
    else:
        out.update(added=by("added"), updated=by("updated"), left=by("left as it is"), failed=by("failed"))
        on = sorted(out["added"] + out["updated"])
        if on:
            say.append("Fusion's own Film Grain at MasterStrength %.4f is on %s, under the grade." % (
                grain["strength"], _clips_named(on)))
        if out["left"]:
            say.append("%s %s a Fusion composition of %s own, so %s left exactly as %s: no grain was added "
                       "there." % ((_clips_named(out["left"]).capitalize(),) + (
                           ("has", "its", "it was", "it is") if len(out["left"]) == 1 else
                           ("have", "their", "they were", "they are"))))
        if grain["mode"] == "number":
            say.append(GRAIN_LOG)
        if on:
            say.append(GRAIN_WEB)
    if out["failed"]:
        say.append(" ".join("Clip %d: the grain was not %s (%s); on the clip now: %s." % (
            n, "taken off" if grain["mode"] == "off" else "made", per[n]["why"], per[n]["left"])
            for n in out["failed"]))
    out["say"] = " ".join(say)
    return out
