# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Cameras and recorders lined up by what they heard (the `sync` command,
NOL-3311), with DaVinci Resolve's own Auto Align Clips.

Auto Align works on clips that lie on tracks of their own, and answers in
whole frames of the timeline. So NOLGIA does not run it on the person's
timeline. It lays every recording once on a scratch timeline at 100 frames a
second, where one frame is 10 milliseconds, reads where the recordings landed
and deletes the scratch timeline. Then lineup.py plans where the clips go, and
only `sync` moves them, on a copy of the person's timeline.

Measured in DaVinci Resolve Studio 21.2.2 on Windows:
- Auto Align keeps the clip on the lowest track where it is, whatever the
  order of the list, and moves the others to it. So the recordings are laid
  longest first, and the one the others are compared with is always the lowest.
- It compares whole files, also when a short piece of one lies on the timeline,
  and finds nothing in a compound clip. So it can neither say whether a sound
  comes twice, as a chorus does, nor how far two clocks run apart. NOLGIA says
  so in the answer.
- A clip it has no match for stays where it is, and then it answers False, also
  when it did move others.
- A clip that lands before the start of the timeline is cut off there, so the
  lowest clip waits hours into the scratch timeline.
- MoveItems cuts away what it lands on and answers True. So every clip first
  goes to a place of its own behind everything, and the plan never lets two
  clips overlap. Then every clip is read again.
"""

import uuid

from . import lineup, timecode
from .core.commands import CommandError

SCRATCH_FPS = 100
SCRATCH_NAME = "NOLGIA sync, a scratch timeline "
FAR_SECONDS = 4 * 3600      # where the first clip waits, longer than a recording
SHORTEST = 2.5              # seconds of sound Auto Align needs, by test
AGREE = 0.05                # seconds two comparisons may differ: a frame is 0.04 at 25 fps
LONG = 1200.0               # seconds from which two clocks can run a frame apart
RESERVE = 20.0              # seconds kept for moving the clips and answering
NEEDS = "21.1.2"


def call(obj, method, *args, **kwargs):
    from .ops import call as safe
    return safe(obj, method, *args, **kwargs)


def real_fps(value):
    """23.976 is 24000/1001: over an hour the short form is 4 frames off."""
    for base in (24, 30, 48, 60, 96, 120):
        if abs(value - base * 1000.0 / 1001.0) < 0.01:
            return base * 1000.0 / 1001.0
    return float(value)


def track_name(kind, index):
    return ("V" if kind == "video" else "A") + str(index)


def track_kind(track):
    return "video" if track[0] == "V" else "audio"


class Look:
    """A timeline's clips and tracks, as lineup.py wants them."""

    def __init__(self, tl, start):
        self.clips, self.tracks, self.items, self.recordings = [], [], [], {}
        for kind in ("video", "audio"):
            for index in range(1, int(call(tl, "GetTrackCount", kind, default=0) or 0) + 1):
                name = track_name(kind, index)
                on = call(tl, "GetIsTrackEnabled", kind, index, default=True)
                track = {"track": name, "name": str(call(tl, "GetTrackName", kind, index, default="") or ""),
                         "locked": bool(call(tl, "GetIsTrackLocked", kind, index, default=False)), "clip_names": []}
                self.tracks.append(track)
                for item in call(tl, "GetItemListInTrack", kind, index, default=[]) or []:
                    clip = self._clip(item, name, start, on)
                    track["clip_names"].append(clip["name"])
                    self.clips.append(clip)
                    self.items.append(item)

    def _clip(self, item, track, start, on):
        media = call(item, "GetMediaPoolItem")
        begins = int(call(item, "GetStart", default=0) or 0) - start
        clip = {"id": str(call(item, "GetUniqueId", default="") or id(item)), "track": track,
                "name": str(call(item, "GetName", default="") or "clip"), "start": begins,
                "end": begins + int(call(item, "GetDuration", default=0) or 0), "item": None,
                "enabled": bool(on) and call(item, "GetClipEnabled", default=True) is not False,
                "links": [str(call(other, "GetUniqueId", default="") or "")
                          for other in call(item, "GetLinkedItems", default=[]) or []]}
        if media is None:
            return clip
        key = str(call(media, "GetUniqueId", default="") or "")
        if key not in self.recordings:
            facts = call(media, "GetClipProperty", default={}) or {}
            self.recordings[key] = {"media": media, "name": str(facts.get("Clip Name") or clip["name"]),
                                    "kind": str(facts.get("Type") or ""), "length": str(facts.get("Duration") or ""),
                                    "sound": str(facts.get("Audio Ch") or "0").strip() not in ("", "0"),
                                    "fps": _float(facts.get("FPS"))}
        recording = self.recordings[key]
        # Only a file is a recording: a compound clip, another timeline or a
        # multicam clip holds several, and keeps its place.
        if recording["kind"] in ("Video", "Audio", "Video + Audio"):
            left = call(item, "GetLeftOffset", True)
            clip.update(item=key, media=recording["length"], speed=_speed(item))
            clip["in"] = _float(left if left is not None else call(item, "GetLeftOffset"), 0.0)
        return clip

    def silent(self):
        return [key for key, r in self.recordings.items() if not r["sound"]]


def _float(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _length(recording):
    """Seconds, from the media pool's Duration."""
    try:
        fps = recording["fps"] or 24.0
        return timecode.to_frames(recording["length"], fps) / fps
    except ValueError:
        return 0.0


def _speed(item):
    """1.0 as recorded. GetSpeed answers in percent."""
    options = call(item, "GetSpeed")
    value = options.get("Speed") if isinstance(options, dict) else options
    value = _float(value)
    return 1.0 if value is None else value / 100.0


class Scratch:
    """The scratch timeline: one track for each recording, at 100 frames a
    second. Times it answers are seconds of the first recording's own clock."""

    def __init__(self, resolve, project, pool, recordings):
        self.resolve, self.project, self.pool = resolve, project, pool
        self.recordings = recordings
        self.items, self.seconds = {}, {}
        self.tl = call(pool, "CreateEmptyTimeline", SCRATCH_NAME + uuid.uuid4().hex[:8])
        if self.tl is None:
            raise CommandError("DaVinci Resolve did not make a scratch timeline, so NOLGIA could not compare the sound. "
                               "Nothing was changed.")
        call(self.tl, "SetSettings", {"useCustomSettings": "1", "timelineFrameRate": str(SCRATCH_FPS)})
        call(project, "SetCurrentTimeline", self.tl)
        settings = call(self.tl, "GetSettings", default={}) or {}
        self.fps = real_fps(_float(settings.get("timelineFrameRate"), 24.0))
        self.start = int(call(self.tl, "GetStartFrame", default=0) or 0)
        self.far = self.start + int(FAR_SECONDS * self.fps)
        self.options = {"SyncUsing": getattr(resolve, "AUTO_ALIGN_CLIPS_USING_WAVEFORM", None),
                        "UseTrack": getattr(resolve, "AUTO_ALIGN_CLIPS_WAVEFORM_TRACK_MIX", None)}

    def lay(self, key, at):
        """One recording's whole sound on a new track. Returns its clip, or
        None when it has no sound."""
        recording = self.recordings[key]
        count = int(call(self.tl, "GetTrackCount", "audio", default=0) or 0)
        if call(self.tl, "GetItemListInTrack", "audio", count, default=[]):
            call(self.tl, "AddTrack", "audio", "mono")
            count = int(call(self.tl, "GetTrackCount", "audio", default=0) or 0)
        info = {"mediaPoolItem": recording["media"], "trackIndex": count, "recordFrame": at, "mediaType": 2}
        got = [i for i in call(self.pool, "AppendToTimeline", [info], default=[]) or [] if i is not None]
        return got[0] if got else None

    def lay_all(self):
        """Every recording on a track of its own, the longest on the lowest."""
        keys = [k for k in self.recordings if self.recordings[k]["sound"]]
        for n, key in enumerate(sorted(keys, key=lambda k: -_length(self.recordings[k]))):
            item = self.lay(key, self.start + int((n + 1) * self.fps))
            if item is not None:
                self.items[key] = item
                self.seconds[key] = int(call(item, "GetDuration", default=0) or 0) / self.fps
        return self.items

    def begins(self, item):
        """Where the recording of a clip would start, in frames."""
        left = call(item, "GetLeftOffset", True)
        left = left if left is not None else call(item, "GetLeftOffset", default=0)
        return int(call(item, "GetStart", default=0) or 0) - (_float(left, 0.0) or 0.0)

    def align(self, first, others):
        """{index in others: seconds after `first` starts}, for the ones found.
        `first` has to lie on the lowest track of them all."""
        was, zero = [self.begins(i) for i in others], self.begins(first)
        call(self.tl, "AutoAlignClips", [first] + others, self.options)
        if abs(self.begins(first) - zero) > 1e-6:
            raise CommandError("DaVinci Resolve moved the clip the others are compared with, so NOLGIA does not trust "
                               "its answer. Nothing was changed.")
        out = {}
        for n, item in enumerate(others):
            now = self.begins(item)
            if abs(now - was[n]) > 1e-6:
                out[n] = (now - zero) / self.fps
        return out

    def to(self, key, at):
        """A whole recording to a frame of the scratch timeline."""
        item = self.items[key]
        if int(call(item, "GetStart", default=0) or 0) == at:
            return True
        kind, index = (call(item, "GetTrackTypeAndIndex", default=None) or ["audio", 1])[:2]
        return bool(call(self.tl, "MoveItems", [item],
                         {"trackType": kind, "trackIndex": int(index), "startFrame": at}, False, default=False))

    def close(self):
        if self.tl is not None:
            tl, self.tl = self.tl, None
            call(self.pool, "DeleteTimelines", [tl])


def measure(scratch, remaining):
    """Steps (see ops.run_steps). Returns {recording: {"scene", "at",
    "reference", "check"}}, `at` in seconds on the clock of its scene, `check`
    when two comparisons do not agree."""
    scratch.lay_all()
    yield 0
    places, scene = {}, 0
    waiting = [k for k in scratch.items if scratch.seconds[k] >= SHORTEST]  # from the lowest track up
    while len(waiting) > 1 and remaining() > RESERVE:
        first, others = waiting[0], waiting[1:]
        if not scratch.to(first, scratch.far):
            raise CommandError("DaVinci Resolve did not move a clip on the scratch timeline. Nothing was changed.")
        found = scratch.align(scratch.items[first], [scratch.items[k] for k in others])
        yield 0
        if found:
            places[first] = {"scene": scene, "at": 0.0, "reference": True}
            for n, at in found.items():
                places[others[n]] = {"scene": scene, "at": at}
            own = [others[n] for n in sorted(found)]
            for key in own[1:]:
                if remaining() > RESERVE:
                    compare_again(scratch, places, own, key)
                    yield 0
            scene += 1
        waiting = [k for n, k in enumerate(others) if n not in found]
    return places


def compare_again(scratch, places, own, key):
    """Compare a recording with another one than the reference. Two recordings
    that were both placed by a third one have to fit each other as well; when
    DaVinci Resolve says something else this time, somebody has to look."""
    at, length = places[key]["at"], scratch.seconds[key]

    def shares(other):
        a = places[other]["at"]
        return min(at + length, a + scratch.seconds[other]) - max(at, a)

    lower = own[:own.index(key)]    # the lower track stays, see the top of this file
    partner = max(lower, key=shares)
    if shares(partner) < SHORTEST or not scratch.to(partner, scratch.far) or not scratch.to(key, scratch.start):
        return
    found = scratch.align(scratch.items[partner], [scratch.items[key]])
    if found and abs(places[partner]["at"] + found[0] - at) > AGREE:
        places[key]["check"] = True


def move(tl, look, plan, start):
    """Every clip of `look` (on the copy) to its place in the plan."""
    clips, items, places = look.clips, look.items, plan["places"]
    subtype = {}
    for kind in ("video", "audio"):
        letter = "V" if kind == "video" else "A"
        count = int(call(tl, "GetTrackCount", kind, default=0) or 0)
        for n in range(count + 1, plan["tracks"][letter] + 1):
            if kind == "audio":
                subtype.setdefault("A", call(tl, "GetTrackSubType", "audio", 1, default="stereo") or "stereo")
                made = call(tl, "AddTrack", "audio", subtype["A"], default=False)
            else:
                made = call(tl, "AddTrack", "video", default=False)
            if not made:
                raise CommandError("DaVinci Resolve did not add a track.")
    moving = [i for i, c in enumerate(clips) if places[i] != (c["track"], c["start"])]
    locked = [t["track"] for t in look.tracks if t["locked"] and any(clips[i]["track"] == t["track"] for i in moving)]
    for track in locked:  # only when everything moves right
        call(tl, "SetTrackLock", track_kind(track), int(track[1:]), False)

    def to(i, track, at):
        where = {"trackType": track_kind(track), "trackIndex": int(track[1:]), "startFrame": start + at}
        if not call(tl, "MoveItems", [items[i]], where, False, default=False):
            raise CommandError("DaVinci Resolve did not move %s." % clips[i]["name"])

    behind = max([c["end"] for c in clips] + [places[i][1] + c["end"] - c["start"] for i, c in enumerate(clips)]) + 100
    for i in moving:
        to(i, clips[i]["track"], behind)
        behind += clips[i]["end"] - clips[i]["start"] + 10
    for i in moving:
        to(i, *places[i])
    for track in locked:
        call(tl, "SetTrackLock", track_kind(track), int(track[1:]), True)


def wanted(look, plan):
    out = []
    for c, (track, at) in zip(look.clips, plan["places"]):
        out.append(dict(c, track=track, start=at, end=at + c["end"] - c["start"]))
    return out


def run(ops, args, command):
    """The steps of one `sync` command."""
    project = ops.project()
    ops.require_page("compare sound")
    pool = call(project, "GetMediaPool")
    tl = ops.timeline(project, args.get("timeline"))
    if not callable(getattr(tl, "MoveItems", None)) or not callable(getattr(tl, "AutoAlignClips", None)):
        raise CommandError("Sync needs DaVinci Resolve Studio %s or later; this is %s. Nothing was changed."
                           % (NEEDS, ops.app_version() or "an older version"))
    if call(project, "IsRenderingInProgress", default=False):
        raise CommandError("DaVinci Resolve is rendering. Try again when that is done.")
    facts = ops.timeline_facts(tl)
    fps, start = real_fps(facts["fps"]), facts["start"]
    name = str(call(tl, "GetName", default="") or "timeline")
    look = Look(tl, start)
    tracks = [t["track"] for t in look.tracks]
    missing = [t for t in args.get("leave_tracks") or () if t not in tracks]
    if missing:
        raise CommandError("There is no track %s on %s." % (", ".join(missing), name))
    left = lineup.tracks_to_leave(look.tracks, look.clips, args.get("leave_tracks"))
    locked = [t["track"] for t in look.tracks if t["locked"]]
    groups = lineup.groups_of(look.clips, locked, left, look.silent())
    heard = [g for g in groups if g["item"] and (g["why"] is None or g["why"] in ("locked", "off"))]
    use = dict((g["item"], look.recordings[g["item"]]) for g in heard if look.recordings[g["item"]]["sound"])
    if len(use) < 2:
        raise CommandError("Sync needs at least two cameras or recorders with sound on %s.%s Nothing was changed."
                           % (name, " Clips on locked tracks are not moved." if locked else ""))
    before = ops.remember(project, pool)
    scratch = None
    try:
        scratch = Scratch(ops.resolve, project, pool, use)
        places = yield from measure(scratch, command.remaining)
        for g in groups:
            if g["item"] in use and g["item"] not in places and scratch.seconds.get(g["item"], 0) < SHORTEST:
                g["status"] = "short"
    finally:
        if scratch is not None:
            scratch.close()
        ops.put_back(before)
    yield 0
    under = [t["track"] for t in look.tracks if t["track"][0] == "A" and lineup.plays_under(t)]
    music = set(c["item"] for c in look.clips if c["track"] in under and c["item"])
    long = [k for k in places if scratch.seconds.get(k, 0) >= LONG]
    lineup.put(groups, places, fps, music)
    plan = lineup.layout(look.clips, groups, locked)
    out = lineup.answer(name, look.clips, groups, plan, fps, left, [look.recordings[k]["name"] for k in long])
    if not out["synced"]:
        out["say"] = ("No clip's sound was found in another one, so there is nothing to sync. The clips have to lie on "
                      "the timeline with their sound, and to have recorded the same moment.")
        return out
    if args["action"] == "find":
        return out
    yield from make_copy(ops, project, pool, tl, name, look, plan, start, out, before)
    return out


def make_copy(ops, project, pool, tl, name, look, plan, start, out, before):
    copy = call(tl, "DuplicateTimeline", ops.free_timeline_name(project, name + " synced"))
    if copy is None:
        raise CommandError("DaVinci Resolve did not copy the timeline %s. Nothing was changed." % name)
    try:
        own = Look(copy, start)
        if [(c["track"], c["start"], c["end"]) for c in own.clips] != [(c["track"], c["start"], c["end"]) for c in look.clips]:
            raise CommandError("DaVinci Resolve's copy of the timeline is not the same as the timeline.")
        yield 0
        ops.switch_to(project, copy)    # a track is only unlocked on the timeline that is open
        move(copy, own, plan, start)
        yield 0
        wrong = lineup.misplaced(wanted(own, plan), Look(copy, start).clips)
        if wrong:
            raise CommandError("After the move, %s." % wrong)
        ops.switch_to(project, copy)
    except BaseException as err:
        ops.put_back(before)
        call(pool, "DeleteTimelines", [copy])
        if isinstance(err, CommandError):
            raise CommandError("%s NOLGIA removed its copy, and %s is as it was." % (err, name)) from err
        raise
    ops.changed = True
    out.update(changed=True, copy=str(call(copy, "GetName", default="") or ""))
    out["say"] = "The synced clips are on %s, which is open now. %s is as it was." % (out["copy"], name)
