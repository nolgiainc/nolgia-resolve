#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof that choosing NOLGIA again brings its window back (NOL-2866),
in a running DaVinci Resolve Studio with its window, on Windows (or from WSL),
against the mock API.

1. Builds the download into a scratch folder and runs its NOLGIA.py inside
   Resolve the way Workspace > Scripts > NOLGIA does (Fusion's RunScript in
   Resolve's fuscript program, as tests/inapp_resolve.py does). Nothing is
   installed. A throwaway project ("TEST NOLGIA bringback <time>") is made
   and opened first, so Resolve shows its editing window, and deleted at the
   end. Projects an earlier run of this kit left behind (same name start)
   are deleted first; no other project is opened or changed.
2. For each case, puts the NOLGIA window in that state from outside with
   Win32 (minimized with ShowWindow, moved off every screen with
   SetWindowPos, hidden, pushed behind Resolve's main window), runs NOLGIA.py
   again the same way, and reads the window back: IsIconic, IsWindowVisible,
   its rect and how much of it is on a monitor, and whether it is above
   Resolve's main window (Resolve's windows top first, with WS_EX_TOPMOST,
   are printed with each reading).
3. The same for the NOLGIA Grade window, which the Grade button opens
   (GradeWindow.show, called from code here) and NOLGIA chosen again brings
   back too.
4. Closes the window from code.

It needs External scripting set to Local and DaVinci Resolve open with its
window and no dialog over it.

    python3 tests/bringback_resolve.py
"""

import argparse
import json
import os
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as e2e  # noqa: E402
import inapp_resolve as inapp  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer, expect_ok  # noqa: E402

TOKEN = "bringback-token"

# Runs in ResolvePython (a Windows program): reads and moves NOLGIA's windows
# with Win32, per-monitor DPI aware (physical pixels, as Resolve's windows).
WIN32 = r'''
import ctypes, json, sys
from ctypes import wintypes
u = ctypes.windll.user32
try:
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass
OWN = ("NOLGIA", "NOLGIA Grade", "NOLGIA request")


def windows():
    out = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(h, _l):
        n = u.GetWindowTextLengthW(h)
        if n > 0:
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, b, n + 1)
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            out.append((h, b.value, pid.value))
        return True

    u.EnumWindows(proc(visit), 0)
    return out  # top of the z-order first


def rect(h):
    r = wintypes.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]


def monitors():
    out = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def visit(_m, _dc, r, _l):
        out.append([r.contents.left, r.contents.top, r.contents.right, r.contents.bottom])
        return True

    u.EnumDisplayMonitors(0, 0, proc(visit), 0)
    return out


def overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def find(title):
    return next((h for h, t, p in windows() if t == title), None)


def state(title):
    allw = windows()
    h = next((x for x, t, p in allw if t == title), None)
    if not h:
        return {"found": False}
    pid = next(p for x, t, p in allw if x == h)
    r = rect(h)
    area = max(1, (r[2] - r[0]) * (r[3] - r[1]))
    order = [(x, t) for x, t, p in allw if p == pid and u.IsWindowVisible(x)]
    mains = [(x, t) for x, t in order if t not in OWN]
    main = max(mains, key=lambda m: overlap(rect(m[0]), rect(m[0])), default=None)
    index = [x for x, t in order]
    fg = u.GetForegroundWindow()
    top = lambda x: bool(u.GetWindowLongW(x, -20) & 0x8)  # WS_EX_TOPMOST
    owner = u.GetWindow(h, 4)  # GW_OWNER
    return {"order": [[t, top(x)] for x, t in order][:6],
            "owner": next((t for x, t, p in allw if x == owner), None) if owner else None,"found": True, "iconic": bool(u.IsIconic(h)), "visible": bool(u.IsWindowVisible(h)), "rect": r,
            "on_screen_pct": round(100.0 * sum(overlap(r, m) for m in monitors()) / area, 1),
            "above_resolve": bool(main) and h in index and index.index(h) < index.index(main[0]),
            "resolve_window": main[1] if main else None, "foreground": fg == h,
            "foreground_title": next((t for x, t, p in allw if x == fg), None)}


action, title = sys.argv[1], sys.argv[2]
h = find(title)
if action == "minimize":
    u.ShowWindow(h, 6)
elif action == "offscreen":
    u.SetWindowPos(h, 0, -5000, -4000, 0, 0, 0x0001 | 0x0004 | 0x0010)
elif action == "mostly-off":
    m = monitors()[0]
    u.SetWindowPos(h, 0, m[2] - 60, m[3] - 40, 0, 0, 0x0001 | 0x0004 | 0x0010)
elif action == "behind":
    # As a click on Resolve's window would: NOLGIA to the bottom, Resolve's
    # biggest window to the top (SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE).
    u.SetWindowPos(h, 1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    mains = [x for x, t, p in windows() if p == pid.value and t not in OWN and u.IsWindowVisible(x)]
    if mains:
        main = max(mains, key=lambda x: overlap(rect(x), rect(x)))
        u.SetWindowPos(main, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
print("STATE " + json.dumps({"state": state(title), "monitors": monitors()}))
'''


# Makes, and deletes, this kit's throwaway projects. Only names that start
# with PREFIX are ever deleted: earlier runs' leftovers first, then this run's.
PREFIX = "TEST NOLGIA bringback "
PROJECTS = r"""
import json, sys, time
import DaVinciResolveScript as dvr
action, name, prefix = sys.argv[1], sys.argv[2], sys.argv[3]
out = {"ok": False}
resolve = dvr.scriptapp("Resolve")
pm = resolve.GetProjectManager() if resolve else None


def ours():
    pm.GotoRootFolder()
    return [p for p in (pm.GetProjectListInCurrentFolder() or []) if p.startswith(prefix)]


def delete(names):
    gone = []
    for p in names:
        current = pm.GetCurrentProject()
        if current is not None and current.GetName() == p:
            pm.CloseProject(current)
        for _ in range(10):
            pm.GotoRootFolder()
            if pm.DeleteProject(p) or p not in ours():
                gone.append(p)
                break
            time.sleep(1)
    return gone


if pm is None:
    out["error"] = "no resolve"
elif action == "open":
    out["deleted_before"] = delete(ours())
    current = pm.GetCurrentProject()
    if current is not None and pm.GetProjectLastModifiedTime(current.GetName()) == "" and (
            current.GetTimelineCount() or current.GetMediaPool().GetRootFolder().GetClipList()):
        out["error"] = "the open project %r is unsaved and not empty" % current.GetName()
    else:
        pm.GotoRootFolder()
        project = pm.CreateProject(name) or pm.LoadProject(name)
        out["project"] = pm.GetCurrentProject().GetName() if pm.GetCurrentProject() else None
        out["ok"] = out["project"] == name
elif action == "delete":
    out["deleted"] = delete([name])
    out["left"] = ours()
    out["ok"] = not out["left"]
print("PROJECTS " + json.dumps(out), flush=True)
"""


def projects(host, work, action, name):
    path = os.path.join(work, "projects.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(PROJECTS)
    out = host.py([host.native(path), action, name, PREFIX], timeout=120).stdout
    line = next((l for l in out.splitlines() if l.startswith("PROJECTS ")), None)
    return json.loads(line[len("PROJECTS "):]) if line else {"ok": False, "error": out[-1500:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    opts = parser.parse_args()
    host = Host(subprocess.check_output(["wslpath", "-u", e2e.DEFAULTS["win"][0]], text=True).strip()
                if e2e.WSL else e2e.DEFAULTS["win"][0], "")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-bringback-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = Checks()
    plugin = os.path.join(work, "plugin")
    with zipfile.ZipFile(e2e.build.build(os.path.join(work, "dist"))) as archive:
        archive.extractall(plugin)
    script = next(os.path.join(root, "NOLGIA.py") for root, _d, files in os.walk(plugin) if "NOLGIA.py" in files)
    project = PREFIX + stamp

    def make_project():
        res = projects(host, work, "open", project)
        if res.get("deleted_before"):
            print("  deleted an earlier run's throwaway projects: %s" % res["deleted_before"], flush=True)
        assert res.get("ok"), res
        print("  open project %r" % res.get("project"), flush=True)

    def delete_project():
        res = projects(host, work, "delete", project)
        assert res.get("ok"), res
        print("  deleted %s; none of this kit's projects left" % res.get("deleted"), flush=True)

    if checks.check("make and open a throwaway project", make_project):
        try:
            run(host, work, stamp, checks, script)
        finally:
            checks.check("delete the throwaway project", delete_project)
    else:
        checks.check("delete the throwaway project", delete_project)
    return e2e.finish(checks, work, opts, started)


def run(host, work, stamp, checks, script):
    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10).start()
    caller = Caller(server.root_url, TOKEN)
    config = os.path.join(work, "config")
    env = {"NOLGIA_TOKEN": TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_ASK_BEFORE_RUN": "0", "NOLGIA_INSTANCE_ID": "bringback-" + stamp}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    win32 = os.path.join(work, "win32.py")
    with open(win32, "w", encoding="utf-8") as handle:
        handle.write(WIN32)
    runs = []

    def choose_nolgia(wait):
        """Run NOLGIA.py inside Resolve as the Scripts menu does; wait up to
        `wait` s for that run to end. (seconds, how it ended or None)"""
        n = len(runs) + 1
        wrapper, done = os.path.join(work, "run_%d.py" % n), os.path.join(work, "done_%d.txt" % n)
        with open(wrapper, "w", encoding="utf-8") as handle:
            handle.write(inapp.WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done)})
        t0 = time.time()
        runs.append(host.py_popen([host.native(runner), host.native(wrapper)], {}, os.path.join(work, "run_%d.log" % n)))
        end = time.time() + wait
        while time.time() < end and not os.path.exists(done):
            time.sleep(0.1)
        ending = open(done, encoding="utf-8").read().split("\n")[0] if os.path.exists(done) else None
        return round(time.time() - t0, 2), ending

    def win(action, title):
        out = host.py([host.native(win32), action, title], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("STATE ")), None)
        assert line, out[-1500:]
        return json.loads(line[len("STATE "):])

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def in_window(code):
        return expect_ok(caller.command("run", {"code": code}))["value"]

    def opens():
        seconds, ending = choose_nolgia(3)
        assert ending is None, "the first run ended: %s" % ending
        end = time.time() + 90
        while time.time() < end:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            if status == 200 and any(s["instance_id"] == env["NOLGIA_INSTANCE_ID"] for s in data["sessions"]):
                break
            time.sleep(0.5)
        else:
            raise AssertionError("no session within 90 s:\n%s" % window_log()[-1500:])
        got = win("read", "NOLGIA")
        print("  monitors %s; the window %s" % (got["monitors"], got["state"]), flush=True)
        assert got["state"]["found"] and got["state"]["visible"] and not got["state"]["iconic"], got

    if not checks.check("the NOLGIA window opens in Resolve", opens):
        server.stop()
        return

    staged = {"minimize": lambda b: b["iconic"], "offscreen": lambda b: b["on_screen_pct"] < 50,
              "mostly-off": lambda b: b["on_screen_pct"] < 50, "behind": lambda b: not b["above_resolve"],
              "read": lambda b: True}

    def case(title, action, bring_back):
        def run(before=None):
            if before is None:
                before = win(action, title)["state"]
                print("  %s %s: %s" % (title, action, before), flush=True)
            seconds, ending = bring_back()
            after = win("read", title)["state"]
            print("  then %s (%s s, %s): %s" % (bring_back.__doc__, seconds, ending, after), flush=True)
            assert ending in ("ended", "ran in the window"), "the run did not end: %s" % ending
            assert after["found"] and after["visible"] and not after["iconic"], after
            assert after["on_screen_pct"] >= 99.0, after
            assert after["above_resolve"], after
            return after
        return run

    def again():
        """NOLGIA chosen again"""
        return choose_nolgia(30)

    def in_window_hide():
        in_window("from nolgia_resolve import panel\npanel.current.win.Hide()\nresult = True")

    def hidden():
        in_window_hide()
        state = win("read", "NOLGIA")["state"]
        print("  NOLGIA hidden from code: %s" % state, flush=True)
        assert not state["visible"], state
        return case("NOLGIA", "read", again)()

    def staged_check(name, title, action, bring_back):
        """Puts the window in the state first; a case whose state could not
        be made is skipped, never passed."""
        try:
            before = win(action, title)["state"]
        except Exception as err:  # a failed setup is a failed check
            def setup_failed(err=err):
                raise err
            return checks.check(name, setup_failed)
        print("  %s %s: %s" % (title, action, before), flush=True)
        if not staged[action](before):
            return checks.skip(name, "Win32 could not put the window in that state (owner %r)" % before.get("owner"))
        checks.check(name, lambda: case(title, action, bring_back)(before))

    for name, action in (("minimized", "minimize"), ("off every screen", "offscreen"),
                         ("mostly off the screen", "mostly-off"), ("behind Resolve", "behind")):
        staged_check("NOLGIA chosen again: the window %s comes back" % name, "NOLGIA", action, again)
    checks.check("NOLGIA chosen again: the window hidden comes back", hidden)

    def grade_button():
        """the Grade button's GradeWindow.show"""
        t0 = time.time()
        in_window("from nolgia_resolve import panel\npanel.current.grade_window().show()\nresult = True")
        return round(time.time() - t0, 2), "ran in the window"

    def grade_opens():
        grade_button()
        state = win("read", "NOLGIA Grade")["state"]
        print("  NOLGIA Grade: %s" % state, flush=True)
        assert state["found"] and state["visible"], state

    if checks.check("the Grade window opens", grade_opens):
        for name, action in (("minimized", "minimize"), ("off every screen", "offscreen")):
            staged_check("Grade button: the Grade window %s comes back" % name, "NOLGIA Grade", action, grade_button)
            staged_check("NOLGIA chosen again: the Grade window %s comes back" % name, "NOLGIA Grade", action, again)

    def runs_ended():
        log = window_log()
        lines = [l for l in log.splitlines() if "NOLGIA chosen again" in l]
        print("  log: " + "\n    ".join([""] + lines), flush=True)
        assert len(lines) == len(runs) - 1, "%d runs after the first, %d log lines:\n%s" % (
            len(runs) - 1, len(lines), log[-2000:])
        assert sum(1 for l in log.splitlines() if "NOLGIA window open" in l) == 1, "a second window was made"

    checks.check("each run ended at once and made no second window", runs_ended)

    def closes():
        assert in_window("import nolgia_resolve\nresult = nolgia_resolve.close_window()") is True
        end = time.time() + 60
        while time.time() < end and not os.path.exists(os.path.join(work, "done_1.txt")):
            time.sleep(0.5)
        assert open(os.path.join(work, "done_1.txt"), encoding="utf-8").read().startswith("ended")

    checks.check("closing the window ends the first run", closes)
    for proc in runs:
        if proc.poll() is None:
            proc.kill()
    server.stop()


if __name__ == "__main__":
    sys.exit(main())
