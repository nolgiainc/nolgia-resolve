# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Where each camera and recorder goes once it is known when it was recorded
(the `sync` command, NOL-3311).

Nothing here talks to DaVinci Resolve. syncing.py reads the clips, lets
DaVinci Resolve compare their sound on a scratch timeline and hands the
answer to this file, which says which clips move as one, where every clip
goes and on which track, and puts it in words. The rules are the ones of
NOLGIA for Premiere Pro (core/sync.js in nolgia-adobe), so both apps treat
the same shoot the same way.

A clip is a dict: id, track ("V1", "A2"), name, start, end and in (frames of
the timeline, `in` being how far into the recording it starts, with
decimals), item (the recording it was cut from, None for a title), media (the
recording's length, as text), speed (1.0 is as recorded), enabled, links (the
ids it is linked to).
"""

import math
import re

# Tracks that play under a talk and are not the talk, by their own name or by
# every clip on them.
UNDER_THE_TALK = re.compile(
    r"(^|[^a-z])(music|song|score|soundtrack|instrumental|beat|sfx|fx(?!\d)|foley|ambien(ce|t)|atmos?|room ?tone|"
    r"sound (effects?|design)|whoosh|riser)s?([^a-z]|$)", re.I)
# Names that say somebody talks, whatever else is in them ("Jay Song
# interview.wav").
A_VOICE = re.compile(
    r"(^|[^a-z])(voices?|vo|voice ?over|dialogu?e?|dx|interview|podcast|talk|host|guest|narrat(or|ion)|speech|lavs?|"
    r"lavalier|mic)([^a-z]|$)", re.I)

WHY_NOT = (
    ("not_found", "its sound is in none of the others", "their sound is in none of the others"),
    ("short", "it is too short to compare", "they are too short to compare"),
    ("off", "it is switched off", "they are switched off"),
    ("no_sound", "it has no sound", "they have no sound"),
    ("locked", "its track is locked", "their tracks are locked"),
    ("speed", "its speed was changed", "their speed was changed"),
    ("left", "it is linked to a clip on a track that stays as it is",
     "they are linked to clips on a track that stays as it is"),
)
# A clip left out for one of these still goes along when its recording was
# placed: a picture whose sound was deleted, or a piece with its sound off.
FOLLOWS = ("no_sound", "off", "short")
MOVED = ("synced", "check")


def is_video(clip):
    return clip["track"][0] == "V"


def natural(clip):
    return clip.get("speed") is None or abs(clip["speed"] - 1.0) < 1e-3


def origin(clip):
    """Where the whole recording would start, in frames of the timeline."""
    return clip["start"] - (clip.get("in") or 0.0)


def plays_under(track):
    """Whether a track is music or effects, by its name or by every clip on it."""
    def says(name):
        return bool(UNDER_THE_TALK.search(name)) and not A_VOICE.search(name)

    names = track.get("clip_names") or []
    return says(track.get("name") or "") or (bool(names) and all(says(n.replace("_", " ")) for n in names))


def tracks_to_leave(tracks, clips, named=None):
    """The tracks that stay as they are: the ones the person named, else the
    music and effects tracks whose clips belong to no picture."""
    if named is not None:
        return list(named)
    linked = set(c["track"] for c in clips if c.get("links"))
    return [t["track"] for t in tracks
            if t["track"][0] == "A" and t.get("clip_names") and plays_under(t) and t["track"] not in linked]


def groups_of(clips, locked=(), left=(), silent=()):
    """The clips that move as one: a camera's picture with its own sound
    (linked, or one file that lies there in step with itself), and the files a
    recorder wrote side by side (sound only, the same start, end and first
    moment, and the same length, which two machines never write).

    `why` says why a group is not synced by itself (see WHY_NOT); `silent` are
    the recordings without any sound.
    """
    parent = list(range(len(clips)))

    def top(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        parent[top(j)] = top(i)

    def stays(c):
        return c["track"] in left

    by_id = dict((c["id"], i) for i, c in enumerate(clips))
    for i, c in enumerate(clips):
        for other in c.get("links") or ():
            if other in by_id:
                join(i, by_id[other])
    files = {}
    for i, c in enumerate(clips):
        if c.get("item") and natural(c) and not stays(c):
            files.setdefault(c["item"], []).append(i)
    for own in files.values():
        for i in own:
            if not is_video(clips[i]):
                continue
            for j in own:
                a, b = clips[i], clips[j]
                if not is_video(b) and abs(origin(a) - origin(b)) < 0.5 and b["start"] < a["end"] and b["end"] > a["start"]:
                    join(i, j)
    sizes = {}
    for i in range(len(clips)):
        sizes[top(i)] = sizes.get(top(i), 0) + 1
    alone = [sizes[top(i)] == 1 for i in range(len(clips))]
    same = {}
    for i, c in enumerate(clips):
        if is_video(c) or not alone[i] or stays(c) or not c.get("item"):
            continue
        key = (c["start"], c["end"], round(c.get("in") or 0.0, 2), c.get("media") or c["item"])
        if key in same and clips[same[key]]["track"] != c["track"]:
            join(same[key], i)
        else:
            same[key] = i
    gathered = {}
    for i in range(len(clips)):
        gathered.setdefault(top(i), []).append(i)
    out = []
    for members in gathered.values():
        own = [clips[i] for i in members]
        first = next((c for c in own if is_video(c)), own[0])
        sounds = [c for c in own if not is_video(c) and c.get("enabled", True)]
        heard = [c for c in own if c.get("item") and c["item"] not in silent]
        why = None
        if any(c["track"] in locked for c in own):
            why = "locked"
        elif any(stays(c) for c in own):
            why = "left"
        elif not all(natural(c) for c in own):
            why = "speed"
        elif not heard:
            why = "no_sound"
        elif not sounds and any(not is_video(c) for c in own):
            why = "off"
        out.append({
            "clips": members,
            # The recording that is heard for it: its own sound, else the sound
            # inside the picture's file.
            "item": (sounds or heard or own)[0].get("item"),
            "from": min(c["start"] for c in own),
            "to": max(c["end"] for c in own),
            "name": first["name"],
            "tracks": [c["track"] for c in own],
            "picture": any(is_video(c) for c in own),
            "why": why,
        })
        lead = next((c for c in own if c.get("item") == out[-1]["item"]), own[0])
        out[-1]["origin"] = origin(lead)
    return out


def put(groups, places, fps, music=()):
    """Write `shift` (frames, with decimals) on every group whose recording
    was placed. `places` is {item: {"scene", "at" (seconds), ...}}.

    Each scene is lined up against its reference, the recording the others
    were compared with, and the longest piece of that one keeps its place.
    `music` are the recordings that are a song: what was performed to one may
    fit at its next chorus as well.
    """
    to_music = set(places[m]["scene"] for m in music if m in places)
    bases = {}
    for scene in sorted(set(p["scene"] for p in places.values())):
        own = [g for g in groups if g["item"] in places and places[g["item"]]["scene"] == scene and _moves(g)]
        keeps = [g for g in own if places[g["item"]].get("reference")]
        # The reference may lie on a track that stays, or be locked: then the
        # others still go to it.
        fixed = [g for g in groups if g["item"] in places and places[g["item"]]["scene"] == scene and not _moves(g)
                 and g["why"] in ("locked", "left")]
        anchor = max(fixed or keeps or own or [None], key=lambda g: g["to"] - g["from"] if g else 0)
        if anchor is None:
            continue
        anchor["anchor"], anchor["scene"] = True, scene
        bases[scene] = (anchor, anchor["origin"] - places[anchor["item"]]["at"] * fps)
    for g in groups:
        p = places.get(g["item"])
        if p is None or p["scene"] not in bases or not _moves(g):
            continue
        anchor, base = bases[p["scene"]]
        g["scene"] = p["scene"]
        g["reference"] = g is anchor
        g["apart"] = bool(p.get("check"))
        g["to_music"] = p["scene"] in to_music and g["item"] not in music
        g["shift"] = 0.0 if g is anchor else base + p["at"] * fps - g["origin"]
    return groups


def _moves(group):
    return group["why"] is None or group["why"] in FOLLOWS


def layout(clips, groups, closed=()):
    """Where every clip goes: {"places": [(track, start)], "all": frames
    everything moved right, "tracks": {"V": n, "A": n}}.

    DaVinci Resolve moves clips by whole frames. A clip whose place is taken
    on its own track goes to the next free one above (pictures) or below
    (sounds), or to a new track: a clip that lands on another one there cuts
    it away without a word. When something would start before the timeline
    does, everything moves right.
    """
    taken = {}

    def free(track, start, end):
        return not any(a < end and b > start for a, b in taken.get(track, ()))

    def take(track, start, end):
        taken.setdefault(track, []).append((start, end))

    for g in groups:
        if "shift" not in g:
            for i in g["clips"]:
                take(clips[i]["track"], clips[i]["start"], clips[i]["end"])
    # Rounding each picture alone can put two cameras a frame apart that were
    # not, so the pictures of a scene are rounded from the same part of a frame.
    part = {}
    for scene in set(g["scene"] for g in groups if "shift" in g):
        own = [g for g in groups if "shift" in g and g["scene"] == scene and g["picture"]]
        x = sum(math.cos(2 * math.pi * g["shift"]) for g in own)
        y = sum(math.sin(2 * math.pi * g["shift"]) for g in own)
        fixed = any(g.get("reference") for g in own)
        part[scene] = 0.0 if fixed or len(own) < 2 or math.hypot(x, y) < 1e-6 else -math.atan2(y, x) / (2 * math.pi)
    kept = {}  # where each recording starts, in whole frames: its pieces stay in step
    shifts = []
    for g in groups:
        if "shift" not in g:
            shifts.append(0)
            continue
        if g.get("reference"):
            shifts.append(0)
            continue
        to = g["shift"] + part[g["scene"]]
        by = int(math.floor(to + 0.5 + 1e-6))   # 9.98 s at 25 fps is half a frame, and a hair under it
        if g["item"] in kept:
            same = int(round(kept[g["item"]] - g["origin"]))
            if abs(same - to) < 0.75:
                by = same
        kept[g["item"]] = g["origin"] + by
        shifts.append(by)
    first = 0
    for g, by in zip(groups, shifts):
        for i in g["clips"]:
            first = min(first, clips[i]["start"] + by)
    everything = -first
    places = [(c["track"], c["start"] + everything) for c in clips]
    counts = {"V": 0, "A": 0}
    for c in clips:
        counts[c["track"][0]] = max(counts[c["track"][0]], int(c["track"][1:]))
    turn = [(g, by) for g, by in zip(groups, shifts) if "shift" in g]
    # The ones that stay have their place first, then the longest.
    turn.sort(key=lambda pair: (pair[1] != 0, -(pair[0]["to"] - pair[0]["from"])))
    for g, by in turn:
        for i in g["clips"]:
            c = clips[i]
            start, end = c["start"] + by, c["end"] + by
            kind, number = c["track"][0], int(c["track"][1:])
            track = c["track"]
            while not free(track, start, end) or (track != c["track"] and track in closed):
                number += 1
                track = kind + str(number)
            counts[kind] = max(counts[kind], number)
            take(track, start, end)
            places[i] = (track, start + everything)
    return {"places": places, "all": everything, "tracks": counts}


def misplaced(want, have):
    """The first clip that is not where the plan put it, in words, or None.
    `want` and `have` are lists of {id, name, track, start, end, links}."""
    if len(want) != len(have):
        return "%d clips where there should be %d" % (len(have), len(want))
    by_id = dict((c["id"], c) for c in have)
    for w in want:
        c = by_id.get(w["id"])
        if c is None:
            return "%s is gone" % w["name"]
        if (c["track"], c["start"], c["end"]) != (w["track"], w["start"], w["end"]):
            return ("%s is on %s from frame %d to %d, not on %s from frame %d to %d"
                    % (w["name"], c["track"], c["start"], c["end"], w["track"], w["start"], w["end"]))
        if sorted(c.get("links") or ()) != sorted(w.get("links") or ()):
            return "%s on %s lost the link to its sound" % (w["name"], w["track"])
    return None


def same_camera(groups, fps):
    """Files with the same name but for its numbers (C0012, C0015) that share
    more than a second once they are synced."""
    def kind(g):
        # The number after cam, angle or mic names the camera, not the take.
        return re.sub(r"(?<![a-z])(cam(?:era)?|angle|mic|lav|unit)([ _-]?)(\d+)|\d+",
                      lambda m: m.group(0) if m.group(1) else "#", re.sub(r"\.[^.]*$", "", str(g["name"])), flags=re.I)

    def shared(g, h):
        return min(g["to"] + g["shift"], h["to"] + h["shift"]) - max(g["from"] + g["shift"], h["from"] + h["shift"])

    own = [g for g in groups if "shift" in g and re.search(r"\d", str(g["name"]))]
    return [g for g in own if any(h is not g and h["scene"] == g["scene"] and h["name"] != g["name"]
                                  and kind(h) == kind(g) and shared(g, h) > fps for h in own)]


def names(rows):
    own = []
    for r in rows:
        if r["name"] not in own:
            own.append(r["name"])
    return ", ".join(own[:8]) + (" and %d more" % (len(own) - 8) if len(own) > 8 else "")


def answer(timeline, clips, groups, plan, fps, left=(), long=()):
    """What the sync found, for the person and the agent."""
    rows, notes = [], []
    scenes = sorted(set(g["scene"] for g in groups if "shift" in g))
    for g in groups:
        if g["why"] == "left" and all(t in left for t in g["tracks"]):
            continue
        if "shift" in g:
            status = "reference" if g.get("anchor") else "check" if g["apart"] or g["to_music"] else "synced"
        elif g.get("anchor"):
            status = "reference"    # on a track that stays, and the others went to it
        else:
            status = g.get("status") or g["why"] or "not_found"
        row = {"name": g["name"], "tracks": g["tracks"], "start_seconds": round(g["from"] / fps, 2), "status": status}
        if status == "check":
            row["why"] = "apart" if g["apart"] else "music"
        if status in MOVED:
            i = g["clips"][0]
            row["moved_seconds"] = round((plan["places"][i][1] - clips[i]["start"]) / fps, 3)
            to = [plan["places"][k][0] for k in g["clips"]]
            if to != g["tracks"]:
                row["to_tracks"] = to
        if ("shift" in g or g.get("anchor")) and len(scenes) > 1:
            row["scene"] = scenes.index(g["scene"]) + 1
        rows.append(row)

    def by(*status):
        return [r for r in rows if r["status"] in status]

    references = [g["name"] for scene in scenes for g in groups if g.get("anchor") and g["scene"] == scene]
    if len(scenes) > 1:
        notes.append("There are %d scenes here that share no sound. Each was lined up on its own, against %s."
                     % (len(scenes), " and ".join(references)))
    for status, one, more in WHY_NOT:
        found = by(status)
        if found:
            notes.append("Not synced, because %s: %s." % (one if len(found) == 1 else more, names(found)))
    song = [r for r in by("check") if r.get("why") == "music"]
    apart = [r for r in by("check") if r.get("why") == "apart"]
    if song:
        notes.append("Synced to music, and to check: %s. A chorus comes more than once, and DaVinci Resolve names one "
                     "place and not that there are others. Look at the lips in each one." % names(song))
    if apart:
        notes.append("To check, because two comparisons did not agree on the place: %s. Look at the lips there."
                     % names(apart))
    if long:
        notes.append("Long recordings: %s. The clocks of two machines can run a frame or more apart in an hour, and "
                     "DaVinci Resolve does not measure that. Look at the lips near the end." % ", ".join(long[:8]))
    pieces = {}
    for g in groups:
        if "shift" in g:
            pieces.setdefault(g["item"], []).append(g)
    cut = [own[0] for own in pieces.values() if any(abs(g["origin"] - own[0]["origin"]) > 1 for g in own)]
    if cut:
        notes.append("Already cut into pieces: %s. Each piece goes back to the time it was recorded at, so gaps that "
                     "were closed are open again. Sync first, then cut." % names(cut))
    takes = same_camera(groups, fps)
    if takes:
        notes.append("By their names these may come from one camera, and once synced they lie over each other: %s. One "
                     "camera records one thing at a time, so they are takes of the same music, not the same moment. "
                     "Ask before you sync them." % names(takes))
    if plan["all"]:
        notes.append("Everything moved %s s to the right, so nothing starts before the timeline does. Markers did not "
                     "move." % round(plan["all"] / fps, 2))
    if left:
        if by("not_found"):
            notes.append("If people performed to the music on %s, send leave_tracks without it, and NOLGIA syncs to "
                         "the song." % ", ".join(left))
        notes.append("%s %s left as %s." % (", ".join(left), "was" if len(left) == 1 else "were",
                                            "it is" if len(left) == 1 else "they are"))
    return {"changed": False, "timeline": timeline, "reference": references[0] if references else None,
            "synced": len(by(*MOVED)), "clips": rows, "notes": notes}
