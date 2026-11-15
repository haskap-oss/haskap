# harness/runtime/record_scope.py
# Purpose: Decides which saved records (tickets, conversations, attachments) a sandboxed command may reach, and serves its view of them.
# Used by: harness.cli, harness.runtime.sandbox, harness.runtime.claims, harness.decide.attachments,
#   harness.decide.spec_session, harness.context.planner_context, and 1 other module.
# Which saved records a sandboxed command may reach. The tickets folder holds every
# conversation of the installation: the tickets (*.md), the transcripts
# (sessions/<id>.jsonl), the streamed replies (sessions/streams/<id>/), the request ledgers
# and the attachments (attachments/<id>/). A run's agents' tools may read anything the
# sandbox shows them, so a sandboxed command is shown a view in place of the folder.
# Before the sandbox starts, the supervisor decides the command's allow-list (Scope, built
# by build()) and makes the view (View): a fresh staging directory mounted writable where
# the tickets folder is, with only the allowed records bind-mounted into it. For run and
# resume: the run's ticket, the conversation that wrote it and that conversation's
# attachments, all read-only. For a conversation turn (spec-turn, spec): a staged copy of
# the transcript, which the supervisor validates and promotes, plus its streamed replies,
# request ledger and attachments, which are bound writable and written directly; and its
# ticket, read-only. A command built with no ticket and no conversation (preflight, the
# checks) gets an empty view. Anything else the command writes into the staging directory
# is discarded when the view is closed.
# What needs the whole folder is done by the supervisor on the host through a key-checked
# Unix socket service (Service): a new ticket's file is created with the next serial
# (place_ticket), the transcript is promoted after checks (promote), and ticket claims are
# taken where every run's claims are visible (claim). Inside, lookups by id also go
# through check(), which refuses and records (record_refusals.jsonl in the command's run
# directory) any id not on the allow-list. These in-process checks are a second layer;
# the mount view is what keeps other records out of reach. Records are never moved or
# deleted for any of this. The UI server, outside every sandbox, reads every record.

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
KINDS = ("session", "attachment", "ticket", "run")
# The commands that may ask for their project's context (a Task Planner turn), and how many
# project_context tool calls (search and read) and packs one command may ask for.
CONTEXT_COMMANDS = ("spec-turn", "spec")
MAX_TOOL_CALLS_PER_COMMAND = 6
MAX_PACKS_PER_COMMAND = 4


# Raised when the records a command is for cannot be established or a request to the
# supervisor's record service fails or is refused.
class ScopeError(RuntimeError):
    pass


# The allow-list of one sandboxed command, built by build() on the host and handed into
# the sandbox as JSON in HASKAP_RECORD_SCOPE. Not a secret: ids and paths of its own records.
# State: tickets are resolved paths; sessions and attachments are ids, with the writable
# subsets; runs holds the command's own run id first, then its lineage.
@dataclass
class Scope:
    tickets_root: str
    command: str = ""
    sessions: list[str] = field(default_factory=list)
    writable_sessions: list[str] = field(default_factory=list)
    tickets: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)
    writable_attachments: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    # Where a refusal is recorded: the command's own run directory.
    log: str = ""
    # The runs folder, where the supervisor takes the command's ticket claims.
    runs_root: str = ""

    # Tells whether ident of kind is on the allow-list.
    # Returns: True for a listed session, attachment or run id, or a ticket whose resolved
    #   path equals a listed one; False otherwise and for any other kind.
    def allows(self, kind: str, ident: str) -> bool:
        ident = str(ident or "")
        if kind == "session":
            return ident in self.sessions
        if kind == "attachment":
            return ident in self.attachments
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


# Has the supervisor create a new ticket file on the host, where every ticket is visible,
# so its serial is the next one.
# Returns: The new file's path; None outside a scoped sandbox or for a folder the scope
#   does not govern (the caller then creates the file itself).
# Errors: ScopeError when the request fails, there is no record service, or the supervisor
#   refuses.
def place_ticket(text: str, ticket_id: str, root: Path) -> Path | None:
    scope = current()
    if scope is None or not _applies(scope, root):
        return None
    try:
        answer = _ask({"op": "ticket", "text": text, "ticket_id": ticket_id})
    except (OSError, ValueError) as exc:
        raise ScopeError(f"the ticket could not be saved by the supervisor: {exc}") from exc
    if answer is None:
        raise ScopeError("this sandbox has no record service to save the ticket with")
    if not answer.get("path"):
        raise ScopeError(f"the ticket was not saved: {answer.get('error') or 'refused'}")
    return Path(answer["path"])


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


# Asks the supervisor for the project context of this command's conversation
#   (harness.context.project_context, run on the host where every record is visible).
# Inputs: msg {"mode": "pack"|"search"|"read", "query", "ref", "chain", "transcript_chars",
#   "exclude_runs", "repo"}; the conversation is never named: the supervisor takes it from
#   the command's own scope.
# Returns: The service's answer (a PACK, {"items", "calls_left"}, {"item", "related",
#   "calls_left"} or {"error"}); {"error"} when the request fails or there is no record
#   service; None outside a scoped sandbox (the caller then calls
#   harness.context.project_context itself).
def project_context(msg: dict) -> dict | None:
    if current() is None:
        return None
    if not os.environ.get(SOCKET_ENV):
        return {"error": "this sandbox has no record service for project context"}
    try:
        answer = _ask({**msg, "op": "project_context"})
    except (OSError, ValueError) as exc:
        return {"error": f"the supervisor did not answer: {type(exc).__name__}"}
    return answer if isinstance(answer, dict) else {"error": "the supervisor did not answer"}


# Asks the supervisor to promote the conversation at once after it was saved, so the page
# reads the saved version while the command still runs.
# Returns: Nothing. Does nothing outside a scoped sandbox, for another folder, or for a
#   conversation that is not writable here; request errors are ignored.
# Whatever is not promoted now is promoted when the view is closed (View.close).
def saved(tickets_root: Path, session_id: str) -> None:
    scope = current()
    if scope is None or not _applies(scope, tickets_root) or session_id not in scope.writable_sessions:
        return
    with contextlib.suppress(OSError, ValueError):
        _ask({"op": "promote"})


# --------------------------------------------------------------------------
# Outside: the allow-list, decided by the supervisor before the sandbox starts
# --------------------------------------------------------------------------

# Returns the attachment ids a conversation sent, in order and without duplicates.
# An id counts only when it is named on one of the conversation's own messages, has the
# attachment id format, and its record.json binds it to this conversation; unreadable
# records are skipped.
def owned_attachments(tickets_root: Path, session) -> list[str]:
    from harness.documents import attachments

    out: list[str] = []
    root = attachments.root_of(Path(tickets_root))
    for turn in session.turns:
        for att in turn.attachments:
            if att in out or not attachments.ID.fullmatch(att or ""):
                continue
            try:
                rec = json.loads((root / att / "record.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict) and rec.get("session_id") == session.session_id:
                out.append(att)
    return out


# Returns the id of the conversation that wrote ticket, or "" for no ticket or a ticket no
# conversation wrote.
# Errors: SessionError through spec_session.session_id_for_ticket.
def session_for_ticket(tickets_root: Path, ticket: str | Path | None) -> str:
    from harness.decide import spec_session

    if not ticket:
        return ""
    return spec_session.session_id_for_ticket(Path(tickets_root), ticket)


# Builds the allow-list for one command on the host.
# Inputs: command names it (run, resume, spec-turn, spec, ...); ticket is the ticket the
#   command is for; session_id names the conversation directly, else it is found from
#   the ticket; lineage are the runs it continues; writable marks a conversation turn,
#   which may change its conversation and attachments.
# Returns: The Scope. runs is run_id then lineage; log is <runs_root>/<run_id>/
#   record_refusals.jsonl when run_id is given. Tickets: the given one, the conversation's
#   ticket, and its earlier versions except those in another installation's data
#   (harness.runtime.own_data.refusal). Attachments: owned_attachments().
# Errors: SessionError through session_for_ticket when the conversation behind the ticket
#   cannot be established. A conversation that fails to load adds no ticket or
#   attachments.
def build(command: str, *, tickets_root: Path, runs_root: Path, run_id: str = "",
          ticket: str | Path | None = None, session_id: str = "",
          lineage: list[str] | tuple[str, ...] = (), writable: bool = False) -> Scope:
    from harness.decide import spec_session

    root = Path(tickets_root)
    scope = Scope(tickets_root=str(root), command=command,
                  runs=[r for r in dict.fromkeys([run_id, *lineage]) if r],
                  log=str(Path(runs_root) / run_id / REFUSALS) if run_id else "",
                  runs_root=str(runs_root))
    sid = session_id or (session_for_ticket(root, ticket) if ticket else "")
    if ticket:
        scope.tickets.append(_resolved(ticket))
    if sid:
        scope.sessions.append(sid)
        if writable:
            scope.writable_sessions.append(sid)
        try:
            session = spec_session.load(root, sid)
        except spec_session.SessionError:
            session = None
        if session is not None:
            if session.ticket_path and _resolved(session.ticket_path) not in scope.tickets:
                scope.tickets.append(_resolved(session.ticket_path))
            # Its earlier versions, replaced after a change ("Change task").
            # One in another installation's data is not shown (a session
            # copied from elsewhere: harness.runtime.own_data).
            from harness.runtime.own_data import refusal

            for v in session.ticket_versions:
                if not refusal(v["path"]) and _resolved(v["path"]) not in scope.tickets:
                    scope.tickets.append(_resolved(v["path"]))
            scope.attachments = owned_attachments(root, session)
            if writable:
                scope.writable_attachments = list(scope.attachments)
    return scope


# --------------------------------------------------------------------------
# Outside: the view the sandbox shows in place of the tickets folder
# --------------------------------------------------------------------------

# Returns a file's (inode, size, mtime) to tell whether it changed, or None when absent.
def _sig(p: Path) -> tuple | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


# The tickets folder as one sandboxed command sees it, made by the supervisor on the host.
# State: stage is a private (mkdtemp, 0700) directory mounted writable in place of the
# tickets folder; _sigs holds each writable transcript's signature at the last promotion;
# placed lists tickets created through place_ticket; claims holds the ticket claims taken
# for the command. promote(), place_ticket() and claim() run on the supervisor's side,
# under _lock. Lifecycle: mount() before the sandbox starts, close() after it ends.
class View:
    # Creates the view and its empty staging directory for scope.
    # Side effects: Creates a temporary directory (haskap-records-*) in the host's temp dir.
    def __init__(self, scope: Scope):
        self.scope = scope
        self.root = Path(scope.tickets_root)
        self.stage = Path(tempfile.mkdtemp(prefix="haskap-records-")).resolve()
        # Seatbelt cannot mount a staging directory over the real tickets root.
        # Native commands use this private root explicitly instead; the supervisor
        # continues to validate/promote into the canonical root.
        self.native = sys.platform == "darwin"
        self._sigs: dict[str, tuple | None] = {}
        self._lock = threading.Lock()
        self.placed: list[str] = []
        self.claims: dict[tuple[str, str], object] = {}
        # Run folders [(label, path)] project context reads (with_service), the project
        # context tool calls and packs answered, and the references they gave {ref: key}.
        self.roots: list[tuple[str, Path]] = []
        self.context_calls = 0
        self.context_packs = 0
        self.context_refs: dict[str, str] = {}

    # The mounts --------------------------------------------------------

    # Adds the view's bind mounts to binds.views (and binds.read_only for an outside ticket).
    # Errors: SessionError through spec_session.path_for for an invalid session id; OSError
    #   through mkdir, copy or touch.
    # Side effects: Creates the tickets folder if missing; creates mount points in the stage;
    #   copies each writable transcript into the stage; for a writable conversation creates
    #   its real streams and request ledger folders.
    # Mounts: the stage writable over the tickets folder; a writable transcript as the staged
    # copy only; a read-only transcript bound read-only; a writable conversation's streams
    # folder and request ledger bound writable (the real folders); a read-only conversation's
    # ledger bound read-only when it exists; each allowed attachment folder, writable only
    # for a writable conversation; each allowed ticket inside the folder read-only at its place.
    # A ticket outside the tickets folder is bound read-only where it is.
    def mount(self, binds) -> None:
        if self.native:
            self._native_mount(binds)
            return
        from harness.decide import spec_session
        from harness.documents import attachments

        scope, root, stage = self.scope, self.root, self.stage
        # A bind needs its mount point: the folder, as a writable bind of it
        # always made it, so bubblewrap never has to create it in a parent
        # that is read-only inside.
        root.mkdir(parents=True, exist_ok=True)
        sessions = spec_session.sessions_root(root)
        (stage / "sessions").mkdir(parents=True, exist_ok=True)
        (stage / "attachments").mkdir(parents=True, exist_ok=True)
        binds.views.append((stage, root, True))
        for sid in scope.sessions:
            real = spec_session.path_for(root, sid)
            staged = stage / "sessions" / real.name
            if sid in scope.writable_sessions:
                # A copy the command rewrites (atomically, in the stage);
                # promoted by the supervisor.
                if real.is_file():
                    shutil.copy2(real, staged)
                self._sigs[sid] = _sig(staged)
                streams = sessions / "streams" / sid
                streams.mkdir(parents=True, exist_ok=True)
                (stage / "sessions" / "streams" / sid).mkdir(parents=True, exist_ok=True)
                binds.views.append((streams, root / "sessions" / "streams" / sid, True))
            elif real.is_file():
                staged.touch()
                binds.views.append((real, root / "sessions" / real.name, False))
            # The conversation's own request ledger
            # (harness.subscription.planning_requests): its turn counts there
            # (writable); a run started from it reads what planning used.
            from harness.subscription import planning_requests

            ledger = sessions / planning_requests.DIR / sid
            if sid in scope.writable_sessions:
                ledger.mkdir(parents=True, exist_ok=True)
            if ledger.is_dir():
                (stage / "sessions" / planning_requests.DIR / sid).mkdir(parents=True, exist_ok=True)
                binds.views.append((ledger, root / "sessions" / planning_requests.DIR / sid,
                                    sid in scope.writable_sessions))
        for att in scope.attachments:
            real = attachments.root_of(root) / att
            if real.is_dir():
                (stage / "attachments" / att).mkdir(exist_ok=True)
                binds.views.append((real, root / "attachments" / att,
                                    att in scope.writable_attachments))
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
        """Stage only this scope's records; filesystem grants follow real targets.

        Links provide stable names for streams/ledgers/attachments while the
        native policy grants their resolved destinations, never the shared root.
        A replaced link cannot grant access to a foreign destination.
        """
        from harness.decide import spec_session
        from harness.documents import attachments
        from harness.subscription import planning_requests

        root, stage, scope = self.root, self.stage, self.scope
        root.mkdir(parents=True, exist_ok=True)
        (stage / "sessions").mkdir()
        (stage / "attachments").mkdir()
        binds.add_rw(stage)

        def link(real, dest, writable=False):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(real.resolve(), target_is_directory=real.is_dir())
            (binds.add_rw if writable else binds.add_ro)(real)

        for sid in scope.sessions:
            real = spec_session.path_for(root, sid)
            staged = stage / "sessions" / real.name
            if sid in scope.writable_sessions:
                if real.is_file():
                    staged.write_text(self._rewrite_record(real.read_text(), root, stage))
                self._sigs[sid] = _sig(staged)
                streams = spec_session.sessions_root(root) / "streams" / sid
                streams.mkdir(parents=True, exist_ok=True)
                link(streams, stage / "sessions" / "streams" / sid, True)
            elif real.is_file():
                link(real, staged)
            ledger = spec_session.sessions_root(root) / planning_requests.DIR / sid
            if sid in scope.writable_sessions:
                ledger.mkdir(parents=True, exist_ok=True)
            if ledger.is_dir():
                link(ledger, stage / "sessions" / planning_requests.DIR / sid,
                     sid in scope.writable_sessions)
        for att in scope.attachments:
            real = attachments.root_of(root) / att
            if real.is_dir():
                link(real, stage / "attachments" / att, att in scope.writable_attachments)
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

    @staticmethod
    def _rewrite_record(text: str, source: Path, destination: Path) -> str:
        """Translate JSON path strings, never unrestricted textual substrings."""
        prefix = str(source.resolve())
        def move(value):
            if isinstance(value, str) and (value == prefix or value.startswith(prefix + "/")):
                return str(destination.resolve()) + value[len(prefix):]
            if isinstance(value, list):
                return [move(v) for v in value]
            if isinstance(value, dict):
                return {k: move(v) for k, v in value.items()}
            return value
        return "".join(json.dumps(move(json.loads(line))) + "\n" for line in text.splitlines()
                       if line.strip())

    def child_scope(self) -> Scope:
        if not self.native:
            return self.scope
        raw = asdict(self.scope)
        raw["tickets_root"] = str(self.stage.resolve())
        # Read-only transcripts can still name canonical ticket paths. Both
        # names represent the same pre-authorized ticket, never another one.
        raw["tickets"] = list(self.scope.tickets)
        for ticket in self.scope.tickets:
            try:
                rel = Path(ticket).resolve().relative_to(self.root.resolve())
            except ValueError:
                continue
            raw["tickets"].append(str(self.stage.resolve() / rel))
        return Scope(**raw)

    # Carrying changes back ---------------------------------------------

    # Tells whether path resolves to one of the scope's tickets or one placed by this view.
    def _allowed_ticket(self, path: str) -> bool:
        want = _resolved(path)
        return any(_resolved(t) == want for t in (*self.scope.tickets, *self.placed))

    # Writes each changed writable transcript from the stage over the real one.
    # Returns: The session ids promoted.
    # Errors: OSError through mkdir, write_text or replace of the real file.
    # Side effects: Under the view's lock; for each transcript whose staged signature changed,
    #   records a refusal and skips it when it cannot be read or parsed, names another session
    #   id, names a ticket that is not the scope's or placed here, names an earlier ticket
    #   version that is not, or belongs to a turn the conversation no longer runs (the real
    #   transcript's operation is another one: the person edited their message or a later
    #   turn began, so this late answer never lands). Otherwise writes <real>.promote and
    #   renames it over the real transcript (atomic replace, no fsync, default file mode).
    # A transcript that failed is not retried until it changes again.
    def promote(self) -> list[str]:
        from harness.decide import spec_session

        done = []
        with self._lock:
            for sid in self.scope.writable_sessions:
                staged = self.stage / "sessions" / f"{sid}.jsonl"
                sig = _sig(staged)
                if sig is None or sig == self._sigs.get(sid):
                    continue
                self._sigs[sid] = sig
                try:
                    text = staged.read_text(encoding="utf-8")
                    if self.native:
                        text = self._rewrite_record(text, self.stage, self.root)
                    s = spec_session.parse(text, session_id=sid)
                except (OSError, ValueError, spec_session.SessionError) as exc:
                    record_refusal(self.scope, "session", sid, f"not promoted: {exc}",
                                   by="the supervisor")
                    continue
                if s.session_id != sid:
                    record_refusal(self.scope, "session", s.session_id,
                                   f"not promoted: the staged conversation {sid} names another",
                                   by="the supervisor")
                    continue
                if s.ticket_path and not self._allowed_ticket(s.ticket_path):
                    record_refusal(self.scope, "ticket", s.ticket_path,
                                   f"not promoted: conversation {sid} names a ticket that is "
                                   "not its own", by="the supervisor")
                    continue
                foreign = [v["path"] for v in s.ticket_versions
                           if not self._allowed_ticket(v["path"])]
                if foreign:
                    # An earlier version is the supervisor's record, never one the
                    # command may name: it would link another task to this one.
                    record_refusal(self.scope, "ticket", foreign[0],
                                   f"not promoted: conversation {sid} names an earlier task "
                                   "version that is not its own", by="the supervisor")
                    continue
                real = spec_session.path_for(self.root, sid)
                try:
                    now_op = (spec_session.header(self.root, sid).get("operation") or {}).get("id")
                except spec_session.SessionError:
                    now_op = None
                mine = (s.operation or {}).get("id")
                if now_op and mine and now_op != mine:
                    record_refusal(self.scope, "session", sid,
                                   f"not promoted: turn {mine} of conversation {sid} was "
                                   f"superseded by turn {now_op}", by="the supervisor")
                    continue
                real.parent.mkdir(parents=True, exist_ok=True)
                tmp = real.with_name(real.name + ".promote")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(real)
                done.append(sid)
        return done

    # Creates a ticket the command wrote in the real tickets folder, with the next serial for
    # its id, and puts a copy into the stage under the same name.
    # Returns: The new ticket's path.
    # Errors: ScopeError when the command has no writable conversation or the text names
    #   another ticket id; through ticket_doc.parse; OSError through the writes.
    # Side effects: Creates the file without replacing an existing one
    #   (ticket_doc.create_file); records it as placed, so promote accepts it.
    def place_ticket(self, text: str, ticket_id: str) -> Path:
        from harness.decide import ticket_doc

        if not self.scope.writable_sessions:
            raise ScopeError("this command writes no tickets")
        ticket, _ = ticket_doc.parse(text)
        if ticket.id != ticket_id:
            raise ScopeError("the ticket's text names another ticket id")
        with self._lock:
            path = ticket_doc.create_file(text, self.root, ticket.id)
            copy = self.stage / path.name
            copy.write_text(text, encoding="utf-8")
            self.placed.append(_resolved(path))
        return copy if self.native else path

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

    # Ends the view: promotes what is left, releases every claim held for the command and
    # removes the staging directory.
    # Errors: through promote; a failure there leaves the claims held and the stage in place.
    def close(self) -> None:
        self.promote()
        for ticket_id, identity in list(self.claims):
            self.release(ticket_id, identity)
        shutil.rmtree(self.stage, ignore_errors=True)

    # Answers a project_context request (harness.context.project_context) for the command's
    #   own conversation: scope.sessions[0], never a conversation the request names.
    # Returns: The pack, search or read answer ("calls_left" added to search and read);
    #   {"error"} for a command that is not a conversation turn or whose conversation is not
    #   writable here (recorded as a refusal), over the call limits ("limit"), an unknown
    #   mode, or a failure (the turn goes on without project context).
    def project_context(self, msg: dict) -> dict:
        scope = self.scope
        sid = scope.sessions[0] if scope.sessions else ""
        if scope.command not in CONTEXT_COMMANDS or not sid or sid not in scope.writable_sessions:
            record_refusal(scope, "service", "project_context",
                           "refused: project context is only for a conversation turn",
                           by="the supervisor")
            return {"error": "refused: project context is only for a conversation turn"}
        mode = msg.get("mode")
        if mode not in ("pack", "search", "read"):
            return {"error": "unknown project context request"}
        with self._lock:
            if mode == "pack":
                if self.context_packs >= MAX_PACKS_PER_COMMAND:
                    return {"error": "limit"}
                self.context_packs += 1
            else:
                if self.context_calls >= MAX_TOOL_CALLS_PER_COMMAND:
                    return {"error": "limit", "calls_left": 0}
                self.context_calls += 1
            left = MAX_TOOL_CALLS_PER_COMMAND - self.context_calls
            known = dict(self.context_refs)
        try:
            from harness.context import project_context as pc

            if mode == "pack":
                from harness.decide import spec_session

                session = spec_session.load(self.root, sid)
                chain = [{"route": str(e.get("route") or "")[:100],
                          "model": str(e.get("model") or "")[:200]}
                         for e in (msg.get("chain") or [])[:8] if isinstance(e, dict)]
                try:
                    chars = max(0, int(msg.get("transcript_chars") or 0))
                except (TypeError, ValueError):
                    chars = 0
                runs = [str(r)[:100] for r in (msg.get("exclude_runs") or [])[:50]
                        if isinstance(r, str)]
                out = pc.pack(self.root, self.roots, session, chain=chain,
                              transcript_chars=chars, exclude_runs=runs,
                              repo=str(msg.get("repo") or "")[:300],
                              query=str(msg.get("query") or "")[:4000])
                found = out.get("items") or []
            elif mode == "search":
                out = pc.search(self.root, self.roots, sid, str(msg.get("query") or "")[:2000])
                found = out.get("items") or []
                out = {**out, "calls_left": left}
            else:
                out = pc.detail(self.root, self.roots, sid, str(msg.get("ref") or "")[:70],
                                keys=known)
                found = [out["item"], *(out.get("related") or [])] if out.get("item") else []
                out = {**out, "calls_left": left}
        except Exception as exc:  # noqa: BLE001 - the turn goes on without project context
            return {"error": f"project context is not available: {type(exc).__name__}"}
        with self._lock:
            for p in found:
                if isinstance(p, dict) and p.get("ref") and p.get("key"):
                    self.context_refs[p["ref"]] = p["key"]
        return out

    # Returns the host paths the command may hand to a host service (a picture for a plan
    # runtime): its allowed attachment folders.
    def readable_roots(self) -> list[Path]:
        from harness.documents import attachments

        return [attachments.root_of(self.root) / a for a in self.scope.attachments]


# The record service's answer to a request that is JSON but not an object.
NOT_AN_OBJECT = {"error": "refused: the request is not a JSON object"}


# The supervisor's side of a view: a Unix socket server that answers promote, ticket,
# claim, release and project_context requests from the sandboxed command holding the key. The socket lives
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
            if op == "promote":
                return {"promoted": self.view.promote()}
            if op == "claim":
                return self.view.claim(str(msg.get("ticket_id") or ""), str(msg.get("run_id") or ""),
                                       str(msg.get("identity") or ""))
            if op == "release":
                self.view.release(str(msg.get("ticket_id") or ""), str(msg.get("identity") or ""))
                return {"released": True}
            if op == "ticket":
                path = self.view.place_ticket(str(msg.get("text") or ""),
                                              str(msg.get("ticket_id") or ""))
                return {"path": str(path)}
            if op == "project_context":
                return self.view.project_context(msg)
        except Exception as exc:  # noqa: BLE001 - said to the command, which raises it
            record_refusal(self.view.scope, "ticket" if op == "ticket" else "service",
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
# Inputs: roots, the run folders [(label, path)] project context reads ("live", "archive").
def with_service(view: View, inner=None, *, roots=()):
    import secrets

    view.roots = [(str(label), Path(p)) for label, p in roots or () if p]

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
# Returns: One line per conversation transcript, non-empty request ledger, non-empty
#   attachment folder or non-empty top-level ticket not on the allow-list; [] when the
#   view holds only its own, or when the scope names no existing folder.
# Streams folders and tickets below the top level are not checked; listing errors are
# ignored.
def visible_problems(scope: Scope) -> list[str]:
    from harness.decide import spec_session
    from harness.documents import attachments

    root = Path(scope.tickets_root)
    if not scope.tickets_root or not root.is_dir():
        return []
    out: list[str] = []
    with contextlib.suppress(OSError):
        for p in spec_session.sessions_root(root).glob("*.jsonl"):
            if p.stem not in scope.sessions:
                out.append(f"conversation {p.stem} is visible but not this command's")
    with contextlib.suppress(OSError):
        for p in (spec_session.sessions_root(root) / "requests").iterdir():
            if p.name not in scope.sessions and any(p.iterdir()):
                out.append(f"conversation {p.name}'s request ledger is visible but not "
                           "this command's")
    with contextlib.suppress(OSError):
        for p in attachments.root_of(root).iterdir():
            if p.name not in scope.attachments and any(p.iterdir()):
                out.append(f"attachment {p.name} is visible but not this command's")
    with contextlib.suppress(OSError):
        for p in root.glob("*.md"):
            if p.stat().st_size and not scope.allows("ticket", str(p)):
                out.append(f"ticket {p.name} is visible but not this command's")
    return out
