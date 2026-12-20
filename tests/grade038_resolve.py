#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Resolve proof of the 0.3.8 grade (NOL-2942): scenes with a hero each, a shot's own settings, grain and the whole
picture witness, on top of 0.3.7's native Color Space Transform tree. A real DaVinci Resolve Studio started without
its window (`Resolve -nogui`), the plugin served against the mock API, each command sent through the mock's caller
API as the NOLGIA Agent's tools send it. Run it alone, as a heavy job.

1. Makes six made-up clips (16-bit TIFF stills, nothing filmed): five in Sony S-Log3 / S-Gamut3.Cine, two places
   (the warm place and the shade of tests/test_grading_witness.py, the shade two stops darker), and one Rec.709:
     1 TEST NOLGIA SLOG3 sand hero.tif     the warm place
     2 TEST NOLGIA SLOG3 sand cool.tif     another framing of it, with a made-up camera error: 0.3 stop less red
                                           and 0.3 stop more blue on every point (a cool cast)
     3 TEST NOLGIA SLOG3 sand plain.tif    a third framing, no error
     4 TEST NOLGIA SLOG3 shade hero.tif    the shade, two stops under the warm place
     5 TEST NOLGIA SLOG3 shade second.tif  another framing of the shade
     6 TEST NOLGIA rec709.tif              a Rec.709 picture, for grain "light"
   Builds the download of this branch and of origin/main (0.3.7).
2. Starts Resolve after reading Windows' free memory (not under 10000 MB) and makes a throwaway project ("TEST NOLGIA
   grade 038 <time>", not color managed) with the six clips.
3. The whole picture witness: origin/main and this branch each grade clips 1 to 3 matched to clip 1. The cast left on
   clip 2 against clip 1 is read from Resolve's stills (CST IN, BALANCE and EXPOSURE on); clip 3 gets the same moves
   from both.
4. Scenes: one grade_scenes call grades the two places, each to its own hero: one approval request, one answer.
5. A shot's own settings: balance_trim on the call and per_clip on clip 3, read from Resolve's stills node by node
   (the trims are on 02 BALANCE and 03 EXPOSURE, and nothing else moved); inspect shows Resolve's own Color Space
   Transform on CST IN and CST OUT and the sixteen labels.
6. Grain: "light" on the Rec.709 clip, read back from its Fusion composition by Resolve's scripting and by inspect;
   "light" with an S-Log3 clip is refused in a sentence and nothing changes.
7. Deletes the project and the files this run added to Resolve's LUT folder, quits the Resolve it started and checks
   it is gone.

    python3 tests/grade038_resolve.py --out <folder for the numbers>
"""

import argparse
import glob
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

import e2e_output_gamma as G  # noqa: E402
import e2e_resolve as E  # noqa: E402
import pictures_resolve as pr  # noqa: E402
import reference_match_resolve as RMK  # noqa: E402
import test_grading_witness as TW  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402

from nolgia_resolve.grading import colour as C  # noqa: E402
from nolgia_resolve.grading import engine  # noqa: E402
from nolgia_resolve.grading import measure as M  # noqa: E402

PREFIX = "TEST NOLGIA grade 038 "
MIN_FREE_MB = 10000
BLOCK = 4  # each point of the measuring grid is a 4 x 4 block of the clip: 640 x 360
AFTER = dict((label, [l for l in engine.LABELS if engine.LABELS.index(l) > engine.LABELS.index(label)])
             for label in ("CST IN", "BALANCE", "EXPOSURE"))
COOL = TW.warm(-0.6)
CALL = {"action": "apply", "camera": "slog3", "look": "none"}
NAMES = {1: "TEST NOLGIA SLOG3 sand hero.tif", 2: "TEST NOLGIA SLOG3 sand cool.tif",
         3: "TEST NOLGIA SLOG3 sand plain.tif", 4: "TEST NOLGIA SLOG3 shade hero.tif",
         5: "TEST NOLGIA SLOG3 shade second.tif", 6: "TEST NOLGIA rec709.tif"}

# Run inside ResolvePython: the reference kit's helper, and NOLGIA's grain composition of a clip read by Resolve's own
# scripting.
HELPER = RMK.HELPER.replace('print("HELPER " + json.dumps(out, default=str), flush=True)', r'''
if action == "grain":
    project, tl, item = clip(arg["clip"])
    count = item.GetFusionCompCount()
    out["comps"] = list(item.GetFusionCompNameList() or []) if count else []
    comp = item.GetFusionCompByName("NOLGIA grain") if "NOLGIA grain" in out["comps"] else None
    tool = comp.FindTool("NolgiaGrain") if comp else None
    out["tools"] = sorted("%s:%s" % (t.GetAttrs().get("TOOLS_RegID"), t.Name)
                          for t in (comp.GetToolList(False) or {}).values()) if comp else []
    out["strength"] = tool.GetInput("MasterStrength") if tool else None
    out["version"] = (item.GetCurrentVersion() or {}).get("versionName")
    out["ok"] = True
print("HELPER " + json.dumps(out, default=str), flush=True)''')

# serve, with the Grade clips click taken as given (no NOLGIA window in a -nogui run), and every approval request the
# plugin makes written down: its kind, title and lines, one JSON line each.
SERVE = r'''
import json, os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "nolgia_resolve.zip"))
import nolgia_resolve
from nolgia_resolve import ops
asked = ops.Ops.grade_approval
def grade_approval(self, command):
    request = asked(self, command)
    if request is None:  # a command that asks nothing (inspect, looks)
        return None
    with open(sys.argv[2], "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": command.kind, "id": command.id, "title": request.title,
                                 "lines": list(request.lines)}) + "\n")
    return None
ops.Ops.grade_approval = grade_approval
sys.exit(0 if nolgia_resolve.serve() else 3)
'''


# ------------------------------------------------------------------ the made clips

def slog3_rows(points):
    """The measuring grid's points (DaVinci Wide Gamut, DaVinci Intermediate) as S-Log3 / S-Gamut3.Cine rows, each
    point a BLOCK x BLOCK square."""
    to_camera = C.dwg_to_camera("slog3")
    w, h = M.GRID
    coded = [[min(1.0, max(0.0, v)) for v in to_camera(list(p))] for p in points]
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            row.extend([coded[j * w + i]] * BLOCK)
        rows.extend([row] * BLOCK)
    return rows


def rec709_rows():
    w, h = M.GRID
    return RMK.render("clip A", w * BLOCK, h * BLOCK)


def di_stills_apart(a, b):
    """Per channel, the median of (b - a) over the points neither still holds at 0 or 1, in stops of the Offset
    wheel (C.DI_STOP a stop): two stills of one clip taken with its nodes after one node switched off."""
    ga, gb = M.read_tiff_grid(a), M.read_tiff_grid(b)
    out = []
    for c in range(3):
        d = sorted(y[c] - x[c] for x, y in zip(ga, gb) if 0.002 < x[c] < 0.998 and 0.002 < y[c] < 0.998)
        out.append(round(d[len(d) // 2] / C.DI_STOP, 3) if d else None)
    return out


def cast_against(path, hero_path):
    """The colour one clip's whole picture asks against another's, read from two stills in DaVinci Intermediate
    (engine.whole_bands of one frame each): per channel stops, the mean taken out, and its spread (max - min)."""
    mine = M.bands(M.read_tiff_grid(path))
    theirs = M.bands(M.read_tiff_grid(hero_path))
    apart = [[a - b for a, b in zip(M.cast_stops(m), M.cast_stops(t))] for m, t in zip(mine, theirs) if m and t]
    asks = [M._median([d[c] for d in apart]) for c in range(3)]
    mean = sum(asks) / 3.0
    asks = [round(a - mean, 3) for a in asks]
    return asks, round(max(asks) - min(asks), 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resolve-python", default=E.DEFAULTS["win"][0])
    parser.add_argument("--resolve", default=E.DEFAULTS["win"][1])
    parser.add_argument("--base", default="origin/main", help="the plugin without the witness, a git revision")
    parser.add_argument("--out", required=True, help="a folder for the numbers (numbers.json) and the stills")
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    if E.WSL and opts.resolve_python[1:3] == ":\\":
        opts.resolve_python = subprocess.check_output(["wslpath", "-u", opts.resolve_python], text=True).strip()
        opts.resolve = subprocess.check_output(["wslpath", "-u", opts.resolve], text=True).strip()
    host = E.Host(opts.resolve_python, opts.resolve)
    os.makedirs(opts.out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(E.scratch_root(host), "nolgia-038-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None, "serve": None}
    numbers = {"project": name}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")
    native = host.native
    clips = dict((n, os.path.join(work, f)) for n, f in NAMES.items())
    asked_path = os.path.join(work, "asked.jsonl")

    def listing(folder):
        found = set()
        for top, _, files in os.walk(folder):
            found.update(os.path.join(top, f) for f in files)
        return found

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None

    def run(action, arg=None, timeout=300):
        path = os.path.join(work, "helper_038.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(HELPER)
        out = host.py([native(path), action, json.dumps(arg or {})], timeout=timeout)
        line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
        if line is None:
            return {"ok": False, "error": out.stdout[-3000:]}
        return json.loads(line[len("HELPER "):])

    def make_files():
        warm, shade = TW.SCENES["warm"], TW.SCENES["cool"]
        made = {1: TW.frame(warm[0]), 2: TW.frame(warm[1], COOL, shift=50), 3: TW.frame(warm[1], shift=3000),
                4: TW.frame(shade[0], stops=-2.0), 5: TW.frame(shade[1], stops=-2.0, shift=50)}
        for n, points in made.items():
            RMK.write_tiff16(clips[n], slog3_rows(points))
        RMK.write_tiff16(clips[6], rec709_rows())
        numbers["made"] = {"size": [M.GRID[0] * BLOCK, M.GRID[1] * BLOCK], "cool_cast_stops": COOL,
                           "shade_stops": -2.0}
        for tag, rev in (("branch", None), ("base", opts.base)):
            if rev is None:
                path = E.build.build(os.path.join(work, "dist-branch"))
            else:
                src = os.path.join(work, "base-src")
                os.makedirs(src)
                tar = subprocess.run(["git", "-C", E.REPO, "archive", rev], capture_output=True, check=True).stdout
                subprocess.run(["tar", "-x", "-C", src], input=tar, check=True)
                numbers["base"] = subprocess.check_output(["git", "-C", E.REPO, "rev-parse", "--short", rev],
                                                          text=True).strip()
                subprocess.run([sys.executable, os.path.join(src, "build.py"), "--out-dir",
                                os.path.join(work, "dist-base")], check=True, capture_output=True)
                path = glob.glob(os.path.join(work, "dist-base", "*.zip"))[0]
            with zipfile.ZipFile(path) as archive:
                archive.extractall(os.path.join(work, "plugin-" + tag))
        numbers["branch"] = subprocess.check_output(["git", "-C", E.REPO, "rev-parse", "--short", "HEAD"],
                                                    text=True).strip()
        print("  made six clips; plugins %s (branch) and %s (base)" % (numbers["branch"], numbers["base"]),
              flush=True)

    def resolve_ready():
        free = pr.windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        assert free >= MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not host.resolve_running(), "DaVinci Resolve is already open: this proof starts its own"
        state["resolve_proc"] = host.start_resolve(os.path.join(work, "resolve.log"))
        end_at = time.time() + 60
        while not state.get("pids") and time.time() < end_at:  # the Windows ids of the Resolve this run started
            time.sleep(2)
            state["pids"] = G.resolve_pids(host)
        numbers["resolve_pids"] = state.get("pids")
        end_at = time.time() + 240
        probe = {}
        while time.time() < end_at:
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
        res = run("media", {"files": [native(clips[n]) for n in sorted(clips)]})
        assert res["ok"], res
        assert res["science"] == "davinciYRGB", res
        numbers["timeline"] = {"clips": res["clips"], "size": res["size"]}
        print("  clips %s, timeline %s, color science %s" % (res["clips"], res["size"], res["science"]), flush=True)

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
            pass
        end_at = time.time() + 60
        while host.resolve_running() and time.time() < end_at:
            time.sleep(2)
        if host.resolve_running() and state.get("pids"):
            for pid in state["pids"]:  # only the Resolve this run started
                subprocess.run(["cmd.exe", "/c", "taskkill /PID %d /T /F" % pid], capture_output=True, cwd="/mnt/c",
                               timeout=60)
            time.sleep(5)
            numbers["resolve_ended_by_id"] = state["pids"]
            assert not host.resolve_running(), "Resolve.exe is still running after its id was ended"
            raise AssertionError("Resolve did not quit; ended the Resolve this run started (%s) by its id"
                                 % ", ".join(str(p) for p in state["pids"]))
        assert not host.resolve_running(), "Resolve.exe is still running"
        numbers["resolve_gone"] = True

    def save():
        with open(os.path.join(opts.out, "numbers.json"), "w", encoding="utf-8") as handle:
            json.dump(numbers, handle, indent=1, default=str)

    server = MockBridgeServer(tokens=(E.TOKEN,), poll_wait_seconds=10).start()
    caller = E.Caller(server.root_url, E.TOKEN)

    def stop_serve():
        proc = state.get("serve")
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        state["serve"] = None

    def end():
        stop_serve()
        checks.check("delete the project and the LUT files this run added", teardown)
        checks.check("quit the Resolve this run started; it is gone", quit_resolve)
        save()
        server.stop()
        return E.finish(checks, work, opts, started)

    if not (checks.check("make the clips, build both downloads", make_files)
            and checks.check("DaVinci Resolve Studio answers scripts (-nogui)", resolve_ready)):
        checks.check("quit the Resolve this run started", quit_resolve)
        save()
        server.stop()
        return E.finish(checks, work, opts, started)
    if not checks.check("throwaway project with the six clips, not color managed", setup):
        return end()

    def serve(tag):
        stop_serve()
        instance = "g038-%s-%s" % (tag, stamp)
        env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
               "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config-" + tag)),
               "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": instance}
        serve_py = os.path.join(work, "serve_038.py")
        with open(serve_py, "w", encoding="utf-8") as handle:
            handle.write(SERVE)
        log_path = os.path.join(work, "serve-%s.log" % tag)
        state["serve"] = host.py_popen([native(serve_py), native(os.path.join(work, "plugin-" + tag, "Utility")),
                                        native(asked_path)], env, log_path)
        end_at = time.time() + 60
        while time.time() < end_at:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            ours = [s for s in (data["sessions"] if status == 200 else []) if s["instance_id"] == instance]
            if ours:
                caller.session_id = ours[0]["id"]
                state["tag"] = tag
                return
            assert state["serve"].poll() is None, "serve exited early"
            time.sleep(0.5)
        raise AssertionError("no session within 60 s")

    def command(kind, args, timeout=900):
        return caller.command(kind, args, timeout=timeout)

    def grade(args, kind="grade", timeout=900):
        cmd = command(kind, args, timeout)
        assert cmd["status"] == "succeeded", "status %s, error: %s" % (cmd["status"], cmd.get("error"))
        return cmd["result"]

    def asked():
        if not os.path.exists(asked_path):
            return []
        with open(asked_path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def export(clip, label, after=None):
        """A still of the clip; with after, every node after that label off (the picture in DaVinci Intermediate)."""
        path = os.path.join(work, "%s.tif" % label)
        res = run("export", {"clip": clip, "path": native(path), "off": AFTER[after] if after else []})
        assert res["ok"], res
        shutil.copyfile(path, os.path.join(opts.out, "%s.tif" % label))
        return path

    def moves(answer):
        return dict((c["clip"], {"balance_stops": c["balance_stops"], "exposure_stops": c["exposure_stops"],
                                 "matched_on": c.get("matched_on"), "left_as_shot": c.get("left_as_shot"),
                                 "exposure_kept": c.get("exposure_kept"), "version": c["version"]})
                    for c in answer["clips"])

    try:
        # 3. The whole picture witness: 0.3.7 against this branch, the same call.
        match = dict(CALL, clips=[1, 2, 3], match=1)

        def witness(tag):
            serve(tag)
            res = grade(match)
            numbers["witness_" + tag] = moves(res)
            hero = export(1, "%s_hero_exposure" % tag, "EXPOSURE")
            cool = export(2, "%s_cool_exposure" % tag, "EXPOSURE")
            asks, spread = cast_against(cool, hero)
            numbers["witness_%s_cast_left_on_clip_2" % tag] = {"stops": asks, "spread": spread}
            print("  %s: clip 2 moved %s (%s); cast left against clip 1 %s, spread %.3f stop" % (
                tag, res["clips"][1]["balance_stops"], res["clips"][1]["matched_on"].get("colour"), asks, spread),
                flush=True)
            return spread

        def base_witness():
            state["base_spread"] = witness("base")

        def branch_witness():
            spread = witness("branch")
            mine, theirs = numbers["witness_branch"], numbers["witness_base"]
            assert mine[2]["matched_on"]["colour"].startswith("the whole picture"), mine[2]["matched_on"]
            assert spread < 0.1, spread
            assert state["base_spread"] > 0.3, state["base_spread"]
            for n in (1, 3):  # the hero and the clip without a cast: the same moves as 0.3.7
                assert all(abs(a - b) <= 0.005 for a, b in zip(mine[n]["balance_stops"], theirs[n]["balance_stops"])), \
                    (n, mine[n], theirs[n])
                assert abs(mine[n]["exposure_stops"] - theirs[n]["exposure_stops"]) <= 0.005, (n, mine[n], theirs[n])
            numbers["witness_uncast_clip_3_same_as_base"] = True

        checks.check("origin/main (0.3.7) matches clips 1 to 3 to clip 1", base_witness)
        checks.check("this branch: the whole picture takes back clip 2's cast; clips 1 and 3 move as in 0.3.7",
                     branch_witness)

        # 4. Scenes: one call, one approval, one answer.
        def scenes():
            before = len(asked())
            res = grade(dict(CALL, scenes=[{"clips": [1, 2, 3], "match": 1}, {"clips": [4, 5], "match": 4}]),
                        kind="grade_scenes")
            requests = asked()[before:]
            numbers["scenes_requests"] = requests
            numbers["scenes_answer"] = {"scenes": res["scenes"], "clips": moves(res),
                                        "heroes": dict((c["clip"], (c["scene"], c.get("hero"))) for c in res["clips"])}
            print("  approval requests: %d (%s), %d lines" % (len(requests), requests[0]["kind"] if requests else None,
                                                             len(requests[0]["lines"]) if requests else 0), flush=True)
            print("  scenes: %s" % json.dumps(res["scenes"]), flush=True)
            assert len(requests) == 1 and requests[0]["kind"] == "grade_scenes", requests
            lines = requests[0]["lines"]
            assert "Scene 1, clips 1, 2 and 3: matched to clip 1, its hero." in lines, lines
            assert "Scene 2, clips 4 and 5: matched to clip 4, its hero." in lines, lines
            assert [(s["scene"], s["clips"], s["hero"]) for s in res["scenes"]] == [(1, [1, 2, 3], 1), (2, [4, 5], 4)]
            assert numbers["scenes_answer"]["heroes"] == {1: (1, 1), 2: (1, 1), 3: (1, 1), 4: (2, 4), 5: (2, 4)}
            rows = {c["clip"]: c for c in res["clips"]}
            assert rows[4]["exposure_stops"] == 0.0 and rows[1]["exposure_stops"] == 0.0
            assert abs(rows[5]["exposure_stops"]) < 0.3, rows[5]  # matched to its own place, not lifted 2 stops
            assert "exposure_kept" not in rows[4] and "exposure_kept" not in rows[5]
            assert rows[2]["matched_on"]["colour"].startswith("the whole picture"), rows[2]["matched_on"]
            # Each place keeps its own level: the shade's hero stays two stops under the warm place's.
            warm_key = M.measure(M.read_tiff_grid(export(1, "scenes_1_exposure", "EXPOSURE")))["key"]
            shade_key = M.measure(M.read_tiff_grid(export(5, "scenes_5_exposure", "EXPOSURE")))["key"]
            numbers["scenes_shade_against_warm_stops"] = round(math.log2(shade_key / warm_key), 3)
            assert abs(numbers["scenes_shade_against_warm_stops"] + 2.0) < 0.3, numbers

        checks.check("grade_scenes: two places each to its own hero, one approval request, one answer", scenes)

        # 5. A shot's own settings and the call's balance trim, node by node.
        def trims():
            plain = {}
            plain_answer = grade(match)  # the call without the trims, in its own new version
            for n in (1, 3):
                plain[n] = {"in": export(n, "plain_%d_cst_in" % n, "CST IN"),
                            "balance": export(n, "plain_%d_balance" % n, "BALANCE"),
                            "exposure": export(n, "plain_%d_exposure" % n, "EXPOSURE")}
            res = grade(dict(match, balance_trim=[0.05, 0, -0.05],
                             per_clip={"3": {"exposure_trim": 0.5, "balance_trim": [-0.1, 0, 0.1]}}),
                        kind="grade_scenes")
            got = {}
            for n in (1, 3):
                got[n] = {"cst_in": di_stills_apart(plain[n]["in"], export(n, "trim_%d_cst_in" % n, "CST IN")),
                          "balance": di_stills_apart(plain[n]["balance"], export(n, "trim_%d_balance" % n, "BALANCE")),
                          "exposure": di_stills_apart(plain[n]["exposure"],
                                                      export(n, "trim_%d_exposure" % n, "EXPOSURE"))}
            numbers["trims_read_from_stills_stops"] = got
            numbers["trims_answer"] = dict((c["clip"], {k: c.get(k) for k in ("balance_trim_stops",
                                                                              "exposure_trim_stops", "steps_on")})
                                           for c in res["clips"])
            print("  trims read from Resolve's stills (stops, per node): %s" % json.dumps(got), flush=True)
            for a, b in zip(plain_answer["clips"], res["clips"]):  # measured without the trims
                assert (a["balance_stops"], a["exposure_stops"]) == (b["balance_stops"], b["exposure_stops"]), (a, b)
            want = {1: ([0.05, 0.0, -0.05], [0.05, 0.0, -0.05]), 3: ([-0.1, 0.0, 0.1], [0.4, 0.5, 0.6])}
            for n, (on_balance, with_exposure) in want.items():
                assert all(abs(v) <= 0.005 for v in got[n]["cst_in"]), (n, got[n])
                assert all(abs(v - w) <= 0.01 for v, w in zip(got[n]["balance"], on_balance)), (n, got[n])
                assert all(abs(v - w) <= 0.01 for v, w in zip(got[n]["exposure"], with_exposure)), (n, got[n])
            read = grade({"action": "inspect", "clips": [1, 3]})
            numbers["inspect_nodes"] = dict((c["clip"], c["nodes"]) for c in read["clips"])
            for c in read["clips"]:
                labels = [n["label"] for n in c["nodes"]]
                assert labels == list(engine.LABELS), labels
                for label in ("CST IN", "CST OUT"):
                    node = next(n for n in c["nodes"] if n["label"] == label)
                    assert "Color Space Transform" in json.dumps(node.get("fx")), node
            print("  inspect: sixteen labels, Resolve's Color Space Transform on CST IN and CST OUT", flush=True)

        checks.check("balance_trim and per_clip land on 02 BALANCE and 03 EXPOSURE of the native tree", trims)

        # 6. Grain.
        def grain():
            res = grade({"action": "apply", "clips": [6], "cameras": {"6": "rec709"}, "look": "none",
                         "grain": "light"}, kind="grade_scenes")
            numbers["grain_answer"] = {"grain": res["grain"], "clip": res["clips"][0]["grain"],
                                       "finished_read": res["clips"][0]["finished_picture"].get("read")}
            seen = run("grain", {"clip": 6})
            assert seen["ok"], seen
            numbers["grain_read_by_resolve"] = seen
            read = grade({"action": "inspect", "clips": [6]})
            numbers["grain_inspect"] = read["clips"][0].get("grain")
            nodes = run("nodes", {"clip": 6})
            grain_node = next(n for n in nodes["nodes"] if n["label"] == "GRAIN")
            print("  grain: %s; Resolve reads %s; inspect %s; GRAIN node LUT %r" % (
                json.dumps(res["grain"].get("added")), json.dumps(seen), json.dumps(numbers["grain_inspect"]),
                grain_node["lut"]), flush=True)
            assert res["grain"]["added"] == [6], res["grain"]
            assert seen["comps"] == ["NOLGIA grain"], seen
            assert abs(seen["strength"] - engine.GRAIN_LIGHT) <= 1e-6, seen
            assert abs(numbers["grain_inspect"]["strength"] - engine.GRAIN_LIGHT) <= 1e-6, numbers["grain_inspect"]
            assert not grain_node["lut"], grain_node
            assert numbers["grain_answer"]["finished_read"] is True

        def light_on_log():
            before = run("grain", {"clip": 1})
            cmd = command("grade_scenes", {"action": "apply", "clips": [1, 6], "cameras": {"1": "slog3", "6": "rec709"},
                                           "look": "none", "grain": "light"})
            after = run("grain", {"clip": 1})
            numbers["light_on_log"] = {"status": cmd["status"], "error": cmd.get("error"),
                                       "clip_1_before": before, "clip_1_after": after}
            print("  light with an S-Log3 clip: %s, %s" % (cmd["status"], cmd.get("error")), flush=True)
            assert cmd["status"] != "succeeded", cmd
            assert "clip 1 (%s) is Sony S-Log3 / S-Gamut3.Cine" % NAMES[1] in json.dumps(cmd.get("error")), cmd
            assert (before["version"], before["comps"]) == (after["version"], after["comps"]), (before, after)

        checks.check("grain light on the Rec.709 clip, read back by Resolve and by inspect", grain)
        checks.check("grain light with an S-Log3 clip is refused in a sentence and nothing changes", light_on_log)
    finally:
        pass
    return end()


if __name__ == "__main__":
    sys.exit(main())
