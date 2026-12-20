# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A clip that is dark or bright on its own, named with its stops (NOL-2894). Nothing is moved for it.

The correction evens clips against each other (at most a stop) or matches them to a hero clip. It has no level of
its own to aim at, so a lone clip three stops under gets no move. This names such a clip instead: in the grade's
answer, in the NOLGIA Grade window's status line and in inspect. The raise stays the person's word, through
`exposure_trim` on the clip's 03 EXPOSURE node.

The measure is the key the correction already reads (measure.py): the geometric mean of the mid tones' scene light
(20th to 95th percentile), after CST IN, with BALANCE and EXPOSURE empty. A clip's level is that key moved by the
stops 03 EXPOSURE carries (the correction's and the trim), read against middle gray: 0.336 in DaVinci Intermediate (engine.PIVOT_DI, the color standard's figure), 0.18
in scene light. 03 EXPOSURE is an Offset in DaVinci Intermediate, whose log part is log2 of scene light plus
0.0075: a stop of Offset doubles scene light plus 0.0075, not scene light, which matters in the shadows (a trim of 2
on a key two stops under middle gray lands about 0.2 stop over). So the level and the trim that brings a clip to
middle gray go through DaVinci Intermediate (moved). At HINT_STOPS or more either way, the clip is named. The stops are said as "about": a key is one
figure for a whole frame, and a night scene or a bright beach sits off middle gray on purpose.

The rule is the one agreed for every NOLGIA editor on NOL-2160 (2026-12-04): a hint at 1.5 stops or more, said as
"about", nothing moved on its own, a raise of at most 3 stops (the trim's range) only when the person asks.

Each grade keeps its clips' levels on this computer (LEVELS_FILE in NOLGIA's settings folder), by clip and color
version, so inspect can say them without measuring: scripting cannot read whether a node is on, so a measurement
that switches nodes off and on again could leave on a node the person had switched off.
"""

import json
import math
import os
import time

from . import colour as C

MIDDLE_GRAY = 0.18       # scene light; 0.336 in DaVinci Intermediate
HINT_STOPS = 1.5         # a clip this far from middle gray, or farther, is named
TRIM_STOPS = 3.0         # exposure_trim's range, either way (engine.validate_args)
SAY_CLIPS = 10           # lines on the answer's say; every clip keeps its own
LEVELS_FILE = "exposure-levels.json"
KEEP_LEVELS = 2000       # entries kept in LEVELS_FILE, newest first


def as_shot(key):
    """Stops from middle gray of a clip whose key, as shot, is key (scene light)."""
    return math.log2(max(key, 1e-6) / MIDDLE_GRAY)


def about(stops):
    """"about 2 stops dark", "about 1.6 stops bright": one decimal at most."""
    n = round(abs(stops), 1)
    figure = "%d" % n if n == int(n) else "%.1f" % n
    return "about %s stop%s %s" % (figure, "" if n == 1 else "s", "dark" if stops < 0 else "bright")


def moved(key, stops):
    """The key after stops of Offset on 03 EXPOSURE, through DaVinci Intermediate (scene light)."""
    return C.di_decode(C.di_encode(max(key, 1e-6)) + stops * C.DI_STOP)


def trim_for(key):
    """The exposure_trim that takes the clip, graded on its own with exposure "keep", to middle gray, in the trim's
    range: (trim, True when the trim's range cut it)."""
    want = round((C.di_encode(MIDDLE_GRAY) - C.di_encode(max(key, 1e-6))) / C.DI_STOP, 1)
    trim = max(-TRIM_STOPS, min(TRIM_STOPS, want))
    return trim, trim != want


def hint(clip, name, key, exposure_stops=0.0, trim=0.0):
    """The hint for one clip, or None when it sits within HINT_STOPS of middle gray. key: as measured as shot;
    exposure_stops and trim: what its 03 EXPOSURE carries in this grade."""
    stops = as_shot(moved(key, (exposure_stops or 0.0) + (trim or 0.0)))
    if abs(stops) < HINT_STOPS - 1e-9:
        return None
    to, cut = trim_for(key)
    call = {"clips": [clip], "exposure": "keep", "exposure_trim": to}
    say = "Clip %d (%s) is %s against middle gray. To bring it to middle gray: clips [%d], exposure \"keep\", " \
          "exposure_trim %.1f." % (clip, name, about(stops), clip, to)
    out = {"stops": round(stops, 2), "about": about(stops), "key": round(key, 4), "grade_with": call, "say": say}
    if cut:
        out["say"] += " That is the most a trim takes; set the rest by hand on its 03 EXPOSURE node."
        out["trim_cut"] = True
    return out


def summary(hints, hero=None, reference=False):
    """The answer's exposure_hint from {clip: hint}, or None when no clip has one."""
    named = sorted(n for n, h in hints.items() if h)
    if not named:
        return None
    lines = [hints[n]["say"] for n in named[:SAY_CLIPS]]
    if len(named) > SAY_CLIPS:
        lines.append("And %d more clips: each clip's exposure_hint says it." % (len(named) - SAY_CLIPS))
    note = ("Nothing was moved for %s. The level is the clip's key (its mid tones in scene light, after CST IN, "
            "BALANCE and EXPOSURE) against middle gray, named at %.1f stops or more off; a night scene or a bright "
            "beach can sit there on purpose, so it is the person's call. exposure_trim (03 EXPOSURE, -3 to 3 "
            "stops) goes on every clip of a grade call, so each call above grades one clip on its own; with "
            "exposure \"keep\" the trim counts from the clip as shot." % (
                "it" if len(named) == 1 else "them", HINT_STOPS))
    if hero:  # the hero's clip number, or words for it ("its scene's hero's", with scenes)
        note += " Graded on its own, a clip's color is balanced to its own white, not to %s." % (
            hero if isinstance(hero, str) else "clip %d's" % hero)
    if reference:
        note += (" The level is read before the match to your pictures (04 REF TONE), which moves it toward "
                 "theirs.")
    lines.append(note)
    return {"clips": named, "middle_gray": MIDDLE_GRAY, "hint_stops": HINT_STOPS, "say": "\n".join(lines)}


# ------------------------------------------------------------------ the levels kept for inspect

def levels_path():
    from .. import paths
    return os.path.join(paths.config_dir(), LEVELS_FILE)


def _entry_key(item_id, version):
    return "%s|%s" % (item_id, version)


def _read():
    try:
        with open(levels_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    clips = data.get("clips") if isinstance(data, dict) else None
    return clips if isinstance(clips, dict) else {}


def keep(levels):
    """Keep each graded clip's level: levels is [(timeline item id, version name, {key, exposure_stops, trim,
    name, hero})]. Never raises: a level that cannot be kept only means inspect cannot say it."""
    try:
        clips = _read()
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for item_id, version, level in levels:
            if item_id and version:
                clips[_entry_key(item_id, version)] = dict(level, at=now)
        if len(clips) > KEEP_LEVELS:
            newest = sorted(clips, key=lambda k: str(clips[k].get("at", "")), reverse=True)[:KEEP_LEVELS]
            clips = dict((k, clips[k]) for k in newest)
        path = levels_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump({"clips": clips}, handle, indent=1, sort_keys=True)
        os.replace(temp, path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def kept(item_id, version):
    """The level a grade kept for this clip's color version, or None."""
    if not item_id or not version:
        return None
    level = _read().get(_entry_key(item_id, version))
    return level if isinstance(level, dict) and isinstance(level.get("key"), (int, float)) else None


def from_kept(clip, name, level):
    """inspect's hint for a clip from the level its grade kept, or None under HINT_STOPS."""
    out = hint(clip, name, level["key"], level.get("exposure_stops", 0.0), level.get("trim", 0.0))
    if out:
        out["from"] = ("NOLGIA's grade that made this color version, %s; a change made by hand since is not read"
                       % level.get("at", "time not kept"))
    return out
