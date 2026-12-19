#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""End-to-end proof of the reference match (NOL-2878): the real plugin next to a real DaVinci Resolve Studio started
without its window (`Resolve -nogui`), against the mock API, each command sent through the mock's caller API as the
NOLGIA Agent's tools send it. Run it alone, as a heavy job.

1. Makes every picture and clip itself, from a made-up scene (a sky, a wall, a face, a shirt, the ground, a yellow
   box): reference pictures "TEST NOLGIA warm low key.png", "TEST NOLGIA cool high key.png" (4:5, so it sits
   between bars in a 16:9 timeline) and a set of two, "TEST NOLGIA set golden.png" and "TEST NOLGIA set teal.png";
   two Rec.709 clips, 16-bit TIFF stills ("TEST NOLGIA clip A.tif", "TEST NOLGIA clip B.tif", B cooler and half a
   stop under).
2. Builds the download, starts Resolve after reading Windows' free memory (not under 10000 MB), makes a throwaway
   project ("TEST NOLGIA reference <time>", not colour managed) with the two clips.
3. The NOLGIA Grade window's own code (the plugin's gradewin, in ResolvePython, with the tests' stand-in UI and the
   real Resolve): the warm picture added, the look pictures and the preview of the clip under the playhead, each
   against DaVinci Resolve's own render of that clip graded with the same match (correct off, no look).
4. grade apply without a reference, then the same with clip 1 the hero: the corrected clip (nodes 04 on switched off)
   and the finished picture. Then what Resolve exports right after a node is switched (recorded, not judged).
5. grade apply with each reference (warm; cool; the set of two with clip 1 as the hero; warm at 50%): the answer's
   numbers per clip (the reference's, the clip before and after), the same numbers read independently from stills
   exported with REF TONE and REF COLOR on, Resolve's render of the two DCTLs against their Python twins on the
   corrected clip, the correction (BALANCE and EXPOSURE) against the same grade without a reference, and the
   finished picture with the two nodes switched off against that grade's.
6. inspect with the cool picture: its numbers, the same as the grade read.
7. Deletes the project, the files this run added to Resolve's LUT folder and the scratch folder, quits the Resolve it
   started and checks it is gone.

    python3 tests/reference_match_resolve.py --out <folder for the numbers>
"""

import argparse
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import time
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as E  # noqa: E402
import pictures_resolve as pr  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402
from test_still import decode_png  # noqa: E402

from nolgia_resolve.grading import measure as M  # noqa: E402
from nolgia_resolve.grading import refmatch as RM  # noqa: E402

PREFIX = "TEST NOLGIA reference "
MIN_FREE_MB = 10000
CLIP_SIZE = (960, 540)

# Run inside ResolvePython against the running Resolve; prints one JSON line.
HELPER = r'''
import json, os, sys, time
import DaVinciResolveScript as dvr
action = sys.argv[1]
arg = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
out = {"ok": False}
resolve = dvr.scriptapp("Resolve")
pm = resolve.GetProjectManager()

def tc(fps, frame):
    f = int(round(fps)); s, fr = divmod(frame, f); m, s = divmod(s, 60); h, m = divmod(m, 60)
    return "%02d:%02d:%02d:%02d" % (h, m, s, fr)

def clip(n):
    project = pm.GetCurrentProject()
    tl = project.GetCurrentTimeline()
    return project, tl, tl.GetItemListInTrack("video", 1)[n - 1]

if action == "media":
    project = pm.GetCurrentProject()
    out["science"] = project.GetSetting("colorScienceMode")
    pool = project.GetMediaPool()
    items = pool.ImportMedia(arg["files"])
    tl = pool.CreateTimelineFromClips("clips", items)
    resolve.OpenPage("color")
    time.sleep(1.0)
    out["clips"] = [i.GetName() for i in tl.GetItemListInTrack("video", 1)]
    out["size"] = [tl.GetSetting("timelineResolutionWidth"), tl.GetSetting("timelineResolutionHeight")]
    out["ok"] = len(out["clips"]) == len(arg["files"])
elif action == "export":
    # The clip under the playhead first, then its nodes switched, then stills until two in a row are the same:
    # a still taken right after the playhead moved to another clip once showed that clip with every node on.
    project, tl, item = clip(arg["clip"])
    resolve.OpenPage("color")
    fps = float(tl.GetSetting("timelineFrameRate"))
    tl.SetCurrentTimecode(tc(fps, (item.GetStart() + item.GetEnd()) // 2))
    time.sleep(0.5)
    graph = item.GetNodeGraph()
    n = graph.GetNumNodes()
    labels = [graph.GetNodeLabel(i) for i in range(1, n + 1)]
    off = [i for i, l in enumerate(labels, start=1) if l in arg.get("off", [])]
    for i in off:
        graph.SetNodeEnabled(i, False)
    last, out["exports"] = None, 0
    for k in range(8):
        time.sleep(0.3)
        if os.path.exists(arg["path"]):
            os.remove(arg["path"])
        if not (project.ExportCurrentFrameAsStill(arg["path"]) and os.path.exists(arg["path"])):
            break
        out["exports"] += 1
        with open(arg["path"], "rb") as h:
            data = h.read()
        if data == last:
            out["ok"] = True
            break
        last = data
    for i in off:
        graph.SetNodeEnabled(i, True)
    out["labels"] = labels
    out["off"] = off
    out["version"] = (item.GetCurrentVersion() or {}).get("versionName")
elif action == "stale":
    # Does a still exported right after a node switch show the frame as switched? Pixels only (the TIFF's own
    # header is the same for every still of one size).
    project, tl, item = clip(arg["clip"])
    resolve.OpenPage("color")
    graph = item.GetNodeGraph()
    labels = [graph.GetNodeLabel(i) for i in range(1, graph.GetNumNodes() + 1)]
    off = [i for i, l in enumerate(labels, start=1) if l in arg["off"]]
    fps = float(tl.GetSetting("timelineFrameRate"))
    tl.SetCurrentTimecode(tc(fps, (item.GetStart() + item.GetEnd()) // 2))
    time.sleep(1.0)
    def grab(name):
        p = os.path.join(arg["dir"], "stale_%s.tif" % name)
        if os.path.exists(p):
            os.remove(p)
        project.ExportCurrentFrameAsStill(p)
        with open(p, "rb") as h:
            return h.read()[-1000000:]
    rows = []
    for k in range(arg.get("rounds", 3)):
        on = grab("on")
        for i in off:
            graph.SetNodeEnabled(i, False)
        a = grab("a")
        b = grab("b")
        time.sleep(1.0)
        c = grab("c")
        for i in off:
            graph.SetNodeEnabled(i, True)
        d = grab("d")
        time.sleep(1.0)
        e = grab("e")
        rows.append({"first_after_switch_off_is_drawn": a == c, "first_is_the_frame_before": a == on,
                     "second_is_drawn": b == c, "first_after_switch_on_is_drawn": d == e,
                     "on_again_same_as_before": on == e, "off_differs_from_on": c != e})
    out["rows"] = rows
    out["ok"] = True
elif action == "nodes":
    project, tl, item = clip(arg["clip"])
    graph = item.GetNodeGraph()
    out["version"] = (item.GetCurrentVersion() or {}).get("versionName")
    out["nodes"] = [{"label": graph.GetNodeLabel(i), "lut": graph.GetLUT(i)} for i in range(1, graph.GetNumNodes() + 1)]
    out["ok"] = True
elif action == "playhead":
    project, tl, item = clip(arg["clip"])
    fps = float(tl.GetSetting("timelineFrameRate"))
    out["ok"] = bool(tl.SetCurrentTimecode(tc(fps, (item.GetStart() + item.GetEnd()) // 2)))
elif action == "state":
    project = pm.GetCurrentProject()
    pool = project.GetMediaPool()
    out["timelines"] = [project.GetTimelineByIndex(i + 1).GetName() for i in range(project.GetTimelineCount())]
    out["bins"] = [f.GetName() for f in pool.GetRootFolder().GetSubFolderList()]
    out["current"] = project.GetCurrentTimeline().GetName()
    out["page"] = resolve.GetCurrentPage()
    out["ok"] = True
elif action == "teardown":
    project = pm.GetCurrentProject()
    if project is not None and project.GetName() == arg["name"]:
        pm.CloseProject(project)
    pm.GotoRootFolder()
    out["deleted"] = pm.DeleteProject(arg["name"])
    out["left"] = [p for p in pm.GetProjectListInCurrentFolder() if p.startswith(arg["prefix"])]
    out["ok"] = bool(out["deleted"]) and not out["left"]
print("HELPER " + json.dumps(out, default=str), flush=True)
'''

# The NOLGIA Grade window's own code with the tests' stand-in UI, against the running Resolve: the reference picture
# added, the look pictures and the preview of the clip under the playhead. Prints one JSON line.
WINDOW = r'''
import json, os, shutil, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "nolgia_resolve.zip"))  # the plugin, as the download unzips it
sys.path.insert(0, sys.argv[2])          # the tests' stand-in UI
arg = json.loads(sys.argv[3])
out = {"ok": False}
import DaVinciResolveScript as dvr
import fake_ui
from nolgia_resolve import ops as O
from nolgia_resolve.gradewin import GradeWindow, NO_LOOK

class Panel(object):
    def __init__(self, ops):
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.logged = []
        self.log = self.logged.append
        self.controller = type("Controller", (), {"ops": ops})()
        self.fusion = None
    def _guard(self, fn):
        return fn
    def _click(self, element_id, fn):
        return fn

resolve = dvr.scriptapp("Resolve")
ops = O.Ops(resolve)
panel = Panel(ops)
window = GradeWindow(panel)
try:
    window.show()
    def ticks(done, limit=200000):
        for _ in range(limit):
            window.tick()
            if done():
                return True
        return False
    ticks(lambda: not window.want_frame and not window.want_lattice and not (window.painter and window.painter.busy))
    window.items["RefPath"].Text = arg["picture"]
    window.win.fire("AddRefPath")
    out["status"] = window.items["GradeStatus"].Text
    ticks(lambda: not window.want_frame and not window.want_lattice and not (window.painter and window.painter.busy))
    out["pictures_line"] = window.items["PicturesFrom"].Text
    tree = window.items["Looks"]
    row = next(i for i, r in enumerate(tree.rows) if r.Text[1] == NO_LOOK)
    tree.__dict__["current"] = row
    window.win.fire("Looks", "CurrentItemChanged")
    tag = next(t for t, (r, _s) in enumerate(window.picture_rows) if r is tree.rows[row])
    shutil.copyfile(window.pictures[tag], os.path.join(arg["out"], "window_no_look.png"))
    window.win.fire("PreviewClip")
    ticks(lambda: not window.preview.painter.busy)
    out["preview_before"] = window.preview.items["Before"].Text.split("<br>")[0]
    out["preview_after"] = window.preview.items["After"].Text.split("<br>")[0]
    shutil.copyfile(window.preview.shown["after"], os.path.join(arg["out"], "preview_after.png"))
    shutil.copyfile(window.preview.shown["before"], os.path.join(arg["out"], "preview_before.png"))
    out["frame"] = window.frame.what
    out["approximate"] = window.approximate
    out["ref_read"] = window.ref_stats is not None
    out["log"] = panel.logged[-12:]
    out["ok"] = True
except Exception as err:
    import traceback
    out["error"] = traceback.format_exc()[-3000:]
    out["log"] = panel.logged[-12:]
print("HELPER " + json.dumps(out, default=str), flush=True)
'''

SERVE = r'''
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "nolgia_resolve.zip"))
import nolgia_resolve
from nolgia_resolve import ops
ops.Ops.grade_approval = lambda self, command: None
sys.exit(0 if nolgia_resolve.serve() else 3)
'''


# ------------------------------------------------------------------ the made-up scene, pictures and clips

def scene_linear(u, v, variant):
    """Scene light (linear Rec.709) at (u, v) in 0..1 of a made-up frame; variant moves things about."""
    shift = 0.06 * variant
    if v < 0.34:
        t = v / 0.34
        glow = math.exp(-((u - 0.75 + shift) ** 2 + (v - 0.1) ** 2) / 0.02)
        return [0.30 + 0.25 * t + 0.9 * glow, 0.42 + 0.20 * t + 0.8 * glow, 0.62 + 0.05 * t + 0.5 * glow]
    if 0.78 - shift < u < 0.92 - shift and 0.45 < v < 0.60:
        return [0.55, 0.42, 0.05]  # a yellow box
    du, dv = (u - 0.55 - shift) / 0.11, (v - 0.55) / 0.16
    if du * du + dv * dv < 1.0:
        shade = 0.75 + 0.25 * (1.0 - du)  # lit from the left
        return [0.36 * shade, 0.22 * shade, 0.15 * shade]  # skin
    if 0.42 - shift < u < 0.68 - shift and v > 0.70:
        return [0.30, 0.04, 0.05] if variant == 0 else [0.05, 0.08, 0.30]  # a shirt
    if u < 0.34:
        stripe = 0.9 + 0.1 * math.sin(v * 60.0)
        return [0.30 * stripe, 0.27 * stripe, 0.22 * stripe]  # a wall
    t = (v - 0.34) / 0.66
    return [0.04 + 0.05 * (1 - t), 0.05 + 0.06 * (1 - t), 0.03 + 0.04 * (1 - t)]  # the ground


def display(lin, gains, stops, sat, lift):
    k = 2.0 ** stops
    rgb = [c * g * k for c, g in zip(lin, gains)]
    y = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    rgb = [max(0.0, y + (c - y) * sat) for c in rgb]
    out = []
    for c in rgb:
        c = c / (1.0 + 0.35 * c)  # a soft shoulder
        out.append(min(1.0, lift + (1.0 - lift) * c ** (1.0 / 2.4)))
    return out


LOOKS = {
    "warm low key": dict(gains=(1.35, 1.0, 0.68), stops=-1.5, sat=1.15, lift=0.0),
    "cool high key": dict(gains=(0.84, 1.0, 1.28), stops=0.9, sat=0.75, lift=0.10),
    "set golden": dict(gains=(1.18, 1.0, 0.80), stops=-0.4, sat=1.05, lift=0.02),
    "set teal": dict(gains=(0.86, 1.06, 1.10), stops=0.2, sat=0.9, lift=0.03),
    "clip A": dict(gains=(1.0, 1.0, 1.0), stops=0.0, sat=1.0, lift=0.0),
    "clip B": dict(gains=(0.93, 1.0, 1.08), stops=-0.5, sat=0.95, lift=0.0),
}


def render(kind, w, h, variant=0):
    rnd = random.Random(kind)
    look = LOOKS[kind]
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            lin = scene_linear((i + 0.5) / w, (j + 0.5) / h, variant)
            grain = 1.0 + 0.02 * (rnd.random() - 0.5)
            row.append(display([c * grain for c in lin], **look))
        rows.append(row)
    return rows


def write_png(path, rows):
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\x00" + bytes(int(round(c * 255)) for p in row for c in p) for row in rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    with open(path, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def write_tiff16(path, rows):
    h, w = len(rows), len(rows[0])
    data = b"".join(struct.pack("<HHH", *(int(round(c * 65535)) for c in p)) for row in rows for p in row)
    off = 8 + len(data)
    entries = [(256, 4, 1, w), (257, 4, 1, h), (258, 3, 1, 16), (259, 3, 1, 1), (262, 3, 1, 2), (273, 4, 1, 8),
               (277, 3, 1, 3), (278, 4, 1, h), (279, 4, 1, len(data))]
    out = b"II*\x00" + struct.pack("<I", off) + data + struct.pack("<H", len(entries))
    for tag, kind, n, value in entries:
        out += struct.pack("<HHIHH", tag, kind, n, value, 0) if kind == 3 else struct.pack("<HHII", tag, kind, n, value)
    with open(path, "wb") as handle:
        handle.write(out + struct.pack("<I", 0))


# ------------------------------------------------------------------ numbers

def grid(path):
    return M.read_tiff_grid(path)


def full_pixels(path):
    with open(path, "rb") as handle:
        data = handle.read()
    layout = M.tiff_layout(data)
    return data, layout


def same_still(a, b):
    """(largest difference, pixels that differ) between two 16-bit stills, in 16-bit levels."""
    da, la = full_pixels(a)
    db, lb = full_pixels(b)
    assert (la["width"], la["height"]) == (lb["width"], lb["height"]), (la, lb)
    pa = da[la["start"]:la["start"] + la["width"] * la["height"] * 6]
    pb = db[lb["start"]:lb["start"] + lb["width"] * lb["height"] * 6]
    if pa == pb:
        return 0, 0
    va = struct.unpack("<%dH" % (len(pa) // 2), pa)
    vb = struct.unpack("<%dH" % (len(pb) // 2), pb)
    diffs = [abs(x - y) for x, y in zip(va, vb)]
    return max(diffs), sum(1 for d in diffs if d)


def picture_grid(path, cols=160, rows=90):
    """A window picture (PNG, framed and scaled) on a cols x rows grid of its picture, 0..1."""
    with open(path, "rb") as handle:
        width, height, data = decode_png(handle.read())
    pixels = [tuple(c / 255.0 for c in row[3 * x:3 * x + 3]) for row in data for x in range(width)]
    return width, height, [pixels[int((j + 0.5) * height / rows) * width + int((i + 0.5) * width / cols)]
                           for j in range(rows) for i in range(cols)]


def compare_display(a, b):
    """Mean and 95th percentile of the absolute difference, in 8-bit levels, and the mean per channel of each."""
    diffs = sorted(abs(x - y) * 255.0 for p, q in zip(a, b) for x, y in zip(p, q))
    mean_a = [sum(p[k] for p in a) / len(a) * 255.0 for k in range(3)]
    mean_b = [sum(p[k] for p in b) / len(b) * 255.0 for k in range(3)]
    return {"mean_levels": round(sum(diffs) / len(diffs), 2), "p95_levels": round(diffs[int(len(diffs) * 0.95)], 2),
            "means_window": [round(v, 1) for v in mean_a], "means_resolve": [round(v, 1) for v in mean_b]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resolve-python", default=E.DEFAULTS["win"][0])
    parser.add_argument("--resolve", default=E.DEFAULTS["win"][1])
    parser.add_argument("--out", required=True, help="a folder for the numbers (numbers.json)")
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    if E.WSL and opts.resolve_python[1:3] == ":\\":
        opts.resolve_python = subprocess.check_output(["wslpath", "-u", opts.resolve_python], text=True).strip()
        opts.resolve = subprocess.check_output(["wslpath", "-u", opts.resolve], text=True).strip()
    host = E.Host(opts.resolve_python, opts.resolve)
    os.makedirs(opts.out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(E.scratch_root(host), "nolgia-ref-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None}
    numbers = {"project": name}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")
    native = host.native
    pics = {}

    def listing(folder):
        found = set()
        for top, _, files in os.walk(folder):
            found.update(os.path.join(top, f) for f in files)
        return found

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None

    def run(action, arg=None, script=HELPER, extra=(), timeout=300, env=None):
        path = os.path.join(work, "helper_%s.py" % ("window" if script is WINDOW else "resolve"))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(script)
        args = [native(path)] + list(extra) + ([action, json.dumps(arg or {})] if script is HELPER else
                                              [json.dumps(arg or {})])
        out = host.py(args, extra_env=env, timeout=timeout)
        line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
        if line is None:
            return {"ok": False, "error": out.stdout[-3000:]}
        return json.loads(line[len("HELPER "):])

    def make_files():
        for kind, size, file in (("warm low key", (960, 540), "warm.png"), ("cool high key", (432, 540), "cool.png"),
                                 ("set golden", (960, 540), "golden.png"), ("set teal", (960, 540), "teal.png")):
            path = os.path.join(work, "TEST NOLGIA %s.png" % kind)
            write_png(path, render(kind, *size, variant=1 if "teal" in kind else 0))
            pics[file] = path
        for kind, variant in (("clip A", 0), ("clip B", 1)):
            write_tiff16(os.path.join(work, "TEST NOLGIA %s.tif" % kind), render(kind, *CLIP_SIZE, variant=variant))
        path = E.build.build(os.path.join(work, "dist"))
        with zipfile.ZipFile(path) as archive:
            archive.extractall(os.path.join(work, "plugin"))
        shutil.copyfile(os.path.join(HERE, "fake_ui.py"), os.path.join(work, "fake_ui.py"))
        print("  made %s and two clips" % ", ".join(os.path.basename(p) for p in pics.values()), flush=True)

    def resolve_ready():
        free = pr.windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        assert free >= MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not host.resolve_running(), "DaVinci Resolve is already open: this proof starts its own"
        state["resolve_proc"] = host.start_resolve(os.path.join(work, "resolve.log"))
        end = time.time() + 240
        probe = {}
        while time.time() < end:
            probe = E.helper(host, work, "probe")
            if probe["ok"]:
                break
            assert state["resolve_proc"].poll() is None, "Resolve exited early"
            time.sleep(3)
        assert probe["ok"], "Resolve did not answer scripts within 240 s: %s" % probe.get("error", "")[-300:]
        assert probe["studio"] is True, probe
        numbers["resolve"] = "%s %s" % (probe["product"], probe["version"])
        print("  %s, %d MB free in Windows before it started" % (numbers["resolve"], free), flush=True)

    def setup():
        res = E.helper(host, work, "setup", {"name": name})
        assert res["ok"], res
        res = run("media", {"files": [native(os.path.join(work, "TEST NOLGIA clip %s.tif" % s)) for s in "AB"]})
        assert res["ok"], res
        assert res["science"] == "davinciYRGB", res
        print("  clips %s, timeline %s, colour science %s" % (res["clips"], res["size"], res["science"]), flush=True)

    def teardown():
        res = run("teardown", {"name": name, "prefix": PREFIX})
        assert res["ok"], res
        if os.path.isdir(grade_dir):
            added = listing(grade_dir) - (grade_before or set())
            for path in added:
                os.remove(path)
            print("  removed the %d files this run added to %s" % (len(added), grade_dir), flush=True)

    def quit_resolve():
        if state.get("resolve_proc") is None:
            return
        E.helper(host, work, "quit")
        try:
            state["resolve_proc"].wait(timeout=120)
        except subprocess.TimeoutExpired:
            state["resolve_proc"].kill()
        end = time.time() + 60
        while host.resolve_running() and time.time() < end:
            time.sleep(2)
        assert not host.resolve_running(), "Resolve.exe is still running"
        numbers["resolve_gone"] = True

    def save():
        with open(os.path.join(opts.out, "numbers.json"), "w", encoding="utf-8") as handle:
            json.dump(numbers, handle, indent=1)

    def end():
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started; it is gone", quit_resolve)
        save()
        return E.finish(checks, work, opts, started)

    if not (checks.check("make the pictures and clips, build the download", make_files)
            and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready)):
        checks.check("quit the Resolve this run started", quit_resolve)
        save()
        return E.finish(checks, work, opts, started)
    if not checks.check("throwaway project with two clips, not colour managed", setup):
        return end()

    def export(clip, label, off=()):
        path = os.path.join(work, "%s.tif" % label)
        res = run("export", {"clip": clip, "path": native(path), "off": list(off)})
        assert res["ok"], res
        return path

    # 3. The Grade window's pictures and preview, before any grade (the frame of an ungraded clip).
    def window():
        assert run("playhead", {"clip": 1})["ok"]
        res = run("", {"picture": native(pics["warm.png"]), "out": native(work)}, script=WINDOW,
                  extra=[native(os.path.join(work, "plugin", "Utility")), native(work)], timeout=900,
                  env={"NOLGIA_CONFIG_DIR": native(os.path.join(work, "config-window"))})
        assert res["ok"], res.get("error") or res
        numbers["window"] = {k: res[k] for k in ("status", "pictures_line", "preview_before", "preview_after",
                                                 "frame", "approximate", "ref_read")}
        assert res["ref_read"], res
        assert "Matched to TEST NOLGIA warm low key.png" in res["pictures_line"], res["pictures_line"]
        state["window"] = True
        print("  %s | %s" % (res["preview_before"], res["preview_after"]), flush=True)

    server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
    caller = E.Caller(server.root_url, E.TOKEN)
    env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
           "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config")),
           "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": "ref-e2e-" + stamp}
    serve_py = os.path.join(work, "serve_ref.py")
    with open(serve_py, "w", encoding="utf-8") as handle:
        handle.write(SERVE)
    log_path = os.path.join(work, "serve.log")
    proc = host.py_popen([native(serve_py), native(os.path.join(work, "plugin", "Utility"))], env, log_path)

    def serve_log():
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def grade(args, timeout=900):
        # As NOLGIA's API: a grade with `reference` goes in its own kind, grade_ref.
        cmd = caller.command("grade_ref" if args.get("reference") else "grade", args, timeout=timeout)
        assert cmd["status"] == "succeeded", "status %s, error: %s" % (cmd["status"], cmd.get("error"))
        return cmd["result"]

    def dctl_fit(rel):
        path = os.path.join(E.lut_dir(host), *rel.replace("/", "\\").split("\\"))
        with open(path, encoding="utf-8") as handle:
            return RM.read_fit(handle.read())

    try:
        def connects():
            end_at = time.time() + 60
            while time.time() < end_at:
                status, data = caller.http("GET", "/v1/bridge/sessions")
                ours = [s for s in (data["sessions"] if status == 200 else [])
                        if s["instance_id"] == env["NOLGIA_INSTANCE_ID"]]
                if ours:
                    return
                assert proc.poll() is None, "serve exited early:\n" + serve_log()[-3000:]
                time.sleep(0.5)
            raise AssertionError("no session within 60 s:\n" + serve_log()[-2000:])

        if not checks.check("serve connects to the mock API", connects):
            raise SystemExit

        checks.check("Grade window: add the warm picture; pictures and preview show the match", window)

        def follow():
            assert state.get("window"), "the window step did not run"
            res = grade({"action": "apply", "clips": [1], "camera": "rec709", "correct": False, "look": "none",
                         "reference": [native(pics["warm.png"])]})
            assert res["clips"][0]["reference_match"]["matched"], res["clips"][0]
            full = export(1, "follow_full")
            with open(full, "rb") as handle:
                data = handle.read()
            resolve_grid = M.grid_of(data, M.tiff_layout(data))
            _, _, win = picture_grid(os.path.join(work, "window_no_look.png"))
            pw, ph, prev = picture_grid(os.path.join(work, "preview_after.png"))
            numbers["pictures_follow"] = {"look_picture_vs_resolve": compare_display(win, resolve_grid),
                                          "preview_after_vs_resolve": compare_display(prev, resolve_grid),
                                          "preview_size": [pw, ph]}
            _, _, before = picture_grid(os.path.join(work, "preview_before.png"))
            plain = export(1, "follow_plain", off=["REF TONE", "REF COLOR"])
            with open(plain, "rb") as handle:
                data = handle.read()
            numbers["pictures_follow"]["preview_before_vs_resolve_without_the_match"] = compare_display(
                before, M.grid_of(data, M.tiff_layout(data)))
            print("  %s" % json.dumps(numbers["pictures_follow"]), flush=True)
            f = numbers["pictures_follow"]
            assert f["look_picture_vs_resolve"]["mean_levels"] < 4.0, f
            assert f["preview_after_vs_resolve"]["mean_levels"] < 4.0, f

        checks.check("the window's picture and preview against Resolve's render of the same match", follow)

        def plain():
            # Without a reference, and the same with clip 1 the hero (the set of two's grade has a hero).
            for tag, extra in (("plain", {}), ("plainhero", {"match": 1})):
                res = grade(dict({"action": "apply", "camera": "rec709", "look": "none"}, **extra))
                state[tag] = {n: (export(n, "%s_full_%d" % (tag, n)),
                                  export(n, "%s_corrected_%d" % (tag, n), off=[l for l in LABELS_AFTER]))
                              for n in (1, 2)}
                numbers[tag] = [{"clip": c["clip"], "balance_stops": c["balance_stops"],
                                 "exposure_stops": c["exposure_stops"]} for c in res["clips"]]
                state[tag + "_numbers"] = dict((c["clip"], (c["balance_stops"], c["exposure_stops"]))
                                               for c in res["clips"])
                assert "reference" not in res

        checks.check("grade apply without a reference, and with clip 1 the hero (the corrected clips)", plain)

        def stale():
            res = run("stale", {"clip": 1, "off": LABELS_AFTER, "dir": native(work), "rounds": 3})
            assert res["ok"], res
            numbers["stills_right_after_a_node_switch"] = res["rows"]
            print("  " + json.dumps(res["rows"]), flush=True)

        checks.check("what Resolve exports right after a node is switched (recorded, not judged)", stale)

        def matched(tag, args, pictures):
            def go():
                res = grade(dict({"action": "apply", "camera": "rec709", "look": "none"}, **args))
                ref = res["reference"]
                base = "plainhero" if args.get("match") else "plain"  # the same grade without the reference
                entry = {"pictures": [os.path.basename(p) for p in ref["pictures"]], "reference": ref["numbers"],
                         "each": ref["each"], "strength": ref["strength"], "hero": ref["hero"], "clips": []}
                for clip in res["clips"]:
                    n = clip["clip"]
                    m = clip["reference_match"]
                    assert m["matched"], m
                    entry.setdefault("correction", []).append(
                        {"clip": n, "balance_stops": clip["balance_stops"], "exposure_stops": clip["exposure_stops"],
                         "same_as_without_a_reference": (clip["balance_stops"], clip["exposure_stops"]) ==
                         tuple(state[base + "_numbers"][n])})
                    corrected = export(n, "%s_corrected_%d" % (tag, n), off=LABELS_AFTER)
                    on = export(n, "%s_ref_on_%d" % (tag, n), off=LABELS_AFTER[2:])
                    off_full = export(n, "%s_ref_off_full_%d" % (tag, n), off=["REF TONE", "REF COLOR"])
                    # the numbers read again from Resolve's own stills, by this script
                    edges = m["before"]["band_edges"]
                    before = RM.stats([grid(corrected)], edges=edges)
                    after = RM.stats([grid(on)], edges=edges)
                    # Resolve's render of the two DCTLs against their Python twins, on the corrected clip
                    kind_t, tone, strength = dctl_fit(m["tone_dctl"])
                    kind_c, color, _ = dctl_fit(m["color_dctl"])
                    assert (kind_t, kind_c) == ("tone", "color")
                    twin = [RM.color_python(RM.tone_python(p, tone, strength), color, strength)
                            for p in grid(corrected)]
                    diffs = sorted(abs(a - b) for p, q in zip(twin, grid(on)) for a, b in zip(p, q))
                    plain_full, plain_corrected = state[base][n]
                    off_same = same_still(off_full, plain_full)
                    corrected_same = same_still(corrected, plain_corrected)
                    row = {"clip": n, "fitted_on": m["fitted_on"], "before": m["before"], "after": m["after"],
                           "after_note": m.get("after_note"),
                           "gap_before": m["gap_before"], "gap_after": m["gap_after"], "capped": m.get("capped"),
                           "read_again": {"before": RM.numbers(before), "after": RM.numbers(after)},
                           "dctl_vs_twin_di": {"mean": round(sum(diffs) / len(diffs), 6),
                                               "max": round(diffs[-1], 6)},
                           "nodes_off_vs_no_reference": {"max_16bit_levels": off_same[0],
                                                         "values_that_differ": off_same[1]},
                           "corrected_vs_no_reference": {"max_16bit_levels": corrected_same[0]},
                           "tone_dctl": m["tone_dctl"], "color_dctl": m["color_dctl"]}
                    entry["clips"].append(row)
                    numbers.setdefault("matches", {})[tag] = entry
                    save()
                    assert entry["correction"][-1]["same_as_without_a_reference"], entry["correction"]
                    # A clip fitted on itself (each clip, or the hero) comes closer to the pictures: the larger gap
                    # smaller, and neither tone nor chroma further by more than 0.002 (a clip already at the
                    # pictures' tone keeps it within that). With a hero, the other clips get the hero's two nodes as
                    # they are (hero_same): their numbers are recorded, not judged.
                    g0, g1 = m["gap_before"], m["gap_after"]
                    if not args.get("match") or n == args["match"]:
                        assert max(g1["tone"], g1["chroma"]) < max(g0["tone"], g0["chroma"]), row
                        assert g1["tone"] <= g0["tone"] + 0.002 and g1["chroma"] <= g0["chroma"] + 0.002, row
                    assert off_same[0] == 0, row
                    assert corrected_same[0] == 0, row
                    assert diffs[-1] < 0.01, row
                    for key in ("black", "mid", "white"):
                        for a, b in zip(m["after"][key], RM.numbers(after)[key]):
                            assert abs(a - b) < 0.002, (key, m["after"], RM.numbers(after))
                    print("  clip %d (%s): gap tone %.4f > %.4f, chroma %.4f > %.4f; DCTL vs twin max %.5f; nodes "
                          "off = no reference: %s" % (n, m["fitted_on"], m["gap_before"]["tone"],
                                                      m["gap_after"]["tone"], m["gap_before"]["chroma"],
                                                      m["gap_after"]["chroma"], diffs[-1], off_same[0] == 0),
                          flush=True)
                numbers.setdefault("matches", {})[tag] = entry
                save()
                state[tag] = res
            return go

        checks.check("warm low key: each clip matched", matched("warm", {"reference": [native(pics["warm.png"])]},
                                                                 ["warm.png"]))
        checks.check("cool high key (4:5, between bars): each clip matched",
                     matched("cool", {"reference": [native(pics["cool.png"])]}, ["cool.png"]))

        def cool_bars():
            ref = numbers["matches"]["cool"]["reference"]
            assert min(ref["black"]) > 0.15, ref  # the lifted picture's own black, not the bars' (DI ~0.03)
            numbers["cool_black_without_bars"] = ref["black"]

        checks.check("the bars around the 4:5 picture are left out of its numbers", cool_bars)
        checks.check("the set of two, clip 1 the hero: every clip gets the hero's match",
                     matched("set", {"reference": [native(pics["golden.png"]), native(pics["teal.png"])], "match": 1},
                             ["golden.png", "teal.png"]))

        def hero_same():
            rows = numbers["matches"]["set"]["clips"]
            assert len(set(r["tone_dctl"] for r in rows)) == 1 and len(set(r["color_dctl"] for r in rows)) == 1, rows
            assert [r["fitted_on"] for r in rows] == ["clip 1, the hero"] * 2, rows

        checks.check("the hero's two DCTLs are on both clips", hero_same)
        checks.check("warm at 50% (the Strength dial)",
                     matched("warm50", {"reference": [native(pics["warm.png"])], "strength": 50}, ["warm.png"]))

        def half_between():
            full = numbers["matches"]["warm"]["clips"]
            half = numbers["matches"]["warm50"]["clips"]
            for a, b in zip(full, half):
                assert a["gap_after"]["tone"] < b["gap_after"]["tone"] < b["gap_before"]["tone"], (a, b)

        checks.check("at 50% each clip sits between the corrected clip and the full match", half_between)

        def inspect():
            res = grade({"action": "inspect", "reference": [native(pics["cool.png"])]})
            assert res["reference"]["read"], res["reference"]
            assert res["reference"]["numbers"] == numbers["matches"]["cool"]["reference"], res["reference"]
            st = run("state")
            assert st["ok"] and not [t for t in st["timelines"] if "reference" in t.lower()], st
            assert not [b for b in st["bins"] if "reference" in b.lower()], st
            numbers["inspect"] = {"numbers": res["reference"]["numbers"], "project_after": st}

        checks.check("inspect reads the cool picture's numbers; no timeline or bin is left", inspect)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        server.stop()
    return end()


LABELS_AFTER = ["REF TONE", "REF COLOR", "CONTRAST", "SAT", "LUMA SAT", "HUE", "SKIN", "VIGNETTE", "SKY", "HALATION",
                "GRAIN", "LOOK", "CST OUT"]

if __name__ == "__main__":
    sys.exit(main())
