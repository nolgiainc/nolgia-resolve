# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""What people say on a timeline, with DaVinci Resolve's own speech to text
(the `transcribe` and `subtitles` commands, NOL-3311). It runs on the person's
computer and costs no credits.

NOLGIA transcribes a copy of the timeline as one clip and deletes the copy, so
a transcript the person corrected by hand is never written over. The words
come back in the time of the timeline, as it is cut. Music and effects tracks
are off on the copy, so nobody's words drown.
"""

import os
import re

from . import captions, lineup, paths, timecode
from .core.commands import MAX_RESULT_BYTES, CommandError, _size
from .syncing import NEEDS as MOVE_NEEDS, Look, call, real_fps, track_kind

NEEDS = "21.1.1"
TRACK_NAME = "NOLGIA subtitles"
WAIT = 0.4
RESERVE = 12.0
DONE = ("Complete",)
ENDED = ("Failed", "Cancelled")
SPELLED = {"zh": "zh", "jp": "ja"}
# A larger answer is refused by NOLGIA. The rest is for what goes around it.
ROOM = MAX_RESULT_BYTES - 50 * 1000


def transcribe(ops, project, pool, tl, args, command):
    """Steps. Returns (words, language), the times in seconds from the start
    of the timeline."""
    if call(project, "IsRenderingInProgress", default=False):
        raise CommandError("DaVinci Resolve is rendering. Try again when that is done.")
    facts = ops.timeline_facts(tl)
    look = Look(tl, facts["start"])
    tracks = [t["track"] for t in look.tracks]
    missing = [t for t in args.get("leave_tracks") or () if t not in tracks]
    if missing:
        raise CommandError("There is no track %s on %s." % (", ".join(missing), call(tl, "GetName")))
    off = [t for t in lineup.tracks_to_leave(look.tracks, look.clips, args.get("leave_tracks")) if t[0] == "A"]
    speaking = [c for c in look.clips if c["track"][0] == "A" and c["enabled"] and c["track"] not in off]
    if not speaking:
        raise CommandError("Nothing is heard on %s: no audio track with a clip is on%s."
                           % (call(tl, "GetName"), " except " + ", ".join(off) if off else ""))
    before = ops.remember(project, pool)
    language = args.get("language")
    was = None
    copy = call(tl, "DuplicateTimeline", ops.free_timeline_name(project, "NOLGIA transcript, a scratch timeline"))
    if copy is None:
        raise CommandError("DaVinci Resolve did not copy the timeline, so NOLGIA could not transcribe it. Nothing was "
                           "changed.")
    try:
        ops.switch_to(project, copy)    # a track is only switched off on the timeline that is open
        for track in off:
            call(copy, "SetTrackEnable", track_kind(track), int(track[1:]), False)
        media = call(copy, "GetMediaPoolItem")
        if media is None or not callable(getattr(media, "GetTranscription", None)):
            raise CommandError("A transcript needs DaVinci Resolve Studio %s or later; this is %s."
                               % (NEEDS, ops.app_version() or "an older version"))
        if language:
            was = (call(project, "GetSettings", default={}) or {}).get("transcriptionLanguage")
            if not call(project, "SetSettings", {"transcriptionLanguage": language}, default=False):
                raise CommandError("DaVinci Resolve does not transcribe the language %s on this computer." % language)
        if not call(media, "TranscribeAudio", True, True, default=False):
            raise CommandError("DaVinci Resolve did not start its speech to text. Its AI tools have to be allowed in "
                               "Preferences, and it has to be the Studio edition.")
        status = {}
        while True:
            yield WAIT
            status = call(project, "GetTranscribeAudioStatus", default={}) or {}
            if status.get("JobStatus") in DONE + ENDED + ("Inactive",):
                break
            if command.remaining() < RESERVE:
                raise CommandError("The transcript took longer than this command may take. Ask for it again with more "
                                   "time (timeout_seconds), or on a shorter timeline.")
        said = call(media, "GetTranscription", True, default={}) or {}
        if status.get("JobStatus") == "Cancelled":
            raise CommandError("The transcript was cancelled in DaVinci Resolve. Nothing was changed.")
        if status.get("JobStatus") in ENDED:
            raise CommandError("DaVinci Resolve did not finish the transcript (%s)."
                               % (status.get("Error") or status["JobStatus"]))
    finally:
        if was is not None:
            call(project, "SetSettings", {"transcriptionLanguage": was})
        ops.put_back(before)
        call(pool, "DeleteTimelines", [copy])
    return in_seconds(said, facts), said.get("language"), off


def in_seconds(said, facts):
    """DaVinci Resolve's segments as words, in seconds from the start."""
    fps = real_fps(facts["fps"])

    def at(text):
        text = str(text or "")
        if facts["drop_frame"] and ";" not in text:
            text = ";".join(text.rsplit(":", 1))
        return max(0.0, (timecode.to_frames(text, facts["fps"]) - facts["start"]) / fps)

    words = []
    for segment in said.get("segments") or ():
        for w in segment.get("words") or ():
            try:
                words.append({"start": at(w.get("start")), "end": at(w.get("end")), "text": str(w.get("text") or ""),
                              "speaker": segment.get("speaker")})
            except ValueError:
                continue
    return captions.clean(words)


def begin(ops, args):
    project = ops.project()
    ops.require_page("transcribe a timeline")
    return project, call(project, "GetMediaPool"), ops.timeline(project, args.get("timeline"))


def run_transcribe(ops, args, command):
    """The steps of one `transcribe` command."""
    project, pool, tl = begin(ops, args)
    name = str(call(tl, "GetName", default="") or "timeline")
    fps = real_fps(ops.timeline_facts(tl)["fps"])
    words, language, off = yield from transcribe(ops, project, pool, tl, args, command)
    said = captions.sentences(words)
    speakers = []
    for s in said:
        if s["speaker"] and s["speaker"] not in speakers:
            speakers.append(s["speaker"])
    out = {"timeline": name, "language": language, "fps": round(fps, 3), "speakers": speakers, "words_heard": len(words),
           "sentences": [dict(_span(s["start"], s["end"], fps), speaker=s["speaker"], text=s["text"]) for s in said]}
    if args.get("words"):
        out["words"] = [dict(_span(w["start"], w["end"], fps), text=w["text"].strip()) for w in words]
    notes = fit(out, ("words", "sentences"))
    if off:
        notes.append("Not listened to, because by their names they are music or effects: %s." % ", ".join(off))
    if not words:
        notes.append("DaVinci Resolve heard no words.")
    if notes:
        out["notes"] = notes
    return out


def _span(start, end, fps):
    return {"start_seconds": round(start, 2), "end_seconds": round(end, 2), "start_frame": int(round(start * fps)),
            "end_frame": int(round(end * fps))}


def fit(out, keys, room=None):
    """Shortens the lists named in `keys`, the first one first, until the
    answer is small enough to send. Returns what to say about it. An hour of
    talk with a time for every word is about 1 MB."""
    notes = []
    over = _size(out) - (room or ROOM)
    for key in keys:
        rows = list(out.get(key) or ())
        if over <= 0 or not rows:
            continue
        while rows and over > 0:
            over -= _size(rows.pop()) + 1
        out[key] = rows
        seconds = int(rows[-1]["end_seconds"]) if rows else 0
        notes.append("The %s listed here stop at %d:%02d:%02d, because the whole list is too large to send."
                     % (key, seconds // 3600, seconds // 60 % 60, seconds % 60))
    return notes


def given(rows, length, fps):
    """The captions an agent wrote itself, such as a translation."""
    out = []
    for n, row in enumerate(rows):
        if not row["text"].strip():
            continue
        out.append({"start": row["start_seconds"], "end": row["end_seconds"], "speaker": None,
                    "lines": [re.sub(r"\s+", " ", line).strip() for line in row["text"].split("\n") if line.strip()]})
        if row["start_seconds"] * fps >= length:
            raise CommandError("Caption %d starts at %s s, after the end of the timeline." % (n + 1, row["start_seconds"]))
    out.sort(key=lambda c: c["start"])
    return out


def run_subtitles(ops, args, command):
    """The steps of one `subtitles` command."""
    project, pool, tl = begin(ops, args)
    if not callable(getattr(tl, "MoveItems", None)):
        raise CommandError("Subtitles need DaVinci Resolve Studio %s or later; this is %s. Nothing was changed."
                           % (MOVE_NEEDS, ops.app_version() or "an older version"))
    name = str(call(tl, "GetName", default="") or "timeline")
    facts = ops.timeline_facts(tl)
    fps = real_fps(facts["fps"])
    tall = bool(facts["width"] and facts["height"] and facts["height"] > facts["width"])
    chars = args.get("chars") or (captions.NARROW_LINE_CHARS if tall else captions.LINE_CHARS)
    lines = args.get("lines") or captions.LINES
    notes, language = [], None
    if args.get("captions"):
        rows = given(args["captions"], facts["duration"], fps)
        for c in rows:
            if args.get("chars") or len(c["lines"]) == 1:
                c["lines"] = captions.split_lines(" ".join(c["lines"]), chars, lines) or c["lines"]
    else:
        words, language, off = yield from transcribe(ops, project, pool, tl, args, command)
        if not words:
            raise CommandError("DaVinci Resolve heard no words on %s, so there are no subtitles to make." % name)
        rows = captions.build(words, chars, lines)
        if off:
            notes.append("Not listened to, because by their names they are music or effects: %s." % ", ".join(off))
    rows = [c for c in captions.in_frames(rows, fps) if c["start_frame"] < facts["duration"]]
    for c in rows:
        c["end_frame"] = min(c["end_frame"], facts["duration"])
    yield 0
    path = save_srt(ops, name, captions.srt(rows, fps))
    track, other = lay(ops, project, pool, tl, facts, rows, path)
    ops.changed = True
    out = {"changed": True, "timeline": name, "track": track, "captions": len(rows), "language": language, "srt_path": path,
           "lines": [dict(_span(c["start_frame"] / fps, c["end_frame"] / fps, fps), text="\n".join(c["lines"]))
                     for c in rows[:400]],
           "say": "The %d captions are on the subtitle track %s of %s. Each one can be changed in the Inspector, and the "
                  "track's Style tab sets the look of all of them." % (len(rows), track, name)}
    if other:
        notes.append("DaVinci Resolve shows one subtitle track at a time. The new one is on now, and %s is off with "
                     "its captions as they were." % other)
    if len(rows) > 400:
        notes.append("lines lists the first 400 captions. All of them are on the track and in the SRT file.")
    if notes:
        out["notes"] = notes
    return out


def save_srt(ops, name, text):
    folder = os.path.join(paths.import_dir(), "Subtitles")
    os.makedirs(folder, exist_ok=True)
    stem = re.sub(r"[^\w .-]+", "_", name, flags=re.U).strip(" .")[:60] or "timeline"
    n = 1
    while True:
        path = os.path.join(folder, stem + (" %d" % n if n > 1 else "") + ".srt")
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            return path
        except FileExistsError:
            n += 1


def _subtitles(tl):
    """{id: clip} of every caption on the timeline."""
    out = {}
    for n in range(1, int(call(tl, "GetTrackCount", "subtitle", default=0) or 0) + 1):
        for item in call(tl, "GetItemListInTrack", "subtitle", n, default=[]) or []:
            out[str(call(item, "GetUniqueId", default="") or id(item))] = item
    return out


def lay(ops, project, pool, tl, facts, rows, path):
    """The captions on a subtitle track of their own. Returns (its name, the
    name of the track that was shown before, if another one was).

    DaVinci Resolve lays captions on the first subtitle track that is on,
    whatever track it is asked for, behind the last clip, and lays none when
    that one is locked. So only the new track is on while they are laid, and
    the captions are told apart from the ones the person had by their ids. The
    others stay off after that, because DaVinci Resolve shows only one of them.
    """
    start = facts["start"]
    before = ops.remember(project, pool)
    count = int(call(tl, "GetTrackCount", "subtitle", default=0) or 0)
    shown = [n for n in range(1, count + 1) if call(tl, "GetIsTrackEnabled", "subtitle", n, default=False)]
    had = _subtitles(tl)
    made = None
    ok = False

    def new():
        own = [item for key, item in _subtitles(tl).items() if key not in had]
        return sorted(own, key=lambda i: int(call(i, "GetStart", default=0) or 0))

    try:
        ops.switch_to(project, tl)
        found, _ = ops.import_file(pool, ops.import_bin(pool, "NOLGIA imports"), path)
        index = count
        if not count or call(tl, "GetItemListInTrack", "subtitle", count, default=[]) \
                or call(tl, "GetIsTrackLocked", "subtitle", count, default=False):
            if not call(tl, "AddTrack", "subtitle", default=False):
                raise CommandError("DaVinci Resolve did not add a subtitle track.")
            made = index = count + 1
        for n in shown:
            if n != index:
                call(tl, "SetTrackEnable", "subtitle", n, False)
        call(tl, "SetTrackEnable", "subtitle", index, True)
        call(pool, "AppendToTimeline", [{"mediaPoolItem": found[0], "trackIndex": index, "recordFrame": start}])
        items = new()
        if len(items) != len(rows):
            raise CommandError("DaVinci Resolve laid %d of the %d captions." % (len(items), len(rows)))
        where = {"trackType": "subtitle", "trackIndex": index, "startFrame": start + rows[0]["start_frame"]}
        call(tl, "MoveItems", items, where, False)
        items = new()
        places = [(int(call(i, "GetStart", default=0) or 0) - start, _track_of(i)) for i in items]
        if len(items) != len(rows) or any(abs(at - c["start_frame"]) > 1 or track != index
                                          for c, (at, track) in zip(rows, places)):
            raise CommandError("DaVinci Resolve did not put the captions in their places.")
        taken = [call(tl, "GetTrackName", "subtitle", n) for n in range(1, count + 1) if n != index]
        name, n = TRACK_NAME, 1
        while name in taken:
            n += 1
            name = "%s %d" % (TRACK_NAME, n)
        call(tl, "SetTrackName", "subtitle", index, name)
        ok = True
        other = [n for n in shown if n != index and call(tl, "GetItemListInTrack", "subtitle", n, default=[])]
        return (str(call(tl, "GetTrackName", "subtitle", index, default=name) or name),
                str(call(tl, "GetTrackName", "subtitle", other[0]) or "") if other else None)
    finally:
        if not ok:
            own = new()
            if own:
                call(tl, "DeleteClips", own)
            if made:
                call(tl, "DeleteTrack", "subtitle", made)
            for n in shown:
                call(tl, "SetTrackEnable", "subtitle", n, True)
        ops.put_back(before)


def _track_of(item):
    return int((call(item, "GetTrackTypeAndIndex", default=None) or ["subtitle", 0])[1])
