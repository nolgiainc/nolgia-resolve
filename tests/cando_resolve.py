#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof of What NOLGIA can do here (NOL-2867), in a DaVinci Resolve
Studio with its window, on Windows (or from WSL), against the mock API.

1. Builds the download into a scratch folder and runs its NOLGIA.py inside
   Resolve the way Workspace > Scripts > NOLGIA does (as
   tests/requests_resolve.py does, with its probe files). Nothing is
   installed. A throwaway project ("TEST NOLGIA cando <time>"; earlier runs'
   leftovers with that name start are deleted first) is made and opened, and
   deleted at the end. NOLGIA_LUT_DIR points at a scratch folder, so Add looks
   to the LUT menu writes there and never into Resolve's own LUT folder.
2. Reads the area (its title, buttons, note and what is hidden), and
   photographs the NOLGIA window (that window only).
3. Clicks each button the way its Clicked handler does (Panel.can_do, on the
   window's own thread), and checks it opened or ran what it says: NOLGIA
   Grade on screen, every look written for the LUT list, each request in the
   chat box and nothing sent.
4. Hide and Show. Then the window at its minimum size (MIN_WIDTH,
   MIN_HEIGHT) in the states that show the most at once: a chat with a
   question's answers and a request waiting, and the first look with a notice;
   each photographed with the list shown and hidden.
5. Closes the window, deletes the throwaway project and quits the Resolve it
   started.

It starts DaVinci Resolve itself (with its window) unless --use-running, and
refuses to start when Windows has less than 10000 MB free or a Resolve is
already running. External scripting must be set to Local.

    python3 tests/cando_resolve.py --out <folder for the photographs and numbers>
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
import requests_resolve as rr  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer  # noqa: E402

TOKEN = "cando-token"
PREFIX = "TEST NOLGIA cando "
AGENT = rr.AGENT

# What the window shows of the area and around it.
AREA = r'''
from nolgia_resolve import cando
it = w.items
ids = ["CanTitle", "CanToggle", "CanNote", "Grade", "ChatTitle", "Box", "Thread", "Option0", "Option1", "Waiting",
       "Request", "ChatNotice", "ChatAction", "ChatIntro", "Example0"] + [e.id for e in cando.ENTRIES]
result = {"hidden": dict((i, bool(it[i].Hidden)) for i in ids),
          "text": dict((i, str(it[i].Text or "")) for i in ["CanTitle", "CanToggle", "CanNote"] + [e.id for e in cando.ENTRIES]),
          "box": str(it["Box"].PlainText or ""), "setting": w.can_do_shown(),
          "geometry": [float(v) for v in (lambda g: list(g.values()) if isinstance(g, dict) else list(g))(w.win.GetGeometry())],
          "chat_busy": w.controller.chat.busy, "signed_in": w.controller.signed_in,
          "grade_open": w.gradewin is not None and w.gradewin.win is not None,
          "grade_status": str(w.gradewin.items["GradeStatus"].Text or "") if w.gradewin is not None and w.gradewin.win is not None else None}
'''

# Runs in ResolvePython: whether a window with this title is on screen (Win32), read only.
VISIBLE = r'''
import ctypes, json, sys
u = ctypes.windll.user32
h = u.FindWindowW(None, sys.argv[1])
print("VISIBLE " + json.dumps({"found": bool(h), "visible": bool(h) and bool(u.IsWindowVisible(h)),
                               "minimized": bool(h) and bool(u.IsIconic(h))}))
'''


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
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-cando-" + stamp)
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
    luts = os.path.join(work, "luts")
    os.makedirs(luts)
    state = {"since": time.strftime("%Y%m%d%H%M%S"), "proc": None, "probe": 0}

    def projects(action, name="-"):
        path = os.path.join(work, "projects.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(rr.PROJECTS)
        out = host.py([host.native(path), action, name, PREFIX], timeout=180).stdout
        line = next((l for l in out.splitlines() if l.startswith("PROJECTS ")), None)
        return json.loads(line[len("PROJECTS "):]) if line else {"ok": False, "error": out[-1500:]}

    def start():
        if opts.use_running:
            assert projects("probe").get("ok"), "no Resolve answers scripts"
            return
        free = rr.windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        assert free >= rr.MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not rr.resolve_processes(), "a DaVinci Resolve is already running: %s" % rr.resolve_processes()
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
        title = rr.main_window_title()
        numbers["resolve"] = probe.get("version")
        print("  %s, open project %r, window %r" % (probe["version"], probe["project"], title), flush=True)
        assert "Software Update" not in title, "Resolve shows its Software Update box"

    if not checks.check("start DaVinci Resolve with its window", start):
        return rr.finish(checks, work, opts, started, numbers, state, host, projects, project)

    def throwaway():
        res = projects("open", project)
        assert res.get("ok"), res
        print("  opened %s (earlier leftovers deleted: %s)" % (project, res.get("deleted_before")), flush=True)

    if not checks.check("a throwaway project", throwaway):
        return rr.finish(checks, work, opts, started, numbers, state, host, projects, project)

    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10).start()
    caller = Caller(server.root_url, TOKEN)
    config = os.path.join(work, "config")
    env = {"NOLGIA_TOKEN": TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_ASK_BEFORE_RUN": "0", "NOLGIA_INSTANCE_ID": "cando-" + stamp, "NOLGIA_LUT_DIR": host.native(luts)}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    wrapper, done = os.path.join(work, "run_1.py"), os.path.join(work, "done_1.txt")
    with open(wrapper, "w", encoding="utf-8") as handle:
        handle.write(rr.WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done),
                                   "probes": host.native(probes)})
    capture_py = os.path.join(work, "capture.py")
    with open(capture_py, "w", encoding="utf-8") as handle:
        handle.write(rr.CAPTURE)
    visible_py = os.path.join(work, "visible.py")
    with open(visible_py, "w", encoding="utf-8") as handle:
        handle.write(VISIBLE)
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

    def area():
        return probe(AREA)

    def wait_area(predicate, what, limit=60):
        end = time.time() + limit
        got = None
        while time.time() < end:
            got = area()
            if predicate(got):
                return got
            time.sleep(0.3)
        raise AssertionError("the window did not show %s: %s" % (what, json.dumps(got)[:1500]))

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def on_screen(title):
        out = host.py([host.native(visible_py), title], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("VISIBLE ")), None)
        assert line, out[-800:]
        return json.loads(line[len("VISIBLE "):])

    def photograph(name, title="NOLGIA"):
        bmp = os.path.join(work, name + ".bmp")
        out = host.py([host.native(capture_py), title, host.native(bmp)], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("CAPTURE ")), None)
        assert line and json.loads(line[8:]).get("found"), out[-800:]
        numbers.setdefault("rects", {})[name] = json.loads(line[8:]).get("rect")
        from nolgia_resolve import still
        png = os.path.join(work, name + ".png")
        still.write_png(still.read_image(bmp), png)
        os.remove(bmp)
        numbers["photos"][name] = png
        return png

    def agent_submits():
        status, data = caller.http("GET", "/mock/state", auth=False)
        assert status == 200, data
        return data.get("agent_submits") or []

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
        got = wait_area(lambda s: s["signed_in"] and not s["chat_busy"] and not s["hidden"]["Box"], "the window ready")
        numbers["area_at_start"] = got
        hidden = got["hidden"]
        assert got["text"]["CanTitle"] == "What NOLGIA can do here", got["text"]
        assert got["text"]["CanToggle"] == "Hide" and got["setting"] is True, got
        for i in ("CanTitle", "CanToggle", "CanNote", "CanGrade", "CanLutMenu", "CanBringIn", "CanSendOut",
                  "CanProject", "CanCards"):
            assert not hidden[i], "%s is hidden" % i
        assert hidden["Grade"], "Grade beside the chat shows while the list does"
        assert hidden["ChatIntro"] and hidden["Example0"], "the list's requests stand in for the chat's examples"
        assert "LUT > NOLGIA Grade > Looks" in got["text"]["CanNote"], got["text"]
        assert not hidden["ChatTitle"] and not hidden["Box"], "the chat is where it was"
        photograph("1-area")

    if not checks.check("the NOLGIA window opens with What NOLGIA can do here above the chat", opens):
        server.stop()
        return rr.finish(checks, work, opts, started, numbers, state, host, projects, project)

    def grade_entry():
        probe("w.can_do('CanGrade')\nresult = True", limit=120)
        got = wait_area(lambda s: s["grade_open"], "NOLGIA Grade open")
        seen = on_screen("NOLGIA Grade")
        numbers["grade_entry"] = {"window": seen, "status": got["grade_status"]}
        print("  NOLGIA Grade on screen: %s" % seen, flush=True)
        assert seen["visible"] and not seen["minimized"], seen
        probe("w.gradewin.hide()\nresult = True")

    checks.check("Grade: looks and correction opens NOLGIA Grade", grade_entry)

    def lut_menu_entry():
        t0 = time.time()
        probe("w.can_do('CanLutMenu')\nresult = True", limit=240)
        got = area()
        seconds = round(time.time() - t0, 1)
        seen = on_screen("NOLGIA Grade")
        cubes = []
        for root, _dirs, files in os.walk(os.path.join(luts, "NOLGIA Grade", "Looks")):
            cubes += [f for f in files if f.endswith(".cube")]
        dctls = []
        for root, _dirs, files in os.walk(os.path.join(luts, "NOLGIA Grade", "Looks")):
            dctls += [f for f in files if f.endswith(".dctl")]
        numbers["lut_menu_entry"] = {"status": got["grade_status"], "cubes": len(cubes), "strength_dctls": len(dctls),
                                     "seconds": seconds, "window": seen}
        print("  %s (%d cubes, %d strength DCTLs, %.1f s)" % (got["grade_status"], len(cubes), len(dctls), seconds),
              flush=True)
        from nolgia_resolve.grading import library, looks
        count = len(looks.LOOKS)
        assert got["grade_status"].startswith("Added %d looks" % count), got["grade_status"]
        assert len(cubes) == count and len(dctls) == count * len(library.STRENGTH_STEPS), (len(cubes), len(dctls))
        assert seen["visible"], seen
        log = window_log()
        assert "What NOLGIA can do here: Add looks to the LUT menu: Added %d looks" % count in log, log[-1500:]
        probe("w.gradewin.hide()\nresult = True")

    checks.check("Add looks to the LUT menu writes every look for the LUT list", lut_menu_entry)

    def requests():
        from nolgia_resolve import cando
        seen = {}
        for entry in [e for e in cando.ENTRIES if e.kind == cando.REQUEST]:
            probe("w.can_do(%r)\nresult = True" % entry.id)
            got = area()
            seen[entry.id] = got["box"]
            assert got["box"] == entry.text, (entry.id, got["box"])
        time.sleep(1.0)
        submits = agent_submits()
        numbers["request_entries"] = {"box": seen, "agent_submits": len(submits)}
        assert not submits, "something was sent: %s" % submits
        probe("w._set_box('')\nresult = True")

    checks.check("each request button puts its request in the box and sends nothing", requests)

    def hide_and_show():
        probe("w.show_can_do(False)\nw.refresh(force=True)\nresult = True")
        got = area()
        hidden = got["hidden"]
        numbers["hidden_area"] = {"toggle": got["text"]["CanToggle"], "hidden": hidden}
        assert got["text"]["CanToggle"] == "Show", got["text"]
        for i in ("CanNote", "CanGrade", "CanLutMenu", "CanBringIn", "CanSendOut", "CanProject", "CanCards"):
            assert hidden[i], "%s still shows" % i
        assert not hidden["Grade"] and not hidden["CanTitle"], hidden
        photograph("2-hidden")
        probe("w.show_can_do(True)\nw.refresh(force=True)\nresult = True")
        got = area()
        assert got["text"]["CanToggle"] == "Hide" and not got["hidden"]["CanGrade"] and got["hidden"]["Grade"], got

    checks.check("Hide and Show", hide_and_show)

    from nolgia_resolve import panel as panel_module

    def to_minimum():
        """The window resized to MIN_WIDTH x MIN_HEIGHT; what it is after (Qt keeps it taller when what it shows
        needs more)."""
        probe("w.win.Resize([%d, %d])\nw._relayout()\nresult = True" % (panel_module.MIN_WIDTH, panel_module.MIN_HEIGHT))
        time.sleep(0.7)
        return area()["geometry"]

    def at_minimum():
        numbers["minimum_geometry"] = to_minimum()
        print("  window geometry at its minimum: %s" % numbers["minimum_geometry"], flush=True)
        # A chat with a question's answers and a request waiting.
        probe("w._put_in_box(%r)\nw._send_from_box()\nresult = True" % "Make an abstract piece")
        wait_area(lambda s: s["chat_busy"], "the turn working")
        status, reply = caller.http("POST", "/mock/agent/reply", {"content": "Where should it go?", "question": {
            "text": "Where should it go?", "options": [{"label": "In DaVinci Resolve", "description": ""},
                                                      {"label": "A new image on NOLGIA", "description": ""}]}},
                                    auth=False)
        assert status == 200, reply
        wait_area(lambda s: not s["hidden"]["Option0"], "the answer buttons")
        probe("w.controller.set_setting('ask_before_run', True)\nresult = True")
        command_id = caller.enqueue("run", {"code": "result = 1"}, headers=AGENT)
        got = wait_area(lambda s: not s["hidden"]["Waiting"], "a request waiting")
        for i in ("CanBringIn", "CanSendOut", "CanProject", "CanCards"):
            assert got["hidden"][i], "%s shows with a conversation under way" % i
        assert not got["hidden"]["CanGrade"] and not got["hidden"]["CanNote"], got["hidden"]
        shown_at = to_minimum()
        numbers["question_and_request"] = {"geometry": shown_at, "hidden": got["hidden"]}
        print("  a question and a request waiting, the list shown: %s" % shown_at, flush=True)
        photograph("3-minimum-question-request")
        probe("w.show_can_do(False)\nw.refresh(force=True)\nresult = True")
        hidden_at = to_minimum()
        numbers["question_and_request_hidden"] = {"geometry": hidden_at}
        print("  the same, the list hidden: %s" % hidden_at, flush=True)
        photograph("4-minimum-question-request-hidden")
        probe("w.show_can_do(True)\nw.refresh(force=True)\nresult = True")
        probe("w.controller.executor.deny(%r)\nw._close_request()\nw.controller.set_setting('ask_before_run', False)\n"
              "result = True" % command_id)
        res = caller.wait(command_id, 60)
        numbers["denied_request"] = res.get("status")

    checks.check("at its minimum size with a question and a request waiting", at_minimum)

    def first_look_with_notice():
        probe("w.controller.chat.new_chat()\nw.controller.set_setting('allow_agent', False)\nw.refresh(force=True)\n"
              "result = True")
        got = wait_area(lambda s: not s["hidden"]["ChatNotice"] and not s["hidden"]["CanBringIn"], "the notice")
        assert got["hidden"]["ChatIntro"] and got["hidden"]["Example0"], got["hidden"]
        shown_at = to_minimum()
        numbers["first_look_with_notice"] = {"geometry": shown_at, "hidden": got["hidden"]}
        print("  the first look with a notice, the list shown: %s" % shown_at, flush=True)
        photograph("5-minimum-first-look-notice")
        probe("w.show_can_do(False)\nw.refresh(force=True)\nresult = True")
        got = area()
        assert not got["hidden"]["ChatIntro"] and not got["hidden"]["Example0"], got["hidden"]
        hidden_at = to_minimum()
        numbers["first_look_with_notice_hidden"] = {"geometry": hidden_at}
        print("  the same, the list hidden: %s" % hidden_at, flush=True)
        photograph("6-minimum-first-look-notice-hidden")
        probe("w.show_can_do(True)\nw.controller.set_setting('allow_agent', True)\nw.refresh(force=True)\n"
              "result = True")

    checks.check("at its minimum size: the first look with a notice", first_look_with_notice)

    def closes():
        probe("import nolgia_resolve\nresult = nolgia_resolve.close_window()")
        end = time.time() + 60
        while time.time() < end and not os.path.exists(done):
            time.sleep(0.5)
        assert os.path.exists(done) and open(done, encoding="utf-8").read().startswith("ended")

    checks.check("close the NOLGIA window", closes)
    log = window_log()
    numbers["log_bugs"] = [l for l in log.splitlines() if "hit a bug" in l or "Could not note" in l][-8:]
    numbers["log_can_do"] = [l for l in log.splitlines() if "What NOLGIA can do here" in l]
    if state["run"] is not None and state["run"].poll() is None:
        state["run"].kill()
    server.stop()

    def no_bug():
        assert not numbers["log_bugs"], numbers["log_bugs"]

    checks.check("the window logged no bug", no_bug)
    return rr.finish(checks, work, opts, started, numbers, state, host, projects, project)


if __name__ == "__main__":
    sys.exit(main())
