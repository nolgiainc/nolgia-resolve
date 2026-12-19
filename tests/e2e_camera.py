#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""End-to-end proof of each clip's camera (NOL-2868): the real plugin next to a real DaVinci Resolve Studio, against
the mock API, each command sent through the mock's caller API as the NOLGIA Agent's tools send it.

1. Makes test clips with ffmpeg from made pictures (tests/camera_footage.py), named and tagged like cameras' own:
     1 C0001.MP4            S-Log3 picture, Sony XML in the file (CaptureGammaEquation s-log3-cine)
     2 C0006.MP4            S-Log3 picture, Sony XML in the file (s-log3, primaries S-Gamut3)
     3 DJI_0002.MP4         a log picture (a stand-in: NOLGIA has no D-Log M formula), make DJI, model Osmo Pocket 3
     4 DJI_0003.MP4         a Rec.709 picture, make DJI, no model
     5 DJI_0004.MP4         a D-Log picture, make DJI, a model with no log of its own known
     6 A001_C002_R1AB.MOV   a Log3G10 picture (ProRes), make RED
     7 OM_0007.MOV          a log picture (a stand-in for OM-Log400), make OM Digital Solutions
   and two chart clips (--chart, a 16-bit TIFF; its JSON lists the patches) read as S-Log3 / S-Gamut3 and RED Log3G10.
   The logs are written as cameras write them: the curve's code values as the file's Y codes, so DaVinci Resolve
   reads them from video range.
2. Builds the download zip, starts DaVinci Resolve without its window (`Resolve -nogui`; it refuses to use a Resolve
   that is already open), makes a throwaway project ("TEST NOLGIA camera ...", not colour managed) with the clips.
3. Runs serve, then:
   a. grade inspect: each clip's camera, how it was found, sure or not; nothing in the project changes;
   b. grade apply: it asks about clip 5 instead of guessing, and nothing changes;
   c. with clip 5 said (`cameras`): it refuses clip 3 by name, D-Log M having no LUT on this computer;
   d. with a made-up D-Log M LUT's folder (`folders`): CST IN read back from each clip (the Color Space Transform's
      settings from an exported still, or the maker's LUT DCTL), and clips 3 and 7 against the maker's LUT applied
      here to the clip's own picture;
   e. the two new Color Space Transform inputs (S-Log3 / S-Gamut3, RED Log3G10 / REDWideGamutRGB) on the charts, with
      no tone mapping and no OOTF, against colour.py.
4. Deletes the project, the files it added to Resolve's LUT folder and the scratch folder, and quits the Resolve it
   started.

Usage (WSL, with the Windows Resolve):
    python3 tests/e2e_camera.py --chart C:/path/chart16.tif
"""

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import camera_footage as F  # noqa: E402
import e2e_grade_fx as X  # noqa: E402
import e2e_output_gamma as G  # noqa: E402
import e2e_resolve as E  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402
from nolgia_resolve.grading import colour as C, cst, measure as M  # noqa: E402

PREFIX = "TEST NOLGIA camera "
W, H = 384, 216
OLYMPUS = "Olympus OM-Log400_to_BT.709_v1.0.cube"
TEST_LUT = "TEST DJI D-Log M to Rec.709.cube"

PROPS = r'''
import json, sys
import DaVinciResolveScript as dvr
resolve = dvr.scriptapp("Resolve")
tl = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
out = {"ok": True, "clips": []}
for item in tl.GetItemListInTrack("video", 1):
    props = item.GetMediaPoolItem().GetClipProperty() or {}
    out["clips"].append(dict((k, v) for k, v in props.items() if v and any(w in k for w in (
        "Camera", "Gamma", "Color Space", "Codec", "Format", "Data Level", "Resolution", "Clip Name"))))
print("HELPER " + json.dumps(out, default=str), flush=True)
'''


# ------------------------------------------------------------------ the test clips

def box(kind, payload=b""):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def full(kind, payload=b""):
    return box(kind, b"\0\0\0\0" + payload)


def qt_text(kind, text):
    data = text.encode("utf-8")
    return box(kind, struct.pack(">HH", len(data), 0x55C4) + data)


def sony_xml(gamma, primaries, model="ILME-FX3"):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:'
            'nonRealTimeMeta:ver.2.20">\n<Device manufacturer="Sony" modelName="%s" serialNo="0000000"/>\n'
            '<AcquisitionRecord><Group name="CameraUnitMetadataSet">\n'
            '<Item name="CaptureGammaEquation" value="%s"/>\n<Item name="CaptureColorPrimaries" value="%s"/>\n'
            '</Group></AcquisitionRecord>\n</NonRealTimeMeta>\n' % (model, gamma, primaries))


def sony_meta(gamma, primaries):
    xml = sony_xml(gamma, primaries).encode("utf-8")
    return full(b"meta", full(b"hdlr", b"\0\0\0\0nrtm" + b"\0" * 12 + b"\0") + full(b"xml ", xml))


def user_data(make, model=None):
    return box(b"udta", qt_text(b"\xa9mak", make) + (qt_text(b"\xa9mod", model) if model else b""))


def add_to_moov(path, extra):
    """Appends boxes to the file's moov, which ffmpeg writes last: no media offset moves."""
    with open(path, "rb") as handle:
        data = handle.read()
    at, last = 0, None
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        last = (at, size, kind)
        at += size
    start, size, kind = last
    assert kind == b"moov" and start + size == len(data), "moov is not the last box of %s" % path
    with open(path, "wb") as handle:
        handle.write(data[:start] + struct.pack(">I4s", size + len(extra), b"moov") + data[start + 8:] + extra)


def write_ppm(path, pixels, w=W, h=H):
    with open(path, "wb") as handle:
        handle.write(b"P6\n%d %d\n65535\n" % (w, h))
        handle.write(b"".join(struct.pack(">3H", *(int(round(min(1.0, max(0.0, c)) * 65535)) for c in p))
                              for p in pixels))


# (file, what the picture is: (scene, recorded as, stops, form), the boxes added to moov)
CLIPS = (
    ("C0001.MP4", ("day", "slog3", -2, "video"), lambda: sony_meta("s-log3-cine", "S-Gamut3.Cine")),
    ("C0006.MP4", ("day", "slog3sg3", -2, "video"), lambda: sony_meta("s-log3", "S-Gamut3")),
    ("DJI_0002.MP4", ("day", "dlog", -2, "video"), lambda: user_data("DJI", "Osmo Pocket 3")),
    ("DJI_0003.MP4", ("interior", "bt709", 0, "code"), lambda: user_data("DJI")),
    ("DJI_0004.MP4", ("day", "dlog", -2, "video"), lambda: user_data("DJI", "FC3582")),
    ("A001_C002_R1AB.MOV", ("day", "log3g10", -1, "video"), lambda: user_data("RED", "KOMODO 6K")),
    ("OM_0007.MOV", ("day", "vlog", -2, "video"), lambda: user_data("OM Digital Solutions", "OM-1")),
)


def make_clips(work):
    """The test clips in work: each picture as a 16-bit PPM, encoded by ffmpeg (H.264 in MP4, ProRes 422 HQ in MOV),
    two seconds, BT.709 matrix, video range; then the metadata boxes."""
    out = []
    for name, (kind, how, stops, form), extra in CLIPS:
        ppm = os.path.join(work, name + ".ppm")
        write_ppm(ppm, F.record(F.scene(kind, W, H), how, stops, form))
        path = os.path.join(work, name)
        codec = (["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"] if name.endswith(".MOV") else
                 ["-c:v", "libx264", "-profile:v", "high", "-crf", "8", "-pix_fmt", "yuv420p"])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "24", "-t", "2", "-i", ppm,
                        "-vf", "scale=out_color_matrix=bt709:out_range=tv"] + codec +
                       ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
                        "-color_trc", "bt709", "-an", "-map_metadata", "-1", "-fflags", "+bitexact", path],
                       check=True)
        os.remove(ppm)
        add_to_moov(path, extra())
        out.append(path)
    return out


def made_lut(path, size=17):
    """A made-up conversion LUT, a stand-in for a maker's D-Log M to Rec.709 one: D-Log / D-Gamut to NOLGIA's display
    rendering. NOLGIA has no D-Log M formula; this proves the path, not DJI's own numbers."""
    to = C.camera_to_dwg("dlog")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('TITLE "TEST DJI D-Log M to Rec.709 (made up)"\nLUT_3D_SIZE %d\n' % size)
        for b in range(size):
            for g in range(size):
                for r in range(size):
                    rgb = C.dwg_to_display(to([r / (size - 1.0), g / (size - 1.0), b / (size - 1.0)]))
                    handle.write("%.6f %.6f %.6f\n" % tuple(min(1.0, max(0.0, v)) for v in rgb))


def read_cube(path):
    size, rows = None, []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = line.split()
            if not parts or parts[0].startswith("#"):
                continue
            if parts[0] == "LUT_3D_SIZE":
                size = int(parts[1])
            elif len(parts) == 3:
                try:
                    rows.append([float(v) for v in parts])
                except ValueError:
                    continue
    assert size and len(rows) == size ** 3, (path, size, len(rows))
    return size, rows


def apply_cube(cube, rgb):
    """Trilinear, as a DCTL's APPLY_LUT."""
    size, rows = cube
    pos = [min(max(v, 0.0), 1.0) * (size - 1) for v in rgb]
    lo = [min(int(p), size - 2) for p in pos]
    fr = [p - l for p, l in zip(pos, lo)]
    out = [0.0, 0.0, 0.0]
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = ((fr[0] if dr else 1 - fr[0]) * (fr[1] if dg else 1 - fr[1]) * (fr[2] if db else 1 - fr[2]))
                v = rows[(lo[2] + db) * size * size + (lo[1] + dg) * size + lo[0] + dr]
                out = [o + w * x for o, x in zip(out, v)]
    return out


def levels(got, want):
    """(max, mean) difference in 8-bit levels over grid points."""
    d = [abs(a - b) * 255 for p, q in zip(got, want) for a, b in zip(p, q)]
    return max(d), sum(d) / len(d)


# ------------------------------------------------------------------ the run

EXPECT = {  # clip: (camera, sure, words in found_by)
    1: ("slog3", True, "the file's own XML (Sony): CaptureGammaEquation s-log3-cine"),
    2: ("slog3sg3", True, "the file's own XML (Sony): CaptureGammaEquation s-log3"),
    3: ("dlogm", True, "the picture measures as log"),
    4: ("rec709", True, "the picture measures as not log"),
    5: (None, False, "the maker has more than one log"),
    6: ("log3g10", True, "the picture measures as log"),
    7: ("omlog400", True, "the picture measures as log"),
}
CST_IN = {1: cst.CAMERAS["slog3"], 2: cst.CAMERAS["slog3sg3"], 4: cst.REC709_IN, 5: cst.CAMERAS["dlog"],
          6: cst.CAMERAS["log3g10"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chart", required=True, help="the 16 x 9 chart TIFF; its JSON has the same name with .json")
    parser.add_argument("--resolve-python", default=E.DEFAULTS["win"][0])
    parser.add_argument("--resolve", default=E.DEFAULTS["win"][1])
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    if E.WSL and opts.resolve_python[1:3] == ":\\":
        opts.resolve_python = subprocess.check_output(["wslpath", "-u", opts.resolve_python], text=True).strip()
        opts.resolve = subprocess.check_output(["wslpath", "-u", opts.resolve], text=True).strip()
    host = E.Host(opts.resolve_python, opts.resolve)
    chart_path = host.local(opts.chart) if E.WSL and opts.chart[1:3] == ":/" else opts.chart
    with open(os.path.splitext(chart_path)[0] + ".json", encoding="utf-8") as handle:
        chart = json.load(handle)
    cols, rows, source = chart["cols"], chart["rows"], chart["patches"]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(E.scratch_root(host), "nolgia-camera-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None}
    resolve_luts = E.lut_dir(host)
    grade_dir = os.path.join(resolve_luts, "NOLGIA Grade")
    lut_folder = os.path.join(work, "test luts")
    charts = ["chart_SLOG3SG3.tif", "chart_LOG3G10.tif"]
    files = []

    def listing(folder):
        found = set()
        for top, _, names in os.walk(folder):
            found.update(os.path.join(top, f) for f in names)
        return found

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None
    # DaVinci Resolve's own log, where a DCTL it cannot compile is named ("Error Processing DaVinci CTL"): the node
    # then passes its input through, so the picture checks alone could miss it.
    log_path = None  # read on Windows through WSL only
    if host.wsl:
        log_path = os.path.join(host.local(host.windows_env("APPDATA")), "Blackmagic Design", "DaVinci Resolve",
                                "Support", "logs", "davinci_resolve.log")

    def dctl_errors():
        """Resolve's log lines since this run's Resolve started that name a DCTL it could not compile."""
        if not log_path or not os.path.exists(log_path):
            return None
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
        since = state.get("log_from", 0) if len(lines) >= state.get("log_from", 0) else 0
        return [l.strip() for l in lines[since:] if "Error Processing DaVinci CTL" in l]

    def no_dctl_errors():
        errors = dctl_errors()
        if errors is None:
            print("  DaVinci Resolve's log was not found; not read", flush=True)
            return
        print("  DaVinci Resolve's log: %d DCTL errors since it started" % len(errors), flush=True)
        assert not errors, "\n".join(e[-200:] for e in errors[:6])

    def build_and_make():
        path = E.build.build(os.path.join(work, "dist"))
        with zipfile.ZipFile(path) as archive:
            archive.extractall(os.path.join(work, "plugin"))
        files.extend(make_clips(work))
        for f in charts:
            shutil.copyfile(chart_path, os.path.join(work, f))
            files.append(os.path.join(work, f))
        os.makedirs(lut_folder)
        made_lut(os.path.join(lut_folder, TEST_LUT))
        print("  %s" % ", ".join(os.path.basename(f) for f in files), flush=True)

    def resolve_ready():
        probe = E.helper(host, work, "probe")
        assert not probe["ok"] and not host.resolve_running(), \
            "DaVinci Resolve is already open: this proof starts its own and touches no other"
        if log_path and os.path.exists(log_path):
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                state["log_from"] = sum(1 for _ in handle)
        state["resolve_proc"] = host.start_resolve(os.path.join(work, "resolve.log"))
        end = time.time() + 60
        while not state.get("pids") and time.time() < end:
            time.sleep(2)
            state["pids"] = G.resolve_pids(host)
        end = time.time() + 240
        while time.time() < end:
            probe = E.helper(host, work, "probe")
            if probe["ok"]:
                break
            assert state["resolve_proc"].poll() is None, "Resolve exited early"
            time.sleep(3)
        assert probe["ok"], "Resolve did not answer scripts within 240 s: %s" % probe.get("error", "")[-300:]
        assert probe["studio"] is True, probe
        print("  %s %s" % (probe["product"], probe["version"]), flush=True)

    def setup():
        res = E.helper(host, work, "setup", {"name": name})
        assert res["ok"], res
        res = G.helper(host, work, "media", {"files": [host.native(f) for f in files]})
        assert res["ok"], res
        assert res["science"] == "davinciYRGB", res
        print("  clips %s, color science %s" % (res["clips"], res["science"]), flush=True)
        path = os.path.join(work, "props_helper.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(PROPS)
        out = host.py([host.native(path)], timeout=120)
        line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
        if line:
            for n, props in enumerate(json.loads(line[7:])["clips"], start=1):
                print("  clip %d, DaVinci Resolve's properties: %s" % (n, json.dumps(props, sort_keys=True)), flush=True)

    def teardown():
        res = G.helper(host, work, "teardown", {"name": name, "prefix": PREFIX})
        assert res["ok"], res
        if os.path.isdir(grade_dir):
            added = listing(grade_dir) - (grade_before or set())
            for path in added:
                os.remove(path)
            for top, dirs, names in sorted(os.walk(grade_dir), reverse=True):
                if top != grade_dir and not os.listdir(top) and grade_before is not None \
                        and not any(p.startswith(top + os.sep) for p in grade_before):
                    os.rmdir(top)
            if grade_before is None:
                shutil.rmtree(grade_dir, ignore_errors=True)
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
        if host.resolve_running() and state.get("pids"):
            for pid in state["pids"]:
                subprocess.run(["cmd.exe", "/c", "taskkill /PID %d /T /F" % pid], capture_output=True, cwd="/mnt/c",
                               timeout=60)
            time.sleep(5)
            assert not host.resolve_running(), "Resolve.exe is still running"
            raise AssertionError("Resolve did not quit; ended the Resolve this run started (%s) by its id"
                                 % ", ".join(str(p) for p in state["pids"]))
        assert not host.resolve_running(), "Resolve.exe is still running"

    if not (checks.check("build the download and make the test clips", build_and_make)
            and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready)):
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)
    if not checks.check("throwaway project with seven camera clips and two charts, not colour managed", setup):
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)

    server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
    caller = E.Caller(server.root_url, E.TOKEN)
    native = host.native
    env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
           "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config")),
           "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": "camera-e2e-" + stamp}
    serve_py = os.path.join(work, "serve_camera.py")
    with open(serve_py, "w", encoding="utf-8") as handle:
        handle.write(X.SERVE)
    log_path = os.path.join(work, "serve.log")
    proc = host.py_popen([native(serve_py), native(os.path.join(work, "plugin", "Utility"))], env, log_path)

    def serve_log():
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def grid(n, label):
        path = os.path.join(work, "%s.tif" % label)
        res = G.helper(host, work, "frame", {"clip": n, "path": native(path)})
        assert res["ok"], res
        return M.read_tiff_grid(path)

    def nodes(n):
        res = G.helper(host, work, "nodes", {"clip": n})
        assert res["ok"], res
        return res

    def still_nodes(n, label):
        folder = os.path.join(work, "still-%s" % label)
        res = G.helper(host, work, "still", {"clip": n, "folder": native(folder)})
        assert res["ok"], res
        from nolgia_resolve.grading import drx
        with open(os.path.join(folder, res["files"][0]), encoding="utf-8", errors="replace") as handle:
            return drx.read_tree(drx.read_still(handle.read()))

    def command(kind, args, timeout=900):
        return caller.command(kind, args, timeout=timeout)

    detect = list(range(1, len(CLIPS) + 1))
    plain = {"action": "apply", "clips": detect, "correct": False, "skin": False, "look": "none"}
    raw = {}

    try:
        def connects():
            end = time.time() + 60
            while time.time() < end:
                status, data = caller.http("GET", "/v1/bridge/sessions")
                ours = [s for s in (data["sessions"] if status == 200 else [])
                        if s["instance_id"] == env["NOLGIA_INSTANCE_ID"]]
                if ours:
                    return
                assert proc.poll() is None, "serve exited early:\n" + serve_log()[-3000:]
                time.sleep(0.5)
            raise AssertionError("no session within 60 s:\n" + serve_log()[-2000:])

        if not checks.check("serve connects", connects):
            raise SystemExit

        def inspect():
            before = dict((n, nodes(n)) for n in detect)
            for n in (3, 7):
                raw[n] = grid(n, "clip%d_raw" % n)
            cmd = command("grade", {"action": "inspect", "clips": detect}, timeout=600)
            assert cmd["status"] == "succeeded", cmd
            res = cmd["result"]
            wrong = []
            for clip in res["clips"]:
                n = clip["clip"]
                print("  clip %d %s: camera %s, sure %s, found by: %s" % (
                    n, clip["name"], clip["camera"], clip["camera_sure"], clip["camera_found_by"]), flush=True)
                if clip.get("camera_ask"):
                    print("    asks: %s" % clip["camera_ask"], flush=True)
                if clip.get("camera_cst_in"):
                    print("    CST IN would be: %s" % clip["camera_cst_in"], flush=True)
                want = EXPECT[n]
                if (clip["camera"], clip["camera_sure"]) != want[:2] or want[2] not in clip["camera_found_by"]:
                    wrong.append(n)
            after = dict((n, nodes(n)) for n in detect)
            assert after == before, "inspect changed the project"
            assert res["clips"][6]["camera_cst_in"].startswith("the maker's LUT Olympus OM-Log400"), res["clips"][6]
            assert res["clips"][2]["camera_cst_in"].startswith("refused: DJI D-Log M"), res["clips"][2]
            assert not wrong, "clips not as expected: %s" % wrong
            print("  every clip's version and nodes read back the same before and after", flush=True)

        checks.check("inspect names each clip's camera, how it was found and whether it is sure; nothing changes",
                     inspect)

        def asks():
            before = dict((n, nodes(n)) for n in detect)
            cmd = command("grade", plain)
            assert cmd["status"] == "failed", cmd
            print("  answer: %s" % cmd["error"][:600], flush=True)
            assert "Which is clip 5 (DJI_0004.MP4): DJI D-Log M (dlogm) or DJI D-Log / D-Gamut (dlog)?" in cmd["error"]
            assert dict((n, nodes(n)) for n in detect) == before, "a refused grade changed the project"
            cmd = command("grade", dict(plain, cameras={"5": "dlog"}))
            assert cmd["status"] == "failed", cmd
            print("  with clip 5 said: %s" % cmd["error"][:600], flush=True)
            assert "Clip 3 (DJI_0002.MP4) was recorded in DJI D-Log M: DJI D-Log M is not in DaVinci Resolve's " \
                   "Color Space Transform" in cmd["error"], cmd["error"]
            assert dict((n, nodes(n)) for n in detect) == before, "a refused grade changed the project"
            print("  every clip's version and nodes read back the same after both", flush=True)

        checks.check("apply asks about clip 5 instead of guessing, then refuses D-Log M by name with no LUT for it; "
                     "nothing changes", asks)

        def applies():
            cmd = command("grade", dict(plain, cameras={"5": "dlog"}, folders=[native(lut_folder)]))
            assert cmd["status"] == "succeeded", cmd
            res = cmd["result"]
            for clip in res["clips"]:
                print("  clip %d %s: %s; CST IN %s%s" % (clip["clip"], clip["name"], clip["camera"], clip["cst_in"],
                                                          ("; CST OUT %s" % clip["cst_out"]["node"])
                                                          if clip.get("cst_out") else ""), flush=True)
            bad = []
            for n in detect:
                tree = still_nodes(n, "clip%d" % n)
                cst_in = next(t for t in tree if t.label == "CST IN")
                if n in CST_IN:
                    params = cst_in.ofx()
                    got = (params.get("inputColorSpace"), params.get("inputGamma"))
                    print("  clip %d CST IN read back: %s / %s" % (n, got[0], got[1]), flush=True)
                    if got != CST_IN[n]:
                        bad.append(n)
                else:
                    lut = nodes(n)["nodes"][0]["lut"]
                    print("  clip %d CST IN read back: %s; CST OUT %s" % (n, lut, nodes(n)["nodes"][-1]["lut"]),
                          flush=True)
                    want = TEST_LUT if n == 3 else OLYMPUS
                    if not lut.replace("\\", "/").endswith("CST IN/Maker LUTs/%s.dctl" % want[:-5]):
                        bad.append(n)
            far = []
            for n, path in ((3, os.path.join(lut_folder, TEST_LUT)),
                            (7, os.path.join(resolve_luts, "Olympus", OLYMPUS))):
                got = grid(n, "clip%d_graded" % n)
                cube = read_cube(path)
                want = [apply_cube(cube, p) for p in raw[n]]
                worst, mean = levels(got, want)
                print("  clip %d graded against the maker's LUT applied here to its own picture: max %.2f, mean %.2f "
                      "levels (%d points)" % (n, worst, mean, len(got)), flush=True)
                if worst >= 3.0:
                    far.append((n, round(worst, 2), round(mean, 2)))
            assert not bad, "CST IN not as expected on clips %s" % bad
            assert not far, "not the maker's LUT's picture: %s" % far

        checks.check("apply with clip 5 said and a D-Log M LUT's folder: each CST IN read back; D-Log M and "
                     "OM-Log400 through the maker's LUT", applies)

        def new_csts():
            for n, camera in ((8, "slog3sg3"), (9, "log3g10")):
                for args in ({"place": "cst_in_and_out", "camera": camera, "output_gamma": "gamma 2.4"},
                             {"place": "cst_in", "settings": {"tone_mapping": "none"}},
                             {"place": "cst_out", "settings": {"tone_mapping": "none", "forward_ootf": False}}):
                    cmd = command("grade_fx", dict({"action": "fx", "fx": "cst", "clips": [n]}, **args))
                    assert cmd["status"] == "succeeded", cmd
                params = dict((t.label, t.ofx()) for t in still_nodes(n, "chart%d" % n))["CST IN"]
                path = os.path.join(work, "chart%d.tif" % n)
                res = G.helper(host, work, "frame", {"clip": n, "path": native(path)})
                assert res["ok"], res
                got = X.patches(path, cols, rows)
                want = [G.to_rec709(C.camera_to_dwg(camera)(p), 2.4) for p in source]
                vs = G.compare(got, want, source)
                print("  %s chart: CST IN %s / %s, no tone mapping, against colour.py: %s" % (
                    camera, params.get("inputColorSpace"), params.get("inputGamma"), G.said(vs)), flush=True)
                assert (params.get("inputColorSpace"), params.get("inputGamma")) == cst.CAMERAS[camera], params
                assert vs["greys"][0] < 1.0 and vs["colors"][0] < 2.0, vs

        checks.check("the new Color Space Transform inputs (S-Log3 / S-Gamut3, RED Log3G10) against colour.py",
                     new_csts)


        def switch_off():
            res = caller.command("run", {"code": "import nolgia_resolve\nnolgia_resolve.disconnect()\nresult = 'bye'"})
            assert res["status"] == "succeeded", res
            code = proc.wait(timeout=60)
            assert code == 0, "serve exit code %s\n%s" % (code, serve_log()[-2000:])

        checks.check("switch off: serve exits", switch_off)
    except SystemExit:
        pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        server.stop()
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
        # Read after Resolve quit: it writes its log to disk late.
        checks.check("DaVinci Resolve compiled every DCTL this run put on a node (its log names none it could not)",
                     no_dctl_errors)
    return E.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
