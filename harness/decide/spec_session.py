# harness/decide/spec_session.py
# Purpose: Stores a Task Planner (spec) conversation on disk and tracks its state, turns and ticket versions.
# Used by: harness.agents.spec, harness.cli, harness.decide.{attachments,image_inspection,turn_stream},
#   harness.runtime.record_scope, harness.subscription.planning_requests,
#   harness.ui.{reader,server,troubleshooting}, harness.workflow.v4, scripts.demo_walkthrough.
# A spec session is as durable as its file, not as the terminal or page it runs in: one JSON
# Lines file per session under <tickets>/sessions/, rewritten in full after every turn by
# write-then-replace, so a kill mid-write cannot truncate the work already recorded. States:
# awaiting_human (open; normally the agent asked and a person answers next; after the
# harness's feedback on a rejected ticket the next move is the agent's, needs_agent);
# ready (a ticket was written; the session is over unless the person asks to change the
# task, reopen_for_change); refused; exhausted (the turn cap was reached without a ticket).
# Loading or resuming never advances a session, so a reconnecting UI cannot re-run and pay
# for the last turn twice. The session also records the agent turn in progress or last taken
# (`operation`: running, completed, failed or interrupted), the mode, and the request id of
# each message a person sent, so a resent request finds its message and turn instead of
# saving or paying twice. This module decides what is on disk; it never decides what a model
# is asked. No SDK, litellm or HTTP imports.

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from harness import paths as _paths
from harness.runtime import own_data as _own_data

# The session file format. A file of another version was made by an unsupported
# development version: it is not read or converted (UnsupportedSession), it is left
# on disk, and the conversation list does not show it.
FORMAT_VERSION = 4

# States a session can be resumed *into*. Only `awaiting_human` accepts a new
# answer; the rest are terminal and a resume is purely a read.
OPEN = "awaiting_human"
TERMINAL = ("ready", "refused", "exhausted")

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# The session id or file is not one this version can use, or (from reopen_for_change) the
# session is not in a state that allows it.
class SessionError(ValueError):
    pass


# The session file is of another format version than FORMAT_VERSION: an unsupported
# development version made it.
class UnsupportedSession(SessionError):
    pass


# The feedback the harness gives the agent on a ticket that failed
# validation. Sessions before format 3 recorded it as a human turn.
VALIDATION_FEEDBACK = "That ticket did not pass validation:"


# One message of the conversation (who: human, spec or system), one line of the session file;
# `id` is the request that sent a human turn, `attachments` its attachment ids; `mid` and
# `rev` name an edited human message (record_edit) and which revision of it this is.
@dataclass
class Turn:
    who: str          # "human" | "spec" | "system"
    text: str
    ts: str = ""
    # The request that sent it, for a human turn: how a resent request is
    # recognised as already saved. Empty for the agent's and the harness's.
    id: str = ""
    # Files sent with a human turn (harness.decide.attachments ids). Absent
    # from turns without any, so older files read the same.
    attachments: tuple[str, ...] = ()
    # An edited human message: the message id it had before its first edit (message_id),
    # kept by every revision, and this revision's number (1 for a message never edited).
    # Absent from turns never edited, so older files read the same.
    mid: str = ""
    rev: int = 1
    # The project context a Task Planner answer was given (harness.context.planner_context):
    # what was supplied in the request the model answered (in the message or through the
    # project_context tool), what it cited, and the tool calls. Set only on the turn appended
    # after a model answered, and only when something was supplied. Absent otherwise.
    context: dict | None = None

    # Returns: The turn as a dict (attachments, mid and rev, and context only when there are any).
    def to_json(self) -> dict:
        return {"who": self.who, "text": self.text, "ts": self.ts, "id": self.id,
                **({"attachments": list(self.attachments)} if self.attachments else {}),
                **({"mid": self.mid, "rev": self.rev} if self.mid else {}),
                **({"context": self.context} if self.context else {})}


# One spec conversation as it exists on disk: objective, turns, status, the ticket and
# repository it is about, spend, the runs that were its turns, mode, opening request id,
# test command, the latest agent turn (`operation`), excluded page references, the Task
# Planner's model and route fixed when it opened (`planner`; a later recommendation never
# authorizes the conversation's own spending), the proposed setup, earlier task versions and
# the web sources its answers relied on.
@dataclass
class Session:
    session_id: str
    objective: str = ""
    turns: list[Turn] = field(default_factory=list)
    status: str = OPEN
    ticket_path: str = ""
    # The repository this conversation was about. Recorded so a
    # later `run --ticket` with no --repo lands on the same project
    # rather than starting a second one.
    repo_path: str = ""
    refusals: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    spend_usd: float = 0.0
    # The part of spend_usd counted at its worst case because a request's usage was not
    # reported (harness.record.budget.Ledger.unreported_usd): held, not confirmed spending.
    # Optional in the file.
    spend_unreported_usd: float = 0.0
    # Every `harness spec` run that was a turn of this session, in order. The
    # run's own audit log records the session id, so the two join both ways.
    run_ids: list[str] = field(default_factory=list)
    created: str = ""
    updated: str = ""
    # The mode the conversation was opened in, and so the mode every turn of
    # it runs in and the default for the run it leads to. Empty on a session
    # from before modes were recorded; the UI records its own on the next turn.
    mode: str = ""
    # The request that opened it: resending that request finds this session.
    request_id: str = ""
    # How the repository's tests run, when the UI was given a command for it
    # (empty: the config's). Recorded with `repo_path` so the run this
    # conversation leads to works where the conversation was, however the
    # UI's target has changed since.
    test_command: str = ""
    # The latest agent turn: {id, request_id, kind, state, started, ended,
    # run_index, error, recovery}. None before the first.
    operation: dict | None = None
    # Attachment pages the person referred to and then chose, themselves, to
    # leave out of the task: [{"file", "page", "ts"}].
    excluded_references: list = field(default_factory=list)
    # The Task Planner's model and billing route, fixed when the conversation
    # opened: {model, name, route, route_name, route_kind, allowance_usd,
    # authorized_at}. Every turn runs on it; a recommendation made later
    # never authorises the conversation's own spending.
    planner: dict = field(default_factory=dict)
    # The setup proposed with the accepted task (harness.agents.spec), which
    # the setup page starts from and a person edits.
    recommendation: dict = field(default_factory=dict)
    # Earlier versions of the task, oldest first, each replaced after the
    # person asked for a change ("Change task", ``reopen_for_change``):
    # [{"path", "sha256", "version", "replaced", "request_id",
    # "recommendation"}]. The
    # current one is ``ticket_path``; each revision names the one it replaces
    # (ticket_doc ``revises``). Optional in the file: absent reads as none.
    ticket_versions: list = field(default_factory=list)
    # The web pages the Task Planner's answers relied on: search results they
    # cited and pages read that they name (harness.research.planner_search),
    # each {url, title, query, via: searched|fetched, read}: the task's notes
    # name them for the run. Optional in the file.
    web_sources: list = field(default_factory=list)
    # A revision the person asked for with Request changes on a run of this task
    # (harness.record.revision), while the Task Planner plans it and after:
    # {"run_id", "request_id", "revision", "state" (planning, planned, refused),
    # "facts", "plan", "plan_sha256", "ticket_path", "ticket_sha256", "error"}.
    # Optional in the file: absent reads as none.
    revision: dict = field(default_factory=dict)
    # A clarification conversation Haskap opened after Request changes whose feedback did
    # not say what to change (harness.ui.server): {"run_id", "request_id", "revision",
    # "conversation_id", "candidate", "feedback", "asked", "state" (open, answered, closed),
    # "closed_why", "exchanges"}. Its answers go to the run's own revision turn; no model
    # turn runs in it. Optional in the file: absent reads as none.
    clarification: dict = field(default_factory=dict)
    # The person's edits of their latest message, oldest first (record_edit): each
    # {"message_id", "revision" (the new one), "request_id", "at", "previous" (the
    # replaced version), "superseded" (the turns after it, out of the transcript),
    # "operation" (the turn it ended or settled), "withdrawn_task", "objective"}. Kept for
    # the record; the Task Planner reads only `turns`. Optional in the file.
    edits: list = field(default_factory=list)
    # The plan as the person had it when they last asked to adjust it (Adjust plan,
    # reopen_for_change; harness.ui.plan_view.clean_plan): {"stack", "builders",
    # "search_mode", "request_limit", "request_limit_approved", "run_usd",
    # "allowance_approved", "paid_routes", "edited_agents", "asked_spending"}. Also kept in
    # that change's ticket_versions record. Never models, keys or credentials. Optional in
    # the file.
    plan_state: dict = field(default_factory=dict)
    # A spending approval Start carried over from the version before the latest change
    # (harness.ui.plan_view.carry_over): {"from_sha256", "to_sha256", "run_usd",
    # "request_limit", "at"}. Optional in the file.
    approval_carried: dict = field(default_factory=dict)
    # The person's own workflow chosen for this task before it was planned ("Use in a new
    # task"; choose_workflow): its id ("cw-..."). The Task Planner plans with it and the
    # recommendation keeps it unless the person asks for another (harness.agents.spec
    # preferred_of). Optional in the file.
    preferred_workflow: str = ""
    # The person's enabled workflows as the host read them when it started the latest turn
    # (harness.agents.spec.custom_set: {"lines", "workflows": {id: {"id", "version", "name",
    # "stages"}}}): the turn runs in a sandbox that cannot read the saved workflows. The setup
    # and Start read the saved ones again. Optional in the file.
    custom_workflows: dict = field(default_factory=dict)
    # The plans started from this conversation, oldest first (harness.ui.plan_view
    # started_record, written by Start): each {"run_id", "at", "workflow", "steps",
    # "requests", "billing", "run_usd", "search"}, what the Proposed plan said when it was
    # started. Optional in the file.
    started_plans: list = field(default_factory=list)
    # A conversation with Designer instead of the Task Planner (harness.workflow.designer):
    # {"started", "base" (the saved workflow it changes: {id, name, version, record}),
    # "catalogue", "pending" (a proposal waiting for Haskap's check, never shown),
    # "proposals" (each one that passed: {n, ts, record, sha256, state, notes, before_run,
    # route, model, workflow_id}), "workflow_id", "returned", "last_problems"}. Empty for a
    # Task Planner conversation. Optional in the file.
    designer: dict = field(default_factory=dict)

    # Adds what ledger counted since mark (ledger_mark) to spend_usd, and the part of it held
    # for requests whose usage was not reported to spend_unreported_usd.
    def add_spend(self, ledger, mark: tuple[float, float]) -> None:
        if ledger is None:
            return
        usd, held = ledger_mark(ledger)
        self.spend_usd = round(self.spend_usd + (usd - mark[0]), 6)
        self.spend_unreported_usd = round(self.spend_unreported_usd + max(held - mark[1], 0.0), 6)

    # Keeps what ledger counted in a turn that ended early (its calls ended: Ledger.abandon):
    #   spend_usd and spend_unreported_usd become at least start (their values before the
    #   turn) plus ledger_mark(ledger); what the turn already added is not added twice.
    # Returns: Whether either figure changed.
    def keep_spend(self, ledger, start: tuple[float, float]) -> bool:
        usd, held = ledger_mark(ledger)
        spend = round(max(self.spend_usd, start[0] + usd), 6)
        unreported = round(max(self.spend_unreported_usd, start[1] + held), 6)
        changed = (spend, unreported) != (self.spend_usd, self.spend_unreported_usd)
        self.spend_usd, self.spend_unreported_usd = spend, unreported
        return changed

    # True when the status is not terminal.
    @property
    def open(self) -> bool:
        return self.status not in TERMINAL

    # True when the session is open and its last turn is the agent's: a person types next.
    @property
    def awaiting_human(self) -> bool:
        return self.status == OPEN and bool(self.turns) and self.turns[-1].who == "spec"

    # True when the session is open and the next move is the agent's (no turns, or the last turn
    # is a person's or the harness's feedback on a rejected ticket), so a half-finished session
    # is visible as such.
    @property
    def needs_agent(self) -> bool:
        return self.open and not self.awaiting_human

    # Returns: The session as a dict, with the awaiting_human and needs_agent flags.
    def to_json(self) -> dict:
        return {
            "session_id": self.session_id,
            "objective": self.objective,
            "turns": [t.to_json() for t in self.turns],
            "status": self.status,
            "ticket_path": self.ticket_path,
            "repo_path": self.repo_path,
            "refusals": self.refusals,
            "problems": self.problems,
            "spend_usd": self.spend_usd,
            "spend_unreported_usd": self.spend_unreported_usd,
            "run_ids": self.run_ids,
            "created": self.created,
            "updated": self.updated,
            "mode": self.mode,
            "request_id": self.request_id,
            "test_command": self.test_command,
            "excluded_references": self.excluded_references,
            "planner": self.planner,
            "recommendation": self.recommendation,
            "ticket_versions": self.ticket_versions,
            **({"web_sources": self.web_sources} if self.web_sources else {}),
            **({"revision": self.revision} if self.revision else {}),
            **({"clarification": self.clarification} if self.clarification else {}),
            **({"edits": self.edits} if self.edits else {}),
            **({"plan_state": self.plan_state} if self.plan_state else {}),
            **({"approval_carried": self.approval_carried} if self.approval_carried else {}),
            **({"preferred_workflow": self.preferred_workflow} if self.preferred_workflow else {}),
            **({"custom_workflows": self.custom_workflows} if self.custom_workflows else {}),
            **({"started_plans": self.started_plans} if self.started_plans else {}),
            **({"designer": self.designer} if self.designer else {}),
            "operation": self.operation,
            "awaiting_human": self.awaiting_human,
            "needs_agent": self.needs_agent,
        }


# Returns: The current UTC time in ISO 8601.
def _now() -> str:
    return datetime.now(UTC).isoformat()


# Returns: A new id "spec-<12 hex>".
def new_session_id() -> str:
    return f"spec-{uuid.uuid4().hex[:12]}"


# Returns: The sessions folder beside the tickets they produce (kept, not scratch: the
#   conversation is what justifies a ticket).
def sessions_root(tickets_root: Path) -> Path:
    return Path(tickets_root) / "sessions"


# Returns: The session file path.
# Errors: SessionError for an id that is not 1 to 64 letters, digits, "_" or "-".
def path_for(tickets_root: Path, session_id: str) -> Path:
    if not _ID.match(session_id):
        raise SessionError(f"not a usable session id: {session_id!r}")
    return sessions_root(tickets_root) / f"{session_id}.jsonl"


# Returns: (what ledger counts as spent, the part of it held for requests whose usage was
#   not reported), as a run's figures count them (harness.record.budget.Ledger.counted: a
#   call on a model with no known price is held in full), the mark Session.add_spend counts
#   from; (0.0, 0.0) without a ledger.
def ledger_mark(ledger) -> tuple[float, float]:
    if ledger is None:
        return 0.0, 0.0
    counted = getattr(ledger, "counted", None)
    if counted is not None:
        usd, held = counted()
        return float(usd), float(held)
    return float(ledger.usd), float(getattr(ledger, "unreported_usd", 0.0) or 0.0)


# Writes the whole session atomically (a .tmp file, then replace), setting created and updated:
#   a header record (format version and mutable state) followed by one line per turn,
#   rewritten in full so "is this session over?" is readable from one line.
# Returns: The session file's path.
# Side effects: Tells harness.runtime.record_scope the session was saved (inside a sandbox the
#   supervisor checks the staged copy and puts it in place).
def save(session: Session, tickets_root: Path) -> Path:
    path = path_for(tickets_root, session.session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    session.created = session.created or _now()
    session.updated = _now()

    lines = [json.dumps({"v": FORMAT_VERSION, **{
        k: v for k, v in session.to_json().items() if k != "turns"}})]
    lines += [json.dumps(t.to_json()) for t in session.turns]

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    # Inside a sandbox this is the staged copy (harness.runtime.record_scope):
    # the supervisor checks it and puts it in place now.
    from harness.runtime import record_scope

    record_scope.saved(tickets_root, session.session_id)
    return path


# Reads a session back; never advances it.
# Returns: The Session.
# Errors: SessionError for a missing or unreadable file, for a session that is not the
#   command's own inside a sandbox (refused and recorded by record_scope), and through parse.
def load(tickets_root: Path, session_id: str) -> Session:
    path = path_for(tickets_root, session_id)
    # Inside a sandbox, only the command's own conversation (and context the
    # owner chose for it): another id, known or guessed, is refused and
    # recorded (harness.runtime.record_scope).
    from harness.runtime import record_scope

    if not record_scope.check("session", session_id, tickets_root=tickets_root):
        raise SessionError(f"no such session: {session_id} (not this command's conversation)")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SessionError(f"no such session: {session_id}") from exc
    return parse(text, session_id=session_id)


# Returns: A session's header line alone (status and operation, without turns), for a reader
#   polling a turn in progress; never advances it.
# Errors: SessionError as load does, and for a header that is not JSON or has no readable version.
def header(tickets_root: Path, session_id: str) -> dict:
    path = path_for(tickets_root, session_id)
    from harness.runtime import record_scope

    if not record_scope.check("session", session_id, tickets_root=tickets_root):
        raise SessionError(f"no such session: {session_id} (not this command's conversation)")
    try:
        with open(path, encoding="utf-8") as fh:
            line = fh.readline()
    except OSError as exc:
        raise SessionError(f"no such session: {session_id}") from exc
    try:
        head = json.loads(line)
    except ValueError as exc:
        raise SessionError("session header is not JSON") from exc
    if not isinstance(head, dict) or "v" not in head:
        raise SessionError("session file has no readable version header")
    if head["v"] != FORMAT_VERSION:
        raise UnsupportedSession(_unsupported_words(head["v"]))
    return head


# Returns: Why a session of format version v is not read (no record content).
def _unsupported_words(v) -> str:
    return (f"session format v{v!r} was made by an unsupported development version of Haskap; "
            f"this version reads v{FORMAT_VERSION}")


# Parses a session file of FORMAT_VERSION, with every field it writes; a torn last line is
#   dropped.
#   Recorded paths are mapped to where they are now (harness.paths.recorded_file), and a
#   repository in another installation's data is not followed (harness.runtime.own_data).
# Returns: The Session.
# Errors: UnsupportedSession for another format version; SessionError for an empty file, a
#   header without a version, a line that is not JSON or not a turn, or a missing header field.
def parse(text: str, *, session_id: str = "") -> Session:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise SessionError("empty session file")
    try:
        head = json.loads(lines[0])
    except ValueError as exc:
        raise SessionError("session header is not JSON") from exc
    if not isinstance(head, dict) or "v" not in head:
        raise SessionError("session file has no version header")
    if head["v"] != FORMAT_VERSION:
        raise UnsupportedSession(_unsupported_words(head["v"]))
    turns: list[Turn] = []
    for i, ln in enumerate(lines[1:], start=1):
        try:
            t = json.loads(ln)
        except ValueError:
            if i == len(lines) - 1:
                continue  # a torn tail is not a reason to lose the session
            raise SessionError(f"session line {i + 1} is not JSON") from None
        try:
            turns.append(Turn(who=str(t["who"]), text=str(t["text"]), ts=str(t["ts"]),
                              id=str(t["id"]),
                              attachments=tuple(str(a) for a in t.get("attachments") or ()),
                              mid=str(t.get("mid") or ""), rev=int(t.get("rev") or 1),
                              context=(t["context"] if isinstance(t.get("context"), dict)
                                       and t["context"] else None)))
        except (KeyError, TypeError, ValueError) as exc:
            raise SessionError(f"session line {i + 1} is not a turn: {exc}") from exc
    try:
        return Session(
            session_id=str(head["session_id"]),
            objective=str(head["objective"]),
            turns=turns,
            status=str(head["status"]),
            # Where they are now: a session names them where they were when
            # it was written (harness.paths: moved under the data root since).
            ticket_path=_paths.recorded_file(head["ticket_path"]),
            # A repository in another installation's data is not followed
            # (harness.runtime.own_data: a session copied from elsewhere).
            repo_path=_own_data.followed(head["repo_path"]) if head["repo_path"] else "",
            refusals=list(head["refusals"]),
            problems=[str(x) for x in head["problems"]],
            spend_usd=float(head["spend_usd"]),
            spend_unreported_usd=float(head.get("spend_unreported_usd") or 0.0),
            run_ids=[str(r) for r in head["run_ids"]],
            created=str(head["created"]),
            updated=str(head["updated"]),
            mode=str(head["mode"]), request_id=str(head["request_id"]),
            test_command=str(head["test_command"]),
            operation=_operation(head["operation"]),
            excluded_references=list(head.get("excluded_references") or []),
            ticket_versions=[dict(v) for v in head.get("ticket_versions") or []
                             if isinstance(v, dict) and v.get("path")],
            web_sources=[dict(w) for w in head.get("web_sources") or []
                         if isinstance(w, dict) and isinstance(w.get("url"), str)],
            revision=dict(head["revision"]) if isinstance(head.get("revision"), dict) else {},
            clarification=(dict(head["clarification"])
                           if isinstance(head.get("clarification"), dict) else {}),
            edits=[dict(e) for e in head.get("edits") or [] if isinstance(e, dict)],
            plan_state=(dict(head["plan_state"])
                        if isinstance(head.get("plan_state"), dict) else {}),
            approval_carried=(dict(head["approval_carried"])
                              if isinstance(head.get("approval_carried"), dict) else {}),
            preferred_workflow=(str(head["preferred_workflow"])
                                if isinstance(head.get("preferred_workflow"), str) else ""),
            custom_workflows=(dict(head["custom_workflows"])
                              if isinstance(head.get("custom_workflows"), dict) else {}),
            started_plans=[dict(x) for x in head.get("started_plans") or []
                           if isinstance(x, dict) and isinstance(x.get("run_id"), str)],
            designer=(dict(head["designer"]) if isinstance(head.get("designer"), dict)
                      else {}),
            planner=dict(head["planner"] or {}),
            recommendation=dict(head["recommendation"] or {}),
        )
    except KeyError as exc:
        raise SessionError(f"session header lacks {exc}") from exc


# Returns: The operation record as a dict, or None.
# Errors: SessionError when it is not a dict with a state.
def _operation(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or "state" not in raw:
        raise SessionError("session operation is not a record")
    return dict(raw)


# Returns: Every session on disk as a summary, newest first by its recorded `updated`; an
#   unreadable one is listed with status "unreadable" and its reason. One an unsupported
#   development version made is not listed (a diagnostic naming its file and version is
#   logged once); its file is kept.
def listing(tickets_root: Path) -> list[dict]:
    root = sessions_root(tickets_root)
    out: list[dict] = []
    try:
        files = sorted(root.glob("*.jsonl"))
    except OSError:
        return []
    for p in files:
        try:
            s = load(tickets_root, p.stem)
        except UnsupportedSession as exc:
            _log_unsupported(p, str(exc))
            continue
        except SessionError as exc:
            # Listed as what it is, the way an unreadable run is: dropping it
            # would make a session on disk look like it does not exist.
            out.append({"session_id": p.stem, "objective": "", "status": "unreadable",
                        "reason": str(exc), "turns": 0, "awaiting_human": False,
                        "ticket_path": "", "updated": "", "spend_usd": 0.0})
            continue
        out.append({
            "session_id": s.session_id,
            "objective": s.objective[:160],
            "status": s.status,
            "turns": len(s.turns),
            "awaiting_human": s.awaiting_human,
            "needs_agent": s.needs_agent,
            "ticket_path": s.ticket_path,
            "created": s.created,
            "updated": s.updated,
            "spend_usd": s.spend_usd,
            "mode": s.mode,
            "operation": s.operation,
            "run_ids": s.run_ids,
            "last_turn_ts": s.turns[-1].ts if s.turns else "",
            **({"clarification": {"run_id": s.clarification.get("run_id", ""),
                                  "state": s.clarification.get("state", "")}}
               if s.clarification else {}),
            **({"designer": {"state": _designer_state(s)}} if s.designer else {}),
        })
    # Newest first by the time each session recorded, not by file times.
    return sorted(out, key=lambda r: r["updated"], reverse=True)


# Returns: Where a Designer conversation stands (harness.workflow.designer.state_of).
def _designer_state(s: Session) -> str:
    from harness.workflow import designer

    return designer.state_of(s)


# The session files whose unsupported format was already logged by this process.
_LOGGED: set[str] = set()


# Logs, once per file and process, that a session file is not listed and why (no content).
def _log_unsupported(path: Path, why: str) -> None:
    if str(path) in _LOGGED:
        return
    _LOGGED.add(str(path))
    import sys

    print(f"haskap: conversation {path.stem} is not shown: {why}", file=sys.stderr)


# Finds the session file that produced a ticket: the one whose ticket path, or an earlier task
#   version's, resolves to the same file; with several, the one updated last by its own
#   recorded time (never file times, which a confined process can set).
# Returns: The session file, or None when no session names the ticket (an objective or a
#   hand-written ticket).
# Errors: SessionError when any session file cannot be read (not skipped, so the session that
#   wrote the ticket cannot go unlinked silently).
def find_for_ticket(tickets_root: Path, ticket_path: str | Path) -> Path | None:
    want = Path(ticket_path).resolve()
    root = sessions_root(tickets_root)
    try:
        files = sorted(root.glob("*.jsonl"))
    except OSError:
        return None
    # More than one session can name the same ticket (it was rewritten); the
    # one that last wrote it is chosen by the time the session recorded, never
    # by file times, which a confined process can set.
    matches: list[tuple[str, Path]] = []
    for f in files:
        try:
            session = load(tickets_root, f.stem)
        except UnsupportedSession:
            # Never used: an unsupported development version's conversation.
            continue
        except SessionError as exc:
            # Raised, not skipped. Skipping would let the session that wrote
            # this ticket go unlinked without a word if it is the one that
            # cannot be read. Move or delete sessions this build cannot read.
            raise SessionError(f"{f}: {exc}") from exc
        if session.ticket_path and Path(session.ticket_path).resolve() == want:
            matches.append((session.updated, f))
        elif any(Path(_paths.recorded_file(v["path"])).resolve() == want
                 for v in session.ticket_versions):
            # An earlier version of its task, replaced after a change: still
            # this conversation's (a run started from it stays linked).
            matches.append((session.updated, f))
    return max(matches)[1] if matches else None


# The name a copied transcript takes inside a run directory. Fixed, so a
# reader can find it without consulting the audit log.
IN_RUN_NAME = "spec_session.jsonl"


# Returns: The id of the session that produced the ticket (its file's stem), or "".
# Errors: SessionError as find_for_ticket does.
def session_id_for_ticket(tickets_root: Path,
                          ticket_path: str | Path | None) -> str:
    if not ticket_path:
        return ""
    source = find_for_ticket(tickets_root, ticket_path)
    return source.stem if source is not None else ""


# Copies the ticket's spec transcript into <run_dir>/spec_session.jsonl, whole or not at all
#   (a .part file, then replace); the session itself stays where it is.
# Returns: The written path, or None when there is no ticket or no session claims it.
# Errors: SessionError from find_for_ticket for an unreadable session file; OSError from the copy.
def copy_into_run(*, tickets_root: Path, ticket_path: str | Path | None,
                  run_dir: Path) -> Path | None:
    if not ticket_path:
        return None
    source = find_for_ticket(tickets_root, ticket_path)
    if source is None:
        return None
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / IN_RUN_NAME
    # Whole or not there: the run's page reads the run as it starts, and an
    # empty or half-written transcript reads as an unreadable run.
    part = run_dir / f".{IN_RUN_NAME}.part"
    shutil.copy2(source, part)
    os.replace(part, target)
    return target


# Appends a turn with the current time to the session (in memory; the caller saves).
# Inputs: context is the project context the answer it records was given (Turn.context).
def append(session: Session, who: str, text: str, *, request_id: str = "",
           attachments: tuple[str, ...] = (), context: dict | None = None) -> None:
    session.turns.append(Turn(who=who, text=text, ts=_now(), id=request_id,
                              attachments=tuple(attachments), context=context or None))


# Returns: The session a request opened (by request_id), or None; unreadable sessions are skipped.
def find_by_request(tickets_root: Path, request_id: str) -> Session | None:
    if not request_id:
        return None
    for p in sorted(sessions_root(tickets_root).glob("*.jsonl")):
        try:
            s = load(tickets_root, p.stem)
        except SessionError:
            continue
        if s.request_id == request_id:
            return s
    return None


# Returns: The message a request already saved in this session, or None. A message an edit
#   replaced, or one an edit superseded, still counts as saved: a resent request is never a
#   second message.
def turn_for_request(session: Session, request_id: str) -> Turn | None:
    if not request_id:
        return None
    found = next((t for t in session.turns if t.id == request_id), None)
    if found is not None:
        return found
    for e in session.edits:
        for t in [e.get("previous") or {}, *(e.get("superseded") or [])]:
            if isinstance(t, dict) and t.get("id") == request_id and t.get("who") == "human":
                return Turn(who="human", text=str(t.get("text") or ""), ts=str(t.get("ts") or ""),
                            id=request_id)
    return None


# Returns: The stable id of the human message at turns[index]: the id it had before its first
#   edit, else the request that sent it, else its place ("m<index>"). Every revision of a
#   message keeps it.
def message_id(turn: Turn, index: int) -> str:
    return turn.mid or turn.id or f"m{index}"


# Tells whether the person set a ceiling of n model requests for the run: one of their own
# messages names n beside the word "request" ("keep it under 40 requests"), or the plan they
# adjusted holds it (plan_state). A number only the Task Planner gave is not the person's.
def person_set_requests(session: Session, n) -> bool:
    if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
        return False
    if (getattr(session, "plan_state", None) or {}).get("request_limit") == n:
        return True
    number = re.compile(rf"(?<![\d.]){n}(?![\d]|[.,]\d)")
    for t in getattr(session, "turns", None) or ():
        if getattr(t, "who", "") != "human":
            continue
        text = re.sub(r"(?<=\d)[,_ ](?=\d{3}\b)", "", str(t.text or ""))
        if "request" in text.lower() and number.search(text):
            return True
    return False


# Returns: (index, turn) of the conversation's latest human message, or (-1, None).
def latest_human(session: Session) -> tuple[int, Turn | None]:
    for i in range(len(session.turns) - 1, -1, -1):
        if session.turns[i].who == "human":
            return i, session.turns[i]
    return -1, None


# Returns: The edit a request already made in this session, or None.
def edit_for_request(session: Session, request_id: str) -> dict | None:
    if not request_id:
        return None
    return next((e for e in session.edits if e.get("request_id") == request_id), None)


# Replaces the person's latest message with its next revision, on the session in memory (the
#   caller checks it may, begins the new turn and saves). The replaced version and every turn
#   after it (the agent's answers to it, the harness's notes on them) go to `edits`, kept for
#   the record and out of the transcript; a task proposed from the replaced version is
#   withdrawn (kept as an earlier version marked "withdrawn": "message_edited", which no run
#   starts from); an edit of the opening message changes the objective too. The session is
#   open again, its next move the agent's.
# Inputs: operation is the turn the edit ends or settles, as it stands now; task_sha256 is the
#   digest of the withdrawn task's text.
# Returns: The edit record.
# Errors: SessionError when the conversation has no message of the person's.
def record_edit(session: Session, *, text: str, request_id: str,
                attachments: tuple[str, ...] = (), operation: dict | None = None,
                task_sha256: str = "") -> dict:
    i, old = latest_human(session)
    if old is None:
        raise SessionError("this conversation has no message to edit")
    new = Turn(who="human", text=text, ts=_now(), id=request_id,
               attachments=tuple(attachments), mid=message_id(old, i), rev=old.rev + 1)
    withdrawn = None
    if session.ticket_path:
        withdrawn = {"path": session.ticket_path, "sha256": task_sha256,
                     "version": version_number(session), "replaced": new.ts,
                     "request_id": request_id,
                     "recommendation": dict(session.recommendation or {}),
                     "withdrawn": "message_edited"}
        session.ticket_versions.append(withdrawn)
        session.ticket_path = ""
        session.recommendation = {}
    first = next(j for j, t in enumerate(session.turns) if t.who == "human") == i
    record = {"message_id": new.mid, "revision": new.rev, "request_id": request_id,
              "at": new.ts, "previous": old.to_json(),
              "superseded": [t.to_json() for t in session.turns[i + 1:]],
              "operation": dict(operation) if operation else None,
              "withdrawn_task": ({k: withdrawn[k] for k in ("path", "sha256", "version")}
                                 if withdrawn else None),
              "objective": session.objective if first else ""}
    if first:
        session.objective = text
    session.turns[i:] = [new]
    session.status = OPEN
    session.problems = []
    session.edits.append(record)
    return record


# States of `Session.operation`, from harness.record.operations: a turn is
# running until its process ends, then completed (the agent answered, asked,
# wrote a ticket or refused), failed (the turn raised: a provider error, the
# spend ceiling, a timeout), or interrupted (its process ended without saying).
TURN_STATES = ("running", "completed", "failed", "interrupted")


# Marks an agent turn as running (kind first, reply or retry) on the session in memory.
# Returns: The operation record.
def begin_operation(session: Session, *, op_id: str, request_id: str, kind: str) -> dict:
    session.operation = {"id": op_id, "request_id": request_id, "kind": kind,
                         "state": "running", "started": _now(), "ended": "",
                         "run_index": len(session.run_ids), "error": "", "recovery": ""}
    return session.operation


# What a turn stopped on a plan says beyond its failure kind, kept with the
# turn for the page: which connection, when its limit resets, and each model of
# the Task Planner's chain with why it could not take the turn.
# (``approval``: the paid backups that could take over once the person allows
# them for the conversation, ``spec.paid_approval``.)
STOP_FIELDS = ("agent", "route", "route_name", "reset_at", "entries", "approval")


# Records how the turn in progress ended, on the session in memory (the caller saves).
# Inputs: failure names a failure the page can act on (auth, plan_limit, plan_auth,
#   rate_limit, provider_unavailable, timeout, allowance, failed); detail is the redacted
#   technical account; stop holds STOP_FIELDS of a plan's stop. Error and detail are cut to
#   600 and 2000 characters.
# Errors: ValueError for a state that is not an ending.
def end_operation(session: Session, state: str, *, error: str = "",
                  recovery: str = "", failure: str = "", provider: str = "",
                  detail: str = "", stop: dict | None = None) -> None:
    if state not in TURN_STATES[1:]:
        raise ValueError(f"not an ending: {state!r}")
    op = dict(session.operation or {})
    op.update(state=state, ended=_now(), error=error[:600], recovery=recovery[:300])
    if failure:
        op.update(failure=failure, provider=provider, detail=detail[:2000])
        for k in STOP_FIELDS:
            op.pop(k, None)
        op.update({k: v for k, v in (stop or {}).items() if k in STOP_FIELDS})
    session.operation = op


# The harness's note, in the transcript, that the person asked to change the
# task: the earlier version's text follows it, for the Task Planner to revise.
CHANGE_REQUESTED = "CHANGE REQUESTED."
# The system turn that tells the Task Planner which of the person's own workflows to plan with.
WORKFLOW_CHOSEN = "WORKFLOW CHOSEN."
# The harness's note, in the transcript, that the person asked for changes to a run's
# candidate (Request changes): Haskap's facts about the candidate follow it.
CHANGES_REQUESTED = "CHANGES REQUESTED TO A CANDIDATE."


# Opens the conversation for a revision the person asked for with Request changes on run
#   run_id's candidate (harness.record.revision): the session is open again with every
#   message kept, a system turn gives the Task Planner Haskap's facts about the candidate,
#   and the person's feedback is the next message, verbatim, under its request id. The
#   task itself stays as it is unless the plan revises it.
#   turn_id names the person's message when it is not the request's first (an answer to a
#   clarification), so each message keeps its own id.
# Returns: The session's revision record.
# Errors: SessionError while a turn of the conversation is running.
def reopen_for_revision(session: Session, *, run_id: str, request_id: str, revision: int,
                        feedback: str, facts: dict, facts_text: str,
                        turn_id: str = "") -> dict:
    if (session.operation or {}).get("state") == "running":
        raise SessionError("the Task Planner is still answering in this conversation")
    session.revision = {"run_id": run_id, "request_id": request_id, "revision": revision,
                        "state": "planning", "facts": facts, "plan": None, "plan_sha256": "",
                        "ticket_path": "", "ticket_sha256": "", "error": "",
                        "ready_status": session.status, "started": _now()}
    session.status = OPEN
    session.problems = []
    append(session, "system", f"{CHANGES_REQUESTED} {facts_text}")
    append(session, "human", feedback, request_id=turn_id or request_id)
    return session.revision


# Ends a revision's planning on the session in memory (the caller saves): state "planned",
#   "refused" or "clarify" (a question for the person instead of a plan), with what it found; the conversation is back to how it was (ready with
#   its task, the revised version when the plan wrote one).
def end_revision(session: Session, state: str, **fields) -> None:
    rev = dict(session.revision or {})
    rev.update(state=state, ended=_now(), **fields)
    session.revision = rev
    session.status = rev.get("ready_status") or "ready"
    session.problems = []


# Returns: Which version of the task the current or next ticket is: 1 plus the versions it replaced.
def version_number(session: Session) -> int:
    return len(session.ticket_versions) + 1


# Reopens a ready task for a change the person asked for: the ticket becomes an earlier
#   version (kept on disk and linked), the session is open again with every message and
#   setting kept, and a system turn shows the Task Planner the accepted text to revise. The
#   caller appends the person's correction and saves.
# Inputs: plan is the plan as the person has it now (Adjust plan; already checked by
#   harness.ui.plan_view.clean_plan): kept as plan_state and in the version record, and said
#   to the planner as a CURRENT PLAN block (current_plan_block). None: no plan was sent.
# Returns: The version record.
# Errors: SessionError unless the session is ready with a ticket.
def reopen_for_change(session: Session, *, sha256: str, ticket_text: str,
                      request_id: str = "", plan: dict | None = None) -> dict:
    if session.status != "ready" or not session.ticket_path:
        raise SessionError("only a conversation with a ready task can change it")
    record = {"path": session.ticket_path, "sha256": sha256,
              "version": version_number(session), "replaced": _now(),
              "request_id": request_id,
              "recommendation": dict(session.recommendation or {}),
              **({"plan_state": dict(plan)} if plan else {})}
    session.ticket_versions.append(record)
    session.plan_state = dict(plan or {})
    session.ticket_path = ""
    session.status = OPEN
    session.problems = []
    body = "\n".join(ln for ln in ticket_text.splitlines() if not ln.startswith("<!--"))
    append(session, "system",
           f"{CHANGE_REQUESTED} The person read the task you proposed (version "
           f"{record['version']}, below as it was accepted) and asked to change it; their "
           "correction is the next message. Revise the task to follow it: keep what they did "
           "not ask to change, keep the scope they asked for, and write the complete revised "
           "ticket and setup again (the same ticket id). Ask only if the correction leaves "
           "something open that changes the outcome."
           + (("\n\n" + current_plan_block(plan)) if plan else "")
           + "\n\n" + body.strip())
    return record


# Records the person's own workflow wid (named name) as the one this task is planned with
#   ("Use in a new task"), and tells the Task Planner so in a system turn. The caller saves.
def choose_workflow(session: Session, wid: str, name: str) -> None:
    session.preferred_workflow = wid
    append(session, "system",
           f"{WORKFLOW_CHOSEN} The person chose their own workflow {wid} \"{name}\" for this "
           "task. Plan the task for it: put its id alone in setup.stack, unless they later ask "
           "for another workflow.")


# Words for the run-level web search choice of a plan (search_policy RUN_MODES).
_SEARCH_WORDS = {"enable": "on for this run", "disable": "off for this run",
                 "profile": "as each agent's profile says"}


# Returns: The CURRENT PLAN block a change request carries: the plan as the person has it
#   now (workflows by id, builders, web search, request limit), so the Task Planner revises
#   it rather than proposing again. Never models, keys, amounts or approvals.
def current_plan_block(plan: dict) -> str:
    parts = []
    if plan.get("custom_workflow"):
        parts.append(f"workflow: {plan['custom_workflow']} (the person's own)")
    if plan.get("stack"):
        parts.append("workflows: " + ", ".join(str(x) for x in plan["stack"]))
    if plan.get("builders"):
        parts.append(f"builders: {int(plan['builders'])}")
    if plan.get("search_mode") in _SEARCH_WORDS:
        parts.append("web search: " + _SEARCH_WORDS[plan["search_mode"]])
    if plan.get("request_limit"):
        parts.append(f"request limit: {int(plan['request_limit'])} (set by the person)")
    return "CURRENT PLAN (as the person has it now): " + ("; ".join(parts) or "as proposed") + "."

