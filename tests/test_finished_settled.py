# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The finished picture's check reads each frame as DaVinci Resolve has drawn it (reference.settled_still, NOL-2903).
Right after a grade, Resolve 21.1.1's first export of a frame can still hold the frame from before: a test run's first
finished frame of a clip read 60.06% clipping where every later read of the same frame read 76.78%."""

import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)

from nolgia_resolve.grading import engine, reference as R
from test_grading import (FakeItem, FakeOps, W, H, as_if_on, clipped_picture, flat_picture, inside_picture,
                          write_tiff)


class StaleOps(FakeOps):
    """The stand-in Resolve, but a finished frame's first export after the picture changed holds the picture it
    exported before; the exports after it hold the frame as drawn."""

    def __init__(self, root, items):
        super(StaleOps, self).__init__(root, items)
        self.shown = None   # the picture Resolve last exported
        self.stale = 0      # how many exports held the picture before

    def _export_still(self, project, path):
        item = self.tl.at()
        finished = item.all_on()
        item.events.append(("export", finished))
        frame = item.frame()
        out = frame
        if finished and self.shown is not None and frame != self.shown:
            out = self.shown
            self.stale += 1
        self.shown = frame
        write_tiff(path, *out)
        return True


class FinishedSettledTest(unittest.TestCase):
    def setUp(self):
        as_if_on(self, "win32")
        self.root = tempfile.mkdtemp(prefix="nolgia-settled-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def grade(self, ops_class):
        items = [FakeItem("A_SLOG3.mov", 0, 48, (0.86, 1.0, 1.18), -0.8),
                 FakeItem("B_SLOG3.mov", 48, 96, (1.0, 1.12, 0.97), 0.5),
                 FakeItem("C_SLOG3.mov", 96, 144, (1.0, 1.0, 1.0), 0.0)]
        for item, picture in zip(items, (flat_picture(), inside_picture(), clipped_picture())):
            item.finished = (W, H, picture)
        ops = ops_class(self.root, items)
        result = engine.Grader(ops).run(engine.validate_args({"correct": False, "look": "kodak-2383-print"}))
        return ops, items, dict((c["clip"], c["finished_picture"]) for c in result["clips"])

    def test_a_stale_first_frame_is_not_read(self):
        _, _, drawn = self.grade(FakeOps)
        ops, items, read = self.grade(StaleOps)
        self.assertEqual(ops.stale, 2)  # clips 2 and 3: their first finished frame held the clip before's
        self.assertEqual(read, drawn)
        self.assertEqual([read[n]["outside"] for n in (1, 2, 3)], [["shadows"], [], ["highlights", "clipping"]])
        # Each frame is exported until two in a row are the same: the stale one, then the frame twice.
        finished = [[e for e in item.events if e == ("export", True)] for item in items]
        self.assertEqual([len(e) for e in finished], [6, 7, 7])

    def test_one_export_read_the_stale_frame(self):
        """Before: one export per frame, as finished_picture did. The same stand-in then reads clip 2 with clip 1's
        flat picture in its first frame and clip 3 with clip 2's ramp."""
        _, _, drawn = self.grade(FakeOps)

        def one_export(ops, project, path):
            return b"exported" if ops._export_still(project, path) else None
        with mock.patch.object(R, "settled_still", one_export):
            _, _, read = self.grade(StaleOps)
        self.assertEqual(read[1], drawn[1])
        self.assertNotEqual(read[2], drawn[2])
        self.assertNotEqual(read[3], drawn[3])
        # Clip 3's clipping, read on two of its three frames: two thirds of the drawn 10%.
        self.assertAlmostEqual(drawn[3]["rows"]["clipping"]["channels"]["r"][1], 10.0)
        self.assertAlmostEqual(read[3]["rows"]["clipping"]["channels"]["r"][1], 10.0 * 2 / 3, places=2)


if __name__ == "__main__":
    unittest.main()
