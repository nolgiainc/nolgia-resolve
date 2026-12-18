#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""End-to-end proof of the grade's action fx: the real plugin next to a real DaVinci Resolve Studio, against the mock
API, each command sent through the mock's caller API as the NOLGIA Agent's tools send it.

1. Builds the download zip, unzips it into a scratch folder and starts DaVinci Resolve without its window
   (`Resolve -nogui`). It refuses to use a Resolve that is already open.
2. Makes a throwaway project ("TEST NOLGIA fx ...", not colour managed) with a timeline of two clips of a chart of
   S-Log3 code values (the 16 x 9 patches of --chart, a 16-bit TIFF; its JSON next to it lists the patches).
3. Runs serve with the person's Grade clips click taken as given (nobody is at a NOLGIA window here; the approval
   itself is covered by the unit tests), then:
   a. grade apply with transform dctl on clip 1: NOLGIA's DCTL pair as CST IN and CST OUT;
   b. grade_fx cst_in_and_out on clip 1: reads the nodes back with Resolve's scripting in a separate process (no
      DCTL left on CST IN or CST OUT, Resolve's Color Space Transform on both) and renders the frame;
   c. grade_fx on clip 2, which has no NOLGIA grade: a new tree, then CST IN and CST OUT set to no tone mapping and
      no OOTF, rendered and compared patch by patch with the conversion worked out in colour.py (S-Log3 /
      S-Gamut3.Cine to DaVinci Wide Gamut / Intermediate, then to Rec.709 / Gamma 2.4);
   d. grade_fx after SAT on clip 2: a new node converting DaVinci Wide Gamut / Intermediate to Rec.709 / Gamma 2.4,
      rendered and compared with that conversion done twice, and the answer saying it converts twice;
   e. inspect: each node's Resolve FX and its settings, read from a gallery still exported as .drx;
   f. run: a NameError and a top level return answer with the hint.
4. Deletes the project, the files it added to Resolve's LUT folder and the scratch folder, and quits the Resolve it
   started.

Usage (WSL or Windows, with the Windows Resolve):
    python3 tests/e2e_grade_fx.py --chart C:/path/chart16.tif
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

import e2e_resolve as E  # noqa: E402
from nolgia_resolve.core.commands import CAPABILITIES  # noqa: E402
from nolgia_resolve.grading import colour as C, measure as M  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402

PREFIX = "TEST NOLGIA fx "

# Run inside ResolvePython against the running Resolve; prints one JSON line.
FX_HELPER = r'''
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
    tl = pool.CreateTimelineFromClips("chart", items)
    resolve.OpenPage("color")
    time.sleep(1.0)
    out["clips"] = [i.GetName() for i in tl.GetItemListInTrack("video", 1)]
    out["ok"] = len(out["clips"]) == len(arg["files"])
elif action == "frame":
    project, tl, item = clip(arg["clip"])
    resolve.OpenPage("color")
    fps = float(tl.GetSetting("timelineFrameRate"))
    tl.SetCurrentTimecode(tc(fps, (item.GetStart() + item.GetEnd()) // 2))
    time.sleep(0.5)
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

# serve with the person's Grade clips click taken as given: there is no NOLGIA window in a -nogui run.
SERVE = r'''
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "nolgia_resolve.zip"))
import nolgia_resolve
from nolgia_resolve import ops
ops.Ops.grade_approval = lambda self, command: None
sys.exit(0 if nolgia_resolve.serve() else 3)
'''


def fx_helper(host, work, action, arg=None, timeout=180):
    path = os.path.join(work, "fx_helper.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(FX_HELPER)
    out = host.py([host.native(path), action, json.dumps(arg or {})], timeout=timeout)
    line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
    if line is None:
        return {"ok": False, "error": out.stdout[-2000:]}
    return json.loads(line[len("HELPER "):])


def patches(path, cols, rows):
    """Each patch's mean (0..1) over a 16 x 16 pixel square at its middle."""
    with open(path, "rb") as handle:
        data = handle.read()
    L = M.tiff_layout(data)
    w, bits, spp, start, order = L["width"], L["bits"], L["spp"], L["start"], L["order"]
    step = bits // 8
    scale = float((1 << bits) - 1)
    fmt = order + ("H" if step == 2 else "B")
    pw, ph = w // cols, L["height"] // rows
    out = []
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        acc, n = [0.0, 0.0, 0.0], 0
        for y in range(r * ph + ph // 2 - 8, r * ph + ph // 2 + 8, 2):
            for x in range(c * pw + pw // 2 - 8, c * pw + pw // 2 + 8, 2):
                o = start + (y * w + x) * spp * step
                for k in range(3):
                    acc[k] += struct.unpack(fmt, data[o + k * step:o + (k + 1) * step])[0] / scale
                n += 1
        out.append([a / n for a in acc])
    return out


def to_rec709(rgb):
    """DaVinci Wide Gamut / Intermediate to Rec.709 / Gamma 2.4, no tone mapping, no OOTF, clipped."""
    lin = C.mat_vec(C.gamut_matrix("dwg", "rec709"), [C.di_decode(v) for v in rgb])
    return [min(1.0, max(0.0, v)) ** (1.0 / 2.4) for v in lin]


def levels(got, want, lo=0.02, hi=0.98):
    """Max and mean difference in 8-bit levels over the patches whose expected value is inside lo..hi."""
    ds = [max(abs(a - b) for a, b in zip(g, w)) * 255 for g, w in zip(got, want) if lo <= min(w) and max(w) <= hi]
    return (max(ds), sum(ds) / len(ds), len(ds)) if ds else (None, None, 0)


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
    work = os.path.join(E.scratch_root(host), "nolgia-fx-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")  # lut_dir is Resolve's LUT folder itself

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
        for suffix in ("A", "B"):
            shutil.copyfile(chart_path, os.path.join(work, "chart_%s_SLOG3.tif" % suffix))

    def resolve_ready():
        probe = E.helper(host, work, "probe")
        assert not probe["ok"] and not host.resolve_running(), \
            "DaVinci Resolve is already open: this proof starts its own and touches no other"
        state["resolve_proc"] = host.start_resolve(os.path.join(work, "resolve.log"))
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
        res = fx_helper(host, work, "media", {"files": [host.native(os.path.join(work, "chart_%s_SLOG3.tif" % s))
                                                        for s in ("A", "B")]})
        assert res["ok"], res
        assert res["science"] == "davinciYRGB", res
        print("  clips %s, color science %s" % (res["clips"], res["science"]), flush=True)

    def teardown():
        res = fx_helper(host, work, "teardown", {"name": name, "prefix": PREFIX})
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
        assert not host.resolve_running(), "Resolve.exe is still running"

    if not (checks.check("build and unzip the download", build_and_unzip)
            and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready)):
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)
    if not checks.check("throwaway project with two chart clips, not colour managed", setup):
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started", quit_resolve)
        return E.finish(checks, work, opts, started)

    server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
    caller = E.Caller(server.root_url, E.TOKEN)
    native = host.native
    env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
           "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config")),
           "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": "fx-e2e-" + stamp}
    serve_py = os.path.join(work, "serve_fx.py")
    with open(serve_py, "w", encoding="utf-8") as handle:
        handle.write(SERVE)
    log_path = os.path.join(work, "serve.log")
    proc = host.py_popen([native(serve_py), native(os.path.join(work, "plugin", "Utility"))], env, log_path)

    def serve_log():
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def frame(n, label):
        path = os.path.join(work, "%s.tif" % label)
        res = fx_helper(host, work, "frame", {"clip": n, "path": native(path)})
        assert res["ok"], res
        return patches(path, cols, rows)

    def nodes(n):
        res = fx_helper(host, work, "nodes", {"clip": n})
        assert res["ok"], res
        return res

    def grade(kind, args, timeout=900):
        cmd = caller.command(kind, args, timeout=timeout)
        assert cmd["status"] == "succeeded", "%s: status %s, error: %s" % (kind, cmd["status"], cmd.get("error"))
        return cmd["result"]

    try:
        def connects():
            end = time.time() + 60
            while time.time() < end:
                status, data = caller.http("GET", "/v1/bridge/sessions")
                ours = [s for s in (data["sessions"] if status == 200 else [])
                        if s["instance_id"] == env["NOLGIA_INSTANCE_ID"]]
                if ours:
                    assert "grade_fx" in ours[0]["capabilities"], ours[0]["capabilities"]
                    assert ours[0]["capabilities"] == list(CAPABILITIES)
                    return
                assert proc.poll() is None, "serve exited early:\n" + serve_log()[-3000:]
                time.sleep(0.5)
            raise AssertionError("no session within 60 s:\n" + serve_log()[-2000:])

        if not checks.check("serve connects; its capabilities list grade_fx", connects):
            raise SystemExit

        def dctl_grade():
            res = grade("grade", {"action": "apply", "clips": [1], "camera": "slog3", "transform": "dctl"})
            back = nodes(1)
            cst_in, cst_out = back["nodes"][0], back["nodes"][-1]
            assert cst_in["label"] == "CST IN" and "\\CST IN\\" in cst_in["lut"], cst_in
            assert cst_out["label"] == "CST OUT" and "\\CST OUT\\" in cst_out["lut"], cst_out
            found["dctl_version"] = back["version"]
            found["dctl"] = frame(1, "clip1_dctl")
            print("  %s: CST IN %s, CST OUT %s" % (back["version"], cst_in["lut"], cst_out["lut"]), flush=True)
            assert res["clips"][0]["clip"] == 1

        checks.check("grade apply, transform dctl: NOLGIA's DCTL pair on clip 1", dctl_grade)

        def swap():
            res = grade("grade_fx", {"action": "fx", "fx": "Color Space Transform", "place": "cst_in_and_out",
                                     "clips": [1]})
            assert not res["skipped"], res["skipped"]
            clip = res["changed"][0]
            assert clip["your_version"] == found["dctl_version"], clip
            assert [c["converts"] for c in clip["conversions"]] == ["in", "out"], clip["conversions"]
            assert clip["double_conversion"] is False
            back = nodes(1)
            assert back["version"] == clip["version"], (back["version"], clip["version"])
            first, last = back["nodes"][0], back["nodes"][-1]
            for got, label in ((first, "CST IN"), (last, "CST OUT")):
                assert got["label"] == label, got
                assert not got["lut"], "%s still has %s" % (label, got["lut"])
                assert got["tools"] == ["OFX: Color Space Transform"], got
            dctls = [d for d in back["nodes"] if "\\CST " in (d["lut"] or "")]
            assert not dctls, dctls
            print("  %s: %s" % (clip["version"], "; ".join("node %d %s was %s" % (c["node"], c["label"], c["was"])
                                                         for c in clip["changed"])), flush=True)
            print("  read back by scripting: CST IN lut %r tools %s, CST OUT lut %r tools %s; no node holds a "
                  "CST DCTL" % (first["lut"], first["tools"], last["lut"], last["tools"]), flush=True)
            swapped = frame(1, "clip1_swapped")
            mx, mean, n = levels(swapped, found["dctl"], lo=0.0, hi=1.0)
            print("  the frame, DCTL pair against Resolve's own CST pair: max %.2f mean %.2f levels (%d patches)"
                  % (mx, mean, n), flush=True)
            found["swap"] = res

        checks.check("grade_fx cst_in_and_out: the DCTL pair gone, Resolve's CST on both", swap)

        def math_chain():
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_in_and_out", "clips": [2]})
            assert "no NOLGIA grade" in res["changed"][0]["from"], res["changed"][0]["from"]
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_in", "clips": [2],
                                     "settings": {"tone_mapping": "none"}})
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "cst_out", "clips": [2],
                                     "settings": {"tone_mapping": "none", "forward_ootf": False}})
            print("  %s" % res["changed"][0]["changed"][0]["now"], flush=True)
            want = [to_rec709(C.camera_to_dwg("slog3")(p)) for p in source]
            got = frame(2, "clip2_math")
            mx, mean, n = levels(got, want)
            print("  S-Log3 chart to Rec.709 against colour.py: max %.2f mean %.2f levels (%d patches)"
                  % (mx, mean, n), flush=True)
            assert n >= 20 and mx < 2.0, (mx, mean, n)
            found["chain"] = want

        checks.check("grade_fx on a clip with no NOLGIA grade, then settings: the picture matches the math",
                     math_chain)

        def after_node():
            settings = {"input_color_space": "davinci_wide_gamut", "input_gamma": "davinci_intermediate",
                        "output_color_space": "rec709", "output_gamma": "gamma_2_4", "tone_mapping": "none"}
            res = grade("grade_fx", {"action": "fx", "fx": "cst", "place": "after", "after": "SAT",
                                     "label": "TO 709", "clips": [2], "settings": settings})
            clip = res["changed"][0]
            assert clip["double_conversion"] is True and "more than once" in res["say"], res
            back = nodes(2)
            labels = [d["label"] for d in back["nodes"]]
            at = labels.index("TO 709")
            assert labels[at - 1] == "SAT", labels
            assert back["nodes"][at]["tools"] == ["OFX: Color Space Transform"], back["nodes"][at]
            want = [to_rec709(to_rec709(C.camera_to_dwg("slog3")(p))) for p in source]
            got = frame(2, "clip2_after")
            mx, mean, n = levels(got, want)
            print("  node %d TO 709 after SAT; converted twice against colour.py: max %.2f mean %.2f levels "
                  "(%d patches); say: %s" % (at + 1, mx, mean, n, res["say"][:90]), flush=True)
            assert n >= 10 and mx < 2.0, (mx, mean, n)

        checks.check("grade_fx after SAT: a new node, the picture converted twice, and said", after_node)

        def inspect():
            res = grade("grade", {"action": "inspect", "clips": [1, 2]}, timeout=300)
            one, two = res["clips"]
            assert one["nodes"][0]["fx"] == "Color Space Transform", one["nodes"][0]
            assert one["nodes"][0]["fx_settings"]["input_gamma"] == "slog3", one["nodes"][0]
            assert one["nodes"][-1]["fx_settings"]["output_color_space"] == "rec709", one["nodes"][-1]
            assert "gallery still" in one["fx_settings"], one["fx_settings"]
            assert two["double_conversion"] is True, two["conversions"]
            to709 = [d for d in two["nodes"] if d["label"] == "TO 709"][0]
            assert to709["fx_settings"]["tone_mapping"] == "none", to709
            print("  clip 1 CST IN as read from the still: %s" % json.dumps(one["nodes"][0]["fx_settings"]),
                  flush=True)
            print("  clip 2 conversions: %s" % ", ".join("%s %s" % (c["label"], c["converts"])
                                                          for c in two["conversions"]), flush=True)

        checks.check("inspect: each node's Resolve FX and its settings, read from a still", inspect)

        def run_hints():
            cmd = caller.command("run", {"code": "nodes = graph.GetNumNodes()\nresult = nodes"})
            assert cmd["status"] == "failed" and "Each run starts afresh" in cmd["error"], cmd
            assert "project, project_manager, resolve" in cmd["error"], cmd["error"]
            cmd = caller.command("run", {"code": "x = 1\nreturn x"})
            assert cmd["status"] == "failed" and "instead of `return`" in cmd["error"], cmd
            cmd = caller.command("run", {"code": "result = timeline.GetName()"})
            assert cmd["status"] == "succeeded" and cmd["result"]["value"] == "chart", cmd

        checks.check("run: NameError and a top level return say what to do", run_hints)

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
