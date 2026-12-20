# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""What the NOLGIA window says after a failure, and the one button it offers.

Every failure in the window shows one sentence in plain words and at most one
button that fits: Try again for a network or server error, Sign in for a
sign-in that ended, none where nothing can be pressed (NOL-2291, the same fix
as the Final Cut and Adobe plugins'). `way_forward()` decides it; the window
only shows what it returns (runtime.Controller.status_line() and
runtime.WindowChat.view() hand it over).

The cases it decides are the ones that were dead ends: the sign-in that
ended (three ways of finding out, one sentence), the chat that did not load
(nothing could read it again), and a reply that could not be read (its words
said to try again, with nothing to press, while the window reads it again by
itself). The window's other failures already said what to do and offered
the button for it (Sign in, Send, Stop, Add credits, Open NOLGIA Agent, the
Connected switch), or NOLGIA tries again by itself, and keep their words.

The sentences take no pronoun, are in American spelling and hold no field
name, no "API" and no "HTTP"; the network's own reason is put in plain words
or left out, never shown raw.
"""

from .core.api import ApiError, NetworkError

# The cases (a row of the audit in the pull request each).
SIGN_IN_ENDED = "sign_in_ended"  # NOLGIA stopped taking the sign-in (401), or it ran out
CHAT_LOAD = "chat_load"          # the NOLGIA Agent chat could not be read when the window connected
CHAT_REPLY = "chat_reply"        # a reply NOLGIA Agent is working on could not be read

# The buttons, and what each does.
TRY_AGAIN = "Try again"
SIGN_IN = "Sign in"
DO_SIGN_IN = "sign_in"                  # the window's own Sign in button
DO_READ_CHAT_AGAIN = "read_chat_again"  # read the chat again: reads only, nothing is sent or charged

# The network's reason (core/api.py's NetworkError) in plain words: the first
# family whose words appear in it, case aside. Anything else is left out.
PLAIN_REASONS = (
    (("getaddrinfo", "name or service not known", "nodename nor servname", "name resolution",
      "no address associated", "network is unreachable", "unreachable network", "no route to host"),
     "this computer is not online"),
    (("timed out", "timeout"), "no answer in time"),
    (("refused",), "the connection was refused"),
    (("reset", "forcibly closed", "closed connection", "broken pipe", "aborted", "eof occurred"),
     "the connection broke"),
    (("certificate", "ssl"), "the secure connection could not be checked"),
)


def plain_reason(err):
    """Why NOLGIA could not be reached, in plain words, or None."""
    text = str(err or "").lower()
    for words, plain in PLAIN_REASONS:
        if any(word in text for word in words):
            return plain
    return None


def _busy(err):
    """NOLGIA answered, but could not answer just now (a server error or too many requests)."""
    return isinstance(err, ApiError) and (err.status >= 500 or err.status == 429)


def _unreached(err, then):
    reason = plain_reason(err)
    return "NOLGIA could not be reached%s, %s" % (" (%s)" % reason if reason else "", then)


def way_forward(case, err=None):
    """The sentence and the button for a failure in the NOLGIA window.

    `case` is SIGN_IN_ENDED, CHAT_LOAD or CHAT_REPLY; `err` is what failed
    (core/api.py's NetworkError or ApiError, or any other exception).
    Returns {"text": one sentence, "button": TRY_AGAIN, SIGN_IN or None,
    "do": what the button does (DO_*) or None}.
    """
    if case == SIGN_IN_ENDED:
        return _answer("The NOLGIA sign-in has ended: sign in again, and the window goes on where it was.",
                       SIGN_IN, DO_SIGN_IN)
    if case == CHAT_LOAD:
        # Reading the chat again costs nothing and sends nothing, so it is
        # offered whatever stopped it.
        if isinstance(err, NetworkError):
            text = _unreached(err, "so the chat did not load.")
        elif _busy(err):
            text = "NOLGIA could not answer just now (%d), so the chat did not load." % err.status
        elif isinstance(err, ApiError):
            text = "NOLGIA did not load the chat (%d)." % err.status
        else:
            text = "The chat did not load."
        return _answer(text, TRY_AGAIN, DO_READ_CHAT_AGAIN)
    if case == CHAT_REPLY:
        # The window reads a reply that is being worked on again by itself
        # (core/chat.py), so there is nothing to press.
        if isinstance(err, NetworkError):
            text = _unreached(err, "and the reply shows here once the connection is back.")
        elif _busy(err):
            text = "NOLGIA could not answer just now (%d), and the reply shows here once it does." % err.status
        elif isinstance(err, ApiError):
            text = "NOLGIA did not hand over the reply just now (%d), and the window keeps asking for it." % err.status
        else:
            text = "The reply could not be read just now, and the window keeps asking for it."
        return _answer(text, None, None)
    raise ValueError("no way forward is written for %r" % (case,))


def _answer(text, button, do):
    return {"text": text, "button": button, "do": do}
