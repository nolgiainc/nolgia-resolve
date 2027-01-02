# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A finished video cut at every change of shot, with DaVinci Resolve's own
scene cut detection (the `scene_cuts` command, NOL-3311).

It always runs on a copy of the timeline. `find` reads the cuts and deletes
the copy; `cut` keeps it.
"""

from .core.commands import CommandError
from .syncing import Look, call, real_fps

NEEDS = "21.1.1"
WAIT = 0.4
RESERVE = 12.0
MOST = 5000


def pieces(look):
    """{track: [(start, end)]} of the video clips."""
    out = {}
    for c in look.clips:
        if c["track"][0] == "V":
            out.setdefault(c["track"], []).append((c["start"], c["end"]))
    return dict((track, sorted(own)) for track, own in out.items())


def covered(own):
    """The same spans with pieces that touch joined."""
    out = []
    for a, b in own:
        if out and out[-1][1] == a:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def run(ops, args, command):
    """The steps of one `scene_cuts` command."""
    project = ops.project()
    ops.require_page("look for cuts")
    pool = call(project, "GetMediaPool")
    tl = ops.timeline(project, args.get("timeline"))
    if not callable(getattr(tl, "DetectSceneCuts", None)) or not callable(getattr(project, "GetDetectSceneCutsStatus", None)):
        raise CommandError("Finding scene cuts needs DaVinci Resolve Studio %s or later; this is %s."
                           % (NEEDS, ops.app_version() or "an older version"))
    if call(project, "IsRenderingInProgress", default=False):
        raise CommandError("DaVinci Resolve is rendering. Try again when that is done.")
    facts = ops.timeline_facts(tl)
    fps, start = real_fps(facts["fps"]), facts["start"]
    name = str(call(tl, "GetName", default="") or "timeline")
    had = pieces(Look(tl, start))
    if not had:
        raise CommandError("There is no video on %s." % name)
    before = ops.remember(project, pool)
    copy = call(tl, "DuplicateTimeline", ops.free_timeline_name(project, name + " scene cuts"))
    if copy is None:
        raise CommandError("DaVinci Resolve did not copy the timeline %s. Nothing was changed." % name)
    keep = False
    try:
        ops.switch_to(project, copy)
        if not call(copy, "DetectSceneCuts", default=False):
            raise CommandError("DaVinci Resolve did not start looking for scene cuts. Nothing was changed.")
        while True:
            yield WAIT
            status = call(project, "GetDetectSceneCutsStatus", default={}) or {}
            if status.get("JobStatus") in ("Complete", "Inactive"):
                break
            if status.get("JobStatus") in ("Cancelled", "Failed"):
                raise CommandError("Looking for scene cuts was stopped in DaVinci Resolve. Nothing was changed.")
            if command.remaining() < RESERVE:
                raise CommandError("Looking for the cuts takes longer than this command may take: DaVinci Resolve is at "
                                   "%s%%. Ask again with more time (timeout_seconds), or on a shorter timeline."
                                   % status.get("CompletionPercentage", 0))
        have = pieces(Look(copy, start))
        if dict((t, covered(own)) for t, own in have.items()) != dict((t, covered(own)) for t, own in had.items()):
            raise CommandError("After the cut, the pictures do not fill the same frames as before. NOLGIA removed its "
                               "copy, and %s is as it was." % name)
        found = []
        for track in sorted(have, key=lambda t: int(t[1:])):
            known = set(a for a, _ in had[track])
            found += [(a, track) for a, _ in have[track] if a not in known]
        found.sort()
        keep = args["action"] == "cut" and bool(found)
        out = {"changed": keep, "timeline": name, "cuts": len(found), "shots": sum(len(own) for own in have.values()),
               "at": [{"frame": a, "seconds": round(a / fps, 2), "timecode": ops.offset_timecode(facts, a), "track": t}
                      for a, t in found[:MOST]]}
        if not found:
            out["say"] = "DaVinci Resolve found no scene cuts on %s, so nothing was changed." % name
        elif keep:
            ops.changed = True
            out["copy"] = str(call(copy, "GetName", default="") or "")
            out["say"] = "The cuts are on %s, which is open now. %s is as it was." % (out["copy"], name)
        return out
    finally:
        if not keep:
            ops.put_back(before)
            call(pool, "DeleteTimelines", [copy])
