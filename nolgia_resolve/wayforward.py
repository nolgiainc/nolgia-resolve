# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""What the NOLGIA window says after a failure, and the one button it offers.

Every failure in the window shows one sentence in plain words and at most one
button that fits: Try again for a chat that did not load, Sign in for a
sign-in that ended, none where the window carries on by itself (NOL-2291).
`way_forward()` decides it; the window only shows what it returns.

The cases it decides are the ones that were dead ends, each in the place the
design pass gave it (NOL-2876):

- The sign-in that ended: the top line, with the Failed sign, the sentence
  under it and Sign in beside it (panel.connection()). The words are the
  design pass's and the Adobe plugin's (nolgia-adobe main): "NOLGIA did not
  accept your sign in. Sign in again." when NOLGIA refused it, "Your NOLGIA
  sign in expired. Sign in again." when the chat found it or it ran out
  before connecting. Signing in again goes on where the window was
  (runtime.Controller._auth_failed() and _signed_in()).
- The chat that did not load: the note above the box, with Try again in the
  note's own button (ChatAction). It reads the chat again: nothing is sent
  or charged.
- A reply that could not be read: the same note, no button, while the
  request line says Working: the window reads the reply again by itself.
- A message on its way when the sign-in ended: the request line says Failed
  with this sentence (progress.py), as the note and the box it would point
  to are hidden until Sign in, on the top line, is done. Signing in again
  puts the message back in the box (runtime.WindowChat).

The window's other failures already said what to do and offered the button
for it (Sign in, Resume, Send, Stop, Add credits, Open NOLGIA Agent, Allow
NOLGIA Agent), or NOLGIA tries again by itself, and keep their words.

The chat's sentences take no pronoun, are in American spelling and hold no
field name, no "API", no "HTTP" and no status number: the number stays in the
log (runtime.WindowChat). The network's own reason is put in plain words or
left out, never shown raw.
"""

from .core.api import ApiError, NetworkError
from .core.chat import SIGN_IN_EXPIRED

# The cases (a row of the audit in the pull request each).
SIGN_IN_ENDED = "sign_in_ended"  # NOLGIA stopped taking the sign-in (401), or it ran out
CHAT_LOAD = "chat_load"          # the NOLGIA Agent chat could not be read when the window connected
CHAT_REPLY = "chat_reply"        # a reply NOLGIA Agent is working on could not be read
SEND_SIGN_IN_ENDED = "send_sign_in_ended"  # a message on its way when NOLGIA stopped taking the sign-in

# The ended sign-in's two sentences, the same in the Resolve and Adobe plugins: NOLGIA refused it (core/worker.py,
# nolgia-adobe core/worker.js), or it expired (core/chat.py, nolgia-adobe core/chat.js and core/controller.js).
SIGN_IN_REFUSED = "NOLGIA did not accept your sign in. Sign in again."
SIGN_IN_RAN_OUT = SIGN_IN_EXPIRED  # "Your NOLGIA sign in expired. Sign in again."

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

    `case` is SIGN_IN_ENDED, CHAT_LOAD, CHAT_REPLY or SEND_SIGN_IN_ENDED.
    For the chat's cases `err` is what failed (core/api.py's NetworkError or
    ApiError, or any other exception). For SIGN_IN_ENDED it is the sentence
    of the part that found it (core/worker.py's or core/chat.py's), or None
    when the window found the sign-in ran out before connecting.
    SEND_SIGN_IN_ENDED takes none.
    Returns {"text": the sentence, "button": TRY_AGAIN, SIGN_IN or None,
    "do": what the button does (DO_*) or None}.
    """
    if case == SIGN_IN_ENDED:
        if err is None or str(err) == SIGN_IN_RAN_OUT:
            return _answer(SIGN_IN_RAN_OUT, SIGN_IN, DO_SIGN_IN)
        return _answer(SIGN_IN_REFUSED, SIGN_IN, DO_SIGN_IN)
    if case == CHAT_LOAD:
        # Reading the chat again costs nothing and sends nothing, so it is
        # offered whatever stopped it.
        if isinstance(err, NetworkError):
            text = _unreached(err, "so the chat did not load.")
        elif _busy(err):
            text = "NOLGIA could not answer just now, so the chat did not load."
        elif isinstance(err, ApiError):
            text = "NOLGIA did not load the chat."
        else:
            text = "The chat did not load."
        return _answer(text, TRY_AGAIN, DO_READ_CHAT_AGAIN)
    if case == CHAT_REPLY:
        # The window reads a reply that is being worked on again by itself
        # (core/chat.py), so there is nothing to press.
        if isinstance(err, NetworkError):
            text = _unreached(err, "and the reply shows here once the connection is back.")
        elif _busy(err):
            text = "NOLGIA could not answer just now, and the reply shows here once it does."
        elif isinstance(err, ApiError):
            text = "NOLGIA did not hand over the reply just now, and the window keeps asking for it."
        else:
            text = "The reply could not be read just now, and the window keeps asking for it."
        return _answer(text, None, None)
    if case == SEND_SIGN_IN_ENDED:
        # The request line's words; its way on is the top line's Sign in.
        return _answer("The message was not sent because the sign in ended. Signing in again puts it back in the box.",
                       SIGN_IN, DO_SIGN_IN)
    raise ValueError("no way forward is written for %r" % (case,))


def _answer(text, button, do):
    return {"text": text, "button": button, "do": do}
