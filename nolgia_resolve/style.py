# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""How NOLGIA's windows in DaVinci Resolve look (NOL-2876): the one main button, the quiet buttons, section labels,
small notes, the 1 px rule and the chat box's frame, as Qt style sheets on single widgets.

Rules (NOL-2128's checklist, shared with the Final Cut and Premiere plugins):

- One filled button per window, in Backlight Blue #6CCFFF with dark text #0A0D14 (11.1:1), for the action that
  matters there: Send, Correct and grade, Run code. Every other button is a quiet bordered pill.
- Groups read by space: 4 px from a label to its control, 8 px within a group, 16 px between groups; a 1 px rule
  or a small label in capitals heads a group (UIManager's groups have no fill or border).
- No text under 8 pt; every color here passes 4.5:1 on Resolve's #28282E.

All of these were seen drawing in DaVinci Resolve 21.1.1's UIManager on Windows 11 (NOL-2876 stage 1, probe 1): a
filled button with round ends, a bordered label, a 1 px rule, a neutral frame on a text box, 8 pt and 11 pt type.
Never a Flat button, a TabBar or a read of a widget's Font: one of those crashed that Resolve (stage 1, run A).
"""

ACCENT = "#6CCFFF"          # Backlight Blue, the brand bible's one accent: the main button only
ON_ACCENT = "#0A0D14"
TEXT = "#D8D8DC"
SECONDARY = "#A2A2A8"       # 6.0:1 on #28282E
EDGE = "#4A4A52"
RULE_COLOR = "#3A3A42"

# The one main button of a window.
MAIN_BUTTON = ("QPushButton { background-color: %(a)s; color: %(on)s; border: 1px solid %(a)s; border-radius: 11px; "
               "padding: 4px 16px; font-weight: bold; } "
               "QPushButton:pressed { background-color: #9BDEFF; border-color: #9BDEFF; } "
               "QPushButton:disabled { background-color: #35505E; color: #8A99A3; border-color: #35505E; }"
               % {"a": ACCENT, "on": ON_ACCENT})
# Every other button: a bordered pill, smaller than Resolve's own so a row of them fits the window. No hover style:
# hover shows nothing but tooltips (NOL-2876 section 7, rule 26).
QUIET_BUTTON = ("QPushButton { background-color: transparent; color: %(t)s; border: 1px solid %(e)s; "
                "border-radius: 10px; padding: 3px 10px; font-size: 8pt; } "
                "QPushButton:pressed { background-color: #3A3A42; } "
                "QPushButton:disabled { color: #6E6E74; border-color: #3A3A42; }" % {"t": TEXT, "e": EDGE})
# A group's heading: small capitals in the secondary color (set with Font: 8 pt, bold).
SECTION_LABEL = "QLabel { color: %s; }" % SECONDARY
# A note under a control: the secondary color (set with Font: 8 pt).
NOTE_LABEL = "QLabel { color: %s; }" % SECONDARY
# A 1 px line between groups.
RULE = "QLabel { background-color: %s; }" % RULE_COLOR
RULE_MAX = [16777215, 1]
# The chat box: a neutral frame, never Resolve's red focus frame, which reads as an error.
BOX_FRAME = ("QTextEdit { border: 1px solid #44464D; border-radius: 3px; } "
             "QTextEdit:focus { border: 1px solid #62656E; }")

SMALL_PT = 8
