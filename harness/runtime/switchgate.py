# harness/runtime/switchgate.py
# Purpose: Enforces each connection's on/off switch and disconnection where a provider request leaves (leases, gates, runtime kills).
# Used by: harness.providers.accounts, harness.providers.chain, harness.providers.quota_claude,
#   harness.providers.search.key_search, harness.runtime.dispatch_gate, harness.runtime.proxy and 5
#   other modules.
# A connection's switch, disconnection marker and credential generations (one file, read by
# accounts.gate_state) are read at the moment a request is dispatched, under a lease:
# - API requests leave through a run's egress proxy (a run's paid web search too:
#   harness.providers.search.key_search), each inside lease(): the file is read under a per-route read lock
#   and the bytes are written upstream before the lease ends.
# - Subscription runtimes (their own TLS, invisible per request) are admitted under a lease when
#   a session opens and before each turn, and registered; turning the connection off kills each
#   registered runtime's process tree and waits for it to end.
# turned_off/disconnected (called after the file was written) apply the change in this process
# and tell every other gate of this installation over its Unix socket (a per-user 0700 registry
# directory): each waits, under the route's write lock, for leases that began before to end,
# kills the route's runtimes and, for a disconnection, calls every holder's drop (an egress
# proxy's key, a search key). A lease taken after the write reads the
# file and is refused. A gate that does not confirm within the timeout is reported unconfirmed;
# the caller is not blocked longer. A lease carrying a credential generation or fingerprint from
# before a Disconnect is refused as disconnected even after the person connects again.
# Fail closed: a sandboxed process, which cannot read the file, gets Unknown and sends
# nothing. Not covered: a request already written to the provider is not recalled, and a
# runtime killed mid-request leaves whatever it already sent.

from __future__ import annotations

import atexit
import contextlib
import json
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

# How long one gate waits for the route's earlier leases before applying a switch turned off.
APPLY_SECONDS = 30.0
REGISTRY = "switch-gates"
# A connection's state at a gate: on, switched off, or disconnected (the
# person removed it; nothing left over may use it).
ON, OFF, DISCONNECTED = "on", "off", "disconnected"


# The dispatch decision (harness.runtime.dispatch_gate) refused the request; nothing was sent.
# decision holds the Decision, route its route; state is the class's switch state (ON here: the
# refusal was not the switch).
class Refused(Exception):
    state = ON

    # Inputs: decision is a refused dispatch_gate.Decision; the message is its reason, or
    #   "<route>: <code>" when it has none.
    def __init__(self, decision):
        super().__init__(decision.reason or f"{decision.route}: {decision.code}")
        self.route = decision.route
        self.decision = decision


# The connection is switched off; the request was not sent.
class TurnedOff(Refused):
    state = OFF

    # Builds the refusal with a TURNED_OFF Decision (skips Refused.__init__).
    def __init__(self, route: str):
        from harness.runtime import dispatch_gate

        Exception.__init__(self, f"{route} is turned off")
        self.route = route
        self.decision = dispatch_gate.Decision(False, route, "", dispatch_gate.TURNED_OFF,
                                               str(self), OFF)


# The connection was disconnected (or the request's credential is from before a Disconnect);
# the request was not sent. A TurnedOff, so callers catching TurnedOff also stop here.
class Disconnected(TurnedOff):
    state = DISCONNECTED

    # Builds the refusal with a DISCONNECTED Decision.
    def __init__(self, route: str):
        from harness.runtime import dispatch_gate

        Exception.__init__(self, f"{route} was disconnected")
        self.route = route
        self.decision = dispatch_gate.Decision(False, route, "", dispatch_gate.DISCONNECTED,
                                               str(self), DISCONNECTED)


# Returns: Disconnected for state DISCONNECTED, else TurnedOff (any other state, ON included).
def refusal(route: str, state: str) -> TurnedOff:
    return Disconnected(route) if state == DISCONNECTED else TurnedOff(route)


# Returns: The exception a refused decision is raised as: TurnedOff or Disconnected when its
#   state is OFF or DISCONNECTED, Refused otherwise.
def refused(decision) -> Refused:
    if decision.state in (OFF, DISCONNECTED):
        return refusal(decision.route, decision.state)
    return Refused(decision)


# The switch could not be read (a sandboxed process cannot read it). Callers treat it as a
# refusal: nothing is sent.
class Unknown(Exception):
    pass


# Returns: True when this process runs inside a Haskap sandbox (sandbox.MARKER is set).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Returns: ON, OFF or DISCONNECTED, read now through accounts.gate_state from the one file that
#   holds the switch, the disconnection marker and the generations. A credential from before a
#   Disconnect (older generation or revoked fingerprint) reads DISCONNECTED whatever the
#   connection is now.
def _read_state(route: str, generation: int | None = None, fingerprint: str | None = None) -> str:
    from harness.providers import accounts

    return accounts.gate_state(route, generation, fingerprint)


# Returns: (generation, fingerprint) from a lease message: generation only when an int (not bool),
#   fingerprint only when a non-empty string; None for either otherwise.
def _credential(msg: dict) -> tuple[int | None, str | None]:
    g = msg.get("generation")
    fp = msg.get("fingerprint")
    return (int(g) if isinstance(g, int) and not isinstance(g, bool) else None,
            str(fp) if isinstance(fp, str) and fp else None)


# Returns: True when route's state reads ON now (from the file, read by this process).
def _read_switch(route: str) -> bool:
    return _read_state(route) == ON


# Removes a disconnected connection's credential from this process when it is sandboxed (it
# cannot read the disconnection marker), out of the store and os.environ (credentials.withdraw;
# the value is kept for redaction only). Outside a sandbox nothing is removed: secret_for reads
# the marker at every use, so a later reconnection needs nothing given back.
# Returns: The names dropped ([] outside a sandbox or for a route with no key variable).
def drop_process_credentials(route: str) -> list[str]:
    if not _sandboxed():
        return []
    from harness import providers
    from harness.runtime import credentials

    a = providers.adapter(route)
    return credentials.withdraw([a.env] if a is not None and a.env else [])


# ------------------------------------------------------------------ a read-write lock

# A per-route read-write lock: many leases (readers) at once, or one switch being applied
# (writer). Writer-preferring: while a writer waits, new readers block, so a busy connection
# cannot delay a switch indefinitely. Readers wait without a timeout; the writer has one.
class _RW:
    # Starts unlocked: no readers, no writer, none waiting.
    def __init__(self) -> None:
        self._c = threading.Condition()
        self._readers = 0
        self._writer = False
        self._waiting = 0

    # Blocks until no writer holds or waits for the lock, then counts one more reader.
    def acquire_read(self) -> None:
        with self._c:
            while self._writer or self._waiting:
                self._c.wait()
            self._readers += 1

    # Counts one reader less and wakes waiters when none is left.
    def release_read(self) -> None:
        with self._c:
            self._readers -= 1
            if self._readers == 0:
                self._c.notify_all()

    # Waits up to timeout seconds for all readers and any writer to finish, then holds the lock.
    # Returns: True when acquired; False on timeout (new readers are blocked only while waiting).
    def acquire_write(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._c:
            self._waiting += 1
            try:
                while self._writer or self._readers:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    self._c.wait(left)
                self._writer = True
                return True
            finally:
                self._waiting -= 1
                if not self._writer:
                    self._c.notify_all()

    # Releases the writer and wakes every waiter.
    def release_write(self) -> None:
        with self._c:
            self._writer = False
            self._c.notify_all()


# ------------------------------------------------------------------ a process's gate

# This process's gate (one per process, through local()): a _RW lock per route for leases, the
# registered runtimes (_cutters: token -> (route, cut)), the credential holders (_holders: token
# -> drop), and a Unix socket, symlinked into the installation's registry, on which other
# processes announce a switch turned off or a connection disconnected. applied keeps every
# apply_off report. The socket is created lazily by listen() and removed by close() at exit.
class Gate:
    # Starts with no leases, runtimes, holders or socket.
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rw: dict[str, _RW] = {}
        self._cutters: dict[str, tuple[str, Callable[[], None]]] = {}
        self._holders: dict[str, Callable[[str], None]] = {}
        self._sock: socket.socket | None = None
        self._dir: Path | None = None
        self._entries: set[Path] = set()
        self.applied: list[dict] = []

    # Returns: The route's _RW lock, created on first use.
    def _route_lock(self, route: str) -> _RW:
        with self._lock:
            rw = self._rw.get(route)
            if rw is None:
                rw = self._rw[route] = _RW()
            return rw

    # Leases.

    # Holds a lease on route for the body: the state is read from the file after the read lock is
    # taken, so a switch turned off meanwhile waits (in apply_off) for the body to end.
    # Inputs: generation and fingerprint identify the request's credential; with purpose, the
    #   whole dispatch_gate.decide runs here under the lease, with the search settings read now.
    # Errors: TurnedOff when off; Disconnected when disconnected or the credential is from before
    #   a Disconnect; with purpose, refused(decision) (Refused, or TurnedOff/Disconnected) for a
    #   refusal. Nothing is yielded in those cases.
    # Side effects: listen() registers this process's gate first, so a switch turned off after the
    #   read always finds it.
    @contextlib.contextmanager
    def lease(self, route: str, *, generation: int | None = None,
              fingerprint: str | None = None, purpose: str = "", auth=None,
              mode: str = "") -> Iterator[None]:
        self.listen()
        rw = self._route_lock(route)
        rw.acquire_read()
        try:
            state = _read_state(route, generation, fingerprint)
            if state != ON:
                raise refusal(route, state)
            if purpose:
                from harness.runtime import dispatch_gate

                d = dispatch_gate.decide(route, purpose=purpose, auth=auth, mode=mode,
                                         state=state, search=_search_now(purpose))
                if not d.ok:
                    raise refused(d)
            yield
        finally:
            rw.release_read()

    # Returns: True when a lease on route (switch only, no purpose) would be granted now.
    def is_on(self, route: str) -> bool:
        try:
            with self.lease(route):
                return True
        except TurnedOff:
            return False

    # Registers a runtime on route; cut (which must return only once the runtime has ended) is
    # called when the connection is turned off or disconnected. Call it inside a lease, so a
    # switch turned off after the lease began finds the runtime.
    # Returns: The token for unregister.
    def register(self, route: str, cut: Callable[[], None]) -> str:
        token = uuid.uuid4().hex
        with self._lock:
            self._cutters[token] = (route, cut)
        return token

    # Forgets a registered runtime (no error for an unknown token).
    def unregister(self, token: str) -> None:
        with self._lock:
            self._cutters.pop(token, None)

    # Registers a holder of credentials (watch's dispatcher, for an egress proxy or a search key):
    # drop(route) is called on every disconnection and must have dropped what it holds for route
    # when it returns.
    # Returns: A token.
    # Side effects: listen() registers this process's gate.
    def hold(self, drop: Callable[[str], None]) -> str:
        self.listen()
        token = uuid.uuid4().hex
        with self._lock:
            self._holders[token] = drop
        return token

    # Applies a switch turned off or a disconnection that the file already records.
    # Returns: A report {pid, route, state, drained, runtimes_ended, holders_dropped (when
    #   disconnected), ok, ms, errors?}; ok only when the earlier leases drained and nothing failed.
    # Side effects: Appends the report to self.applied. When the file reads ON, answers at once
    #   and waits for nothing (the socket asks for no key, so a message alone cannot hold up a
    #   connection's requests). Otherwise takes the route's write lock (waiting up to timeout for
    #   earlier leases), re-reads the state, and for DISCONNECTED calls every holder's drop; for
    #   OFF or DISCONNECTED calls every registered cut of the route. On a lock timeout it still
    #   cuts and drops, without the lock, and reports drained False. Exceptions from drop and cut
    #   are collected in errors so the others still run.
    def apply_off(self, route: str, timeout: float = APPLY_SECONDS) -> dict:
        t0 = time.monotonic()
        if _read_state(route) == ON:
            out = {"pid": os.getpid(), "route": route, "state": ON, "drained": True,
                   "runtimes_ended": 0, "ok": True,
                   "ms": round((time.monotonic() - t0) * 1000, 1)}
            with self._lock:
                self.applied.append(out)
            return out
        rw = self._route_lock(route)
        drained = rw.acquire_write(timeout)
        cut = dropped = 0
        errors: list[str] = []
        state = ON
        try:
            # Only for a connection the file says is off or disconnected: a message that says
            # otherwise (or a connection turned on again since) ends and drops nothing.
            state = _read_state(route)
            with self._lock:
                cutters = ([c for r, c in self._cutters.values() if r == route]
                           if state != ON else [])
                holders = list(self._holders.values()) if state == DISCONNECTED else []
            if state == DISCONNECTED:
                for h in holders:
                    try:
                        h(route)
                        dropped += 1
                    except Exception as exc:  # noqa: BLE001 - the others still drop
                        errors.append(f"{type(exc).__name__}: {exc}"[:200])
            for c in cutters:
                try:
                    c()
                    cut += 1
                except Exception as exc:  # noqa: BLE001 - the others are still cut
                    errors.append(f"{type(exc).__name__}: {exc}"[:200])
        finally:
            if drained:
                rw.release_write()
        out = {"pid": os.getpid(), "route": route, "state": state, "drained": drained,
               "runtimes_ended": cut,
               **({"holders_dropped": dropped} if state == DISCONNECTED else {}),
               "ok": drained and not errors, "ms": round((time.monotonic() - t0) * 1000, 1),
               **({"errors": errors} if errors else {})}
        with self._lock:
            self.applied.append(out)
        return out

    # The socket other processes reach it on.

    # Creates this gate's socket on first call and links it into the installation's registry
    # (again whenever the registry path changes). Called before a lease reads the switch, so a
    # switch turned off after the read finds this process, or was written before the read.
    # Errors: RuntimeError through _own_dir when the registry is not this user's own directory;
    #   OSError from creating the socket or link.
    # Side effects: Creates /tmp/haskap-switch-*/gate.sock (directory 0700, socket 0600), starts the
    #   serving thread, registers close() with atexit, writes a symlink in the registry.
    def listen(self) -> None:
        reg = _registry()
        entry = reg / f"{os.getpid()}-{id(self):x}.sock"
        if self._sock is not None and entry in self._entries:
            return
        with self._lock:
            if self._sock is None:
                # A short directory of its own, under /tmp and never under TMPDIR (a test root's
                # or a person's, any depth): a Unix socket's path is limited to 107 bytes.
                # (Windows: in this user's local application data, which only they may read;
                # Winsock's AF_UNIX, as harness.runtime.winsock_unix makes it.)
                self._dir = Path(tempfile.mkdtemp(prefix="haskap-switch-", dir=_SHORT_DIR))
                os.chmod(self._dir, 0o700)
                path = self._dir / "gate.sock"
                if sys.platform == "win32":
                    from harness.runtime import winsock_unix

                    s = winsock_unix.unix_listen(str(path), 16)
                else:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.bind(str(path))
                    os.chmod(path, 0o600)
                    s.listen(16)
                self._sock = s
                from harness.runtime import served

                self._conns = served.Connections()
                threading.Thread(target=self._serve, daemon=True,
                                 name="haskap-switch-gate").start()
                atexit.register(self.close)
            if entry not in self._entries:
                # The registry of the installation this process reads now (a test's
                # configuration changes between tests).
                _own_dir(reg)
                with contextlib.suppress(FileNotFoundError):
                    entry.unlink()
                _register(entry, str(self._dir / "gate.sock"))
                self._entries.add(entry)

    # Accepts connections on the gate's socket, one daemon thread each, until the socket closes.
    def _serve(self) -> None:
        assert self._sock is not None
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            if self._conns.add(conn):
                threading.Thread(target=self._conns.serving(self._one), args=(conn,),
                                 daemon=True).start()

    # Answers one {"op": "off", "route"} message with apply_off's report, anything else with an
    # error. No key is needed: apply_off acts only on what the switch file says, so a message
    # cannot turn anything off, and for a connection that is on it waits for nothing. Only this
    # user can reach the socket (0700 directory, 0600 socket). Socket and JSON errors end it.
    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(5)
                f = conn.makefile("rw", encoding="utf-8")
                msg = json.loads(f.readline() or "{}")
                conn.settimeout(None)
                if msg.get("op") != "off" or not isinstance(msg.get("route"), str):
                    f.write(json.dumps({"ok": False, "error": "unknown request"}) + "\n")
                else:
                    f.write(json.dumps(self.apply_off(msg["route"])) + "\n")
                f.flush()
            except (OSError, ValueError):
                return

    # Removes the registry links, shuts the socket down and closes it (ending the accept loop),
    # ends the connections still open (harness.runtime.served) and removes its file and
    # directory (also run at exit). Errors are ignored.
    def close(self) -> None:
        from harness.runtime import served

        for entry in list(self._entries):
            with contextlib.suppress(OSError):
                entry.unlink()
        self._entries.clear()
        s, self._sock = self._sock, None
        if s is not None:
            served.close(s)
            self._conns.end()
        if self._dir is not None:
            with contextlib.suppress(OSError):
                (self._dir / "gate.sock").unlink()
            with contextlib.suppress(OSError):
                self._dir.rmdir()


# Returns: The registry directory path for this installation: tempfile.gettempdir() /
#   haskap-switch-gates-<uid>-<16 hex of sha256 of config_dir()>. Never inside the home
#   directory. Processes with different TMPDIR values do not share a registry.
def _registry() -> Path:
    import hashlib

    from harness.paths import config_dir

    tag = hashlib.sha256(str(config_dir()).encode()).hexdigest()[:16]
    # (Windows has no uid: its temporary folder is already this user's own.)
    uid = os.getuid() if hasattr(os, "getuid") else "w"
    return Path(tempfile.gettempdir()) / f"haskap-{REGISTRY}-{uid}-{tag}"


# Makes sure the registry is this user's own directory, mode 0700, creating it when missing.
# Errors: RuntimeError when the path is not a directory (a symlink included) or is owned by
#   another user: the switches are then not enforced through it; OSError from mkdir.
# Side effects: Creates the directory or resets its mode to 0700.
def _own_dir(reg: Path) -> None:
    import stat

    reg.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(reg)
    if sys.platform == "win32":
        # No owner number or mode bits: a folder (never a link) in this user's own temporary
        # folder, which Windows keeps to them.
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode) \
                or getattr(st, "st_reparse_tag", 0):
            raise RuntimeError(f"{reg} is not this user's own directory; the connection "
                               "switches cannot be enforced here")
        return
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError(f"{reg} is not this user's own directory; the connection "
                           "switches cannot be enforced here")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(reg, 0o700)


_GATE: Gate | None = None
_GATE_LOCK = threading.Lock()


# Returns: This process's Gate, created on first call (thread-safe).
def local() -> Gate:
    global _GATE
    with _GATE_LOCK:
        if _GATE is None:
            _GATE = Gate()
        return _GATE


# ------------------------------------------------------------------ turning a connection off

_last: dict[str, dict] = {}


# Tells every gate of this installation that route was turned off (the file says so already) and
# waits for each to apply it (accounts.set_permitted calls it).
# Returns: _broadcast's summary; unconfirmed lists the gates that did not confirm in time.
def turned_off(route: str) -> dict:
    return _broadcast(route)


# Tells every gate of this installation that route was disconnected (the marker is written
# already) and waits for each to apply it: earlier leases drained, runtimes ended, holders'
# keys and grants dropped. Same mechanism as turned_off: each gate reads the file to tell them
# apart.
# Returns: _broadcast's summary.
def disconnected(route: str) -> dict:
    return _broadcast(route)


# Applies route's change in this process's gate, then sends it to every other registered gate
# in parallel and waits for their reports.
# Returns: {route, state (this gate's reading), processes (reports with ok), unconfirmed,
#   runtimes_ended, holders_dropped (when disconnected), ms}. unconfirmed holds gates that
#   failed, answered not ok or timed out, this process when its own apply was not ok, and the
#   registry path when it could not be listed.
# Side effects: Removes registry links whose socket is gone (an ended process); stores the
#   summary for last(). Blocks up to about APPLY_SECONDS plus margins.
def _broadcast(route: str) -> dict:
    t0 = time.monotonic()
    reports: list[dict] = []
    unconfirmed: list[str] = []
    mine = local()
    reports.append(mine.apply_off(route))
    reg = _registry()
    try:
        _own_dir(reg)
        entries = [p for p in reg.iterdir() if p.suffix == ".sock" and p not in mine._entries]
    except (OSError, RuntimeError):
        entries = []
        unconfirmed.append(str(reg))
    lock = threading.Lock()

    # Sends the "off" message to one registered gate and files its reply under reports or
    # unconfirmed (thread body).
    def tell(entry: Path) -> None:
        try:
            target = _target(entry)
        except OSError:
            return
        s = None
        try:
            try:
                s = _connect(target, APPLY_SECONDS + 5)
            except (FileNotFoundError, ConnectionRefusedError):
                # A process that has ended: nothing of it can send.
                with contextlib.suppress(OSError):
                    entry.unlink()
                return
            s.sendall((json.dumps({"op": "off", "route": route}) + "\n").encode())
            f = s.makefile("r", encoding="utf-8")
            reply = json.loads(f.readline() or "{}")
            with lock:
                (reports if reply.get("ok") else unconfirmed).append(
                    reply if reply.get("ok") else entry.name)
        except (OSError, ValueError):
            with lock:
                unconfirmed.append(entry.name)
        finally:
            if s is not None:
                s.close()

    threads = [threading.Thread(target=tell, args=(e,), daemon=True) for e in entries]
    for t in threads:
        t.start()
    for t in threads:
        t.join(APPLY_SECONDS + 10)
    # reports[0] is this call's own report; applied[-1] may be a concurrent apply_off's.
    if not reports[0].get("ok"):
        unconfirmed.append(f"{os.getpid()}-local")
    out = {"route": route, "state": reports[0].get("state"), "processes": len(reports),
           "unconfirmed": unconfirmed,
           "runtimes_ended": sum(int(r.get("runtimes_ended") or 0) for r in reports),
           "ms": round((time.monotonic() - t0) * 1000, 1)}
    if out["state"] == DISCONNECTED:
        out["holders_dropped"] = sum(int(r.get("holders_dropped") or 0) for r in reports)
    _last[route] = out
    return out


# Returns: The summary of the last turned_off or disconnected of route in this process, or None.
def last(route: str) -> dict | None:
    return _last.get(route)


# ------------------------------------------------------------------ for whoever dispatches

# Errors: Unknown in a sandbox, which cannot read the connection's switch.
def _not_sandboxed() -> None:
    if _sandboxed():
        raise Unknown("this sandboxed process has no way to read the connection's switch")


# The lease every dispatcher writes a request inside; the caller must write the request's bytes
# before the body ends.
# Inputs: generation and fingerprint identify the credential as its holder read it; purpose
#   (dispatch_gate.MODEL or SEARCH), auth (default Authorization() when purpose is given) and
#   mode make dispatch_gate.decide run where the files are read, under the lease.
# Errors: TurnedOff or Disconnected (switch, or a credential from before a Disconnect, even after
#   reconnecting); Refused for another refusal with purpose; Unknown for a sandboxed process.
#   Fail closed: the body never runs in those cases.
# Side effects: Gate.lease on this process's gate.
@contextlib.contextmanager
def lease(route: str, *, generation: int | None = None,
          fingerprint: str | None = None, purpose: str = "", auth=None,
          mode: str = "") -> Iterator[None]:
    if purpose and auth is None:
        from harness.runtime import dispatch_gate

        auth = dispatch_gate.Authorization()
    _not_sandboxed()
    with local().lease(route, generation=generation, fingerprint=fingerprint,
                       purpose=purpose, auth=auth, mode=mode):
        yield


# Returns: The web search settings saved now for a SEARCH purpose (read in this process, which
#   must be outside the sandbox), else None.
def _search_now(purpose: str):
    from harness.runtime import dispatch_gate

    return dispatch_gate._settings_now() if purpose == dispatch_gate.SEARCH else None


# Runs dispatch_gate.decide here, with the state and search settings read now. Takes no lease.
# Returns: The Decision.
# Errors: Unknown in a sandbox.
def decision(route: str, *, purpose: str, auth=None, mode: str = "",
             generation: int | None = None, fingerprint: str | None = None):
    from harness.runtime import dispatch_gate

    auth = auth or dispatch_gate.Authorization()
    _not_sandboxed()
    return dispatch_gate.decide(
        route, purpose=purpose, auth=auth, mode=mode,
        state=_read_state(route, generation, fingerprint), search=_search_now(purpose))


# Returns: Whether route's switch is on now. Takes no lease.
# Errors: Unknown in a sandbox.
def is_on(route: str) -> bool:
    _not_sandboxed()
    return _read_switch(route)


# Returns: ON, OFF or DISCONNECTED for route now. Takes no lease.
# Errors: Unknown in a sandbox.
def state_of(route: str) -> str:
    _not_sandboxed()
    return _read_state(route)


# Returns: Every registered connection's state now (route -> ON/OFF/DISCONNECTED), or None in a
#   sandbox.
def states() -> dict[str, str] | None:
    from harness import providers

    if _sandboxed():
        return None
    return {rid: _read_state(rid) for rid in providers.registry()}


# What this process holds for connections (watch callbacks by token), and whether it is told of
# a disconnection (_WATCHING["how"]: "local", its own gate).
_DROPS: dict[str, Callable[[str], None]] = {}
_WATCH_LOCK = threading.Lock()
_WATCHING: dict[str, object] = {}
# Serialises watch()'s first setup, so concurrent first calls hold _dispatch once, not once each.
_WATCH_SETUP = threading.Lock()


# Calls every watch callback of this process for route; an exception in one is ignored so the
# others still run.
def _dispatch(route: str) -> None:
    with _WATCH_LOCK:
        drops = list(_DROPS.values())
    for d in drops:
        with contextlib.suppress(Exception):
            d(route)


# Registers drop(route) to be called when a connection is disconnected; it must have dropped what
# it holds for route when it returns.
# Returns: A function that removes this callback.
# Side effects: On first use in the process, outside a sandbox, holds _dispatch on this process's
#   gate. Then calls drop at once for each connection already disconnected (a process started
#   from an older copy of the keys); errors there are ignored. A sandboxed process is told
#   nothing; every lease it asks for is refused with Unknown anyway.
def watch(drop: Callable[[str], None]) -> Callable[[], None]:
    token = uuid.uuid4().hex
    with _WATCH_LOCK:
        _DROPS[token] = drop
    sandboxed = _sandboxed()
    with _WATCH_SETUP:
        with _WATCH_LOCK:
            how = _WATCHING.get("how")
        if how is None:
            if not sandboxed:
                gate = local()
                gate.hold(_dispatch)
                with _WATCH_LOCK:
                    _WATCHING["how"] = "local"
        elif how == "local":
            local().listen()
    with contextlib.suppress(Exception):
        for rid, state in (states() or {}).items():
            if state == DISCONNECTED:
                drop(rid)

    # Removes this watch's callback.
    def stop() -> None:
        with _WATCH_LOCK:
            _DROPS.pop(token, None)

    return stop


# Returns: Every registered connection's switch now (route -> on), or None in a sandbox.
def switches() -> dict[str, bool] | None:
    from harness import providers

    if _sandboxed():
        return None
    return {rid: _read_switch(rid) for rid in providers.registry()}


# ------------------------------------------------------------------ ending a runtime

# Returns: Every readable process's pid listed under its parent pid (from /proc).
def _children() -> dict[int, list[int]]:
    if sys.platform == "win32":
        from harness.runtime import windows_process
        out: dict[int, list[int]] = {}
        for pid, ppid in windows_process.parents().items():
            out.setdefault(ppid, []).append(pid)
        return out
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        out: dict[int, list[int]] = {}
        for pid, st in macos_process.table().items():
            out.setdefault(st["ppid"], []).append(pid)
        return out
    out: dict[int, list[int]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = Path(f"/proc/{d}/stat").read_text(encoding="utf-8")
        except OSError:
            continue
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
        out.setdefault(ppid, []).append(int(d))
    return out


# kill_tree on Windows, where a process is pinned by the handle its Popen holds (``_handle``,
# kept until it is reaped): the root is that handle's process, never whatever holds its pid now
# (a Popen-like object without one, or one reaped already, ends nothing). The tree (the root and
# what descends from it, each by its creation time: windows_process.descendants) is suspended
# first so it starts nothing more, scanned again, then every process of it ended deepest first,
# each only while it is still the process the scan saw (windows_process.send); then waits up to
# ``wait`` seconds until none runs.
# Returns: The pids of the tree found; empty when proc has ended or cannot be pinned.
def _windows_kill_tree(proc, wait: float) -> list[int]:
    from harness.runtime import windows_process

    handle = getattr(proc, "_handle", None)
    if handle is None or getattr(proc, "returncode", None) is not None:
        return []
    root = windows_process.handle_stat(int(handle))
    if root is None or root["pid"] != proc.pid or root["state"] == "Z":
        return []
    windows_process.send(proc.pid, root["start"], STOP)      # the tree, suspended
    found: dict[int, str] = {proc.pid: root["start"]}
    for pid in windows_process.descendants(proc.pid, root["start"]):
        st = windows_process.stat(pid)
        if st is not None:
            found[pid] = st["start"]
    for pid in reversed(list(found)):
        windows_process.send(pid, found[pid], KILL)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not all(_gone(p) for p in found):
        time.sleep(0.02)
    with contextlib.suppress(Exception):
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    return list(found)

# Returns: pid's start time (clock ticks since boot, /proc/<pid>/stat field 22), or None when
#   it cannot be read.
def _start_time(pid: int) -> str | None:
    if sys.platform == "win32":
        from harness.runtime import windows_process
        st = windows_process.stat(pid)
        return st["start"] if st and st["state"] != "Z" else None
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        st = macos_process.stat(pid)
        return st["start"] if st else None
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None



# Where a gate's socket folder is made: a short folder (a Unix socket's path is limited to 107
# bytes), /tmp and never TMPDIR (a test root's or a person's, any depth); on Windows this user's
# local application data, which only they may read.
_SHORT_DIR = (os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) if sys.platform == "win32" \
    else "/tmp"


# Records in the registry ``entry`` where this process's gate listens (``target``): a symlink to
# it, or on Windows (where making a symlink needs an administrator or developer mode) a file
# holding its path.
def _register(entry: Path, target: str) -> None:
    if sys.platform == "win32":
        entry.write_text(target, encoding="utf-8")
    else:
        os.symlink(target, entry)


# Returns: Where the gate registry ``entry`` says its gate listens (_register).
# Errors: OSError when it cannot be read.
def _target(entry: Path) -> str:
    if sys.platform == "win32":
        return entry.read_text(encoding="utf-8")
    return os.readlink(entry)


# Returns: A connection to the gate socket at ``target``, with ``timeout`` (Winsock's AF_UNIX on
#   Windows, harness.runtime.winsock_unix).
# Errors: OSError (FileNotFoundError, ConnectionRefusedError for a gate that has ended).
def _connect(target: str, timeout: float) -> socket.socket:
    if sys.platform == "win32":
        from harness.runtime import winsock_unix

        return winsock_unix.unix_connect(target, timeout)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(target)
    except BaseException:
        s.close()
        raise
    return s

# The signal that ends a process at once. Windows has no SIGKILL: there os.kill with SIGTERM
# is TerminateProcess, which is the same immediate end.
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)
# A pause (Windows has no SIGSTOP: harness.runtime.windows_process suspends the process for it).
STOP = getattr(signal, "SIGSTOP", 19)


# Sends sig (KILL unless given) to pid only while it is still the process that had start
# time start: the pid is pinned with a pidfd before the start time is compared, so a pid reused
# since the scan is left alone. Without pidfd support the comparison is made just before os.kill.
# Errors: None raised (ended processes and permission errors are ignored).
def _kill_same(pid: int, start: str | None, sig: int = KILL) -> None:
    if start is None:
        return
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        macos_process.send(pid, start, sig)
        return
    if sys.platform == "win32":
        # (os.kill there ends a process whatever the signal: a pause would end it.)
        from harness.runtime import windows_process
        windows_process.send(pid, start, sig)
        return
    try:
        fd = os.pidfd_open(pid)
    except (AttributeError, OSError):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if _start_time(pid) == start:
                os.kill(pid, sig)
        return
    try:
        if _start_time(pid) == start:
            signal.pidfd_send_signal(fd, sig)
    except OSError:
        pass
    finally:
        os.close(fd)


# Waits up to wait seconds until pid is stopped, ended or gone (/proc/<pid>/stat state T, t, Z
# or X): a process stopped while it was starting a child has that child by then.
def _held(pid: int, wait: float = 0.5) -> None:
    if sys.platform == "win32":
        return                  # a suspend there has taken hold once it returns
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            st = macos_process.stat(pid)
            if st is None or st["state"] in ("T", "Z", "X"):
                return
            time.sleep(0.002)
        return
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return
        if state in ("T", "t", "Z", "X"):
            return
        time.sleep(0.002)


# Returns: True when pid has no process or is a zombie (its sockets are closed already).
def _gone(pid: int) -> bool:
    if sys.platform == "win32":
        from harness.runtime import windows_process
        st = windows_process.stat(pid)
        return st is None or st["state"] == "Z"
    if sys.platform == "darwin":
        from harness.runtime import macos_process
        st = macos_process.stat(pid)
        return st is None or st["state"] in ("Z", "X")
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except OSError:
        return True
    return state in ("Z", "X")


# Kills a runtime: SIGKILL to proc (a subprocess.Popen) and every descendant, deepest first, and
# to its process group; then waits until none of them is running (none has a socket left) or
# wait seconds pass. proc is pinned first (run_control.pin_child: a pidfd while it is still this
# process's unreaped child), and its group is signalled through that pidfd, never by its number.
# The tree is stopped (SIGSTOP) before it is scanned, level by level until a scan finds nothing
# new: a stopped process starts nothing, so a child it was starting (a sandbox, for one) is
# found and killed with it instead of living on. Each other pid's start time is read right
# after the scan and checked again when it is signalled (_kill_same), so a pid reused in
# between is not hit.
# Returns: The pids of the tree found (each signalled only while it is still the process the
#   scan saw); empty when proc was reaped already or could not be pinned (its pid and its
#   group's number may be another's by then, so nothing is signalled).
# Errors: None raised for ended processes or permission errors (suppressed).
def kill_tree(proc, wait: float = 5.0) -> list[int]:
    if sys.platform == "win32":
        return _windows_kill_tree(proc, wait)
    from harness.runtime import run_control

    pinned = run_control.pin_child(proc) if proc.returncode is None else None
    pids: list[int] = []
    if pinned is not None:
        fd, root = pinned
        try:
            with contextlib.suppress(OSError):
                run_control.signal_pin(fd, STOP)
            _held(proc.pid)
            pids.append(proc.pid)
            starts = {proc.pid: root.start}
            for _level in range(64):
                kids = _children()
                new = [k for p in pids for k in kids.get(p, []) if k not in starts]
                if not new:
                    break
                for k in new:
                    starts[k] = _start_time(k)
                    pids.append(k)
                    _kill_same(k, starts[k], STOP)
                for k in new:
                    _held(k)
            for p in reversed(pids):
                _kill_same(p, starts[p])
            run_control.signal_group(fd, proc.pid, KILL)
        finally:
            os.close(fd)
    with contextlib.suppress(Exception):
        proc.wait(timeout=wait)
    deadline = time.monotonic() + wait
    for p in pids:
        while not _gone(p) and time.monotonic() < deadline:
            time.sleep(0.005)
    return pids
