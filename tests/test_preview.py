# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The look preview on the person's own clip, and pictures that follow the Strength dial (NOL-2861)."""

import os
import re
import unittest

import support  # noqa: F401
from test_grading import FakeItem, FakeOps
from test_thumbs import Folder, Panel, picture_pixels, run_ticks

from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import lattice, looks, thumbs


def run_preview(window, limit=20000):
    for _ in range(limit):
        window.tick()
        if not window.preview.painter.busy:
            return
    raise AssertionError("the preview never finished")


def shown(label):
    """The file a preview label shows, from its <img src>."""
    found = re.search(r'<img src="([^"]+)"', label.Text)
    return found.group(1) if found else None


def pick(window, name):
    tree = window.items["Looks"]
    tree.__dict__["current"] = next(i for i, row in enumerate(tree.rows) if row.Text[1] == name)
    window.win.fire("Looks", "CurrentItemChanged")


def dial(window, value):
    window.items["Strength"].Value = value
    window.win.fire("Strength", "ValueChanged")


class PreviewTest(Folder):
    def window_on_clips(self):
        from nolgia_resolve.gradewin import GradeWindow
        self.items = [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0),
                      FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.0, 1.0), 0.5)]
        self.ops = FakeOps(os.path.join(self.dir, "luts"), self.items)
        self.ops.tl.tc = "01:00:02:10"  # clip 2
        window = GradeWindow(Panel(self.ops))
        window.show()
        run_ticks(window)
        return window

    def test_preview_on_this_clip_follows_the_pick_and_the_dial(self):
        from nolgia_resolve.previewwin import SIZE
        window = self.window_on_clips()
        print_look = looks.BY_SLUG["kodak-2383-print"]
        pick(window, print_look.name)  # no preview yet: nothing happens
        dial(window, 30)
        window.win.fire("PreviewClip")
        preview = window.preview
        self.assertTrue(preview.visible)
        run_preview(window)
        frame = preview.frame
        self.assertEqual((frame.source["clip"], frame.source["name"], frame.source["timecode"]),
                         (2, "B_SLOG3.mov", "01:00:02:10"))
        self.assertEqual(frame.size, (64, 36))  # the fake's still is 64 x 36: never made larger
        line = preview.items["PreviewLine"].Text
        self.assertIn("clip 2, B_SLOG3.mov, at 01:00:02:10, read as Sony S-Log3", line)
        self.assertIn("nothing in the project changes", line)
        before, after = shown(preview.items["Before"]), shown(preview.items["After"])
        self.assertIn("Without a look", preview.items["Before"].Text)
        self.assertIn("%s at 30%%" % print_look.name, preview.items["After"].Text)
        self.assertEqual(picture_pixels(before)[:2], SIZE)
        source = thumbs.look_source(print_look)
        # the frame in its code values, taken in by CST IN: NOLGIA's DCTL math while Resolve's own is not read
        self.assertIn("It is approximate", line)
        frame = thumbs.converted(frame, lattice.Convert("dctl-in:slog3", C.camera_to_dwg("slog3")))
        expected = thumbs.framed(thumbs.picture(frame, source, 0.3), SIZE, 1)
        self.assertEqual(picture_pixels(after)[2],
                         [tuple(r[3 * x:3 * x + 3]) for r in expected.rows for x in range(expected.width)])
        nolook = thumbs.framed(thumbs.picture(frame, thumbs.NoLook()), SIZE, 1)
        self.assertEqual(picture_pixels(before)[2],
                         [tuple(r[3 * x:3 * x + 3]) for r in nolook.rows for x in range(nolook.width)])
        # the dial moves: the look at the new strength
        dial(window, 60)
        run_preview(window)
        self.assertIn("%s at 60%%" % print_look.name, preview.items["After"].Text)
        self.assertNotEqual(shown(preview.items["After"]), after)
        self.assertEqual(shown(preview.items["Before"]), before)
        # another look is picked
        teal = looks.BY_SLUG["teal-orange"]
        pick(window, teal.name)
        run_preview(window)
        self.assertIn("%s at 60%%" % teal.name, preview.items["After"].Text)
        # a row with no picture
        from nolgia_resolve.grading import userluts
        pick(window, userluts.OFFICIAL[0]["name"])
        self.assertIn("Pick a look or a LUT", preview.items["After"].Text)
        # nothing in the project changed: no version, no node; only the frames were exported
        for item in self.items:
            self.assertEqual((item.versions, item.nodes), (["Version 1"], []))
            self.assertEqual({e[0] for e in item.events} - {"export"}, set())
        # closing the Grade window closes the preview
        window.hide()
        self.assertFalse(preview.visible)
        self.assertFalse(preview.tick())

    def test_read_the_clip_again(self):
        window = self.window_on_clips()
        window.preview_on_clip()
        run_preview(window)
        self.ops.tl.tc = "01:00:00:10"  # clip 1
        window.preview.win.fire("PreviewAgain")
        run_preview(window)
        self.assertEqual(window.preview.frame.source["clip"], 1)
        self.assertIn("Pick a look or a LUT", window.preview.items["After"].Text)
        window.preview.win.fire("com.nolgia.resolve.preview", "Close")
        self.assertFalse(window.preview.visible)

    def test_no_clip_shows_the_built_in_frame_and_why(self):
        from nolgia_resolve.gradewin import GradeWindow
        ops = FakeOps(os.path.join(self.dir, "luts"), [FakeItem("A_SLOG3.mov", 0, 48, (1.0, 1.0, 1.0), 0.0)])
        ops.current_item = lambda tl: None
        window = GradeWindow(Panel(ops))
        window.show()
        run_ticks(window)
        window.preview_on_clip()
        run_preview(window)
        self.assertEqual(window.preview.frame.source["kind"], "reference")
        self.assertIn("there is no clip under the playhead", window.preview.items["PreviewLine"].Text)
        self.assertTrue(os.path.isfile(shown(window.preview.items["Before"])))


class FollowTheDialTest(Folder):
    def test_pictures_follow_the_strength_dial(self):
        from nolgia_resolve.gradewin import GradeWindow
        window = GradeWindow(Panel())
        window.show()
        run_ticks(window)
        teal = looks.BY_SLUG["teal-orange"]
        tag = next(i for i, (row, s) in enumerate(window.picture_rows) if s.key.startswith("look:teal-orange:"))
        at_100 = window.pictures[tag]
        dial(window, 30)  # not ticked: the pictures stay at 100%
        self.assertFalse(window.painter.busy)
        self.assertEqual(window.pictures[tag], at_100)
        window.items["FollowStrength"].Checked = True
        window.win.fire("FollowStrength")
        run_ticks(window)
        at_30 = window.pictures[tag]
        self.assertNotEqual(at_30, at_100)
        expected = thumbs.framed(thumbs.picture(window.frame, thumbs.look_source(teal), 0.3))
        self.assertEqual(picture_pixels(at_30)[2],
                         [tuple(r[3 * x:3 * x + 3]) for r in expected.rows for x in range(expected.width)])
        self.assertEqual(len(window.pictures), len(window.picture_rows))
        dial(window, 70)
        run_ticks(window)
        self.assertNotIn(window.pictures[tag], (at_100, at_30))
        # back at 30%: every picture from the cache
        dial(window, 30)
        self.assertFalse(window.painter.busy)
        self.assertEqual(window.pictures[tag], at_30)
        window.items["FollowStrength"].Checked = False
        window.win.fire("FollowStrength")
        self.assertEqual(window.pictures[tag], at_100)


if __name__ == "__main__":
    unittest.main()
