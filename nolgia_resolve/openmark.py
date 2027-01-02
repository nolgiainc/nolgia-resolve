# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Tell a NOLGIA window that works from one whose script has ended (NOL-3305).

UIManager still finds the NOLGIA window for about 10 seconds after its script
has ended (DaVinci Resolve Studio 21.2.2 on Windows 11), and can show it
again, but none of its buttons do anything then. So the window's script keeps
a mark in NOLGIA's own folder while it runs:

- window.lock, held with a file lock from the moment the window opens until
  the script ends. The system lets go of it when the script is killed too.
- window.state, one line: "open <window id>", or "closing <window id>" from
  the moment the window is closed (the script still ends its work then).

Choosing NOLGIA again reads the mark (look) before it brings a window back.
"""

import os
import time

from .core.instance import HELD, InstanceLease, _try_lock

LOCK_NAME = "window.lock"
STATE_NAME = "window.state"

OPEN = "open"        # a window that works
CLOSING = "closing"  # closed, and its script is ending its work
ENDED = "ended"      # the last window's script has ended
UNKNOWN = "unknown"  # no mark (a NOLGIA before 0.3.11 opened the window), or this drive has no file locks


class OpenMark(object):
    """The mark of one window's script: take() it, closing(), release()."""

    def __init__(self, folder):
        self.folder = folder
        self.window_id = ""
        self._handle = None

    def take(self, window_id, wait=0.0):
        """Hold the mark for the window `window_id`. Waits up to `wait`
        seconds for a script that is ending. True when it is held; the
        window opens without it as well."""
        self.window_id = window_id
        end = time.monotonic() + wait
        while True:
            try:
                os.makedirs(self.folder, exist_ok=True)
            except OSError:
                return False
            self._handle, why = _try_lock(os.path.join(self.folder, LOCK_NAME))
            if self._handle is not None:
                self._write(OPEN)
                return True
            if why != HELD or time.monotonic() >= end:
                return False
            time.sleep(0.1)

    def closing(self):
        if self._handle is not None:
            self._write(CLOSING)

    def release(self):
        handle, self._handle = self._handle, None
        InstanceLease("", handle).release()

    def _write(self, state):
        try:
            with open(os.path.join(self.folder, STATE_NAME), "w", encoding="utf-8") as out:
                out.write("%s %s\n" % (state, self.window_id))
        except OSError:
            pass


def look(folder):
    """(OPEN, CLOSING, ENDED or UNKNOWN, the window's id or "")."""
    lock = os.path.join(folder, LOCK_NAME)
    if not os.path.isfile(lock):
        return UNKNOWN, ""
    try:
        with open(os.path.join(folder, STATE_NAME), encoding="utf-8") as handle:
            state, _, window_id = handle.read().strip().partition(" ")
    except (OSError, ValueError):
        state, window_id = "", ""
    handle, why = _try_lock(lock)
    if handle is not None:
        InstanceLease("", handle).release()
        return ENDED, window_id
    if why != HELD:
        return UNKNOWN, window_id
    return (CLOSING if state == CLOSING else OPEN), window_id


def wait_until_ended(folder, seconds):
    """Wait while the last window's script ends. True when it has."""
    end = time.monotonic() + seconds
    while True:
        state, _ = look(folder)
        if state != CLOSING:
            return state == ENDED
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
