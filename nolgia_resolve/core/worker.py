# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The network side of the plugin: two background threads.

- heartbeat: POST /bridge/sessions every 20 s (and at once when asked, e.g.
  after a file is opened or saved), which registers the session the first
  time and keeps it live after that.
- poll: GET /bridge/sessions/{id}/next long poll; each command goes to the
  main thread through the executor, and its result goes back with
  POST /bridge/commands/{id}/result.

Neither thread touches bpy. What they need to know about Blender (open file,
Allow NOLGIA Agent) comes from `snapshot()`, a plain dict the main thread
keeps up to date.
"""

import threading
import time
import traceback

from . import APP, DEVICE_CLIENT_ID, PLUGIN_VERSION
from .api import SIGN_IN_REFUSED, ApiError, NetworkError, Unauthorized, answer_text, in_brackets, with_words
from .commands import CAPABILITIES, Command, CommandError, result_body, validate
from .mainthread import NoQuiet
from .util import Backoff, computer_name, os_name, remember_computer_name


# After a network failure the plugin is back within NETWORK_RETRY_MAX seconds
# of the network (the owner's Mac test 4, 2026-10-30: After Effects lost its
# connection on a broken socket while macOS showed another Space and was
# silent for 5 minutes, long enough for commands sent to it to expire; the
# Adobe and Photoshop plugins got this in 0.2.6 and 0.2.5):
# - the first network failure after a working connection is tried again at
#   once, on a new connection;
# - after that, network failures wait at most NETWORK_RETRY_MAX seconds (with
#   jitter), not the 60 s an overloaded NOLGIA (429, 5xx) still gets;
# - a failed heartbeat's wait also ends as soon as a poll gets through;
# - a heartbeat that is due is also sent each time a poll comes back. A
#   poll's answer is network input, which wakes the app even when its timers
#   are slowed (macOS App Nap slows the timers of an app it does not show),
#   so the session stays live while polls keep coming back.
NETWORK_RETRY_MAX = 10.0

# While the main thread holds `quiet` (mainthread.Quiet: it runs an operator
# inside a context override), the heartbeat waits, but at most this long, so
# the session stays live (NOLGIA counts it live for 60 s after a check in)
# even through a long piece of code.
QUIET_HEARTBEAT_LIMIT = 30.0

_STOP = object()

# The API's limits on POST /bridge/sessions fields (characters).
MAX_VERSION = 64
MAX_MACHINE_NAME = 128
MAX_DOCUMENT_NAME = 512
MAX_DOCUMENT_PATH = 4096


def _one_line(value, limit):
    text = "".join(ch for ch in str(value or "") if ch.isprintable())
    return text.strip()[:limit]


def _session_gone(err):
    """404 (unknown session) or 409 session_disconnected: register again."""
    return err.status == 404 or (err.status == 409 and err.code in ("session_disconnected", ""))


class Status:
    OFF = "off"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RETRYING = "retrying"
    SIGNED_OUT = "signed_out"


class BridgeWorker:
    def __init__(self, api, executor, activity, instance_id, snapshot,
                 prepare=None, finish=None, on_status=None, on_auth_failed=None,
                 log=None, heartbeat_interval=20.0, machine_name=None, network_retry_max=NETWORK_RETRY_MAX,
                 quiet=None):
        self.api = api
        self.executor = executor
        self.activity = activity
        self.instance_id = instance_id
        self.snapshot = snapshot
        self.prepare = prepare
        self.finish = finish
        self.on_status = on_status or (lambda state, text: None)
        self.on_auth_failed = on_auth_failed or (lambda message: None)
        self.log = log or (lambda message: None)
        self.heartbeat_interval = heartbeat_interval
        self.network_retry_max = network_retry_max
        self.quiet = quiet or NoQuiet()
        self.last_heartbeat_at = 0.0  # time.monotonic() of the last heartbeat NOLGIA took
        # A name looked up here is kept for NOLGIA for Photoshop (start()).
        self._remember_name = machine_name is None
        self.machine_name = machine_name if machine_name is not None else computer_name()
        self.os = os_name()
        # An API from before sessions carried the OS refuses the field; then
        # the plugin stops sending it rather than stop connecting.
        self._send_os = bool(self.os)

        self.session_id = None
        self.poll_wait = 25
        self.state = Status.OFF
        self.status_text = "Switched off."

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._kill = threading.Event()
        self._wake = threading.Event()
        self._session_ready = threading.Event()
        self.finished = threading.Event()
        self._in_flight = None
        self._ticket = None
        self._deleted = False
        self._auth_dead = False
        self._threads = []
        self._heartbeat_done = threading.Event()

    # ------------------------------------------------------------ control

    def start(self):
        self._set_status(Status.CONNECTING, "Connecting to NOLGIA...")
        if self._remember_name:
            remember_computer_name(self.machine_name, DEVICE_CLIENT_ID + " " + PLUGIN_VERSION)
        for name, target in (("heartbeat", self._heartbeat_loop), ("poll", self._poll_loop)):
            thread = threading.Thread(target=target, name="nolgia-" + name, daemon=True)
            self._threads.append(thread)
            thread.start()

    def stop(self):
        """Stop taking commands. A command already running still reports its
        result; then the session is closed (DELETE) and `finished` is set."""
        self._stop.set()
        self._wake.set()
        self._session_ready.set()

    def kill(self):
        """Stop at once, e.g. when Blender quits. No more retries."""
        self.stop()
        self._kill.set()
        with self._lock:
            ticket = self._ticket
        if ticket is not None:
            ticket.resolve(False, None, "DaVinci Resolve closed before this command finished.")

    def request_heartbeat(self):
        self._wake.set()

    @property
    def stopping(self):
        return self._stop.is_set()

    @property
    def busy_with(self):
        return self._in_flight

    def is_alive(self):
        return any(t.is_alive() for t in self._threads)

    def join(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        for thread in self._threads:
            left = None if end is None else max(0.0, end - time.monotonic())
            thread.join(left)

    # ---------------------------------------------------------- internals

    def _set_status(self, state, text):
        self.state = state
        self.status_text = text
        try:
            self.on_status(state, text)
        except Exception:
            pass

    def _wait(self, seconds):
        """Sleep that ends early on stop. Returns True when stopping."""
        return self._stop.wait(seconds)

    def payload(self):
        """The full state, every time: the API resets fields left out."""
        snap = self.snapshot() or {}
        doc = snap.get("document") or {}
        document = {"name": str(doc.get("name") or "")[:MAX_DOCUMENT_NAME]}
        path = doc.get("path")
        if path and len(path) <= MAX_DOCUMENT_PATH:
            document["path"] = path
        body = {
            "instance_id": self.instance_id,
            "app": APP,
            "app_version": _one_line(snap.get("app_version"), MAX_VERSION),
            "plugin_version": PLUGIN_VERSION,
            "machine_name": _one_line(self.machine_name, MAX_MACHINE_NAME),
            "document": document,
            "capabilities": list(CAPABILITIES),
            "allow_agent": bool(snap.get("allow_agent", True)),
        }
        if self._send_os:
            body["os"] = self.os
        return body

    def _auth_failed(self, err):
        with self._lock:
            self._auth_dead = True
        text = SIGN_IN_REFUSED
        self._set_status(Status.SIGNED_OUT, text)
        self.log("%s (%s)" % (text, err))
        try:
            self.on_auth_failed(text)
        except Exception:
            pass
        self.stop()

    def _retry_text(self, err, delay):
        """The top line while NOLGIA cannot be reached, for a person to read:
        no status number and no system error. _retrying() logs those."""
        if isinstance(err, NetworkError):
            why = "Cannot reach NOLGIA%s." % in_brackets(err)
        elif err.status == 429:
            why = "NOLGIA asked us to slow down."
        elif err.status >= 500:
            why = "NOLGIA is having trouble."
        else:
            why = with_words("NOLGIA refused the connection", err)
        return "%s Trying again in %d s." % (why, max(1, round(delay)))

    def _retrying(self, err, delay):
        """Show that we try again, and log what the line leaves out."""
        self._set_status(Status.RETRYING, self._retry_text(err, delay))
        self.log("%s (%s)" % (self.status_text, err))

    def _retry_delay(self, err, backoff, streak):
        """How long to wait after a failed request (see NETWORK_RETRY_MAX);
        None means try again at once."""
        if isinstance(err, NetworkError):
            if streak["first"]:
                streak["first"] = False
                return None
            return min(backoff.next(), self.network_retry_max)
        return getattr(err, "retry_after", None) or backoff.next()

    def _heartbeat_loop(self):
        backoff = Backoff(1.0, 60.0)
        streak = {"first": True}
        try:
            while not self._stop.is_set():
                # The request and what follows it run only while the main
                # thread allows it; the waits between run outside.
                with self.quiet.work(limit=QUIET_HEARTBEAT_LIMIT):
                    wait = _STOP if self._stop.is_set() else self._heartbeat(backoff, streak)
                if wait is _STOP:
                    break
                if wait is not None:
                    wait()
        finally:
            self._heartbeat_done.set()
            self._close_if_idle()

    def _heartbeat(self, backoff, streak):
        """One heartbeat. Returns _STOP, None (send again at once) or what to
        wait on before the next one."""
        try:
            data = self.api.register_session(self.payload())
        except Unauthorized as err:
            self._auth_failed(err)
            return _STOP
        except (ApiError, NetworkError) as err:
            if self._send_os and isinstance(err, ApiError) and err.status == 400 and '"os"' in err.detail:
                self._send_os = False
                return None
            delay = self._retry_delay(err, backoff, streak)
            if delay is None:
                self.log("The connection to NOLGIA broke (%s); trying again at once." % err)
                return None
            self._retrying(err, delay)
            self._wake.clear()
            return lambda: self._wake.wait(delay)  # stop, or a poll that gets through, ends it early
        # The API answers the session itself; accept {"session": {...}} too.
        session = data if data.get("id") else data.get("session")
        session_id = session.get("id") if isinstance(session, dict) else None
        if not session_id:
            delay = backoff.next()
            self._set_status(Status.RETRYING, "NOLGIA answered without a session. Trying again in %d s." % round(delay))
            return lambda: self._wait(delay)
        backoff.reset()
        streak["first"] = True
        self.last_heartbeat_at = time.monotonic()
        wait = data.get("poll_wait_seconds") or session.get("poll_wait_seconds") or 25
        try:
            wait = max(1, min(25, int(wait)))
        except (TypeError, ValueError):
            wait = 25
        first = self.session_id != session_id
        with self._lock:
            self.session_id = session_id
            self.poll_wait = wait
        self._session_ready.set()
        if first or self.state != Status.CONNECTED:
            self._set_status(Status.CONNECTED, "Connected. NOLGIA can work in this DaVinci Resolve.")
            self.log("Connected to NOLGIA (session %s)." % session_id)

        def idle():
            self._wake.wait(self.heartbeat_interval)
            self._wake.clear()

        return idle

    def _session_lost(self, session_id):
        with self._lock:
            if self.session_id == session_id:
                self.session_id = None
                self._session_ready.clear()
        self._wake.set()

    def _poll_loop(self):
        backoff = Backoff(1.0, 60.0)
        streak = {"first": True}
        try:
            while not self._stop.is_set():
                if not self._session_ready.wait(0.5):
                    continue
                with self._lock:
                    session_id, wait = self.session_id, self.poll_wait
                if self._stop.is_set() or not session_id:
                    continue
                try:
                    data = self.api.next_command(session_id, wait)
                except Unauthorized as err:
                    self._auth_failed(err)
                    break
                except ApiError as err:
                    if _session_gone(err):
                        self.log("NOLGIA closed this session; registering again.")
                        self._session_lost(session_id)
                        continue
                    delay = err.retry_after or backoff.next()
                    self._retrying(err, delay)
                    self._wait(delay)
                    continue
                except NetworkError as err:
                    delay = self._retry_delay(err, backoff, streak)
                    if delay is None:
                        continue  # at once, on a new connection
                    self._retrying(err, delay)
                    self._wait(delay)
                    self._wake.set()  # re-check the session as soon as we are back
                    continue
                backoff.reset()
                streak["first"] = True
                if time.monotonic() - self.last_heartbeat_at >= self.heartbeat_interval:
                    self._wake.set()
                if self.state == Status.RETRYING:
                    self._set_status(Status.CONNECTED, "Connected. NOLGIA can work in this DaVinci Resolve.")
                if data:
                    self._handle(Command(data))
        finally:
            self._close_if_idle()

    def _handle(self, command):
        with self._lock:
            self._in_flight = command.id
        self.activity.add(command.id, command.kind, command.caller)
        self.log("Command %s (%s) from %s." % (command.kind, command.id, command.caller_label))
        ok, result, error = False, None, None
        try:
            if self._stop.is_set():
                error = "NOLGIA was switched off in DaVinci Resolve before this command ran."
            else:
                ok, result, error = self._execute(command)
            self._post(command, ok, result, error)
        finally:
            with self._lock:
                self._in_flight = None
            self._close_if_idle()

    def _execute(self, command):
        try:
            command.args = validate(command.kind, command.args)
            prepared = self.prepare(command) if self.prepare else None
            ticket = self.executor.submit(command, prepared)
            with self._lock:
                self._ticket = ticket
            if self._kill.is_set():
                ticket.resolve(False, None, "DaVinci Resolve closed before this command finished.")
            # One wait with no timeout: a thread that woke every so often to
            # look would run Python while DaVinci Resolve runs the command (see
            # mainthread.Quiet). kill() answers the ticket instead.
            ticket.wait()
            with self._lock:
                self._ticket = None
            if ticket.ok and self.finish:
                return True, self.finish(command, ticket.result), None
            return bool(ticket.ok), ticket.result, ticket.error
        except CommandError as err:
            self._log_cause(command, err.__cause__)
            return False, err.result, str(err)
        except Unauthorized as err:
            self._log_cause(command, err)
            return False, None, "NOLGIA did not accept the sign in while moving files."
        except NetworkError as err:
            self._log_cause(command, err)
            return False, None, "Could not reach NOLGIA while moving files%s." % in_brackets(err)
        except ApiError as err:
            self._log_cause(command, err)
            return False, None, answer_text(err)
        except Exception:
            return False, None, "The NOLGIA plugin hit a bug:\n" + traceback.format_exc()

    def _log_cause(self, command, err):
        """A command's sentence leaves out the status number and the system's
        error; the log keeps them."""
        if isinstance(err, (ApiError, NetworkError)):
            self.log("Command %s: %s" % (command.kind, err))

    def _post(self, command, ok, result, error):
        body = result_body(ok, result, error)
        backoff = Backoff(1.0, 30.0)
        # The API refuses a result at or after expires_at, so retrying past
        # that is pointless (a few seconds of slack for the clocks).
        give_up_at = command.expires + 5.0
        while True:
            try:
                self.api.post_result(command.id, body)
                self.activity.update(command.id, body["status"], body.get("error", ""))
                self.log("Command %s %s." % (command.kind, body["status"]))
                return
            except Unauthorized as err:
                self.activity.update(command.id, "failed", "Sign in no longer accepted")
                self._auth_failed(err)
                return
            except ApiError as err:
                if err.status == 409:  # command_not_running: drop the outcome
                    status = "expired" if "expired" in (err.detail or "") else "cancelled"
                    self.activity.update(command.id, status, err.detail or "Stopped on NOLGIA")
                    self.log("NOLGIA no longer wanted the result of %s (%s)." % (command.kind, err.detail or err.code))
                    return
                if err.status == 413:  # the API already marked it failed
                    self.activity.update(command.id, "failed", "Result over 1 MB")
                    self.log("The result of %s was over 1 MB; NOLGIA marked it failed." % command.kind)
                    return
                if err.status == 404:
                    self.activity.update(command.id, "expired", "NOLGIA no longer has this command")
                    return
                if err.status != 429 and err.status < 500:
                    self.activity.update(command.id, "failed", answer_text(err))
                    self.log("NOLGIA refused the result of %s: %s" % (command.kind, err.message()))
                    return
                delay = err.retry_after or backoff.next()
            except NetworkError:
                delay = backoff.next()
            if time.monotonic() + delay > give_up_at:
                self.activity.update(command.id, "failed", "Could not send the result to NOLGIA")
                self.log("Gave up sending the result of %s." % command.kind)
                return
            if self._kill.wait(delay):
                return

    def _close_if_idle(self):
        """After stop: close the session once nothing is running and the
        heartbeat thread is done, then set `finished`."""
        if not self._stop.is_set() or not self._heartbeat_done.is_set():
            return
        with self._lock:
            if self._in_flight or self.finished.is_set():
                return
            session_id = None if (self._deleted or self._auth_dead) else self.session_id
            self._deleted = True
        if session_id:
            try:
                self.api.delete_session(session_id, timeout=5.0)
                self.log("Disconnected from NOLGIA.")
            except Exception as err:
                self.log("Could not tell NOLGIA we disconnected (%s)." % err)
        if self.state != Status.SIGNED_OUT:
            self._set_status(Status.OFF, "Switched off.")
        self.finished.set()
