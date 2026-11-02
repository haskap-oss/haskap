# harness/record/interruptions.py
# Purpose: Durable person notices, questions and approvals, with bound one-time decisions.
# Used by: harness.agents.person_tools, role execution, and person-interruption views.

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from harness.record import jsonl, lineage
from harness.record.budget import BudgetExceeded

FILE = "interruptions.jsonl"
APPROVAL_KINDS = frozenset({"budget", "time", "compute", "network", "download",
                            "install", "host", "handoff", "storage"})
APPROVE_ONCE, APPROVE_RUN, DECLINE = "approve_once", "approve_run", "decline"
APPROVAL_OPTIONS = ("Approve once", "Approve this kind for the rest of the run", "Decline")
NOTICE_LEVELS = frozenset({"info", "important"})
_REQUEST_EVENTS = {"person_request", "person_decision", "person_decision_applied"}


class InterruptionError(ValueError):
    pass


class PersonPaused(BudgetExceeded):
    scope = "person"

    def __init__(self, request: dict, conversation_id: str = "") -> None:
        self.request = dict(request)
        self.request_id = str(request.get("id") or request.get("request_id") or "")
        self.conversation_id = str(
            conversation_id or request.get("conversation_id") or ""
        )
        self.agent = str(request.get("agent") or "")
        detail = str(request.get("question") or "The agent is waiting for the person.")
        super().__init__("person", 0.0, 0.0, "answer", detail=detail)


class ApprovalDeclined(PermissionError):
    pass


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _at() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _locked(run_dir: Path):
    return _interruption_lock(Path(run_dir))


@contextlib.contextmanager
def _interruption_lock(run_dir: Path):
    run_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        run_dir / ".interruptions.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _local(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / FILE
    return jsonl.read_jsonl(path) if path.is_file() else []


def _directories(run_dir: Path, inherited: bool) -> list[Path]:
    directories = lineage.dirs(Path(run_dir)) if inherited else [Path(run_dir)]
    return list(reversed(directories))


def history(run_dir: Path, inherited: bool = True) -> list[dict]:
    rows = []
    for directory in _directories(Path(run_dir), inherited):
        rows.extend(_local(directory))
    return rows


def _request_payload(record: dict) -> dict:
    return {
        key: record.get(key)
        for key in (
            "event",
            "id",
            "request_id",
            "key",
            "agent",
            "conversation_id",
            "question",
            "options",
            "kind",
            "approval_kind",
            "details",
            "run_id",
        )
    }


def _request_digest(record: dict) -> str:
    body = {**_request_payload(record), "at": record.get("at")}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _new_id(prefix: str, run_id: str, conversation_id: str, key: str, payload: dict) -> str:
    identity = {
        "run_id": run_id,
        "conversation_id": conversation_id,
        "tool_call_id": key,
        "payload": None if key else payload,
    }
    digest = hashlib.sha256(_canonical(identity).encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:20]}"


def _required(value: str, what: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ValueError(what)
    return value


def notify(
    run_dir: Path,
    *,
    agent: str,
    conversation_id: str,
    text: str,
    level: str,
    request_id: str = "",
) -> dict:
    run_dir = Path(run_dir)
    agent = _required(agent, "a person notice needs its agent")
    conversation_id = _required(conversation_id, "a person notice needs its conversation")
    text = _required(text, "a person notice needs text")
    level = str(level or "").strip()
    if level not in NOTICE_LEVELS:
        raise ValueError("a person notice level must be info or important")
    request_id = str(request_id or "").strip()
    core = {
        "event": "person_notice",
        "key": request_id,
        "agent": agent,
        "conversation_id": conversation_id,
        "text": text,
        "level": level,
        "run_id": run_dir.name,
    }
    notice_id = _new_id("notice", run_dir.name, conversation_id, request_id, core)
    with _locked(run_dir):
        old = next(
            (
                row
                for row in _local(run_dir)
                if row.get("event") == "person_notice" and row.get("id") == notice_id
            ),
            None,
        )
        if old is not None:
            if any(old.get(key) != value for key, value in core.items()):
                raise InterruptionError("this interruption idempotency key has different content")
            return old
        record = {
            **core,
            "id": notice_id,
            "notice_id": notice_id,
            "request_id": request_id,
            "at": _at(),
        }
        jsonl.append(run_dir / FILE, record)
        return record


def request(
    run_dir: Path,
    *,
    agent: str,
    conversation_id: str,
    question: str,
    options=(),
    kind: str = "ask",
    approval_kind: str = "",
    details=None,
    request_id: str = "",
) -> dict:
    run_dir = Path(run_dir)
    agent = _required(agent, "a person request needs its agent")
    conversation_id = _required(conversation_id, "a person request needs its conversation")
    question = _required(question, "a person request needs a question")
    kind = str(kind or "").strip()
    if kind not in ("ask", "approval"):
        raise ValueError("a person request must be an ask or an approval")
    approval_kind = str(approval_kind or "").strip()
    if kind == "approval" and approval_kind not in APPROVAL_KINDS:
        raise ValueError("an approval kind must be one of: " + ", ".join(sorted(APPROVAL_KINDS)))
    if kind == "ask" and approval_kind:
        raise ValueError("an ask does not have an approval kind")
    options = [str(option).strip() for option in (options or ()) if str(option).strip()]
    request_id = str(request_id or "").strip()
    core = {
        "event": "person_request",
        "key": request_id,
        "agent": agent,
        "conversation_id": conversation_id,
        "question": question,
        "options": options,
        "kind": kind,
        "approval_kind": approval_kind,
        "details": details,
        "run_id": run_dir.name,
    }
    _canonical(core)
    made_id = _new_id("request", run_dir.name, conversation_id, request_id, core)
    with _locked(run_dir):
        old = next(
            (
                row
                for row in _local(run_dir)
                if row.get("event") == "person_request" and row.get("id") == made_id
            ),
            None,
        )
        if old is not None:
            if _request_payload(old) != _request_payload({**core, "id": made_id, "request_id": made_id}):
                raise InterruptionError("this interruption idempotency key has different content")
            return old
        record = {**core, "id": made_id, "request_id": made_id, "at": _at()}
        digest = _request_digest(record)
        record.update(sha256=digest, request_sha256=digest)
        jsonl.append(run_dir / FILE, record)
        return record


def _locate_request(run_dir: Path, request_id: str) -> tuple[Path, dict] | tuple[None, None]:
    directories = lineage.dirs(Path(run_dir))
    for directory in directories:
        found = next(
            (
                row
                for row in reversed(_local(directory))
                if row.get("event") == "person_request"
                and request_id in (row.get("id"), row.get("request_id"))
            ),
            None,
        )
        if found is not None:
            return directory, found
    return None, None


def request_for(run_dir: Path, request_id: str) -> dict | None:
    _directory, found = _locate_request(Path(run_dir), str(request_id or ""))
    return found


# Enforces an Approve everything action without waiting in a process or socket. A once decision
# permits this exact action key; a run decision permits its declared key or the whole kind.
def require_approval(run_dir: Path, *, kind: str, key: str, agent: str, question: str,
                     details=None, run_scope: str = "kind") -> dict:
    if kind not in {"download", "install", "host", "handoff"}:
        raise ValueError("Approve everything needs a download, install, host or handoff kind")
    key = _required(key, "an enforced approval needs its action key")
    if run_scope not in {"kind", "key"}:
        raise ValueError("an enforced approval's run scope must be kind or key")
    rows = history(Path(run_dir))
    requests = {row.get("id"): row for row in rows if row.get("event") == "person_request"}
    for row in reversed(rows):
        if row.get("event") != "person_decision":
            continue
        made = requests.get(row.get("request_id"))
        if made is None or made.get("approval_kind") != kind:
            continue
        saved = made.get("details") if isinstance(made.get("details"), dict) else {}
        action = row.get("action")
        if action == APPROVE_RUN and (run_scope == "kind" or saved.get("approval_key") == key):
            return {"allowed": True, "request": made, "decision": row}
        if saved.get("approval_key") != key:
            continue
        if action in {APPROVE_ONCE, "approve", "approved", APPROVE_RUN}:
            return {"allowed": True, "request": made, "decision": row}
        if action in {DECLINE, "declined"}:
            raise ApprovalDeclined(f"The person declined this {kind} action: {question}")
    made = request(Path(run_dir), agent=agent, conversation_id=f"haskap-{kind}",
                   question=question, options=APPROVAL_OPTIONS, kind="approval",
                   approval_kind=kind, details={**(dict(details or {})), "approval_key": key,
                                               "run_scope": run_scope},
                   request_id="haskap-" + kind + "-" + hashlib.sha256(key.encode()).hexdigest()[:32])
    raise PersonPaused(made)


def pending(run_dir: Path, inherited: bool = True) -> list[dict]:
    rows = history(run_dir, inherited)
    decided = {
        row.get("request_id")
        for row in rows
        if row.get("event") in _REQUEST_EVENTS - {"person_request"}
    }
    return [
        row
        for row in rows
        if row.get("event") == "person_request" and row.get("id") not in decided
    ]


def decide(
    run_dir: Path,
    *,
    request_id: str,
    request_sha256: str,
    action: str,
    key: str,
    answer: str = "",
    by: str = "person",
) -> dict:
    run_dir = Path(run_dir)
    request_id = _required(request_id, "a decision needs its request id")
    action = _required(action, "a decision needs an action")
    key = _required(key, "a decision needs an idempotency key")
    by = _required(by, "a decision needs its decider")
    directory, made = _locate_request(run_dir, request_id)
    if made is None or directory is None:
        raise InterruptionError(f"no person request {request_id!r} for this run")
    digest = _request_digest(made)
    if not hmac.compare_digest(str(request_sha256 or ""), digest):
        raise InterruptionError("this decision is not bound to the exact person request")
    with _locked(directory):
        rows = _local(directory)
        mine = [
            row
            for row in rows
            if row.get("event") == "person_decision" and row.get("request_id") == request_id
        ]
        same = next((row for row in mine if row.get("key") == key), None)
        if same is not None:
            return {**same, "repeat": True}
        if mine:
            return {**mine[-1], "already": True}
        decision_id = _new_id("decision", directory.name, made["conversation_id"], key, mine)
        record = {
            "event": "person_decision",
            "id": decision_id,
            "decision_id": decision_id,
            "request_id": request_id,
            "request_sha256": digest,
            "conversation_id": made["conversation_id"],
            "action": action,
            "state": action,
            "answer": str(answer or ""),
            "by": by,
            "key": key,
            "run_id": directory.name,
            "at": _at(),
        }
        jsonl.append(directory / FILE, record)
        return record


def decision_for(run_dir: Path, conversation_id: str) -> dict | None:
    rows = history(run_dir)
    applied = {
        row.get("decision_id")
        for row in rows
        if row.get("event") == "person_decision_applied"
    }
    requests = {row.get("id"): row for row in rows if row.get("event") == "person_request"}
    wanted = str(conversation_id).replace("-", "")
    for decision in rows:
        if (
            decision.get("event") == "person_decision"
            and str(decision.get("conversation_id") or "").replace("-", "") == wanted
            and decision.get("decision_id") not in applied
        ):
            made = requests.get(decision.get("request_id"))
            if made is not None:
                return {"request": made, "decision": decision}
    return None


def notices(run_dir: Path, inherited: bool = True) -> list[dict]:
    rows = history(run_dir, inherited)
    acknowledged = {row.get("request_id") for row in rows if row.get("event") == "person_notice_ack"}
    return [{**row, "state": "acknowledged" if row.get("id") in acknowledged else "open"}
            for row in rows if row.get("event") == "person_notice"]


def acknowledge(run_dir: Path, *, request_id: str, key: str, by: str = "person") -> dict:
    request_id = _required(request_id, "an acknowledgement needs its notice id")
    key = _required(key, "an acknowledgement needs an idempotency key")
    by = _required(by, "an acknowledgement needs its decider")
    directory = next((d for d in lineage.dirs(Path(run_dir))
                      if any(row.get("event") == "person_notice" and row.get("id") == request_id
                             for row in _local(d))), None)
    if directory is None:
        raise InterruptionError(f"no person notice {request_id!r} for this run")
    with _locked(directory):
        rows = _local(directory)
        mine = [row for row in rows if row.get("event") == "person_notice_ack"
                and row.get("request_id") == request_id]
        same = next((row for row in mine if row.get("key") == key), None)
        if same is not None:
            return {**same, "repeat": True}
        if mine:
            return {**mine[-1], "already": True}
        record = {"event": "person_notice_ack", "id": _new_id("ack", directory.name, "", key, {}),
                  "request_id": request_id, "state": "acknowledged", "key": key, "by": by,
                  "run_id": directory.name, "at": _at()}
        jsonl.append(directory / FILE, record)
        return record


def apply_decision(
    run_dir: Path, *, request_id: str, decision_id: str, new_run_id: str
) -> dict:
    request_id = _required(request_id, "an applied decision needs its request id")
    decision_id = _required(decision_id, "an applied decision needs its decision id")
    new_run_id = _required(new_run_id, "an applied decision needs its new run id")
    directory, made = _locate_request(Path(run_dir), request_id)
    if made is None or directory is None:
        raise InterruptionError(f"no person request {request_id!r} for this run")
    with _locked(directory):
        rows = _local(directory)
        decisions = [
            row
            for row in rows
            if row.get("event") == "person_decision" and row.get("request_id") == request_id
        ]
        decision = next((row for row in decisions if row.get("decision_id") == decision_id), None)
        if decision is None:
            raise InterruptionError(f"no decision {decision_id!r} for request {request_id!r}")
        applied = next(
            (
                row
                for row in rows
                if row.get("event") == "person_decision_applied"
                and row.get("decision_id") == decision_id
            ),
            None,
        )
        if applied is not None:
            raise InterruptionError(
                f"decision {decision_id!r} was already applied by "
                f"{applied.get('new_run_id', 'another run')}"
            )
        record = {
            "event": "person_decision_applied",
            "id": _new_id("applied", directory.name, made["conversation_id"], decision_id, decision),
            "request_id": request_id,
            "request_sha256": _request_digest(made),
            "decision_id": decision_id,
            "conversation_id": made["conversation_id"],
            "new_run_id": new_run_id,
            "state": "applied",
            "run_id": directory.name,
            "at": _at(),
        }
        jsonl.append(directory / FILE, record)
        return record


__all__ = (
    "APPROVAL_KINDS",
    "APPROVAL_OPTIONS",
    "APPROVE_ONCE",
    "APPROVE_RUN",
    "DECLINE",
    "FILE",
    "NOTICE_LEVELS",
    "ApprovalDeclined",
    "InterruptionError",
    "PersonPaused",
    "acknowledge",
    "apply_decision",
    "decide",
    "decision_for",
    "history",
    "notices",
    "notify",
    "pending",
    "request",
    "request_for",
    "require_approval",
)
