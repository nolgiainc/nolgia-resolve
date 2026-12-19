# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Reference pictures for the match (NOL-2878): which ones the person keeps, and reading them in DaVinci Resolve.

The plugin cannot decode a JPEG or a PNG with Python's standard library, so DaVinci Resolve reads each picture: a
bin and a timeline of their own in the open project (HIDDEN), the pictures imported into it, each graded with the
grade's own CST IN for Rec.709 and exported as a 16-bit still, read on the measure grid in DaVinci Wide Gamut /
Intermediate. Then the timeline, the pictures and the bin are deleted and the person's timeline, playhead, bin and
page are put back, as lattice.make does. Nothing leaves the computer.

The pictures the person adds in the NOLGIA Grade window are kept in references.json in the plugin's settings folder
(as userluts keeps its folders): their paths only, never the pictures.
"""

import array
import hashlib
import json
import os
import shutil
import tempfile
import time

from .. import paths
from ..core.commands import CommandError
from . import drx
from . import measure as M

HIDDEN = "NOLGIA reference pictures (temporary)"
KINDS = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".dpx", ".exr", ".tga", ".jp2", ".webp", ".heic")
MAX_PICTURES = 12
# A still is taken once DaVinci Resolve has drawn the frame: two exports in a row with the same pixels, at most
# SETTLE_TRIES exports SETTLE_PAUSE seconds apart (settled_still).
SETTLE_TRIES = 6
SETTLE_PAUSE = 0.15


# ------------------------------------------------------------------ the pictures kept on this computer

def _settings_path():
    return os.path.join(paths.config_dir(), "references.json")


def kept():
    """The reference pictures the person added in the NOLGIA Grade window, in order (paths)."""
    try:
        with open(_settings_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return [p for p in data.get("pictures", []) if isinstance(p, str) and p][:MAX_PICTURES]


def keep(pictures):
    """Keep this list (paths, in order, each once) and return it."""
    unique, seen = [], set()
    for p in pictures:
        key = os.path.normcase(os.path.normpath(p))
        if p and key not in seen:
            seen.add(key)
            unique.append(p)
    unique = unique[:MAX_PICTURES]
    path = _settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump({"pictures": unique}, handle, indent=1)
    os.replace(temp, path)
    return unique


def clean(text):
    """A path as a person pastes it or a dialog gives it: quotes and spaces around it gone, ~ expanded."""
    text = (text or "").strip().strip('"').strip("'").strip()
    return os.path.abspath(os.path.expanduser(text)) if text else ""


def check(given):
    """(the paths that are pictures on this computer, [(path, why not)]) for paths as given."""
    good, refused = [], []
    for raw in given:
        path = clean(raw)
        if not path:
            continue
        if not os.path.isfile(path):
            refused.append((path, "there is no such file on this computer"))
        elif os.path.splitext(path)[1].lower() not in KINDS:
            refused.append((path, "it is not a picture DaVinci Resolve reads (%s)" % ", ".join(KINDS)))
        else:
            good.append(path)
    return good, refused


def validate(value):
    """The `reference` argument: one path or a list of paths, each a picture on this computer. Returns the paths."""
    if value in (None, "", []):
        return []
    items = [value] if isinstance(value, str) else value
    if (not isinstance(items, (list, tuple)) or not items or len(items) > MAX_PICTURES
            or not all(isinstance(p, str) and p.strip() for p in items)):
        raise CommandError("`reference` is the path of a picture on this computer, or a list of up to %d, for the "
                           "grade to match." % MAX_PICTURES)
    good, refused = check(items)
    if refused:
        raise CommandError("`reference`: %s." % "; ".join("%s: %s" % (p, why) for p, why in refused))
    return good


def names(pictures):
    return [os.path.basename(p) for p in pictures]


# ------------------------------------------------------------------ what DaVinci Resolve read, kept for the pictures

def _stamp(path):
    try:
        st = os.stat(path)
        return "%d:%d" % (st.st_size, int(st.st_mtime))
    except OSError:
        return "missing"


def key_of(pictures, tag):
    """A name for these pictures as they are now on disk, read through the CST IN `tag` names."""
    text = "|".join("%s=%s" % (p, _stamp(p)) for p in pictures) + "|" + tag
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _cache_path(path, tag):
    return os.path.join(paths.config_dir(), "reference-cache", key_of([path], tag) + ".grid")


def cached(path, tag):
    """The grid DaVinci Resolve read for this picture through the CST IN `tag` names, if it was read since the file
    last changed; else None. The NOLGIA Grade window's pictures use it, so a picture is read once."""
    try:
        with open(_cache_path(path, tag), "rb") as handle:
            data = array.array("H")
            data.frombytes(handle.read())
    except (OSError, ValueError):
        return None
    if len(data) != M.GRID[0] * M.GRID[1] * 3:
        return None
    return [(data[i] / 65535.0, data[i + 1] / 65535.0, data[i + 2] / 65535.0) for i in range(0, len(data), 3)]


def store(path, tag, grid):
    target = _cache_path(path, tag)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    data = array.array("H", (max(0, min(65535, int(round(c * 65535.0)))) for p in grid for c in p))
    with open(target + ".part", "wb") as handle:
        handle.write(data.tobytes())
    os.replace(target + ".part", target)


# ------------------------------------------------------------------ reading them in DaVinci Resolve

def _call(obj, method, *args, **kw):
    from .engine import call
    return call(obj, method, *args, **kw)


def _file_path(clip):
    props = _call(clip, "GetClipProperty", default={}) or {}
    path = props.get("File Path") if isinstance(props, dict) else None
    return path or _call(clip, "GetClipProperty", "File Path", default="") or ""


def _pixels(data):
    try:
        layout = M.tiff_layout(data)
        return data[layout["start"]:]
    except Exception:  # not a TIFF NOLGIA reads: the whole file
        return data


def settled_still(ops, project, path):
    """The still at path as DaVinci Resolve shows the frame once it has drawn it: its bytes, or None when Resolve
    exports nothing. Right after a grade is applied, a node switched or the timeline changed, Resolve 21.1.1's first
    export can still hold the frame from before, so it exports until two in a row have the same pixels (at most
    SETTLE_TRIES, SETTLE_PAUSE seconds apart) and keeps the last."""
    last = None
    for k in range(SETTLE_TRIES):
        if k:
            time.sleep(SETTLE_PAUSE)
        if not ops._export_still(project, path):
            return last
        with open(path, "rb") as handle:
            data = handle.read()
        if last is not None and _pixels(data) == _pixels(last):
            return data
        last = data
    return last

def read(ops, pictures, cst_in, log=lambda message: None):
    """[(path, grid in DI)] for each picture, in the order given: DaVinci Resolve imports them into a bin and a
    timeline of their own, grades each with `cst_in` (the grade's CST IN for Rec.709, a drx.Node) and exports it;
    the bars around a picture of another shape than the timeline are left out. Raises CommandError with the reason
    when Resolve does not do a step; everything made is deleted and the person's timeline, playhead, bin and page
    are put back."""
    resolve = ops.resolve
    project = ops.project()
    pool = _call(project, "GetMediaPool")
    root = _call(pool, "GetRootFolder")
    if pool is None or root is None:
        raise CommandError("DaVinci Resolve did not give the project's media pool to read the reference pictures")
    started = time.monotonic()
    before_tl = _call(project, "GetCurrentTimeline")
    before_tc = _call(before_tl, "GetCurrentTimecode") if before_tl is not None else None
    before_folder = _call(pool, "GetCurrentFolder")
    page = _call(resolve, "GetCurrentPage")
    folder = tempfile.mkdtemp(prefix="nolgia-ref-")
    sub = tl = None
    clips = []
    out = []
    try:
        sub = _call(pool, "AddSubFolder", root, HIDDEN)
        if sub is None:
            raise CommandError("DaVinci Resolve did not add a bin to read the reference pictures in")
        _call(pool, "SetCurrentFolder", sub)
        clips = list(_call(pool, "ImportMedia", list(pictures), default=None) or [])
        if not clips:
            raise CommandError("DaVinci Resolve did not import the reference picture%s (%s)" % (
                "" if len(pictures) == 1 else "s", ", ".join(names(pictures))))
        by_path = dict((os.path.normcase(os.path.normpath(_file_path(c))), c) for c in clips)
        ordered = []
        for p in pictures:
            clip = by_path.get(os.path.normcase(os.path.normpath(p)))
            if clip is None and len(clips) == len(pictures):
                clip = clips[len(ordered)]
            if clip is None:
                raise CommandError("DaVinci Resolve did not import %s" % os.path.basename(p))
            ordered.append((p, clip))
        tl = _call(pool, "CreateTimelineFromClips", HIDDEN, [c for _, c in ordered])
        if tl is None:
            raise CommandError("DaVinci Resolve did not make a timeline to read the reference pictures on")
        _call(project, "SetCurrentTimeline", tl)
        if _call(resolve, "GetCurrentPage") != "color":
            _call(resolve, "OpenPage", "color")
        facts = ops.timeline_facts(tl)
        items = _call(tl, "GetItemListInTrack", "video", 1, default=[]) or []
        if len(items) != len(ordered):
            raise CommandError("the timeline made for the reference pictures holds %d of %d" % (len(items), len(ordered)))
        grade = os.path.join(folder, "cst-in.drx")
        drx.write(grade, [cst_in], facts.get("width") or 1920, facts.get("height") or 1080)
        for k, ((path, _), item) in enumerate(zip(ordered, items)):
            graph = _call(item, "GetNodeGraph")
            if graph is None or not _call(graph, "ApplyGradeFromDRX", grade, 0, default=False):
                raise CommandError("DaVinci Resolve did not grade the reference picture %s" % os.path.basename(path))
            start = int(_call(item, "GetStart", default=facts["start"])) - facts["start"]
            end = int(_call(item, "GetEnd", default=start + 1)) - facts["start"]
            if not ops.set_playhead(tl, ops.offset_timecode(facts, start + max(0, end - start) // 2)):
                raise CommandError("DaVinci Resolve did not move to the reference picture %s" % os.path.basename(path))
            data = settled_still(ops, project, os.path.join(folder, "ref%d.tif" % k))
            if data is None:
                raise CommandError("DaVinci Resolve did not export the reference picture %s" % os.path.basename(path))
            layout = M.tiff_layout(data)
            box = M.content_box(data, layout)
            if box is None:
                raise CommandError("the reference picture %s is one even color: there is nothing to match"
                                   % os.path.basename(path))
            out.append((path, M.grid_of(data, layout, box=box)))
    finally:
        left = []
        if before_tl is not None:
            _call(project, "SetCurrentTimeline", before_tl)
        if tl is not None and not _call(pool, "DeleteTimelines", [tl], default=False):
            left.append("the timeline %s" % HIDDEN)
        if clips and not _call(pool, "DeleteClips", clips, default=False):
            left.append("the pictures in it")
        if sub is not None and not _call(pool, "DeleteFolders", [sub], default=False):
            left.append("the bin %s" % HIDDEN)
        if before_folder is not None:
            _call(pool, "SetCurrentFolder", before_folder)
        if before_tl is not None and before_tc and _call(before_tl, "GetCurrentTimecode") != before_tc:
            ops.set_playhead(before_tl, before_tc)
        if page and _call(resolve, "GetCurrentPage") != page:
            _call(resolve, "OpenPage", page)
        shutil.rmtree(folder, ignore_errors=True)
        if left:
            log("Reference pictures: DaVinci Resolve did not delete %s; delete %s by hand."
                % (" or ".join(left), "it" if len(left) == 1 else "them"))
    log("Read %d reference picture%s in DaVinci Resolve in %.1f s." % (
        len(out), "" if len(out) == 1 else "s", time.monotonic() - started))
    return out
