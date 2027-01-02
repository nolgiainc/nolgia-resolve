# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The stand-in Resolve with its newer tools: Auto Align, moving clips, speech
to text, subtitles and scene cuts (NOL-3311). Each does what DaVinci Resolve
Studio 21.2.2 was measured to do on Windows, the traps included: a moved clip
cuts away what it lands on, a clip before the start is cut off there, and
captions go to the first subtitle track that is on."""

import itertools
import math
import os
import re

import fake_resolve as fake

from nolgia_resolve import timecode

IDS = itertools.count(1)


class Recording(fake.MediaPoolItem):
    """A file that was recorded at `at` seconds on the clock of its `scene`
    (None: its sound is in nothing else)."""

    def __init__(self, name, seconds, scene=None, at=0.0, picture=True, sound=True, fps=25, drift=0.0, loop=False):
        super().__init__("C:/media/" + name, "video" if picture else "audio", int(seconds * fps))
        self.seconds, self.scene, self.at, self.fps = seconds, scene, at, fps
        self.picture, self.sound, self.drift, self.loop = picture, sound, drift, loop
        self.uid = "media-%d" % next(IDS)

    def GetUniqueId(self):
        return self.uid

    def GetClipProperty(self, key=None):
        kinds = [k for k, on in (("Video", self.picture), ("Audio", self.sound)) if on]
        props = {"File Path": self.path, "Clip Name": self.name, "Type": " + ".join(kinds), "FPS": float(self.fps),
                 "Duration": timecode.from_frames(self.frames, self.fps), "Audio Ch": "1" if self.sound else "0"}
        return props if key is None else props.get(key, "")


class Clip(fake.TimelineItem):
    def __init__(self, name, start, end, kind, track, clip=None, left=0.0):
        super().__init__(name, start, end, kind, track, clip)
        self.uid = "clip-%d" % next(IDS)
        self.left, self.links, self.speed, self.on = left, [], 100.0, True

    def GetUniqueId(self):
        return self.uid

    def GetLinkedItems(self):
        return list(self.links)

    def GetLeftOffset(self, subframe=False):
        return self.left if subframe else int(self.left)

    def GetSpeed(self):
        return {"Speed": self.speed}

    def GetClipEnabled(self):
        return self.on


class Line(fake.Timeline):
    def __init__(self, project, name, fps=25, **kwargs):
        super().__init__(name, fps, uid="line-%d" % next(IDS), **kwargs)
        self.project = project
        self.locked, self.off, self.settings = set(), set(), {}
        self.cuts = []              # frames from the start where the shot changes
        self.fail = None            # the name of a call that answers False
        self.media = None

    # building
    def put(self, recording, at, video=1, audio=1, first=0.0, last=None, name=None):
        """One clip at frame `at`, its picture and sound linked."""
        last = recording.seconds if last is None else last
        made = []
        for kind, track, has in (("video", video, recording.picture), ("audio", audio, recording.sound)):
            if track and has:
                made.append(self.add(Clip(name or recording.name, self.start + at,
                                          self.start + at + int(round((last - first) * self.fps)), kind, track, recording,
                                          first * self.fps)))
        for item in made:
            item.links = [i for i in made if i is not item]
        return made

    def rows(self):
        return sorted((i.track_type[0].upper() + str(i.track), i.name, i.start - self.start, i.end - self.start)
                      for tracks in self.tracks.values() for t in tracks for i in t)

    # API
    def GetSettings(self):
        return dict(super().GetSettings(), timelineFrameRate=float(self.fps))

    def SetSettings(self, settings):
        if self.project.timelines and "timelineFrameRate" in settings:
            self.fps = float(settings["timelineFrameRate"])
            self.start = timecode.to_frames(self.start_tc, self.fps)
        return True

    def SetName(self, name):
        self.name = name
        return True

    def GetTrackSubType(self, kind, index):
        return "stereo"

    def GetIsTrackLocked(self, kind, index):
        return (kind, index) in self.locked

    def _is_open(self):
        return self.project.current is self

    def SetTrackLock(self, kind, index, on):
        if not self._is_open():
            return False    # this and the next ones only work on the timeline that is open
        (self.locked.add if on else self.locked.discard)((kind, index))
        return True

    def GetIsTrackEnabled(self, kind, index):
        return (kind, index) not in self.off

    def SetTrackEnable(self, kind, index, on):
        if not self._is_open():
            return False
        (self.off.discard if on else self.off.add)((kind, index))
        return True

    def SetTrackName(self, kind, index, name):
        self.track_names[(kind, index)] = name
        return True

    def AddTrack(self, kind, subtype=None):
        self.tracks[kind].append([])
        if kind == "subtitle":
            self.off.add((kind, len(self.tracks[kind])))    # a script's new one is off
        return self.fail != "AddTrack"

    def DeleteTrack(self, kind, index):
        if not self._is_open():
            return False
        del self.tracks[kind][index - 1]
        return True

    def DeleteClips(self, items, ripple=False):
        if not self._is_open():
            return False
        for item in items:
            self.tracks[item.track_type][item.track - 1].remove(item)
        return True

    def GetEndFrame(self):
        ends = [i.end for tracks in self.tracks.values() for track in tracks for i in track]
        return max(ends) if ends else self.start

    def _land(self, item):
        """The clip cuts away what lies there, and what is before the start
        of the timeline is cut off."""
        if item.start < self.start:
            item.left += self.start - item.start
            item.start = self.start
        track = self.tracks[item.track_type][item.track - 1]
        for other in list(track):
            if other is item or other.end <= item.start or other.start >= item.end:
                continue
            if other.start < item.start:
                other.end = item.start
            elif other.end > item.end:
                other.left += item.end - other.start
                other.start = item.end
            else:
                track.remove(other)

    def MoveItems(self, items, where, linked=True, subframe=False):
        if self.fail == "MoveItems" or not items or where["startFrame"] < self.start:
            return False
        if any((i.track_type, i.track) in self.locked for i in items):
            return False
        by = where["startFrame"] - min(i.start for i in items)
        for item in items:
            kind, index = item.track_type, where["trackIndex"]
            self.tracks[kind][item.track - 1].remove(item)
            while len(self.tracks[kind]) < index:
                self.tracks[kind].append([])
            item.track, item.start, item.end = index, item.start + by, item.end + by
            self.tracks[kind][index - 1].append(item)
            self._land(item)
        return True

    def AutoAlignClips(self, items, options):
        """The clip on the lowest track stays. The others go to where their
        sound says, when they share a scene and some time with one found."""
        anchor = min(items, key=lambda i: i.track)
        begins = anchor.start - anchor.left
        known, left = [anchor], [i for i in items if i is not anchor]
        found = True
        while found:
            found = False
            for item in list(left):
                if any(self._share(item, k) for k in known):
                    c = item.clip
                    at = c.at + (c.drift * (item.left / self.fps + (item.end - item.start) / self.fps / 2)
                                 if c.drift else 0.0)
                    if c.loop:
                        at += 4.0 * (item.left > 0)
                    length = item.end - item.start
                    item.start = int(round(begins + (at - anchor.clip.at) * self.fps + item.left))
                    item.end = item.start + length
                    left.remove(item)
                    known.append(item)
                    self._land(item)
                    found = True
        return not left

    def _share(self, a, b):
        def span(i):
            at = i.clip.at + i.left / self.fps
            return at, at + (i.end - i.start) / self.fps

        (a1, a2), (b1, b2) = span(a), span(b)
        return a.clip.scene is not None and a.clip.scene == b.clip.scene and min(a2, b2) - max(a1, b1) >= 2.5

    def DuplicateTimeline(self, name):
        if self.fail == "DuplicateTimeline":
            return None
        copy = Line(self.project, name, self.fps, width=self.width, height=self.height, start_tc=self.start_tc)
        twins = {}
        for kind, tracks in self.tracks.items():
            copy.tracks[kind] = [[] for _ in tracks]
            for n, track in enumerate(tracks):
                for i in track:
                    twin = twins[i.uid] = Clip(i.name, i.start, i.end, kind, n + 1, i.clip, i.left)
                    twin.speed, twin.on = i.speed, i.on
                    copy.tracks[kind][n].append(twin)
        for tracks in self.tracks.values():
            for track in tracks:
                for i in track:
                    twins[i.uid].links = [twins[o.uid] for o in i.links]
        copy.locked, copy.off, copy.cuts = set(self.locked), set(self.off), list(self.cuts)
        copy.track_names = dict(self.track_names)
        copy.fail = self.project.fail_on_copies
        self.project.timelines.append(copy)
        self.project.current = copy
        return copy

    def DetectSceneCuts(self):
        self.project.cut_polls = 2
        self.project.cutting = self
        return self.fail != "DetectSceneCuts"

    def cut_now(self):
        for track in self.tracks["video"]:
            for item in list(track):
                for at in self.cuts:
                    at += self.start
                    if item.start < at < item.end:
                        rest = Clip(item.name, at, item.end, "video", item.track, item.clip, item.left + at - item.start)
                        item.end = at
                        track.append(rest)
                        item = rest

    def GetMediaPoolItem(self):
        if self.media is None:
            self.media = Spoken(self)
        return self.media


class Spoken(fake.PyRemoteObject):
    """A timeline as a clip in the media pool, with its transcript."""

    def __init__(self, line):
        self.line = line

    def TranscribeAudio(self, speakers=False, nested=False):
        project = self.line.project
        project.heard.append([t for t in range(1, len(self.line.tracks["audio"]) + 1)
                              if self.line.GetIsTrackEnabled("audio", t)])
        project.speech_polls = project.speech_takes
        return project.speech_starts

    def GetTranscription(self, words=False):
        line, fps = self.line, self.line.fps

        def tc(seconds):
            return timecode.from_frames(line.start + int(round(seconds * fps)), fps)

        segments = []
        for speaker, said in line.project.said:
            rows = [{"start": tc(a), "end": tc(b), "text": text} for a, b, text in said]
            segments.append({"speaker": speaker, "start": rows[0]["start"], "end": rows[-1]["end"],
                             "text": "".join(r["text"] for r in rows), "words": rows})
        return {"language": line.project.settings.get("transcriptionLanguage") or "en", "segments": segments}


class Pool(fake.MediaPool):
    def CreateEmptyTimeline(self, name):
        if any(t.name == name for t in self.project.timelines):
            return None
        line = Line(self.project, name, self.project.fps)
        self.project.timelines.append(line)
        self.project.current = line
        return line

    def DeleteTimelines(self, lines):
        for line in lines:
            self.project.timelines.remove(line)
            if self.project.current is line:
                self.project.current = None     # which one opens then is up to Resolve
        return True

    def AppendToTimeline(self, infos):
        line, out = self.project.current, []
        for info in infos:
            clip = info["mediaPoolItem"]
            if clip.path.endswith(".srt"):
                out += self._captions(line, clip)
                continue
            rate = clip.fps
            first = info.get("startFrame", 0) / float(rate)
            last = (info["endFrame"] + 1) / float(rate) if "endFrame" in info else clip.seconds
            item = Clip(clip.name, info["recordFrame"], info["recordFrame"] + int((last - first) * line.fps), "audio",
                        info["trackIndex"], clip, first * line.fps)
            out.append(line.add(item))
        return out

    def _captions(self, line, clip):
        on = [n for n in range(1, line.GetTrackCount("subtitle") + 1) if line.GetIsTrackEnabled("subtitle", n)]
        if not on or line.GetIsTrackLocked("subtitle", on[0]):
            return [None]
        with open(clip.path, encoding="utf-8") as handle:
            blocks = [b.split("\n") for b in handle.read().strip().split("\n\n")]
        behind, out = line.GetEndFrame(), []
        for block in blocks:
            a, b = [self._frame(t, line.fps) for t in block[1].split(" --> ")]
            out.append(line.add(Clip("\u2028".join(block[2:]), behind + a, behind + b, "subtitle", on[0])))
        return out

    @staticmethod
    def _frame(text, fps):
        h, m, s, ms = [int(n) for n in re.split("[:,]", text)]
        return int(math.floor((h * 3600 + m * 60 + s + ms / 1000.0) * fps + 1e-6))


class Film(fake.Project):
    def __init__(self, name, manager):
        super().__init__(name, manager)
        self.fps = 25
        self.pool = Pool(self)
        self.fail_on_copies = None
        self.settings = {"transcriptionLanguage": ""}
        self.said, self.heard = [], []
        self.speech_starts, self.speech_takes, self.speech_polls, self.speech_ends = True, 2, 0, "Complete"
        self.cut_polls, self.cutting, self.cut_ends = 0, None, "Complete"

    def GetSettings(self):
        return dict(super().GetSettings(), **self.settings)

    def SetSettings(self, settings):
        if settings.get("transcriptionLanguage") == "xx":
            return False
        self.settings.update(settings)
        return True

    def GetTranscribeAudioStatus(self):
        self.speech_polls -= 1
        return {"JobStatus": "Running" if self.speech_polls > 0 else self.speech_ends}

    def GetDetectSceneCutsStatus(self):
        self.cut_polls -= 1
        if self.cut_polls > 0:
            return {"JobStatus": "Running", "CompletionPercentage": 50}
        if self.cutting is not None and self.cut_ends == "Complete":
            self.cutting.cut_now()
            self.cutting = None
        return {"JobStatus": self.cut_ends}


def studio(fps=25):
    """A Resolve 21.2.2 with an empty timeline open. Returns (app, film, line)."""
    app = fake.Resolve()
    app.AUTO_ALIGN_CLIPS_USING_WAVEFORM, app.AUTO_ALIGN_CLIPS_WAVEFORM_TRACK_MIX = 1, -1
    film = Film("Podcast", app.pm)
    film.fps = fps
    app.pm.projects["Podcast"] = app.pm.current = film
    app.pm.folders[""].append("Podcast")
    line = Line(film, "Shoot", fps)
    line.resolve_app = app
    film.timelines.append(line)
    film.current = line
    return app, film, line
