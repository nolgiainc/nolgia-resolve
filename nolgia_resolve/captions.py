# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Captions built from words and their times (the `subtitles` command,
NOL-3311).

DaVinci Resolve hears every word with its time, and its own captions break
where the line is full: "of the Little Bighorn, June 25, 1876. His" and then
"kind treatment". These captions end where a sentence or a clause ends, stay
up long enough to read, and never leave one lost word on a caption of its
own. Nothing here talks to DaVinci Resolve.

A word is a dict: start and end (seconds), text (as DaVinci Resolve writes
it, with the space before it when there is one), speaker.
"""

import math
import re

LINE_CHARS = 42             # the usual most for a wide picture
NARROW_LINE_CHARS = 26      # for a tall picture
WIDE_LETTERS = 0.45         # Chinese, Japanese and Korean letters are twice as wide
LINES = 2
LONGEST = 6.5               # seconds a caption stays up
SHORTEST = 1.0
READ = 17.0                 # letters a second people read without a hurry
LINGER = 0.6                # seconds a caption may stay after its last word
PAUSE = 0.9                 # a pause this long ends a caption
SILENCE = "(...)"

ENDS = re.compile(r"[.!?\u2026\u3002\uff01\uff1f][\"'\u2019\u201d)\]]*$")
CLAUSE = re.compile(r"[,;:\u3001\uff0c\uff1b\uff1a\u2014][\"'\u2019\u201d)\]]*$")
WIDE = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]")
CLOSES = re.compile(r"^[^\w\s\"'\u2018\u201c(\[\u300c\u300e\uff08]")     # nothing starts with such a sign
# Words that belong to the next one: a caption or a line does not end on them.
TIES = frozenset("""a an the and or but nor so of to in on at by for from with as than that which who whose if when while
because is are was were be been am has have had do does did will would can could should may might must not no my your his
her its our their this these those very mr mrs ms dr st un una el la los las de del y o que en por para con le les des du
et ou que qui dans sur pour avec der die das ein eine und oder zu im am auf mit von il lo gli di e che per""".split())


# A point that ends no sentence: "1.", "D.T.G.O.", "Mr."
NO_END = re.compile(r"^(\d{1,3}|(\w\.)*\w|mr|mrs|ms|dr|st|vs|no|sr|jr|prof|etc)\.$", re.I)


def ends(text):
    """Whether a sentence ends with this word."""
    bare = text.strip().lstrip("\"'\u2018\u201c([")
    return bool(ENDS.search(bare)) and not NO_END.match(bare)


def clean(words):
    """The spoken words in order, without DaVinci Resolve's silences."""
    out = []
    for w in words:
        text = str(w.get("text") or "")
        if not text.strip() or text.strip() == SILENCE:
            continue
        start, end = float(w["start"]), float(w["end"])
        if out and start < out[-1]["end"]:
            start = out[-1]["end"]
        out.append({"start": start, "end": max(end, start), "text": text, "speaker": w.get("speaker")})
    return out


def joined(words):
    return re.sub(r"\s+", " ", "".join(w["text"] if w["text"][:1].isspace() or n == 0 or WIDE.search(w["text"])
                                       or not _spaced(words) else " " + w["text"]
                                       for n, w in enumerate(words))).strip()


def _spaced(words):
    """Whether the words carry their own spaces. A list without any (words an
    agent wrote) gets them."""
    return not any(w["text"][:1].isspace() for w in words[1:])


def width(text):
    """Letters, with a wide one counted as two."""
    return len(text) + len(WIDE.findall(text))


def _bare(text):
    return re.sub(r"[^\w']", "", text, flags=re.U).lower()


def _ties(text):
    """Whether a word belongs to the one after it."""
    return _bare(text) in TIES or bool(re.match(r"^\d{1,3}\.$", text.strip()))


def split_lines(text, chars, lines=LINES):
    """The caption on one or two lines, or None when it does not fit. The
    break comes after a comma or before a small word, near the middle."""
    if width(text) <= chars:
        return [text]
    if lines < 2:
        return None
    best = None
    if " " in text:
        spots = [(m.start(), m.end()) for m in re.finditer(" ", text)]
    elif WIDE.search(text):
        spots = [(n, n) for n in range(1, len(text)) if not CLOSES.match(text[n])]
    else:
        return None     # one long word stays whole
    for a, b in spots:
        top, low = text[:a], text[b:]
        if width(top) > chars or width(low) > chars:
            continue
        cost = abs(width(top) - width(low)) / float(chars)
        if CLAUSE.search(top) or ends(top.rsplit(" ", 1)[-1]):
            cost -= 0.5
        if _ties(top.rsplit(" ", 1)[-1]):
            cost += 0.6
        if width(top) > width(low):
            cost += 0.05
        if best is None or cost < best[0]:
            best = (cost, [top, low])
    return best[1] if best else None


def build(words, chars=LINE_CHARS, lines=LINES):
    """[{start, end, lines, speaker}] for the words, in seconds."""
    words = clean(words)
    n = len(words)
    if not n:
        return []
    costs = [0.0] + [math.inf] * n      # the best way to caption the first i words
    back = [0] * (n + 1)
    for i in range(n):
        if costs[i] == math.inf:
            continue
        for j in range(i + 1, n + 1):
            own = words[i:j]
            if j - i > 1 and (own[-1]["speaker"] != own[-2]["speaker"] or own[-1]["start"] - own[-2]["end"] > PAUSE):
                break
            if own[-1]["end"] - own[0]["start"] > LONGEST and j - i > 1:
                break
            text = joined(own)
            shown = split_lines(text, chars, lines)
            if shown is None:
                if j - i > 1:
                    break
                shown = [text]      # one word longer than a line: nothing to break
            total = costs[i] + _cost(words, i, j, text, shown, chars)
            if total < costs[j]:
                costs[j], back[j] = total, i
    cuts, j = [], n
    while j > 0:
        cuts.append((back[j], j))
        j = back[j]
    out = []
    for i, j in reversed(cuts):
        text = joined(words[i:j])
        out.append({"start": words[i]["start"], "end": words[j - 1]["end"], "speaker": words[i]["speaker"],
                    "lines": split_lines(text, chars, lines) or [text]})
    return timed(out)


def _cost(words, i, j, text, shown, chars):
    """What a caption of the words i to j costs: less is better."""
    last, following = words[j - 1], words[j] if j < len(words) else None
    cost = 1.0
    if following is not None and CLOSES.match(following["text"]):
        cost += 8.0
    pause = following["start"] - last["end"] if following else 9.0
    if following is not None and following["speaker"] == last["speaker"]:
        if ends(last["text"]):
            pass
        elif CLAUSE.search(last["text"]):
            cost += 0.7
        elif pause > 0.35:
            cost += 1.2
        else:
            cost += 2.6
            if _ties(last["text"]):
                cost += 2.0
    # A sentence that ends inside the caption, with the next one begun.
    for k in range(i, j - 1):
        if ends(words[k]["text"]):
            whole = ends(last["text"])
            cost += 0.9 if whole else 3.0
    room = min(pause, LINGER) if following else LINGER
    up = last["end"] - words[i]["start"] + max(0.0, room)
    if up < SHORTEST:
        cost += 3.0 * (SHORTEST - up)
    speed = width(text) / max(up, 0.2)
    if speed > READ:
        cost += min(3.0, (speed - READ) / 6.0)
    if j - i <= 2 and not (ends(last["text"]) and (i == 0 or ends(words[i - 1]["text"]))):
        cost += 2.5     # lost words
    if len(shown) > 1:
        cost += 0.25
    return cost


def timed(captions, gap=0.0):
    """Captions stay up a little after the last word, long enough to read, and
    never over the next one."""
    for n, c in enumerate(captions):
        limit = captions[n + 1]["start"] - gap if n + 1 < len(captions) else math.inf
        letters = sum(width(line) for line in c["lines"])
        want = max(c["end"] + LINGER / 2.0, c["start"] + SHORTEST, min(c["start"] + letters / READ, c["end"] + LINGER))
        if limit - want < 0.25:
            want = limit if limit - c["end"] < 1.0 else want    # no flicker between two captions
        c["end"] = max(min(want, limit), c["start"] + 0.04)
    return captions


def in_frames(captions, fps):
    """The same captions in whole frames, one never over the next."""
    out = []
    for c in captions:
        start = int(round(c["start"] * fps))
        end = max(start + 1, int(round(c["end"] * fps)))
        if out and start < out[-1]["end_frame"]:
            out[-1]["end_frame"] = max(out[-1]["start_frame"] + 1, start)
            start = max(start, out[-1]["end_frame"])
            end = max(end, start + 1)
        out.append(dict(c, start_frame=start, end_frame=end))
    return out


def _stamp(frame, fps):
    # Up to the next millisecond: a time just under a frame would be read as
    # the frame before.
    ms = int(math.ceil(frame * 1000.0 / fps - 1e-6))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def srt(captions, fps, zero=0):
    """An SRT file's text, with the frame `zero` at 00:00:00,000."""
    return "\n".join("%d\n%s --> %s\n%s\n" % (n + 1, _stamp(c["start_frame"] - zero, fps),
                                              _stamp(c["end_frame"] - zero, fps), "\n".join(c["lines"]))
                     for n, c in enumerate(captions))


def sentences(words):
    """The words as whole sentences, with their times, for cutting on speech."""
    out, own = [], []
    for w in clean(words):
        if own and (w["speaker"] != own[-1]["speaker"] or w["start"] - own[-1]["end"] > 2.0):
            out.append(own)
            own = []
        own.append(w)
        if ends(w["text"]):
            out.append(own)
            own = []
    if own:
        out.append(own)
    return [{"start": o[0]["start"], "end": o[-1]["end"], "speaker": o[0]["speaker"], "text": joined(o)} for o in out]
