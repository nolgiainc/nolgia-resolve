# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""NOLGIA's shared film looks (NOL-2039, NOL-2086): the list a signed-in account reads, and each file fetched on
first use, checked, and written as a .cube in NOLGIA's own folder in Resolve's LUT folder.

The set is NOLGIA's own: film stocks, each made for cameras' logs and for Rec.709, grades made for Rec.709, and each
camera's conversion to Rec.709. A signed-in account reads the list with GET /film-looks (the looks' names and the
word NOLGIA Agent uses for each, every file's size and hashes, and for every camera input with every look the files
to apply, in order) and a short-lived link to one file with GET /film-looks/files/{nlut_sha256}. No file of the set
is in this plugin's download or its repository: each is fetched when a pick first needs it.

The packed file (nolgia-api internal/filmlooks/pack.go; the Final Cut app's LUTPack.swift):

    bytes 0-3   "NLUT"
    byte  4     1, the format's version
    byte  5     points per side
    bytes 6-7   0
    bytes 8-39  SHA-256 of the .cube text the file stands for
    bytes 40-   the values, raw DEFLATE: points^3 x 3 unsigned 16-bit little-endian numbers in .cube order (red
                fastest), each stored as its difference, modulo 65536, from the same channel one red step before
                (the first point of each red row as it is); value / 65535 is the colour.

A file proves itself: its size and SHA-256 are the list's, it unpacks to exactly one table, and the .cube text
written from that table hashes to the header's SHA-256 and to the list's cube_sha256. That text is what lands on
disk, byte for byte as the Final Cut app writes it, so a file already there is checked by its hash alone.

THE RULE (NOL-2039) comes from the list's plans, never from code here: a camera and a look come to the files to
apply, in order, and whether a strength mixes the last of them (has_strength, strength_file; NOL-2139). This plugin
maps its own camera (the clip's CST IN) to the list's camera in CAMERAS, and lays what the plan names
(library.install_film_look, through dctl.lut_at_strength, the route a person's own LUT takes):

  * a film stock from a camera's log: that camera's file, alone and whole (no strength);
  * a film stock on a Rec.709 clip: the stock's Rec.709 file, at a strength where the plan has one, else whole (the
    list before 2026-12-04 gave it none; the list since gives it one);
  * a grade: the camera's conversion (none on Rec.709), then the grade, at a strength that mixes the grade only.

NOLGIA's own library has looks of the same stock as two shared ones ("Kodak Vision3 250D 5207 (NOLGIA)" and the
shared "Kodak Vision3 250D"). A new pick leaves the own one out for the shared one only where the shared one takes a
strength on the grade's camera (hidden_own); elsewhere both are offered, and a grade already made keeps what it holds.

Hosts: the list and the links come from NOLGIA's API with the sign in (core.api.ApiClient sends the token only
there); a file comes from the link the API gave, over HTTPS only, from that link's own host, with no token, and a
redirect to any other address is refused. A link is never logged, stored or shown.
"""

import hashlib
import http.client
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from ..core.api import ApiError, NetworkError, Unauthorized, _ssl_context
from . import colour as C

GROUP = "NOLGIA film looks"   # the library's group, above NOLGIA's own looks
FOLDER = "NOLGIA film looks"  # under NOLGIA Grade in Resolve's LUT folder, one folder per set: "Set 1"
PACK_MAGIC = b"NLUT"
PACK_VERSION = 1
HEADER_BYTES = 40
MAX_FILE_BYTES = 64 << 20
# The list and the first fetch of a file run on Resolve's main thread when a person grades (an Agent's list is read
# on the worker thread first: ops.prepare_grade), so every wait has an end a person can live with, and the window
# says what it waits for before each call (GETTING).
NET_TIMEOUT = 10.0    # seconds: the list, a file's link, and each step of a download wait at most this for an answer
FILE_SECONDS = 30.0   # seconds: one file's download in all, then it is stopped
GETTING = "Getting NOLGIA film looks\u2026"

# The plugin's camera (the clip's CST IN: engine.CAMERA_CHOICES) to the camera input of NOLGIA's list, the one place
# the two meet. The list's word for each of these is the plugin's own. Not here, so they get no film look from log:
#   * the list's Sony S-Log2, RED Log3G10, Blackmagic Film Gen 4 and ACEScct (the plugin has no CST IN for them);
#   * the plugin's Fujifilm F-Log2 C (F-Gamut C: the list's F-Log2 files are made for F-Log2's own gamut).
# A file's input is always the list's `camera`, never read from its file name.
CAMERAS = {
    "rec709": "rec709", "slog3": "slog3", "logc3": "logc3", "logc4": "logc4", "vlog": "vlog", "clog2": "clog2",
    "clog3": "clog3", "bmdfilm5": "bmdfilm5", "applelog": "applelog", "flog": "flog", "flog2": "flog2",
    "dlog": "dlog", "nlog": "nlog",
}

SIGN_IN = ("NOLGIA's film looks come with a NOLGIA sign in: click Sign in in the NOLGIA window, then try again. "
           "Nothing was changed.")
SIGNED_OUT_AGAIN = ("NOLGIA did not take this sign in for its film looks: click Sign in in the NOLGIA window again, "
                    "then try again. Nothing was changed.")

_SAFE_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]*\.cube$")
# The names Windows keeps for its devices, whatever follows the first dot: "NUL.cube" is the NUL device there.
_DEVICE_NAME = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.IGNORECASE)
MAX_FILE_NAME = 120
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_STOCK_CODE = re.compile(r"^[0-9]{4}$")


class FilmLookError(Exception):
    """A shared film look could not be listed, fetched or laid. The message is written for the person."""


def size_words(n):
    """A file's size as the window says it: "1.2 MB", or KB under 0.1 MB."""
    return "%.1f MB" % (n / 1e6) if n >= 100000 else "%d KB" % max(1, (n + 999) // 1000)


def getting_file(entry):
    """What the window says before one file is fetched: its name and its size."""
    return "%s: %s (%s)\u2026" % (GETTING[:-1], entry["file"], size_words(entry["nlut_bytes"]))


def _waited(reason):
    """A network error's words, a timeout said as the wait it was."""
    return "no answer in %g s" % NET_TIMEOUT if "timed out" in str(reason).lower() else reason


def tls_context():
    """The TLS settings a file is fetched with (the API client's own; the tests give their stand-in's)."""
    return _ssl_context()


# ------------------------------------------------------------------ the packed file

_CELLS = []


def _cells():
    """Each 16-bit value as the .cube text writes it: millionths rounded half up, d.dddddd."""
    if not _CELLS:
        for v in range(65536):
            m = (v * 2000000 + 65535) // 131070
            _CELLS.append("%d.%06d" % (m // 1000000, m % 1000000))
    return _CELLS


def cube_text(name, points, values):
    """The .cube text a packed file stands for, byte for byte as the Final Cut app and NOLGIA's API write it."""
    cells = _cells()
    head = 'TITLE "%s"\n# NOLGIA.\nLUT_3D_SIZE %d\nDOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n' % (name, points)
    rows = [cells[values[i]] + " " + cells[values[i + 1]] + " " + cells[values[i + 2]]
            for i in range(0, len(values), 3)]
    return (head + "\n".join(rows) + "\n").encode("utf-8")


def _unpack(data, name, points):
    """(values, .cube text) of a packed file whose table is `points` a side; FilmLookError says why not."""
    data = bytes(data)
    if len(data) <= HEADER_BYTES or data[:4] != PACK_MAGIC:
        raise FilmLookError("it is not a packed NOLGIA LUT (no NLUT header)")
    if data[4] != PACK_VERSION or data[6] != 0 or data[7] != 0:
        raise FilmLookError("it is packed in a format this plugin does not read (version %d): update NOLGIA for "
                            "DaVinci Resolve" % data[4])
    if data[5] < 2 or data[5] != points:
        raise FilmLookError("it has %d points per side, the list says %d" % (data[5], points))
    count = points * points * points * 3
    inflater = zlib.decompressobj(-15)  # raw DEFLATE (RFC 1951), no zlib header
    try:
        raw = inflater.decompress(data[HEADER_BYTES:], 2 * count + 1)
    except zlib.error as err:
        raise FilmLookError("its values do not unpack (%s)" % err)
    if len(raw) != 2 * count or not inflater.eof:
        raise FilmLookError("its values do not unpack to a table of %d points a side (%d bytes of %d%s)" % (
            points, len(raw), 2 * count, "" if inflater.eof else ", cut short"))
    values = list(struct.unpack("<%dH" % count, raw))
    row = points * 3
    for start in range(0, count, row):
        for i in range(start + 3, start + row):
            values[i] = (values[i] + values[i - 3]) & 0xFFFF
    text = cube_text(name, points, values)
    if hashlib.sha256(text).digest() != data[8:HEADER_BYTES]:
        raise FilmLookError("it does not unpack to the LUT it was made from (its .cube text's SHA-256 is not the "
                            "header's)")
    return values, text


def unpack(data, name, points):
    """A packed file's table: points^3 x 3 values, 0 to 65535, in .cube order. name is the LUT's name, its file name
    without ".cube": it is the text's title line, so the hash checks it too."""
    return _unpack(data, name, points)[0]


def open_file(entry, data):
    """The .cube text of one of the list's files from its packed bytes, every check passed: its size and SHA-256
    against the list, the table, and the text's SHA-256 against the header and the list."""
    name = entry["file"]
    try:
        if len(data) != entry["nlut_bytes"]:
            raise FilmLookError("its size is %d bytes, the list says %d" % (len(data), entry["nlut_bytes"]))
        if hashlib.sha256(data).hexdigest() != entry["nlut_sha256"]:
            raise FilmLookError("its SHA-256 is not the one NOLGIA's list gives")
        _values, text = _unpack(data, name[:-len(".cube")], entry["points"])
        if hashlib.sha256(text).hexdigest() != entry["cube_sha256"]:
            raise FilmLookError("its .cube text's SHA-256 is not the list's")
    except FilmLookError as err:
        raise FilmLookError("%s: %s, so it was not used." % (name, err))
    return text


# ------------------------------------------------------------------ the list

def _text(value, what):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("%s is not a name" % what)
    return value


def _safe_file_name(name):
    """Whether a file name of the list can be written in a LUT folder as it stands, on Windows and on macOS."""
    if not _SAFE_FILE.match(name) or ".." in name or len(name) > MAX_FILE_NAME:
        return False
    stem = name[:-len(".cube")]
    if stem != stem.rstrip(" ."):
        return False  # Windows drops a name's last spaces and dots: another file than the list's
    return not _DEVICE_NAME.match(stem.split(".", 1)[0].rstrip(" "))


def _whole_number(value, what, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError("%s is not a number from %d to %d" % (what, lo, hi))
    return value


def _plain(name):
    return " ".join(name.lower().replace("(nolgia)", " ").split())


def _stock_words(name):
    """A look's name as the stock it is: lower case, without "(NOLGIA)", hyphens as spaces, and without a stock's
    four-digit code at the end ("Kodak Vision3 250D 5207 (NOLGIA)" and "kodak-vision3-250d" are the same stock)."""
    words = _plain(str(name or "").replace("-", " ").replace("_", " ")).split()
    if len(words) > 2 and _STOCK_CODE.match(words[-1]):
        words = words[:-1]
    return words


# A maker's long or short name at the start of a stock's name, longest first.
_STOCK_MAKERS = (("eastman", "kodak"), ("kodak",), ("fujifilm",), ("fujicolor",), ("fuji",))


def _without_maker(words):
    for maker in _STOCK_MAKERS:
        if tuple(words[:len(maker)]) == maker:
            return words[len(maker):]
    return words


def _same_stock(a, b):
    """The same film stock under two names, the maker's long or short name set aside ("Fuji Velvia 50" and
    "Fujifilm Velvia 50", "Kodachrome 64" and "Kodak Kodachrome 64"), as the website's Timeline editor compares them
    (NOL-2164); never two stocks of one maker ("Kodak Portra 400" is not "Kodak Portra 800")."""
    first, second = _without_maker(_stock_words(a)), _without_maker(_stock_words(b))
    return bool(first) and first == second


def _names_stock(word, name):
    """Whether a word names the stock a look is: the same words, or those without the maker's first word when at
    least two stay ("Vision3 250D" names "Kodak Vision3 250D"; "Print" does not name "Classic Print")."""
    want, have = _stock_words(word), _stock_words(name)
    return bool(want) and (want == have or (len(have) > 2 and want == have[1:]))


class Layout(object):
    """What one camera and one look come to on the LOOK node.

    files: the list's entries in the order they apply; first: the camera's conversion before a grade, or None; whole:
    laid whole with no strength, where the list's plan has none (has_strength false: a stock from a camera's log, and
    with the list before 2026-12-04 a stock on Rec.709 too); camera: the plugin's camera (what the first file takes
    in: "rec709" or a log, the clip's CST IN); camera_input: the list's name for it ("Sony S-Log3", "Rec.709")."""

    def __init__(self, look, camera, camera_input, files, whole):
        self.look, self.camera, self.camera_input, self.files, self.whole = look, camera, camera_input, files, whole
        self.first = files[0] if len(files) == 2 else None


class FilmSet(object):
    """NOLGIA's list of film looks (GET /film-looks), checked."""

    def __init__(self, data):
        try:
            self._read(data)
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise FilmLookError("NOLGIA's list of film looks could not be read (%s). Update NOLGIA for DaVinci "
                                "Resolve, or try again later." % err)

    def _read(self, data):
        self.version = _whole_number(data["set_version"], "set_version", 1, 10 ** 6)
        if data["pack_format"] != PACK_VERSION:
            raise FilmLookError("NOLGIA's film looks are packed in a newer format (%s) than this plugin reads: update "
                                "NOLGIA for DaVinci Resolve." % data["pack_format"])
        # The points a side are each file's own: from set 2 on the list holds tables of two sizes and has no
        # list-wide "points" (NOL-2160). An older list's list-wide value is not read.
        self.strength_min = _whole_number(data.get("strength_min", 10), "strength_min", 0, 100)
        self.strength_max = _whole_number(data.get("strength_max", 100), "strength_max", self.strength_min, 100)
        self.cameras = [{"id": _text(c["id"], "a camera"), "name": _text(c["name"], "a camera"),
                         "input": _text(c["input"], "a camera")} for c in data["cameras"]]
        self.camera_by_id = dict((c["id"], c) for c in self.cameras)
        self.all_looks = []
        for look in data["looks"]:
            if look["kind"] not in ("none", "stock", "grade"):
                raise ValueError("look %r is of an unknown kind %r" % (look.get("id"), look["kind"]))
            self.all_looks.append({"id": _text(look["id"], "a look"), "name": _text(look["name"], "a look"),
                                   "kind": look["kind"], "detail": str(look.get("detail") or "")})
        self.files, self.by_sha = [], {}
        for f in data["files"]:
            name = _text(f["file"], "a file")
            if not _safe_file_name(name):
                raise ValueError("a file is named %r" % name)
            if f["kind"] not in ("conversion", "stock", "grade"):
                raise ValueError("%s is of an unknown kind %r" % (name, f["kind"]))
            if not _SHA256.match(str(f["nlut_sha256"])) or not _SHA256.match(str(f["cube_sha256"])):
                raise ValueError("%s has no SHA-256" % name)
            points = _whole_number(f["points"], name + "'s points a side", 2, 255)
            entry = {"file": name, "kind": f["kind"], "input": _text(f["input"], name), "camera": _text(f["camera"], name),
                     "look": f.get("look"), "points": points, "cube_sha256": f["cube_sha256"],
                     "nlut_sha256": f["nlut_sha256"],
                     "nlut_bytes": _whole_number(f["nlut_bytes"], name + "'s size", 1, MAX_FILE_BYTES)}
            self.files.append(entry)
            self.by_sha[entry["nlut_sha256"]] = entry
        self.plans = {}
        for plan in data["plans"]:
            files = [self.by_sha[sha] for sha in plan["files"]]
            mixed = plan.get("strength_file")
            if mixed is not None and mixed not in plan["files"]:
                raise ValueError("a plan's strength_file is not one of its files")
            self.plans[(plan["camera"], plan["look"])] = {"files": files, "has_strength": plan["has_strength"] is True,
                                                          "strength_file": self.by_sha[mixed] if mixed else None}

    # .......................................................... reading it

    def looks(self):
        """The looks a person picks, in the list's order: its stocks, then its grades."""
        return [l for l in self.all_looks if l["kind"] != "none"]

    def look(self, word):
        """A look by the word NOLGIA Agent uses (its id) or its name, either case; None if the list has none."""
        key = " ".join(str(word or "").strip().lower().split())
        for look in self.looks():
            if key in (look["id"].lower(), " ".join(look["name"].lower().split())):
                return look
        return None

    def stock(self, word):
        """The one look a looser word names ("Vision3 250D" for "Kodak Vision3 250D"), or None (none, or more than
        one)."""
        found = [look for look in self.looks() if _names_stock(word, look["name"]) or _names_stock(word, look["id"])]
        return found[0] if len(found) == 1 else None

    def covered(self):
        """(the list's cameras this plugin can name, those it cannot), by the names the list gives."""
        mine = set(CAMERAS.values())
        return ([c["name"] for c in self.cameras if c["id"] in mine],
                [c["name"] for c in self.cameras if c["id"] not in mine])

    def layout(self, camera, look_id):
        """What a clip from the plugin's camera gets for a look, from the list's plan. FilmLookError when the list
        has no file made for that camera: no stock from a log it was not made for, and no grade without that
        camera's own conversion (never one in place of the other)."""
        look = self.look(look_id)
        if look is None:
            raise FilmLookError("NOLGIA's film looks have no look called %r" % look_id)
        listed = CAMERAS.get(camera)
        if listed is None or listed not in self.camera_by_id:
            what = C.CAMERAS[camera][0] if camera in C.CAMERAS else (camera or "a camera NOLGIA could not tell")
            raise FilmLookError("NOLGIA's film looks have no file made for %s" % what)
        plan = self.plans.get((listed, look["id"]))
        if plan is None or not plan["files"]:
            raise FilmLookError("NOLGIA's list gives no file for %s on %s" % (look["name"], self.camera_by_id[listed]["name"]))
        files = plan["files"]
        kinds = [f["kind"] for f in files]
        unknown = ("NOLGIA's list lays %s on %s as %s, which this plugin does not know: update NOLGIA for DaVinci "
                   "Resolve" % (look["name"], self.camera_by_id[listed]["name"], ", then ".join(kinds)))
        if not ((look["kind"] == "stock" and kinds == ["stock"] and files[0]["camera"] == listed)
                or (look["kind"] == "grade" and listed == "rec709" and kinds == ["grade"])
                or (look["kind"] == "grade" and kinds == ["conversion", "grade"] and files[0]["camera"] == listed
                    and files[1]["camera"] == "rec709")):
            raise FilmLookError(unknown)
        # The strength is the list's (has_strength, NOL-2139). This plugin mixes the last file with the picture it is
        # laid on; a plan that mixes another file, or a stock straight from a camera's log at a strength (a mix with
        # a log picture is another picture, and the DCTL route lays such a stock whole only), is not one it knows.
        whole = not plan["has_strength"]
        if not whole and ((plan["strength_file"] or files[-1]) is not files[-1]
                          or (look["kind"] == "stock" and listed != "rec709")):
            raise FilmLookError(unknown + " (a strength on %s)" % (plan["strength_file"] or files[-1])["file"])
        return Layout(look, camera, self.camera_by_id[listed]["input"], files, whole)

    def takes_strength(self, camera, look_id):
        """Whether the list gives a look a strength on the plugin's camera, as this plugin can lay it."""
        try:
            return not self.layout(camera, look_id).whole
        except FilmLookError:
            return False

    def _laid(self, look):
        """[(the list's camera id, whole)] for each camera of the list this plugin covers and can lay the look on."""
        plugin = dict((listed, mine) for mine, listed in CAMERAS.items())
        out = []
        for c in self.cameras:
            if c["id"] in plugin:
                try:
                    out.append((c["id"], self.layout(plugin[c["id"]], look["id"]).whole))
                except FilmLookError:
                    pass
        return out

    def strength_on(self, look):
        """The list's cameras this plugin covers where the look takes a strength, in the list's order."""
        return [camera for camera, whole in self._laid(look) if not whole]

    def strength_words(self, look):
        """Where the look takes a strength, from the list's plans."""
        span = "%d to %d%%" % (self.strength_min, self.strength_max)
        laid = self._laid(look)
        on = [camera for camera, whole in laid if not whole]
        if not on:
            return "whole on every clip: NOLGIA's list gives it no strength"
        if len(on) == len(laid):
            return span + (", mixing the grade only" if look["kind"] == "grade" else "")
        if on == ["rec709"]:
            return "whole on a log clip (the file made for that camera); %s on a Rec.709 clip" % span
        names = dict((c["id"], c["name"]) for c in self.cameras)
        return "%s on %s; whole on the other cameras" % (span, ", ".join(names[c] for c in on))

    def sizes(self, look):
        """{kind: [the packed sizes of the files a pick of the look can need]}."""
        own = [f["nlut_bytes"] for f in self.files if f.get("look") == look["id"]]
        out = {"look": own}
        if look["kind"] == "grade":
            out["conversion"] = [f["nlut_bytes"] for f in self.files if f["kind"] == "conversion"]
        return out

    def row_text(self, look):
        """What the Grade window says about a look: the list's line, how it is laid, what a first use downloads."""
        sizes = self.sizes(look)
        mb = lambda n: "%.1f MB" % (n / 1e6)
        on = self.strength_on(look)
        if look["kind"] == "stock":
            how = ("On a log clip: its file made for that camera, whole. On a Rec.709 clip: its Rec.709 file, %s."
                   % ("at the strength set" if "rec709" in on else "whole"))
            first = "First use downloads about %s a camera from NOLGIA." % mb(max(sizes["look"] or [0]))
        else:
            how = "Laid after the camera's own conversion, %s." % ("at the strength set" if on else "whole")
            first = ("First use downloads about %s from NOLGIA, and about %s more for a log camera's conversion."
                     % (mb(max(sizes["look"] or [0])), mb(max(sizes.get("conversion") or [0]))))
        detail = look["detail"].rstrip(".")
        return ("%s. %s %s" % (detail, how, first)) if detail else ("%s %s" % (how, first))

    def listing(self):
        """The film looks for the `looks` answer: names and words from the list, never from this code."""
        covered, not_covered = self.covered()
        return {
            "film_looks": [{"id": l["id"], "name": l["name"], "kind": l["kind"], "detail": l["detail"],
                            "strength": self.strength_words(l), "strength_on": self.strength_on(l),
                            "first_use_bytes": dict((k, {"min": min(v), "max": max(v)}) for k, v in self.sizes(l).items()
                                                    if v)}
                           for l in self.looks()],
            "film_looks_group": GROUP,
            "film_look_set": self.version,
            "film_look_cameras": {"covered": covered, "not_covered": not_covered},
            "film_looks_note": ("NOLGIA's own film looks, the same names in every NOLGIA editor. Give one as `look`, "
                                "by its id or its name. Each clip gets the file made for its camera, fetched from "
                                "NOLGIA on first use into NOLGIA Grade in Resolve's LUT folder: a film stock on a log "
                                "clip is laid whole, alone; a grade is laid after the camera's own conversion. A look "
                                "takes a strength only on the cameras in its strength_on (NOLGIA's list says which); "
                                "elsewhere it is laid whole. A camera in not_covered gets no film look from its log."),
        }


def own_of(word, own_looks):
    """NOLGIA's own look of the stock a word or a shared look's name names, or None (none, or more than one)."""
    found = [own for own in own_looks if _names_stock(word, own.name)]
    return found[0] if len(found) == 1 else None


def same_stock(film_set, own_looks):
    """[(own look, shared look)]: NOLGIA's own looks of the same stock as a shared one (one name, one picture)."""
    out = []
    for own in own_looks:
        shared = [look for look in film_set.looks() if _same_stock(own.name, look["name"])]
        if len(shared) == 1:
            out.append((own, shared[0]))
    return out


def hidden_own(film_set, own_looks, camera):
    """The slugs of NOLGIA's own looks a new pick leaves out for the shared look of the same stock: only where the
    list gives that shared look a strength on the grade's camera (NOL-2139 point 5), so no own look is left out where
    it can do more. A camera not known yet ("auto", None) leaves nothing out; a grade already made keeps what it
    holds whatever this says."""
    if camera in (None, "", "auto"):
        return set()
    return set(own.slug for own, shared in same_stock(film_set, own_looks)
               if film_set.takes_strength(camera, shared["id"]))


# The list read last in this session: once it has been read, a shared look's exact name or word is known as one when
# the grade's arguments are read (engine.validate_args), and the approval can name it.
_LAST = []


def remember(film_set):
    del _LAST[:]
    _LAST.append(film_set)


def last():
    return _LAST[0] if _LAST else None


def forget():
    del _LAST[:]


# ------------------------------------------------------------------ the fetch

def set_folder(film_set):
    """The set's folder under NOLGIA Grade, as the LUT browser shows it."""
    return "%s/Set %d" % (FOLDER, film_set.version)


def _reason(err):
    """Why a download stopped, without any address in it."""
    reason = getattr(err, "reason", None) or err
    text = str(reason) or err.__class__.__name__
    return err.__class__.__name__ if ("://" in text or "?" in text) else text


def _sha256_of(path):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


class _TooSlow(Exception):
    """A download that passed FILE_SECONDS."""


class _SameAddress(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to the same HTTPS host and port as the link NOLGIA's API gave."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new.scheme != "https" or new.hostname != old.hostname or new.port != old.port:
            try:
                fp.close()
            except Exception:
                pass
            raise FilmLookError("the download was sent on to another address, which NOLGIA refuses")
        return urllib.request.HTTPRedirectHandler.redirect_request(self, req, fp, code, msg, headers, newurl)


class Fetcher(object):
    """Reads the list and fetches the files a pick needs, once, into NOLGIA's folder in Resolve's LUT folder.

    say: called with one line before each network call (GETTING, then each file's name and size), so a window on
    Resolve's main thread can show it before the wait."""

    def __init__(self, api, lut_root, log=None, say=None):
        self.api = api
        self.lut_root = lut_root
        self.log = log or (lambda message: None)
        self.say = say or (lambda line: None)

    def read_list(self):
        if self.api is None or not getattr(self.api, "token", None):
            raise FilmLookError(SIGN_IN)
        self.say(GETTING)
        try:
            data = self.api.request("GET", "/film-looks", timeout=NET_TIMEOUT).json()
        except Unauthorized:
            raise FilmLookError(SIGNED_OUT_AGAIN)
        except ApiError as err:
            raise FilmLookError("NOLGIA did not list its film looks (it answered %d%s). Try again in a minute."
                                % (err.status, ": " + err.detail if err.detail else ""))
        except NetworkError as err:
            raise FilmLookError("NOLGIA could not be reached to list its film looks (%s). Check the connection, then "
                                "try again." % _waited(err))
        except ValueError:
            raise FilmLookError("NOLGIA's list of film looks could not be read. Try again in a minute.")
        if not isinstance(data, dict):
            raise FilmLookError("NOLGIA's list of film looks could not be read. Try again in a minute.")
        film_set = FilmSet(data)
        remember(film_set)
        return film_set

    def folder(self, film_set):
        from .library import SUBFOLDER
        return os.path.join(self.lut_root, SUBFOLDER, *set_folder(film_set).split("/"))

    def ensure(self, film_set, entry):
        """(the .cube's full path, the bytes downloaded for it now): 0 when the file is already there with the list's
        hash. Nothing half-written is left when it fails."""
        path = os.path.join(self.folder(film_set), entry["file"])
        if _sha256_of(path) == entry["cube_sha256"]:
            return path, 0
        self.say(getting_file(entry))
        data = self._download(entry)
        text = open_file(entry, data)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = path + ".part"
        try:
            with open(part, "wb") as handle:
                handle.write(text)
            os.replace(part, path)
        except OSError as err:
            try:
                os.remove(part)
            except OSError:
                pass
            raise FilmLookError("%s could not be written into %s (%s)." % (entry["file"], os.path.dirname(path),
                                                                          err.strerror or err))
        self.log("NOLGIA film looks: fetched %s (%d bytes packed, %d as .cube) into %s." % (
            entry["file"], len(data), len(text), os.path.dirname(path)))
        return path, len(data)

    def _link(self, entry):
        name = entry["file"]
        try:
            link = self.api.request("GET", "/film-looks/files/%s" % entry["nlut_sha256"], timeout=NET_TIMEOUT).json()
        except Unauthorized:
            raise FilmLookError(SIGNED_OUT_AGAIN) from None
        except ApiError as err:
            if err.status == 409:
                raise FilmLookError("%s is not in NOLGIA's storage yet, so it could not be fetched. Try again later; "
                                    "nothing was changed." % name) from None
            if err.status == 404:
                raise FilmLookError("%s is not in NOLGIA's list any more. List the looks again, then pick the look "
                                    "again." % name) from None
            if err.status == 429:
                raise FilmLookError("NOLGIA was asked for film look files too often. Try again in a minute.") from None
            raise FilmLookError("NOLGIA did not give a link to %s (it answered %d). Try again in a minute."
                                % (name, err.status)) from None
        except NetworkError as err:
            raise FilmLookError("NOLGIA could not be reached for %s (%s). Check the connection, then try again."
                                % (name, _waited(err))) from None
        except ValueError:
            raise FilmLookError("NOLGIA's answer for %s could not be read. Try again in a minute." % name) from None
        return link if isinstance(link, dict) else {}

    def _download(self, entry):
        name = entry["file"]
        link = self._link(entry)
        url = link.get("url")
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if parts is None or parts.scheme != "https" or not parts.hostname:
            raise FilmLookError("%s: NOLGIA's link to it is not an HTTPS address, so it was not fetched." % name)
        for key in ("nlut_sha256", "nlut_bytes", "cube_sha256"):
            if link.get(key) != entry[key]:
                raise FilmLookError("%s: NOLGIA's link names another file than its list does (%s), so it was not "
                                    "fetched." % (name, key))
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()), _SameAddress())
        request = urllib.request.Request(url, headers={"User-Agent": getattr(self.api, "user_agent", "NOLGIA"),
                                                       "Accept": "application/octet-stream"})
        deadline = time.monotonic() + FILE_SECONDS
        try:
            with opener.open(request, timeout=NET_TIMEOUT) as response:
                # In pieces, as they come (read1), so a slow download is stopped at FILE_SECONDS, not after it.
                limit, got, pieces = entry["nlut_bytes"] + 1, 0, []
                while got < limit:
                    if time.monotonic() > deadline:
                        raise _TooSlow()
                    piece = response.read1(min(1 << 16, limit - got))
                    if not piece:
                        break
                    pieces.append(piece)
                    got += len(piece)
                return b"".join(pieces)
        except _TooSlow:
            raise FilmLookError("%s: the download took longer than %g s, so it was stopped. Check the connection, then "
                                "try again." % (name, FILE_SECONDS)) from None
        except FilmLookError as err:
            raise FilmLookError("%s: %s, so it was not fetched." % (name, err)) from None
        except urllib.error.HTTPError as err:
            raise FilmLookError("%s: the download was refused (%d). Try again: NOLGIA makes a new link each time."
                                % (name, err.code)) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as err:
            raise FilmLookError("%s: the download did not finish (%s). Check the connection, then try again."
                                % (name, _waited(_reason(err)))) from None
