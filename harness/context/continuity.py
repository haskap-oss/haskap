# harness/context/continuity.py
# Purpose: Checks before a run, a session or a model goes on from a checkpoint.
# Used by: harness.agents.roles, harness.agents.sdk_stages, harness.delegation.handoff,
#   harness.delegation.tool, harness.loop.engine, and 2 other modules.

# Going on from a checkpoint without losing what the run established and without
# doing again what was done. Five continuation paths:
# native compaction inside a runtime is observed (observe), not prevented; at the next
# turn Haskap sends in that call, the turn is prefixed with the call's state card
# (state_card, built by harness.subscription.plan_role in every run), and in a loop run
# the card is recorded (context_supplied, kind "reanchor"). A fresh session (the loop
# engine's, for an increment, revision or repair) gets a checkpoint, then a brief built
# from that version (prepare_session, session_continued). A model change on the agent's
# chain in a loop run gets a checkpoint (before_handoff), then the brief and the
# previous model's own account labelled as a working aid (handoff_message,
# handoff_supplied). A restart and a pause and resume adopt the origin's last state
# version and check it (restore, context_restored).
# Before any of them goes on, validate checks that the goal, accepted scope, every
# constraint, pending work, artifacts, environment, protected inputs and bounds
# survived. A failed check means no continuation: the event says validated false, and
# the loop engine ends the loop as an external blocker (a Haskap defect, never sent to
# the model).
# Tool-call identity: Haskap's tool server keeps a ToolJournal of every tool call it
# serves (started before the tool runs, finished after), keyed by the runtime's call id
# where it passes one, and the runtimes report each call as it starts. A resumed call
# reads both (interrupted): a call started and not finished is ambiguous, and the agent
# is told so by name.

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

JOURNAL = "tool_calls.jsonl"
PREVIOUS_ACCOUNT = ("WHAT THE PREVIOUS MODEL DID (its own account; a working aid, not verified)")
REFUSED = "Haskap could not confirm what the run had established: {check}"
CHECKS = ("goal", "scope", "constraints", "pending", "artifacts", "environment", "protected",
          "bounds")


# ------------------------------------------------------------------ the check before going on

# Returns one check result {name, ok, detail}.
def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


# Returns a state's constraints as {id: text}.
def _constraints(doc: dict) -> dict[str, str]:
    return {str(c.get("id")): str(c.get("text") or "") for c in doc.get("constraints") or []
            if isinstance(c, dict)}


# Returns the requirement ids a state carries: its scope's requirements, else the
# ledger's required items.
def _requirements(doc: dict) -> set[str]:
    scope = doc.get("scope") or {}
    ids = scope.get("requirements")
    if isinstance(ids, list) and ids:
        return {str(x.get("id") if isinstance(x, dict) else x) for x in ids}
    return {str(i.get("id")) for i in ((doc.get("ledger") or {}).get("items") or [])
            if isinstance(i, dict) and i.get("required", True)}


# Returns the ids of the ledger's next actions.
def _actions(doc: dict) -> set[str]:
    return {str(a.get("id")) for a in ((doc.get("ledger") or {}).get("next_actions") or [])
            if isinstance(a, dict) and a.get("id")}


# Returns a file's sha256 hex digest, read in 1 MiB chunks. Errors: OSError.
def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns every "candidate" record of working-state/index.jsonl in dirs, with its
# directory; unreadable files and lines are skipped.
def _candidates(dirs: list[Path]) -> list[tuple[Path, dict]]:
    out = []
    for d in dirs:
        with contextlib.suppress(OSError):
            for line in (Path(d) / "working-state" / "index.jsonl").read_text().splitlines():
                with contextlib.suppress(ValueError):
                    rec = json.loads(line)
                    if isinstance(rec, dict) and rec.get("kind") == "candidate":
                        out.append((Path(d), rec))
    return out


# Checks the state's artifacts. Each named candidate (current, best) must be one the run
# kept; when its record has a bundle, the bundle must exist and match the recorded
# sha256 (the state's and the record's must agree). Each measurement with a path and
# sha256 must exist in one of dirs and match.
# Returns: the problems, [] when none.
def _artifact_problems(doc: dict, dirs: list[Path]) -> list[str]:
    problems = []
    arts = doc.get("artifacts") or {}
    kept = _candidates(dirs)
    for name in ("current", "best"):
        a = arts.get(name) or {}
        commit = a.get("commit") if isinstance(a, dict) else None
        if not commit:
            continue
        recs = [(d, r) for d, r in kept if r.get("commit") == commit]
        if not recs:
            problems.append(f"the {name} candidate {str(commit)[:12]} is not in the run's kept work")
            continue
        for d, r in recs:
            if not r.get("bundle"):
                continue
            bundle = d / "working-state" / r["bundle"]
            want = a.get("bundle_sha256") or r.get("bundle_sha256")
            if not bundle.is_file():
                problems.append(f"the {name} candidate's bundle {r['bundle']} is missing")
            elif want and _sha256_file(bundle) != want:
                problems.append(f"the {name} candidate's bundle {r['bundle']} does not match "
                                "its recorded sha256")
            elif r.get("bundle_sha256") and want != r.get("bundle_sha256"):
                problems.append(f"the {name} candidate's bundle digest differs from the run's record")
    for m in doc.get("measurements") or arts.get("measurements") or []:
        if not isinstance(m, dict) or not m.get("path") or not m.get("sha256"):
            continue
        found = [Path(d) / m["path"] for d in dirs if (Path(d) / m["path"]).is_file()]
        if not found:
            problems.append(f"measurement file {m['path']} is missing")
        elif _sha256_file(found[0]) != m["sha256"]:
            problems.append(f"measurement file {m['path']} does not match its recorded sha256")
    return problems


# Checks the protected inputs: the manifest digest is unchanged from prev to cur, and
# each pristine copy the frozen scope names (loop/protected/<sha256>) exists in dirs and
# still matches its digest. Returns: the problems, [] when none.
def _protected_problems(prev: dict, cur: dict, scope: dict | None, dirs: list[Path]) -> list[str]:
    problems = []
    a = (prev.get("protected") or {}).get("manifest_sha256")
    b = (cur.get("protected") or {}).get("manifest_sha256")
    if a != b:
        problems.append("the protected manifest changed")
    for p in (scope or {}).get("protected") or []:
        if not isinstance(p, dict) or not p.get("sha256"):
            continue
        copies = [Path(d) / "loop" / "protected" / p["sha256"] for d in dirs]
        found = [c for c in copies if c.is_file()]
        if not found:
            problems.append(f"the pristine copy of {p.get('path')} is missing")
        elif _sha256_file(found[0]) != p["sha256"]:
            problems.append(f"the pristine copy of {p.get('path')} does not match its sha256")
    return problems


# Checks whether cur (and the brief built from it, when given) carries what prev had
# established.
# Inputs: dirs are the run's directory and its lineage's (artifacts are checked only
#   when given); scope is the frozen loop/scope.json; ticket_sha256 the ticket the run
#   started from; closed_actions the next actions closed since prev by a recorded
#   verification or decision.
# Returns: one {name, ok, detail} per CHECKS entry: goal (same ticket digest, and the
#   run's when given), scope (same accepted digest and requirement ids, matching the
#   frozen scope), constraints (prev's and the frozen scope's texts unchanged, and every
#   one verbatim in the brief), pending (no open action dropped), artifacts, environment
#   (same lock digest unless a newer decision mentions the environment), protected, and
#   bounds (no used value over its limit).
# Errors: OSError through the digest reads.
def validate(prev: dict, cur: dict, brief: str | None = None, *, dirs: list[Path] | None = None,
             scope: dict | None = None, ticket_sha256: str | None = None,
             closed_actions: set[str] | frozenset = frozenset()) -> list[dict]:
    dirs = [Path(d) for d in dirs or []]
    out = []
    g_prev, g_cur = (prev.get("goal") or {}), (cur.get("goal") or {})
    goal_ok = bool(g_cur.get("ticket_sha256")) and g_prev.get("ticket_sha256") == g_cur.get("ticket_sha256") \
        and (ticket_sha256 is None or g_cur.get("ticket_sha256") == ticket_sha256)
    out.append(_check("goal", goal_ok, "" if goal_ok else "the goal's ticket is not the one the run "
                      "started from"))
    s_prev, s_cur = (prev.get("scope") or {}), (cur.get("scope") or {})
    scope_ok = s_prev.get("accepted_sha256") == s_cur.get("accepted_sha256") \
        and _requirements(prev) == _requirements(cur)
    if scope is not None and scope.get("sha256") and s_cur.get("accepted_sha256") \
            and scope["sha256"] != s_cur.get("accepted_sha256"):
        scope_ok = False
    out.append(_check("scope", scope_ok, "" if scope_ok else "the accepted scope changed"))
    c_prev, c_cur = _constraints(prev), _constraints(cur)
    frozen = {str(c.get("id")): str(c.get("text") or "") for c in (scope or {}).get("constraints") or []
              if isinstance(c, dict)}
    lost = [k for k, v in {**c_prev, **frozen}.items() if c_cur.get(k) != v]
    if brief is not None:
        lost += [k for k, v in c_cur.items() if f"- {k}: {v}" not in brief and k not in lost]
    out.append(_check("constraints", not lost, "" if not lost else
                      "not carried verbatim: " + ", ".join(sorted(lost))))
    dropped = sorted(_actions(prev) - set(closed_actions) - _actions(cur))
    out.append(_check("pending", not dropped, "" if not dropped else
                      "pending work dropped: " + ", ".join(dropped)))
    arts = _artifact_problems(cur, dirs) if dirs else []
    out.append(_check("artifacts", not arts, "; ".join(arts)))
    e_prev = ((prev.get("artifacts") or {}).get("environment") or {}).get("run_env_lock_sha256")
    e_cur = ((cur.get("artifacts") or {}).get("environment") or {}).get("run_env_lock_sha256")
    decided = any(isinstance(d, dict) and int(d.get("version") or 0) > int(prev.get("version") or 0)
                  and "environment" in str(d.get("what") or "").lower()
                  for d in cur.get("decisions") or [])
    env_ok = e_prev == e_cur or decided
    out.append(_check("environment", env_ok, "" if env_ok else
                      "the run environment changed with no recorded decision"))
    prot = _protected_problems(prev, cur, scope, dirs)
    out.append(_check("protected", not prot, "; ".join(prot)))
    b = cur.get("bounds") or {}
    over = [k for k, lim in (b.get("limits") or {}).items()
            if isinstance(lim, int | float) and isinstance((b.get("used") or {}).get(k), int | float)
            and b["used"][k] > lim]
    out.append(_check("bounds", not over, "" if not over else "over: " + ", ".join(sorted(over))))
    return out


# Says whether every check passed.
def passed(checks: list[dict]) -> bool:
    return all(c.get("ok") for c in checks)


# Returns the REFUSED message naming each failed check and its detail.
def refusal(checks: list[dict]) -> str:
    bad = [c for c in checks if not c.get("ok")]
    return REFUSED.format(check=", ".join(f"{c['name']} ({c.get('detail')})" for c in bad))


# ------------------------------------------------------------------ a loop call's context

# What the loop engine sets in ACTIVE around one agent call, so the chain's handoff
# (sdk_stages) and the plan runtime's re-anchoring know the run's state: run directory,
# audit log, ticket, agent, role, the assignment the brief is built for, the lineage's
# directories and the frozen scope.
@dataclass
class LoopCall:
    run_dir: Path
    audit: Any
    ticket_id: str
    agent: str
    role: Any
    assignment: Any
    dirs: list[Path] = field(default_factory=list)
    scope: dict | None = None


ACTIVE: contextvars.ContextVar[LoopCall | None] = contextvars.ContextVar(
    "haskap_loop_call", default=None)
# The runtime's id of the tool call being served (``tool_server``), for a tool
# that must not act twice on one call (``delegate``'s assign).
TOOL_CALL_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "haskap_tool_call_id", default="")


# Records an event on audit when there is one; a failure to record is suppressed so it
# cannot end the run.
def _record(audit, event) -> None:
    if audit is not None:
        with contextlib.suppress(Exception):   # the record must not end the run
            audit.record(event)


# Writes a new state version (the latest, advanced with changes) before a transition
# and records state_checkpoint.
# Returns: (previous state, the new version as read back).
# Errors: harness.loop.state.StateError when the run has no state; others through
#   harness.loop.state.
def checkpoint(run_dir: Path, audit, *, ticket_id: str, reason: str, agent: str = "",
               conversation_id: str = "", **changes) -> tuple[dict, dict]:
    from harness.loop import state as st
    from harness.record.events import StateCheckpoint

    prev = st.latest(run_dir)
    if prev is None:
        raise st.StateError("no run state to checkpoint")
    doc = st.advance(prev, **changes)
    version, sha, path = st.write(run_dir, doc, reason)
    _record(audit, StateCheckpoint(ticket_id=ticket_id, version=version, sha256=sha,
                                   path=str(Path(path).relative_to(run_dir)), reason=reason,
                                   agent=agent, conversation_id=conversation_id))
    return prev, st.read(run_dir, version)


# A brief ready for a continuing call, with its manifest, digest, the checks against the
# state it continues from, and that state's version.
@dataclass
class Prepared:
    text: str
    manifest: dict
    sha256: str
    checks: list[dict]
    version: int

    # Says whether every check passed.
    @property
    def validated(self) -> bool:
        return passed(self.checks)


# Checkpoints the state, builds the brief from the new version, and checks it: the
# validate checks, with the constraints check failed when validate_brief finds the brief
# lacks a constraint or required item.
# Returns: the Prepared (also when a check failed). Errors: through checkpoint.
# Side effects: state version and state_checkpoint; stores the brief in loop/briefs.
def prepare(run_dir: Path, audit, *, ticket_id: str, agent: str, assignment: Any,
            reason: str, role: str = "", refs: tuple[str, ...] = (), dirs=None,
            scope: dict | None = None, ticket_sha256: str | None = None,
            closed_actions=frozenset(), conversation_id: str = "") -> Prepared:
    from harness.context import brief as briefs

    prev, cur = checkpoint(run_dir, audit, ticket_id=ticket_id, reason=reason, agent=agent,
                           conversation_id=conversation_id)
    text, manifest = briefs.build(cur, assignment, agent=agent, role=role, refs=list(refs))
    problems = briefs.validate_brief(text, cur)
    checks = validate(prev, cur, text, dirs=dirs or [run_dir], scope=scope,
                      ticket_sha256=ticket_sha256, closed_actions=closed_actions)
    if problems:
        checks = [{**c, "ok": False, "detail": "; ".join(problems)} if c["name"] == "constraints"
                  else c for c in checks]
    sha = briefs.store(run_dir, text)
    return Prepared(text=text, manifest=manifest, sha256=sha, checks=checks,
                    version=int(cur["version"]))


# Records context_supplied for a prepared brief that was sent; kind says why
# (brief, handoff).
def supplied(audit, prepared: Prepared, *, ticket_id: str, agent: str, role, kind: str,
             conversation_id: str = "", commit: str = "") -> None:
    from harness.record.events import ContextSupplied

    m = prepared.manifest
    _record(audit, ContextSupplied(
        ticket_id=ticket_id, agent=agent, role=role, conversation_id=conversation_id, kind=kind,
        brief_sha256=prepared.sha256, state_version=prepared.version,
        included={"requirements": m.get("requirements", []),
                  "constraints": m.get("constraints", []), "refs": m.get("refs", [])},
        chars=len(prepared.text), commit=commit))


# Prepares a fresh session for agent: checkpoint (reason session_change), brief and
# checks, then records session_continued, and context_supplied when validated. The
# caller sends the brief only when validated.
# Inputs: kw goes to prepare, except commit (an Evaluator's snapshot), named in
#   context_supplied. Returns: the Prepared. Errors: through prepare.
def prepare_session(run_dir: Path, audit, *, ticket_id: str, agent: str, role, assignment: Any,
                    reason: str, from_conversation: str = "", from_thread: str = "",
                    to_conversation: str = "", to_thread: str = "", **kw) -> Prepared:
    commit = str(kw.pop("commit", "") or "")
    p = prepare(run_dir, audit, ticket_id=ticket_id, agent=agent, assignment=assignment,
                reason="session_change", role=getattr(role, "value", str(role)),
                conversation_id=from_conversation, **kw)
    from harness.record import events

    _record(audit, events.SessionContinued(
        ticket_id=ticket_id, agent=agent, role=role, from_conversation=from_conversation,
        to_conversation=to_conversation, from_thread=from_thread, to_thread=to_thread,
        reason=reason, checkpoint_version=p.version, validated=p.validated, checks=p.checks))
    if p.validated:
        supplied(audit, p, ticket_id=ticket_id, agent=agent, role=role, kind="brief",
                 conversation_id=to_conversation, commit=commit)
    return p


# Builds the message the chain's next entry gets in a loop run (ACTIVE set): the brief
# from a before_handoff checkpoint, the previous model's own account labelled
# PREVIOUS_ACCOUNT, then the original task. Records handoff_supplied, and
# context_supplied when validated.
# Returns: the message, or None outside a loop run (the chain's own handoff is used).
# Errors: ContinuityRefused when a check fails (nothing is sent); through prepare.
def handoff_message(original: str, previous_account: str, *, from_model: str, from_route: str,
                    to_model: str, to_route: str, conversation_id: str = "") -> str | None:
    call = ACTIVE.get()
    if call is None:
        return None
    from harness.record import events

    p = prepare(call.run_dir, call.audit, ticket_id=call.ticket_id, agent=call.agent,
                assignment=call.assignment, reason="before_handoff",
                role=getattr(call.role, "value", str(call.role)), dirs=call.dirs or None,
                scope=call.scope, conversation_id=conversation_id)
    _record(call.audit, events.HandoffSupplied(
        ticket_id=call.ticket_id, agent=call.agent, role=call.role, from_model=from_model,
        from_route=from_route, to_model=to_model, to_route=to_route, brief_sha256=p.sha256,
        state_version=p.version, conversation_id=conversation_id, validated=p.validated,
        checks=p.checks))
    if not p.validated:
        raise ContinuityRefused(refusal(p.checks), p.checks)
    supplied(call.audit, p, ticket_id=call.ticket_id, agent=call.agent, role=call.role,
             kind="handoff", conversation_id=conversation_id)
    account = (previous_account or "").strip() or "- (nothing recorded)"
    return f"{p.text}\n\n{PREVIOUS_ACCOUNT}\n{account}\n\nTHE TASK\n{original}"


# Raised when the check before going on failed: a Haskap defect, never the model's; the
# loop engine ends the loop as an external blocker. checks holds the results.
class ContinuityRefused(RuntimeError):
    # Keeps the message and the check results.
    def __init__(self, message: str, checks: list[dict]):
        super().__init__(message)
        self.checks = checks


# For a restarted or resumed run: takes the origin's last state version, adopts it as
# this run's own next version (unless this run already has state), checks it against the
# origin's, and records context_restored.
# Returns: (the state, checks) when every check passed; (None, checks) when the state
#   could not be read or adopted, or a check failed.
# Side effects: writes the adopted state version; records the event.
def restore(run_dir: Path, origin_dir: Path, audit, *, ticket_id: str, run_id: str,
            dirs: list[Path] | None = None, scope: dict | None = None,
            ticket_sha256: str | None = None) -> tuple[dict | None, list[dict]]:
    from harness.loop import state as st
    from harness.record.events import ContextRestored

    origin_id = Path(origin_dir).name
    try:
        prev = st.latest(origin_dir)
        if prev is None:
            raise st.StateError("the run being resumed kept no run state")
        origin_sha = st.versions(origin_dir)[-1]["sha256"]
        mine = st.latest(run_dir)
        if mine is None:
            st.adopt(run_dir, prev, run_id=run_id, origin_sha256=origin_sha)
            mine = st.latest(run_dir)
        cur = mine
    except (st.StateError, OSError, ValueError, KeyError, IndexError) as exc:
        checks = [_check("state", False, str(exc)[:300])]
        _record(audit, ContextRestored(ticket_id=ticket_id, origin_run_id=origin_id,
                                       state_version=0, validated=False, checks=checks))
        return None, checks
    checks = validate(prev, cur, dirs=dirs or [run_dir, origin_dir], scope=scope,
                      ticket_sha256=ticket_sha256)
    _record(audit, ContextRestored(ticket_id=ticket_id, origin_run_id=origin_id,
                                   state_version=int(cur["version"]), validated=passed(checks),
                                   checks=checks))
    return (cur if passed(checks) else None), checks


# ------------------------------------------------------------------ native compaction

CARD_HEAD = "BEFORE YOU GO ON (your context was condensed; these still hold):"
EXACT = ("Where you need exact evidence (a file, a test result, a source, the candidate under "
         "review), read it again rather than relying on the condensed summary.")
# A task message above this many characters is not repeated whole in the
# card: it is kept, exact, in the call's scratch directory and named there.
CARD_TASK_CHARS = 60_000
CARD_TASK_FILE = "task-as-given.txt"


# What one call holds that must survive a compaction outside the run's state: the task
# exactly as first given, its role and whether it may write, how it may search, its
# connection, run, stage, the run it continues, and its scratch directory. Immutable.
@dataclass(frozen=True)
class CallPins:
    task: str
    role: str = ""
    writes: bool = False
    search: str = ""            # "" not allowed; else how
    connection: str = ""        # the connection's name and billing
    run_id: str = ""
    stage: str = ""
    continues: str = ""         # the run whose finished work this call goes on from
    scratch: Path | None = None


# Returns the card's CALL section: role and write permission, web search, connection,
# run and stage, and the run it continues.
def _pins_section(p: CallPins) -> str:
    rows = [f"- Role: {p.role or 'this call'}; "
            + ("it may change files in its workspace only; Haskap's protected files stay refused."
               if p.writes else "it reads only; it changes no file."),
            f"- Web search: {p.search or 'not allowed for this call'}.",
            f"- Connection: {p.connection or 'as before'}; nothing else is billed for this call."]
    if p.run_id or p.stage:
        rows.append(f"- Run {p.run_id or '(this run)'}" + (f", stage {p.stage}" if p.stage else "")
                    + ".")
    if p.continues:
        rows.append(f"- It continues {p.continues}: work recorded there as finished is not to be "
                    "done again.")
    return "CALL\n" + "\n".join(rows)


# Returns the card's task section: the task exactly as first given, or for a task over
# CARD_TASK_CHARS with a scratch directory, a pointer to the copy written there
# (CARD_TASK_FILE); when that write fails, the whole task.
# Side effects: may write the task file.
def _task_section(p: CallPins) -> str:
    task = p.task or ""
    if len(task) > CARD_TASK_CHARS and p.scratch is not None:
        path = Path(p.scratch) / CARD_TASK_FILE
        with contextlib.suppress(OSError):
            path.write_text(task, encoding="utf-8")
            return (f"THE TASK AS FIRST GIVEN\n{len(task):,} characters, too long to repeat here: "
                    f"it is in {path}, exactly as given. Read the parts you need from it.")
    return "THE TASK AS FIRST GIVEN (exact)\n" + task


# Builds what a call is given at its next turn after its runtime condensed it: the
# CALL section from pins, in a loop run (call, else ACTIVE) the brief built from the
# latest state, the task as first given, and EXACT (read exact evidence again; never a
# summary of evidence).
# Returns: {text, sha256, version, constraints}, or None with nothing to give.
def state_card(pins: CallPins | None = None, call: LoopCall | None = None) -> dict | None:
    call = call or ACTIVE.get()
    parts, version, constraints = [CARD_HEAD], 0, []
    if pins is not None:
        parts.append(_pins_section(pins))
    if call is not None:
        from harness.context import brief as briefs
        from harness.loop import state as st

        cur = st.latest(call.run_dir)
        if cur is not None:
            text, manifest = briefs.build(cur, call.assignment, agent=call.agent,
                                          role=getattr(call.role, "value", str(call.role)))
            parts.append(text)
            version = int(cur["version"])
            constraints = list(manifest.get("constraints") or [])
    if pins is not None and pins.task:
        parts.append(_task_section(pins))
    if len(parts) == 1:
        return None
    parts.append(EXACT)
    text = "\n\n".join(parts)
    return {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "version": version, "constraints": constraints}


# In a loop run (ACTIVE set): stores the card beside the briefs and records
# context_supplied (kind "reanchor"). Does nothing outside a loop run.
def record_state_card(card: dict, *, conversation_id: str = "") -> None:
    call = ACTIVE.get()
    if call is None:
        return
    from harness.context import brief as briefs
    from harness.record.events import ContextSupplied

    briefs.store(call.run_dir, card["text"])
    _record(call.audit, ContextSupplied(
        ticket_id=call.ticket_id, agent=call.agent, role=call.role,
        conversation_id=conversation_id, kind="reanchor",
        brief_sha256=hashlib.sha256(card["text"].encode()).hexdigest(),
        state_version=card["version"], included={"constraints": card["constraints"]},
        chars=len(card["text"])))


# ------------------------------------------------------------------ tool-call identity

# Haskap's own record of the tool calls it served for one call
# (conversations/<key>/tool_calls.jsonl): "started" before a tool runs, "finished" after
# it returned. Each line is flushed and fsynced, so a process killed during a tool
# leaves its "started". Thread-safe.
class ToolJournal:
    # Opens the journal at path (created on first write).
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    # Appends one record with its time, flushes and fsyncs it before returning.
    # Errors: OSError from writing.
    def _append(self, rec: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.time(), **rec}, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    # Appends a "started" record with the call id, tool and an excerpt of the arguments.
    def started(self, call_id: str, tool: str, arguments: dict) -> None:
        self._append({"state": "started", "call_id": call_id, "tool": tool,
                      "args": _excerpt(arguments)})

    # Appends a "finished" record with error and blocked flags and the first 300 characters
    # of the result.
    def finished(self, call_id: str, *, error: bool = False, blocked: bool = False,
                 result: str = "") -> None:
        self._append({"state": "finished", "call_id": call_id, "error": bool(error),
                      "blocked": bool(blocked), "result": (result or "")[:300]})


# Returns a journal's records; an unreadable file or line is skipped.
def read_journal(path: Path) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                rec = json.loads(line)
                if isinstance(rec, dict):
                    out.append(rec)
    return out


# Returns arguments as sorted JSON (str() when not serializable), cut to cap characters
# with an ellipsis.
def _excerpt(arguments: Any, cap: int = 160) -> str:
    try:
        text = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(arguments)
    return text if len(text) <= cap else text[:cap - 1] + "…"


# Finds the tool calls a stopped call left unanswered, as operation_ambiguous fields.
# "told_agent": the journal shows it started and not finished (effect unknown).
# "effect_found": the runtime reported it started, it matched a journalled call by tool
#   and arguments (or as the only open call of that tool) that finished.
# "effect_absent": the runtime reported it started and Haskap never began it.
# A runtime item whose id is the journal's own id is "effect_found" when the journal
# shows that call finished (its result never reached the runtime); one still open there
# is already reported as told_agent.
# Returns: the list, told_agent entries renamed to the runtime's id where matched.
def interrupted(journal: list[dict], started_items: list[dict] | None = None) -> list[dict]:
    began: dict[str, dict] = {}
    ended: dict[str, dict] = {}
    for r in journal:
        cid = str(r.get("call_id") or "")
        if r.get("state") == "started":
            began[cid] = r
        elif r.get("state") == "finished":
            ended[cid] = r
    out = []
    for cid, r in began.items():
        if cid not in ended:
            out.append({"kind": "tool_call", "tool_call_id": cid, "tool": str(r.get("tool") or ""),
                        "detail": str(r.get("args") or ""), "resolution": "told_agent"})
    seen = set(began)
    matched: set[str] = set()
    for it in started_items or []:
        cid = str(it.get("id") or "")
        if not cid:
            continue
        if cid in seen:
            if cid in ended:
                out.append({"kind": "tool_call", "tool_call_id": cid,
                            "tool": str(began[cid].get("tool") or it.get("tool") or ""),
                            "detail": str(began[cid].get("args") or ""),
                            "resolution": "effect_found"})
            continue
        # A runtime that names the call only in its own stream (the Kimi Code
        # CLI): matched to a journalled call by tool and arguments.
        args = _excerpt(it.get("arguments") or {})
        twin = next((b for b in began.values() if b.get("tool") == it.get("tool")
                     and b.get("args") == args), None)
        if twin is None:
            # Announced before its arguments were (the CLI's ``tool_call``
            # carries none yet): the journalled call of that tool with no end.
            open_ = [b for b in began.values() if b.get("tool") == it.get("tool")
                     and str(b.get("call_id")) not in ended
                     and str(b.get("call_id")) not in matched]
            twin = open_[0] if len(open_) == 1 else None
        if twin is not None:
            matched.add(str(twin.get("call_id")))
        if twin is not None:
            done = ended.get(str(twin.get("call_id")))
            for o in out:
                if o["tool_call_id"] == twin.get("call_id"):
                    o["tool_call_id"] = cid
            if done is not None:
                out.append({"kind": "tool_call", "tool_call_id": cid, "tool": str(it.get("tool")),
                            "detail": args, "resolution": "effect_found"})
            continue
        out.append({"kind": "tool_call", "tool_call_id": cid, "tool": str(it.get("tool") or ""),
                    "detail": args, "resolution": "effect_absent"})
    return out


# Returns the continuing turn's INTERRUPTED TOOL CALLS section naming each call and
# what to do about it, or "" when there are none.
def interrupted_note(calls: list[dict]) -> str:
    lines = []
    for c in calls:
        what = f"Tool call {c['tool_call_id']} ({c['tool']} {c['detail']})".replace(" )", ")")
        if c["resolution"] == "told_agent":
            lines.append(f"{what} was interrupted: whether it took effect is unknown. Check its "
                         "effect before repeating it.")
        elif c["resolution"] == "effect_found":
            lines.append(f"{what} finished before the stop; its result did not reach you. Its "
                         "effect is in place: do not run it again.")
        else:
            lines.append(f"{what} was never run.")
    return ("\n\nINTERRUPTED TOOL CALLS\n" + "\n".join(lines)) if lines else ""


# Returns an SDK conversation's actions without an observation (a run cut off while a
# tool ran), shaped as interrupted's told_agent entries; [] when the SDK cannot read
# the events.
def unmatched_actions(events: list) -> list[dict]:
    from openhands.sdk.conversation.state import ConversationState

    out = []
    with contextlib.suppress(Exception):
        for a in ConversationState.get_unmatched_actions(events):
            args = {}
            with contextlib.suppress(Exception):
                args = json.loads(a.tool_call.arguments)
            out.append({"kind": "tool_call", "tool_call_id": str(a.tool_call_id),
                        "tool": str(a.tool_name), "detail": _excerpt(args),
                        "resolution": "told_agent"})
    return out
