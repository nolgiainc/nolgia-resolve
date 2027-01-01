#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof that every error in the NOLGIA window shows a way forward
(NOL-2291), in a DaVinci Resolve Studio with its window, on Windows (or from
WSL), against the mock API. The six steps of the pull request's "To look at
in Resolve", in the design pass's places (NOL-2876):

1. Offline at Sign in: "Could not reach NOLGIA to sign in (this computer is
   not online)." under Not signed in, and Sign in still there. The system's
   own error is in nolgia.log and not in the window.
2. The chat that did not load: a remembered chat, the window opened again
   offline. The note above the box says the chat did not load, with Try
   again; back online, Try again reads the chat and the note goes.
3. A reply that cannot be read: offline while NOLGIA Agent works on a reply.
   The note says the reply shows once the connection is back, no button;
   back online, the reply shows and the note goes by itself.
4. An ended sign-in found on opening: a changed token in settings.json. The
   top line says Failed with the sentence and Sign in; after signing in
   again, Connected, Ask before running code still on, the same chat. Then
   two cases the request line made: a reply under way when the sign-in
   ends goes on after signing in again, and a message on its way when it
   ends says so and comes back in the box.
5. A sign-in that ran out: token_expires_at set to 1 in settings.json.
6. The look: the window at its smallest width (MIN_WIDTH), photographed in
   every state, with what it shows and which buttons read back each time.

How it does it, with nothing installed and no credits: the kit builds the
download into a scratch folder and runs its NOLGIA.py inside Resolve as
tests/requests_resolve.py does (Fusion's RunScript, probe files run on the
window's thread, a throwaway project "TEST NOLGIA way forward <time>"). The
sign in is the mock's device flow (approved by the mock itself); the sign in
page is never opened in a browser. "Network off" is a flag file: while it is
there, every name lookup in the window's program fails as it does on
Windows with no network ("[Errno 11001] getaddrinfo failed"); the computer's
own network is not touched.

It starts DaVinci Resolve itself (with its window) unless --use-running, and
refuses to start when Windows has less than 10000 MB free, a Resolve is
already running, or Resolve shows its Software Update box (never clicked).
External scripting must be set to Local.

    python3 tests/wayforward_resolve.py --out <folder for the photographs and numbers>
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
import requests_resolve as rq  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer  # noqa: E402

TOKEN = "wayforward-token"
PREFIX = "TEST NOLGIA way forward "
MIN_FREE_MB = 10000

# Before the probe loop and the in-app run (requests_resolve.WRAPPER): while
# the flag file is there, a name lookup in this program fails as Windows
# fails it with no network.
OFFLINE = r'''
import os as _kit_os, socket as _kit_socket
_kit_offline = %(offline)r
_kit_getaddrinfo = _kit_socket.getaddrinfo
def _kit_lookup(*args, **kwargs):
    if _kit_os.path.exists(_kit_offline):
        raise _kit_socket.gaierror(11001, "getaddrinfo failed")
    return _kit_getaddrinfo(*args, **kwargs)
_kit_socket.getaddrinfo = _kit_lookup
'''
WRAPPER = OFFLINE + rq.WRAPPER

# What the window shows now, read on its own thread.
STATE = r'''
from nolgia_resolve import panel as P
it = w.items
ctl = w.controller
def shown(i):
    try:
        return not bool(it[i].Hidden)
    except Exception:
        return None
sign, word, detail, tip = P.connection(ctl)
try:
    g = w.win.GetGeometry()
    geometry = [float(v) for v in (list(g.values()) if isinstance(g, dict) else list(g))]
except Exception as err:
    geometry = repr(err)
buttons = ["SignIn", "OpenPage", "CancelSignIn", "Pause", "Settings", "SignOut", "NewChat", "Option0", "Option1",
           "Option2", "Option3", "Stop", "Review", "ChatAction", "OpenWeb", "Send", "DetailsButton"]
view = ctl.chat.view()
result = {"sign": sign, "word": word, "detail": detail, "status_label": str(it["Status"].Text or ""),
          "status_shown": shown("Status"), "connection_label": str(it["Connection"].Text or ""),
          "note": str(it["ChatNotice"].Text or ""), "note_shown": shown("ChatNotice"),
          "action": str(it["ChatAction"].Text or ""), "action_shown": shown("ChatAction"),
          "thread": str(it["Thread"].PlainText or ""), "box": str(it["Box"].PlainText or ""),
          "box_shown": shown("Box"), "line": ctl.progress.line(), "request_shown": shown("Request"),
          "buttons": [b for b in buttons if shown(b)], "geometry": geometry,
          "worker": ctl.worker.state if ctl.worker is not None else None, "connected": ctl.connected,
          "signed_in": ctl.signed_in, "ask_before_run": bool(ctl.setting("ask_before_run")),
          "ask_checked": bool(it["AskBeforeRun"].Checked), "pause": str(it["Pause"].Text or ""),
          "loaded": view["loaded"], "busy": ctl.chat.busy, "opened": list(getattr(ctl, "_kit_opened", []))}
'''

# The sign in page goes to a list, never to a browser; then the Sign in button's own call.
SIGN_IN = r'''
ctl = w.controller
ctl._kit_opened = getattr(ctl, "_kit_opened", [])
ctl.open_url = ctl._kit_opened.append
ctl.sign_in()
result = True
'''

SMALLEST = "from nolgia_resolve import panel as P\nw.win.Resize([P.MIN_WIDTH, P.MIN_HEIGHT])\nw._relayout()\nresult = True"
SEND = "w._put_in_box(%r)\nw._send_from_box()\nresult = True"
TRY_AGAIN = "w._on_chat_action(None)\nresult = True"  # the ChatAction button's handler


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
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-wayforward-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = Checks()
    numbers = {"photos": {}, "states": {}}
    plugin = os.path.join(work, "plugin")
    with zipfile.ZipFile(e2e.build.build(os.path.join(work, "dist"))) as archive:
        archive.extractall(plugin)
    script = next(os.path.join(root, "NOLGIA.py") for root, _d, files in os.walk(plugin) if "NOLGIA.py" in files)
    project = PREFIX + stamp
    offline_flag = os.path.join(work, "offline")
    config = os.path.join(work, "config")
    settings_path = os.path.join(config, "settings.json")
    state = {"since": time.strftime("%Y%m%d%H%M%S"), "proc": None, "probe": 0, "run": 0, "procs": []}

    def projects(action, name="-"):
        path = os.path.join(work, "projects.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(rq.PROJECTS)
        out = host.py([host.native(path), action, name, PREFIX], timeout=180).stdout
        line = next((l for l in out.splitlines() if l.startswith("PROJECTS ")), None)
        return json.loads(line[len("PROJECTS "):]) if line else {"ok": False, "error": out[-1500:]}

    def start():
        if opts.use_running:
            assert projects("probe").get("ok"), "no Resolve answers scripts"
            return
        free = rq.windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        print("  Windows has %d MB free" % free, flush=True)
        assert free >= MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not rq.resolve_processes(), "a DaVinci Resolve is already running: %s" % rq.resolve_processes()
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
        title = rq.main_window_title()
        numbers["resolve"] = probe.get("version")
        numbers["resolve_window_title"] = title
        print("  %s, open project %r, window %r" % (probe["version"], probe["project"], title), flush=True)
        assert "Software Update" not in title, "Resolve shows its Software Update box (not clicked)"

    if not checks.check("start DaVinci Resolve with its window", start):
        return rq.finish(checks, work, opts, started, numbers, state, host, projects, project)

    def throwaway():
        res = projects("open", project)
        assert res.get("ok"), res
        print("  opened %s (earlier leftovers deleted: %s)" % (project, res.get("deleted_before")), flush=True)

    if not checks.check("a throwaway project", throwaway):
        return rq.finish(checks, work, opts, started, numbers, state, host, projects, project)

    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10, device_interval=1, auto_approve_after=1).start()
    caller = Caller(server.root_url, TOKEN)
    env = {"NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_INSTANCE_ID": "wayforward-" + stamp}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    capture_py = os.path.join(work, "capture.py")
    with open(capture_py, "w", encoding="utf-8") as handle:
        handle.write(rq.CAPTURE)

    def network(on):
        if on and os.path.exists(offline_flag):
            os.remove(offline_flag)
        elif not on:
            open(offline_flag, "w").close()

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def open_window():
        """Run the built NOLGIA.py in Resolve (a new program each time, with its own probe folder)."""
        state["run"] += 1
        n = state["run"]
        state["probes"] = os.path.join(work, "probes_%d" % n)
        os.makedirs(state["probes"])
        wrapper, done = os.path.join(work, "run_%d.py" % n), os.path.join(work, "done_%d.txt" % n)
        state["done"] = done
        with open(wrapper, "w", encoding="utf-8") as handle:
            handle.write(WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done),
                                    "probes": host.native(state["probes"]), "offline": host.native(offline_flag)})
        state["procs"].append(host.py_popen([host.native(runner), host.native(wrapper)], {},
                                            os.path.join(work, "run_%d.log" % n)))
        probe(SMALLEST, limit=90)

    def close_window():
        probe("import nolgia_resolve\nresult = nolgia_resolve.close_window()")
        end = time.time() + 60
        while time.time() < end and not os.path.exists(state["done"]):
            time.sleep(0.5)
        ending = open(state["done"], encoding="utf-8").read() if os.path.exists(state["done"]) else "(not ended)"
        assert ending.startswith("ended"), ending

    def probe(code, limit=60):
        state["probe"] += 1
        name = "%04d" % state["probe"]
        tmp = os.path.join(state["probes"], name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(code)
        os.replace(tmp, os.path.join(state["probes"], name + ".py"))
        out = os.path.join(state["probes"], name + ".json")
        end = time.time() + limit
        while time.time() < end:
            if os.path.exists(out):
                with open(out, encoding="utf-8") as handle:
                    data = json.load(handle)
                assert data["ok"], data.get("error")
                return data["result"]
            assert not os.path.exists(state["done"]), "the window's program ended: %s\n%s" % (
                open(state["done"], encoding="utf-8").read(), window_log()[-1500:])
            time.sleep(0.2)
        raise AssertionError("probe %s got no answer in %d s" % (name, limit))

    def wait_shown(predicate, what, limit=60):
        end = time.time() + limit
        got = None
        while time.time() < end:
            got = probe(STATE)
            if predicate(got):
                return got
            time.sleep(0.3)
        raise AssertionError("the window did not show %s: %s" % (what, json.dumps(got)[:1800]))

    def photograph(name, got):
        """The NOLGIA window only (PrintWindow on its title), and what it showed then."""
        bmp = os.path.join(work, name + ".bmp")
        out = host.py([host.native(capture_py), "NOLGIA", host.native(bmp)], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("CAPTURE ")), None)
        assert line and json.loads(line[8:]).get("found"), out[-800:]
        from nolgia_resolve import still
        png = os.path.join(work, name + ".png")
        still.write_png(still.read_image(bmp), png)
        os.remove(bmp)
        numbers["photos"][name] = png
        keep = ("sign", "word", "detail", "note", "note_shown", "action", "action_shown", "buttons", "geometry",
                "line", "box", "box_shown", "pause", "ask_before_run", "ask_checked", "worker")
        numbers["states"][name] = {k: got.get(k) for k in keep}
        print("  [%s] top: %s %s | %s | note: %s | button: %s | line: %s" % (
            name, got["sign"], got["word"], got["detail"], got["note"] if got["note_shown"] else "-",
            got["action"] if got["action_shown"] else "-", (got["line"] or {}).get("text")), flush=True)
        return png

    def one_button_under_the_note(got):
        # Under the chat's note, at most one button: the note's own (the answers hide while a note shows).
        under = [b for b in got["buttons"] if b in ("ChatAction", "Option0", "Option1", "Option2", "Option3")]
        assert len(under) <= 1, got["buttons"]

    def sign_in_and_connect():
        probe(SIGN_IN)
        got = wait_shown(lambda s: s["signed_in"] and s["word"] == "Connected" and s["loaded"], "Connected", 90)
        assert not got["opened"] or all("/device" in u or "code" in u for u in got["opened"]), got["opened"]
        return got

    def settings():
        with open(settings_path, encoding="utf-8") as handle:
            return json.load(handle)

    def change_settings(**values):
        data = settings()
        data.update(values)
        with open(settings_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    try:
        def step1():
            network(False)
            open_window()
            first = wait_shown(lambda s: s["word"] == "Not signed in", "Not signed in")
            assert first["signed_in"] is False, first
            probe(SIGN_IN)
            got = wait_shown(lambda s: "Could not reach NOLGIA to sign in" in s["detail"], "the sign in failing", 60)
            assert got["word"] == "Not signed in" and got["status_shown"], got
            assert got["detail"] == "Could not reach NOLGIA to sign in (this computer is not online).", got
            with open(os.path.join(os.path.dirname(settings_path), "nolgia.log"), encoding="utf-8") as handle:
                assert "The sign in did not work: [Errno 11001] getaddrinfo failed" in handle.read(), "not in the log"
            assert "SignIn" in got["buttons"], got["buttons"]
            photograph("1-offline-sign-in", got)

        if not checks.check("1. offline at Sign in: the reason, Sign in still there", step1):
            raise SystemExit

        def remembered_chat():
            network(True)
            sign_in_and_connect()
            probe(SEND % "Read the project and count its timelines.")
            wait_shown(lambda s: s["busy"], "the turn working")
            status, reply = caller.http("POST", "/mock/agent/reply", {"content": "The project has no timelines "
                                                                                 "yet."}, auth=False)
            assert status == 200, reply
            wait_shown(lambda s: "no timelines yet" in s["thread"] and not s["busy"], "the reply")
            close_window()

        if not checks.check("a remembered chat (signed in, one message, window closed)", remembered_chat):
            raise SystemExit

        def step2():
            network(False)
            open_window()
            got = wait_shown(lambda s: s["note_shown"] and "chat did not load" in s["note"], "the chat not loaded", 90)
            assert got["note"] == ("NOLGIA could not be reached (this computer is not online), so the chat did not "
                                   "load."), got
            assert got["action_shown"] and got["action"] == "Try again", got
            assert "no timelines yet" not in got["thread"], got["thread"]
            one_button_under_the_note(got)
            photograph("2-chat-did-not-load", got)
            submits = len(caller.state()["agent_submits"])
            network(True)
            wait_shown(lambda s: s["word"] == "Connected", "Connected again", 60)
            probe(TRY_AGAIN)
            got = wait_shown(lambda s: "no timelines yet" in s["thread"] and not s["note_shown"], "the chat loaded")
            assert not got["action_shown"], got
            assert len(caller.state()["agent_submits"]) == submits, "Try again sent something"
            photograph("2b-try-again-loaded-it", got)

        checks.check("2. the chat that did not load: Try again reads it (sends nothing)", step2)

        def step3():
            probe(SEND % "Make a rough cut of the selects.")
            wait_shown(lambda s: s["busy"] and (s["line"] or {}).get("state") == "working", "the turn working")
            network(False)
            got = wait_shown(lambda s: s["note_shown"] and "reply shows here" in s["note"], "the reply not read", 60)
            assert got["note"] == ("NOLGIA could not be reached (this computer is not online), and the reply shows "
                                   "here once the connection is back."), got
            assert not got["action_shown"], got
            assert got["line"]["state"] == "working", got["line"]
            one_button_under_the_note(got)
            photograph("3-reply-not-read", got)
            network(True)
            status, reply = caller.http("POST", "/mock/agent/reply", {"content": "The rough cut is on a new "
                                                                                 "timeline."}, auth=False)
            assert status == 200, reply
            got = wait_shown(lambda s: "rough cut is on a new timeline" in s["thread"] and not s["note_shown"],
                             "the reply, the note gone", 90)
            photograph("3b-reply-shown", got)

        checks.check("3. a reply that cannot be read: no button, comes by itself", step3)

        def step4():
            probe("w.controller.set_setting('ask_before_run', True)\nresult = True")
            wait_shown(lambda s: s["ask_before_run"] and s["ask_checked"], "Ask before running code on")
            close_window()
            token = settings()["token"]
            assert token, "no saved sign in"
            change_settings(token=token[:-1] + ("x" if token[-1] != "x" else "y"))
            open_window()
            got = wait_shown(lambda s: "SignIn" in s["buttons"] and s["word"] == "Failed", "the ended sign in", 90)
            assert got["detail"] == "NOLGIA did not accept your sign in. Sign in again.", got
            assert got["sign"] == "failed" and got["status_shown"], got
            photograph("4-sign-in-ended", got)
            sign_in_and_connect()
            got = wait_shown(lambda s: "rough cut is on a new timeline" in s["thread"], "the same chat", 60)
            assert got["ask_before_run"] and got["ask_checked"] and got["pause"] == "Pause", got
            probe("w.show_settings(True)\nresult = True")
            got = probe(STATE)
            photograph("4b-signed-in-again-settings-open", got)
            probe("w.show_settings(False)\nresult = True")

        checks.check("4. an ended sign-in: Failed, Sign in, then where it was", step4)

        def drop_the_sign_in():
            token = settings()["token"]
            with server.state.cond:
                server.state.tokens.pop(token, None)

        def step4c():
            probe(SEND % "Color match the two interview cameras.")
            wait_shown(lambda s: (s["line"] or {}).get("state") == "working", "the turn working")
            drop_the_sign_in()
            got = wait_shown(lambda s: "SignIn" in s["buttons"] and s["word"] == "Failed", "the ended sign in", 60)
            time.sleep(2)
            got = probe(STATE)
            assert got["line"]["state"] == "working", got["line"]
            photograph("4c-reply-under-way-signed-out", got)
            sign_in_and_connect()
            status, reply = caller.http("POST", "/mock/agent/reply", {"content": "Both cameras now match."},
                                        auth=False)
            assert status == 200, reply
            got = wait_shown(lambda s: "Both cameras now match" in s["thread"]
                             and (s["line"] or {}).get("state") == "finished", "the reply, Finished", 90)
            photograph("4d-finished-after-signing-in", got)

        checks.check("4c. a reply under way when the sign-in ends goes on after Sign in", step4c)

        def step4e():
            drop_the_sign_in()
            probe(SEND % "Trim the first clip by one second.")
            got = wait_shown(lambda s: "SignIn" in s["buttons"] and s["word"] == "Failed"
                             and (s["line"] or {}).get("state") == "failed", "the ended sign in", 60)
            numbers["step4e_found_by"] = got["detail"]
            assert got["line"]["text"] == ("Failed: the message was not sent because the sign in ended. Signing in "
                                           "again puts it back in the box."), got["line"]
            assert not got["box_shown"] and not got["note_shown"], got
            photograph("4e-message-on-its-way-signed-out", got)
            sign_in_and_connect()
            got = wait_shown(lambda s: s["box"] == "Trim the first clip by one second.", "the message back", 30)
            photograph("4f-message-back-in-the-box", got)
            probe("w._set_box('')\nresult = True")

        checks.check("4e. a message on its way when the sign-in ends comes back after Sign in", step4e)

        def step5():
            close_window()
            change_settings(token_expires_at=1)
            open_window()
            got = wait_shown(lambda s: "SignIn" in s["buttons"] and s["word"] == "Failed", "the run out sign in", 60)
            assert got["detail"] == "Your NOLGIA sign in expired. Sign in again.", got
            assert got["sign"] == "failed", got
            photograph("5-sign-in-ran-out", got)

        checks.check("5. a sign-in that ran out: Failed, Sign in", step5)

        def step6():
            states = numbers["states"]
            assert states, "no photographs"
            from nolgia_resolve import panel as panel_module
            widths = sorted({round(s["geometry"][2]) for s in states.values() if isinstance(s["geometry"], list)})
            numbers["widths"] = widths
            print("  window widths read back: %s (MIN_WIDTH %d)" % (widths, panel_module.MIN_WIDTH), flush=True)
            assert widths == [panel_module.MIN_WIDTH], widths
            for name, s in states.items():
                under = [b for b in s["buttons"] if b in ("ChatAction", "Option0", "Option1", "Option2", "Option3")]
                assert len(under) <= 1, (name, s["buttons"])

        checks.check("6. the look: smallest width, at most one button under the note", step6)

        checks.check("close the NOLGIA window", close_window)
    except SystemExit:
        pass
    finally:
        network(True)
        for proc in state["procs"]:
            if proc.poll() is None:
                proc.kill()
        log = window_log()
        numbers["log_bugs"] = [l for l in log.splitlines() if "hit a bug" in l or "Traceback" in l][-8:]
        numbers["log_sign_in"] = [l for l in log.splitlines() if "sign in ended" in l.lower()
                                  or "reply could not be read" in l][-8:]
        server.stop()

    def no_bug():
        assert not numbers["log_bugs"], numbers["log_bugs"]

    checks.check("the window logged no bug", no_bug)
    return rq.finish(checks, work, opts, started, numbers, state, host, projects, project)


if __name__ == "__main__":
    sys.exit(main())
