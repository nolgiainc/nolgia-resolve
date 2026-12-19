#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof of the request line and Details (NOL-2875), in a DaVinci
Resolve Studio with its window, on Windows (or from WSL), against the mock API.

1. Builds the download into a scratch folder and runs its NOLGIA.py inside
   Resolve the way Workspace > Scripts > NOLGIA does (Fusion's RunScript, as
   tests/inapp_resolve.py does). Nothing is installed. A throwaway project
   ("TEST NOLGIA requests <time>"; earlier runs' leftovers with that name
   start are deleted first) is made and opened, and deleted at the end.
2. The kit reads the window through probe files the in-app script runs on
   the window's own thread (the controller's event queue), not through
   `run` commands: a command would be a request of its own and change what
   the line shows.
3. A chat turn sent from the window's box, during which NOLGIA Agent (the
   mock, as the caller NOLGIA Agent) sends three commands: the line is read
   after each step and once the reply is in; Details must be hidden, then
   shown with the three steps under the request. A fourth command from
   NOLGIA Agent fails: the line must say failed. A Grade window click with no
   timeline fails: the line must say so with the way forward. The NOLGIA
   window is photographed at each state.
4. Closes the window, deletes the throwaway project and quits the Resolve it
   started.

It starts DaVinci Resolve itself (with its window) unless --use-running, and
refuses to start when Windows has less than 10000 MB free or a Resolve is
already running. External scripting must be set to Local.

    python3 tests/requests_resolve.py --out <folder for the photographs and numbers>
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

import e2e_resolve as e2e  # noqa: E402
import inapp_resolve as inapp  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer, expect_ok  # noqa: E402

TOKEN = "requests-token"
PREFIX = "TEST NOLGIA requests "
MIN_FREE_MB = 10000
AGENT = {"X-Nolgia-Surface": "hermes"}  # the mock takes such a caller as NOLGIA Agent

# inapp_resolve.WRAPPER, plus a thread that runs the kit's probe files on the
# window's thread and writes what they set as `result` next to them.
WRAPPER = r'''
import json, os, sys, threading, time, traceback
_probes = %(probes)r


def _probe_loop():
    seen = set()
    while True:
        time.sleep(0.2)
        mod = sys.modules.get("nolgia_resolve.panel")
        w = getattr(mod, "current", None) if mod is not None else None
        if w is None:
            continue
        try:
            names = sorted(n for n in os.listdir(_probes) if n.endswith(".py") and n not in seen)
        except OSError:
            continue
        for name in names:
            seen.add(name)
            path = os.path.join(_probes, name)
            with open(path, encoding="utf-8") as handle:
                code = handle.read()

            def job(code=code, out=path[:-3] + ".json", w=w, mod=mod):
                ns = {"w": w, "panel": mod, "result": None}
                try:
                    exec(code, ns)
                    data = {"ok": True, "result": ns.get("result")}
                except BaseException:
                    data = {"ok": False, "error": traceback.format_exc()}
                with open(out + ".tmp", "w", encoding="utf-8") as handle:
                    json.dump(data, handle, default=str)
                os.replace(out + ".tmp", out)

            w.controller.events.put(job)


threading.Thread(target=_probe_loop, name="kit-probes", daemon=True).start()
''' + inapp.WRAPPER

# What the window shows now: the request line (its Label and progress.py's
# words), Details, and the requests progress.py holds.
LINE = r'''
it = w.items
line = w.controller.progress.line()
result = {"label": str(it["Request"].Text or ""), "label_hidden": bool(it["Request"].Hidden),
          "line": line, "details_hidden": bool(it["Details"].Hidden),
          "details_button": str(it["DetailsButton"].Text or ""),
          "requests": w.controller.progress.details(), "chat_busy": w.controller.chat.busy}
'''

# The Details tree as Resolve's UIManager holds it (read back where it can be).
TREE = r'''
tree = w.items["Details"]
out = {"rows": []}
try:
    for i in range(int(tree.TopLevelItemCount())):
        top = tree.TopLevelItem(i)
        row = {"text": [str(top.Text[c] or "") for c in range(4)], "children": []}
        try:
            for j in range(int(top.ChildCount())):
                child = top.Child(j)
                row["children"].append([str(child.Text[c] or "") for c in range(4)])
        except Exception as err:
            row["children_error"] = repr(err)
        out["rows"].append(row)
except Exception as err:
    out["error"] = repr(err)
result = out
'''

# Runs in ResolvePython: photographs a window by its title (PrintWindow, as
# the NOL-2859 kit does).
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
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-requests-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = Checks()
    numbers = {"photos": {}}
    plugin = os.path.join(work, "plugin")
    with zipfile.ZipFile(e2e.build.build(os.path.join(work, "dist"))) as archive:
        archive.extractall(plugin)
    script = next(os.path.join(root, "NOLGIA.py") for root, _d, files in os.walk(plugin) if "NOLGIA.py" in files)
    project = PREFIX + stamp
    probes = os.path.join(work, "probes")
    os.makedirs(probes)
    state = {"since": time.strftime("%Y%m%d%H%M%S"), "proc": None, "probe": 0}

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
        probe = {}
        while time.time() < end:
            probe = projects("probe")
            if probe.get("ok"):
                break
            time.sleep(3)
        assert probe.get("ok"), "Resolve did not answer scripts in 240 s"
        time.sleep(3)
        title = main_window_title()
        numbers["resolve"] = probe.get("version")
        print("  %s, open project %r, window %r" % (probe["version"], probe["project"], title), flush=True)
        assert "Software Update" not in title, "Resolve shows its Software Update box"

    if not checks.check("start DaVinci Resolve with its window", start):
        return finish(checks, work, opts, started, numbers, state, host, projects, project)

    def throwaway():
        res = projects("open", project)
        assert res.get("ok"), res
        print("  opened %s (earlier leftovers deleted: %s)" % (project, res.get("deleted_before")), flush=True)

    if not checks.check("a throwaway project", throwaway):
        return finish(checks, work, opts, started, numbers, state, host, projects, project)

    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10).start()
    caller = Caller(server.root_url, TOKEN)
    config = os.path.join(work, "config")
    env = {"NOLGIA_TOKEN": TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_ASK_BEFORE_RUN": "0", "NOLGIA_INSTANCE_ID": "requests-" + stamp}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    wrapper, done = os.path.join(work, "run_1.py"), os.path.join(work, "done_1.txt")
    with open(wrapper, "w", encoding="utf-8") as handle:
        handle.write(WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done),
                                "probes": host.native(probes)})
    capture_py = os.path.join(work, "capture.py")
    with open(capture_py, "w", encoding="utf-8") as handle:
        handle.write(CAPTURE)
    state["run"] = None

    def probe(code, limit=60):
        state["probe"] += 1
        name = "%04d" % state["probe"]
        tmp = os.path.join(probes, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(code)
        os.replace(tmp, os.path.join(probes, name + ".py"))
        out = os.path.join(probes, name + ".json")
        end = time.time() + limit
        while time.time() < end:
            if os.path.exists(out):
                with open(out, encoding="utf-8") as handle:
                    data = json.load(handle)
                assert data["ok"], data.get("error")
                return data["result"]
            time.sleep(0.2)
        raise AssertionError("probe %s got no answer in %d s" % (name, limit))

    def shown():
        return probe(LINE)

    def wait_shown(predicate, what, limit=60):
        end = time.time() + limit
        got = None
        while time.time() < end:
            got = shown()
            if predicate(got):
                return got
            time.sleep(0.3)
        raise AssertionError("the window did not show %s: %s" % (what, json.dumps(got)[:1500]))

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def photograph(name, title="NOLGIA"):
        bmp = os.path.join(work, name + ".bmp")
        out = host.py([host.native(capture_py), title, host.native(bmp)], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("CAPTURE ")), None)
        assert line and json.loads(line[8:]).get("found"), out[-800:]
        from nolgia_resolve import still
        png = os.path.join(work, name + ".png")
        still.write_png(still.read_image(bmp), png)
        os.remove(bmp)
        numbers["photos"][name] = png
        return png

    def opens():
        state["run"] = host.py_popen([host.native(runner), host.native(wrapper)], {}, os.path.join(work, "run_1.log"))
        end = time.time() + 90
        while time.time() < end:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            if status == 200 and any(s["instance_id"] == env["NOLGIA_INSTANCE_ID"] for s in data["sessions"]):
                break
            time.sleep(0.5)
        else:
            raise AssertionError("no session within 90 s:\n%s" % window_log()[-1500:])
        first = wait_shown(lambda s: not s["chat_busy"], "the window ready")
        numbers["before_any_request"] = {k: first[k] for k in ("label_hidden", "details_hidden", "details_button")}
        assert first["label_hidden"] and first["line"] is None, first
        assert first["details_hidden"] and first["details_button"] == "Show details", first

    if not checks.check("the NOLGIA window opens in Resolve: no request line yet, Details hidden", opens):
        server.stop()
        return finish(checks, work, opts, started, numbers, state, host, projects, project)

    def chat_turn():
        t0 = time.time()
        probe("w._put_in_box(%r)\nw._send_from_box()\nresult = True" % "Read the project and count its timelines.")
        got = wait_shown(lambda s: s["line"] and s["line"]["state"] == "working" and s["chat_busy"], "working")
        seen = [got["line"]["text"]]
        assert not got["label_hidden"] and "Working</b>" in got["label"], got
        photograph("1-working")
        # Three commands that work in a new project (save would not: a project
        # never saved asks for a name in a Save dialog, so NOLGIA refuses it).
        commands = [("info", {}), ("run", {"code": "result = project.GetName()"}),
                    ("run", {"code": "result = project.GetTimelineCount()"})]
        for kind, args in commands:
            command_id = caller.enqueue(kind, args, headers=AGENT)
            res = caller.wait(command_id, 120)
            assert res["status"] == "succeeded", res
            got = wait_shown(lambda s: s["line"] and "done" in s["line"]["text"], "a step done")
            seen.append(got["line"]["text"])
        status, reply = caller.http("POST", "/mock/agent/reply", {"content": "I read the project and counted "
                                                                             "its timelines: it has none yet."}, auth=False)
        assert status == 200, reply
        got = wait_shown(lambda s: s["line"] and s["line"]["state"] == "finished", "finished")
        seen.append(got["line"]["text"])
        numbers["chat_turn"] = {"lines": seen, "label": got["label"], "seconds": round(time.time() - t0, 1),
                                "details_hidden": got["details_hidden"]}
        for line in seen:
            print("  %s" % line, flush=True)
        assert "Finished</b>" in got["label"] and "I read the project" in got["label"], got
        assert got["details_hidden"], "Details shows by itself"
        steps = got["requests"][0]["steps"]
        assert [s["kind"] for s in steps] == ["info", "run", "run"], got["requests"]
        photograph("2-finished")

    checks.check("a chat turn with three commands: one line from working to finished, Details hidden", chat_turn)

    def details():
        probe("w.show_details(True)\nresult = True")
        got = shown()
        assert not got["details_hidden"] and got["details_button"] == "Hide details", got
        tree = probe(TREE)
        numbers["details_tree"] = tree
        print("  Details: %s" % json.dumps(tree)[:600], flush=True)
        if "error" not in tree:
            assert len(tree["rows"]) == 1, tree
            assert tree["rows"][0]["text"][2] == "Finished", tree
            assert [c[1] for c in tree["rows"][0]["children"]] == ["info", "run", "run"], tree
            assert [c[2] for c in tree["rows"][0]["children"]] == ["Done"] * 3, tree
        photograph("3-details")

    checks.check("Details shown: the request with its three steps under it", details)

    def failing():
        command_id = caller.enqueue("run", {"code": "raise RuntimeError('no clip under the playhead')"}, headers=AGENT)
        res = caller.wait(command_id, 120)
        assert res["status"] == "failed", res
        got = wait_shown(lambda s: s["line"] and s["line"]["state"] == "failed", "failed")
        numbers["failing_command"] = {"line": got["line"]["text"], "label": got["label"]}
        print("  %s" % got["line"]["text"], flush=True)
        assert "Failed</b>" in got["label"] and "no clip under the playhead" in got["label"], got
        photograph("4-failed")

    checks.check("a failing command from NOLGIA Agent: the line says failed", failing)

    def grade_click():
        probe("gw = w.grade_window()\ngw.show()\ngw._run('apply')\ngw.hide()\nresult = True", limit=120)
        got = wait_shown(lambda s: s["line"] and s["line"]["title"].startswith("Grade window"), "the grade click")
        numbers["grade_click"] = {"line": got["line"]["text"], "state": got["line"]["state"]}
        print("  %s" % got["line"]["text"], flush=True)
        assert got["line"]["state"] in ("failed", "finished"), got
        if got["line"]["state"] == "failed":
            assert "Try again from the Grade window" in got["line"]["text"], got
        photograph("5-grade-click")

    checks.check("a Grade window click is a request of its own", grade_click)

    def closes():
        probe("import nolgia_resolve\nresult = nolgia_resolve.close_window()")
        end = time.time() + 60
        while time.time() < end and not os.path.exists(done):
            time.sleep(0.5)
        assert os.path.exists(done) and open(done, encoding="utf-8").read().startswith("ended")

    checks.check("close the NOLGIA window", closes)
    log = window_log()
    numbers["log_bugs"] = [l for l in log.splitlines() if "hit a bug" in l or "Could not note" in l][-8:]
    if state["run"] is not None and state["run"].poll() is None:
        state["run"].kill()
    server.stop()

    def no_bug():
        assert not numbers["log_bugs"], numbers["log_bugs"]

    checks.check("the window logged no bug", no_bug)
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
    if opts.out:
        os.makedirs(opts.out, exist_ok=True)
        for name, path in list(numbers["photos"].items()):
            if os.path.isfile(path):
                shutil.copy(path, opts.out)
                numbers["photos"][name] = os.path.join(opts.out, os.path.basename(path))
        with open(os.path.join(opts.out, "numbers.json"), "w") as handle:
            json.dump(numbers, handle, indent=1)
    print("NUMBERS " + json.dumps(numbers)[:4000], flush=True)
    return e2e.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
