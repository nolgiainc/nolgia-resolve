# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The quiet line that says a newer NOLGIA for DaVinci Resolve is out.

The published version is in NOLGIA's list of plugins (GET /desktop-apps,
public, the list nolgia.ai/plugins shows): this app's row, with its
plugin_version and one line on what changed (release_note). The list is read
once the app is up and about every 6 hours after that. Nothing is installed
from here: Update opens the plugin's page on nolgia.ai, which has the download
and the steps, and Not now hides the line until a newer version than that one
is out. Offline, with no answer in time, or with anything unexpected in it
there is no line and no message, and the plugin works as it did.

Everything here runs on the main thread, from tick(), except the one read of
the list, which has a short thread of its own. So the app never waits for it.
The Adobe plugin's core/update.js does the same and says the same.
"""

import queue
import random
import re
import threading
import time

from . import APP, PLUGIN_VERSION
from .mainthread import NoQuiet

PRODUCT = "NOLGIA for DaVinci Resolve"
SITE_PLUGINS_URL = "https://nolgia.ai/plugins"
EVERY = 6 * 60 * 60.0    # seconds between reads while the app runs
JITTER = 10 * 60.0       # spreads the reads of many computers over 20 minutes
TRY_AGAIN = 30 * 60.0    # after a read that did not work (often: not online yet)
MAX_NOTE = 200

_VERSION = re.compile(r"v?([0-9]+(?:\.[0-9]+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")
_SLUG = re.compile(r"[a-z0-9-]{1,64}")


def parse_version(text):
    """A version as (numbers, pre-release parts or None), or None when `text` is not one."""
    found = _VERSION.fullmatch(text.strip()) if isinstance(text, str) else None
    if found is None:
        return None
    return [int(n) for n in found.group(1).split(".")], found.group(2).split(".") if found.group(2) else None


def _order(version):
    """Something to sort by: missing numbers are 0 ("0.3" is "0.3.0"), and a
    pre-release ("0.4.0-beta.1") comes before its version ("0.4.0")."""
    numbers, pre = version
    while numbers and numbers[-1] == 0:
        numbers = numbers[:-1]
    if pre is None:
        return numbers, 1, []
    return numbers, 0, [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre]


def is_newer(version, than):
    """True when both are versions and the first is the newer one."""
    a, b = parse_version(version), parse_version(than)
    return a is not None and b is not None and _order(a) > _order(b)


def notice_for(catalog, running=PLUGIN_VERSION, dismissed="", app=APP):
    """The line to show for one answer of the list: {version, text, note,
    url}, or None. `running` is this plugin's version and `dismissed` the
    version Not now was pressed for."""
    rows = catalog.get("apps") if isinstance(catalog, dict) else None
    rows = rows if isinstance(rows, list) else []
    row = next((r for r in rows if isinstance(r, dict) and r.get("id") == app), None)
    if row is None or row.get("status") != "available" or not is_newer(row.get("plugin_version"), running):
        return None
    version = row["plugin_version"].strip()
    # Not now covers that version and older ones. A setting that is not a version hides nothing.
    if parse_version(dismissed) is not None and not is_newer(version, dismissed):
        return None
    note = row.get("release_note")
    note = " ".join(note.split()) if isinstance(note, str) else ""
    if len(note) > MAX_NOTE:
        note = note[:MAX_NOTE - 3].rstrip() + "..."
    slug = row.get("page_slug")
    known = isinstance(slug, str) and _SLUG.fullmatch(slug)
    return {
        "version": version,
        "text": "Update %s: you have %s, and %s is out." % (PRODUCT, running, version),
        "note": note,
        "url": "%s/%s" % (SITE_PLUGINS_URL, slug) if known else SITE_PLUGINS_URL,
    }


class UpdateCheck:
    """`read` returns the list (it runs on a thread of its own). The rest is
    called on the main thread: dismissed() and dismiss(version) keep the Not
    now setting, open_url(url) opens the page, bump() has the panel drawn
    again, and allowed() says whether the app may go online now."""

    def __init__(self, read, dismissed, dismiss, open_url, bump=lambda: None, log=lambda text: None,
                 allowed=lambda: True, quiet=None, running=PLUGIN_VERSION, clock=time.monotonic,
                 spread=lambda: random.uniform(-JITTER, JITTER)):
        self.notice = None
        self.running = running
        self._read = read
        self._dismissed = dismissed
        self._dismiss = dismiss
        self._open_url = open_url
        self._bump = bump
        self._log = log
        self._allowed = allowed
        self._quiet = quiet or NoQuiet()
        self._clock = clock
        self._spread = spread
        self._answers = queue.Queue()
        self._reading = False
        self._due = None  # when to read next, or None while switched off

    def start(self):
        """The app is up: the next tick() reads the list."""
        self._due = self._clock()

    def stop(self):
        self._due = None

    def tick(self):
        """Main thread, as often as it likes: take an answer that came in, and start a read when one is due."""
        if self._due is None:
            return
        try:
            catalog = self._answers.get_nowait()
        except queue.Empty:
            pass
        else:
            self._reading = False
            self._due = self._clock() + (TRY_AGAIN if catalog is None else EVERY + self._spread())
            if catalog is not None:  # a read that did not work keeps what was known
                self._take(catalog)
        if not self._reading and self._clock() >= self._due:
            if not self._allowed():
                self._due = self._clock() + TRY_AGAIN
                return
            self._reading = True
            threading.Thread(target=self._fetch, name="nolgia-update", daemon=True).start()

    def _fetch(self):
        catalog = None
        try:
            with self._quiet.work():
                catalog = self._read()
        except Exception:
            pass  # offline or no answer: nothing to say, and the next read is soon enough
        self._answers.put(catalog)

    def _take(self, catalog):
        notice = notice_for(catalog, self.running, self._dismissed())
        if notice == self.notice:
            return
        self.notice = notice
        if notice:
            self._log("%s %s is out (this is %s)." % (PRODUCT, notice["version"], self.running))
        self._bump()

    def open(self):
        """Update: the plugin's page on nolgia.ai, with the download and the steps. The line stays."""
        if self.notice:
            self._open_url(self.notice["url"])

    def not_now(self):
        """Not now: no line until a newer version than this one is out."""
        if self.notice:
            version, self.notice = self.notice["version"], None
            self._bump()
            self._dismiss(version)
