#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""End-to-end proof of the exposure hint (NOL-2894): a real DaVinci Resolve Studio started without its window
(`Resolve -nogui`), the plugin served against the mock API, each command sent through the mock's caller API as the
NOLGIA Agent's tools send it. Run it alone, as a heavy job.

1. Makes two S-Log3 clips (16-bit TIFF stills) of one made-up scene: "TEST NOLGIA normal.tif", its key at middle
   gray (0.18 in scene light, read by the plugin's own measure on the made frame), and "TEST NOLGIA two stops
   dark.tif", the same scene two stops under. Builds the download of this branch and of origin/main.
2. Starts Resolve after reading Windows' free memory (not under 10000 MB), makes a throwaway project ("TEST NOLGIA
   exposure hint <time>", not color managed) with the two clips.
3. origin/main's plugin grades the dark clip alone; this branch's plugin grades it again the same way. The answers'
   moves, the nodes and the finished frames (every node on) are compared: the hint moves nothing.
4. This branch: the answer names the dark clip, about 2 stops dark; the normal clip graded alone is not named.
5. inspect names the dark clip from the level the grade kept, and the clip's finished frame is the same before and
   after it.
6. The NOLGIA Grade window's own code (the tests' stand-in UI, the real Resolve) grades the clip under the playhead:
   its status line names the clip.
7. The call the hint names (grade_with): the clip's key after EXPOSURE, read from Resolve's still, lands at middle
   gray, and the answer names nothing.
8. Deletes the project and the files this run added to Resolve's LUT folder, quits the Resolve it started and checks
   it is gone.

    python3 tests/exposure_hint_resolve.py --out <folder for the numbers>
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as E  # noqa: E402
import pictures_resolve as pr  # noqa: E402
import reference_match_resolve as RMK  # noqa: E402
from mock_bridge_server import MockBridgeServer  # noqa: E402

from nolgia_resolve.grading import colour as C  # noqa: E402
from nolgia_resolve.grading import engine  # noqa: E402
from nolgia_resolve.grading import exposurehint as EH  # noqa: E402
from nolgia_resolve.grading import measure as M  # noqa: E402

PREFIX = "TEST NOLGIA exposure hint "
MIN_FREE_MB = 10000
CLIP_SIZE = (960, 540)
AFTER_EXPOSURE = [label for label in engine.LABELS if label not in engine.MEASURED]
GRADE = {"action": "apply", "camera": "slog3", "look": "none"}

# The NOLGIA Grade window's own code with the tests' stand-in UI, against the running Resolve: Correct and grade on the
# clip under the playhead, S-Log3, no look. Prints one JSON line with the status line.
WINDOW = r'''
import json, os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "nolgia_resolve.zip"))
sys.path.insert(0, sys.argv[2])
out = {"ok": False}
import DaVinciResolveScript as dvr
import fake_ui
from nolgia_resolve import ops as O
from nolgia_resolve.gradewin import GradeWindow, NO_LOOK, SCOPES, CAMERAS

class Activity(object):
    def add(self, *a):
        pass
    def update(self, *a):
        pass

class Panel(object):
    def __init__(self, ops):
        self.ui = fake_ui.UIManager()
        self.disp = fake_ui.Dispatcher(self.ui)
        self.logged = []
        self.log = self.logged.append
        self.controller = type("Controller", (), {"ops": ops, "activity": Activity()})()
        self.fusion = None
    def _guard(self, fn):
        return fn
    def _click(self, element_id, fn):
        return fn

try:
    panel = Panel(O.Ops(dvr.scriptapp("Resolve")))
    window = GradeWindow(panel)
    window.show()
    window.items["Clips"].CurrentIndex = [k for k, _ in SCOPES].index("current")
    window.items["Camera"].CurrentIndex = [k for k, _ in CAMERAS].index("slog3")
    tree = window.items["Looks"]
    tree.__dict__["current"] = next(i for i, r in enumerate(tree.rows) if r.Text[1] == NO_LOOK)
    out["args"] = window.args("apply")
    window._run("apply")
    out["status"] = window.items["GradeStatus"].Text
    out["log"] = panel.logged[-6:]
    out["ok"] = True
except Exception:
    import traceback
    out["error"] = traceback.format_exc()[-3000:]
print("HELPER " + json.dumps(out, default=str), flush=True)
'''


# ------------------------------------------------------------------ the made clips

def slog3_frame(scale, w, h):
    """The made-up scene (reference_match_resolve.scene_linear, Rec.709 scene light) times scale, as S-Log3 /
    S-Gamut3.Cine code values."""
    to_camera = C.dwg_to_camera("slog3")
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            lin = RMK.scene_linear((i + 0.5) / w, (j + 0.5) / h, 0)
            dwg = C.mat_vec(C.REC709_TO_DWG, [c * scale for c in lin])
            row.append([min(1.0, max(0.0, v)) for v in to_camera([C.di_encode(max(c, 0.0)) for c in dwg])])
        rows.append(row)
    return rows


def key_of_slog3_tiff(path):
    """The plugin's own key of an S-Log3 still, decoded in Python (the made frame, before Resolve reads it)."""
    to_di = C.camera_to_dwg("slog3")
    return M.measure([to_di(p) for p in M.read_tiff_grid(path)])["key"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resolve-python", default=E.DEFAULTS["win"][0])
    parser.add_argument("--resolve", default=E.DEFAULTS["win"][1])
    parser.add_argument("--base", default="origin/main", help="the plugin without the hint, a git revision")
    parser.add_argument("--out", required=True, help="a folder for the numbers (numbers.json) and the stills")
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    if E.WSL and opts.resolve_python[1:3] == ":\\":
        opts.resolve_python = subprocess.check_output(["wslpath", "-u", opts.resolve_python], text=True).strip()
        opts.resolve = subprocess.check_output(["wslpath", "-u", opts.resolve], text=True).strip()
    host = E.Host(opts.resolve_python, opts.resolve)
    os.makedirs(opts.out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(E.scratch_root(host), "nolgia-hint-e2e-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = E.Checks()
    name = PREFIX + stamp
    state = {"resolve_proc": None, "serve": None}
    numbers = {"project": name}
    grade_dir = os.path.join(E.lut_dir(host), "NOLGIA Grade")
    native = host.native
    clips = {1: os.path.join(work, "TEST NOLGIA normal.tif"), 2: os.path.join(work, "TEST NOLGIA two stops dark.tif")}

    def listing(folder):
        found = set()
        for top, _, files in os.walk(folder):
            found.update(os.path.join(top, f) for f in files)
        return found

    grade_before = listing(grade_dir) if os.path.isdir(grade_dir) else None

    def run(action, arg=None, script=RMK.HELPER, extra=(), timeout=300, env=None):
        path = os.path.join(work, "helper_%s.py" % ("window" if script is WINDOW else "resolve"))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(script)
        args = [native(path)] + list(extra) + ([action, json.dumps(arg or {})] if script is RMK.HELPER else [])
        out = host.py(args, extra_env=env, timeout=timeout)
        line = next((l for l in out.stdout.splitlines() if l.startswith("HELPER ")), None)
        if line is None:
            return {"ok": False, "error": out.stdout[-3000:]}
        return json.loads(line[len("HELPER "):])

    def make_files():
        w, h = CLIP_SIZE
        probe = os.path.join(work, "probe.tif")
        RMK.write_tiff16(probe, slog3_frame(1.0, w, h))
        scale = EH.MIDDLE_GRAY / key_of_slog3_tiff(probe)
        RMK.write_tiff16(clips[1], slog3_frame(scale, w, h))
        RMK.write_tiff16(clips[2], slog3_frame(scale / 4.0, w, h))
        made = dict((n, round(EH.as_shot(key_of_slog3_tiff(p)), 3)) for n, p in clips.items())
        numbers["made_stops_from_middle_gray"] = made
        assert abs(made[1]) < 0.05 and abs(made[2] + 2.0) < 0.05, made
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
        shutil.copyfile(os.path.join(HERE, "fake_ui.py"), os.path.join(work, "fake_ui.py"))
        print("  made clips at %s stops from middle gray; plugins %s (branch) and %s (base)" % (
            made, numbers["branch"], numbers["base"]), flush=True)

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
        res = run("media", {"files": [native(clips[1]), native(clips[2])]})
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
            state["resolve_proc"].kill()
        end = time.time() + 60
        while host.resolve_running() and time.time() < end:
            time.sleep(2)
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
    if not checks.check("throwaway project with the two clips, not color managed", setup):
        return end()

    def serve(tag):
        """Start the plugin built as tag (base or branch) and point the caller at its session."""
        stop_serve()
        instance = "hint-%s-%s" % (tag, stamp)
        env = {"NOLGIA_TOKEN": E.TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_ASK_BEFORE_RUN": "0",
               "NOLGIA_CONFIG_DIR": native(os.path.join(work, "config-" + tag)),
               "NOLGIA_IMPORT_DIR": native(os.path.join(work, "imports")), "NOLGIA_INSTANCE_ID": instance}
        serve_py = os.path.join(work, "serve_hint.py")
        with open(serve_py, "w", encoding="utf-8") as handle:
            handle.write(RMK.SERVE)
        log_path = os.path.join(work, "serve-%s.log" % tag)
        state["serve"] = host.py_popen([native(serve_py), native(os.path.join(work, "plugin-" + tag, "Utility"))],
                                       env, log_path)
        end_at = time.time() + 60
        while time.time() < end_at:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            ours = [s for s in (data["sessions"] if status == 200 else []) if s["instance_id"] == instance]
            if ours:
                caller.session_id = ours[0]["id"]
                return
            assert state["serve"].poll() is None, "serve exited early"
            time.sleep(0.5)
        raise AssertionError("no session within 60 s")

    def grade(args, timeout=600):
        cmd = caller.command("grade", args, timeout=timeout)
        assert cmd["status"] == "succeeded", "status %s, error: %s" % (cmd["status"], cmd.get("error"))
        return cmd["result"]

    def export(clip, label, off=()):
        path = os.path.join(work, "%s.tif" % label)
        res = run("export", {"clip": clip, "path": native(path), "off": list(off)})
        assert res["ok"], res
        shutil.copyfile(path, os.path.join(opts.out, "%s.tif" % label))
        return path

    def nodes(clip):
        res = run("nodes", {"clip": clip})
        assert res["ok"], res
        return res

    def stops_after_exposure(clip, label):
        """The clip's key with only CST IN, BALANCE and EXPOSURE on, from Resolve's still, in stops from middle
        gray."""
        path = export(clip, label, off=AFTER_EXPOSURE)
        return round(EH.as_shot(M.measure(M.read_tiff_grid(path))["key"]), 3)

    def brief(answer):
        c = answer["clips"][0]
        return {"clip": c["clip"], "version": c["version"], "exposure_stops": c["exposure_stops"],
                "balance_stops": c["balance_stops"], "key": (c.get("measured") or {}).get("key"),
                "exposure_hint": c.get("exposure_hint"), "answer_exposure_hint": answer.get("exposure_hint")}

    try:
        # 3. Without the hint (origin/main), then with it (this branch): the same grade of the dark clip.
        def base_grade():
            serve("base")
            res = grade(dict(GRADE, clips=[2]))
            assert "exposure_hint" not in res, "the base plugin has no hint"
            numbers["base_grade"] = brief(res)
            state["base_full"] = export(2, "base_full_2")
            state["base_nodes"] = nodes(2)
            print("  base: %s" % json.dumps(numbers["base_grade"]), flush=True)

        def branch_grade():
            assert state.get("base_full"), "the base grade did not run"
            serve("branch")
            res = grade(dict(GRADE, clips=[2]))
            numbers["branch_grade"] = brief(res)
            state["branch_answer"] = res
            full = export(2, "branch_full_2")
            mine = nodes(2)
            largest, differ = RMK.same_still(state["base_full"], full)
            numbers["finished_frame_branch_vs_base"] = {"largest_difference_16bit": largest, "pixels_differ": differ}
            base = numbers["base_grade"]
            numbers["moves_equal"] = (base["exposure_stops"], base["balance_stops"]) == (
                numbers["branch_grade"]["exposure_stops"], numbers["branch_grade"]["balance_stops"])
            numbers["nodes_equal"] = [(n["label"], n["lut"]) for n in mine["nodes"]] == [
                (n["label"], n["lut"]) for n in state["base_nodes"]["nodes"]]
            print("  branch: %s" % json.dumps(numbers["branch_grade"]), flush=True)
            print("  finished frame against the base's: %s; moves equal %s; nodes equal %s" % (
                numbers["finished_frame_branch_vs_base"], numbers["moves_equal"], numbers["nodes_equal"]), flush=True)
            assert numbers["moves_equal"] and numbers["nodes_equal"], numbers
            assert largest <= 1, numbers["finished_frame_branch_vs_base"]

        checks.check("origin/main grades the dark clip alone", base_grade)
        checks.check("this branch grades it the same: same moves, nodes and finished frame", branch_grade)

        # 4. The answer names the dark clip; the normal one graded alone is not named.
        def named():
            res = state["branch_answer"]
            hint = res["clips"][0]["exposure_hint"]
            assert hint["about"] == "about 2 stops dark", hint
            assert abs(hint["stops"] + 2.0) <= 0.15, hint
            assert res["exposure_hint"]["clips"] == [2], res["exposure_hint"]
            assert res["exposure_hint"]["say"].startswith(
                "Clip 2 (TEST NOLGIA two stops dark.tif) is about 2 stops dark against middle gray."), res["exposure_hint"]
            numbers["answer_say"] = res["exposure_hint"]["say"]
            print("  say: %s" % res["exposure_hint"]["say"].replace("\n", " | "), flush=True)

        def normal():
            res = grade(dict(GRADE, clips=[1]))
            numbers["normal_grade"] = brief(res)
            assert "exposure_hint" not in res and "exposure_hint" not in res["clips"][0], res.get("exposure_hint")
            print("  normal clip: key %s, %+.2f stops, not named" % (
                numbers["normal_grade"]["key"], EH.as_shot(numbers["normal_grade"]["key"])), flush=True)

        checks.check("the answer names the dark clip, about 2 stops dark", named)
        checks.check("the normal clip graded alone is not named", normal)

        # 5. inspect: from the level the grade kept; the clip's finished frame is the same before and after.
        def inspect():
            before = export(2, "inspect_before_2")
            res = grade({"action": "inspect", "clips": [1, 2]})
            after = export(2, "inspect_after_2")
            same = RMK.same_still(before, after)
            clips_ = {c["clip"]: c for c in res["clips"]}
            numbers["inspect"] = {"exposure_hint": res.get("exposure_hint"), "clip2": clips_[2].get("exposure_hint"),
                                  "clip1": clips_[1].get("exposure_hint"), "finished_frame_before_vs_after": same}
            print("  inspect: %s" % json.dumps(numbers["inspect"]), flush=True)
            assert same == (0, 0), same
            assert clips_[2]["exposure_hint"]["about"] == "about 2 stops dark", clips_[2]
            assert "NOLGIA's grade that made this color version" in clips_[2]["exposure_hint"]["from"]
            assert "exposure_hint" not in clips_[1]

        checks.check("inspect names it from the grade and changes nothing", inspect)

        # 6. The Grade window's status line.
        def window():
            assert run("playhead", {"clip": 2})["ok"]
            res = run("", {}, script=WINDOW, extra=[native(os.path.join(work, "plugin-branch", "Utility")),
                                                    native(work)], timeout=600,
                      env={"NOLGIA_CONFIG_DIR": native(os.path.join(work, "config-window"))})
            assert res["ok"], res.get("error") or res
            numbers["window"] = {"status": res["status"], "args": res["args"]}
            print("  window status: %s" % res["status"], flush=True)
            assert ("Clip 2 (TEST NOLGIA two stops dark.tif) is about 2 stops dark against middle gray; nothing was "
                    "moved for it.") in res["status"], res["status"]

        checks.check("the Grade window's status line names it", window)

        # 7. The call the hint names brings the clip to middle gray.
        def raise_it():
            call = state["branch_answer"]["clips"][0]["exposure_hint"]["grade_with"]
            numbers["grade_with"] = call
            numbers["dark_clip_before_the_raise_stops"] = stops_after_exposure(2, "before_raise_2")
            res = grade(dict(GRADE, **call))
            numbers["raised"] = brief(res)
            numbers["dark_clip_after_the_raise_stops"] = stops_after_exposure(2, "after_raise_2")
            export(2, "after_raise_full_2")
            print("  grade_with %s: %+.2f stops before, %+.2f after, named: %s" % (
                json.dumps(call), numbers["dark_clip_before_the_raise_stops"],
                numbers["dark_clip_after_the_raise_stops"], "exposure_hint" in res), flush=True)
            assert "exposure_hint" not in res, res.get("exposure_hint")
            assert abs(numbers["dark_clip_after_the_raise_stops"]) <= 0.25, numbers

        checks.check("the call it names brings the clip to middle gray", raise_it)
    finally:
        pass
    return end()


if __name__ == "__main__":
    sys.exit(main())
