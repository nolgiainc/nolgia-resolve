#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Runs tests/wayforward_resolve.py on a Mac against the DaVinci Resolve already
open (bring Resolve to the front first). Changes nothing in the repository: the Windows-only
parts (the program paths and the window photograph) are replaced here."""
import os, sys
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tests"))
sys.path.insert(0, REPO)
os.environ.update({
    "RESOLVE_SCRIPT_API": "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting",
    "RESOLVE_SCRIPT_LIB": "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so",
    "PYTHONPATH": "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules/",
})
import e2e_resolve as e2e
import requests_resolve as rq
APP = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents"
e2e.DEFAULTS["win"] = (APP + "/Resources/ResolvePython/ResolvePython", APP + "/MacOS/Resolve")
# The NOLGIA window only, by its window number (screencapture -l), as a BMP.
rq.CAPTURE = r'''
import json, os, subprocess, sys
title, path = sys.argv[1], sys.argv[2]
# Every window on screen as "number<TAB>owner<TAB>name" (macOS shows the names
# only to a program allowed to record the screen).
LIST = """
ObjC.import("CoreGraphics");
const list = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly, 0)));
list.map(w => [w.kCGWindowNumber, w.kCGWindowOwnerName || "", w.kCGWindowName || ""].join("\\t")).join("\\n");
"""
out = {"found": False}
for line in subprocess.run(["osascript", "-l", "JavaScript", "-e", LIST], capture_output=True, text=True).stdout.splitlines():
    number, _, rest = line.partition("\t")
    owner, _, name = rest.partition("\t")
    if name.strip() == title and "Resolve" in owner:
        png = path + ".png"
        subprocess.run(["screencapture", "-x", "-o", "-l", number, png], check=True)
        subprocess.run(["sips", "-s", "format", "bmp", png, "--out", path], check=True, capture_output=True)
        os.remove(png)
        out = {"found": os.path.isfile(path), "window": owner}
        break
print("CAPTURE " + json.dumps(out))
'''
import wayforward_resolve as wf
# Pictures and numbers go to the folder given as the first argument.
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "wayforward-out")
sys.argv = ["wayforward_resolve.py", "--use-running", "--keep", "--out", OUT]
sys.exit(wf.main())
