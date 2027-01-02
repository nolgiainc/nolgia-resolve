# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The LUTs already on the person's computer, in the same library and on the same strength dial.

Two groups, each LUT under its own file name:
  * "Installed with DaVinci Resolve": the LUTs Resolve ships in its own LUT folder (Film Looks such as
    "Rec709 Kodak 2383 D65", and the camera makers' LUTs Resolve includes);
  * "Your LUTs": every other .cube in Resolve's LUT folders, in folders the person adds and the files they import
    one by one (paid film emulation packs, camera makers' official LUTs, their own).
The person's own are read whole before they are listed (check_cube: a bad file is refused by name, with the reason);
the person can set what each LUT is made for (set_made_for) and take one off the list (remove), which never touches
the file. NOLGIA never copies, converts, uploads or ships any of them. A LUT goes on the LOOK node through a small
DCTL NOLGIA writes for it, which points at the person's own file with DEFINE_LUT, takes the working space
(DaVinci Wide Gamut / Intermediate) to what the LUT expects, and mixes the result at the chosen strength.
"""

import hashlib
import json
import math
import os
import re

from .. import paths

SHIPPED = ("Film Looks", "Arri", "Astrodesign", "Blackmagic Design", "Canon", "DJI", "Leica", "Olympus",
           "Panasonic", "RED", "Samsung", "Sony", "Fujifilm", "Nikon", "Apple", "GoPro")
SKIP = ("NOLGIA", "NOLGIA Grade", "VFX IO", "HDR ST 2084", "HDR Hybrid Log-Gamma", "ACES", "DCI",
        "ACES Transforms")
INPUTS = ("auto", "cineon", "rec709", "dwg", "acescct", "slog3", "logc3", "logc4", "vlog", "clog2", "clog3",
          "bmdfilm5", "applelog", "flog", "flog2", "flog2c", "dlog", "nlog", "slog3sg3", "log3g10")
INSTALLED = "Installed with DaVinci Resolve"
YOURS = "Your LUTs"
MAX_FILES = 3000
HEADER_BYTES = 2048

# Camera makers' own free LUTs a person can download themselves: NOLGIA only links to the maker's page.
# Filled from each maker's own page and terms (research/OFFICIAL-LUTS.md).
OFFICIAL = [
    {"maker": "Fujifilm", "name": "Fujifilm film simulation LUTs (X and GFX)",
     "what": "Fujifilm's own F-Log, F-Log2 and F-Log2 C LUTs to its film simulations (ETERNA, PROVIA, Velvia, "
             "CLASSIC CHROME, REALA ACE, ACROS and more), one download per camera.",
     "url": "https://www.fujifilm-x.com/global/support/download/lut/"},
    {"maker": "ARRI", "name": "ARRI Look Library",
     "what": "ARRI's 87 looks as .cube files for LogC4 and LogC3, offered free for postproduction.",
     "url": "https://www.arri.com/look-library"},
    {"maker": "ARRI", "name": "ARRI LogC4 and LogC3 LUT packages",
     "what": "ARRI's official conversions from LogC to Rec.709 and other outputs.",
     "url": "https://www.arri.com/log-c"},
    {"maker": "Panasonic", "name": "Panasonic VariCam LUT Library",
     "what": "Panasonic's V-Log conversions and creative looks (the E-E.CUBE set is for grading).",
     "url": "https://pro-av.panasonic.net/en/cinema_camera_varicam_eva/support/lut/"},
    {"maker": "Panasonic", "name": "Panasonic LUMIX V-Log to V-709",
     "what": "Panasonic's V-Log to V-709 LUT for LUMIX cameras.",
     "url": "https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/lut/index.html"},
    {"maker": "RED", "name": "RED IPP2 output presets",
     "what": "RED's own output LUTs, which RED says can be used in third party software.",
     "url": "https://www.red.com/download/ipp2-output-presets"},
    {"maker": "RED", "name": "RED Creative LUT Kit",
     "what": "RED's creative looks (needs a free RED account on RED's site).",
     "url": "https://www.red.com/download/red-creative-lut-kit"},
    {"maker": "Nikon", "name": "Nikon N-Log LUT",
     "what": "Nikon's N-Log to Rec.709 LUT and four creative looks.",
     "url": "https://downloadcenter.nikonimglib.com/en/download/sw/258.html"},
]
OFFICIAL_NOTE = ("Each opens the maker's own download page in your browser, under the maker's own terms. NOLGIA does not "
                 "copy, change or ship these LUTs and is not affiliated with or endorsed by their makers.")


def _settings_path():
    return os.path.join(paths.config_dir(), "lut-folders.json")


def _checks_path():
    return os.path.join(paths.config_dir(), "lut-checks.json")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
    os.replace(temp, path)


def settings():
    """What the person chose about their LUTs (NOL-2862), in lut-folders.json: the folders they added (`folders`),
    the files they imported one by one (`files`), what each LUT is made for when they set it (`made_for`: path to an
    INPUTS key) and the LUTs they removed from the list (`hidden`). Never the LUTs themselves."""
    data = _read_json(_settings_path())
    out = {"folders": [f for f in data.get("folders", []) if isinstance(f, str) and f],
           "files": [f for f in data.get("files", []) if isinstance(f, str) and f],
           "hidden": [f for f in data.get("hidden", []) if isinstance(f, str) and f],
           "made_for": dict((k, v) for k, v in (data.get("made_for") or {}).items()
                            if isinstance(k, str) and v in INPUTS and v != "auto")}
    return out


def save_settings(data):
    clean = {}
    for key in ("folders", "files", "hidden"):
        unique, seen = [], set()
        for f in data.get(key, []):
            if f and same_path(f) not in seen:
                seen.add(same_path(f))
                unique.append(f)
        clean[key] = unique
    clean["made_for"] = dict(data.get("made_for") or {})
    _write_json(_settings_path(), clean)
    return clean


def same_path(path):
    """A path as the computer compares it (case and slashes on Windows), for finding one LUT twice."""
    return os.path.normcase(os.path.normpath(path))


def extra_folders():
    """The folders the person added (NOLGIA Grade window, or an agent's `folders`)."""
    return settings()["folders"]


def save_folders(folders):
    data = settings()
    data["folders"] = list(folders)
    return save_settings(data)["folders"]


# ---------------------------------------------------------------- checking a .cube before it is listed (NOL-2862)

MAX_POINTS = 129                 # LUT_3D_SIZE NOLGIA reads, at most (a 129 point cube is 2.1 million rows)
MAX_BYTES = 120 * 1024 * 1024    # a .cube larger than this is not read at all
CHECK_RULES = 2                  # raise it when check_cube refuses less than before, or says why in other words

BYTE_ORDER_MARK = b"\xef\xbb\xbf"  # some Windows programs put it, unseen, at the start of a text file
# DaVinci Resolve does not read a line with the mark before it. Before one of these two it then shows the clip with no
# look and no error; a title, a comment or an empty line there does no harm (21.1.1 on Windows, 2027-01-01).
LOST_AFTER_MARK = ("LUT_3D_SIZE", "LUT_3D_INPUT_RANGE")


def check_cube(path):
    """Read a whole .cube before it is listed: (facts, None) for a 3D LUT NOLGIA can use, else (None, why) in words
    for the Grade window. facts: points (LUT_3D_SIZE), rows, title, domain [min, max]. A 1D LUT, a 3D LUT with a 1D
    shaper, a size line that is missing or out of range, rows that are not three numbers or not points^3 of them, a
    byte order mark right before a line DaVinci Resolve needs, and a path it stops on are refused, each with its
    reason."""
    if not path.lower().endswith(".cube"):
        return None, "it is not a .cube file"
    try:
        st = os.stat(path)
    except OSError as err:
        return None, "it could not be read (%s)" % (err.strerror or err)
    if not os.path.isfile(path):
        return None, "it is not a file"
    if st.st_size > MAX_BYTES:
        return None, "it is %d MB, larger than a LUT NOLGIA reads (%d MB)" % (st.st_size // 1048576,
                                                                             MAX_BYTES // 1048576)
    size1 = size3 = None
    rows = 0
    title = ""
    marked = lost = False
    lo, hi = [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]
    try:
        with open(path, "rb") as handle:
            for number, raw in enumerate(handle, 1):
                if number == 1 and raw.startswith(BYTE_ORDER_MARK):
                    marked = True
                    raw = raw[len(BYTE_ORDER_MARK):]
                line = raw.strip()
                if not line or line[:1] == b"#":
                    continue
                if b"\x00" in line:
                    return None, "it is not a text file"
                first = line[:1]
                if first.isdigit() or first in b"-+.":
                    parts = line.split()
                    if len(parts) != 3:
                        return None, "line %d has %d numbers where a LUT row has 3" % (number, len(parts))
                    try:
                        values = [float(p) for p in parts]
                    except ValueError:
                        return None, "line %d is not three numbers (\"%s\")" % (
                            number, line.decode("utf-8", "replace")[:40])
                    if not all(math.isfinite(v) for v in values):
                        return None, "line %d has a number that is not finite" % number
                    rows += 1
                    continue
                words = line.decode("utf-8", "replace").split()
                key = words[0].upper()
                if marked and number == 1 and key in LOST_AFTER_MARK:
                    lost = True
                try:
                    if key == "LUT_3D_SIZE":
                        size3 = int(words[1])
                    elif key == "LUT_1D_SIZE":
                        size1 = int(words[1])
                    elif key == "DOMAIN_MIN":
                        lo = [float(v) for v in words[1:4]]
                    elif key == "DOMAIN_MAX":
                        hi = [float(v) for v in words[1:4]]
                    elif key == "LUT_3D_INPUT_RANGE":
                        lo, hi = [float(words[1])] * 3, [float(words[2])] * 3
                    elif key == "TITLE":
                        title = " ".join(words[1:]).strip('"')
                except (IndexError, ValueError):
                    return None, "its %s line (line %d) does not hold what a .cube needs there" % (words[0], number)
    except OSError as err:
        return None, "it could not be read (%s)" % (err.strerror or err)
    if size1 is not None and size3 is None:
        return None, "it is a 1D LUT, and a look needs a 3D one"
    if size1 is not None:
        return None, "it is a 3D LUT with a 1D shaper LUT before it, which NOLGIA does not read yet"
    if size3 is None:
        return None, "it has no LUT_3D_SIZE line, so it is not a 3D cube"
    if not 2 <= size3 <= MAX_POINTS:
        return None, "its LUT_3D_SIZE is %d: NOLGIA reads 2 to %d points a side" % (size3, MAX_POINTS)
    if rows != size3 ** 3:
        return None, "a cube of %d points needs %d rows and it has %d" % (size3, size3 ** 3, rows)
    if len(lo) != 3 or len(hi) != 3 or any(b <= a for a, b in zip(lo, hi)):
        return None, "its DOMAIN_MAX is not above its DOMAIN_MIN"
    if lost:
        return None, ("it starts with an invisible mark (a byte order mark), and DaVinci Resolve then shows no look at "
                      "all: save it in a text editor as UTF-8 without BOM, then import it again")
    if not path_is_safe(path):
        return None, ("its folder or file name has a bracket, comma, semicolon or quote: DaVinci Resolve stops with "
                      "an error on a DCTL that points at such a path, so move or rename it, then import it again")
    return {"points": size3, "rows": rows, "title": title, "domain": [lo, hi]}, None


def _stamp(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return "%d:%d" % (st.st_size, int(st.st_mtime))


class Checks(object):
    """check_cube's answers kept on disk by the file's size and time (lut-checks.json), so a LUT the person brought in
    is read whole once, not every time the list is made. A refusal made under older rules is read again."""

    def __init__(self):
        self.data = _read_json(_checks_path())
        self.changed = False

    def check(self, path):
        stamp = _stamp(path)
        known = self.data.get(same_path(path))
        if (stamp is not None and isinstance(known, dict) and known.get("stamp") == stamp
                and (known.get("why") is None or known.get("rules") == CHECK_RULES)):
            return known.get("facts"), known.get("why")
        facts, why = check_cube(path)
        if stamp is not None:
            self.data[same_path(path)] = {"stamp": stamp, "facts": facts, "why": why, "rules": CHECK_RULES}
            self.changed = True
        return facts, why

    def save(self):
        if self.changed:
            if len(self.data) > 4 * MAX_FILES:  # the oldest answers go first
                for key in list(self.data)[:len(self.data) - 4 * MAX_FILES]:
                    self.data.pop(key, None)
            try:
                _write_json(_checks_path(), self.data)
            except OSError:
                pass
            self.changed = False


def _cubes_in(folder, limit=MAX_FILES):
    out = []
    for base, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for f in sorted(files):
            if f.lower().endswith(".cube") and not f.startswith("."):
                out.append(os.path.join(base, f))
                if len(out) >= limit:
                    return out
    return out


def clean_path(text):
    """A path as a person pastes it or a dialog gives it: quotes and spaces around it gone, ~ expanded."""
    text = (text or "").strip().strip('"').strip("'").strip()
    return os.path.abspath(os.path.expanduser(text)) if text else ""


def import_paths(given, lut_dirs=None):
    """Import looks (NOL-2862): .cube files and folders of them, read in place. Each file is read whole first
    (check_cube); a bad one is refused by name with the reason. A good file goes on the list of imported files and a
    folder with at least one good LUT on the list of folders; anything the person removed before comes back. Nothing is
    copied. Returns {"added": [paths], "already": [paths], "refused": [(path, why)], "folders": [{folder, luts,
    refused}]}."""
    data = settings()
    checks = Checks()
    listed = set(same_path(e["path"]) for e in index(lut_dirs=lut_dirs))
    hidden = set(same_path(h) for h in data["hidden"])
    report = {"added": [], "already": [], "refused": [], "folders": []}

    def bring_back(path):
        if same_path(path) in hidden:
            hidden.discard(same_path(path))
            data["hidden"] = [h for h in data["hidden"] if same_path(h) != same_path(path)]
            return True
        return False

    for raw in given:
        path = clean_path(raw)
        if not path:
            continue
        if os.path.isdir(path):
            cubes = _cubes_in(path)
            good, bad = [], []
            for cube in cubes:
                facts, why = checks.check(cube)
                (bad.append((cube, why)) if why else good.append(cube))
            report["refused"].extend(bad)
            for cube in good:
                bring_back(cube)
            if good and same_path(path) not in set(same_path(f) for f in data["folders"]):
                data["folders"].append(path)
            report["folders"].append({"folder": path, "luts": len(good), "refused": len(bad),
                                      "found": len(cubes)})
            continue
        if not os.path.isfile(path):
            report["refused"].append((path, "there is no such file or folder on this computer"))
            continue
        facts, why = checks.check(path)
        if why:
            report["refused"].append((path, why))
            continue
        came_back = bring_back(path)
        if same_path(path) in listed and not came_back:
            report["already"].append(path)
            continue
        if same_path(path) not in set(same_path(f) for f in data["files"]):
            data["files"].append(path)
        report["added"].append(path)
    checks.save()
    save_settings(data)
    return report


def set_made_for(path, space):
    """What a LUT is made for, as the person sets it (the Grade window's Made for): kept by its path, used wherever the
    LUT is listed, and by `lut_input` "auto". "auto" (or None) forgets the choice."""
    if space not in INPUTS:
        raise ValueError("made for one of: %s" % ", ".join(INPUTS))
    data = settings()
    choices = dict((k, v) for k, v in data["made_for"].items() if same_path(k) != same_path(path))
    if space and space != "auto":
        choices[path] = space
    data["made_for"] = choices
    save_settings(data)


def remove(path, lut_dirs=None):
    """Take a LUT off the list (the Grade window's Remove from the list). The file itself stays where it is, untouched.
    Returns what happened in words: the file, and the folder it came with when that was its last LUT on the list."""
    data = settings()
    key = same_path(path)
    data["files"] = [f for f in data["files"] if same_path(f) != key]
    if key not in set(same_path(h) for h in data["hidden"]):
        data["hidden"].append(path)
    gone = []
    hidden = set(same_path(h) for h in data["hidden"])
    for folder in list(data["folders"]):
        inside = set(same_path(c) for c in _cubes_in(folder))
        if key in inside and inside <= hidden:
            # its last LUT on the list: the folder goes off the list, and its files need hiding no more (unless they
            # are in DaVinci Resolve's own LUT folder too, which is always listed)
            data["folders"] = [f for f in data["folders"] if same_path(f) != same_path(folder)]
            data["hidden"] = [h for h in data["hidden"] if same_path(h) not in inside or _in_resolve(h, lut_dirs)]
            gone.append(folder)
    save_settings(data)
    return gone


def _in_resolve(path, lut_dirs=None):
    """Whether a LUT is in one of DaVinci Resolve's own LUT folders (so it stays listed unless hidden)."""
    key = same_path(path)
    for root in (lut_dirs if lut_dirs is not None else paths.lut_dirs()):
        if root and key.startswith(same_path(root) + os.sep):
            return True
    return False


def _header(path):
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEADER_BYTES).decode("utf-8", "replace")
    except OSError:
        return "", False
    lines = [l.strip() for l in head.splitlines()]
    text = "\n".join(l for l in lines if l and not re.match(r"^[-0-9.eE+\s]+$", l))
    is3d = "LUT_3D_SIZE" in head
    return text, is3d


def unread_domain(path):
    """The input range a .cube gives in DOMAIN_MIN and DOMAIN_MAX, as (min, max) of three numbers each, when NOLGIA's
    DCTL has to apply it; None when there is nothing to do. DaVinci Resolve passes over both lines and reads the table
    at 0 to 1, but it does use LUT_3D_INPUT_RANGE (read from its own stills: 21.1.1 on Windows, 2027-01-01)."""
    lo, hi = [0.0] * 3, [1.0] * 3
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            for line in handle:
                words = line.split()
                if not words or words[0][0] == "#":
                    continue
                key = words[0].upper()
                if key[0].isdigit() or key[0] in "-+.":
                    break  # the table starts: a .cube has its settings before it
                if key == "LUT_3D_INPUT_RANGE":
                    return None
                if key == "DOMAIN_MIN":
                    lo = [float(v) for v in words[1:4]]
                elif key == "DOMAIN_MAX":
                    hi = [float(v) for v in words[1:4]]
    except (OSError, ValueError):
        return None
    if len(lo) != 3 or len(hi) != 3 or any(b <= a for a, b in zip(lo, hi)) or (lo, hi) == ([0.0] * 3, [1.0] * 3):
        return None
    return lo, hi


KEYS = (
    ("cineon", (r"input:\s*cineon", r"cineon")),
    ("logc4", (r"logc4", r"log\s?c4", r"awg4")),
    ("logc3", (r"logc3", r"log\s?c3", r"logc", r"log-c", r"alexa")),
    ("slog3sg3", (r"s-?log3[\s_/-]*s-?gamut3(?![\s._-]*cine)",)),
    ("slog3", (r"s-?log3",)),
    ("log3g10", (r"log3g10",)),
    ("vlog", (r"v-?log",)),
    ("clog3", (r"c-?log\s?3", r"canon\s?log\s?3", r"canonlog3")),
    ("clog2", (r"c-?log\s?2", r"canon\s?log\s?2", r"canonlog2")),
    ("bmdfilm5", (r"gen\s?5 film", r"film gen\s?5", r"gen5", r"generation 5")),
    ("applelog", (r"apple\s?log",)),
    ("flog2c", (r"f-?log\s?2\s?c", r"flog2c")),
    ("flog2", (r"f-?log\s?2", r"flog2")),
    ("unsupported", (r"d-?log\s?m", r"dlogm", r"redlog", r"\bhlg\b",
                     r"\bpq\b", r"st\s?2084", r"blackmagic .*film", r"\bbmd .*film", r"\bfilm to (video|rec|extended)")),
    ("flog", (r"f-?log",)),
    ("dlog", (r"d-?log",)),
    ("nlog", (r"n-?log",)),
    ("acescct", (r"acescct",)),
    ("dwg", (r"davinci\s?wide\s?gamut", r"dwg", r"davinci intermediate")),
)


def detect_input(name, header):
    """What a LUT takes in, from its header, title and file name: (input, how)."""
    m = re.search(r"input\s*:\s*([^\n]+)", header, re.I)
    sources = []
    if m:
        sources.append(("its header", m.group(1)))
    for key in ("TITLE", "BMD_TITLE"):
        t = re.search(key + r'\s+"?([^"\n]+)', header)
        if t:
            sources.append(("its title", t.group(1)))
    sources.append(("its file name", name))
    sources.append(("its comments", header))
    for how, text in sources:
        low = text.lower()
        # "X to Y": only the part before " to " names the input
        part = re.split(r"\s(?:to|2)\s|to(?=[A-Z0-9])", text, maxsplit=1)[0].lower() if how != "its comments" else low
        for space, patterns in KEYS:
            if any(re.search(p, part) for p in patterns):
                return space, how
        if how != "its comments" and re.search(r"(?<![a-z])log(?![a-z])", part):
            return "unsupported", how  # a camera log NOLGIA has no transform for (L-Log, OM-Log, Samsung Log...)
        if how != "its comments" and re.search(r"rec\.?\s?709|bt\.?709|\b709\b", part):
            return "rec709", how
    return "rec709", "assumed: nothing in the LUT names a log input, so it is taken as a Rec.709 look"


UNSAFE = set("(),;\"'")


def path_is_safe(path):
    """Whether a DCTL can point at this file: DaVinci Resolve 21.1.1 stops with an "Error Processing DaVinci CTL"
    dialog (which holds Resolve until someone clicks OK) on a DEFINE_LUT path with a bracket or comma in it."""
    return not (set(path) & UNSAFE)


def _display_output(header, name):
    low = (header + " " + name).lower()
    if "dci-p3" in low or "p3" in name.lower().split()[0:1]:
        return "dci-p3"
    return "rec709"


def _entry(path, root, group):
    name = os.path.splitext(os.path.basename(path))[0]
    header, is3d = _header(path)
    if not is3d:
        return None
    space, how = detect_input(name, header)
    rel = os.path.relpath(path, root).replace("\\", "/") if root else path
    entry = {"id": "lut-" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:10], "name": name, "group": group,
             "folder": os.path.dirname(rel) if root else os.path.dirname(path), "path": path, "input": space,
             "input_found_by": how, "output": "dwg" if space == "dwg" else ("acescct" if space == "acescct" else
                                                                             _display_output(header, name))}
    if group == INSTALLED and name.lower().startswith("dci-p3"):
        entry["output"] = "dci-p3"
    if not path_is_safe(path):
        entry["input"] = "unsupported"
        entry["note"] = ("its folder or file name has a bracket, comma, semicolon or quote: DaVinci Resolve stops with an "
                         "error on a DCTL that points at such a path, so move or rename it to use it here")
        return entry
    if space == "unsupported":
        entry["input"] = "unsupported"
        entry["note"] = ("takes a log NOLGIA cannot convert to yet (an older Blackmagic Film, D-Log M, "
                         "REDlogFilm or an HDR signal); give `lut_input` if you know it is one NOLGIA has")
    if entry["output"] == "dci-p3":
        entry["note"] = "made for a DCI-P3 display; NOLGIA's grade ends in Rec.709, so use the Rec709 version"
    return entry


def _walk(folder, out, root, group_for, limit):
    for base, dirs, files in os.walk(folder):
        rel_top = os.path.relpath(base, root).replace("\\", "/").split("/")[0] if root else ""
        if root and rel_top in SKIP:
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (root and base == root and d in SKIP))
        for f in sorted(files):
            if not f.lower().endswith(".cube"):
                continue
            if len(out) >= limit:
                return
            path = os.path.join(base, f)
            entry = _entry(path, root, group_for(rel_top))
            if entry:
                out.append(entry)


CHOSEN = "your choice (Made for, in the NOLGIA Grade window)"
LABELS = {"rec709": "Rec.709 (a look for a normal picture)", "cineon": "Cineon log (film print LUTs)",
          "dwg": "DaVinci Wide Gamut / Intermediate", "acescct": "ACEScct", "unsupported": "not known"}


def input_label(space):
    """What a LUT is made for, in words: a camera's log by its name (colour.CAMERAS), else LABELS."""
    from . import colour as C
    if space in C.CAMERAS:
        return C.CAMERAS[space][0]
    return LABELS.get(space, space)


def made_for_choices():
    """The Grade window's Made for menu: (INPUTS key, words), Rec.709 and Cineon first, the camera logs, then the
    working spaces."""
    ends = ("rec709", "cineon", "dwg", "acescct")
    order = ["rec709", "cineon"] + [k for k in INPUTS if k != "auto" and k not in ends] + ["dwg", "acescct"]
    return [(k, input_label(k)) for k in order]


def _choice(entry, made_for):
    """The entry with what the person set it to be made for (made_for: same_path(path) to an INPUTS key), if they did:
    their choice wins over what NOLGIA read (NOL-2862). A path DaVinci Resolve stops on stays refused."""
    space = made_for.get(same_path(entry["path"])) if entry is not None else None
    if not space or not path_is_safe(entry["path"]):
        return entry
    read = entry["input"]
    entry["read_as"] = read
    entry["input"] = space
    entry["input_found_by"] = CHOSEN
    if space in ("dwg", "acescct"):
        entry["output"] = space
    elif entry.get("output") != "dci-p3":
        entry["output"] = "rec709"
    if read == "unsupported" and entry.get("output") != "dci-p3":
        entry.pop("note", None)
    return entry


def index(lut_dirs=None, folders=None, limit=MAX_FILES, files=None):
    """Every 3D .cube LUT in Resolve's LUT folders, the added folders and the files the person imported, grouped.
    The person's own (added folders, imported files: `imported`) are read whole once (check_cube, kept by Checks) and
    a bad one is left out; what the person set a LUT to be made for wins over what NOLGIA reads; a LUT the person
    removed from the list is left out; each file is listed once."""
    data = settings()
    out = []
    seen = set()
    for root in (lut_dirs if lut_dirs is not None else paths.lut_dirs()):
        if not os.path.isdir(root) or root in seen:
            continue
        seen.add(root)
        _walk(root, out, root, lambda top: INSTALLED if top in SHIPPED else YOURS, limit)
    for folder in (folders if folders is not None else data["folders"]):
        if os.path.isdir(folder) and folder not in seen:
            seen.add(folder)
            before = len(out)
            _walk(folder, out, None, lambda top: YOURS, limit)
            for e in out[before:]:
                e["imported"] = "folder"
    for path in (files if files is not None else data["files"]):
        if len(out) < limit and os.path.isfile(path):
            e = _entry(path, None, YOURS)
            if e is not None:
                e["imported"] = "file"
                out.append(e)
    hidden = set(same_path(h) for h in data["hidden"])
    made_for = dict((same_path(k), v) for k, v in data["made_for"].items())
    checks = Checks()
    kept, listed = [], set()
    for e in out:
        key = same_path(e["path"])
        if key in listed or key in hidden:
            continue
        if e.get("imported"):
            facts, why = checks.check(e["path"])
            if why:
                continue  # refused by name when it was imported (import_paths)
            e["facts"] = facts
        listed.add(key)
        kept.append(_choice(e, made_for))
    checks.save()
    kept.sort(key=lambda e: (e["group"] != INSTALLED, e["folder"].lower(), e["name"].lower()))
    return kept


def find(key, entries):
    """A LUT by id, name, relative or absolute path."""
    if not key:
        return None
    k = key.strip()
    for e in entries:
        if k in (e["id"], e["name"], e["path"]) or k.replace("\\", "/") == (e["folder"] + "/" + e["name"]).lstrip("/") \
                or k.replace("\\", "/").lower().endswith((e["folder"] + "/" + e["name"] + ".cube").lower()):
            return e
    if os.path.isfile(k) and k.lower().endswith(".cube"):
        return _choice(_entry(k, None, YOURS), dict((same_path(p), v) for p, v in settings()["made_for"].items()))
    return None


# ---------------------------------------------------------------- the same in Python (tests, previews)

def read_cube(path):
    """(size, [(r, g, b)] in red-fastest order, domain min, domain max) of a 3D .cube."""
    size, data, lo, hi = None, [], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("LUT_3D_SIZE"):
                size = int(s.split()[1])
            elif s.startswith("DOMAIN_MIN"):
                lo = [float(v) for v in s.split()[1:4]]
            elif s.startswith("DOMAIN_MAX"):
                hi = [float(v) for v in s.split()[1:4]]
            elif s.startswith("LUT_3D_INPUT_RANGE"):
                a, b = (float(v) for v in s.split()[1:3])
                lo, hi = [a] * 3, [b] * 3
            elif s[0].isdigit() or s[0] in "-.":
                parts = s.split()
                if len(parts) == 3:
                    data.append(tuple(float(v) for v in parts))
    return size, data, lo, hi


def cube_function(path):
    size, data, lo, hi = read_cube(path)
    n = size - 1

    def at(i, j, k):
        return data[i + j * size + k * size * size]

    def f(rgb):
        idx = [max(0.0, min(1.0, (c - lo[d]) / (hi[d] - lo[d]))) * n for d, c in enumerate(rgb)]
        i0 = [min(int(x), n - 1) for x in idx]
        t = [x - i for x, i in zip(idx, i0)]
        out = [0.0, 0.0, 0.0]
        for dz in (0, 1):
            for dy in (0, 1):
                for dx in (0, 1):
                    w = (t[0] if dx else 1 - t[0]) * (t[1] if dy else 1 - t[1]) * (t[2] if dz else 1 - t[2])
                    if w:
                        v = at(i0[0] + dx, i0[1] + dy, i0[2] + dz)
                        out = [o + w * c for o, c in zip(out, v)]
        return out
    return f


def wrap_python(lut, space, strength):
    """The strength DCTL in Python: DWG/DI in and out (lut: a function on the LUT's own input)."""
    from . import colour as C
    enc = {"cineon": C.cineon_encode}
    gam = {"cineon": "rec709"}
    for cam, (_label, curve, gamut) in C.CAMERAS.items():
        enc[cam] = C.CURVES[curve][1]
        gam[cam] = gamut

    def f(rgb):
        if space == "dwg":
            o = lut(rgb)
        elif space == "acescct":
            o = C.acescct_to_dwg(lut(C.dwg_to_acescct(rgb)))
        else:
            if space == "rec709":
                code = C.dwg_to_display(rgb)
            else:
                lin = C.mat_vec(C.gamut_matrix("dwg", gam[space]), [C.di_decode(c) for c in rgb])
                if space == "cineon":
                    lin = [max(v, 0.0) for v in C.gamut_compress(lin)]
                code = [enc[space](v) for v in lin]
            o = C.display_to_dwg(lut(code))
        return [a + (b - a) * strength for a, b in zip(rgb, o)]
    return f
