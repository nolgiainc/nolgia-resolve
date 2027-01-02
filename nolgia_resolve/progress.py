# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The person's requests, and how far each one has got (NOL-2875).

A request is what the person asked for:

- a message to NOLGIA Agent in the chat (one turn, from Send until its reply),
- a click in the NOLGIA Grade window,
- a burst of commands from an agent outside this window (Claude, Cursor and
  the like, through NOLGIA's MCP server), or from NOLGIA Agent with no chat
  turn running here (a chat on nolgia.ai): a burst ends once its steps are
  done and no new one came for BURST_GAP_SECONDS.

The commands that carry a request out are its steps. The NOLGIA window shows
one line for the request that matters now (`line()`): working (on which step,
for how long), waiting for the person (a request to approve, a question to
answer), finished with a short summary, failed with what failed and a way
forward, or stopped. A failed step shows on that line even while the request
goes on. Details (once the Activity list) shows each request with its steps
under it (`details()`).

The steps come from the activity list (TrackedActivity, written by the worker
thread, the main thread's executor and the Grade window) and from what each
command returned (`step_done`, from runtime.Controller._run_ticket). The chat
turns come from core/chat.py's rows, read on Resolve's main thread
(`watch_chat`). core/ is the Blender plugin's and stays the same there, so
none of this is in it. Safe to use from any thread.
"""

import re
import threading
import time

from . import wayforward
from .core.chat import failure_text, format_reply
from .core.commands import ActivityLog

WORKING = "working"
WAITING = "waiting"
FINISHED = "finished"
FAILED = "failed"
STOPPED = "stopped"
ANSWERED = "answered"
WORDS = {WORKING: "Working", WAITING: "Waiting for you", FINISHED: "Finished", FAILED: "Failed",
         STOPPED: "Stopped", ANSWERED: "Answered"}
# A request the person settled with Deny, or an approval nobody gave in time,
# is no failure (NOL-2876, the same words as the Premiere plugin): it is
# Stopped, with the gray square, and its word says which.
DENIED = "Denied"
NOT_ANSWERED = "Not answered in time"
# How core/mainthread.py ends a step the person denied, or one nobody approved
# in time (core/ is the Blender plugin's too, so its words are matched here).
DENIED_DETAIL = "The person at DaVinci Resolve clicked Deny, so this did not run."
NOT_ANSWERED_DETAIL = "Nobody approved this in DaVinci Resolve in time, so it did not run."
# What a request waiting for the person asks, by the kind of command; who
# asks is NOLGIA Agent, or "Your agent" for the person's own.
ASKS = {"run": "asks to run code in DaVinci Resolve", "dit": "asks to copy your cards",
        "open": "asks to open another project", "import_asset": "asks to bring a file in",
        "export": "asks to export", "save": "asks to save the project", "grade": "asks to grade clips",
        "grade_scenes": "asks to grade clips",
        "sync": "asks to sync cameras and sound", "transcribe": "asks to read what people say",
        "subtitles": "asks to add subtitles", "scene_cuts": "asks to find the scene cuts",
        "info": "asks to read the project", "preview": "asks to make a preview still"}
ASKS_ELSE = "asks before it goes on"
ANSWER_HERE = "Answer it in the NOLGIA request window."
# A step's word in Details where it differs from the activity list's (core/commands.py): a step called off has the
# gray square, so it says Stopped, as a request does.
STEP_WORDS = {"cancelled": WORDS[STOPPED]}

# Where a request came from.
CHAT = "chat"
GRADE = "grade"
OUTSIDE = "outside"
AGENT = "agent"
# The Grade window writes its own clicks to the activity list as the caller
# "you" (gradewin.py).
GRADE_CALLER = "you"

# A step is done with one of these; "received", "running" and "approval" are
# still under way.
SETTLED = ("succeeded", "failed", "cancelled", "expired")
FAILURES = ("failed", "expired")

BURST_GAP_SECONDS = 90.0
KEEP_REQUESTS = 20
SUMMARY_CHARS = 120
DETAIL_CHARS = 110
TITLE_CHARS = 60

# Each command kind in plain words: what it is doing, what it did, and its
# name when it fails. Kinds not listed use their own name.
DOING = {"info": "reading the project", "run": "running code", "preview": "making a preview still",
         "import_asset": "bringing a file in", "export": "exporting", "save": "saving the project",
         "open": "opening a project", "dit": "copying camera media", "grade": "grading clips",
         "grade_lut": "grading clips with a LUT", "grade_fx": "setting up effects",
         "grade_ref": "grading clips to match pictures", "grade_scenes": "grading clips",
         "sync": "comparing the sound of the clips", "transcribe": "listening to the timeline",
         "subtitles": "making subtitles", "scene_cuts": "looking for scene cuts"}
DONE = {"info": "read the project", "run": "ran code", "preview": "made a preview still",
        "import_asset": "brought a file in", "export": "exported the timeline", "save": "saved the project",
        "open": "opened a project", "dit": "copied camera media", "grade": "graded clips",
        "grade_lut": "graded clips with a LUT", "grade_fx": "set up effects",
        "grade_ref": "graded clips to match pictures", "grade_scenes": "graded clips",
        "sync": "compared the sound of the clips", "transcribe": "read what people say",
        "subtitles": "made subtitles", "scene_cuts": "looked for scene cuts"}
NAMES = {"info": "Reading the project", "run": "Running code", "preview": "The preview",
         "import_asset": "Bringing a file in", "export": "The export", "save": "Saving the project",
         "open": "Opening a project", "dit": "Copying camera media", "grade": "Grading",
         "grade_lut": "Grading with a LUT", "grade_fx": "Setting up effects",
         "grade_ref": "Grading to match pictures", "grade_scenes": "Grading",
         "sync": "The sync", "transcribe": "The transcript", "subtitles": "The subtitles",
         "scene_cuts": "Looking for scene cuts"}
# What the person can do after a step failed, by where the request came from.
WAY_FORWARD = {CHAT: "NOLGIA Agent got the error.", AGENT: "NOLGIA Agent got the error.",
               OUTSIDE: "Your agent got the error.",
               GRADE: "Try again from the Grade window once that is fixed."}
TITLES = {OUTSIDE: "Outside agent", AGENT: "NOLGIA Agent"}


class Step(object):
    def __init__(self, command_id, kind, at):
        self.id = command_id
        self.kind = kind
        self.status = "received"
        self.detail = ""
        self.note = ""
        self.started = at
        self.ended = None
        # Whether it waited for the person's OK, and how that ended: DENIED,
        # NOT_ANSWERED or None (approved, or it never asked).
        self.asked = False
        self.answer = None


def answered(step):
    """Whether the person settled this step with Deny, or it waited for their OK too long: no failure."""
    return step.answer is not None


def _failed(step):
    return step.status in FAILURES and not answered(step)


class Request(object):
    def __init__(self, number, source, title, at):
        self.number = number
        self.source = source
        self.title = title
        self.started = at
        self.ended = None
        self.last_at = at
        self.steps = []
        # A chat turn: the message, NOLGIA's id of its reply, and how the
        # reply ended (None while it runs; "complete", "failed",
        # "interrupted", "refused" when NOLGIA did not take the message,
        # "signed_out" when the sign-in ended while it was on its way,
        # "gone" when the chat was started again before it answered).
        self.text = ""
        self.agent_id = None
        self.reply = None
        self.summary = ""
        self.failure = ""
        self.error_code = None
        self.question = False
        self.answered = False
        self.working = ""


class Progress(object):
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.RLock()
        self._requests = []      # oldest first
        self._by_step = {}       # command id -> Request
        self._numbers = 0
        self._chat = None        # the chat turn running, sent from here or found running
        self._seen_replies = set()
        self.version = 0

    # ------------------------------------------------------------ steps

    def step_added(self, command_id, kind, caller=""):
        """A command came in (the worker thread) or the Grade window started one."""
        with self._lock:
            now = self.clock()
            if caller == GRADE_CALLER:
                request = self._new(GRADE, "Grade window", now)
            elif caller == "agent" and self._chat is not None:
                request = self._chat
            else:
                request = self._burst(AGENT if caller == "agent" else OUTSIDE, now)
            step = Step(command_id, kind, now)
            request.steps.append(step)
            request.last_at = now
            request.ended = None
            self._by_step[command_id] = request
            self.version += 1

    def step_updated(self, command_id, status, detail=""):
        with self._lock:
            request = self._by_step.get(command_id)
            if request is None:
                return
            step = next((s for s in request.steps if s.id == command_id), None)
            if step is None:
                return
            now = self.clock()
            was = step.status
            step.status = status
            if detail:
                step.detail = detail.strip().splitlines()[-1][:200] if detail.strip() else ""
            if status == "approval":
                step.asked = True
            elif step.asked and step.answer is None and status in FAILURES:
                if step.detail == DENIED_DETAIL:
                    step.answer = DENIED
                elif step.detail == NOT_ANSWERED_DETAIL or (status == "expired" and was == "approval"):
                    # Expired while it still waited for the OK. One the person approved that ran and then
                    # expired is a real failure.
                    step.answer = NOT_ANSWERED
            if request.source == GRADE and status == "running" and step.detail and request.title == "Grade window":
                request.title = "Grade window: " + step.detail
            if status in SETTLED:
                step.ended = now
            request.last_at = now
            if request.source != CHAT and self._state(request) not in (WORKING, WAITING):
                request.ended = now
            elif request.source == CHAT and request.reply is not None and self._state(request) != WORKING:
                request.ended = request.ended or now
            self.version += 1

    def step_done(self, command_id, kind, result):
        """What a command returned, as a few plain words for its row and the
        request's summary (Resolve's main thread, before NOLGIA gets it)."""
        note = done_note(kind, result)
        with self._lock:
            request = self._by_step.get(command_id)
            step = next((s for s in request.steps if s.id == command_id), None) if request else None
            if step is not None and note:
                step.note = note
                self.version += 1

    # ------------------------------------------------------------- chat

    def chat_sent(self, text):
        """The person sent a message from this window, and the chat took it
        to send (core/chat.py's send() returned True)."""
        with self._lock:
            now = self.clock()
            for request in self._requests:
                if request.source == CHAT and request.question and not request.answered:
                    request.answered = True
            if self._chat is not None:
                self._end_chat(self._chat, "gone", now)
            request = self._new(CHAT, _shorten(text, TITLE_CHARS) or "A message to NOLGIA Agent", now)
            request.text = str(text or "").strip()
            self._chat = request
            self.version += 1

    def watch_chat(self, view, rows, sending):
        """Follow the chat turn (Resolve's main thread, on each change):
        `view` is core/chat.py's view(), `rows` its messages() (oldest
        first), `sending` its `sending`, read before `rows`."""
        with self._lock:
            now = self.clock()
            kept = isinstance(view, dict) and bool(view.get("kept_for_sign_in"))
            last = self._requests[-1] if self._requests else None
            if kept and last is not None and last.source == CHAT and last.reply == "refused":
                # The chat thread ends the send a moment before it says the
                # sign-in ended: a look in between took it for a refusal.
                last.reply = "signed_out"
                self.version += 1
            by_id = {r.get("id"): r for r in rows if isinstance(r, dict)}
            pending = [r for r in rows if isinstance(r, dict) and r.get("role") == "agent"
                       and r.get("status") == "pending"]
            request = self._chat
            if request is not None and request.agent_id is None:
                if sending:
                    request.working = "sending your message"
                    return
                reply = self._reply_to(request.text, rows)
                if reply is not None:
                    request.agent_id = reply.get("id")
                    self._seen_replies.add(request.agent_id)
                else:
                    # NOLGIA did not take it: the box has the message back and
                    # the notice says why (or a turn started elsewhere runs).
                    # The sign-in ended meanwhile: the message waits for Sign
                    # in, and the box and the note are hidden till then.
                    self._end_chat(request, "signed_out" if kept else "refused", now)
                    request = None
            if request is None and pending and pending[-1].get("id") not in self._seen_replies:
                # A turn this window did not send: running when the window
                # connected, or sent on nolgia.ai.
                reply = pending[-1]
                asked = by_id.get(reply.get("user_message_id"))
                if asked is None:
                    asked = next((r for r in reversed(rows) if isinstance(r, dict) and r.get("role") == "user"), None)
                text = str((asked or {}).get("content") or "").strip()
                request = self._new(CHAT, _shorten(text, TITLE_CHARS) or "A NOLGIA Agent chat turn", now)
                request.text = text
                request.agent_id = reply.get("id")
                self._seen_replies.add(request.agent_id)
                self._chat = request
                self._adopt_agent_burst(request, now)
            if request is None:
                return
            row = by_id.get(request.agent_id)
            if row is None and isinstance(view, dict) and view.get("loaded") is False:
                # The chat is being read again (the sign-in ended, and the
                # chat comes back after signing in again, NOL-2291): the
                # reply goes on on NOLGIA, so the request waits for it.
                return
            if row is None:
                self._end_chat(request, "gone", now)
                return
            status = row.get("status")
            if status == "pending":
                working = _plain_working(view.get("working") if isinstance(view, dict) else None)
                if working != request.working:
                    request.working = working
                    self.version += 1
                return
            request.summary = reply_summary(row.get("content"))
            question = row.get("question")
            request.question = bool(status == "complete" and isinstance(question, dict)
                                    and isinstance(question.get("options"), list))
            if status in ("failed", "interrupted"):
                request.failure = failure_text(row)
                request.error_code = row.get("error_code")
            self._end_chat(request, status if status in ("complete", "failed", "interrupted") else "complete", now)

    def _reply_to(self, text, rows):
        """The reply row of the message just sent: the newest agent row whose
        user_message_id is a user row with this text (core/chat.py merges
        both when NOLGIA took the message)."""
        users = {r.get("id"): r for r in rows if isinstance(r, dict) and r.get("role") == "user"}
        for row in reversed(rows):
            if not isinstance(row, dict) or row.get("role") != "agent" or row.get("id") in self._seen_replies:
                continue
            asked = users.get(row.get("user_message_id"))
            if asked is not None and str(asked.get("content") or "").strip() == text:
                return row
        return None

    def _end_chat(self, request, how, now):
        request.reply = how
        if self._state(request) != WORKING:
            request.ended = now
        if self._chat is request:
            self._chat = None
        self.version += 1

    def _adopt_agent_burst(self, request, now):
        """Steps NOLGIA Agent sent before this window found its turn belong to it."""
        burst = next((r for r in reversed(self._requests) if r is not request), None)
        if burst is None or burst.source != AGENT or not self._open_burst(burst, now):
            return
        request.steps = burst.steps + request.steps
        request.started = min(request.started, burst.started)
        for step in burst.steps:
            self._by_step[step.id] = request
        self._requests.remove(burst)

    # ---------------------------------------------------------- requests

    def _new(self, source, title, now):
        self._numbers += 1
        request = Request(self._numbers, source, title, now)
        self._requests.append(request)
        while len(self._requests) > KEEP_REQUESTS:
            old = self._requests.pop(0)
            if old is self._chat:
                self._requests.insert(0, old)
                break
            for step in old.steps:
                self._by_step.pop(step.id, None)
        return request

    def _open_burst(self, request, now):
        return (any(s.status not in SETTLED for s in request.steps)
                or now - request.last_at <= BURST_GAP_SECONDS)

    def _burst(self, source, now):
        newest = next((r for r in reversed(self._requests) if r.source == source), None)
        if newest is not None and self._open_burst(newest, now) and newest is self._requests[-1]:
            return newest
        return self._new(source, TITLES[source], now)

    def _state(self, request):
        steps = request.steps
        if any(s.status == "approval" for s in steps):
            return WAITING
        unsettled = any(s.status not in SETTLED for s in steps)
        if request.source == CHAT:
            if request.reply is None:
                return WORKING
            if request.reply in ("failed", "refused", "signed_out"):
                return FAILED
            if request.reply in ("interrupted", "gone"):
                return STOPPED
            if unsettled:
                return WORKING
            if request.question:
                return ANSWERED if request.answered else WAITING
            return FINISHED
        if unsettled:
            return WORKING
        if any(_failed(s) for s in steps) and not any(s.status == "succeeded" for s in steps):
            return FAILED
        if steps and (answered(steps[-1]) or not any(s.status == "succeeded" for s in steps)):
            return STOPPED  # the person denied the last thing it asked, or it was called off
        return FINISHED

    def _word(self, request, state):
        """The state's word; for a request the person settled, which: Denied or Not answered in time."""
        if state == STOPPED and request.steps and answered(request.steps[-1]):
            return request.steps[-1].answer
        return WORDS[state]

    # -------------------------------------------------------------- read

    def busy(self):
        """Whether a request is working (its line counts the time)."""
        with self._lock:
            return any(self._state(r) == WORKING for r in self._requests)

    def current(self):
        """The request the line shows: one waiting for an approval, else the
        newest working one, else the one that ended last."""
        with self._lock:
            newest_first = list(reversed(self._requests))
            for request in newest_first:
                if any(s.status == "approval" for s in request.steps):
                    return request
            for request in newest_first:
                if self._state(request) == WORKING:
                    return request
            if not newest_first:
                return None
            return max(newest_first, key=lambda r: (r.ended if r.ended is not None else r.started, r.number))

    def line(self, now=None):
        """The line for the current request, or None before the first one:
        {"state", "word", "rest", "text", "title"}; text is word + rest."""
        with self._lock:
            request = self.current()
            if request is None:
                return None
            now = self.clock() if now is None else now
            state = self._state(request)
            rest = self._rest(request, state, now)
            if state in (WORKING, WAITING):
                # A newer request that failed while this one goes on (a Grade
                # window click during a chat turn): said here too, never hidden.
                newer = [r for r in self._requests if r.number > request.number and self._state(r) == FAILED]
                if newer:
                    rest += " Also failed: %s%s" % (newer[-1].title, self._rest(newer[-1], FAILED, now))
            word = self._word(request, state)
            return {"state": state, "word": word, "rest": rest, "text": word + rest,
                    "title": request.title, "number": request.number}

    def _rest(self, request, state, now):
        failures = self._failures(request)
        if state == WORKING:
            return " for %s: %s.%s" % (clock_text(now - request.started), self._doing(request),
                                       (" " + failures) if failures else "")
        if state == WAITING:
            asked = next((s for s in request.steps if s.status == "approval"), None)
            if asked is not None:
                said = ": %s %s. %s" % ("Your agent" if request.source == OUTSIDE else "NOLGIA Agent",
                                        ASKS.get(asked.kind, ASKS_ELSE), ANSWER_HERE)
            else:
                said = ": NOLGIA Agent asked a question. Pick an answer below or type one."
            return said + ((" " + failures) if failures else "")
        if state == FAILED:
            if request.source == CHAT and request.reply == "refused":
                return ": your message was not sent. It is back in the box, and the note below says why."
            if request.source == CHAT and request.reply == "signed_out":
                return ": " + _lower_first(wayforward.way_forward(wayforward.SEND_SIGN_IN_ENDED)["text"])
            if request.source == CHAT:
                said = request.failure or "NOLGIA Agent could not finish this."
                if request.error_code not in ("insufficient_credits", "access_denied"):
                    said += " Send the message again to try again."
                return ": " + said + ((" " + failures) if failures else "")
            if request.source == GRADE:
                step = request.steps[-1] if request.steps else None
                detail = _sentence(step.detail if step else "") or "the grade did not finish."
                return ": %s %s" % (detail, WAY_FORWARD[GRADE])
            return ": " + failures
        if state == STOPPED:
            if request.reply == "gone":
                return ": the chat changed before NOLGIA Agent answered here."
            done = steps_summary(request.steps)
            last = request.steps[-1] if request.steps else None
            if last is not None and answered(last):
                return ": %s%s" % (_answered_words(last), (" What ran before that stays: %s." % done) if done else "")
            if request.source == CHAT:
                return ": " + ("what ran before that stays: %s." % done if done else "nothing ran in DaVinci Resolve.")
            return ": NOLGIA called off %s." % _count(len(request.steps), "step")
        if state == ANSWERED:
            return ": you answered NOLGIA Agent's question."
        return ": " + self._summary(request) + ((" " + failures) if failures else "")

    def _doing(self, request):
        steps = request.steps
        running = [s for s in steps if s.status not in SETTLED]
        if running:
            step = running[-1]
            return "step %d, %s" % (steps.index(step) + 1, DOING.get(step.kind, step.kind))
        if request.source == CHAT and steps:
            return "%s done, NOLGIA Agent is on the next one" % _count(len(steps), "step")
        if request.source == CHAT:
            return request.working or "NOLGIA Agent is working out what to do"
        return "%s done" % _count(len(steps), "step")

    def _failures(self, request):
        settled = [s for s in request.steps if answered(s)]
        failed = [s for s in request.steps if _failed(s)]
        if not failed:
            # A step the person denied, or did not answer in time, is said as that, never as a failure.
            return _answered_words(settled[-1])[:1].upper() + _answered_words(settled[-1])[1:] if settled else ""
        last = failed[-1]
        name = NAMES.get(last.kind, last.kind)
        detail = _shorten(last.detail.rstrip("."), DETAIL_CHARS) if last.detail else ""
        why = " (%s)" % detail if detail else ""
        if request.source == GRADE:
            return ""  # the Grade window's one step: the failed line says it
        if len(failed) == 1:
            said = "%s failed%s." % (name, why)
        else:
            said = "%d steps failed, the newest: %s%s." % (len(failed), name[0].lower() + name[1:], why)
        return said + " " + WAY_FORWARD.get(request.source, "")

    def _summary(self, request):
        if request.source == GRADE:
            step = request.steps[-1] if request.steps else None
            if step is not None and step.detail:
                return _lower_first(_sentence(step.detail))
        if request.source == CHAT and request.summary:
            return request.summary
        done = steps_summary(request.steps)
        if done:
            return done + "."
        if request.source == CHAT:
            return "NOLGIA Agent answered in the chat."
        return "nothing ran in DaVinci Resolve."

    def details(self, now=None, requests=8, steps_newest=20, steps_older=6):
        """The requests for Details, newest first: each {"number", "title",
        "state", "word", "started", "summary", "steps": [{"time", "kind",
        "code", "status", "detail"}], "earlier": steps left out}; a step's
        code is its status as the activity list has it ("succeeded"), its
        status that in words ("Done"). The newest request
        lists up to `steps_newest` steps, older ones `steps_older` (the
        newest of them)."""
        with self._lock:
            now = self.clock() if now is None else now
            out = []
            newest_first = list(reversed(self._requests))[:requests]
            for i, request in enumerate(newest_first):
                state = self._state(request)
                keep = steps_newest if i == 0 else steps_older
                shown = request.steps[-keep:] if keep else []
                rows = [{"time": s.started, "kind": s.kind, "code": STOPPED if answered(s) else s.status,
                         "status": s.answer or STEP_WORDS.get(s.status) or ActivityLog.STATUS_LABELS.get(s.status,
                                                                                                         s.status),
                         "detail": s.detail if s.status in FAILURES or not s.note else s.note} for s in shown]
                summary = self._rest(request, state, now).lstrip(":. ")
                if state == WORKING and summary.startswith("for "):
                    summary = summary.split(": ", 1)[-1]  # the Time column has when it started
                summary = summary[:1].upper() + summary[1:]
                if state != WORKING and request.ended is not None:
                    summary += " Took %s." % clock_text(request.ended - request.started)
                out.append({"number": request.number, "title": request.title, "state": state,
                            "word": self._word(request, state), "started": request.started, "summary": summary,
                            "steps": rows, "earlier": len(request.steps) - len(shown)})
            return out


class TrackedActivity(ActivityLog):
    """The activity list, telling `progress` of every command and its status."""

    def __init__(self, progress, **kwargs):
        super(TrackedActivity, self).__init__(**kwargs)
        self.progress = progress

    def add(self, command_id, kind, caller=""):
        super(TrackedActivity, self).add(command_id, kind, caller)
        self.progress.step_added(command_id, kind, caller)

    def update(self, command_id, status, detail=""):
        super(TrackedActivity, self).update(command_id, status, detail)
        self.progress.step_updated(command_id, status, detail)


# ------------------------------------------------------------------ words


def done_note(kind, result):
    """A command's result in a few plain words ("graded 12 clips"), or ""."""
    r = result if isinstance(result, dict) else {}
    if kind == "grade_fx":
        clips = r.get("clips")
        return "set up effects on %s" % _count(len(clips), "clip") if isinstance(clips, list) else DONE[kind]
    if kind in ("grade", "grade_lut") or kind.startswith("grade_"):
        if isinstance(r.get("clips"), list):
            return "graded %s" % _count(len(r["clips"]), "clip")
        if isinstance(r.get("changed"), list):
            return "set a look on %s" % _count(len(r["changed"]), "clip")
        return DONE.get(kind, "graded clips")
    if kind == "export":
        name = r.get("filename")
        return "exported %s" % name if isinstance(name, str) and name else DONE[kind]
    if kind == "preview":
        frame = r.get("frame")
        if isinstance(frame, int) and not isinstance(frame, bool):
            return "made a preview still of frame %d" % frame
        return DONE[kind]
    if kind == "import_asset":
        names = r.get("imported")
        if isinstance(r.get("applied_to"), list):
            return "applied a LUT to %s" % _count(len(r["applied_to"]), "clip")
        if isinstance(names, list) and len(names) == 1:
            return "brought %s in" % names[0]
        if isinstance(names, list) and names:
            return "brought %s in" % _count(len(names), "file")
        return DONE[kind]
    if kind == "open":
        name = r.get("project")
        return "opened %s" % name if isinstance(name, str) and name else DONE[kind]
    return DONE.get(kind, "")


def _answered_words(step):
    """A step the person settled, in words: you clicked Deny, so running code did not happen; or running code
    waited for your OK too long, so it did not happen."""
    doing = DOING.get(step.kind, step.kind)
    if step.answer == DENIED:
        return "you clicked Deny, so %s did not happen." % doing
    return "%s waited for your OK too long, so it did not happen." % doing


def steps_summary(steps, most=3):
    """The steps that worked, in a few words: "graded 12 clips, made a
    preview still and exported a.mp4" ("" when none did)."""
    phrases = []
    counts = {}
    for step in steps:
        if step.status != "succeeded":
            continue
        phrase = step.note or DONE.get(step.kind) or ("%s done" % step.kind)
        if phrase not in counts:
            phrases.append(phrase)
            counts[phrase] = 0
        counts[phrase] += 1
    said = [p if counts[p] == 1 else "%s (%d times)" % (p, counts[p]) for p in phrases]
    if len(said) > most:
        left = sum(counts[p] for p in phrases[most:])
        said = said[:most] + ["%s more" % _count(left, "step")]
    if not said:
        return ""
    if len(said) == 1:
        return said[0]
    return ", ".join(said[:-1]) + " and " + said[-1]


def reply_summary(text):
    """The start of NOLGIA Agent's reply, as the request's summary: its
    first sentences up to about 40 characters, cut at SUMMARY_CHARS."""
    paragraphs = []
    for block in format_reply(text):
        if block.get("type") != "p":
            continue
        plain = " ".join("".join(p.get("text", "") for p in block.get("parts", [])).split())
        if plain:
            paragraphs.append(plain if plain[-1] in ".!?:" else plain + ".")
    if not paragraphs:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(paragraphs))
    said = ""
    for sentence in sentences:
        said = (said + " " + sentence).strip()
        if len(said) >= 40:
            break
    return _shorten(said, SUMMARY_CHARS)


def clock_text(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, seconds)
    return "%d:%02d" % (minutes, seconds)


def _plain_working(text):
    """core/chat.py's line while a turn has no step running, for the request
    line ("" for its plain "NOLGIA Agent is working" line)."""
    text = str(text or "").strip()
    if not text or text.startswith("NOLGIA Agent is working"):
        return ""
    if text.startswith("Sending"):
        return "sending your message"
    return ", ".join(_lower_first(part) for part in text.rstrip(".").split(". "))


def _count(n, noun):
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def _sentence(text):
    text = " ".join(str(text or "").split())
    if text and text[-1] not in ".!?":
        text += "."
    return text


def _lower_first(text):
    """Lower case the first letter of a sentence that starts with a plain word
    ("Graded 12 clips" but not "NOLGIA" or "I")."""
    if len(text) > 1 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _shorten(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."
