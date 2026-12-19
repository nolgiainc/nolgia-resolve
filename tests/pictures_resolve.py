#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof of the look pictures in the NOLGIA Grade window (NOL-2859), of the look preview on the clip
(NOL-2861), and of both following the grade's own CST IN and CST OUT (NOL-2886), in a DaVinci Resolve Studio with its
window, on Windows (or from WSL), against the mock API.

1. Builds the download into a scratch folder and runs its NOLGIA.py inside Resolve the way Workspace > Scripts >
   NOLGIA does (Fusion's RunScript, as tests/inapp_resolve.py does). Nothing is installed. NOLGIA's settings, and so
   its cache of pictures, are in the scratch folder: every picture is made fresh.
2. With no project open (Resolve's own empty Untitled Project, no timeline): opens the Grade window and waits for its
   pictures, which show the built-in frame. Counts the rows with a picture and times the first fill; photographs the
   window. NOLGIA reads DaVinci Resolve's own CST OUT here (both output gammas) as lattices, in a timeline of its own
   that it deletes: the files are checked, and the project is read before and after (nothing may change).
3. Makes and opens a throwaway project ("TEST NOLGIA pictures <time>"; earlier runs' leftovers with that name start
   are deleted first), puts a test clip on a timeline (a 1920 x 1080 16-bit TIFF in Sony S-Log3 / S-Gamut3.Cine,
   made here by code), clicks Refresh pictures from code, and does the same.
   NOLGIA reads Resolve's own CST IN for S-Log3 the same way; the project is read before and after (its versions,
   nodes, stills, timelines, media pool, current timeline and playhead: nothing may change).
4. Compares three looks' pictures (two that keep Resolve's own CST OUT, one that ends on a display and keeps NOLGIA's
   DCTL) with DaVinci Resolve's own still of the same clip graded with that look by the grade engine (no correction,
   no skin node; each in a new color version, put back after): the mean and largest difference in 8-bit levels, on
   the picture's own size, over every pixel and away from edges. Then the same with the Output gamma menu at
   Rec.709-A and the grades made with output_gamma "rec709-a".
5. Preview on this clip (NOL-2861): the Strength dial at 30% and one look, the preview drawn, the clip's color
   versions, its node count, the gallery's stills and the timelines read before and after (nothing may change), the
   preview window photographed, the preview compared with Resolve's still of the clip graded with that look at 30%,
   and the pictures redrawn at the dial's 30% (Pictures follow the Strength dial).
6. Closes the window, deletes the throwaway project and the NOLGIA LUT files the grade added, and quits the Resolve
   it started.

It starts DaVinci Resolve itself (with its window) unless --use-running, and refuses to start when Windows has less
than 10000 MB free or a Resolve is already running. External scripting must be set to Local.

    python3 tests/pictures_resolve.py --out <folder for the photographs and numbers>
"""

import argparse
import array
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as e2e  # noqa: E402
import inapp_resolve as inapp  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer, expect_ok  # noqa: E402

TOKEN = "pictures-token"
PREFIX = "TEST NOLGIA pictures "
# the looks compared with DaVinci Resolve's own still: two Negatives (Resolve's own CST OUT) and a print (it ends on a
# display picture, so CST OUT is NOLGIA's display DCTL); all three through Resolve's own CST IN (NOL-2886)
COMPARED = ("kodak-vision3-250d-5207", "fujifilm-eterna-250d-8563", "kodak-2383-print")
PREVIEW_LOOK = "kodak-vision3-500t-5219"  # the look the preview shows at 30% (NOL-2861)
MIN_FREE_MB = 10000

# Runs in ResolvePython: photographs a window by its title (PrintWindow, so a window under another still comes out).
CAPTURE = r'''
import ctypes, json, struct, sys
from ctypes import wintypes
u = ctypes.windll.user32; g = ctypes.windll.gdi32
try:
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass
title, path = sys.argv[1], sys.argv[2]
h = u.FindWindowW(None, title)
out = {"found": bool(h)}
if h:
    r = wintypes.RECT(); u.GetWindowRect(h, ctypes.byref(r))
    w, hh = r.right - r.left, r.bottom - r.top
    out["rect"] = [r.left, r.top, r.right, r.bottom]
    hdc = u.GetWindowDC(h); mem = g.CreateCompatibleDC(hdc); bmp = g.CreateCompatibleBitmap(hdc, w, hh)
    g.SelectObject(mem, bmp)
    out["printwindow"] = bool(u.PrintWindow(h, mem, 2))
    class BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
    bih = BIH(ctypes.sizeof(BIH), w, -hh, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * hh * 4)
    g.GetDIBits(mem, bmp, 0, hh, buf, ctypes.byref(bih), 0)
    data = buf.raw
    with open(path, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", 54 + len(data), 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, w, -hh, 1, 32, 0, len(data), 0, 0, 0, 0))
        f.write(data)
    g.DeleteObject(bmp); g.DeleteDC(mem); u.ReleaseDC(h, hdc)
print("CAPTURE " + json.dumps(out))
'''

# Runs in ResolvePython: the throwaway projects, and quitting the Resolve this kit started.
PROJECTS = r'''
import json, sys, time
import DaVinciResolveScript as dvr
action, name, prefix = sys.argv[1], sys.argv[2], sys.argv[3]
r = dvr.scriptapp("Resolve")
pm = r.GetProjectManager() if r else None
out = {"ok": False}
def ours():
    pm.GotoRootFolder()
    return [p for p in (pm.GetProjectListInCurrentFolder() or []) if p.startswith(prefix)]
def delete(names):
    gone = []
    for p in names:
        cur = pm.GetCurrentProject()
        if cur is not None and cur.GetName() == p:
            pm.CloseProject(cur)
        for _ in range(10):
            pm.GotoRootFolder()
            if pm.DeleteProject(p) or p not in ours():
                gone.append(p)
                break
            time.sleep(1)
    return gone
if pm is None:
    out["error"] = "no resolve"
elif action == "probe":
    cur = pm.GetCurrentProject()
    out.update(ok=True, version=r.GetVersionString(), project=cur.GetName() if cur else None, page=r.GetCurrentPage())
elif action == "open":
    out["deleted_before"] = delete(ours())
    pm.GotoRootFolder()
    pm.CreateProject(name) or pm.LoadProject(name)
    cur = pm.GetCurrentProject()
    out["project"] = cur.GetName() if cur else None
    out["ok"] = out["project"] == name
elif action == "delete":
    out["deleted"] = delete([name])
    out["left"] = ours()
    out["ok"] = not out["left"]
elif action == "quit":
    r.Quit()
    out["ok"] = True
print("PROJECTS " + json.dumps(out), flush=True)
'''


# ------------------------------------------------------------------ the test clip

def chart_linear(u, v):
    """The test clip's scene in scene linear Rec.709: a warm wall, a face, a 6 x 4 color chart and a gray ramp."""
    rgb = [0.20 + 0.10 * u, 0.15 + 0.06 * u, 0.10 + 0.02 * u]
    rgb = [c * (0.6 + 0.8 * (1.0 - v)) for c in rgb]
    dx, dy = (u - 0.24) * 16.0 / 9.0, v - 0.46
    if math.hypot(dx * 1.15, dy) < 0.26:
        shade = 0.7 + 0.6 * max(0.0, min(1.0, 0.5 - dx * 1.5))
        rgb = [0.44 * shade, 0.29 * shade, 0.20 * shade]
    chart = ((0.17, 0.09, 0.06), (0.52, 0.32, 0.24), (0.11, 0.19, 0.33), (0.10, 0.15, 0.06), (0.24, 0.22, 0.43),
             (0.13, 0.52, 0.41), (0.68, 0.22, 0.03), (0.06, 0.11, 0.39), (0.52, 0.09, 0.12), (0.10, 0.04, 0.14),
             (0.35, 0.50, 0.05), (0.77, 0.36, 0.02), (0.02, 0.05, 0.29), (0.05, 0.30, 0.07), (0.44, 0.03, 0.04),
             (0.86, 0.58, 0.01), (0.50, 0.08, 0.30), (0.00, 0.24, 0.38), (0.88, 0.88, 0.85), (0.58, 0.59, 0.59),
             (0.36, 0.36, 0.36), (0.19, 0.19, 0.19), (0.09, 0.09, 0.09), (0.03, 0.03, 0.03))
    if 0.52 <= u <= 0.96 and 0.18 <= v <= 0.74:
        i, j = int((u - 0.52) / 0.44 * 6), int((v - 0.18) / 0.56 * 4)
        fu, fv = (u - 0.52) / 0.44 * 6 - i, (v - 0.18) / 0.56 * 4 - j
        if 0.08 < fu < 0.92 and 0.08 < fv < 0.92:
            rgb = list(chart[min(j, 3) * 6 + min(i, 5)])
        else:
            rgb = [0.02, 0.02, 0.02]
    if v >= 0.86:
        rgb = [0.18 * 2.0 ** (-6.0 + 9.0 * u)] * 3
    return rgb


def write_slog3_tiff(path, width=1920, height=1080):
    """The scene as a camera would record it in Sony S-Log3 / S-Gamut3.Cine, as an uncompressed 16-bit TIFF."""
    from nolgia_resolve.grading import colour as C
    m = C.gamut_matrix("rec709", "sgamut3cine")
    body = array.array("H")
    for y in range(height):
        v = (y + 0.5) / height
        for x in range(width):
            lin = C.mat_vec(m, chart_linear((x + 0.5) / width, v))
            body.extend(max(0, min(65535, int(round(C.slog3_encode(max(c, 0.0)) * 65535)))) for c in lin)
    if sys.byteorder != "little":
        body.byteswap()
    data = body.tobytes()
    entries = [(256, 4, 1, width), (257, 4, 1, height), (258, 3, 1, 16), (259, 3, 1, 1), (262, 3, 1, 2),
               (273, 4, 1, 8), (277, 3, 1, 3), (278, 4, 1, height), (279, 4, 1, len(data))]
    with open(path, "wb") as handle:
        handle.write(b"II*\x00" + struct.pack("<I", 8 + len(data)))
        handle.write(data)
        handle.write(struct.pack("<H", len(entries)))
        for tag, kind, n, value in entries:
            handle.write(struct.pack("<HHIHH", tag, kind, n, value, 0) if kind == 3 else
                         struct.pack("<HHII", tag, kind, n, value))
        handle.write(struct.pack("<I", 0))


def compare_files(picture_png, still_tif, frame_wh, box=None, scale=None):
    """A row's picture (the PNG the window shows: the frame in the middle of the box, each pixel scale x scale)
    against DaVinci Resolve's still of the clip graded with the same look, brought to the frame's size by the same
    box filter: the differences in 8-bit levels, over every pixel and channel."""
    from test_still import decode_png
    from nolgia_resolve.grading import thumbs
    box = box or thumbs.SIZE
    scale = scale or thumbs.PNG_SCALE
    with open(picture_png, "rb") as handle:
        width, height, rows = decode_png(handle.read())
    assert (width, height) == (box[0] * scale, box[1] * scale), (width, height)
    fw, fh = frame_wh
    left, top = (box[0] - fw) // 2, (box[1] - fh) // 2
    theirs = thumbs.frame_from_tiff(still_tif, lambda c: list(c), fw, fh)
    levels = [[min(255, max(0, int(round(c * 255)))) for c in p] for p in theirs.pixels]

    def flat(x, y):
        """No edge here: every neighbor within 3 levels of the pixel in Resolve's still (an edge is where the
        picture's average before the grade and Resolve's average after it part)."""
        if x in (0, fw - 1) or y in (0, fh - 1):
            return False
        me = levels[y * fw + x]
        return all(abs(levels[(y + dy) * fw + x + dx][c] - me[c]) <= 3
                   for dy in (-1, 0, 1) for dx in (-1, 0, 1) for c in range(3))

    diffs, inside = [], []
    for y in range(fh):
        row = rows[(top + y) * scale + scale // 2]
        for x in range(fw):
            at = ((left + x) * scale + scale // 2) * 3
            here = [abs(row[at + c] - levels[y * fw + x][c]) for c in range(3)]
            diffs.extend(here)
            if flat(x, y):
                inside.extend(here)

    def stats(values):
        values = sorted(values)
        n = len(values)
        return {"mean": round(sum(values) / float(n), 3), "p99": values[int(n * 0.99)], "max": values[-1],
                "within_2": round(sum(1 for d in values if d <= 2) / float(n), 4)} if n else {}

    out = dict(stats(diffs), size=[fw, fh])
    out["away_from_edges"] = dict(stats(inside), pixels=len(inside) // 3)
    return out


# ------------------------------------------------------------------ Windows

def windows_free_mb():
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          "(Get-Counter '\\Memory\\Available MBytes').CounterSamples[0].CookedValue"],
                         capture_output=True, text=True, cwd="/mnt/c/Windows/System32", timeout=60)
    return float(out.stdout.strip().split()[-1])


def main_window_title():
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "(Get-Process Resolve).MainWindowTitle"],
                         capture_output=True, text=True, cwd="/mnt/c/Windows/System32", timeout=60)
    return out.stdout.strip()


def resolve_processes():
    script = ("Get-CimInstance Win32_Process -Filter \"name='fuscript.exe' or name='Resolve.exe'\" | ForEach-Object "
              "{ '{0} {1} {2}' -f $_.ProcessId, $_.Name, $_.CreationDate.ToString('yyyyMMddHHmmss') }")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, text=True,
                         cwd="/mnt/c/Windows/System32", timeout=60)
    return [tuple(l.split()) for l in out.stdout.splitlines() if len(l.split()) == 3]


# ------------------------------------------------------------------ the run

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    parser.add_argument("--use-running", action="store_true", help="use the Resolve already open (not quit after)")
    parser.add_argument("--out", default=None, help="copy the photographs and numbers here")
    opts = parser.parse_args()
    py = subprocess.check_output(["wslpath", "-u", e2e.DEFAULTS["win"][0]], text=True).strip() if e2e.WSL \
        else e2e.DEFAULTS["win"][0]
    app = subprocess.check_output(["wslpath", "-u", e2e.DEFAULTS["win"][1]], text=True).strip() if e2e.WSL \
        else e2e.DEFAULTS["win"][1]
    host = Host(py, app)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-pictures-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = Checks()
    numbers = {}
    plugin = os.path.join(work, "plugin")
    with zipfile.ZipFile(e2e.build.build(os.path.join(work, "dist"))) as archive:
        archive.extractall(plugin)
    script = next(os.path.join(root, "NOLGIA.py") for root, _d, files in os.walk(plugin) if "NOLGIA.py" in files)
    clip = os.path.join(work, "TEST NOLGIA chart slog3.tif")
    t0 = time.time()
    write_slog3_tiff(clip)
    print("  test clip %s (%.0f s)" % (os.path.basename(clip), time.time() - t0), flush=True)
    project = PREFIX + stamp
    luts = os.path.join(e2e.lut_dir(host), "NOLGIA")
    state = {"since": time.strftime("%Y%m%d%H%M%S"), "proc": None, "luts": luts,
             "luts_before": set(os.listdir(luts)) if os.path.isdir(luts) else None}

    def projects(action, name="-"):
        path = os.path.join(work, "projects.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(PROJECTS)
        out = host.py([host.native(path), action, name, PREFIX], timeout=180).stdout
        line = next((l for l in out.splitlines() if l.startswith("PROJECTS ")), None)
        return json.loads(line[len("PROJECTS "):]) if line else {"ok": False, "error": out[-1500:]}

    def start():
        if opts.use_running:
            assert projects("probe").get("ok"), "no Resolve answers scripts"
            return
        free = windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        assert free >= MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not resolve_processes(), "a DaVinci Resolve is already running: %s" % resolve_processes()
        state["proc"] = subprocess.Popen([host.resolve], cwd="/mnt/c" if host.wsl else None,
                                         stdout=open(os.path.join(work, "resolve.log"), "w"), stderr=subprocess.STDOUT)
        end = time.time() + 240
        while time.time() < end:
            probe = projects("probe")
            if probe.get("ok"):
                break
            time.sleep(3)
        assert probe.get("ok"), "Resolve did not answer scripts in 240 s"
        time.sleep(3)
        title = main_window_title()
        print("  %s, open project %r, window %r" % (probe["version"], probe["project"], title), flush=True)
        assert "Software Update" not in title, "Resolve shows its Software Update box"

    if not checks.check("start DaVinci Resolve with its window", start):
        return finish(checks, work, opts, started, numbers, state, host, projects, project)

    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10).start()
    caller = Caller(server.root_url, TOKEN)
    config = os.path.join(work, "config")
    env = {"NOLGIA_TOKEN": TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_ASK_BEFORE_RUN": "0", "NOLGIA_INSTANCE_ID": "pictures-" + stamp}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    wrapper, done = os.path.join(work, "run_1.py"), os.path.join(work, "done_1.txt")
    with open(wrapper, "w", encoding="utf-8") as handle:
        handle.write(inapp.WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done)})
    capture_py = os.path.join(work, "capture.py")
    with open(capture_py, "w", encoding="utf-8") as handle:
        handle.write(CAPTURE)
    state["run"] = None

    def in_window(code, timeout=120):
        return expect_ok(caller.command("run", {"code": code}, timeout=timeout))["value"]

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def photograph(title, name):
        bmp = os.path.join(work, name + ".bmp")
        out = host.py([host.native(capture_py), title, host.native(bmp)], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("CAPTURE ")), None)
        assert line and json.loads(line[8:]).get("found"), out[-800:]
        from nolgia_resolve import still
        png = os.path.join(work, name + ".png")
        still.write_png(still.read_image(bmp), png)
        os.remove(bmp)
        return png

    def opens():
        state["run"] = host.py_popen([host.native(runner), host.native(wrapper)], {}, os.path.join(work, "run_1.log"))
        end = time.time() + 90
        while time.time() < end:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            if status == 200 and any(s["instance_id"] == env["NOLGIA_INSTANCE_ID"] for s in data["sessions"]):
                return
            time.sleep(0.5)
        raise AssertionError("no session within 90 s:\n%s" % window_log()[-1500:])

    if not checks.check("the NOLGIA window opens in Resolve", opens):
        server.stop()
        return finish(checks, work, opts, started, numbers, state, host, projects, project)

    WAIT = ("from nolgia_resolve import panel\n"
            "gw = panel.current.gradewin\n"
            "busy = gw is None or gw.want_frame or gw.want_lattice or (gw.painter is not None and gw.painter.busy)\n"
            "result = None if busy or not getattr(gw, 'last_fill', None) else dict(gw.last_fill, frame=gw.frame.what, "
            "kind=gw.frame.source.get('kind'), line=gw.items['PicturesFrom'].Text, rows_total=len(gw.picture_rows), "
            "with_picture=sum(1 for i in range(len(gw.picture_rows)) if i in gw.pictures), "
            "approximate=gw.approximate, gamma=gw.picture_gamma())\n")

    # Runs in the window: the open project as a person would see it (NOL-2886: nothing may change).
    PROJECT_STATE = r"""
def walk(folder):
    clips = len(folder.GetClipList() or [])
    names = []
    for sub in folder.GetSubFolderList() or []:
        c, n = walk(sub)
        clips += c
        names += [sub.GetName()] + n
    return clips, names
pool = project.GetMediaPool()
clips, folders = walk(pool.GetRootFolder())
tl = project.GetCurrentTimeline()
album = project.GetGallery().GetCurrentStillAlbum()
items = []
if tl:
    for i in range(1, tl.GetTrackCount("video") + 1):
        for it in tl.GetItemListInTrack("video", i) or []:
            items.append({"name": it.GetName(), "versions": it.GetVersionNameList(0),
                          "current": (it.GetCurrentVersion() or {}).get("versionName"),
                          "nodes": it.GetNodeGraph().GetNumNodes()})
result = {"project": project.GetName(),
          "timelines": [project.GetTimelineByIndex(i).GetName() for i in range(1, project.GetTimelineCount() + 1)],
          "timeline": tl.GetName() if tl else None, "playhead": tl.GetCurrentTimecode() if tl else None,
          "pool_clips": clips, "pool_folders": folders,
          "pool_current": pool.GetCurrentFolder().GetName() if pool.GetCurrentFolder() else None,
          "stills": len(album.GetStills() or []) if album else None, "items": items, "page": resolve.GetCurrentPage()}
"""
    LATTICES = r"""
import json, os
from nolgia_resolve import panel
from nolgia_resolve.grading import lattice
folder = lattice.default_store_folder()
found = []
for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
    if name.endswith(".json"):
        with open(os.path.join(folder, name)) as handle:
            info = json.load(handle)
        found.append({"what": info["what"], "points": info["points"], "resolve": info["resolve"],
                      "plugin": info["plugin"], "seconds": info.get("seconds"),
                      "bytes": os.path.getsize(os.path.join(folder, name[:-5] + ".lattice"))})
result = {"folder": folder, "lattices": found, "version": resolve.GetVersionString()}
"""

    def project_state():
        return in_window(PROJECT_STATE)

    def lattice_log():
        return [l for l in window_log().splitlines() if "Color Space Transform" in l or "Color transforms" in l]

    def wait_pictures(limit=300):
        end = time.time() + limit
        while time.time() < end:
            got = in_window(WAIT)
            if got:
                return got
            time.sleep(1.0)
        raise AssertionError("the pictures were not done in %d s" % limit)

    def no_project():
        before = project_state()
        t = time.time()
        in_window("from nolgia_resolve import panel\npanel.current.grade_window().show()\nresult = True")
        got = wait_pictures()
        got["wall_seconds_from_open"] = round(time.time() - t, 1)
        after = project_state()
        got["project_before"], got["project_after"] = before, after
        got["lattices"] = in_window(LATTICES)
        got["lattice_log"] = lattice_log()
        numbers["no_project"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert got["kind"] == "reference", got
        assert got["with_picture"] == got["rows_total"], got
        assert before == after, (before, after)
        whats = sorted(l["what"] for l in got["lattices"]["lattices"])
        if got["approximate"]:
            # Resolve shows its Project Manager (no page): it imports nothing, so NOLGIA waits for a project and the
            # line says so
            assert "Project Manager" in got["line"] and not whats, (got["line"], whats)
        else:
            # Resolve's own CST OUT at both output gammas, read once, named by this Resolve's version
            assert whats == ["CST OUT: Rec.709, Gamma 2.4", "CST OUT: Rec.709, Rec.709-A"], got["lattices"]
            assert "approximate" not in got["line"], got["line"]
        assert all(l["resolve"] == got["lattices"]["version"] for l in got["lattices"]["lattices"]), got["lattices"]
        numbers["photo_no_project"] = photograph("NOLGIA Grade", "grade-window-no-project")

    checks.check("no project: every row has a picture of the built-in frame", no_project)

    def clip_on_timeline():
        res = projects("open", project)
        if res.get("deleted_before"):
            print("  deleted an earlier run's throwaway projects: %s" % res["deleted_before"], flush=True)
        assert res.get("ok"), res
        code = ("items = project.GetMediaPool().ImportMedia([%r]) or []\n"
                "tl = project.GetMediaPool().CreateTimelineFromClips('TEST pictures', items) if items else None\n"
                "project.SetCurrentTimeline(tl)\n"
                "tc = tl.GetCurrentTimecode(); tl.SetCurrentTimecode(tc)\n"
                "item = tl.GetCurrentVideoItem()\n"
                "result = {'items': len(items), 'timeline': tl.GetName(), 'item': item.GetName() if item else None,"
                " 'size': [tl.GetSetting('timelineResolutionWidth'), tl.GetSetting('timelineResolutionHeight')]}\n"
                % host.native(clip))
        got = in_window(code)
        print("  %s" % got, flush=True)
        assert got["item"], got

    def from_clip():
        before = project_state()
        t = time.time()
        in_window("from nolgia_resolve import panel\npanel.current.gradewin.refresh_pictures()\nresult = True")
        got = wait_pictures()
        got["wall_seconds_from_click"] = round(time.time() - t, 1)
        after = project_state()
        got["project_before"], got["project_after"] = before, after
        got["lattices"] = in_window(LATTICES)
        got["lattice_log"] = lattice_log()
        numbers["clip"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert got["kind"] == "clip", got
        assert "Sony S-Log3" in got["line"], got
        assert got["with_picture"] == got["rows_total"], got
        assert before == after, (before, after)
        whats = sorted(l["what"] for l in got["lattices"]["lattices"])
        assert whats == ["CST IN: Sony S-Log3 / S-Gamut3.Cine", "CST OUT: Rec.709, Gamma 2.4",
                         "CST OUT: Rec.709, Rec.709-A"], whats
        assert all(l["resolve"] == got["lattices"]["version"] for l in got["lattices"]["lattices"]), got["lattices"]
        assert not got["approximate"] and "approximate" not in got["line"], got["line"]
        numbers["photo_clip"] = photograph("NOLGIA Grade", "grade-window-clip")

    if checks.check("a test clip on a timeline in a throwaway project", clip_on_timeline):
        checks.check("Refresh: every row has a picture of the clip under the playhead", from_clip)
        COMPARE = r"""
import os
from nolgia_resolve import panel
from nolgia_resolve.grading import engine
gw = panel.current.gradewin
ops = panel.current.controller.ops
slug, strength, still = %(slug)r, %(strength)r, %(still)r
tag = next(i for i, (row, s) in enumerate(gw.picture_rows) if s.key.startswith("look:" + slug + ":"))
item = timeline.GetCurrentVideoItem()
before = {"versions": item.GetVersionNameList(0), "nodes": item.GetNodeGraph().GetNumNodes()}
args = engine.validate_args({"action": "apply", "look": slug, "strength": strength, "correct": False, "skin": False,
                             "clips": "current", "camera": "auto", "output_gamma": %(gamma)r})
res = engine.Grader(ops, panel.current.log).run(args)
exported = ops._export_still(project, still)
item.LoadVersionByName(before["versions"][0], 0)
shown = gw.preview.shown.get("after") if %(preview)r else gw.pictures.get(tag)
frame = gw.preview.frame if %(preview)r else gw.frame
result = {"look": slug, "strength": strength, "picture": shown, "still": still if exported else None,
          "frame": [frame.width, frame.height], "before": before,
          "graded_nodes": [n["label"] for n in res["clips"][0]["nodes"]], "camera": res["clips"][0]["camera"],
          "version": res["clips"][0]["version"], "cst_in": res["clips"][0].get("cst_in"), "cst_out": res.get("cst_out"),
          "output_gamma": res.get("output_gamma"), "pictures_gamma": gw.picture_gamma()}
"""

        def compare_all(gamma, label):
            for slug in COMPARED:
                def compare(slug=slug):
                    still = os.path.join(work, "graded %s 100 %s.tif" % (slug, label))
                    got = in_window(COMPARE % {"slug": slug, "strength": 1.0, "still": host.native(still),
                                               "preview": False, "gamma": gamma}, timeout=300)
                    assert got["picture"] and got["still"], got
                    got.update(compare_files(host.local(got["picture"]), still, got["frame"]))
                    numbers.setdefault("compare", []).append(got)
                    print("  %s" % json.dumps(got), flush=True)
                    assert got["mean"] <= 2.0, got
                    assert got["away_from_edges"]["mean"] <= 0.5 and got["away_from_edges"]["max"] <= 2, got

                checks.check("%s: the %s picture against Resolve's still of the clip graded with it" % (label, slug),
                             compare)

        compare_all("auto", "Gamma 2.4 (the default on Windows)")

        def to_rec709a():
            before = project_state()
            in_window("from nolgia_resolve import panel\nfrom nolgia_resolve.gradewin import GAMMAS\n"
                      "gw = panel.current.gradewin\n"
                      "gw.items['Gamma'].CurrentIndex = [k for k, _ in GAMMAS].index('rec709-a')\n"
                      "gw._gamma_changed()\nresult = True")
            got = wait_pictures()
            got["project_before"], got["project_after"] = before, project_state()
            numbers["rec709a"] = got
            print("  %s" % json.dumps(got), flush=True)
            assert got["gamma"] == "rec709-a" and got["with_picture"] == got["rows_total"], got
            assert not got["approximate"], got["line"]
            assert got["project_before"] == got["project_after"], got

        if checks.check("the Output gamma menu at Rec.709-A: every picture again", to_rec709a):
            compare_all("rec709-a", "Rec.709-A")
            in_window("from nolgia_resolve import panel\ngw = panel.current.gradewin\n"
                      "gw.items['Gamma'].CurrentIndex = 0\ngw._gamma_changed()\nresult = True")
            wait_pictures()

        PREVIEW = r"""
from nolgia_resolve import panel
from nolgia_resolve.grading import looks
gw = panel.current.gradewin
item = timeline.GetCurrentVideoItem()
def state():
    album = project.GetGallery().GetCurrentStillAlbum()
    return {"versions": item.GetVersionNameList(0), "current": (item.GetCurrentVersion() or {}).get("versionName"),
            "nodes": item.GetNodeGraph().GetNumNodes(), "stills": len(album.GetStills() or []) if album else None,
            "timelines": project.GetTimelineCount(), "page": resolve.GetCurrentPage()}
step = %(step)r
state_before = state() if step == "open" else None
if step == "open":
    gw.items["Strength"].Value = 30  # DaVinci Resolve also sends ValueChanged for this, a moment later
    gw._on_strength(None)
    gw.preview_on_clip()
if step == "pick":
    # the row's look, as CurrentItemChanged hands it over (a script cannot click a row): after the dial's own
    # ValueChanged, which follows the list's pick (none) and so clears the look
    gw.preview.follow(looks.BY_SLUG[%(look)r].name, gw.sources[gw._source_key("look", %(look)r)], 0.3)
p = gw.preview
result = {"state_before": state_before, "state": state(), "busy": p.painter.busy, "after": p.shown.get("after"),
          "before": p.shown.get("before"),
          "frame": [p.frame.width, p.frame.height], "what": p.frame.what, "line": p.items["PreviewLine"].Text,
          "after_text": p.items["After"].Text[:120]}
"""

        def preview_changes_nothing():
            project_before = project_state()
            first = in_window(PREVIEW % {"step": "open", "look": PREVIEW_LOOK})
            time.sleep(2.0)
            started = time.time()
            got = in_window(PREVIEW % {"step": "pick", "look": PREVIEW_LOOK})
            while got["busy"] and time.time() < started + 120:
                time.sleep(0.5)
                got = in_window(PREVIEW % {"step": "read", "look": PREVIEW_LOOK})
            got["seconds_after_pick"] = round(time.time() - started, 1)
            got["state_before"] = first["state_before"]
            got["project_before"], got["project_after"] = project_before, project_state()
            numbers["preview"] = got
            print("  %s" % json.dumps(got), flush=True)
            assert not got["busy"] and got["after"] and got["before"], got
            assert "at 30%" in got["after_text"], got
            assert "clip 1, TEST NOLGIA chart slog3.tif" in got["line"], got
            assert {k: v for k, v in got["state"].items() if k != "page"} == \
                {k: v for k, v in first["state_before"].items() if k != "page"}, (first["state_before"], got["state"])
            assert {k: v for k, v in got["project_after"].items() if k != "page"} == \
                {k: v for k, v in got["project_before"].items() if k != "page"}, got
            assert "approximate" not in got["line"], got["line"]
            numbers["photo_preview"] = photograph("NOLGIA Preview", "preview-window")

        def preview_against_resolve():
            still = os.path.join(work, "graded %s 30.tif" % PREVIEW_LOOK)
            got = in_window(COMPARE % {"slug": PREVIEW_LOOK, "strength": 0.3, "still": host.native(still),
                                       "preview": True, "gamma": "auto"}, timeout=300)
            assert got["picture"] and got["still"], got
            from nolgia_resolve.previewwin import SIZE as PREVIEW_SIZE
            got.update(compare_files(host.local(got["picture"]), still, got["frame"], box=PREVIEW_SIZE, scale=1))
            numbers["compare_preview_30"] = got
            print("  %s" % json.dumps(got), flush=True)
            assert got["mean"] <= 2.0, got
            assert got["away_from_edges"]["mean"] <= 0.5 and got["away_from_edges"]["max"] <= 2, got

        def pictures_follow_the_dial():
            t = time.time()
            in_window("from nolgia_resolve import panel\ngw = panel.current.gradewin\n"
                      "gw.items['FollowStrength'].Checked = True\ngw._queue_pictures()\nresult = True")
            got = wait_pictures()
            got["wall_seconds"] = round(time.time() - t, 1)
            got["strength"] = in_window("from nolgia_resolve import panel\nresult = panel.current.gradewin.picture_strength()")
            numbers["follow_30"] = got
            print("  %s" % json.dumps(got), flush=True)
            assert got["strength"] == 0.3 and got["with_picture"] == got["rows_total"], got

        if checks.check("Preview on this clip: %s at 30%%, nothing in the project changes" % PREVIEW_LOOK,
                        preview_changes_nothing):
            checks.check("the preview at 30% against Resolve's still of the clip graded at 30%", preview_against_resolve)
        checks.check("the pictures follow the Strength dial (30%)", pictures_follow_the_dial)

    def closes():
        assert in_window("import nolgia_resolve\nresult = nolgia_resolve.close_window()") is True
        end = time.time() + 60
        while time.time() < end and not os.path.exists(done):
            time.sleep(0.5)
        assert os.path.exists(done) and open(done, encoding="utf-8").read().startswith("ended")

    checks.check("close the NOLGIA window", closes)
    log = window_log()
    numbers["log_pictures"] = [l for l in log.splitlines() if "Look pictures" in l or "hit a bug" in l][-8:]
    if state["run"] is not None and state["run"].poll() is None:
        state["run"].kill()
    server.stop()
    return finish(checks, work, opts, started, numbers, state, host, projects, project)


def finish(checks, work, opts, started, numbers, state, host, projects, project):
    def delete():
        res = projects("delete", project)
        assert res.get("ok"), res
        print("  deleted %s; none of this kit's projects left" % res.get("deleted"), flush=True)

    if state.get("proc") is not None or opts.use_running:
        checks.check("delete the throwaway project", delete)
    if state.get("proc") is not None:
        def quits():
            projects("quit")
            end = time.time() + 90
            while time.time() < end and any(p[1] == "Resolve.exe" for p in resolve_processes()):
                time.sleep(2)
            left = [p for p in resolve_processes() if p[2] >= state["since"]]
            if left:
                for pid, _name, _ in left:  # this kit's own Resolve and its script processes only
                    subprocess.run(["taskkill.exe", "/PID", pid, "/F"], capture_output=True, cwd="/mnt/c")
                raise AssertionError("Resolve did not quit; ended its processes %s" % left)
        checks.check("quit the Resolve this kit started", quits)
        numbers["resolve_processes_left"] = resolve_processes()
    luts, before = state.get("luts"), state.get("luts_before")
    if luts and os.path.isdir(luts):  # the grade installed NOLGIA's LUTs: take away only those this run added
        added = sorted(set(os.listdir(luts)) - (before or set()))
        for name in added:
            try:
                os.remove(os.path.join(luts, name))
            except OSError:
                pass
        if before is None and not os.listdir(luts):
            os.rmdir(luts)
        numbers["luts_added_and_removed"] = added
    if opts.out:
        os.makedirs(opts.out, exist_ok=True)
        for key in ("photo_no_project", "photo_clip", "photo_preview"):
            if numbers.get(key) and os.path.isfile(numbers[key]):
                shutil.copy(numbers[key], opts.out)
                numbers[key] = os.path.join(opts.out, os.path.basename(numbers[key]))
        with open(os.path.join(opts.out, "numbers.json"), "w") as handle:
            json.dump(numbers, handle, indent=1)
    print("NUMBERS " + json.dumps(numbers), flush=True)
    return e2e.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
