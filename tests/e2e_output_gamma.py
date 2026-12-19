#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""End-to-end proof of CST OUT's output gamma (NOL-2865): the real plugin next to a real DaVinci Resolve Studio,
against the mock API, each command sent through the mock's caller API as the NOLGIA Agent's tools send it.

1. Builds the download zip, unzips it into a scratch folder and starts DaVinci Resolve without its window
   (`Resolve -nogui`). It refuses to use a Resolve that is already open.
2. Makes a throwaway project ("TEST NOLGIA gamma ...", not colour managed) with a timeline of five clips: four of a
   chart of S-Log3 code values and one of the same chart as Rec.709 code values (--chart, a 16-bit TIFF; its JSON
   next to it lists the patches).
3. Runs serve with the person's Grade clips click taken as given (no NOLGIA window in a -nogui run), then:
   a. grade apply on clip 1 with no output_gamma: the default on this computer, read back from an exported still;
   b. grade apply on clip 2 with output_gamma "rec709-a": REC709_APPLE_GAMMA read back from an exported still, and
      the picture against clip 1's re-encoded with gamma 1.961 (and the gamma that fits the greys best);
   c. grade_fx cst_in_and_out on clip 3 with output_gamma "rec709-a", then no tone mapping and no OOTF on both:
      the picture against colour.py (S-Log3 / S-Gamut3.Cine to Rec.709, encoded with gamma 1.961);
   d. NOLGIA's display DCTL as CST OUT: clip 4 graded with transform dctl and output_gamma "rec709-a" (the Rec.709-A
      DCTL); clip 2 graded again with transform dctl at Gamma 2.4, then a new node after CST OUT with DaVinci
      Resolve's own Color Space Transform from Rec.709 / Gamma 2.4 to Rec.709 / Rec.709-A. The two pictures
      against each other (the DCTL path and Resolve's own Rec.709-A agree), and clip 4 against colour.py;
   e. grade apply on clip 5 (Rec.709) with output_gamma "rec709-a": the clip comes back as its own light, encoded
      with gamma 1.961;
   f. inspect: CST OUT's output gamma as the plugin reads it from a still.
4. Deletes the project, the files it added to Resolve's LUT folder and the scratch folder, and quits the Resolve it
   started.

Usage (WSL or Windows, with the Windows Resolve):
    python3 tests/e2e_output_gamma.py --chart C:/path/chart16.tif
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as E  # noqa: E402
import e2e_grade_fx as X  # noqa: E402
from nolgia_resolve.grading import colour as C, drx  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402

PREFIX = "TEST NOLGIA gamma "
A = C.REC709A_GAMMA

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

def to_clip(tl, item):
    resolve.OpenPage("color")
    fps = float(tl.GetSetting("timelineFrameRate"))
    tl.SetCurrentTimecode(tc(fps, (item.GetStart() + item.GetEnd()) // 2))
    time.sleep(0.5)

if action == "media":
    project = pm.GetCurrentProject()
    out["science"] = project.GetSetting("colorScienceMode")
    pool = project.GetMediaPool()
    items = pool.ImportMedia(arg["files"])
    tl = pool.CreateTimelineFromClips("chart", items)
    resolve.OpenPage("color")
    time.sleep(1.0)
    out["clips"] = [i.GetName() for i in tl.GetItemListInTrack("video", 1)]
    out["ok"] = len(out["clips"]) == len(arg["files"])
elif action == "frame":
    project, tl, item = clip(arg["clip"])
    to_clip(tl, item)
    if os.path.exists(arg["path"]):
        os.remove(arg["path"])
    out["ok"] = bool(project.ExportCurrentFrameAsStill(arg["path"])) and os.path.exists(arg["path"])
elif action == "nodes":
    project, tl, item = clip(arg["clip"])
    graph = item.GetNodeGraph()
    out["version"] = (item.GetCurrentVersion() or {}).get("versionName")
    out["nodes"] = [{"label": graph.GetNodeLabel(i), "lut": graph.GetLUT(i), "tools": graph.GetToolsInNode(i)}
                    for i in range(1, graph.GetNumNodes() + 1)]
    out["ok"] = True
elif action == "still":
    # The clip's grade as Resolve exports it: a gallery still saved as .drx, then deleted from the gallery.
    project, tl, item = clip(arg["clip"])
    to_clip(tl, item)
    album = project.GetGallery().GetCurrentStillAlbum()
    still = tl.GrabStill()
    os.makedirs(arg["folder"], exist_ok=True)
    try:
        ok = album.ExportStills([still], arg["folder"], "grade", "drx")
    finally:
        album.DeleteStills([still])
    files = sorted(f for f in os.listdir(arg["folder"]) if f.lower().endswith(".drx"))
    out["files"] = files
    out["ok"] = bool(ok) and bool(files)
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


def helper(host, work, action, arg=None, timeout=180):
    path = os.path.join(work, "gamma_helper.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(HELPER)
    out = host.py([host.native(path), action, json.dumps(arg or {})], timeout=timeout)
    line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
    if line is None:
        return {"ok": False, "error": out.stdout[-2000:]}
    return json.loads(line[len("HELPER "):])


def resolve_pids(host):
    """The Windows ids of every Resolve.exe running (WSL only; elsewhere none are read)."""
    if not host.wsl:
        return []
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          "Get-Process Resolve -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }"],
                         capture_output=True, text=True, cwd="/mnt/c", timeout=60)
    return [int(x) for x in out.stdout.split() if x.strip().isdigit()]


def to_rec709(rgb, gamma):
    """DaVinci Wide Gamut / Intermediate to Rec.709, no tone mapping, no OOTF, clipped, encoded with gamma."""
    lin = C.mat_vec(C.gamut_matrix("dwg", "rec709"), [C.di_decode(v) for v in rgb])
    return [min(1.0, max(0.0, v)) ** (1.0 / gamma) for v in lin]


def regamma(patches, from_gamma, to_gamma):
    return [[C.regamma(c, from_gamma, to_gamma) for c in p] for p in patches]


def is_grey(p):
    return max(p) - min(p) < 1e-6


def compare(got, want, source, lo=0.02, hi=0.98):
    """{"greys": (max, mean, n), "colors": (max, mean, n)} in 8-bit levels, over the patches whose expected value is
    inside lo..hi; a patch is grey when the chart's own patch is."""
    out = {}
    for name, pick in (("greys", True), ("colors", False)):
        g = [a for a, s in zip(got, source) if is_grey(s) == pick]
        w = [b for b, s in zip(want, source) if is_grey(s) == pick]
        out[name] = X.levels(g, w, lo, hi)
    return out


def said(result):
    return ", ".join("%s max %.2f mean %.2f levels (%d patches)" % (k, v[0], v[1], v[2]) for k, v in result.items()
                     if v[2])


def fitted_gamma(encoded_a, encoded_24):
    """The gamma each grey patch of a Rec.709-A picture was encoded with, given the Gamma 2.4 picture of the same
    light: code_a = code_24 ** (2.4 / g). Over greys inside 0.05..0.95."""
    out = []
    for a, b in zip(encoded_a, encoded_24):
        if is_grey(b) or max(b) - min(b) < 0.002:
            v24, va = b[1], a[1]
            if 0.05 < v24 < 0.95 and 0.0 < va < 1.0:
                out.append(2.4 * math.log(v24) / math.log(va))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chart", required=True, help="the 16 x 9 chart TIFF; its JSON (cols, rows, patches) "
                        "has the same name with .json")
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
    work = os.path.join(E.scratch_root(host), "nolgia-gamma-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")  # lut_dir is Resolve's LUT folder itself
    clip_files = ["chart_%s_SLOG3.tif" % s for s in "ABCD"] + ["chart_E_REC709.tif"]

    def listing(folder):
        found = set()
        for top, _, files in os.walk(folder):
            found.update(os.path.join(top, f) for f in files)
        return found

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None
    found = {}

    def build_and_unzip():
        path = E.build.build(os.path.join(work, "dist"))
        with zipfile.ZipFile(path) as archive:
            archive.extractall(os.path.join(work, "plugin"))
        for f in clip_files:
            shutil.copyfile(chart_path, os.path.join(work, f))

    def resolve_ready():
        probe = E.helper(host, work, "probe")
        assert not probe["ok"] and not host.resolve_running(), \
            "DaVinci Resolve is already open: this proof starts its own and touches no other"
        state["resolve_proc"] = host.start_resolve(os.path.join(work, "resolve.log"))
        # The Resolve this run started (none ran before): ended by its id if it does not quit.
        end = time.time() + 60
        while not state.get("pids") and time.time() < end:
            time.sleep(2)
            state["pids"] = resolve_pids(host)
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
        res = helper(host, work, "media", {"files": [host.native(os.path.join(work, f)) for f in clip_files]})
        assert res["ok"], res
        assert res["science"] == "davinciYRGB", res
        print("  clips %s, color science %s" % (res["clips"], res["science"]), flush=True)

    def teardown():
        res = helper(host, work, "teardown", {"name": name, "prefix": PREFIX})
        assert res["ok"], res
        if os.path.isdir(grade_dir):
            added = listing(grade_dir) - (grade_before or set())
            for path in added:
                os.remove(path)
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
            # It did not quit (its scripting never answered): end the Resolve this run started, and only that one.
            for pid in state["pids"]:
                subprocess.run(["cmd.exe", "/c", "taskkill /PID %d /T /F" % pid], capture_output=True, cwd="/mnt/c",
                               timeout=60)
            time.sleep(5)
            assert not host.resolve_running(), "Resolve.exe is still running"
            raise AssertionError("Resolve did not quit; ended the Resolve this run started (%s) by its id"
                                 % ", ".join(str(p) for p in state["pids"]))
        assert not host.resolve_running(), "Resolve.exe is still running"

    if not (checks.check("build and unzip the download", build_and_unzip)
            and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready)):
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)
    if not checks.check("throwaway project with five chart clips, not colour managed", setup):
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)

    server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
    caller = E.Caller(server.root_url, E.TOKEN)
    native = host.native
    env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
           "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config")),
           "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": "gamma-e2e-" + stamp}
    serve_py = os.path.join(work, "serve_gamma.py")
    with open(serve_py, "w", encoding="utf-8") as handle:
        handle.write(X.SERVE)
    log_path = os.path.join(work, "serve.log")
    proc = host.py_popen([native(serve_py), native(os.path.join(work, "plugin", "Utility"))], env, log_path)

    def serve_log():
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def frame(n, label):
        path = os.path.join(work, "%s.tif" % label)
        res = helper(host, work, "frame", {"clip": n, "path": native(path)})
        assert res["ok"], res
        return X.patches(path, cols, rows)

    def nodes(n):
        res = helper(host, work, "nodes", {"clip": n})
        assert res["ok"], res
        return res

    def still_nodes(n, label):
        """The clip's grade as DaVinci Resolve exports it (a gallery still as .drx), decoded here: drx.Carried."""
        folder = os.path.join(work, "still-%s" % label)
        res = helper(host, work, "still", {"clip": n, "folder": native(folder)})
        assert res["ok"], res
        with open(os.path.join(folder, res["files"][0]), encoding="utf-8", errors="replace") as handle:
            return drx.read_tree(drx.read_still(handle.read()))

    def cst_out_params(n, label):
        tree = still_nodes(n, label)
        assert tree[-1].label == "CST OUT" or label.endswith("after"), [t.label for t in tree]
        return dict((t.label, t.ofx()) for t in tree)

    def grade(kind, args, timeout=900):
        cmd = caller.command(kind, args, timeout=timeout)
        assert cmd["status"] == "succeeded", "%s: status %s, error: %s" % (kind, cmd["status"], cmd.get("error"))
        return cmd["result"]

    plain = {"action": "apply", "camera": "slog3", "correct": False, "skin": False}
    log_chart = [C.camera_to_dwg("slog3")(p) for p in source]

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

        def default_here():
            res = grade("grade", dict(plain, clips=[1]))
            assert res["output_gamma"]["used"] == "Gamma 2.4", res["output_gamma"]
            assert res["output_gamma"]["chosen_by"] == "the default on Windows, where DaVinci Resolve runs", \
                res["output_gamma"]
            params = cst_out_params(1, "default")["CST OUT"]
            assert params["outputGamma"] == "TWOPOINTFOUR_GAMMA", params
            found["g24"] = frame(1, "clip1_default")
            print("  answer: output_gamma %s; cst_out %s" % (json.dumps(res["output_gamma"]), res["cst_out"]["node"]),
                  flush=True)
            print("  read back from the exported still: CST OUT outputGamma %s" % params["outputGamma"], flush=True)

        checks.check("grade apply, no output_gamma: the default on this computer (Windows), Gamma 2.4",
                     default_here)

        def asked_rec709a():
            res = grade("grade", dict(plain, clips=[2], output_gamma="rec709-a"))
            assert res["output_gamma"]["used"] == "Rec.709-A" and res["output_gamma"]["chosen_by"] == "asked", \
                res["output_gamma"]
            params = cst_out_params(2, "rec709a")
            out = params["CST OUT"]
            assert out["outputGamma"] == "REC709_APPLE_GAMMA", out
            assert out["plugin"] == "com.blackmagicdesign.resolvefx.colorspacetransformv2", out
            assert params["CST IN"]["inputGamma"] == "SONY_SLOG3_GAMMA", params["CST IN"]
            got = frame(2, "clip2_rec709a")
            found["a"] = got
            print("  answer: output_gamma %s; cst_out %s" % (json.dumps(res["output_gamma"]), res["cst_out"]["node"]),
                  flush=True)
            print("  read back from the exported still: CST OUT outputGamma %s, tmType %s, gmType %s, doFwdOOTF %s"
                  % (out["outputGamma"], out.get("tmType"), out.get("gmType"), out.get("doFwdOOTF")), flush=True)
            if "g24" in found:
                vs = compare(got, regamma(found["g24"], 2.4, A), source)
                print("  the picture against clip 1's Gamma 2.4 picture re-encoded with gamma %s: %s" % (A, said(vs)),
                      flush=True)
                fits = sorted(fitted_gamma(got, found["g24"]))
                if fits:
                    print("  the gamma each grey (0.05..0.95) was encoded with: median %.4f, from %.4f to %.4f (%d "
                          "greys)" % (fits[len(fits) // 2], fits[0], fits[-1], len(fits)), flush=True)
                for other in (2.0, 2.2):
                    vs2 = compare(got, regamma(found["g24"], 2.4, other), source)
                    print("  (re-encoded with gamma %.1f instead: %s)" % (other, said(vs2)), flush=True)
                assert vs["greys"][0] < 0.5 and vs["colors"][0] < 1.0, vs

        checks.check("grade apply, output_gamma rec709-a: REC709_APPLE_GAMMA in the exported still, gamma 1.961",
                     asked_rec709a)

        def math_chain():
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_in_and_out", "clips": [3],
                                     "camera": "slog3", "output_gamma": "rec709-a"})
            clip = res["changed"][0]
            assert clip["output_gamma"] == {"used": "Rec.709-A", "chosen_by": "asked"}, clip
            grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_in", "clips": [3],
                               "settings": {"tone_mapping": "none"}})
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_out", "clips": [3],
                                     "settings": {"tone_mapping": "none", "forward_ootf": False}})
            clip = res["changed"][0]
            assert clip["output_gamma"]["chosen_by"] == "kept: the output gamma CST OUT had", clip["output_gamma"]
            print("  %s" % clip["changed"][0]["now"], flush=True)
            got = frame(3, "clip3_math")
            want = [to_rec709(p, A) for p in log_chart]
            vs = compare(got, want, source)
            print("  S-Log3 chart to Rec.709-A against colour.py (gamma %s): %s" % (A, said(vs)), flush=True)
            vs24 = compare(got, [to_rec709(p, 2.4) for p in log_chart], source)
            print("  (against gamma 2.4 instead: %s)" % said(vs24), flush=True)
            assert vs["greys"][0] < 1.0 and vs["colors"][0] < 2.0, vs

        checks.check("grade_fx, output_gamma rec709-a, no tone mapping: the picture is colour.py's at gamma 1.961",
                     math_chain)

        def dctl_path():
            res = grade("grade", dict(plain, clips=[4], transform="dctl", output_gamma="rec709-a"))
            assert res["cst_out"]["node"] == "DCTL: NOLGIA display rendering to Rec.709, Rec.709-A", res["cst_out"]
            back = nodes(4)
            assert back["nodes"][-1]["lut"].endswith("\\CST OUT\\DWG to Rec.709-A (NOLGIA display).dctl"), back
            dctl_a = frame(4, "clip4_dctl_rec709a")
            # Clip 2 again: the Gamma 2.4 DCTL, then DaVinci Resolve's own Color Space Transform to Rec.709-A.
            grade("grade", dict(plain, clips=[2], transform="dctl", output_gamma="gamma 2.4"))
            assert nodes(2)["nodes"][-1]["lut"].endswith("\\CST OUT\\DWG to Rec.709 (NOLGIA display).dctl")
            dctl_24 = frame(2, "clip2_dctl_g24")
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "after", "after": "CST OUT",
                                     "label": "TO 709-A", "clips": [2],
                                     "settings": {"input_color_space": "rec709", "input_gamma": "gamma_2_4",
                                                  "output_color_space": "rec709", "output_gamma": "rec709_a",
                                                  "tone_mapping": "none", "gamut_mapping": "none"}})
            assert res["changed"][0]["double_conversion"] is False, res["changed"][0]["conversions"]
            params = cst_out_params(2, "after")["TO 709-A"]
            assert params["outputGamma"] == "REC709_APPLE_GAMMA", params
            resolve_a = frame(2, "clip2_dctl_g24_then_resolve_rec709a")
            print("  clip 4 CST OUT %s" % back["nodes"][-1]["lut"], flush=True)
            vs = compare(dctl_a, resolve_a, source)
            print("  Rec.709-A DCTL against the Gamma 2.4 DCTL then Resolve's own CST to Rec.709-A: %s" % said(vs),
                  flush=True)
            vs_math = compare(dctl_a, [C.dwg_to_display(p, A) for p in log_chart], source)
            print("  Rec.709-A DCTL against colour.py (dwg_to_display at gamma %s): %s" % (A, said(vs_math)),
                  flush=True)
            vs_24 = compare(dctl_24, [C.dwg_to_display(p) for p in log_chart], source)
            print("  (the Gamma 2.4 DCTL against colour.py at 2.4: %s)" % said(vs_24), flush=True)
            if "a" in found:
                vs_native = compare(dctl_a, found["a"], source)
                print("  (Rec.709-A DCTL against Resolve's CST OUT at Rec.709-A, DaVinci tone mapping: %s; the two "
                      "display renderings differ as they do at Gamma 2.4)" % said(vs_native), flush=True)
            assert vs["greys"][0] < 0.5, vs

        checks.check("NOLGIA's display DCTL at Rec.709-A matches Resolve's own Rec.709-A within 0.5 levels on greys",
                     dctl_path)

        def rec709_clip():
            res = grade("grade", {"action": "apply", "camera": "rec709", "correct": False, "skin": False,
                                  "clips": [5], "output_gamma": "rec709-a"})
            assert res["output_gamma"]["used"] == "Rec.709-A", res["output_gamma"]
            got = frame(5, "clip5_rec709_rec709a")
            vs = compare(got, regamma(source, 2.4, A), source)
            print("  Rec.709 clip, CST IN Rec.709 Gamma 2.4, CST OUT Rec.709-A, against the clip re-encoded with "
                  "gamma %s: %s" % (A, said(vs)), flush=True)
            vs_same = compare(got, source, source)
            print("  (against the clip unchanged: %s)" % said(vs_same), flush=True)

        checks.check("a Rec.709 clip through CST IN and a Rec.709-A CST OUT", rec709_clip)

        def inspect():
            res = grade("grade", {"action": "inspect", "clips": [3]}, timeout=300)
            settings = res["clips"][0]["nodes"][-1]["fx_settings"]
            assert settings["output_gamma"] == "rec709_a", settings
            print("  clip 3 CST OUT as inspect reads it: %s" % json.dumps(settings), flush=True)

        checks.check("inspect reads CST OUT's output gamma as rec709_a", inspect)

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
    return E.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
