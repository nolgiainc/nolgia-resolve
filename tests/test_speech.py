# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Captions, transcripts, subtitle tracks and scene cuts (NOL-3311)."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import fake_sound as fake
from test_sync import Base

from nolgia_resolve import captions, progress
from nolgia_resolve.core.commands import CAPABILITIES, CommandError, validate

TALK = ("The Horse known as Comanche, being the only living representative of the bloody tragedy of the Little Bighorn, "
        "June 25, 1876. His kind treatment and comfort shall be a matter of special pride and solicitude on the part of "
        "every member of the 7th Cavalry, to the end that his life be preserved to the utmost limit. Wounded and scarred "
        "as he is, his very existence speaks in terms more eloquent than words.")


def words(text, at=0.0, speaker="Speaker 1", pause=0.5):
    out = []
    for w in text.split():
        long = 0.12 + 0.05 * len(w)
        out.append({"start": at, "end": at + long, "text": (" " if out else "") + w, "speaker": speaker})
        at += long + (pause if w[-1] in ".!?" else 0.15 if w[-1] in ",;" else 0.0)
    return out


class Captions(unittest.TestCase):
    def check(self, rows, chars, lines):
        for n, c in enumerate(rows):
            self.assertLessEqual(len(c["lines"]), lines)
            for line in c["lines"]:
                self.assertLessEqual(captions.width(line), chars, line)
            self.assertLess(c["start"], c["end"])
            if n + 1 < len(rows):
                self.assertLessEqual(c["end"], rows[n + 1]["start"] + 1e-9)

    def test_every_word_once_within_the_width_and_never_over_the_next(self):
        for chars, lines in ((42, 2), (26, 2), (42, 1), (20, 1), (15, 2)):
            rows = captions.build(words(TALK), chars, lines)
            self.check(rows, chars, lines)
            self.assertEqual(" ".join(" ".join(c["lines"]) for c in rows), TALK, (chars, lines))

    def test_captions_end_where_a_sentence_or_a_clause_ends(self):
        rows = captions.build(words(TALK))
        last = [c["lines"][-1] for c in rows]
        ends = [t for t in last if t[-1] in ",."]
        self.assertGreaterEqual(len(ends), len(last) - 2, last)
        for text in last:
            self.assertNotIn(text.split()[-1].lower(), ("the", "of", "a", "and", "to"))
        self.assertTrue(any(t.endswith("June 25, 1876.") for t in last), last)

    def test_a_new_speaker_gets_a_caption_of_their_own(self):
        rows = captions.build(words("Are you ready?") + words("Yes.", 2.0, "Speaker 2"))
        self.assertEqual([(c["speaker"], c["lines"]) for c in rows],
                         [("Speaker 1", ["Are you ready?"]), ("Speaker 2", ["Yes."])])

    def test_a_short_one_stays_up_long_enough_to_read(self):
        rows = captions.build(words("No.") + words("And that was all he said about it.", 5.0))
        self.assertGreaterEqual(rows[0]["end"] - rows[0]["start"], 1.0)

    def test_numbers_and_initials_end_no_sentence(self):
        self.assertEqual([captions.ends(w) for w in ("1.", "D.T.G.O.", "Mr.", "No.", "1876.", "limit.", "“Yes!”", "so,")],
                         [False, False, False, False, True, True, True, False])
        said = captions.sentences(words("Number Seven. 1. The Horse known as Comanche."))
        self.assertEqual([s["text"] for s in said], ["Number Seven.", "1. The Horse known as Comanche."])

    def test_japanese_has_no_spaces_and_wide_letters(self):
        text = "今日は撮影の準備について話します。次に編集の流れを見ていきましょう。"
        own = [{"start": n * 0.15, "end": (n + 1) * 0.15, "text": ch, "speaker": None} for n, ch in enumerate(text)]
        rows = captions.build(own)
        self.check(rows, 42, 2)
        self.assertEqual("".join("".join(c["lines"]) for c in rows), text)

    def test_a_word_longer_than_a_line_stays_whole(self):
        rows = captions.build(words("The only representative here"), 10, 2)
        self.assertIn("representative", [line for c in rows for line in c["lines"]])

    def test_nothing_starts_with_a_closing_sign(self):
        text = "撮影を始めます、準備はいいですか。はい、大丈夫です。では、行きましょう。"
        own = [{"start": n * 0.2, "end": (n + 1) * 0.2, "text": ch, "speaker": None} for n, ch in enumerate(text)]
        for chars in (12, 16, 24):
            for c in captions.build(own, chars):
                for line in c["lines"]:
                    self.assertNotIn(line[0], "。、", c["lines"])

    def test_silences_and_empty_speech(self):
        self.assertEqual(captions.build([]), [])
        self.assertEqual(captions.build([{"start": 0, "end": 1, "text": "(...)"}]), [])

    def test_an_srt_lands_on_the_same_frames_at_every_rate(self):
        for fps in (24000 / 1001.0, 24, 25, 30000 / 1001.0, 50, 60000 / 1001.0):
            rows = captions.in_frames(captions.build(words(TALK, 3000.0)), fps)
            blocks = [b.split("\n") for b in captions.srt(rows, fps).strip().split("\n\n")]
            got = [tuple(fake.Pool._frame(t, fps) for t in b[1].split(" --> ")) for b in blocks]
            self.assertEqual(got, [(c["start_frame"], c["end_frame"]) for c in rows], fps)

    def test_captions_shorter_than_a_frame_still_follow_each_other(self):
        rows = captions.in_frames([{"start": 1.0, "end": 1.001, "lines": ["a"]}, {"start": 1.002, "end": 1.003, "lines": ["b"]}], 25)
        self.assertEqual([(c["start_frame"], c["end_frame"]) for c in rows], [(25, 26), (26, 27)])


class Spoken(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="nolgia-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"NOLGIA_IMPORT_DIR": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        self.line.put(fake.Recording("talk.wav", 60, picture=False), 0, 1, 1)
        self.line.put(fake.Recording("Bright song.wav", 60, picture=False), 0, 1, 2)
        self.film.said = [("Speaker 1", [(w["start"] + 2, w["end"] + 2, w["text"]) for w in words(TALK)])]

    def captions_on(self, track):
        return [(i.start - self.line.start, i.end - self.line.start) for i in self.line.tracks["subtitle"][track - 1]]


class Transcript(Spoken):
    def test_words_in_the_time_of_the_timeline_without_the_music(self):
        rows = self.line.rows()
        out = self.do("transcribe", words=True)
        self.assertEqual((out["language"], out["speakers"], out["words_heard"]), ("en", ["Speaker 1"], len(TALK.split())))
        self.assertEqual(out["sentences"][0]["start_frame"], 50)
        self.assertTrue(out["sentences"][0]["text"].endswith("June 25, 1876."))
        self.assertEqual(" ".join(w["text"] for w in out["words"]), TALK)
        self.assertEqual(self.film.heard, [[1]])        # the song's track was off, on the copy only
        self.assertTrue(self.line.GetIsTrackEnabled("audio", 2))
        self.assertEqual((self.line.rows(), self.names()), (rows, ["Shoot"]))
        self.assertIsNone(self.line.media)              # the person's own transcript was not touched
        self.assertIn("A2", out["notes"][0])

    def test_a_long_list_of_words_is_cut_short_and_says_where(self):
        whole = self.do("transcribe", words=True)
        with mock.patch("nolgia_resolve.speech.ROOM", 3000):
            out = self.do("transcribe", words=True)
        self.assertEqual(out["sentences"], whole["sentences"])
        self.assertEqual(out["words"], whole["words"][:len(out["words"])])
        self.assertLess(len(out["words"]), len(whole["words"]))
        self.assertEqual(out["words_heard"], whole["words_heard"])
        self.assertIn("The words listed here stop at 0:00:", out["notes"][0])

    def test_the_music_is_off_also_when_another_timeline_was_opened_meanwhile(self):
        other = fake.Line(self.film, "Other")
        self.film.timelines.append(other)
        real = fake.Line.DuplicateTimeline

        def duplicate(line, name):
            copy = real(line, name)
            self.film.current = other
            return copy

        with mock.patch.object(fake.Line, "DuplicateTimeline", duplicate):
            self.do("transcribe", timeline="Shoot")
        self.assertEqual(self.film.heard, [[1]])

    def test_every_track_when_asked(self):
        self.do("transcribe", leave_tracks=[])
        self.assertEqual(self.film.heard, [[1, 2]])

    def test_a_language_is_put_back_afterwards(self):
        out = self.do("transcribe", language="es")
        self.assertEqual((out["language"], self.film.settings["transcriptionLanguage"]), ("es", ""))
        with self.assertRaisesRegex(CommandError, "does not transcribe the language xx"):
            self.do("transcribe", language="xx")
        self.assertEqual(self.names(), ["Shoot"])

    def test_what_goes_wrong_is_said_and_tidied(self):
        for change, text in (({"speech_starts": False}, "did not start its speech to text"),
                             ({"speech_ends": "Failed"}, "did not finish the transcript"),
                             ({"speech_ends": "Cancelled"}, "was cancelled in DaVinci Resolve. Nothing was changed")):
            with self.subTest(text), mock.patch.multiple(self.film, **change):
                with self.assertRaisesRegex(CommandError, text):
                    self.do("transcribe")
            self.assertEqual(self.names(), ["Shoot"])
        self.film.speech_takes = 10 ** 6
        with self.assertRaisesRegex(CommandError, "took longer than this command may take"):
            self.do("transcribe", timeout=5)
        self.assertEqual(self.names(), ["Shoot"])

    def test_an_older_resolve_gets_a_plain_sentence(self):
        with mock.patch.object(fake.Spoken, "GetTranscription", None):
            with self.assertRaisesRegex(CommandError, "A transcript needs DaVinci Resolve Studio 21.1.1 or later"):
                self.do("transcribe")
        self.assertEqual(self.names(), ["Shoot"])

    def test_a_silent_timeline(self):
        self.line.off.add(("audio", 1))
        with self.assertRaisesRegex(CommandError, "Nothing is heard on Shoot"):
            self.do("transcribe")
        self.line.off.clear()
        self.film.said = []
        self.assertEqual(self.do("transcribe")["sentences"], [])
        with self.assertRaisesRegex(CommandError, "heard no words on Shoot"):
            self.do("subtitles")
        self.assertEqual(self.line.GetTrackCount("subtitle"), 0)


class LongTalk(unittest.TestCase):
    def answer(self, hours):
        from nolgia_resolve import speech
        n = int(hours * 60 * 150)
        words = [dict(speech._span(i * 0.4, i * 0.4 + 0.3, 25.0), text="<word>") for i in range(n)]
        said = [dict(speech._span(i * 5.6, i * 5.6 + 5, 25.0), speaker="Speaker 1", text="w\u00f6rd & " * 14) for i in range(n // 14)]
        out = {"timeline": "long", "words_heard": n, "sentences": said, "words": words}
        return speech, out, n

    def test_an_answer_that_fits_stays_whole(self):
        speech, out, n = self.answer(0.25)
        self.assertEqual(speech.fit(out, ("words", "sentences")), [])
        self.assertEqual(len(out["words"]), n)

    def test_three_hours_of_words_still_reach_nolgia_with_every_sentence(self):
        from nolgia_resolve.core import commands
        speech, out, n = self.answer(3)
        sentences = len(out["sentences"])
        self.assertEqual(commands.result_body(True, out)["status"], "failed", "the list is too large as it is")
        notes = speech.fit(out, ("words", "sentences"))
        self.assertEqual(commands.result_body(True, dict(out, notes=notes))["status"], "succeeded")
        self.assertEqual(len(out["sentences"]), sentences)
        self.assertGreater(len(out["words"]), 1000)
        stop = int(out["words"][-1]["end_seconds"])
        self.assertEqual(notes, ["The words listed here stop at 0:%02d:%02d, because the whole list is too large to send." % (stop // 60, stop % 60)])

    def test_a_whole_day_shortens_the_sentences_too(self):
        from nolgia_resolve.core import commands
        speech, out, n = self.answer(24)
        notes = speech.fit(out, ("words", "sentences"))
        self.assertEqual((len(notes), out["words"]), (2, []))
        self.assertEqual(commands.result_body(True, dict(out, notes=notes))["status"], "succeeded")
        self.assertGreater(len(out["sentences"]), 1000)


class Subtitles(Spoken):
    def test_a_track_of_captions_where_they_were_said(self):
        rows = self.line.rows()
        out = self.do("subtitles")
        self.assertEqual((out["changed"], out["track"], out["language"]), (True, "NOLGIA subtitles", "en"))
        self.assertEqual(self.captions_on(1), [(c["start_frame"], c["end_frame"]) for c in out["lines"]])
        self.assertEqual(self.captions_on(1)[0][0], 50)
        self.assertEqual([r for r in self.line.rows() if r[0][0] != "S"], rows)
        self.assertEqual(self.names(), ["Shoot"])
        self.assertTrue(os.path.isfile(out["srt_path"]))
        self.assertTrue(self.ops.changed)

    def test_a_second_language_beside_the_first(self):
        self.do("subtitles")
        first = self.captions_on(1)
        out = self.do("subtitles", captions=[{"start_seconds": 2, "end_seconds": 4.5, "text": "El caballo llamado Comanche,"},
                                             {"start_seconds": 4.5, "end_seconds": 9, "text": "el único\nque vive."}])
        self.assertEqual((out["track"], self.captions_on(1)), ("NOLGIA subtitles 2", first))
        self.assertEqual(self.captions_on(2), [(50, 112), (112, 225)])
        self.assertEqual([i.name for i in self.line.tracks["subtitle"][1]], ["El caballo llamado Comanche,", "el único\u2028que vive."])
        self.assertEqual([self.line.GetIsTrackEnabled("subtitle", n) for n in (1, 2)], [False, True])
        self.assertIn("one subtitle track at a time", out["notes"][0])
        self.assertEqual(len(self.film.heard), 1)       # nothing was transcribed for the given ones

    def test_a_locked_track_stays_as_it_is(self):
        self.do("subtitles")
        first = self.captions_on(1)
        self.line.locked.add(("subtitle", 1))
        self.assertEqual(self.do("subtitles")["track"], "NOLGIA subtitles 2")
        self.assertEqual((self.captions_on(1), self.captions_on(2)), (first, first))

    def test_an_empty_track_is_used(self):
        self.line.AddTrack("subtitle")
        self.do("subtitles")
        self.assertEqual(self.line.GetTrackCount("subtitle"), 1)

    def test_a_failure_takes_only_its_own_captions_away(self):
        self.do("subtitles")
        rows, real = self.line.rows(), fake.Line.MoveItems
        fake.Line.MoveItems = lambda *args: False
        try:
            with self.assertRaisesRegex(CommandError, "did not put the captions in their places"):
                self.do("subtitles", captions=[{"start_seconds": 2, "end_seconds": 3, "text": "Hola"}])
        finally:
            fake.Line.MoveItems = real
        self.assertEqual((self.line.rows(), self.line.GetTrackCount("subtitle")), (rows, 1))
        self.assertTrue(self.line.GetIsTrackEnabled("subtitle", 1))

    def test_a_failure_leaves_an_empty_track_empty(self):
        self.line.AddTrack("subtitle")
        with mock.patch.object(fake.Line, "MoveItems", lambda *args: False):
            with self.assertRaises(CommandError):
                self.do("subtitles", captions=[{"start_seconds": 2, "end_seconds": 3, "text": "Hola"}])
        self.assertEqual(self.line.tracks["subtitle"], [[]])

    def test_an_older_resolve_gets_a_plain_sentence_before_it_listens(self):
        self.line.MoveItems = None
        with self.assertRaisesRegex(CommandError, "Subtitles need DaVinci Resolve Studio 21.1.2 or later; this is"):
            self.do("subtitles")
        self.assertEqual((self.film.heard, self.names()), ([], ["Shoot"]))

    def test_a_tall_picture_gets_short_lines(self):
        self.line.width, self.line.height = 1080, 1920
        for row in self.do("subtitles")["lines"]:
            for text in row["text"].split("\n"):
                self.assertLessEqual(len(text), captions.NARROW_LINE_CHARS)

    def test_captions_after_the_end_are_refused_before_anything_changes(self):
        with self.assertRaisesRegex(CommandError, "Caption 1 starts at 90.0 s, after the end"):
            self.do("subtitles", captions=[{"start_seconds": 90, "end_seconds": 91, "text": "Late"}])
        self.assertEqual(self.line.GetTrackCount("subtitle"), 0)


class SceneCuts(Base):
    def setUp(self):
        super().setUp()
        self.line.put(fake.Recording("film.mp4", 12, sound=False), 30)
        self.line.cuts = [80, 110, 195]

    def test_find_lists_the_cuts_and_changes_nothing(self):
        rows = self.line.rows()
        out = self.do("scene_cuts")
        self.assertEqual(([c["frame"] for c in out["at"]], out["shots"], out["changed"]), ([80, 110, 195], 4, False))
        self.assertEqual(out["at"][0], {"frame": 80, "seconds": 3.2, "timecode": "01:00:03:05", "track": "V1"})
        self.assertEqual((self.line.rows(), self.names()), (rows, ["Shoot"]))
        self.assertIs(self.film.current, self.line)

    def test_cut_keeps_the_copy(self):
        rows = self.line.rows()
        out = self.do("scene_cuts", action="cut")
        self.assertEqual((out["copy"], self.film.current.name), ("Shoot scene cuts", "Shoot scene cuts"))
        self.assertEqual([r[2:] for r in self.film.current.rows()], [(30, 80), (80, 110), (110, 195), (195, 330)])
        self.assertEqual(self.line.rows(), rows)

    def test_no_cuts_keep_no_copy(self):
        self.line.cuts = []
        out = self.do("scene_cuts", action="cut")
        self.assertEqual((out["changed"], out["cuts"], self.names()), (False, 0, ["Shoot"]))

    def test_stopped_slow_or_wrong(self):
        self.film.cut_ends = "Cancelled"
        with self.assertRaisesRegex(CommandError, "was stopped in DaVinci Resolve"):
            self.do("scene_cuts")
        self.film.cut_ends = "Complete"
        with mock.patch.object(fake.Line, "cut_now", lambda line: line.tracks["video"][0].pop()):
            with self.assertRaisesRegex(CommandError, "do not fill the same frames"):
                self.do("scene_cuts", action="cut")
        with mock.patch.object(fake.Film, "GetDetectSceneCutsStatus",
                               lambda film: {"JobStatus": "Running", "CompletionPercentage": 40}):
            with self.assertRaisesRegex(CommandError, "is at 40%"):
                self.do("scene_cuts", timeout=5)
        self.assertEqual(self.names(), ["Shoot"])
        self.line.tracks["video"] = [[]]
        with self.assertRaisesRegex(CommandError, "There is no video on Shoot"):
            self.do("scene_cuts")
        self.line.DetectSceneCuts = None
        with self.assertRaisesRegex(CommandError, "needs DaVinci Resolve Studio 21.1.1 or later"):
            self.do("scene_cuts")


class Arguments(unittest.TestCase):
    def test_what_is_refused(self):
        for kind, bad in (("transcribe", {"language": "e"}), ("transcribe", {"language": "../x"}), ("scene_cuts", {"action": "sync"}),
                          ("subtitles", {"chars": 5}), ("subtitles", {"lines": 3}), ("subtitles", {"captions": []}),
                          ("subtitles", {"captions": [{"start_seconds": 2, "end_seconds": 1, "text": "a"}]}),
                          ("subtitles", {"captions": [{"start_seconds": True, "end_seconds": 2, "text": "a"}]}),
                          ("subtitles", {"captions": [{"start_seconds": 1, "end_seconds": 2, "text": " "}]})):
            with self.subTest(kind, bad=bad), self.assertRaises(CommandError):
                validate(kind, bad)
        self.assertEqual(validate("transcribe", {"language": "pt-BR"})["language"], "pt-BR")

    def test_each_new_kind_has_its_words_in_the_window(self):
        for kind in ("sync", "transcribe", "subtitles", "scene_cuts"):
            self.assertIn(kind, CAPABILITIES)
            for table in (progress.ASKS, progress.DOING, progress.DONE, progress.NAMES):
                self.assertIn(kind, table)


if __name__ == "__main__":
    unittest.main()
