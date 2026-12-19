# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Made footage for the log or not rule (camera.log_verdict), and its table.

Six made scenes (an interior with a window, a day exterior with sky and a glint, a night street, fog, snow, a
portrait), each at five exposures (-2 to +2 stops), recorded:
  - in every log NOLGIA maps (colour.CAMERAS), from scene light through the camera's gamut and curve, read both ways
    DaVinci Resolve may hold a log file: the curve's code values as they are ("code"), and scaled from video range
    as Resolve reads a video range file ("video": (1023 v - 64) / 876);
  - not log, three ways: BT.709's own curve, clipped ("bt709"); BT.709 with an S-curve ("vivid"); and a filmic
    rendering with a toe and a highlight roll off (NOLGIA's display rendering, "filmic").
Every picture has a little noise, as a camera's has. The logs only the maker's LUT converts (camera.MAKER_LUTS) are
not in it: NOLGIA has no formula for their curves.

Run it for the table: python3 tests/camera_footage.py
"""

import collections
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nolgia_resolve.grading import camera as K  # noqa: E402
from nolgia_resolve.grading import colour as C  # noqa: E402

SCENES = ("interior", "day", "night", "fog", "snow", "portrait")
NOT_LOG = ("bt709", "vivid", "filmic")
STOPS = (-2, -1, 0, 1, 2)


def scene(kind, w=96, h=54):
    """Scene light (linear Rec.709) of a made scene, row by row."""
    px = []
    for y in range(h):
        for x in range(w):
            u, v = x / (w - 1.0), y / (h - 1.0)
            if kind == "interior":
                if u < 0.3:
                    c = [0.004 + 0.006 * v] * 3                                    # a dark wall
                elif u < 0.45 and v < 0.5:
                    c = [0.45, 0.28, 0.2]                                          # skin
                elif u < 0.45:
                    c = [0.8, 0.8, 0.78]                                           # a white shirt
                elif u < 0.6:
                    c = [0.18, 0.18, 0.18]                                         # grey
                elif u < 0.7:
                    c = [[0.25, 0.03, 0.03], [0.03, 0.2, 0.04], [0.02, 0.04, 0.25]][int(v * 3) % 3]
                elif u < 0.85:
                    c = [0.05 + 0.3 * v] * 3
                else:
                    c = [4.0, 3.8, 3.5] if v < 0.4 else [0.02, 0.015, 0.012]       # a window, its shadow
            elif kind == "day":
                if v < 0.4:
                    c = [0.6 + 0.6 * u, 0.9 + 0.6 * u, 1.6]                        # sky
                elif v < 0.7:
                    c = [0.03, 0.09, 0.02] if u < 0.6 else [0.9, 0.88, 0.85]       # foliage, a white wall
                else:
                    c = [0.01, 0.01, 0.012] if u < 0.3 else [0.12, 0.1, 0.08]      # shadow, ground
                if 0.48 < u < 0.52 and 0.45 < v < 0.5:
                    c = [30.0, 28.0, 25.0]                                         # a glint
            elif kind == "night":
                c = [0.002 + 0.002 * u] * 3
                if 0.2 < u < 0.25 and v < 0.3:
                    c = [2.0, 1.4, 0.6]                                            # a street lamp
                if 0.6 < u < 0.7 and 0.5 < v < 0.6:
                    c = [0.05, 0.02, 0.01]
            elif kind == "fog":
                c = [0.25 + 0.2 * v + 0.02 * u, 0.26 + 0.2 * v + 0.02 * u, 0.27 + 0.2 * v]
                if 0.4 < u < 0.5:
                    c = [0.15, 0.15, 0.14]
            elif kind == "snow":
                c = [0.7 + 0.4 * u, 0.72 + 0.4 * u, 0.78 + 0.4 * u]
                if v > 0.8:
                    c = [0.3, 0.32, 0.36]
            else:  # portrait
                if 0.3 < u < 0.7 and 0.2 < v < 0.8:
                    c = [0.4, 0.25, 0.17]
                else:
                    c = [0.06 + 0.1 * u, 0.07, 0.09 + 0.05 * v]
            px.append(c)
    return px


def _bt709(light):
    light = min(1.0, max(0.0, light))
    return 4.5 * light if light < 0.018 else 1.099 * light ** 0.45 - 0.099


def record(px, how, stops, form="code", seed=2):
    """The code values 0..1 a camera records of scene light px: how is a log (colour.CAMERAS) or one of NOT_LOG."""
    rnd = random.Random(seed)
    k = 2.0 ** stops
    clip = lambda v: min(1.0, max(0.0, v))
    out = []
    if how in C.CAMERAS:
        _, curve, gamut = C.CAMERAS[how]
        m = C.gamut_matrix("rec709", gamut)
        enc = C.CURVES[curve][1]
        for p in px:
            code = [clip(enc(v)) for v in C.mat_vec(m, [v * k for v in p])]
            if form == "video":
                code = [clip((1023 * v - 64) / 876.0) for v in code]
            out.append([clip(v + rnd.gauss(0, 0.004)) for v in code])
        return out
    m = C.gamut_matrix("rec709", "dwg")
    for p in px:
        if how == "bt709":
            code = [_bt709(v * k) for v in p]
        elif how == "vivid":
            code = [clip(0.5 + (_bt709(v * k) - 0.5) * 1.25) for v in p]
        else:  # filmic
            code = C.dwg_to_display([C.di_encode(max(v, 0.0)) for v in C.mat_vec(m, [v * k for v in p])])
        out.append([clip(v + rnd.gauss(0, 0.004)) for v in code])
    return out


def cases(stops=STOPS, w=96, h=54):
    """(how, form, scene, stops, picture_stats) for every made picture."""
    for kind in SCENES:
        px = scene(kind, w, h)
        for how in list(C.CAMERAS) + list(NOT_LOG):
            for form in (("code", "video") if how in C.CAMERAS else ("",)):
                for s in stops:
                    yield how, form, kind, s, K.picture_stats(record(px, how, s, form or "code"))


def table(stops=STOPS, w=96, h=54):
    """{(truth, verdict): count} and the wrong ones: [(how, form, scene, stops, stats)]."""
    counts = collections.Counter()
    wrong = []
    for how, form, kind, s, st in cases(stops, w, h):
        truth = "not log" if how in NOT_LOG else "log"
        verdict = K.log_verdict(st)[0]
        counts[(truth, verdict)] += 1
        if verdict not in ("unclear", truth):
            wrong.append((how, form, kind, s, st))
    return counts, wrong


if __name__ == "__main__":
    counts, wrong = table()
    by_scene = collections.Counter()
    for how, form, kind, s, st in cases():
        by_scene[(kind, "not log" if how in NOT_LOG else "log", K.log_verdict(st)[0])] += 1
    print("recorded   verdict     pictures")
    for (truth, verdict), n in sorted(counts.items()):
        print("%-10s %-11s %d" % (truth, verdict, n))
    print("\nscene      recorded   log  not log  unclear")
    for kind in SCENES:
        for truth in ("log", "not log"):
            print("%-10s %-10s %4d %8d %8d" % (kind, truth, by_scene[(kind, truth, "log")],
                                               by_scene[(kind, truth, "not log")], by_scene[(kind, truth, "unclear")]))
    print("\nwrong: %d" % len(wrong))
    for w in wrong:
        print(w)
