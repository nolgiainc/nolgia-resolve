# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Ties the pieces together for DaVinci Resolve.

Threads: the worker's two network threads and a sign in thread never call
Resolve. They talk to the main thread (the script's own thread, the one that
loaded Resolve's scripting module) through the executor (commands) and
`events` (anything else), both drained by `tick()`. In the NOLGIA window a
UIManager timer calls `tick()`; without a window `serve()` does.

A command that waits for Resolve (a render) waits on the worker thread and
asks the main thread for each status check with `on_main()`, so the window
keeps answering clicks while Resolve renders.

While DaVinci Resolve plays it runs no script, and the threads here stop with
the main thread (keeper.py says why). The keeper keeps the session live
meanwhile, and a command that came in while the plugin was held up counts its
time from when the hold up began (note_stall), so one that ran out meanwhile
never runs late.
"""

import os
import platform
import queue
import sys
import threading
import time
import traceback
import webbrowser

from . import ops as ops_module
from . import paths
from . import wayforward
from .keeper import Keeper
from .progress import Progress, TrackedActivity
from .core import DEFAULT_API_URL, PLUGIN_VERSION
from .core.api import ApiClient, normalize_base_url
from .core.auth import DeviceLogin, LoginCancelled, LoginError
from .core.chat import AgentChat, ChatStore, Link
from .core.commands import CommandError
from .core.instance import lease_instance_id
from .core.mainthread import MainThreadExecutor
from .core.update import UpdateCheck
from .core.worker import BridgeWorker, Status
from .settings import Log, Settings

_TRUE = ("1", "true", "yes", "on")
# A gap of more than STALL_SECONDS between ticks of serve() (or one tick that
# long) is a hold up; the NOLGIA window notes its own (panel.STALL_SECONDS).
STALL_SECONDS = 1.0
# A command read up to STALL_SLACK_SECONDS after a hold up ended may have been
# handed over at any time during it (the network threads were stopped too).
STALL_SLACK_SECONDS = 2.0
STALLS_KEPT = 20


CA_BUNDLES = (
    "/etc/ssl/cert.pem",                      # macOS, Alpine
    "/etc/ssl/certs/ca-certificates.crt",     # Debian, Ubuntu
    "/etc/pki/tls/certs/ca-bundle.crt",       # Fedora, RHEL, Rocky
    "/etc/ssl/ca-bundle.pem",                 # openSUSE
)


def ensure_ca_certificates(env=None):
    """Resolve's own Python has no certifi, and on macOS and Linux its
    OpenSSL may look for certificates where there are none. Point it at the
    system's bundle then (Windows uses its own certificate store)."""
    env = os.environ if env is None else env
    if sys.platform.startswith("win") or env.get("SSL_CERT_FILE") or env.get("SSL_CERT_DIR"):
        return None
    try:
        import ssl

        paths_ = ssl.get_default_verify_paths()
        if (paths_.cafile and os.path.isfile(paths_.cafile)) or (paths_.capath and os.path.isdir(paths_.capath)
                                                                    and os.listdir(paths_.capath)):
            return None
    except Exception:
        pass
    for bundle in CA_BUNDLES:
        if os.path.isfile(bundle):
            env["SSL_CERT_FILE"] = bundle
            return bundle
    return None


def env_flag(name, env=None):
    env = os.environ if env is None else env
    value = env.get(name)
    if value is None or value == "":
        return None
    return value.strip().lower() in _TRUE


class LoginState:
    def __init__(self, login):
        self.login = login
        self.prompt = None
        self.error = None


class WindowChat(AgentChat):
    """core/chat.py's chat as the NOLGIA window shows it (core/ is the Blender
    plugin's, kept the same there, so the window's side is here):

    - the notice for a chat that did not load, or for a reply that could not
      be read, says what wayforward.way_forward() says, with its button;
    - read_again() is that button's Try again: the chat is read again;
    - a message on its way when NOLGIA stopped taking the sign-in was never
      sent, so it goes back in the box once the person has signed in again.
    """

    def __init__(self, owner, **kwargs):
        self._where = None     # the case (wayforward) of the read running on the chat thread
        self._failure = None   # (case, error, core/chat.py's words) of the newest error notice
        self._carrying = None  # the message the chat thread is sending
        self._kept = None      # a message an ended sign-in kept from NOLGIA, for the box
        super().__init__(owner, **kwargs)
        # core/chat.py says a failure with its static method _error_text and
        # the core calls it as self._error_text(err). This chat's own copy
        # also keeps which failure it said, for view(). It is set on the
        # chat, not on the class, so WindowChat._error_text stays the core's
        # static method, safe if the core ever calls it on the class.
        self._error_text = self._said

    def _said(self, err):
        text = AgentChat._error_text(err)
        with self._lock:
            self._failure = (self._where, err, text)
        return text

    def _read_failed(self, err, gen):
        self._where = wayforward.CHAT_LOAD
        try:
            super()._read_failed(err, gen)
        finally:
            self._where = None

    def _tick(self):
        self._where = wayforward.CHAT_REPLY
        try:
            super()._tick()
        finally:
            self._where = None

    def view(self):
        out = super().view()
        notice = out["notice"]
        with self._lock:
            failure = self._failure
            # A message an ended sign-in kept for the box (progress.py says so on the request line).
            out["kept_for_sign_in"] = self._kept is not None
        if notice and failure and failure[0] and notice.get("text") == failure[2]:
            way = wayforward.way_forward(failure[0], failure[1])
            out["notice"] = {"kind": notice.get("kind"), "text": way["text"],
                             "action": {"label": way["button"], "do": way["do"]} if way["button"] else None}
        return out

    def read_again(self):
        """Try again after the chat did not load: read it again (reads only;
        nothing is sent or charged)."""
        with self._lock:
            if self.link is None:
                return
            self.notice = None
            self._failure = None
        self.owner.bump()
        self._post(("start",))

    def _send(self, content, gen):
        with self._lock:
            self._carrying = content
        try:
            super()._send(content, gen)
        finally:
            with self._lock:
                self._carrying = None

    def keep_unsent(self):
        """NOLGIA stopped taking the sign-in, from the chat thread: a message
        on its way was never sent, so the box gets it back."""
        with self._lock:
            if self._carrying:
                self._kept = self._carrying

    def take_restore(self):
        text = super().take_restore()
        with self._lock:
            kept, self._kept = self._kept, None
        return text or kept

    def reset(self, forget=True):
        if forget:  # signed out: nothing comes back
            with self._lock:
                self._kept = None
        super().reset(forget)


# The controller of this Resolve, for nolgia_resolve.connect()/disconnect().
current = None


class Controller:
    def __init__(self, resolve, settings=None, log=None, has_window=False, env=None, open_url=None):
        self.env = os.environ if env is None else env
        ensure_ca_certificates()
        self.config_dir = paths.config_dir(env=self.env)
        self.settings = settings or Settings(self.config_dir)
        self.log = log or Log(self.config_dir)
        self.has_window = has_window
        self.open_url = open_url or _open_url
        self.ops = ops_module.Ops(resolve, self.log, can_ask=self.can_ask)
        # The person's requests and their steps (progress.py): the activity
        # list tells it of every command.
        self.progress = Progress()
        self.activity = TrackedActivity(self.progress)
        self.executor = MainThreadExecutor(
            run=self._run_ticket,
            needs_approval=self._needs_approval,
            can_ask=self.can_ask,
            on_status=self.activity.update,
            on_change=self._on_approvals_changed,
        )
        self.events = queue.Queue()
        self.worker = None
        self.lease = None
        self.login = None
        self.api = None
        self.snapshot = {}
        self.env_token = self.env.get("NOLGIA_TOKEN") or None
        self.env_email = ""
        self.overrides = {}
        self.message = ""
        self.version = 0
        self.main_ident = threading.get_ident()
        self.closing = False
        self.clean_exit = True
        self._want_connect = False
        self._last_snapshot = 0.0
        self._last_alive = time.monotonic()
        self.on_approval = None  # set by the window: called with each new request
        self.resolve_gone = False
        self.chat = WindowChat(self)
        # The line that says a newer plugin is out. The window switches it on (panel.run).
        self.updates = UpdateCheck(
            read=lambda: ApiClient(self.base_url(), user_agent="nolgia-resolve/%s" % PLUGIN_VERSION).list_desktop_apps(),
            dismissed=lambda: self.settings.get("update_dismissed"),
            dismiss=lambda version: self.settings.update(update_dismissed=version),
            open_url=lambda url: self.open_url(url),
            bump=self.bump,
            log=lambda text: self.log(text),
        )
        # Whether NOLGIA was connected (not Paused) when NOLGIA stopped taking
        # the sign-in (None: it has not ended): signing in again leaves it as
        # it was.
        self._resume_connected = None
        self.stalls = []
        self._tick_done_at = None
        self.keeper = None if env_flag("NOLGIA_KEEPER", self.env) is False else Keeper(self.config_dir, self.log)
        global current
        current = self

    # ---------------------------------------------------------- settings

    def setting(self, key):
        if key in self.overrides:
            return self.overrides[key]
        return self.settings.get(key)

    def set_setting(self, key, value):
        """A change the person made: saved, and it replaces an env override."""
        self.overrides.pop(key, None)
        self.settings.update(**{key: value})
        if key == "allow_agent":
            self.update_snapshot()
        self.bump()

    def apply_env(self):
        """NOLGIA_ASK_BEFORE_RUN and NOLGIA_ALLOW_AGENT, for this run only."""
        for env, key in (("NOLGIA_ASK_BEFORE_RUN", "ask_before_run"), ("NOLGIA_ALLOW_AGENT", "allow_agent")):
            flag = env_flag(env, self.env)
            if flag is not None:
                self.overrides[key] = flag

    def can_ask(self):
        return self.has_window and not self.closing

    def base_url(self):
        return _base_url(self.env)

    def token(self):
        if self.env_token:
            return self.env_token
        token = self.settings.get("token")
        if not token:
            return None
        # A saved sign in is only ever sent to the API it came from.
        saved_for = self.settings.get("token_api_url")
        if saved_for and saved_for != self.base_url():
            return None
        return token

    @property
    def signed_in(self):
        return bool(self.token())

    @property
    def connected(self):
        return self.worker is not None and not self.worker.stopping

    def bump(self):
        self.version += 1

    def account_email(self):
        if self.env_token:
            return self.env_email
        return self.settings.get("account_email")

    # ---------------------------------------------------------- chat

    def chat_blocker(self):
        """Why the chat cannot send right now, with the one click that fixes
        it, or None. NOLGIA Agent reaches this Resolve only while it is
        connected and Allow NOLGIA Agent is on."""
        if not self.signed_in or self.login is not None:
            return None
        if not self.connected or self.lease is None:
            # The NOLGIA window's top line says Paused, with Resume beside it (NOL-2876: Resume does what the
            # Connected box did).
            return {"kind": "connect", "label": "Resume",
                    "text": "NOLGIA is paused. Resume so NOLGIA Agent can work in this DaVinci Resolve."}
        if not self.setting("allow_agent"):
            return {"kind": "allow_agent", "label": "Allow NOLGIA Agent",
                    "text": "NOLGIA Agent can work here only while Allow NOLGIA Agent is on."}
        return None

    def fix_chat_blocker(self):
        blocker = self.chat_blocker()
        if blocker is None:
            return
        if blocker["kind"] == "connect":
            self.connect()
        elif blocker["kind"] == "allow_agent":
            self.set_setting("allow_agent", True)

    def auth_failed(self, text):
        """The chat's sign in was refused (401), from the chat's thread: as
        the worker's, on the main thread. A message the chat was sending
        then was never sent: the box gets it back."""
        self.chat.keep_unsent()
        self.events.put(lambda: self._auth_failed(text))

    # ---------------------------------------------------------- status

    def status_line(self):
        if self.login is not None:
            if self.login.prompt is not None:
                return "Enter code %s in your browser to sign in." % self.login.prompt.user_code
            return "Starting sign in..."
        if self.executor.approvals:
            return "Waiting for you to approve a request."
        if self.worker is not None:
            if self.worker.state == Status.SIGNED_OUT:
                # The worker's own sentence, as the top line shows it (panel.connection()), never "Switching off...".
                return wayforward.way_forward(wayforward.SIGN_IN_ENDED, self.worker.status_text)["text"]
            busy = self.worker.busy_with
            if busy and self.worker.state == Status.CONNECTED:
                item = next((i for i in self.activity.items() if i["id"] == busy), None)
                if item:
                    return "Working on %s..." % item["kind"]
            if self.worker.stopping:
                return "Switching off..."
            return self.worker.status_text
        if self.message:
            return self.message
        if not self.signed_in:
            return "Not signed in."
        return "Paused. Click Resume to let NOLGIA work in this DaVinci Resolve."  # Resume: what Connected was

    # ------------------------------------------------------ connect/disconnect

    def connect(self):
        """Start talking to NOLGIA. Returns True when started."""
        self.message = ""
        if self.worker is not None:
            if self.worker.stopping:
                self._want_connect = True  # start again once the old one is done
            return True
        token = self.token()
        if not token:
            self.message = "Sign in to NOLGIA first."
            self.settings.update(connected=False)
            self.bump()
            return False
        expires = self.settings.get("token_expires_at")
        if not self.env_token and 0 < expires < time.time():
            self.settings.update(token="", connected=False)
            self.message = wayforward.way_forward(wayforward.SIGN_IN_ENDED)["text"]
            self.bump()
            return False
        if not self.has_window and self.setting("ask_before_run"):
            self.message = (
                "Ask before running code is on, but DaVinci Resolve has no NOLGIA window here, so nobody "
                "could approve code. Turn that setting off (NOLGIA_ASK_BEFORE_RUN=0) to connect."
            )
            self.log(self.message)
            self.clean_exit = False
            self.bump()
            return False
        self.lease = lease_instance_id(self.config_dir, self.env.get("NOLGIA_INSTANCE_ID"))
        version = self.ops.app_version() or "unknown"
        api = ApiClient(
            self.base_url(),
            token,
            user_agent="nolgia-resolve/%s (DaVinci Resolve %s; %s)" % (PLUGIN_VERSION, version, platform.system()),
        )
        self.api = api
        self.update_snapshot()
        self.executor.reopen()
        finisher = ops_module.Finisher(self.ops, api, self.on_main, log=self.log)
        self.worker = BridgeWorker(
            api,
            self.executor,
            self.activity,
            self.lease.instance_id,
            lambda: self.snapshot,
            prepare=lambda command: self._prepare(command, api),
            finish=finisher,
            on_status=lambda state, text: self.bump(),
            on_auth_failed=lambda text: self.events.put(lambda: self._auth_failed(text)),
            log=self.log,
        )
        self.worker.start()
        if self.keeper is not None:
            worker = self.worker
            self.keeper.start(api.base_url, token, api.user_agent, worker.payload)
        if self.has_window:
            self.settings.update(connected=True)
            # The NOLGIA Agent chat in the window, pinned to this install.
            self.chat.begin(Link(api, self.lease.instance_id, api.base_url, self.account_email(),
                                 ChatStore(os.path.join(self.config_dir, "chat.json"))))
        self.clean_exit = True
        if not self.account_email():
            self._fetch_email(api)
        self.log("Connecting to %s as instance %s." % (api.base_url, self.lease.instance_id))
        self.bump()
        return True

    def _fetch_email(self, api):
        token = api.token

        def fetch():
            try:
                email = (api.get_me() or {}).get("email") or ""
            except Exception:
                return
            if email:
                self.events.put(lambda: self._set_email(token, email))

        threading.Thread(target=fetch, name="nolgia-me", daemon=True).start()

    def _set_email(self, token, email):
        if token != self.token():
            return  # signed out or in again meanwhile
        if self.env_token:
            self.env_email = email
        else:
            self.settings.update(account_email=email)
        self.log("Signed in as %s." % email)
        self.bump()

    def disconnect(self, reason="NOLGIA was switched off in DaVinci Resolve before this ran.", remember=True):
        self._want_connect = False
        if remember and self.has_window:
            self.settings.update(connected=False)
        if self.keeper is not None:
            self.keeper.stop()  # before the worker closes the session
        if self.worker is not None and not self.worker.stopping:
            self.executor.close(reason)
            self.worker.stop()
            self.log("Switching off.")
        self.bump()

    def _worker_done(self):
        if self.keeper is not None:
            self.keeper.stop()
        if self.lease is not None:
            self.lease.release()
            self.lease = None
        self.worker = None
        self.bump()
        if self._want_connect:
            self._want_connect = False
            self.connect()

    def _auth_failed(self, text):
        """NOLGIA stopped taking the sign-in (the worker's or the chat's 401):
        back to Sign in, with the Failed sign and the sentence of the part
        that found it on the top line (wayforward.py). The chat stays
        remembered and comes back after signing in again, the switches stay
        as they are, and the connection comes back as it was, Connected or
        Paused (the first refusal decides, before disconnect() saves it as
        off)."""
        self.clean_exit = False
        first = self._resume_connected is None
        if first:
            self._resume_connected = bool(self.settings.get("connected")) if self.has_window else True
        if self.env_token:
            self.env_token = None
        else:
            self.settings.update(token="", account_email="", token_expires_at=0.0)
        self.chat.reset(forget=False)
        self.disconnect()
        if first or not self.message:
            # The worker and the chat may both find it: the first one's sentence stays.
            self.message = wayforward.way_forward(wayforward.SIGN_IN_ENDED, text)["text"]
            self.log("The sign in ended: %s" % self.message)

    # ------------------------------------------------------------ sign in

    def sign_in(self):
        if self.login is not None:
            return
        self.message = ""
        login = DeviceLogin(ApiClient(self.base_url(), user_agent="nolgia-resolve/%s" % PLUGIN_VERSION))
        state = LoginState(login)
        self.login = state
        base_url = self.base_url()

        def flow():
            try:
                prompt = login.start()
                state.prompt = prompt
                self.events.put(self.bump)
                try:
                    self.open_url(prompt.open_url)
                except Exception:
                    pass
                token = login.wait_for_token(prompt)
                if not token.email:  # the token response has no email: ask GET /me
                    try:
                        me = ApiClient(base_url, token.access_token).get_me()
                        token.email = me.get("email") or None
                    except Exception:
                        pass
                self.events.put(lambda: self._signed_in(state, token, base_url))
            except LoginCancelled:
                self.events.put(lambda: self._login_over(state, ""))
            except LoginError as err:
                message = str(err)
                if err.__cause__ is not None:  # the status number or the system's error, for the log only
                    self.log("The sign in did not work: %s" % err.__cause__)
                self.events.put(lambda: self._login_over(state, message))
            except Exception as err:
                self.log("The sign in did not work: %r" % err)
                self.events.put(lambda: self._login_over(state, "Sign in failed. Try again."))

        threading.Thread(target=flow, name="nolgia-sign-in", daemon=True).start()
        self.bump()

    def open_sign_in_page(self):
        if self.login is not None and self.login.prompt is not None:
            self.open_url(self.login.prompt.open_url)

    def cancel_sign_in(self):
        if self.login is not None:
            self.login.login.cancel()
            self.login = None
            self.bump()

    def _login_over(self, state, message):
        if self.login is state:
            self.login = None
        self.message = message
        self.bump()

    def _signed_in(self, state, token, base_url):
        if self.login is not state:
            return  # cancelled meanwhile
        self.login = None
        self.env_token = None
        self.env_email = ""
        self.settings.update(token=token.access_token, token_api_url=base_url, account_email=token.email or "",
                             token_expires_at=float(token.expires_at or 0))
        self.log("Signed in%s." % (" as %s" % token.email if token.email else ""))
        self.chat.reset(forget=False)
        resume, self._resume_connected = self._resume_connected, None
        if resume is False:
            # The sign-in ended while NOLGIA was Paused: it stays Paused.
            self.message = ""
            self.bump()
            return
        self.connect()

    def sign_out(self):
        self.cancel_sign_in()
        self.disconnect("You signed out of NOLGIA in DaVinci Resolve before this ran.")
        self._resume_connected = None
        self.env_token = None
        self.settings.update(token="", token_api_url="", account_email="", token_expires_at=0.0, connected=False)
        self.chat.reset()
        self.message = "Signed out."
        self.bump()

    # ------------------------------------------------------------ commands

    def note_stall(self, start, end):
        """The plugin was held up from start to end (time.monotonic()): no
        thread ran (see keeper.py)."""
        self.stalls.append((start, end))
        del self.stalls[:-STALLS_KEPT]

    def _count_from_stall(self, command):
        """A command read just after a hold up may have been handed over at
        any moment of it: count its time from the hold up's start."""
        for start, end in reversed(self.stalls):
            if start < command.received_at <= end + STALL_SLACK_SECONDS:
                self.log("Command %s (%s) came in while DaVinci Resolve held the plugin up; its time counts from "
                         "%.1f s before it was read." % (command.kind, command.id, command.received_at - start))
                command.received_at = start
                return

    def _needs_approval(self, ticket):
        command = ticket.command
        self._count_from_stall(command)
        if command.remaining() <= 0:
            return None  # _run_ticket says it ran out of time; nobody is asked
        if command.kind == "run":
            return self.ops.run_approval(command, bool(self.setting("ask_before_run")))
        if command.kind == "open":
            return self.ops.open_approval(command)
        if command.kind == "dit":
            return self.ops.dit_approval(command, ticket.prepared)
        if command.kind in ("grade", "grade_lut", "grade_fx", "grade_ref", "grade_scenes"):
            return self.ops.grade_approval(command)
        return None

    def _run_ticket(self, ticket):
        command = ticket.command
        if command.remaining() <= 0:
            self.log("Command %s (%s) ran out of time before DaVinci Resolve could run it; it did not run."
                     % (command.kind, command.id))
            return False, None, ("This ran out of time before DaVinci Resolve could run it (Resolve runs no script "
                                 "while it plays), so it did not run.")
        runner = getattr(self.ops, "do_" + command.kind, None)
        if runner is None:
            return False, None, "This plugin cannot do %s." % command.kind
        self.bump()
        try:
            result = runner(command.args, ticket.prepared, command)
            try:
                self.progress.step_done(command.id, command.kind, result)
            except Exception:  # the window's words never fail a command
                self.log("Could not note what %s did:\n%s" % (command.kind, traceback.format_exc()))
            return True, result, None
        except CommandError as err:
            return False, err.result, str(err)
        except Exception:
            return False, None, "DaVinci Resolve raised an error:\n" + traceback.format_exc()
        finally:
            self.update_snapshot()

    def _prepare(self, command, api):
        """Worker thread: network work a command needs before Resolve runs it."""
        if command.kind == "import_asset":
            return ops_module.prepare_import(command, api, self.snapshot, self.log)
        if command.kind == "dit":
            return ops_module.prepare_dit(command)
        return None

    def _on_approvals_changed(self):
        self.bump()
        if self.on_approval is not None:
            try:
                self.on_approval()
            except Exception as err:
                self.log("Could not show the request window (%s); use the NOLGIA window." % err)

    def on_main(self, fn, timeout=120.0):
        """Run fn on the main thread and return its value. From a worker
        thread; on the main thread itself it just calls fn."""
        if threading.get_ident() == self.main_ident:
            return fn()
        box = {}
        done = threading.Event()

        def job():
            try:
                box["value"] = fn()
            except BaseException as err:  # handed back to the waiting thread
                box["error"] = err
            finally:
                done.set()

        self.events.put(job)
        end = time.monotonic() + timeout
        while not done.wait(0.25):
            if self.closing or time.monotonic() > end:
                raise CommandError("DaVinci Resolve did not answer in time.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # ------------------------------------------------------------ main thread

    def update_snapshot(self):
        try:
            document = self.ops.document()
            version = self.ops.app_version()
        except Exception:
            document, version = {"name": ""}, ""
        snap = {
            "document": document,
            "allow_agent": bool(self.setting("allow_agent")),
            "app_version": version or self.snapshot.get("app_version", ""),
        }
        changed = (snap["document"], snap["allow_agent"]) != (
            self.snapshot.get("document"),
            self.snapshot.get("allow_agent"),
        )
        self.snapshot = snap
        self._last_snapshot = time.monotonic()
        if changed and self.worker is not None:
            self.worker.request_heartbeat()

    def tick(self):
        started = time.monotonic()
        if not self.has_window and self._tick_done_at is not None and started - self._tick_done_at > STALL_SECONDS:
            self.note_stall(self._tick_done_at, started)
        try:
            self._tick()
        finally:
            done = time.monotonic()
            if not self.has_window and done - started > STALL_SECONDS:
                self.note_stall(started, done)
            self._tick_done_at = done

    def _tick(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                event()
            except Exception:
                self.log("A NOLGIA task failed:\n" + traceback.format_exc())
        if self.executor.pump():
            self.bump()
        self.updates.tick()
        if self.worker is not None:
            if time.monotonic() - self._last_snapshot > 1.0:
                self.update_snapshot()
            if self.worker.finished.is_set():
                self._worker_done()

    def check_resolve(self, every=5.0):
        """Headless: notice when Resolve went away. Returns False then."""
        now = time.monotonic()
        if now - self._last_alive < every:
            return True
        self._last_alive = now
        if self.ops.alive():
            return True
        self.resolve_gone = True
        return False

    def serve(self, poll=0.02):
        """Block and run commands until switched off. For DaVinci Resolve
        without the NOLGIA window. Returns True after a normal stop (switch
        off, Ctrl+C or Resolve closing), False when it could not connect or
        NOLGIA stopped accepting the sign in."""
        self.apply_env()
        if self.worker is None and not self.connect():
            return False
        self.log("Serving NOLGIA commands. Press Ctrl+C to stop.")
        try:
            while self.worker is not None:
                self.tick()
                if not self.check_resolve():
                    self.log("DaVinci Resolve closed; switching off.")
                    self.disconnect("DaVinci Resolve closed before this ran.")
                    self._drain(10)
                    break
                time.sleep(poll)
        except KeyboardInterrupt:
            self.disconnect()
            self._drain(10)
        return self.clean_exit

    def _drain(self, seconds):
        end = time.monotonic() + seconds
        while self.worker is not None and time.monotonic() < end:
            self.tick()
            time.sleep(0.02)

    def shutdown(self, wait=0.0):
        self.closing = True
        self.cancel_sign_in()
        self.updates.stop()
        self.chat.close()
        if self.keeper is not None:
            self.keeper.stop()
        worker = self.worker
        if worker is not None:
            self.executor.close("DaVinci Resolve's NOLGIA window closed.")
            worker.stop()
            end = time.monotonic() + wait
            while not worker.finished.is_set() and time.monotonic() < end:
                self.tick()  # let a finishing command reach the main thread
                time.sleep(0.02)
            if not worker.finished.is_set():
                worker.kill()
                worker.finished.wait(min(wait, 2.0) if wait else 0)
        try:
            self.ops.abandon_render()
        except Exception as err:
            self.log("Could not stop NOLGIA's render (%s)." % err)
        try:
            self.ops.abandon_steps()
        except Exception as err:
            self.log("Could not tidy up NOLGIA's scratch timeline (%s)." % err)
        if self.lease is not None:
            self.lease.release()
            self.lease = None
        self.worker = None


def _base_url(env):
    return normalize_base_url(env.get("NOLGIA_API_URL") or DEFAULT_API_URL)


def _open_url(url):
    """The sign in page, in the default browser (Python's webbrowser module,
    which works the same on Windows, macOS and Linux)."""
    webbrowser.open(url)


def connect_resolve():
    """The Resolve object for a script running outside Resolve (External
    scripting set to Local), or None."""
    try:
        import DaVinciResolveScript as dvr  # noqa: N813 - Resolve's own module name
    except ImportError:
        return None
    try:
        return dvr.scriptapp("Resolve")
    except Exception:
        return None


def serve(resolve=None, env=None):
    """Connect and run NOLGIA commands until switched off (blocks)."""
    resolve = resolve or connect_resolve()
    env = os.environ if env is None else env
    log = Log(paths.config_dir(env=env))
    if resolve is None or not ops_module.call(resolve, "GetVersionString"):
        log("Could not reach DaVinci Resolve. Start DaVinci Resolve Studio and set Preferences > System > "
            "General > External scripting to Local, then try again.")
        return False
    controller = Controller(resolve, log=log, has_window=False, env=env)
    try:
        return controller.serve()
    finally:
        controller.shutdown(wait=5.0)
