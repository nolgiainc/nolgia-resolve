#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""In-app proof of importing the person's own looks in the NOLGIA Grade window (NOL-2862), in a DaVinci Resolve
Studio with its window, on Windows (or from WSL), against the mock API. Run it alone, as a heavy job.

1. Writes made-up looks into a scratch folder: "TEST NOLGIA warm look.cube" (a Rec.709 look, 33 points), "TEST NOLGIA
   SLog3 to 709.cube" (Sony S-Log3 / S-Gamut3.Cine to a Rec.709 picture, 33 points), and a folder with one good look
   and one cut short (fewer rows than its size line says). Builds the download and runs its NOLGIA.py inside Resolve the
   way Workspace > Scripts > NOLGIA does (as tests/pictures_resolve.py does). NOLGIA's settings are in the scratch
   folder, so no earlier import is there.
2. Import a look: the Grade window's own code asks DaVinci Resolve for its file dialog (fusion.RequestFile with
   FReqB_Multi). The kit finds the dialog among Resolve's windows, photographs it, types the scratch folder and then
   the two file names into it (posted window messages, as a person types them), and the window lists both under Your
   LUTs. If the dialog cannot be driven it is closed (Cancel), and the same import runs from code so the rest goes on.
3. Import a folder: the same with fusion.RequestDir and the folder; the cut short file is refused by name.
4. The pictures of the built-in frame (no project), then a throwaway project ("TEST NOLGIA import looks <time>") with an
   S-Log3 test chart clip, Refresh, and each imported look's picture against DaVinci Resolve's own still of the clip
   graded with that look by the grade engine at 100%; then the preview of the log to Rec.709 look at 50% (the Strength
   dial) against Resolve's still of the clip graded with it at 50%: mean and largest difference in 8-bit levels.
5. Made for: the window's Made for menu set from code for one look (as CurrentItemChanged hands a row over: a script
   cannot click a row), DaVinci Resolve's own CurrentIndexChanged reaching the window, the choice kept on disk, and the
   grade using it. Remove from the list: the look goes off the list, the file stays. An agent's `grade` `looks`
   lists the imported looks with what they are made for and how that is known.
6. Closes the window, deletes the throwaway project and the NOLGIA LUT files this run added, quits the Resolve it
   started.

    python3 tests/import_looks_resolve.py --out <folder for the photographs and numbers>
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import e2e_resolve as e2e  # noqa: E402
import inapp_resolve as inapp  # noqa: E402
import pictures_resolve as pr  # noqa: E402
from e2e_resolve import Caller, Checks, Host, MockBridgeServer, expect_ok  # noqa: E402

TOKEN = "import-looks-token"
PREFIX = "TEST NOLGIA import looks "
WARM = "TEST NOLGIA warm look"
LOG = "TEST NOLGIA SLog3 to 709"
COOL = "TEST NOLGIA cool look"
SHORT = "TEST NOLGIA cut short"
MIN_FREE_MB = 10000

# Runs in ResolvePython: DaVinci Resolve's own top level windows, a dialog's controls, typing into it, closing it and
# photographing it. Posted and sent window messages only, to Resolve's own dialog.
DIALOG = r'''
import ctypes, json, struct, sys, time
from ctypes import wintypes
u = ctypes.windll.user32; k = ctypes.windll.kernel32; g = ctypes.windll.gdi32
try:
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass
PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_wchar_p, wintypes.UINT,
                                  wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.GetParent.restype = wintypes.HWND

def text(h):
    n = u.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, buf, n + 1)
    return buf.value

def cls(h):
    buf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, buf, 256)
    return buf.value

def exe(h):
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    hp = k.OpenProcess(0x1000, False, pid.value)
    name = ""
    if hp:
        buf = ctypes.create_unicode_buffer(520); size = wintypes.DWORD(520)
        if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
            name = buf.value.split("\\")[-1]
        k.CloseHandle(hp)
    return pid.value, name

def rect(h):
    r = wintypes.RECT(); u.GetWindowRect(h, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]

def tops():
    out = []
    def each(h, _):
        if u.IsWindowVisible(h):
            pid, name = exe(h)
            if name.lower() in ("resolve.exe", "fuscript.exe"):
                out.append({"hwnd": int(h), "title": text(h), "class": cls(h), "rect": rect(h), "pid": pid,
                            "enabled": bool(u.IsWindowEnabled(h))})
        return True
    u.EnumWindows(PROC(each), 0)
    return out

def kids(h):
    out = []
    def each(c, _):
        p = u.GetParent(c)
        out.append({"hwnd": int(c), "class": cls(c), "id": u.GetDlgCtrlID(c), "text": text(c)[:80],
                    "parent_class": cls(p) if p else "", "parent_id": u.GetDlgCtrlID(p) if p else 0,
                    "visible": bool(u.IsWindowVisible(c))})
        return True
    u.EnumChildWindows(h, PROC(each), 0)
    return out

def name_box(h):
    """The dialog's File name (or Folder) box: the Edit in the ComboBoxEx32 with id 1148, else an Edit with id 1152."""
    found = kids(h)
    for c in found:
        if c["class"] == "Edit" and c["parent_class"] == "ComboBox":
            p = u.GetParent(c["hwnd"])
            gp = u.GetParent(p)
            if gp and cls(gp) == "ComboBoxEx32" and u.GetDlgCtrlID(gp) == 1148:
                return c["hwnd"]
    for c in found:
        if c["class"] == "Edit" and c["id"] in (1152, 14148):  # 14148: the old folder browser's edit box
            return c["hwnd"]
    return None

action = sys.argv[1]
out = {"action": action}
if action == "tops":
    out["windows"] = tops()
elif action == "kids":
    out["kids"] = kids(int(sys.argv[2]))
elif action == "set":
    h, value = int(sys.argv[2]), sys.argv[3]
    value = "" if value == "<empty>" else value
    box = name_box(h)
    out["box"] = box
    if box:
        res = ctypes.c_size_t()
        out["set"] = bool(u.SendMessageTimeoutW(box, 0x000C, 0, value, 0x2, 5000, ctypes.byref(res)))
        time.sleep(0.3)
        out["posted_ok"] = bool(u.PostMessageW(h, 0x0111, 1, 0))  # WM_COMMAND IDOK: the dialog's Open
elif action == "keys":
    h, value = int(sys.argv[2]), sys.argv[3]
    for ch in value:
        u.PostMessageW(h, 0x0102, ord(ch), 1)  # WM_CHAR
        time.sleep(0.01)
    u.PostMessageW(h, 0x0100, 0x0D, 0x001C0001); u.PostMessageW(h, 0x0102, 0x0D, 0x001C0001)
    u.PostMessageW(h, 0x0101, 0x0D, 0xC01C0001)
    out["posted"] = len(value)
elif action == "close":
    out["posted"] = bool(u.PostMessageW(int(sys.argv[2]), 0x0010, 0, 0))  # WM_CLOSE: Cancel
elif action == "photo":
    h, path = int(sys.argv[2]), sys.argv[3]
    l, t, r, b = rect(h); w, hh = r - l, b - t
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
    with open(path, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", 54 + len(buf.raw), 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, w, -hh, 1, 32, 0, len(buf.raw), 0, 0, 0, 0))
        f.write(buf.raw)
    g.DeleteObject(bmp); g.DeleteDC(mem); u.ReleaseDC(h, hdc)
    out["rect"] = [l, t, r, b]
print("DIALOG " + json.dumps(out), flush=True)
'''


def write_luts(folder):
    """The made-up looks, written here (never anyone's own LUTs)."""
    sys.path.insert(0, os.path.dirname(HERE))
    from test_import_looks import slog3_to_709, write_cube
    looks = os.path.join(folder, "looks")
    more = os.path.join(folder, "more looks")
    paths = {
        WARM: write_cube(os.path.join(looks, WARM + ".cube"), 33,
                         lambda r, g, b: (min(1.0, r * 1.06 + 0.015), g * 0.99 + 0.005, b * 0.88),
                         header='TITLE "TEST NOLGIA warm look"\n'),
        LOG: write_cube(os.path.join(looks, LOG + ".cube"), 33, slog3_to_709,
                        header='TITLE "TEST NOLGIA SLog3 to 709"\n'),
        COOL: write_cube(os.path.join(more, COOL + ".cube"), 17, lambda r, g, b: (r * 0.92, g, min(1.0, b * 1.05))),
        SHORT: write_cube(os.path.join(more, SHORT + ".cube"), 17, rows=17 ** 3 - 1),
    }
    return looks, more, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="keep the scratch folder")
    parser.add_argument("--out", default=None, help="copy the photographs and numbers here")
    opts = parser.parse_args()
    py = subprocess.check_output(["wslpath", "-u", e2e.DEFAULTS["win"][0]], text=True).strip() if e2e.WSL \
        else e2e.DEFAULTS["win"][0]
    app = subprocess.check_output(["wslpath", "-u", e2e.DEFAULTS["win"][1]], text=True).strip() if e2e.WSL \
        else e2e.DEFAULTS["win"][1]
    host = Host(py, app)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = os.path.join(e2e.scratch_root(host), "nolgia-resolve-import-looks-" + stamp)
    os.makedirs(work)
    print("scratch folder: %s" % work, flush=True)
    started = time.time()
    checks = Checks()
    numbers = {"photos": []}
    plugin = os.path.join(work, "plugin")
    with zipfile.ZipFile(e2e.build.build(os.path.join(work, "dist"))) as archive:
        archive.extractall(plugin)
    script = next(os.path.join(root, "NOLGIA.py") for root, _d, files in os.walk(plugin) if "NOLGIA.py" in files)
    looks_dir, more_dir, luts = write_luts(work)
    native = dict((k, host.native(v)) for k, v in luts.items())
    clip = os.path.join(work, "TEST NOLGIA chart slog3.tif")
    t0 = time.time()
    pr.write_slog3_tiff(clip)
    print("  test looks and clip written (%.0f s)" % (time.time() - t0), flush=True)
    project = PREFIX + stamp
    # the grade writes a look's strength DCTLs under <Resolve's LUT folder>/NOLGIA Grade/LUTs at strength/<group>
    strength_dir = os.path.join(e2e.lut_dir(host), "NOLGIA Grade", "LUTs at strength", "Your LUTs")
    state = {"since": time.strftime("%Y%m%d%H%M%S"), "proc": None, "strength_dir": strength_dir,
             "strength_before": set(os.listdir(strength_dir)) if os.path.isdir(strength_dir) else None}

    def projects(action, name="-"):
        path = os.path.join(work, "projects.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(pr.PROJECTS)
        out = host.py([host.native(path), action, name, PREFIX], timeout=180).stdout
        line = next((l for l in out.splitlines() if l.startswith("PROJECTS ")), None)
        return json.loads(line[len("PROJECTS "):]) if line else {"ok": False, "error": out[-1500:]}

    dialog_py = os.path.join(work, "dialog.py")
    with open(dialog_py, "w", encoding="utf-8") as handle:
        handle.write(DIALOG)

    def dialog(*args):
        out = host.py([host.native(dialog_py)] + [str(a) for a in args], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("DIALOG ")), None)
        return json.loads(line[7:]) if line else {"error": out[-1200:]}

    def as_png(bmp, name):
        from nolgia_resolve import still
        png = os.path.join(work, name + ".png")
        still.write_png(still.read_image(bmp), png)
        os.remove(bmp)
        numbers["photos"].append(png)
        return png

    def photo_hwnd(hwnd, name):
        bmp = os.path.join(work, name + ".bmp")
        got = dialog("photo", hwnd, host.native(bmp))
        return as_png(bmp, name) if os.path.isfile(bmp) else got

    def start():
        free = pr.windows_free_mb()
        numbers["windows_free_mb_at_start"] = free
        assert free >= MIN_FREE_MB, "only %d MB free in Windows: not starting DaVinci Resolve" % free
        assert not pr.resolve_processes(), "a DaVinci Resolve is already running: %s" % pr.resolve_processes()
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
        title = pr.main_window_title()
        numbers["resolve"] = probe.get("version")
        print("  %s, open project %r, window %r" % (probe["version"], probe["project"], title), flush=True)
        assert "Software Update" not in title, "Resolve shows its Software Update box"

    if not checks.check("start DaVinci Resolve with its window", start):
        return finish(checks, work, opts, started, numbers, state, projects, project)

    server = MockBridgeServer(tokens=(TOKEN,), poll_wait_seconds=10).start()
    caller = Caller(server.root_url, TOKEN)
    config = os.path.join(work, "config")
    env = {"NOLGIA_TOKEN": TOKEN, "NOLGIA_API_URL": server.base_url, "NOLGIA_CONFIG_DIR": host.native(config),
           "NOLGIA_IMPORT_DIR": host.native(os.path.join(work, "imports")), "NOLGIA_BRIDGE_AUTOCONNECT": "1",
           "NOLGIA_ASK_BEFORE_RUN": "0", "NOLGIA_INSTANCE_ID": "import-looks-" + stamp}
    runner = os.path.join(work, "run_in_app.py")
    with open(runner, "w", encoding="utf-8") as handle:
        handle.write(inapp.RUN_IN_APP)
    wrapper, done = os.path.join(work, "run_1.py"), os.path.join(work, "done_1.txt")
    with open(wrapper, "w", encoding="utf-8") as handle:
        handle.write(inapp.WRAPPER % {"env": env, "script": host.native(script), "done": host.native(done)})
    capture_py = os.path.join(work, "capture.py")
    with open(capture_py, "w", encoding="utf-8") as handle:
        handle.write(pr.CAPTURE)
    state["run"] = None

    def in_window(code, timeout=120):
        return expect_ok(caller.command("run", {"code": code}, timeout=timeout))["value"]

    def window_log():
        path = os.path.join(config, "nolgia.log")
        return open(path, encoding="utf-8", errors="replace").read() if os.path.isfile(path) else ""

    def photograph(title, name):
        bmp = os.path.join(work, name + ".bmp")
        out = host.py([host.native(capture_py), title, host.native(bmp)], timeout=60).stdout
        line = next((l for l in out.splitlines() if l.startswith("CAPTURE ")), None)
        assert line and json.loads(line[8:]).get("found"), out[-800:]
        return as_png(bmp, name)

    def opens():
        state["run"] = host.py_popen([host.native(runner), host.native(wrapper)], {}, os.path.join(work, "run_1.log"))
        end = time.time() + 90
        while time.time() < end:
            status, data = caller.http("GET", "/v1/bridge/sessions")
            if status == 200 and any(s["instance_id"] == env["NOLGIA_INSTANCE_ID"] for s in data["sessions"]):
                return
            time.sleep(0.5)
        raise AssertionError("no session within 90 s:\n%s" % window_log()[-1500:])

    if not checks.check("the NOLGIA window opens in Resolve", opens):
        server.stop()
        return finish(checks, work, opts, started, numbers, state, projects, project)

    WAIT = ("from nolgia_resolve import panel\n"
            "gw = panel.current.gradewin\n"
            "busy = gw is None or gw.want_frame or gw.want_lattice or (gw.painter is not None and gw.painter.busy)\n"
            "result = None if busy or not getattr(gw, 'last_fill', None) else dict(gw.last_fill, frame=gw.frame.what, "
            "kind=gw.frame.source.get('kind'), line=gw.items['PicturesFrom'].Text, rows_total=len(gw.picture_rows), "
            "with_picture=sum(1 for i in range(len(gw.picture_rows)) if i in gw.pictures), approximate=gw.approximate)\n")

    # the imported rows as the window has them: group, name, words, whether a picture is shown, the row's place
    ROWS = r"""
from nolgia_resolve import panel
from nolgia_resolve.grading import userluts
gw = panel.current.gradewin
names = %(names)r
tree_rows = [kind for kind, value in gw.rows]
out = {}
for place, (kind, value) in enumerate(gw.rows):
    if kind == "lut" and value["name"] in names:
        row = gw.lut_rows.get(userluts.same_path(value["path"]))
        tag = next((t for t, (r, s) in enumerate(gw.picture_rows) if r is row), None)
        out[value["name"]] = {"place": place, "group": value["group"], "input": value["input"],
                              "found_by": value.get("input_found_by"), "imported": value.get("imported"),
                              "words": row.Text[2] if row is not None else None, "picture": gw.pictures.get(tag),
                              "path": value["path"]}
first_installed = next((i for i, (k, v) in enumerate(gw.rows) if k == "lut" and v["group"] == userluts.INSTALLED), None)
looks_end = max(i for i, (k, v) in enumerate(gw.rows) if k == "look")
result = {"rows": out, "first_installed": first_installed, "last_nolgia_look": looks_end,
          "status": gw.items["GradeStatus"].Text, "settings": userluts.settings()}
"""

    # the list scrolled so the imported rows are in the photograph (nothing picked: no event, no preview)
    SCROLL = r"""
from nolgia_resolve import panel
from nolgia_resolve.grading import userluts
gw = panel.current.gradewin
entry = next(v for k, v in gw.rows if k == "lut" and v["name"] == %(name)r)
row = gw.lut_rows[userluts.same_path(entry["path"])]
try:
    gw.items["Looks"].ScrollToItem(row)
    result = "ScrollToItem"
except Exception as err:
    result = repr(err)
"""

    def rows(names):
        return in_window(ROWS % {"names": list(names)})

    def wait_pictures(limit=300):
        end = time.time() + limit
        while time.time() < end:
            got = in_window(WAIT)
            if got:
                return got
            time.sleep(1.0)
        raise AssertionError("the pictures were not done in %d s" % limit)

    def open_grade():
        in_window("from nolgia_resolve import panel\npanel.current.grade_window().show()\nresult = True")
        got = wait_pictures()
        numbers["first_fill"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert got["with_picture"] == got["rows_total"], got

    checks.check("the Grade window opens with its pictures", open_grade)

    def drive(method, steps, name):
        """Run the Grade window's `method` (it opens DaVinci Resolve's file dialog and waits on it) in the window,
        while this kit finds the dialog, photographs it and types `steps` into it. Returns what happened."""
        before = set(w["hwnd"] for w in dialog("tops").get("windows", []))
        box = {}

        def call():
            try:
                box["out"] = caller.command("run", {"code": "from nolgia_resolve import panel\n"
                                                             "gw = panel.current.gradewin\n"
                                                             "gw.%s()\nresult = gw.items['GradeStatus'].Text\n" % method},
                                            timeout=280)
            except Exception as err:  # noqa: B902
                box["error"] = repr(err)

        worker = threading.Thread(target=call, daemon=True)
        worker.start()
        seen = {"steps": []}
        found = None
        end = time.time() + 40
        others = []
        while time.time() < end and worker.is_alive():
            new = [w for w in dialog("tops").get("windows", []) if w["hwnd"] not in before]
            # a file dialog, not a tooltip or another window that happens to come up meanwhile
            found = next((w for w in new if w["class"] == "#32770" or any(
                word in w["title"] for word in ("Import", "Open", "Select", "Browse", "Load", "Folder"))), None)
            if found:
                break
            others = new
            time.sleep(0.5)
        if found is None and others and worker.is_alive():
            found = others[0]
        seen["other_new_windows"] = [w for w in others if w is not found]
        seen["dialog"] = found
        if found:
            time.sleep(1.0)
            seen["kids"] = [c for c in dialog("kids", found["hwnd"]).get("kids", [])
                            if c["class"] in ("Edit", "ComboBoxEx32", "Button", "DirectUIHWND", "SysTreeView32")][:30]
            seen["photo_open"] = photo_hwnd(found["hwnd"], name + "-dialog")
            native_dialog = found["class"] == "#32770"
            for text in steps:
                did = dialog("set", found["hwnd"], text) if native_dialog else dialog("keys", found["hwnd"], text)
                seen["steps"].append(did)
                time.sleep(1.5)
                if not worker.is_alive():
                    break
                if text is not steps[-1]:
                    seen["photo_folder"] = photo_hwnd(found["hwnd"], name + "-dialog-in-folder")
            worker.join(20)
            if worker.is_alive():  # not driven: Cancel, so Resolve is free again
                seen["closed"] = dialog("close", found["hwnd"])
                worker.join(30)
        else:
            worker.join(5)
        seen["finished"] = not worker.is_alive()
        seen["answer"] = box.get("out", {}).get("result", {}).get("value") if box.get("out") else box.get("error")
        return seen

    def import_by_dialog():
        seen = drive("import_looks", [host.native(looks_dir), '"%s.cube" "%s.cube"' % (WARM, LOG)], "import-look")
        numbers["import_look_dialog"] = seen
        print("  %s" % json.dumps(seen), flush=True)
        assert seen["dialog"], "no file dialog came up: %s" % seen
        assert seen["finished"], "the file dialog did not give an answer: %s" % seen
        assert "Imported 2 looks under Your LUTs" in (seen["answer"] or ""), seen["answer"]

    if not checks.check("Import a look: DaVinci Resolve's own file dialog, two .cube files picked", import_by_dialog):
        got = in_window("from nolgia_resolve import panel\ngw = panel.current.gradewin\n"
                        "gw._import([%r, %r])\nresult = gw.items['GradeStatus'].Text" % (native[WARM], native[LOG]))
        numbers["import_look_from_code"] = got
        print("  imported from code instead: %s" % got, flush=True)

    def import_folder_by_dialog():
        # typed path and Select Folder go into the folder (measured 2026-12-18); Select Folder again, with the box
        # empty, picks the folder the dialog is in
        seen = drive("import_folder", [host.native(more_dir), "<empty>"], "import-folder")
        numbers["import_folder_dialog"] = seen
        print("  %s" % json.dumps(seen), flush=True)
        assert seen["dialog"], "no folder dialog came up: %s" % seen
        assert seen["finished"], "the folder dialog did not give an answer: %s" % seen
        assert "Added the folder" in (seen["answer"] or "") and "1 LUT under Your LUTs" in seen["answer"], seen
        assert "Not imported: %s.cube: it has %d rows of numbers where a 17 point 3D LUT has %d" % (
            SHORT, 17 ** 3 - 1, 17 ** 3) in seen["answer"], seen["answer"]

    if not checks.check("Import a folder: DaVinci Resolve's own folder dialog; the cut short file refused by name",
                        import_folder_by_dialog):
        got = in_window("from nolgia_resolve import panel\ngw = panel.current.gradewin\n"
                        "gw._import([%r])\nresult = gw.items['GradeStatus'].Text" % host.native(more_dir))
        numbers["import_folder_from_code"] = got
        print("  imported from code instead: %s" % got, flush=True)

    def listed_with_pictures():
        got = wait_pictures()
        listed = rows([WARM, LOG, COOL, SHORT])
        numbers["listed_no_project"] = dict(got, listed=listed)
        print("  %s" % json.dumps(numbers["listed_no_project"]), flush=True)
        found = listed["rows"]
        assert sorted(found) == sorted([WARM, LOG, COOL]), found
        assert found[WARM]["input"] == "rec709" and found[LOG]["input"] == "slog3", found
        assert all(r["group"] == "Your LUTs" and r["picture"] for r in found.values()), found
        assert all(r["place"] > listed["last_nolgia_look"] for r in found.values()), listed
        if listed["first_installed"] is not None:
            assert all(r["place"] < listed["first_installed"] for r in found.values()), listed
        assert got["with_picture"] == got["rows_total"], got
        numbers["scrolled"] = in_window(SCROLL % {"name": LOG})
        time.sleep(1.0)
        numbers["photo_imported_no_project"] = photograph("NOLGIA Grade", "grade-window-imported")

    checks.check("the imported looks are under Your LUTs, beside NOLGIA's, each with a picture", listed_with_pictures)

    def clip_on_timeline():
        res = projects("open", project)
        assert res.get("ok"), res
        code = ("items = project.GetMediaPool().ImportMedia([%r]) or []\n"
                "tl = project.GetMediaPool().CreateTimelineFromClips('TEST import looks', items) if items else None\n"
                "project.SetCurrentTimeline(tl)\n"
                "item = tl.GetCurrentVideoItem()\n"
                "settings = project.GetSetting() or {}\n"
                "interp = dict((k, v) for k, v in settings.items() if 'nterp' in k or 'etrahedral' in str(v) "
                "or 'rilinear' in str(v))\n"
                "result = {'items': len(items), 'timeline': tl.GetName(), 'item': item.GetName() if item else None, "
                "'lut_interpolation': interp}\n"
                % host.native(clip))
        got = in_window(code)
        numbers["project"] = got
        print("  %s" % got, flush=True)
        assert got["item"], got

    def refresh():
        in_window("from nolgia_resolve import panel\npanel.current.gradewin.refresh_pictures()\nresult = True")
        got = wait_pictures()
        numbers["clip"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert got["kind"] == "clip" and "Sony S-Log3" in got["line"], got
        assert got["with_picture"] == got["rows_total"] and not got["approximate"], got
        numbers["photo_clip"] = photograph("NOLGIA Grade", "grade-window-clip")

    COMPARE = r"""
from nolgia_resolve import panel
from nolgia_resolve.grading import engine, userluts
gw = panel.current.gradewin
ops = panel.current.controller.ops
name, strength, still, preview = %(name)r, %(strength)r, %(still)r, %(preview)r
entry = next(v for k, v in gw.rows if k == "lut" and v["name"] == name)
row = gw.lut_rows[userluts.same_path(entry["path"])]
tag = next(t for t, (r, s) in enumerate(gw.picture_rows) if r is row)
item = timeline.GetCurrentVideoItem()
before = {"versions": item.GetVersionNameList(0), "nodes": item.GetNodeGraph().GetNumNodes()}
args = engine.validate_args({"action": "apply", "lut": name, "strength": strength, "correct": False, "skin": False,
                             "clips": "current", "camera": "auto"})
res = engine.Grader(ops, panel.current.log).run(args)
exported = ops._export_still(project, still)
item.LoadVersionByName(before["versions"][0], 0)
shown = gw.preview.shown.get("after") if preview else gw.pictures.get(tag)
frame = gw.preview.frame if preview else gw.frame
result = {"look": name, "strength": strength, "picture": shown, "still": still if exported else None,
          "frame": [frame.width, frame.height], "lut": res.get("lut"),
          "graded_nodes": [n["label"] for n in res["clips"][0]["nodes"]], "camera": res["clips"][0]["camera"],
          "look_node": [n.get("lut") for n in res["clips"][0]["nodes"] if n["label"] == "LOOK"]}
"""

    def compare(name, strength, preview):
        still = os.path.join(work, "graded %s %d.tif" % (name, round(strength * 100)))
        got = in_window(COMPARE % {"name": name, "strength": strength, "still": host.native(still),
                                   "preview": preview}, timeout=300)
        assert got["picture"] and got["still"], got
        if preview:
            from nolgia_resolve.previewwin import SIZE as PREVIEW_SIZE
            got.update(pr.compare_files(host.local(got["picture"]), still, got["frame"], box=PREVIEW_SIZE, scale=1))
        else:
            got.update(pr.compare_files(host.local(got["picture"]), still, got["frame"]))
        numbers.setdefault("compare", []).append(got)
        print("  %s" % json.dumps(got), flush=True)
        assert got["mean"] <= 2.0, got
        assert got["away_from_edges"]["mean"] <= 0.5 and got["away_from_edges"]["max"] <= 2, got

    PREVIEW = r"""
from nolgia_resolve import panel
from nolgia_resolve.grading import userluts
gw = panel.current.gradewin
step, name = %(step)r, %(name)r
if step == "open":
    gw.items["Strength"].Value = 50  # DaVinci Resolve also sends ValueChanged for this, a moment later
    gw._on_strength(None)
    gw.preview_on_clip()
if step == "pick":
    # the row's look, as CurrentItemChanged hands it over (a script cannot click a row)
    entry = next(v for k, v in gw.rows if k == "lut" and v["name"] == name)
    gw.preview.follow(name, gw.sources[gw._source_key("lut", entry)], 0.5)
p = gw.preview
result = {"busy": p.painter.busy, "after": p.shown.get("after"), "line": p.items["PreviewLine"].Text,
          "after_text": p.items["After"].Text[:160]}
"""

    def preview_at_half():
        in_window(PREVIEW % {"step": "open", "name": LOG})
        time.sleep(2.0)
        got = in_window(PREVIEW % {"step": "pick", "name": LOG})
        end = time.time() + 120
        while got["busy"] and time.time() < end:
            time.sleep(0.5)
            got = in_window(PREVIEW % {"step": "read", "name": LOG})
        numbers["preview"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert not got["busy"] and got["after"] and "%s at 50%%" % LOG in got["after_text"], got
        numbers["photo_preview"] = photograph("NOLGIA Preview", "preview-window")
        compare(LOG, 0.5, True)

    if checks.check("a test clip on a timeline in a throwaway project", clip_on_timeline):
        if checks.check("Refresh: every row, the imported looks too, has a picture of the clip", refresh):
            checks.check("%s: its picture against Resolve's still of the clip graded with it at 100%%" % LOG,
                         lambda: compare(LOG, 1.0, False))
            checks.check("%s: its picture against Resolve's still of the clip graded with it at 100%%" % WARM,
                         lambda: compare(WARM, 1.0, False))
            checks.check("%s at 50%% on the Strength dial: the preview against Resolve's still graded at 50%%" % LOG,
                         preview_at_half)

    MADE_FOR = r"""
import time
from nolgia_resolve import panel
from nolgia_resolve.gradewin import MADE_FOR
from nolgia_resolve.grading import userluts
gw = panel.current.gradewin
step, name, space = %(step)r, %(name)r, %(space)r
entry = next(v for k, v in gw.rows if k == "lut" and v["name"] == name)
gw._selected_row = lambda entry=entry: ("lut", entry)  # the row picked, as CurrentItemChanged hands it over
if step == "pick":
    gw._show_made_for()
if step == "set":
    gw.items["MadeFor"].CurrentIndex = [k for k, _ in MADE_FOR].index(space) + 1  # Resolve's own event follows
row = gw.lut_rows[userluts.same_path(entry["path"])]
result = {"enabled_index": int(gw.items["MadeFor"].CurrentIndex), "input": entry["input"],
          "found_by": entry.get("input_found_by"), "words": row.Text[2], "status": gw.items["GradeStatus"].Text,
          "kept": userluts.settings()["made_for"]}
"""

    def made_for():
        first = in_window(MADE_FOR % {"step": "pick", "name": WARM, "space": None})
        in_window(MADE_FOR % {"step": "set", "name": WARM, "space": "cineon"})
        end = time.time() + 20
        got = first
        while time.time() < end:
            time.sleep(0.5)
            got = in_window(MADE_FOR % {"step": "read", "name": WARM, "space": None})
            if got["input"] == "cineon":
                break
        event = got["input"] == "cineon"
        if not event:  # Resolve sent no CurrentIndexChanged: the handler from code, so the rest is still proven
            got = in_window(MADE_FOR.replace("if step == \"pick\":", "if step == \"call\":\n    gw._made_for_changed()\n"
                                             "if step == \"pick\":") % {"step": "call", "name": WARM, "space": None})
        in_window("from nolgia_resolve import panel\ndel panel.current.gradewin._selected_row\nresult = True")
        graded = in_window("from nolgia_resolve import panel\nfrom nolgia_resolve.grading import engine\n"
                           "args = engine.validate_args({'action': 'apply', 'lut': %r, 'correct': False, "
                           "'skin': False, 'clips': 'current'})\n"
                           "item = timeline.GetCurrentVideoItem(); v = item.GetVersionNameList(0)[0]\n"
                           "res = engine.Grader(panel.current.controller.ops).run(args)\n"
                           "item.LoadVersionByName(v, 0)\n"
                           "result = res['lut']" % WARM)
        numbers["made_for"] = {"picked": first, "after": got, "graded": graded, "resolve_event_arrived": event}
        print("  %s" % json.dumps(numbers["made_for"]), flush=True)
        assert first["input"] == "rec709" and first["enabled_index"] == 1, first
        assert got["input"] == "cineon" and got["found_by"] == "your choice (Made for, in the NOLGIA Grade window)", got
        assert "your choice" in got["words"] and list(got["kept"].values()) == ["cineon"], got
        assert graded["input"] == "cineon", graded
        assert event, "DaVinci Resolve sent no CurrentIndexChanged within 20 s (the rest ran with the handler called)"

    checks.check("Made for: set for one look, Resolve's own event reaches the window, kept, and the grade uses it",
                 made_for)

    def agent_lists():
        out = expect_ok(caller.command("grade", {"action": "looks"}, timeout=120))
        mine = dict((e["name"], e) for e in out.get("your_luts", []) if e["name"].startswith("TEST NOLGIA"))
        numbers["agent_looks"] = mine
        print("  %s" % json.dumps(mine), flush=True)
        assert mine[LOG]["input"] == "slog3" and mine[LOG]["input_found_by"] == "its title", mine
        assert mine[LOG]["imported"] == "file" and mine[COOL]["imported"] == "folder", mine
        assert mine[WARM]["input"] == "cineon", mine

    checks.check("an agent's grade looks lists the imported looks, what each is made for and how that is known",
                 agent_lists)

    def remove():
        got = in_window("import os\nfrom nolgia_resolve import panel\ngw = panel.current.gradewin\n"
                        "entry = next(v for k, v in gw.rows if k == 'lut' and v['name'] == %r)\n"
                        "gw._selected_row = lambda: ('lut', entry)\n"
                        "gw.remove_look()\ndel gw._selected_row\n"
                        "result = {'status': gw.items['GradeStatus'].Text, 'still_listed': [v['name'] for k, v in "
                        "gw.rows if k == 'lut' and v['name'].startswith('TEST NOLGIA')], "
                        "'file_there': os.path.isfile(entry['path'])}" % WARM)
        numbers["remove"] = got
        print("  %s" % json.dumps(got), flush=True)
        assert WARM not in got["still_listed"] and got["file_there"], got
        assert "The file stays where it is" in got["status"], got

    checks.check("Remove from the list: the look goes off the list, the file stays", remove)

    def closes():
        assert in_window("import nolgia_resolve\nresult = nolgia_resolve.close_window()") is True
        end = time.time() + 60
        while time.time() < end and not os.path.exists(done):
            time.sleep(0.5)
        assert os.path.exists(done) and open(done, encoding="utf-8").read().startswith("ended")

    checks.check("close the NOLGIA window", closes)
    log = window_log()
    numbers["log"] = [l for l in log.splitlines() if "Import a look" in l or "hit a bug" in l][-12:]
    if state["run"] is not None and state["run"].poll() is None:
        state["run"].kill()
    server.stop()
    return finish(checks, work, opts, started, numbers, state, projects, project)


def finish(checks, work, opts, started, numbers, state, projects, project):
    def delete():
        res = projects("delete", project)
        assert res.get("ok"), res
        print("  deleted %s; none of this kit's projects left" % res.get("deleted"), flush=True)

    if state.get("proc") is not None:
        checks.check("delete the throwaway project", delete)

        def quits():
            projects("quit")
            end = time.time() + 90
            while time.time() < end and any(p[1] == "Resolve.exe" for p in pr.resolve_processes()):
                time.sleep(2)
            left = [p for p in pr.resolve_processes() if p[2] >= state["since"]]
            if left:
                for pid, _name, _ in left:  # this kit's own Resolve and its script processes only
                    subprocess.run(["taskkill.exe", "/PID", pid, "/F"], capture_output=True, cwd="/mnt/c")
                raise AssertionError("Resolve did not quit; ended its processes %s" % left)

        checks.check("quit the Resolve this kit started", quits)
        numbers["resolve_processes_left"] = pr.resolve_processes()
    folder, before = state.get("strength_dir"), state.get("strength_before")
    if folder and os.path.isdir(folder):  # the strength DCTLs the grade wrote for this run's looks only
        added = sorted(n for n in set(os.listdir(folder)) - (before or set()) if n.startswith("TEST NOLGIA"))
        for name in added:
            shutil.rmtree(os.path.join(folder, name), ignore_errors=True)
        if before is None and not os.listdir(folder):
            os.rmdir(folder)
        numbers["strength_dctls_removed"] = added
    if opts.out:
        os.makedirs(opts.out, exist_ok=True)
        for path in numbers.get("photos", []):
            if os.path.isfile(path):
                shutil.copy(path, opts.out)
        numbers["photos"] = [os.path.join(opts.out, os.path.basename(p)) for p in numbers.get("photos", [])]
        with open(os.path.join(opts.out, "numbers.json"), "w") as handle:
            json.dump(numbers, handle, indent=1, default=str)
    print("NUMBERS " + json.dumps(numbers, default=str), flush=True)
    return e2e.finish(checks, work, opts, started)


if __name__ == "__main__":
    sys.exit(main())
