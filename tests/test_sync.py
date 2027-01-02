# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Cameras and recorders lined up by their sound (the `sync` command,
NOL-3311), against a stand-in Resolve with the real one's traps."""

import unittest

import support  # noqa: F401
import fake_sound as fake

from nolgia_resolve import lineup, syncing
from nolgia_resolve import ops as ops_module
from nolgia_resolve.core.commands import Command, CommandError, validate


class Base(unittest.TestCase):
    def setUp(self):
        self.app, self.film, self.line = fake.studio()
        self.ops = ops_module.Ops(self.app)
        self.waits = []

    def command(self, kind, args, timeout=120):
        cmd = Command({"id": "c", "kind": kind, "args": args, "timeout_seconds": timeout})
        cmd.args = validate(kind, args)
        return cmd

    def do(self, kind, timeout=120, **args):
        cmd = self.command(kind, args, timeout)
        finish = ops_module.Finisher(self.ops, None, on_main=lambda fn: fn(), sleep=self.waits.append)
        return finish(cmd, getattr(self.ops, "do_" + kind)(cmd.args, None, cmd))

    def names(self):
        return [t.name for t in self.film.timelines]

    def shoot(self):
        """A recorder and two cameras, none where it belongs, and a stranger."""
        self.rec = fake.Recording("rec.wav", 120, "talk", 0, picture=False)
        self.cam_a = fake.Recording("camA.mov", 60, "talk", 7.32)
        self.cam_b = fake.Recording("camB.mov", 60, "talk", 23.84)
        self.other = fake.Recording("camX.mov", 30)
        self.line.put(self.cam_a, 0, 1, 1)
        self.line.put(self.other, 4000, 1, 1)
        self.line.put(self.cam_b, 40, 2, 2)
        self.line.put(self.rec, 0, 1, 3)

    def status(self, out):
        return dict((c["name"], c["status"]) for c in out["clips"])


class Sync(Base):
    def test_find_says_where_they_go_and_changes_nothing(self):
        self.shoot()
        self.line.playhead = self.line.start + 77
        rows, folder = self.line.rows(), self.film.pool.current
        out = self.do("sync")
        self.assertEqual((out["changed"], out["synced"], out["reference"]), (False, 2, "rec.wav"))
        self.assertEqual(self.status(out), {"camA.mov": "synced", "camB.mov": "synced", "camX.mov": "not_found",
                                            "rec.wav": "reference"})
        moved = dict((c["name"], c.get("moved_seconds")) for c in out["clips"])
        self.assertEqual((moved["camA.mov"], moved["camB.mov"]), (7.32, 22.24))
        self.assertEqual((self.line.rows(), self.names()), (rows, ["Shoot"]))
        self.assertIs(self.film.current, self.line)
        self.assertEqual(self.line.playhead, self.line.start + 77)
        self.assertIs(self.film.pool.current, folder)
        self.assertFalse(self.ops.changed)

    def test_the_playhead_goes_back_when_resolve_moves_it(self):
        self.shoot()
        self.line.playhead = self.line.start + 77
        real = fake.Film.SetCurrentTimeline

        def moves(film, line):
            line.playhead = line.start
            return real(film, line)

        fake.Film.SetCurrentTimeline = moves
        try:
            self.do("sync")
        finally:
            fake.Film.SetCurrentTimeline = real
        self.assertEqual(self.line.playhead, self.line.start + 77)

    def test_sync_puts_them_in_place_on_a_copy(self):
        self.shoot()
        rows = self.line.rows()
        out = self.do("sync", action="sync")
        self.assertEqual((out["changed"], out["copy"]), (True, "Shoot synced"))
        self.assertEqual(self.line.rows(), rows)
        copy = self.film.current
        self.assertEqual(copy.name, "Shoot synced")
        self.assertEqual(self.names(), ["Shoot", "Shoot synced"])
        self.assertEqual(copy.rows(), sorted([
            ("A1", "camA.mov", 183, 1683), ("V1", "camA.mov", 183, 1683), ("A1", "camX.mov", 4000, 4750),
            ("V1", "camX.mov", 4000, 4750), ("A2", "camB.mov", 596, 2096), ("V2", "camB.mov", 596, 2096),
            ("A3", "rec.wav", 0, 3000)]))
        for item in copy.tracks["video"][0]:
            self.assertEqual([i.name for i in item.GetLinkedItems()], [item.name])
        self.assertTrue(self.ops.changed)

    def test_a_second_sync_moves_nothing_and_gets_a_name_of_its_own(self):
        self.shoot()
        self.do("sync", action="sync")
        rows = self.film.current.rows()
        out = self.do("sync", action="sync")
        self.assertEqual(self.film.current.rows(), rows)
        self.assertEqual(out["copy"], "Shoot synced synced")
        self.film.current = self.line
        self.assertEqual(self.do("sync", action="sync")["copy"], "Shoot synced 2")

    def test_a_taken_place_means_another_track_and_no_clip_is_cut(self):
        rec = fake.Recording("rec.wav", 120, "talk", 0, picture=False)
        one, two = fake.Recording("one.mov", 60, "talk", 5), fake.Recording("two.mov", 60, "talk", 30)
        self.line.put(one, 0, 1, 1)
        self.line.put(two, 1600, 1, 1)
        self.line.put(rec, 0, 1, 2)
        out = self.do("sync", action="sync")
        self.assertEqual(self.film.current.rows(), sorted([
            ("V1", "one.mov", 125, 1625), ("A1", "one.mov", 125, 1625), ("V2", "two.mov", 750, 2250),
            ("A3", "two.mov", 750, 2250), ("A2", "rec.wav", 0, 3000)]))
        self.assertEqual([c.get("to_tracks") for c in out["clips"] if c["name"] == "two.mov"], [["V2", "A3"]])

    def test_everything_moves_right_when_one_would_start_too_early(self):
        rec = fake.Recording("rec.wav", 120, "talk", 10, picture=False)
        cam = fake.Recording("cam.mov", 60, "talk", 0)
        self.line.put(rec, 0, 1, 2)
        self.line.put(cam, 500, 1, 1)
        self.line.locked.add(("audio", 2))
        out = self.do("sync", action="sync")
        self.assertEqual(self.film.current.rows(), [("A1", "cam.mov", 0, 1500), ("A2", "rec.wav", 250, 3250),
                                                    ("V1", "cam.mov", 0, 1500)])
        self.assertIn(("audio", 2), self.film.current.locked)   # locked again
        self.assertTrue(any("10.0 s to the right" in n for n in out["notes"]))
        self.assertEqual(self.status(out)["rec.wav"], "reference")
        self.assertFalse(any("locked" in n for n in out["notes"]))

    def test_the_longest_recording_lies_lowest_whatever_the_order_on_the_timeline(self):
        self.shoot()
        seen = []
        real = fake.Line.AutoAlignClips

        def spy(line, items, options):
            seen.append(min(items, key=lambda i: i.track).name)
            return real(line, items, options)

        fake.Line.AutoAlignClips = spy
        try:
            self.do("sync")
        finally:
            fake.Line.AutoAlignClips = real
        self.assertEqual(seen[0], "rec.wav")

    def test_an_answer_that_moves_the_reference_is_not_trusted(self):
        self.shoot()
        real = fake.Line.AutoAlignClips

        def wrong(line, items, options):
            min(items, key=lambda i: i.track).start -= 50
            return True

        fake.Line.AutoAlignClips = wrong
        try:
            with self.assertRaisesRegex(CommandError, "does not trust its answer. Nothing was changed"):
                self.do("sync")
        finally:
            fake.Line.AutoAlignClips = real
        self.assertEqual(self.names(), ["Shoot"])

    def test_two_scenes_each_against_their_own(self):
        for n, (scene, at) in enumerate((("one", 0), ("two", 6000))):
            self.line.put(fake.Recording("%s_rec.wav" % scene, 90 - n, scene, 0, picture=False), at, 1, 2)
            self.line.put(fake.Recording("%s_wide.mov" % scene, 40, scene, 12), at + 10, 1, 1)
        out = self.do("sync", action="sync")
        rows = dict((r[1], r[2]) for r in self.film.current.rows() if r[0][0] == "V" or "rec" in r[1])
        self.assertEqual(rows, {"one_rec.wav": 0, "one_wide.mov": 300, "two_rec.wav": 6000, "two_wide.mov": 6300})
        self.assertEqual(sorted(c["scene"] for c in out["clips"]), [1, 1, 2, 2])
        self.assertIn("There are 2 scenes here that share no sound", out["notes"][0])

    def test_what_is_left_alone_and_why(self):
        self.shoot()
        drone = fake.Recording("drone.mp4", 12, sound=False)
        self.line.put(drone, 5000)
        slow = self.line.put(fake.Recording("slow.mov", 20, "talk", 40), 6000)
        for item in slow:
            item.speed = 50.0
        muted = self.line.put(fake.Recording("muted.mov", 20), 7000)
        muted[1].on = False
        self.line.put(fake.Recording("blip.mov", 1.5, "talk", 50), 8000)
        locked = self.line.put(fake.Recording("fixed.mov", 20, "talk", 60), 0, 3, 4)
        self.assertEqual(len(locked), 2)
        self.line.locked.add(("video", 3))
        out = self.do("sync", action="sync")
        got = self.status(out)
        self.assertEqual([got[n] for n in ("drone.mp4", "slow.mov", "muted.mov", "blip.mov")],
                         ["no_sound", "speed", "off", "short"])
        # A locked clip that was heard is where the others go.
        self.assertEqual((got["fixed.mov"], out["reference"]), ("reference", "fixed.mov"))
        rows = dict((r[1], r[2]) for r in self.film.current.rows() if r[0][0] == "V")
        self.assertEqual(rows["camA.mov"] - rows["fixed.mov"], int(round((7.32 - 60) * 25)))

    def test_music_stays_and_a_song_people_performed_to_is_marked_to_check(self):
        song = fake.Recording("Night song.wav", 170, "song", 0, picture=False)
        self.line.put(fake.Recording("take1.mov", 40, "song", 30), 0, 1, 1)
        self.line.put(fake.Recording("take2.mov", 30, "song", 90), 1100, 1, 1)
        self.line.put(song, 0, 1, 2)
        out = self.do("sync")
        self.assertEqual(out["synced"], 0)
        self.assertTrue(any("send leave_tracks without it" in n for n in out["notes"]))
        out = self.do("sync", leave_tracks=[])
        self.assertEqual(self.status(out), {"take1.mov": "check", "take2.mov": "check", "Night song.wav": "reference"})
        self.assertTrue(any("A chorus comes more than once" in n for n in out["notes"]))

    def test_two_comparisons_that_do_not_agree_are_marked_to_check(self):
        self.shoot()
        real = fake.Line.AutoAlignClips

        def moody(line, items, options):
            out = real(line, items, options)
            if len(items) == 2:
                max(items, key=lambda i: i.track).start += 200
            return out

        fake.Line.AutoAlignClips = moody
        try:
            out = self.do("sync")
        finally:
            fake.Line.AutoAlignClips = real
        self.assertEqual(sorted(self.status(out).values()), ["check", "not_found", "reference", "synced"])
        self.assertTrue(any("two comparisons did not agree" in n for n in out["notes"]))

    def test_long_recordings_get_a_word_about_their_clocks(self):
        self.line.put(fake.Recording("rec.wav", 3500, "talk", 0, picture=False), 0, 1, 2)
        self.line.put(fake.Recording("cam.mov", 300, "talk", 100), 0, 1, 1)
        notes = self.do("sync")["notes"]
        self.assertTrue(any("Long recordings: rec.wav." in n for n in notes), notes)

    def test_pieces_of_one_recording_go_back_to_their_own_times(self):
        rec = fake.Recording("rec.wav", 120, "talk", 0, picture=False)
        cam = fake.Recording("cam.mov", 60, "talk", 20)
        self.line.put(rec, 0, 1, 2)
        self.line.put(cam, 0, 1, 1, first=4, last=20)
        self.line.put(cam, 400, 1, 1, first=28, last=48)
        out = self.do("sync", action="sync")
        self.assertEqual([r[2] for r in self.film.current.rows() if r[0] == "V1"], [600, 1200])
        self.assertTrue(any("Already cut into pieces: cam.mov" in n for n in out["notes"]))

    def test_a_move_that_fails_leaves_nothing_behind(self):
        self.shoot()
        rows = self.line.rows()
        self.film.fail_on_copies = "MoveItems"
        with self.assertRaisesRegex(CommandError, "NOLGIA removed its copy, and Shoot is as it was"):
            self.do("sync", action="sync")
        self.assertEqual((self.names(), self.line.rows()), (["Shoot"], rows))
        self.assertIs(self.film.current, self.line)

    def test_a_clip_that_did_not_land_right_is_noticed(self):
        self.shoot()
        real = fake.Line.MoveItems

        def short(line, items, where, *args):
            ok = real(line, items, where, *args)
            if line.name == "Shoot synced" and where["startFrame"] == line.start + 183:
                items[0].end -= 1
            return ok

        fake.Line.MoveItems = short
        try:
            with self.assertRaisesRegex(CommandError, "camA.mov is on V1 from frame 183 to 1682, not on V1"):
                self.do("sync", action="sync")
        finally:
            fake.Line.MoveItems = real
        self.assertEqual(self.names(), ["Shoot"])

    def test_closing_the_window_halfway_removes_the_scratch_timeline(self):
        self.shoot()
        cmd = self.command("sync", {"action": "sync"})
        steps = self.ops.do_sync(cmd.args, None, cmd)["_steps"]
        self.ops.active_steps = steps
        next(steps)
        self.assertEqual(len(self.names()), 2)
        self.ops.abandon_steps()
        self.assertEqual(self.names(), ["Shoot"])
        self.assertIs(self.film.current, self.line)
        self.ops.abandon_steps()    # a second time does nothing

    def test_a_command_that_lost_the_main_thread_is_tidied_up_later(self):
        self.shoot()
        cmd = self.command("sync", {"action": "find"})
        turns = []

        def on_main(fn):
            turns.append(fn)
            if len(turns) > 3:
                raise CommandError("DaVinci Resolve did not answer in time.")
            return fn()

        finish = ops_module.Finisher(self.ops, None, on_main=on_main, sleep=self.waits.append)
        with self.assertRaisesRegex(CommandError, "did not answer in time"):
            finish(cmd, self.ops.do_sync(cmd.args, None, cmd))
        self.assertEqual(len(self.names()), 2)
        self.assertTrue(self.do("sync")["synced"])      # the next command clears it first
        self.assertEqual(self.names(), ["Shoot"])
        self.assertIsNone(self.ops.active_steps)

    def test_an_older_resolve_gets_a_plain_sentence(self):
        self.shoot()
        self.line.MoveItems = None
        self.app.version = "20.3.1"
        with self.assertRaisesRegex(CommandError, "Sync needs DaVinci Resolve Studio 21.1.2 or later; this is .*Nothing"):
            self.do("sync")
        self.assertEqual(self.names(), ["Shoot"])

    def test_one_camera_alone_is_nothing_to_sync(self):
        self.line.put(fake.Recording("cam.mov", 60, "talk", 0), 0)
        with self.assertRaisesRegex(CommandError, "at least two cameras or recorders with sound on Shoot"):
            self.do("sync")
        with self.assertRaisesRegex(CommandError, "no track A7"):
            self.do("sync", leave_tracks=["A7"])

    def test_strangers_are_said_to_be_strangers(self):
        self.line.put(fake.Recording("a.mov", 60), 0, 1, 1)
        self.line.put(fake.Recording("b.mov", 50), 0, 2, 2)
        out = self.do("sync", action="sync")
        self.assertFalse(out["changed"])
        self.assertIn("nothing to sync", out["say"])
        self.assertEqual(self.names(), ["Shoot"])


class Rules(unittest.TestCase):
    def test_music_tracks_by_their_names(self):
        def track(name, *clips):
            return {"track": "A2", "name": name, "clip_names": list(clips)}

        for name in ("Music", "SFX 1", "Room tone", "music bed"):
            self.assertTrue(lineup.plays_under(track(name, "x.wav")), name)
        for name in ("Audio 2", "Lav mic", "FX3 camera", "Interview"):
            self.assertFalse(lineup.plays_under(track(name, "x.wav")), name)
        self.assertTrue(lineup.plays_under(track("Audio 2", "Bright_song.wav")))
        self.assertFalse(lineup.plays_under(track("Audio 2", "Jay Song interview.wav")))

    def test_numbered_cameras_are_not_takes_of_one(self):
        def group(name):
            return {"name": name, "scene": 0, "shift": 0.0, "from": 0, "to": 500}

        for names, same in ((("C0012.mp4", "C0015.mp4"), True), (("cam1.mp4", "cam2.mp4"), False),
                            (("Camera 1.mov", "Camera 2.mov"), False), (("rv_cam1.mp4", "rv_cam3.mp4"), False),
                            (("cam1_0012.mp4", "cam1_0015.mp4"), True), (("A001.mov", "B001.mov"), False)):
            self.assertEqual(bool(lineup.same_camera([group(n) for n in names], 25)), same, names)

    def test_half_a_frame_rounds_the_same_way_every_time(self):
        clips = [{"id": str(n), "track": "V%d" % (n + 1), "name": "c", "start": 0, "end": 100, "in": 0.0, "links": []}
                 for n in range(2)]
        groups = [{"clips": [n], "item": str(n), "origin": 0.0, "from": 0, "to": 100, "picture": True, "scene": 0,
                   "shift": shift} for n, shift in enumerate((0.0, 9.98 * 25))]
        groups[0]["reference"] = True
        self.assertEqual(lineup.layout(clips, groups)["places"][1], ("V2", 250))
        del groups[0]["reference"]      # the same for the only camera of a scene
        groups[0]["scene"] = 1
        self.assertEqual(lineup.layout(clips, groups)["places"][1], ("V2", 250))

    def test_exact_rates(self):
        self.assertAlmostEqual(syncing.real_fps(23.976), 24000 / 1001.0)
        self.assertAlmostEqual(syncing.real_fps(29.97), 30000 / 1001.0)
        self.assertEqual((syncing.real_fps(25.0), syncing.real_fps(24)), (25.0, 24.0))


class Words(unittest.TestCase):
    def test_validate(self):
        self.assertEqual(validate("sync", {}), {"timeline": None, "action": "find", "leave_tracks": None})
        self.assertEqual(validate("sync", {"action": "sync", "leave_tracks": ["A04", "V2"]})["leave_tracks"], ["A4", "V2"])
        for bad in ({"action": "do"}, {"leave_tracks": ["B2"]}, {"leave_tracks": "A2"}, {"leave_tracks": ["A0"]}):
            with self.assertRaises(CommandError):
                validate("sync", bad)


if __name__ == "__main__":
    unittest.main()
