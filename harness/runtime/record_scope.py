# harness/runtime/record_scope.py
# Purpose: Decides which saved records (tickets, attachments, runs) a sandboxed command may reach, and serves its view of them.
# Used by: harness.cli, harness.runtime.sandbox, harness.runtime.macos_sandbox,
#   harness.runtime.claims, harness.documents.attachments.
# Which saved records a sandboxed command may reach. The tickets folder holds the tasks
# (*.md) and the attachments (attachments/<id>/). A run's agents' tools may read anything the
# sandbox shows them, so a sandboxed command is shown a view in place of the folder.
# Before the sandbox starts, the supervisor decides the command's allow-list (Scope, built
# by build()) and makes the view (View): a fresh staging directory mounted writable where
# the tickets folder is, with only the allowed tickets bind-mounted into it, read-only. A
# command built with no ticket (preflight, the checks) gets an empty view.
# What needs the whole folder is done by the supervisor on the host through a key-checked
# Unix socket service (Service): ticket claims are taken where every run's claims are
# visible (claim). Inside, lookups by id also go through check(), which refuses and records
# (record_refusals.jsonl in the command's run directory) any id not on the allow-list (no
# attachment is on it). These in-process checks are a second layer; the mount view is what
# keeps other records out of reach. Records are never moved or deleted for any of this. The
# UI server, outside every sandbox, reads every record.

from __future__ import annotations

import contextlib
import hmac
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ENV = "HASKAP_RECORD_SCOPE"
SOCKET_NAME = "haskap-records.sock"
SOCKET_ENV = "HASKAP_RECORDS_SOCKET"
KEY_ENV = "HASKAP_RECORDS_KEY"
REFUSALS = "record_refusals.jsonl"
KINDS = ("ticket", "run")


# Raised when the records a command is for cannot be established or a request to the
# supervisor's record service fails or is refused.
class ScopeError(RuntimeError):
    pass


# The allow-list of one sandboxed command, built by build() on the host and handed into
# the sandbox as JSON in HASKAP_RECORD_SCOPE. Not a secret: ids and paths of its own records.
# State: tickets are resolved paths; runs holds the command's own run id first, then its
# lineage.
@dataclass
class Scope:
    tickets_root: str
    command: str = ""
    tickets: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    # Where a refusal is recorded: the command's own run directory.
    log: str = ""
    # The runs folder, where the supervisor takes the command's ticket claims.
    runs_root: str = ""

    # Tells whether ident of kind is on the allow-list.
    # Returns: True for a listed run id, or a ticket whose resolved path equals a listed one;
    #   False otherwise and for any other kind (an attachment among them).
    def allows(self, kind: str, ident: str) -> bool:
        ident = str(ident or "")
        if kind == "run":
            return ident in self.runs
        if kind == "ticket":
            want = _resolved(ident)
            return any(_resolved(t) == want for t in self.tickets)
        return False

    # Returns the scope as sorted JSON, the value of HASKAP_RECORD_SCOPE.
    def to_env(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    # Builds a Scope from HASKAP_RECORD_SCOPE's JSON, ignoring unknown keys. Field types are
    #   not checked.
    # Errors: ValueError for invalid JSON; TypeError for a value that is not an object or
    #   one without tickets_root.
    @classmethod
    def from_env(cls, text: str) -> Scope:
        raw = json.loads(text)
        return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})


# Returns p resolved as a string, or p unchanged when resolving fails.
def _resolved(p: str | Path) -> str:
    try:
        return str(Path(p).resolve())
    except (OSError, RuntimeError):
        return str(p)


# Returns the current UTC time in ISO 8601 form.
def _now() -> str:
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------
# Inside: the command's own scope, and the check every lookup by id makes
# --------------------------------------------------------------------------

# Returns this process's scope from HASKAP_RECORD_SCOPE, or None when the variable is
# unset (outside a scoped sandbox).
# A value that cannot be read gives a scope with no tickets folder and an empty allow-list,
# which refuses every lookup (fail closed).
def current() -> Scope | None:
    text = os.environ.get(ENV)
    if not text:
        return None
    try:
        return Scope.from_env(text)
    except (ValueError, TypeError, KeyError):
        # A scope that does not read allows nothing.
        return Scope(tickets_root="", command="unreadable")


# Tells whether scope governs lookups in tickets_root: True when tickets_root is None or
# the scope names no folder, else when both resolve to the same path.
def _applies(scope: Scope, tickets_root: Path | str | None) -> bool:
    if tickets_root is None or not scope.tickets_root:
        return True
    return _resolved(tickets_root) == _resolved(scope.tickets_root)


# Tells whether this process may use record ident of kind.
# Inputs: tickets_root is the folder being looked up in; scope defaults to current().
# Returns: True outside a scoped sandbox, for a folder the scope does not govern, or for an
#   allowed record; False otherwise.
# Side effects: A refusal is recorded through record_refusal (stderr and the run's log).
def check(kind: str, ident: str, *, tickets_root: Path | str | None = None,
          scope: Scope | None = None) -> bool:
    scope = scope if scope is not None else current()
    if scope is None or not _applies(scope, tickets_root):
        return True
    if scope.allows(kind, ident):
        return True
    record_refusal(scope, kind, ident, "not one of this command's own records or the context "
                   "chosen for it")
    return False


# Records a refused lookup or request.
# Side effects: Prints one line to stderr; appends a JSON row (time, kind, id, reason, by,
#   command) to scope.log when set, creating its folder. A failing write is ignored.
def record_refusal(scope: Scope, kind: str, ident: str, why: str, *, by: str = "") -> None:
    row = {"ts": _now(), "kind": kind, "id": str(ident)[:300], "why": why,
           "by": by or "the command", "command": scope.command}
    print(f"refused: {kind} {str(ident)[:120]!r}: {why}", file=sys.stderr)
    if scope.log:
        with contextlib.suppress(OSError):
            Path(scope.log).parent.mkdir(parents=True, exist_ok=True)
            with open(scope.log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")


# Returns the refusal rows a command recorded in run_dir/record_refusals.jsonl; [] when
# the file cannot be read; lines that are not JSON are skipped.
def refusals(run_dir: Path) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for line in (Path(run_dir) / REFUSALS).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
    return out


# Sends one request to the supervisor's record service and reads its one-line answer.
# Returns: The parsed answer ({} for an empty one), or None when HASKAP_RECORDS_SOCKET is
#   unset (no service).
# Errors: OSError through connect, send or receive (including the timeout); ValueError
#   for an answer that is not JSON.
# Side effects: Connects to the Unix socket; the request carries the key from
#   HASKAP_RECORDS_KEY (or harness.runtime.credentials.secret_for).
def _ask(msg: dict, timeout: float = 30.0) -> dict | None:
    path = os.environ.get(SOCKET_ENV)
    if not path:
        return None
    from harness.runtime.credentials import secret_for

    key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        f = s.makefile("rw", encoding="utf-8")
        f.write(json.dumps({**msg, "key": key}) + "\n")
        f.flush()
        return json.loads(f.readline() or "{}")


# Has the supervisor take a ticket claim, since the sandbox shows no other run's claims.
# Inputs: identity is the task's identity (harness.runtime.claims.identity_of).
# Returns: {"path", "created_at"} for a claim taken; {"error"} when a live run holds the
#   task, the supervisor refused, or it gave no answer; None outside a scoped sandbox or
#   without a record service.
# Errors: ScopeError when the request to the service fails.
def claim_ticket(ticket_id: str, run_id: str, identity: str = "") -> dict | None:
    if current() is None or not os.environ.get(SOCKET_ENV):
        return None
    try:
        answer = _ask({"op": "claim", "ticket_id": ticket_id, "run_id": run_id,
                       "identity": identity})
    except (OSError, ValueError) as exc:
        raise ScopeError(f"the ticket could not be claimed by the supervisor: {exc}") from exc
    return answer or {"error": "the supervisor did not answer the claim"}


# Asks the supervisor to release a claim it holds for this command; best effort, request
# errors are ignored, and nothing happens without a record service.
def release_ticket(ticket_id: str, identity: str = "") -> None:
    with contextlib.suppress(OSError, ValueError):
        _ask({"op": "release", "ticket_id": ticket_id, "identity": identity})


# --------------------------------------------------------------------------
# Outside: the allow-list, decided by the supervisor before the sandbox starts
# --------------------------------------------------------------------------

# Builds the allow-list for one command on the host.
# Inputs: command names it (run, resume, ...); ticket is the ticket the command is for;
#   lineage are the runs it continues.
# Returns: The Scope. runs is run_id then lineage; log is <runs_root>/<run_id>/
#   record_refusals.jsonl when run_id is given. Tickets: the given one.
def build(command: str, *, tickets_root: Path, runs_root: Path, run_id: str = "",
          ticket: str | Path | None = None,
          lineage: list[str] | tuple[str, ...] = ()) -> Scope:
    root = Path(tickets_root)
    scope = Scope(tickets_root=str(root), command=command,
                  runs=[r for r in dict.fromkeys([run_id, *lineage]) if r],
                  log=str(Path(runs_root) / run_id / REFUSALS) if run_id else "",
                  runs_root=str(runs_root))
    if ticket:
        scope.tickets.append(_resolved(ticket))
    return scope


# --------------------------------------------------------------------------
# Outside: the view the sandbox shows in place of the tickets folder
# --------------------------------------------------------------------------

# The tickets folder as one sandboxed command sees it, made by the supervisor on the host.
# State: stage is a private (mkdtemp, 0700) directory mounted writable in place of the
# tickets folder; claims holds the ticket claims taken for the command. claim() runs on the
# supervisor's side, under _lock. Lifecycle: mount() before the sandbox starts, close() after
# it ends.
class View:
    # Creates the view and its empty staging directory for scope.
    # Side effects: Creates a temporary directory (haskap-records-*) in the host's temp dir.
    def __init__(self, scope: Scope):
        self.scope = scope
        self.root = Path(scope.tickets_root)
        self.stage = Path(tempfile.mkdtemp(prefix="haskap-records-")).resolve()
        # Seatbelt cannot mount a staging directory over the real tickets root.
        # Native commands use this private root explicitly instead.
        self.native = sys.platform == "darwin"
        self._lock = threading.Lock()
        self.claims: dict[tuple[str, str], object] = {}

    # The mounts --------------------------------------------------------

    # Adds the view's bind mounts to binds.views (and binds.read_only for an outside ticket).
    # Errors: OSError through mkdir or touch.
    # Side effects: Creates the tickets folder if missing; creates mount points in the stage.
    # Mounts: the stage writable over the tickets folder; each allowed ticket inside the folder
    # read-only at its place. A ticket outside the tickets folder is bound read-only where it is.
    def mount(self, binds) -> None:
        if self.native:
            self._native_mount(binds)
            return
        scope, root, stage = self.scope, self.root, self.stage
        # A bind needs its mount point: the folder, as a writable bind of it
        # always made it, so bubblewrap never has to create it in a parent
        # that is read-only inside.
        root.mkdir(parents=True, exist_ok=True)
        binds.views.append((stage, root, True))
        for t in scope.tickets:
            p = Path(t)
            if not p.is_file():
                continue
            try:
                rel = p.relative_to(root.resolve())
            except ValueError:
                try:
                    rel = p.relative_to(root)
                except ValueError:
                    rel = None
            if rel is None:
                # A ticket kept elsewhere (an earlier layout, a file the
                # person named): itself, read-only, wherever it is.
                binds.add_ro(p)
                continue
            (stage / rel).parent.mkdir(parents=True, exist_ok=True)
            (stage / rel).touch()
            binds.views.append((p, root / rel, False))

    def _native_mount(self, binds) -> None:
        """Stage only this scope's tickets; filesystem grants follow real targets.

        Links give each ticket its name in the stage while the native policy grants its
        resolved file, read-only, never the shared root.
        """
        root, stage, scope = self.root, self.stage, self.scope
        root.mkdir(parents=True, exist_ok=True)
        binds.add_rw(stage)

        def link(real, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(real.resolve(), target_is_directory=real.is_dir())
            binds.add_ro(real)

        for ticket in scope.tickets:
            real = Path(ticket)
            if not real.is_file():
                continue
            binds.add_ro(real)
            try:
                rel = real.resolve().relative_to(root.resolve())
            except ValueError:
                continue
            link(real, stage / rel)
        # The outer supervisor rewrites only --tickets-root. No global data
        # relocation is performed: paths to runs, approvals and settings retain
        # their canonical identity and normal service gates.
        binds.native_records = (root.resolve(), stage.resolve())

    def child_scope(self) -> Scope:
        if not self.native:
            return self.scope
        raw = asdict(self.scope)
        raw["tickets_root"] = str(self.stage.resolve())
        # A ticket is named by its canonical path and by its place in the stage: both
        # name the same pre-authorized ticket, never another one.
        raw["tickets"] = list(self.scope.tickets)
        for ticket in self.scope.tickets:
            try:
                rel = Path(ticket).resolve().relative_to(self.root.resolve())
            except ValueError:
                continue
            raw["tickets"].append(str(self.stage.resolve() / rel))
        return Scope(**raw)

    # Takes and holds the command's claim on a task in <runs_root>/claims on the host.
    # Inputs: run_id must be the command's own run (the first of scope.runs).
    # Returns: {"path", "created_at"} for the claim, also when it was already held here;
    #   {"error"} when another live run holds the task.
    # Errors: ScopeError when the scope has no runs folder or run_id is not its own run;
    #   ValueError through claims.claim_ticket for an invalid identity.
    # Side effects: Holds the flock until release() or close() (or the supervisor exits).
    def claim(self, ticket_id: str, run_id: str, identity: str = "") -> dict:
        from harness.runtime import claims

        if not self.scope.runs_root or not run_id or run_id not in self.scope.runs[:1]:
            raise ScopeError("this command has no run of its own to claim a ticket for")
        with self._lock:
            held = self.claims.get((ticket_id, identity))
            if held is None:
                try:
                    held = claims.claim_ticket(root=Path(self.scope.runs_root) / "claims",
                                               ticket_id=ticket_id, run_id=run_id,
                                               identity=identity)
                except claims.TicketClaimed as exc:
                    return {"error": str(exc)}
                self.claims[(ticket_id, identity)] = held
        return {"path": str(held.path), "created_at": held.created_at}

    # Releases the claim held for (ticket_id, identity), if any.
    def release(self, ticket_id: str, identity: str = "") -> None:
        with self._lock:
            held = self.claims.pop((ticket_id, identity), None)
        if held is not None:
            held.release()

    # Ends the view: releases every claim held for the command and removes the staging
    # directory.
    def close(self) -> None:
        for ticket_id, identity in list(self.claims):
            self.release(ticket_id, identity)
        shutil.rmtree(self.stage, ignore_errors=True)

# The record service's answer to a request that is JSON but not an object.
NOT_AN_OBJECT = {"error": "refused: the request is not a JSON object"}


# The supervisor's side of a view: a Unix socket server that answers claim and release
# requests from the sandboxed command holding the key. The socket lives
# in the sandbox's private /tmp (host path given to __init__) and is chmodded 0600 right
# after bind. One daemon thread accepts; each connection gets its own daemon thread and
# one request. stop() closes the socket and removes its file.
class Service:
    # Binds the socket at path, sets it 0600, listens and starts the accepting thread.
    # Errors: OSError through bind (for example when path exists) or chmod.
    def __init__(self, path: Path, key: str, view: View):
        self.path, self.key, self.view = Path(path), key, view
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(16)
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True, name="haskap-record-service").start()

    # Accepts connections until the socket is closed, one daemon thread per connection.
    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self._conns.add(conn):
                threading.Thread(target=self._conns.serving(self._one), args=(conn,),
                                 daemon=True).start()

    # Reads one JSON line from conn, writes the answer as one JSON line and closes it.
    # A connection that fails or sends something that is not JSON is closed without an answer.
    # JSON that is not an object is answered with NOT_AN_OBJECT and recorded nowhere (it
    # carries no key, so it says nothing about who sent it).
    # The connection has a 30 second timeout; the line length is not limited.
    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(30)
                f = conn.makefile("rw", encoding="utf-8")
                line = f.readline()
                if not line and self._conns.ended:
                    return          # ended by stop before any request: nothing to answer or record
                msg = json.loads(line or "{}")
                f.write(json.dumps(self.answer(msg) if isinstance(msg, dict) else NOT_AN_OBJECT) + "\n")
                f.flush()
            except (OSError, ValueError):
                return

    # Answers one request.
    # Returns: The operation's result; {"error"} for a wrong key, an operation that raises,
    #   or an unknown operation.
    # Side effects: A wrong key (compared with hmac.compare_digest) and an operation that
    #   raises are recorded as refusals; an unknown operation is not recorded.
    def answer(self, msg: dict) -> dict:
        if not hmac.compare_digest(str(msg.get("key") or ""), self.key):
            record_refusal(self.view.scope, "service", str(msg.get("op") or ""),
                           "refused: not this command's orchestrator", by="the supervisor")
            return {"error": "refused: not this command's orchestrator"}
        op = msg.get("op")
        try:
            if op == "claim":
                return self.view.claim(str(msg.get("ticket_id") or ""), str(msg.get("run_id") or ""),
                                       str(msg.get("identity") or ""))
            if op == "release":
                self.view.release(str(msg.get("ticket_id") or ""), str(msg.get("identity") or ""))
                return {"released": True}
        except Exception as exc:  # noqa: BLE001 - said to the command, which raises it
            record_refusal(self.view.scope, "service",
                           str(msg.get("ticket_id") or op or ""), f"refused: {exc}",
                           by="the supervisor")
            return {"error": str(exc)[:300]}
        return {"error": "unknown request"}

    # Shuts the socket down and closes it (ending the accept loop), removes its file and ends
    # the connections still open (harness.runtime.served); errors are ignored.
    def stop(self) -> None:
        from harness.runtime import served

        served.close(self.sock)
        with contextlib.suppress(OSError):
            self.path.unlink()
        self._conns.end()


# Returns the services callable for sandbox.run_supervised: it starts the record service
# for view, then whatever inner starts.
def with_service(view: View, inner=None):
    import secrets

    # Starts the record service in private_tmp with a fresh random key.
    # Returns: (environment for the command, stop function). The environment holds inner's
    #   variables, HASKAP_RECORDS_SOCKET (/tmp/haskap-records.sock as seen inside),
    #   HASKAP_RECORDS_KEY and HASKAP_RECORD_SCOPE.
    # If inner raises, the record service already started is not stopped.
    def services(private_tmp: Path):
        key = secrets.token_urlsafe(32)
        svc = Service(Path(private_tmp) / SOCKET_NAME, key, view)
        try:
            env, stop = ({}, None) if inner is None else inner(private_tmp)
        except BaseException:
            svc.stop()
            raise

        # Stops the record service, then inner's services.
        def stop_all():
            svc.stop()
            if stop is not None:
                stop()

        return {**env, SOCKET_ENV: "/tmp/" + SOCKET_NAME, KEY_ENV: key,
                ENV: view.child_scope().to_env()}, stop_all

    return services


# Lists records of the tickets folder this process can see that its scope does not name,
# for sandbox.verify run inside the sandbox.
# Returns: One line per non-empty attachment folder (no command is given one) or non-empty
#   top-level ticket not on the allow-list; [] when the view holds only its own, or when the
#   scope names no existing folder.
# Tickets below the top level are not checked; listing errors are ignored.
def visible_problems(scope: Scope) -> list[str]:
    from harness.documents import attachments

    root = Path(scope.tickets_root)
    if not scope.tickets_root or not root.is_dir():
        return []
    out: list[str] = []
    with contextlib.suppress(OSError):
        for p in attachments.root_of(root).iterdir():
            if any(p.iterdir()):
                out.append(f"attachment {p.name} is visible but not this command's")
    with contextlib.suppress(OSError):
        for p in root.glob("*.md"):
            if p.stat().st_size and not scope.allows("ticket", str(p)):
                out.append(f"ticket {p.name} is visible but not this command's")
    return out
