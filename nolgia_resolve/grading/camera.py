# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Which camera shot each clip, and the log its CST IN converts from (NOL-2868).

Each clip gets an answer: `camera` (an id of colour.CAMERAS, one of MAKER_LUTS, "rec709" for a picture that is not
log, or None), `found_by` (the signal, in words) and `sure`. An answer is sure only when the camera's own metadata
names its log, or when the clip's picture measures clearly as log or not and that leaves one camera. Anything else
is not sure: it carries `choices` and `ask` (the clip and the choices, in words), and the grade asks instead of
guessing.

The signals, in this order:
  1. DaVinci Resolve's clip properties, every one (Camera Type, Camera Manufacturer, Gamma Notes, Color Space
     Notes, ...). A log named in the camera's own properties is sure; one in a name or a note a person typed (Clip
     Name, Comments, Keywords, Description) is a hint the picture must confirm.
  2. The file's own metadata, read in plain Python from its MP4 or QuickTime boxes (container_facts): the make and
     model (QuickTime's user data, Apple's metadata keys), and Sony's NonRealTimeMeta XML, which names the gamma and
     the primaries the camera recorded. Only the boxes needed are read, MAX_BYTES at most.
  3. A sidecar: the XML a Sony camera writes beside the clip.
  4. The file name: a camera's pattern (DJI_0001.MP4, C0077.MP4, A001C002) names the maker, never the gamma.
  5. The picture (log_verdict): a log recording has no deep blacks, a low top and little color for its contrast.

A log that DaVinci Resolve's Color Space Transform does not have (MAKER_LUTS: DJI D-Log M, OM System OM-Log400)
comes in through the maker's own conversion LUT, found on this computer (maker_lut); a log neither has is refused
by name (UNMAPPED).
"""

import os
import re
import struct

from . import colour as C
from . import userluts

MAX_BYTES = 4 * 1024 * 1024    # the most read from one file's boxes
MAX_BOX = 512 * 1024           # the most read from one box (an XML or a text)

# Logs DaVinci Resolve 21.1.1's Color Space Transform does not have (its names, read from Resolve.exe, have no
# D-Log M and no OM-Log): CST IN is the maker's own conversion LUT, from its log to Rec.709.
MAKER_LUTS = {
    "dlogm": {"name": "DJI D-Log M", "maker": "DJI", "lut": (r"(?<![a-z])d-?log[\s_-]?m(?![a-z])",),
              "get": "DJI's own D-Log M to Rec.709 LUT, from the download page of the camera on DJI's site"},
    "omlog400": {"name": "OM System OM-Log400", "maker": "OM System", "lut": (r"om-?log\s?400",),
                 "get": "the OM-Log400 to BT.709 LUT that DaVinci Resolve installs in its LUT folder (Olympus), or "
                        "OM System's own from its site"},
}

# A log named in text -> its camera. Order matters: D-Log M before D-Log, F-Log2 C before F-Log2 before F-Log, Log C4
# before LogC, Canon Log 3 and 2 before Canon Log.
LOG_WORDS = (
    ("dlogm", (r"(?<![a-z])d-?log[\s_-]?m(?![a-z])",)),
    ("omlog400", (r"om-?log",)),
    ("log3g10", (r"log3g10", r"log3-g10", r"red\s?wide\s?gamut", r"redwidegamut", r"\brwg\b")),
    ("logc4", (r"log\s?-?c\s?4", r"\bawg4\b", r"arri wide gamut 4")),
    ("logc3", (r"log\s?-?c\s?3", r"logc(?![a-z]|\s?4)", r"log-c(?![a-z]|\s?4)", r"\bawg3\b", r"arri wide gamut 3")),
    ("slog3", (r"(?<![a-z])s-?log\s?3",)),
    ("vlog", (r"(?<![a-z])v-?log",)),
    ("clog3", (r"(?<![a-z])c-?log\s?3", r"canon\s?log\s?3")),
    ("clog2", (r"(?<![a-z])c-?log\s?2", r"canon\s?log\s?2")),
    ("bmdfilm5", (r"blackmagic design film", r"film gen\s?5", r"gen\s?5 film", r"\bbmd\s?film", r"blackmagic film")),
    ("applelog", (r"apple\s?log",)),
    ("flog2c", (r"(?<![a-z])f-?log\s?2\s?c", r"(?<![a-z])f-?gamut\s?c")),
    ("flog2", (r"(?<![a-z])f-?log\s?2",)),
    ("flog", (r"(?<![a-z])f-?log",)),
    ("dlog", (r"(?<![a-z])d-?log", r"(?<![a-z])d-?gamut")),
    ("nlog", (r"(?<![a-z])n-?log",)),
)
# Logs and signals NOLGIA has no CST IN for: refused by name, never taken for another.
UNMAPPED = (
    ("Sony S-Log2", (r"(?<![a-z])s-?log\s?2",)),
    ("Sony S-Log", (r"(?<![a-z])s-?log(?!\s?[23])",)),
    ("Leica L-Log", (r"(?<![a-z])l-?log",)),
    ("Samsung Log", (r"samsung\s?log",)),
    ("REDlogFilm", (r"redlog\s?film",)),
    ("Canon Log", (r"canon\s?log(?!\s?[23])", r"\bc-?log(?!\s?[23])")),
    ("HLG", (r"\bhlg\b", r"hybrid\s?log")),
    ("PQ", (r"\bpq\b", r"st\.?\s?2084")),
)
REC709_WORDS = (r"rec\.?\s?709", r"bt\.?\s?709", r"\bitu709\b", r"s-?cinetone")

# The makers, by the words their files use for them -> (the name a person reads, the logs NOLGIA maps for them).
MAKERS = (
    ("sony", "Sony", ("slog3", "slog3sg3")),
    ("dji", "DJI", ("dlogm", "dlog")),
    ("red", "RED", ("log3g10",)),
    ("blackmagic", "Blackmagic Design", ("bmdfilm5",)),
    ("canon", "Canon", ("clog3", "clog2")),
    ("arri", "ARRI", ("logc4", "logc3")),
    ("panasonic", "Panasonic", ("vlog",)),
    ("fujifilm", "Fujifilm", ("flog2", "flog", "flog2c")),
    ("nikon", "Nikon", ("nlog",)),
    ("apple", "Apple", ("applelog",)),
    ("om digital", "OM System", ("omlog400",)),
    ("om system", "OM System", ("omlog400",)),
    ("olympus", "OM System", ("omlog400",)),
)
# A model that records one of its maker's logs only, as the person reporting the camera named it: DJI's Osmo
# cameras record D-Log M (NOL-2868: "DJI Osmo, DJI Log M" are not in Resolve's Color Space Transform).
MODEL_LOGS = (("DJI", r"\bosmo\b", "dlogm"),)

# File name patterns -> the maker (a hint: never the gamma).
NAME_PATTERNS = (
    (r"^dji_\d{4}", "DJI", "DJI_0001"),
    (r"^c\d{4}\.mp4$", "Sony", "C0001.MP4"),
    (r"^c\d{4}m01\.xml$", "Sony", "C0001M01.XML"),
)
EXTENSIONS = ((".r3d", "RED"), (".braw", "Blackmagic Design"), (".ari", "ARRI"), (".arx", "ARRI"), (".crm", "Canon"))
CINEMA_NAME = r"^[a-z]\d{3}_?c\d{3}"  # A001C002, A001_C002: ARRI, RED, Canon and Blackmagic all name clips so

# Resolve's clip properties a camera fills from its own metadata (a log named in one is sure), the ones a person
# types (a hint), and the ones that never name a camera.
CAMERA_PROPERTIES = ("Gamma Notes", "Color Space Notes", "Camera Type", "Camera Manufacturer", "Camera Notes",
                     "Camera ID", "Camera Serial #", "Camera #", "Camera Firmware", "Input Color Space", "Video Codec",
                     "Format", "Lens Type", "ISO", "White Point (Kelvin)")
TYPED_PROPERTIES = ("Clip Name", "Comments", "Description", "Keywords", "Scene", "Shot", "Take", "Good Take",
                    "Roll/Card", "Reel Name", "Angle")
NOT_A_CAMERA = ("File Path", "File Name", "Date Created", "Date Modified", "Start TC", "End TC", "Duration",
                "Frames", "Start", "End", "Usage", "Data Level", "Audio Codec", "Audio Ch", "Sample Rate",
                "Bit Depth", "Field Dominance", "Super Scale", "Proxy", "Proxy Media Path", "Alpha mode",
                "Offline Reference", "Optimized Media", "Type", "Flags", "Sync Audio", "In", "Out", "PAR",
                "Resolution", "FPS", "Drop frame", "Enable Deinterlacing", "Noise Reduction", "H-FLIP", "V-FLIP")


def _find(patterns, text):
    return any(re.search(p, text) for p in patterns)


def log_in_text(text):
    """("camera", id) or ("unmapped", name) for the first log a text names, else (None, None)."""
    low = (text or "").lower()
    if not low.strip():
        return None, None
    for camera, patterns in LOG_WORDS:
        if _find(patterns, low):
            if camera == "slog3" and re.search(r"s-?gamut\s?3(?![\s._-]*cine)", low):
                return "camera", "slog3sg3"
            return "camera", camera
    for name, patterns in UNMAPPED:
        if _find(patterns, low):
            return "unmapped", name
    return None, None


def says_rec709(text):
    return _find(REC709_WORDS, (text or "").lower())


def maker_of(text):
    """(maker, its logs) for a make or a name that says one, else (None, ())."""
    low = (text or "").lower()
    for word, name, logs in MAKERS:
        if re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(word), low):
            return name, logs
    return None, ()


def label(camera):
    if camera == "rec709":
        return "Rec.709 (not log)"
    if camera in MAKER_LUTS:
        return MAKER_LUTS[camera]["name"]
    if camera in C.CAMERAS:
        return C.CAMERAS[camera][0]
    return str(camera)


# ------------------------------------------------------------------ the file's own boxes

def _read_box_header(handle, end):
    here = handle.tell()
    if end - here < 8:
        return None
    head = handle.read(8)
    if len(head) < 8:
        return None
    size, kind = struct.unpack(">I4s", head)
    header = 8
    if size == 1:
        big = handle.read(8)
        if len(big) < 8:
            return None
        size = struct.unpack(">Q", big)[0]
        header = 16
    elif size == 0:
        size = end - here
    if size < header or here + size > end:
        return None
    return kind, here, size, header


def _text(data):
    return data.decode("utf-8", "replace").replace("\x00", "").strip()


def container_facts(path, limit=MAX_BYTES):
    """What an MP4 or QuickTime file says about its camera, from its boxes: {"make", "model", "xml", "keys" (Apple's
    metadata keys), "texts" (user data), "read": bytes read}. Reads the box headers and only the small boxes that
    carry metadata (moov/udta, moov/meta, uuid and xml boxes), never the media, and at most `limit` bytes."""
    out = {"make": None, "model": None, "xml": None, "keys": {}, "texts": {}, "read": 0}
    try:
        size = os.path.getsize(path)
        handle = open(path, "rb")
    except OSError as err:
        out["error"] = str(err)
        return out
    budget = [limit]

    def take(n):
        n = min(n, budget[0], MAX_BOX)
        if n <= 0:
            return b""
        data = handle.read(n)
        budget[0] -= len(data)
        out["read"] += len(data)
        return data

    def boxes(start, end):
        handle.seek(start)
        while budget[0] > 0:
            h = _read_box_header(handle, end)
            if h is None:
                return
            kind, at, length, header = h
            out["read"] += header
            budget[0] -= header
            yield kind, at + header, at + length
            handle.seek(at + length)

    def meta(start, end, quicktime_style):
        # ISO's meta is a full box (four bytes of version and flags first); QuickTime's is not.
        if not quicktime_style:
            start += 4
        keys = []
        for kind, a, b in list(boxes(start, end)):
            if kind == b"keys":
                handle.seek(a)
                data = take(b - a)
                if len(data) >= 8:
                    count = struct.unpack(">I", data[4:8])[0]
                    p = 8
                    for _ in range(count):
                        if p + 8 > len(data):
                            break
                        n = struct.unpack(">I", data[p:p + 4])[0]
                        keys.append(_text(data[p + 8:p + n]))
                        p += max(n, 8)
            elif kind == b"ilst":
                for item, ia, ib in list(boxes(a, b)):
                    index = struct.unpack(">I", item)[0]
                    value = None
                    for sub, sa, sb in list(boxes(ia, ib)):
                        if sub == b"data":
                            handle.seek(sa)
                            value = _text(take(sb - sa)[8:])
                    if value is None:
                        continue
                    if 1 <= index <= len(keys):
                        out["keys"][keys[index - 1]] = value
                    else:
                        out["texts"][item.decode("latin-1")] = value
            elif kind in (b"xml ", b"uuid"):
                found(kind, a, b)

    def found(kind, a, b):
        handle.seek(a)
        data = take(b - a)
        text = _text(data[4:] if kind == b"xml " else data[16:] if kind == b"uuid" else data)
        if "NonRealTimeMeta" in text and out["xml"] is None:
            out["xml"] = text[text.find("<"):]

    def udta(start, end):
        for kind, a, b in list(boxes(start, end)):
            name = kind.decode("latin-1")
            if kind == b"meta":
                handle.seek(a)
                meta(a, b, take(8)[4:8] == b"hdlr")
            elif kind[:1] == b"\xa9" and b - a <= 4096:
                handle.seek(a)
                data = take(b - a)
                # QuickTime text: a 16-bit length and a 16-bit language, then the text; MP4 writers use a data box.
                if data[4:8] == b"data":
                    value = _text(data[16:])
                else:
                    n = struct.unpack(">H", data[:2])[0] if len(data) >= 4 else 0
                    value = _text(data[4:4 + n])
                out["texts"][name] = value
            elif kind in (b"xml ", b"uuid"):
                found(kind, a, b)

    try:
        with handle:
            for kind, a, b in list(boxes(0, size)):
                if kind == b"moov":
                    for sub, sa, sb in list(boxes(a, b)):
                        if sub == b"udta":
                            udta(sa, sb)
                        elif sub == b"meta":
                            handle.seek(sa)
                            meta(sa, sb, take(8)[4:8] == b"hdlr")
                        elif sub in (b"uuid", b"xml "):
                            found(sub, sa, sb)
                elif kind == b"meta":
                    handle.seek(a)
                    meta(a, b, take(8)[4:8] == b"hdlr")
                elif kind in (b"uuid", b"xml "):
                    found(kind, a, b)
    except (OSError, struct.error, ValueError) as err:
        out["error"] = str(err)
    keys = dict((k.lower(), v) for k, v in out["keys"].items())
    out["make"] = (keys.get("com.apple.quicktime.make") or out["texts"].get("\xa9mak") or keys.get("make") or None)
    out["model"] = (keys.get("com.apple.quicktime.model") or out["texts"].get("\xa9mod")
                    or out["texts"].get("\xa9mdl") or keys.get("model") or None)
    if out["xml"]:
        sony = sony_xml(out["xml"])
        out["make"] = out["make"] or sony.get("make")
        out["model"] = out["model"] or sony.get("model")
    return out


def _xml_value(xml, name):
    for pattern in (r'name="%s"\s+value="([^"]*)"' % name, r'<%s[^>]*\bvalue="([^"]*)"' % name):
        m = re.search(pattern, xml)
        if m:
            return m.group(1)
    return None


def sony_xml(xml):
    """{"make", "model", "gamma", "primaries"} from Sony's NonRealTimeMeta XML (in the file or its sidecar)."""
    out = {}
    m = re.search(r'<Device\b[^>]*>', xml or "")
    if m:
        for key, attr in (("make", "manufacturer"), ("model", "modelName")):
            v = re.search(r'\b%s="([^"]*)"' % attr, m.group(0))
            if v:
                out[key] = v.group(1)
    for key, name in (("gamma", "CaptureGammaEquation"), ("primaries", "CaptureColorPrimaries")):
        value = _xml_value(xml or "", name)
        if value:
            out[key] = value
    return out


def sony_camera(facts):
    """(camera or ("unmapped", name), words) from Sony's gamma and primaries; (None, None) when they say none."""
    gamma = (facts.get("gamma") or "").lower()
    primaries = (facts.get("primaries") or "").lower()
    if not gamma:
        return None, None
    words = "CaptureGammaEquation %s%s" % (facts["gamma"], (", CaptureColorPrimaries %s" % facts["primaries"])
                                            if facts.get("primaries") else "")
    if "s-log3" in gamma or "slog3" in gamma:
        if "cine" in primaries or (not primaries and gamma.endswith("cine")):
            return "slog3", words
        if "s-gamut3" in primaries or "sgamut3" in primaries or not primaries:
            return "slog3sg3", words
        return ("unmapped", "Sony S-Log3 with %s" % facts["primaries"]), words
    kind, name = log_in_text(gamma)
    if kind == "unmapped":
        return ("unmapped", name), words
    if kind == "camera":
        return name, words
    return "rec709", words  # Sony's picture profiles that are not log: rec709, s-cinetone, cine1 to cine4, still


def sony_sidecar(path):
    """The camera's own sidecar next to a Sony clip (NonRealTimeMeta XML), or ""."""
    if not path:
        return ""
    stem, _ = os.path.splitext(path)
    for candidate in (stem + "M01.XML", stem + ".XML", stem + "M01.xml", stem + ".xml"):
        try:
            with open(candidate, "r", encoding="utf-8", errors="replace") as handle:
                return handle.read(MAX_BOX)
        except OSError:
            continue
    return ""


def name_hint(path, clip_name=""):
    """(maker, the pattern) a file name's pattern says, else (None, None). Never the gamma."""
    base = os.path.basename(path or clip_name or "").lower()
    for ext, maker in EXTENSIONS:
        if base.endswith(ext):
            return maker, "a %s file" % ext
    for pattern, maker, example in NAME_PATTERNS:
        if re.search(pattern, base):
            return maker, "named like %s" % example
    if re.search(CINEMA_NAME, base):
        return None, "named like a cinema camera's clip (A001C002: ARRI, RED, Canon or Blackmagic)"
    return None, None


# ------------------------------------------------------------------ the answer

def answer(camera, found_by, sure, **more):
    out = {"camera": camera, "label": label(camera) if camera else None, "found_by": found_by, "sure": bool(sure)}
    out.update(dict((k, v) for k, v in more.items() if v not in (None, "", [], ())))
    if not out["sure"] and "choices" in out and "ask" not in out:
        out["ask"] = ask_words(out)
    return out


def given(camera, how="given"):
    return answer(camera, how, True)


def ask_words(a, clip=None):
    """The question for a clip that is not sure: its name and its choices."""
    choices = " or ".join("%s (%s)" % (label(c), c) for c in a.get("choices") or ())
    clip = clip or a.get("clip")
    who = ("clip %d%s" % (clip, " (%s)" % a["name"] if a.get("name") else "")) if clip else "this clip"
    return "Which is %s: %s?" % (who, choices) if choices else "Which camera log is %s?" % who


def identify(item, call):
    """The answer for one timeline clip from its metadata (no picture): see the module's text. call is
    engine.call. When the picture must decide, "measure" is True and the answer is not sure."""
    mpi = call(item, "GetMediaPoolItem")
    props = call(mpi, "GetClipProperty", default={}) or {}
    if not isinstance(props, dict):
        props = {}
    path = str(props.get("File Path") or "")
    name = str(props.get("File Name") or os.path.basename(path) or props.get("Clip Name") or call(item, "GetName") or "")
    return identify_from(props, path, name)


def identify_from(props, path, name):
    found = {"maker": None, "model": None}
    hints = []   # a log named where a person may have typed it: (camera, where)
    signals = []

    def maker_from(text, where):
        if found["maker"] is None:
            maker, _ = maker_of(text)
            if maker:
                found["maker"] = maker
                signals.append(where)

    # 1. Resolve's clip properties.
    for key in ("Camera Manufacturer", "Camera Type"):
        value = str(props.get(key) or "").strip()
        if value:
            maker_from(value, "DaVinci Resolve's %s %s" % (key, value))
            if key == "Camera Type" and found["model"] is None:
                found["model"] = value
    for key in CAMERA_PROPERTIES:
        value = str(props.get(key) or "").strip()
        if not value:
            continue
        kind, cam = log_in_text(value)
        if kind == "unmapped":
            return unmapped(cam, "DaVinci Resolve's %s: %s" % (key, value), found)
        if kind == "camera":
            return answer(cam, "DaVinci Resolve's %s: %s" % (key, value), True, **found)
    for key, value in sorted(props.items()):
        if key in CAMERA_PROPERTIES or key in NOT_A_CAMERA or not isinstance(value, str) or not value.strip():
            continue
        kind, cam = log_in_text(value)
        if kind == "camera":
            hints.append((cam, "%s %r" % (key, value)))

    # 2. The file's own boxes.
    facts = {}
    if path.lower().endswith((".mp4", ".mov", ".m4v", ".mxf")) and os.path.isfile(path):
        facts = container_facts(path) if not path.lower().endswith(".mxf") else {}
    if facts.get("make"):
        maker_from(facts["make"], "the file's own make %s" % facts["make"])
    if facts.get("model") and found["model"] is None:
        found["model"] = facts["model"]
        maker_from(facts["model"], "the file's own model %s" % facts["model"])
    if facts.get("xml"):
        cam, words = sony_camera(sony_xml(facts["xml"]))
        if isinstance(cam, tuple):
            return unmapped(cam[1], "the file's own XML (Sony): %s" % words, found)
        if cam:
            return answer(cam, "the file's own XML (Sony): %s" % words, True, **found)
    for key, value in sorted(list(facts.get("keys", {}).items()) + list(facts.get("texts", {}).items())):
        kind, cam = log_in_text(value)
        if kind == "unmapped":
            return unmapped(cam, "the file's own metadata %s: %s" % (key, value), found)
        if kind == "camera":
            return answer(cam, "the file's own metadata %s: %s" % (key, value), True, **found)

    # 3. A Sony sidecar.
    side = sony_sidecar(path)
    if side:
        sony = sony_xml(side)
        maker_from(sony.get("make") or "Sony", "the sidecar XML")
        if found["model"] is None and sony.get("model"):
            found["model"] = sony["model"]
        cam, words = sony_camera(sony)
        if isinstance(cam, tuple):
            return unmapped(cam[1], "the Sony sidecar XML: %s" % words, found)
        if cam:
            return answer(cam, "the Sony sidecar XML: %s" % words, True, **found)
        low = side.lower()
        if "s-log3" in low or "slog3" in low:
            return answer("slog3", "the Sony sidecar XML says S-Log3", True, **found)

    # 4. The file name: the maker only, and a log a person wrote into it as a hint.
    maker, pattern = name_hint(path, name)
    if maker:
        maker_from(maker, "the file name, %s" % pattern)
    elif pattern:
        signals.append("the file name is %s" % pattern)
    kind, cam = log_in_text(os.path.basename(path or name))
    if kind == "camera":
        hints.insert(0, (cam, "the file name %s" % os.path.basename(path or name)))

    for key in ("Gamma Notes", "Color Space Notes"):
        if says_rec709(str(props.get(key) or "")):
            return answer("rec709", "DaVinci Resolve's %s: %s" % (key, props.get(key)), True, **found)
    return needs_picture(found, hints, signals)


def unmapped(name, where, found):
    return answer(None, where, False, unmapped=name, **found)


def needs_picture(found, hints, signals):
    """Nothing names the log: the picture must say (log_verdict), with what the metadata said kept beside it."""
    maker = found["maker"]
    logs = list(dict(MAKERS_BY_NAME).get(maker, ()))
    model_log = next((log for m, pattern, log in MODEL_LOGS
                      if m == maker and found.get("model") and re.search(pattern, found["model"].lower())), None)
    if hints:
        guess, why = hints[0]
        choices = [guess, "rec709"]
        found_by = "%s names %s" % (why, label(guess))
    else:
        guess = model_log or (logs[0] if len(logs) == 1 else None)
        choices = ([model_log] if model_log else logs) + ["rec709"]
        if maker:
            found_by = "%s %s camera%s by %s; no log named in its metadata" % (
                "an" if maker[0] in "AEIOU" else "a", maker, (" (%s)" % found["model"]) if found.get("model") else "",
                signals[0])
            signals = signals[1:]
        else:
            found_by = "no camera log named in the clip's metadata, its file or its name"
    if signals:
        found_by += " (%s)" % "; ".join(signals)
    return answer(guess, found_by, False, measure=True, choices=choices, hint=bool(hints), **found)


MAKERS_BY_NAME = [(name, logs) for _, name, logs in MAKERS]


# ------------------------------------------------------------------ the picture: log or not

# Thresholds, from made footage (tests/camera_footage.py: six scenes at five exposures, every log NOLGIA maps, read
# both ways DaVinci Resolve may hold a video range log file, and three pictures that are not log). On it the rule
# below calls no log "not log" and no picture that is not log "log"; what it cannot tell, it calls unclear, and the
# grade asks. docs/camera-detect.md has the numbers.
RULE = {
    "deep_black": 0.02,      # darkest 1% of luma under this: not log (no log curve's black is that low)
    "clipped_top": 0.985,    # brightest 0.5% at the top of the range ...
    "clipped_chroma": 0.22,  # ... with this much color: not log
    "log_floor": (0.025, 0.20),
    "log_top": 0.90,
    "log_chroma": (0.04, 0.09),
    "chroma_for_contrast": 0.5,
    "log_median": 0.60,
    "dark_median": 0.03,     # a dark scene: the median sits on the floor ...
    "dark_chroma": 0.05,     # ... with almost no color ...
    "dark_floor": 0.05,      # ... the floor lifted ...
    "dark_top": 0.80,        # ... and its lights well under the top
}


def _pct(values, q):
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def picture_stats(pixels):
    """The numbers the rule reads, from code values 0..1 of the clip as recorded (no grade): floor (the darkest 1% of
    Rec.709 luma), top (the brightest 0.5% of the largest channel), chroma (the 90th percentile of max - min among
    pixels of luma 0.1 to 0.9, 0 when they are under 2% of the picture), contrast (luma, 95th - 5th percentile) and
    median (luma)."""
    luma = [0.2126 * p[0] + 0.7152 * p[1] + 0.0722 * p[2] for p in pixels]
    tops = [max(p) for p in pixels]
    chroma = [max(p) - min(p) for p, y in zip(pixels, luma) if 0.1 < y < 0.9]
    return {"floor": _pct(luma, 0.01), "top": _pct(tops, 0.995),
            "chroma": _pct(chroma, 0.9) if len(chroma) >= 0.02 * max(1, len(pixels)) else 0.0,
            "contrast": _pct(luma, 0.95) - _pct(luma, 0.05), "median": _pct(luma, 0.5), "pixels": len(pixels)}


def log_verdict(stats, rule=RULE):
    """("log" | "not log" | "unclear", why) for picture_stats."""
    s = stats
    nums = "darkest %.3f, top %.3f, color %.3f, contrast %.3f" % (s["floor"], s["top"], s["chroma"], s["contrast"])
    if s["floor"] < rule["deep_black"]:
        return "not log", "its darkest pixels reach %.3f, deeper than any log curve's black (%s)" % (s["floor"], nums)
    if s["top"] >= rule["clipped_top"] and s["chroma"] >= rule["clipped_chroma"]:
        return "not log", "it reaches the top of the range with strong color, as a log recording does not (%s)" % nums
    lo, hi = rule["log_floor"]
    if lo <= s["floor"] <= hi and s["top"] <= rule["log_top"]:
        if (s["median"] <= s["floor"] + rule["dark_median"] and s["chroma"] <= rule["dark_chroma"]
                and s["floor"] >= rule["dark_floor"] and s["top"] <= rule["dark_top"]):
            return "log", "a dark picture whose blacks sit lifted at %.3f, as a log curve's do (%s)" % (s["floor"], nums)
        c_lo, c_hi = rule["log_chroma"]
        if (c_lo <= s["chroma"] <= c_hi and s["chroma"] <= rule["chroma_for_contrast"] * s["contrast"]
                and s["median"] <= rule["log_median"]):
            return "log", "lifted blacks, a low top and little color for its contrast, as a log recording has (%s)" % nums
    return "unclear", "the picture could be either (%s)" % nums


def decide(a, verdict, why, bars=False):
    """The answer once the picture is measured (verdict from log_verdict). bars: black bars were left out of the
    frames measured (measure.clip_box). A Rec.709 picture's own black crushed at two edges looks like bars, and what is
    left of it can measure as log, so then the picture alone never settles a log: the clip is asked about, with its
    choices, Rec.709 among them. A name that names the log (a hint) still settles it."""
    out = dict(a)
    out.pop("measure", None)
    out["measured"] = {"verdict": verdict, "why": why}
    choices = [c for c in a.get("choices") or () if c != "rec709"]
    if verdict == "not log":
        if a.get("hint"):
            out.update(sure=False, ask=None, found_by=a["found_by"] + "; but the picture measures as not log: %s" % why)
        else:
            out.update(camera="rec709", label=label("rec709"), sure=True, choices=None, ask=None,
                       found_by="%s; the picture measures as not log: %s" % (a["found_by"], why))
    elif verdict == "log" and len(choices) == 1 and bars and not a.get("hint"):
        out.update(sure=False, found_by="%s; the picture measures as log (%s), but black bars were left out of it, "
                                        "so the picture alone does not settle it" % (a["found_by"], why))
        out["ask"] = None
    elif verdict == "log" and len(choices) == 1:
        cam = choices[0]
        out.update(camera=cam, label=label(cam), sure=True, choices=None, ask=None,
                   found_by="%s; the picture measures as log: %s" % (a["found_by"], why))
    elif verdict == "log":
        out.update(sure=False, choices=choices or list(C.CAMERAS) + list(MAKER_LUTS),
                   found_by="%s; the picture measures as log (%s), and %s" % (
                       a["found_by"], why, "the maker has more than one log" if choices else "no maker is known"))
        out["ask"] = None
    else:
        out.update(sure=False, found_by="%s; %s" % (a["found_by"], why))
        out["ask"] = None
    out = dict((k, v) for k, v in out.items() if v is not None)
    out.pop("hint", None)
    if not out["sure"]:
        out["ask"] = ask_words(out)
    return out


# ------------------------------------------------------------------ the maker's LUT

def maker_lut(camera, entries, model=None):
    """The maker's conversion LUT for a camera of MAKER_LUTS among userluts.index entries: Resolve's own first, then
    the person's; one that names the model before one that does not. None when there is none."""
    spec = MAKER_LUTS[camera]
    found = []
    for e in entries:
        text = (e.get("name", "") + " " + e.get("folder", "")).lower()
        if not _find(spec["lut"], text) or "709" not in text or not userluts.path_is_safe(e.get("path", "")):
            continue  # a conversion LUT names Rec.709 (or BT.709); a look made for the log does not
        if re.search(r"(?<![a-z])(log|cineon|linear|acescct|dwg)(?![a-z])\s*$", e.get("name", "").lower()):
            continue  # a LUT into a log, not out of it
        score = (0 if e.get("group") == userluts.INSTALLED else 1,
                 0 if model and model.lower() in text else 1,
                 e.get("name", ""))
        found.append((score, e))
    return sorted(found, key=lambda t: t[0])[0][1] if found else None


def refusal(camera, model=None):
    spec = MAKER_LUTS[camera]
    return ("%s is not in DaVinci Resolve's Color Space Transform, and no %s conversion LUT is on this computer for "
            "CST IN. Get %s, add its folder (the NOLGIA Grade window's Add folder, or `folders`), then grade again; or "
            "say the clip's camera with `cameras`." % (spec["name"], spec["name"], spec["get"]))


def grade_on(item, tl, call, labels=()):
    """In words, the grade the clip (or its timeline) already has, or None when it has none. A frame DaVinci Resolve
    exports shows that grade, and scripting cannot read whether a node is on, so a graded clip's picture is not its
    camera's own. labels: NOLGIA's node labels (engine.LABELS)."""

    def nodes(graph):
        n = int(call(graph, "GetNumNodes", default=0) or 0) if graph is not None else 0
        return [(call(graph, "GetNodeLabel", i, default="") or "", call(graph, "GetLUT", i, default="") or "",
                 call(graph, "GetToolsInNode", i, default=None) or []) for i in range(1, n + 1)]

    mine = nodes(call(item, "GetNodeGraph"))
    said = []
    if any(lbl in labels for lbl, _, _ in mine):
        said.append("NOLGIA's grade")
    elif len(mine) > 1 or any(lut or tools for _, lut, tools in mine):
        said.append("a grade (%d node%s)" % (len(mine), "" if len(mine) == 1 else "s"))
    if tl is not None and any(lut or tools for _, lut, tools in nodes(call(tl, "GetNodeGraph"))):
        said.append("a timeline grade")
    return " and ".join(said) or None
