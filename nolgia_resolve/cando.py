# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""What NOLGIA can do here (NOL-2867): the area of the NOLGIA window that lays
out what the plugin does, beside the chat.

People looked for the plugin's looks and corrections in DaVinci Resolve's own
menus (a node's LUT menu > NOLGIA Grade). This area names every group of what
the plugin can do, one button each, and each button opens or runs what is
already there:

- the NOLGIA Grade window (gradewin.py), which runs here with no NOLGIA
  credits and no sign in;
- the Grade window's Add all looks to the LUT list, so a node's LUT menu has
  every look;
- for what only NOLGIA Agent does here (the command kinds in core/commands.py
  that need the NOLGIA library or a NOLGIA sign in: import_asset, export and
  preview, open and save, dit), a request put in the chat box for the person
  to change and send. Nothing is sent without their Send. These show before
  the first message of a chat, in place of the chat's examples (panel.py,
  _draw_can_do), so the window still fits its minimum height.
"""

from collections import namedtuple

TITLE = "What NOLGIA can do here"
HIDE = "Hide"
SHOW = "Show"
TOGGLE_TIP = "Hide this list to give the chat more room. Show brings it back. Grade stays beside the chat meanwhile."

# What a click does.
GRADE = "grade"        # opens the NOLGIA Grade window
LUT_MENU = "lut_menu"  # opens the Grade window and runs its Add all looks to the LUT list
REQUEST = "request"    # puts `text` in the chat box (needs a sign in, as the chat does)

Entry = namedtuple("Entry", "id label kind tip text")

ASK = " A click puts the request in the box below: change it if you like, then Send."

ENTRIES = (
    Entry("CanGrade", "Grade: looks and correction", GRADE,
          "Opens NOLGIA Grade: NOLGIA's film looks and your own LUTs, each with a picture of your clip, a preview on "
          "the clip, Strength, each clip's camera, output gamma, a clip to match to, pictures to match to, balance and "
          "exposure, the skin line, Correct and grade, and Change look only. It runs here, with no NOLGIA credits and "
          "no sign in. For "
          "film steps (halation, vignette, sky and more), ask NOLGIA Agent.", None),
    Entry("CanLutMenu", "Add looks to the LUT menu", LUT_MENU,
          "Puts every NOLGIA look and its 10% strength steps in DaVinci Resolve's LUT list, so a node's LUT menu has "
          "them: right-click a node > LUT > NOLGIA Grade > Looks. It runs here, with no NOLGIA credits. NOLGIA Grade "
          "opens to say how it went.", None),
    Entry("CanBringIn", "Bring in from NOLGIA", REQUEST,
          "Asks NOLGIA Agent: your NOLGIA clips, images and sound, a NOLGIA project's media, or a NOLGIA color preset "
          "as a LUT, into a bin or onto the timeline." + ASK,
          "Bring my newest NOLGIA clip into this project and add it to the end of the timeline."),
    Entry("CanSendOut", "Send to NOLGIA", REQUEST,
          "Asks NOLGIA Agent: this frame as a PNG, or the timeline or a part of it as an MP4, into your NOLGIA "
          "library." + ASK,
          "Export the current frame as a PNG to my NOLGIA library."),
    Entry("CanProject", "Open or save a project", REQUEST,
          "Asks NOLGIA Agent: save the open project, or open another one by its name (NOLGIA asks you before it "
          "opens one)." + ASK,
          "Save this project."),
    Entry("CanCards", "Copy camera cards", REQUEST,
          "Asks NOLGIA Agent: copy camera cards to one to three drives and check every copy (DIT), with the NOLGIA "
          "CLI on this computer. NOLGIA asks you before it copies." + ASK,
          "Copy my camera cards to my drives, check every copy and give me the DIT report."),
)

BY_ID = dict((e.id, e) for e in ENTRIES)

# Two buttons to a row: the Grade window's two first, then NOLGIA Agent's.
ROWS = (("CanGrade", "CanLutMenu"), ("CanBringIn", "CanSendOut"), ("CanProject", "CanCards"))

# Under the buttons. A node's LUT menu has a look once a grade used it, or every look after Add looks to the LUT
# menu (grading/library.py installs them when they are needed, never all at start).
NOTE = ("The same looks are in a node's LUT menu: LUT > NOLGIA Grade > Looks, once used or after Add looks to the "
        "LUT menu.")

REQUEST_TEXTS = tuple(e.text for e in ENTRIES if e.kind == REQUEST)
