# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The arguments of `sync`, `transcribe`, `subtitles` and `scene_cuts`, checked
before anything in DaVinci Resolve is touched."""

from .core.commands import CommandError, _bool, _int, _str


def validate_args(kind, args):
    out = {"timeline": _str(args, "timeline")}
    if kind == "sync":
        out["action"] = _str(args, "action", choices=("find", "sync")) or "find"
    elif kind == "scene_cuts":
        out["action"] = _str(args, "action", choices=("find", "cut")) or "find"
        return out
    else:
        out["language"] = _str(args, "language")
        if out["language"] and not (2 <= len(out["language"]) <= 8 and out["language"].replace("-", "").isalpha()):
            raise CommandError("`language` is a language code such as en, es or ja.")
    out["leave_tracks"] = _tracks(args, "leave_tracks")
    if kind == "transcribe":
        out["words"] = _bool(args, "words")
    if kind == "subtitles":
        out["chars"] = _int(args, "chars", 10, 60)
        out["lines"] = _int(args, "lines", 1, 2)
        out["captions"] = _captions(args, "captions")
    return out


def _tracks(args, key):
    """Tracks such as ["A4", "V3"], or None when they are not given. An empty
    list is an answer too: no track."""
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 99 or not all(
            isinstance(t, str) and t[:1] in ("A", "V") and t[1:].isdigit() and 1 <= int(t[1:]) <= 99 for t in value):
        raise CommandError("`%s` lists tracks such as \"A4\" or \"V3\"." % key)
    return ["%s%d" % (t[0], int(t[1:])) for t in value]


def _captions(args, key):
    """Captions the agent wrote itself: {start_seconds, end_seconds, text}."""
    value = args.get(key)
    if value is None:
        return None
    wrong = CommandError("`%s` lists 1 to 5000 captions, each {start_seconds, end_seconds, text}, where the end comes "
                         "after the start." % key)
    if not isinstance(value, list) or not 1 <= len(value) <= 5000:
        raise wrong
    out = []
    for row in value:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or len(row["text"]) > 1000:
            raise wrong
        times = [row.get("start_seconds"), row.get("end_seconds")]
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) for t in times) or not 0 <= times[0] < times[1]:
            raise wrong
        out.append({"start_seconds": float(times[0]), "end_seconds": float(times[1]), "text": row["text"]})
    if not any(row["text"].strip() for row in out):
        raise wrong
    return out
