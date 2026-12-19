#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Resolve proof of NOL-2901: a clip of another shape than the timeline's is measured without its black bars. The
plugin as it was (--before, a checkout of the code before the change) and as it is now, one after the other, next to
one real DaVinci Resolve Studio, against the mock API, each command sent through the mock's caller API as the NOLGIA
Agent's tools send it.

1. Makes five test clips with ffmpeg from made pictures (tests/camera_footage.py), with no camera metadata:
     1 TEST_V1.MP4         S-Log3 picture, 9:16 (432 x 768), nothing names its log
     2 TEST_V2_SLOG3.MP4   the same picture; its name says S-Log3, so the picture must agree
     3 TEST_W3_SLOG3.MP4   the same scene in 16:9 (768 x 432): a full frame
     4 TEST_W4.MP4         a Rec.709 picture in 16:9 with black bars baked into the file (a 2.4:1 picture); the
                           codec leaves them near black, not one even value, so they are read as before
     5 TEST_V5.MP4         a Rec.709 picture, 9:16
2. Builds both plugins, starts DaVinci Resolve without its window (`Resolve -nogui`; it refuses to use a Resolve that
   is already open) once Windows has 10000 MB free, makes a throwaway project ("TEST NOLGIA bars ...", not colour
   managed) with a 1920 x 1080 timeline of the clips, each scaled to fit.
3. Exports each clip's frame as DaVinci Resolve shows it and reads it here: the bars found, and the log test read the
   old way (the whole frame) and the new way.
4. Runs serve with each plugin in turn:
   a. grade inspect, before then after: each clip's camera, how it was found, and the measured verdict;
   b. grade apply with correct on clips 1 and 3 (said to be S-Log3), before, after, and before again: the correction
      and the finished picture's check. Clip 3, a full frame, must measure the same every time.
5. Deletes the project and the files it added to Resolve's LUT folder, and quits the Resolve it started.

Usage (WSL, with the Windows Resolve):
    python3 tests/clip_bars_resolve.py --before /path/to/checkout-of-main
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import camera_footage as F  # noqa: E402
import e2e_camera as EC  # noqa: E402
import e2e_grade_fx as X  # noqa: E402
import e2e_output_gamma as G  # noqa: E402
import e2e_resolve as E  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402
from nolgia_resolve.grading import camera as K, measure as M  # noqa: E402

PREFIX = "TEST NOLGIA bars "
FREE_MB = 10000
V, WIDE = (432, 768), (768, 432)

# (file, (scene, recorded as, stops, form), (width, height), bars baked in at the top and bottom)
CLIPS = (
    ("TEST_V1.MP4", ("day", "slog3", -2, "video"), V, 0),
    ("TEST_V2_SLOG3.MP4", ("day", "slog3", -2, "video"), V, 0),
    ("TEST_W3_SLOG3.MP4", ("day", "slog3", -2, "video"), WIDE, 0),
    ("TEST_W4.MP4", ("interior", "bt709", 0, "code"), WIDE, 56),
    ("TEST_V5.MP4", ("interior", "bt709", 0, "code"), V, 0),
)

MEDIA = r'''
import json, sys, time
import DaVinciResolveScript as dvr
arg = json.loads(sys.argv[1])
out = {"ok": False}
resolve = dvr.scriptapp("Resolve")
project = resolve.GetProjectManager().GetCurrentProject()
out["science"] = project.GetSetting("colorScienceMode")
out["set"] = {}
for key, value in (("timelineResolutionWidth", "1920"), ("timelineResolutionHeight", "1080"),
                   ("timelineInputResMismatchBehavior", "scaleToFit")):
    out["set"][key] = [project.GetSetting(key), project.SetSetting(key, value), project.GetSetting(key)]
pool = project.GetMediaPool()
items = pool.ImportMedia(arg["files"])
tl = pool.CreateTimelineFromClips("bars", items)
resolve.OpenPage("color")
time.sleep(1.0)
out["timeline"] = [tl.GetSetting("timelineResolutionWidth"), tl.GetSetting("timelineResolutionHeight"),
                   tl.GetSetting("timelineInputResMismatchBehavior")]
out["clips"] = [i.GetName() for i in tl.GetItemListInTrack("video", 1)]
out["ok"] = len(out["clips"]) == len(arg["files"])
print("HELPER " + json.dumps(out, default=str), flush=True)
'''


def make_clips(work):
    """Each picture as a 16-bit PPM, encoded by ffmpeg (H.264 in MP4, two seconds, BT.709 matrix, video range)."""
    out = []
    for name, (kind, how, stops, form), (w, h), bars in CLIPS:
        pixels = F.record(F.scene(kind, w, h - 2 * bars), how, stops, form)
        pixels = [(0.0, 0.0, 0.0)] * (w * bars) + pixels + [(0.0, 0.0, 0.0)] * (w * bars)
        ppm = os.path.join(work, name + ".ppm")
        EC.write_ppm(ppm, pixels, w, h)
        path = os.path.join(work, name)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "24", "-t", "2", "-i", ppm,
                        "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "libx264", "-profile:v", "high",
                        "-crf", "8", "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
                        "-color_primaries", "bt709", "-color_trc", "bt709", "-an", "-map_metadata", "-1",
                        "-fflags", "+bitexact", path], check=True)
        os.remove(ppm)
        out.append(path)
    return out


def free_mb():
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          "(Get-Counter '\\Memory\\Available MBytes').CounterSamples[0].CookedValue"],
                         capture_output=True, text=True, cwd="/mnt/c/Windows/System32", timeout=120)
    return float(out.stdout.strip().splitlines()[-1])


def baked_bars(data, layout, samples=256):
    """(rows, values): how many rows at the top of a 16-bit still are dark (every sample at most measure.BAR_DARK),
    and the different values read in them."""
    w, h, start = layout["width"], layout["height"], layout["start"]
    top = M.BAR_DARK * 65535
    values, rows = set(), 0
    for y in range(h):
        row = set()
        for i in range(samples):
            p = start + (y * w + int((i + 0.5) * w / samples)) * 6
            row.add(tuple(int.from_bytes(data[p + 2 * k:p + 2 * k + 2], "little") for k in range(3)))
        if max(max(v) for v in row) > top:
            break
        values |= row
        rows += 1
    return rows, values


def verdict_line(stats):
    verdict, why = K.log_verdict(stats)
    return "%s (darkest %.3f, top %.3f, color %.3f)" % (verdict, stats["floor"], stats["top"], stats["chroma"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before", required=True, help="a checkout of the code before the change (its build.py)")
    parser.add_argument("--resolve-python", default=E.DEFAULTS["win"][0])
    parser.add_argument("--resolve", default=E.DEFAULTS["win"][1])
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    if E.WSL and opts.resolve_python[1:3] == ":\\":
        opts.resolve_python = subprocess.check_output(["wslpath", "-u", opts.resolve_python], text=True).strip()
        opts.resolve = subprocess.check_output(["wslpath", "-u", opts.resolve], text=True).strip()
    host = E.Host(opts.resolve_python, opts.resolve)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(E.scratch_root(host), "nolgia-bars-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")
    files = []
    found = {}

    def listing(folder):
        out = set()
        for top, _, names in os.walk(folder):
            out.update(os.path.join(top, f) for f in names)
        return out

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None

    def build_and_make():
        for which, src in (("after", os.path.dirname(HERE)), ("before", os.path.abspath(opts.before))):
            out = subprocess.run([sys.executable, os.path.join(src, "build.py"), "--out-dir",
                                  os.path.join(work, "dist-" + which)], check=True, capture_output=True, text=True)
            with zipfile.ZipFile(out.stdout.strip().splitlines()[-1]) as archive:
                archive.extractall(os.path.join(work, "plugin-" + which))
            head = subprocess.run(["git", "-C", src, "log", "-1", "--format=%h %s"], capture_output=True, text=True)
            print("  %s: %s" % (which, head.stdout.strip()[:100]), flush=True)
        files.extend(make_clips(work))
        print("  %s" % ", ".join(os.path.basename(f) for f in files), flush=True)

    def resolve_ready():
        probe = E.helper(host, work, "probe")
        assert not probe["ok"] and not host.resolve_running(), \
            "DaVinci Resolve is already open: this proof starts its own and touches no other"
        free = free_mb()
        print("  Windows has %.0f MB free" % free, flush=True)
        if free < FREE_MB:
            raise SystemExit("only %.0f MB free on Windows (under %d): DaVinci Resolve was not started"
                             % (free, FREE_MB))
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
        path = os.path.join(work, "media_helper.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(MEDIA)
        out = host.py([host.native(path), json.dumps({"files": [host.native(f) for f in files]})], timeout=180)
        line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
        assert line, out.stdout[-2000:]
        res = json.loads(line[7:])
        print("  settings (was, set, now): %s; timeline %s" % (json.dumps(res["set"]), res["timeline"]), flush=True)
        assert res["ok"] and res["science"] == "davinciYRGB", res
        assert res["timeline"][:2] == ["1920", "1080"], res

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
            pass
        end = time.time() + 60
        while host.resolve_running() and time.time() < end:
            time.sleep(2)
        if host.resolve_running() and state.get("pids"):
            for pid in state["pids"]:  # only the Resolve this run started
                subprocess.run(["cmd.exe", "/c", "taskkill /PID %d /T /F" % pid], capture_output=True, cwd="/mnt/c",
                               timeout=60)
            time.sleep(5)
            raise AssertionError("Resolve did not quit; ended the Resolve this run started (%s) by its id"
                                 % ", ".join(str(p) for p in state["pids"]))
        assert not host.resolve_running(), "Resolve.exe is still running"
        print("  Resolve.exe is gone", flush=True)

    try:
        ok = (checks.check("build both plugins and make the five test clips", build_and_make)
              and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready))
    except SystemExit as stop:
        print("STOP %s" % stop, flush=True)
        return E.finish(checks, work, opts, started) or 2
    if not ok or not checks.check("throwaway project, a 1920 x 1080 timeline of the five clips, scaled to fit", setup):
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)

    server = None
    try:
        def stills():
            for n, (clip, _, size, _) in enumerate(CLIPS, start=1):
                path = os.path.join(work, "clip%d_raw.tif" % n)
                res = G.helper(host, work, "frame", {"clip": n, "path": host.native(path)})
                assert res["ok"], res
                with open(path, "rb") as handle:
                    data = handle.read()
                layout = M.tiff_layout(data)
                box = M.clip_box(data, layout)
                found[n] = box
                print("  clip %d %s (%d x %d): still %d x %d, bars left out: %s" % (
                    n, clip, size[0], size[1], layout["width"], layout["height"],
                    "none, the whole frame read" if box is None else "read %s" % (box,)), flush=True)
                print("    log test, whole frame (before): %s" % verdict_line(K.picture_stats(M.read_tiff_grid(path))),
                      flush=True)
                print("    log test, without bars (now):   %s" % verdict_line(K.picture_stats(M.read_clip_grid(path))),
                      flush=True)
                if n == 4:
                    rows, values = baked_bars(data, layout)
                    print("    its baked bars: the top %d rows are dark, with %d different values up to %d of 65535"
                          % (rows, len(values), max(max(v) for v in values)), flush=True)
            assert found[1] and found[2] and found[5], found
            assert found[3] is None and found[4] is None, found

        checks.check("each clip's frame as DaVinci Resolve exports it: the bars found where there are bars", stills)

        server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
        serve_py = os.path.join(work, "serve_bars.py")
        with open(serve_py, "w", encoding="utf-8") as handle:
            handle.write(X.SERVE)
        runs = {}

        def with_plugin(which, step, fn):
            """Starts serve with one plugin, runs fn(caller), switches it off."""
            instance = "bars-e2e-%s-%s-%s" % (which, step, stamp)
            env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
                   "NOLGIA_CONFIG_DIR": host.native(os.path.join(work, "config-" + which)),
                   "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": instance}
            log_path = os.path.join(work, "serve-%s-%s.log" % (which, step))
            proc = host.py_popen([host.native(serve_py), host.native(os.path.join(work, "plugin-" + which, "Utility"))],
                                 env, log_path)
            caller = E.Caller(server.root_url, E.TOKEN)
            try:
                end = time.time() + 60
                while time.time() < end:
                    status, data = caller.http("GET", "/v1/bridge/sessions")
                    ours = [s for s in (data["sessions"] if status == 200 else []) if s["instance_id"] == instance]
                    if ours:
                        caller.session_id = ours[0]["id"]
                        break
                    assert proc.poll() is None, "serve exited early"
                    time.sleep(0.5)
                assert caller.session_id, "no session within 60 s"
                fn(caller)
                res = caller.command("run", {"code": "import nolgia_resolve\nnolgia_resolve.disconnect()\nresult = 'bye'"})
                assert res["status"] == "succeeded", res
                assert proc.wait(timeout=60) == 0, "serve did not exit 0"
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

        def inspect(which):
            def fn(caller):
                cmd = caller.command("grade", {"action": "inspect", "clips": [1, 2, 3, 4, 5]}, timeout=600)
                assert cmd["status"] == "succeeded", cmd
                runs[("inspect", which)] = out = {}
                for clip in cmd["result"]["clips"]:
                    out[clip["clip"]] = (clip["camera"], clip["camera_sure"], clip["camera_found_by"])
                    print("  %s, clip %d %s: camera %s, sure %s, found by: %s" % (
                        which, clip["clip"], clip["name"], clip["camera"], clip["camera_sure"],
                        clip["camera_found_by"]), flush=True)
            with_plugin(which, "inspect", fn)

        def inspects():
            inspect("before")
            inspect("after")
            was, now = runs[("inspect", "before")], runs[("inspect", "after")]
            assert "measures as not log" in was[1][2] and was[1][:2] == ("rec709", True), was[1]
            assert "measures as log" in now[1][2] and now[1][1] is False, now[1]
            assert "measures as not log" in was[2][2] and was[2][1] is False, was[2]
            assert now[2][:2] == ("slog3", True) and "measures as log" in now[2][2], now[2]
            assert was[3] == now[3] and was[4] == now[4], (was[3], now[3], was[4], now[4])
            for n in (4, 5):
                assert now[n][0] in ("rec709", None) and "measures as log" not in now[n][2], now[n]

        checks.check("inspect: the 9:16 S-Log3 clips measured not log before, log now; the rest as they were",
                     inspects)

        apply_args = {"action": "apply", "clips": [1, 3], "cameras": {"1": "slog3", "3": "slog3"}, "look": "none"}

        def apply(which, step):
            def fn(caller):
                cmd = caller.command("grade", apply_args, timeout=900)
                assert cmd["status"] == "succeeded", cmd
                runs[("apply", step)] = out = {}
                for clip in cmd["result"]["clips"]:
                    fp = clip.get("finished_picture") or {}
                    out[clip["clip"]] = {"balance_stops": clip.get("balance_stops"),
                                         "exposure_stops": clip.get("exposure_stops"), "measured": clip.get("measured"),
                                         "residual": (clip.get("residual_after_first_pass") or {}).get("measured"),
                                         "finished": {"outside": fp.get("outside"), "rows": fp.get("rows"),
                                                      "waveform": fp.get("waveform")}}
                    print("  %s, clip %d %s: %s" % (step, clip["clip"], clip["name"], json.dumps(out[clip["clip"]],
                                                                                              sort_keys=True)), flush=True)
            with_plugin(which, step, fn)

        def applies():
            apply("before", "before")
            apply("after", "after")
            apply("before", "before-again")
            b, a, b2 = runs[("apply", "before")], runs[("apply", "after")], runs[("apply", "before-again")]
            print("  clip 3 (full frame) the same before, after and before again: %s" % (b[3] == a[3] == b2[3]),
                  flush=True)
            print("  clip 1 (9:16) the same before and before again: %s; changed after: %s" % (
                b[1] == b2[1], b[1] != a[1]), flush=True)
            assert b[3] == b2[3], "the full frame did not measure the same twice with the same plugin"
            assert a[3] == b[3], "the full frame's correction moved"
            assert a[1] != b[1], "the 9:16 clip's correction did not change"

        checks.check("apply: a full frame's correction is the same before and after; the 9:16 clip's is read without "
                     "its bars", applies)

    finally:
        if server is not None:
            server.stop()
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
    return E.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
