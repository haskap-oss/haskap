# tests/support/context_world.py
# Purpose: Writes a long-horizon loop run's records for the Context section, Activity and the Graph.
# Used by: tests/ui/test_context_ui.py, tests/ui/test_context_view.py, tests/ui/test_phone_layout.py,
#   tests/support/due_world.py, tests/support/milestone_final_world.py.
# The records are written by the harness's own writers (AuditLog.record with the declared loop
# and context events, harness.loop.state for the run-state versions, and the run definition
# through graph_world) and read by harness/ui/context_view.py.
# SIMULATED: no agent ran. Three milestones (add, list, search) with constraints C1 "no
# third-party dependencies" and C2 "storage stays JSON Lines"; M1 verified, M2 sent back once
# (a completion claim without evidence), the builder continued in a new session, its context
# condensed by Claude Code, a handoff to another model after a limit, a restored context and
# one interrupted tool call. No prompt, ticket or answer of any real run is here; FAKE_KEY is a
# made-up key shape for the redaction check.

from __future__ import annotations

import hashlib
import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.loop import state as loop_state
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import graph_world as gw

RUN = "run-ctx-long"
TICKET = "T-1"
FAKE_KEY = "sk-ant-api03-SIMULATEDnotarealkey000000"
REQUIREMENTS = {"AC1": "notes add stores a note", "AC2": "notes list shows every note",
                "AC3": "notes search finds notes by word"}
CONSTRAINTS = {"C1": "No third-party dependencies.", "C2": "Storage stays JSON Lines."}
# The long-horizon workflow's states as its approved plan declares them.
STATES = {
    "plan": {"action": "call", "agent": "builder", "schema": "MilestonesOut", "next": [{"else": "check_plan"}]},
    "check_plan": {"action": "check", "check": "milestone_coverage",
                   "next": [{"if": "verified", "to": "increment"}, {"if": "repairs_left", "to": "plan"},
                            {"else": "exhausted"}]},
    "increment": {"action": "build", "agent": "builder", "iteration": True, "next": [{"else": "verify"}]},
    "verify": {"action": "judge", "next": [{"if": "verified", "to": "checkpoint"},
                                           {"if": "repairs_left", "to": "repair"}, {"else": "diagnose"}]},
    "repair": {"action": "build", "agent": "builder", "next": [{"if": "bounds_left", "to": "verify"},
                                                               {"else": "exhausted"}]},
    "diagnose": {"action": "check", "check": "diagnose", "next": [{"if": "bounds_left", "to": "repair"},
                                                                  {"else": "exhausted"}]},
    "checkpoint": {"action": "check", "check": "milestone_checkpoint",
                   "next": [{"if": "milestones_left", "to": "increment"}, {"else": "final"}]},
    "final": {"action": "judge", "next": [{"if": "verified", "to": "done"}, {"else": "exhausted"}]},
    "done": {"action": "end", "outcome": "completed"},
    "exhausted": {"action": "end", "outcome": "resources_exhausted"}}
BRIEF_1 = ("GOAL\nA small notes command line (simulated).\n\nACCEPTED SCOPE\n"
           + "\n".join(f"{k}: {v}" for k, v in REQUIREMENTS.items())
           + "\n\nCONSTRAINTS\n" + "\n".join(f"{k}: {v}" for k, v in CONSTRAINTS.items())
           + "\nThese hold for the whole run. Haskap checks them.\n\nYOUR ASSIGNMENT\nMilestone M1.\n"
           + f"\nREFERENCES\nrec:state/v000001.json\n(simulated key for the redaction check: {FAKE_KEY})\n")
BRIEF_2 = BRIEF_1.replace("Milestone M1.", "Milestone M2. Verified so far: AC1 (Haskap's tests).")
BRIEF_3 = BRIEF_2.replace("Milestone M2.", "Milestone M2, repair: AC2 not verified.")


# The SHA-256 hex digest of `text` (UTF-8).
def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# The run definition: graph_world's team with a long-horizon plus independent-review stack.
def _definition() -> dict:
    d = gw.team(helpers={})
    d["stack"] = {"components": ["long-horizon", "independent-review"],
                  "plan": {"phases": [{"blueprint": "long-horizon", "sha256": "0" * 64,
                                       "consumes": {}, "loop": {"start": "plan", "states": STATES},
                                       "bounds": {"iterations": 6}}]},
                  "plan_sha256": ""}
    return d


# Writes the next run-state version (the first one when `prev` is None) and returns the latest.
# Inputs: verified maps requirement id to verifier; failed maps requirement id to finding id;
#   reason is the checkpoint reason written with the version.
# Returns: the latest state document read back by loop_state.latest.
# Side effects: writes a state version under run_dir.
def _state(run_dir: Path, *, milestone: str, state: str, iteration: int, verified: dict,
           failed: dict, findings: list, blockers: list, prev: dict | None, reason: str) -> dict:
    items = []
    for k, v in REQUIREMENTS.items():
        it = {"id": k, "text": v, "kind": "criterion", "required": True, "source": "ticket",
              "status": "open", "evidence": [], "attempts": 0, "repairs": 0, "last_finding": ""}
        if k in verified:
            it.update(status="verified", verified={"by": verified[k], "version": 1, "at": ""})
        if k in failed:
            it.update(status="failed", last_finding=failed[k])
        items.append(it)
    body = {"workflow": {"phases": ["long-horizon", "independent-review"], "phase": "long-horizon",
                         "state": state, "iteration": iteration, "milestone": milestone},
            "milestones": [{"id": "M1", "requirement_ids": ["AC1"],
                            "status": "verified" if "AC1" in verified else "open"},
                           {"id": "M2", "requirement_ids": ["AC2"], "status": "open"},
                           {"id": "M3", "requirement_ids": ["AC3"], "status": "open"}],
            "ledger": {"accepted_sha256": "a" * 64, "items": items, "findings": findings,
                       "next_actions": []},
            "blockers": blockers}
    if prev is None:
        doc = loop_state.initial(
            run_id=run_dir.name, root_run_id=run_dir.name,
            goal={"ticket_id": TICKET, "title": "A small notes command line (simulated)",
                  "ticket_sha256": "b" * 64, "summary": "Add, list and search notes, kept as JSON Lines."},
            scope={"accepted_sha256": "a" * 64, "requirements": list(REQUIREMENTS),
                   "approved_plan_sha256": "c" * 64},
            constraints=[{"id": k, "text": v, "source": "ticket", "check": "mechanical",
                          "since_version": 1} for k, v in CONSTRAINTS.items()],
            protected={"manifest_sha256": "d" * 64, "paths": []},
            permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
            workflow=body["workflow"], ledger=body["ledger"],
            bounds={"limits": {"iterations": 6, "requests": 600}, "used": {"iterations": iteration}})
        doc.update(milestones=body["milestones"], blockers=blockers)
    else:
        doc = loop_state.advance(prev, **body)
    loop_state.write(run_dir, doc, reason)
    return loop_state.latest(run_dir)


# Writes the long-horizon run described in the module comment under `root`.
# Inputs: running keeps the heartbeat fresh and leaves the run unended; otherwise the loop ends
#   as resources_exhausted with outcome escalated_round_cap and a run end. blocker puts an
#   environment blocker (B1) in the latest state.
# Returns: the run directory.
# Side effects: writes the audit log, state versions, brief files and the run definition.
def long_horizon_run(root: Path, run_id: str = RUN, *, running: bool = True,
                     blocker: bool = False) -> Path:
    c = gw.Clock(datetime.now(UTC) - timedelta(minutes=40))
    d = _definition()
    log, run_dir = gw._start(root, run_id, d, c)
    rec = log.record

    # Records event `e` with its timestamp set to `t` seconds on the run's clock.
    def at(t, e):
        rec(e.model_copy(update={"ts": c(t)}))
    at(0.3, gw._resolved(d))
    at(1, events.TicketValidated(ticket_id=TICKET))
    s = _state(run_dir, milestone="", state="plan", iteration=0, verified={}, failed={}, findings=[],
               blockers=[], prev=None, reason="start")
    at(2, events.LoopStarted(ticket_id=TICKET, blueprint="long-horizon", phase_index=0,
                             spec_sha256="e" * 64, bounds={"iterations": 6, "requests": 600,
                                                           "wall_seconds": 7200},
                             success=["all_required_verified"], scope_sha256="a" * 64,
                             state_version=1))
    at(2.1, events.StateCheckpoint(ticket_id=TICKET, version=1, sha256="0" * 64,
                                   path="state/v000001.json", reason="start"))
    at(3, events.ContextRestored(ticket_id=TICKET, origin_run_id="run-ctx-origin", state_version=1,
                                 validated=True, checks=[{"name": n, "ok": True, "detail": ""} for n in (
                                     "goal", "scope", "constraints", "pending", "artifacts")]))
    briefs = run_dir / "loop" / "briefs"
    briefs.mkdir(parents=True)
    for b in (BRIEF_1, BRIEF_2, BRIEF_3):
        (briefs / f"{sha(b)}.txt").write_text(b)
    at(4, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a"))
    inc = {"requirements": list(REQUIREMENTS), "constraints": list(CONSTRAINTS),
           "refs": ["rec:state/v000001.json"]}
    at(5, events.ContextSupplied(ticket_id=TICKET, agent="builder-a", role="builder",
                                 conversation_id="conv-1", kind="brief", brief_sha256=sha(BRIEF_1),
                                 state_version=1, included=inc, chars=len(BRIEF_1)))
    at(6, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=0, from_state="plan",
                              to_state="check_plan", guard="else", reason="milestones proposed",
                              state_version=2))
    at(7, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=1,
                              from_state="check_plan", to_state="increment", guard="verified",
                              reason="every requirement is in a milestone", state_version=3))
    at(300, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=1,
                                from_state="increment", to_state="verify", guard="else",
                                reason="milestone M1 built", state_version=4))
    at(320, events.LedgerVerified(ticket_id=TICKET, requirement_id="AC1", status="verified",
                                  by="haskap:tests", evidence=["rec:audit.jsonl#check_ended"],
                                  commit="1a2b3c4d5e6f7a8b9c0d", iteration=1, state_version=5))
    s = _state(run_dir, milestone="M1", state="checkpoint", iteration=1, verified={"AC1": "haskap:tests"},
               failed={}, findings=[], blockers=[], prev=s, reason="milestone")
    at(321, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=1,
                                from_state="verify", to_state="checkpoint", guard="verified",
                                reason="M1 verified", progress=["AC1 verified"], state_version=s["version"]))
    at(322, events.StateCheckpoint(ticket_id=TICKET, version=s["version"], sha256="0" * 64,
                                   path="state/v000002.json", reason="milestone"))
    at(323, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=2,
                                from_state="checkpoint", to_state="increment", guard="milestones_left",
                                reason="M2 and M3 left", state_version=s["version"]))
    s = _state(run_dir, milestone="M2", state="increment", iteration=2, verified={"AC1": "haskap:tests"},
               failed={}, findings=[], blockers=[], prev=s, reason="session_change")
    at(324, events.StateCheckpoint(ticket_id=TICKET, version=s["version"], sha256="0" * 64,
                                   path="state/v000003.json", reason="session_change", agent="builder-a",
                                   conversation_id="conv-1"))
    at(325, events.SessionContinued(ticket_id=TICKET, agent="builder-a", role="builder",
                                    from_conversation="conv-1", to_conversation="conv-2",
                                    reason="milestone", checkpoint_version=s["version"], validated=True,
                                    checks=[{"name": "constraints", "ok": True, "detail": ""}]))
    at(326, events.ContextSupplied(ticket_id=TICKET, agent="builder-a", role="builder",
                                   conversation_id="conv-2", kind="brief", brief_sha256=sha(BRIEF_2),
                                   state_version=s["version"],
                                   included={**inc, "refs": ["rec:state/v000003.json"]}, chars=len(BRIEF_2)))
    at(500, events.ContextCondensed(ticket_id=TICKET, agent="builder-a", role="builder",
                                    conversation_id="conv-2", runtime="claude-code", trigger="auto",
                                    pre_tokens=156000, observed_by="runtime_event"))
    at(501, events.ContextUsage(ticket_id=TICKET, agent="builder-a", role="builder",
                                conversation_id="conv-2", runtime="claude-code", measured_by="runtime",
                                last_input_tokens=84120, context_window=200000, window_source="runtime",
                                supplied_chars=len(BRIEF_2), compactions=1))
    at(600, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=2,
                                from_state="increment", to_state="verify", guard="else",
                                reason="milestone M2 built", state_version=s["version"]))
    at(620, events.LedgerVerified(ticket_id=TICKET, requirement_id="AC2", status="failed",
                                  by="haskap:tests", evidence=["rec:audit.jsonl#check_ended"],
                                  commit="2b3c4d5e6f7a8b9c0d1e", iteration=2, state_version=s["version"]))
    finding = {"id": "F1", "detector": "premature_completion", "requirement_ids": ["AC2"],
               "detail": "Not verified: AC2 (failing test tests/test_notes.py::test_list on commit 2b3c4d5e6f)",
               "refs": [], "blocking": True, "open": True, "iteration": 2, "version": 5}
    at(621, events.LedgerFinding(ticket_id=TICKET, finding_id="F1", detector="premature_completion",
                                 requirement_ids=["AC2"], detail=finding["detail"], blocking=True,
                                 agent="builder-a", iteration=2))
    blockers = [{"id": "B1", "cause": "environment", "detail": "module pytest_timeout not installed",
                 "since_version": 5, "refs": []}] if blocker else []
    s = _state(run_dir, milestone="M2", state="repair", iteration=2, verified={"AC1": "haskap:tests"},
               failed={"AC2": "F1"}, findings=[finding], blockers=blockers, prev=s, reason="transition")
    at(622, events.RepairRequested(ticket_id=TICKET, iteration=2, attempt=1, requirement_ids=["AC2"],
                                   finding_ids=["F1"], agent="builder-a"))
    at(623, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=2, from_state="verify",
                                to_state="repair", guard="repairs_left", reason="AC2 is not met",
                                state_version=s["version"]))
    at(700, events.ChainTransition(
        agent_id="builder-a", profile="lead-builder", role="builder", stage="build", from_index=0,
        from_route="claude-code", from_model=gw.CLAUDE["model"], to_index=1, to_route="openai",
        to_model=gw.SOL["model"], outcome="switched",
        cause={"class": "limit", "kind": "usage_limit", "code": "", "label": "usage limit reached",
               "detail": "simulated limit"}, constraints={}))
    at(701, events.StateCheckpoint(ticket_id=TICKET, version=s["version"], sha256="0" * 64,
                                   path="state/v000004.json", reason="before_handoff", agent="builder-a",
                                   conversation_id="conv-2"))
    at(702, events.HandoffSupplied(ticket_id=TICKET, agent="builder-a", role="builder",
                                   from_model=gw.CLAUDE["model"], from_route="claude-code",
                                   to_model=gw.SOL["model"], to_route="openai", brief_sha256=sha(BRIEF_3),
                                   state_version=s["version"], conversation_id="conv-3", validated=True,
                                   checks=[{"name": "constraints", "ok": True, "detail": ""}]))
    at(703, events.ContextSupplied(ticket_id=TICKET, agent="builder-a", role="builder",
                                   conversation_id="conv-3", kind="handoff", brief_sha256=sha(BRIEF_3),
                                   state_version=s["version"], included=inc, chars=len(BRIEF_3)))
    at(704, events.OperationAmbiguous(ticket_id=TICKET, kind="tool_call", tool_call_id="toolu_01",
                                      tool="terminal", detail="pytest -x", resolution="told_agent",
                                      agent="builder-a"))
    # The test engineer: an estimate only; the security reviewer: nothing reported.
    at(710, events.ContextSupplied(ticket_id=TICKET, agent="test-engineer", role="test_engineer",
                                   conversation_id="conv-te", kind="brief", brief_sha256=sha(BRIEF_1),
                                   state_version=s["version"], included=inc, chars=48000))
    at(711, events.ContextUsage(ticket_id=TICKET, agent="test-engineer", role="test_engineer",
                                conversation_id="conv-te", runtime="kimi-code", measured_by="estimate",
                                last_input_tokens=None, context_window=None, window_source="none",
                                supplied_chars=48000))
    at(712, events.ContextUsage(ticket_id=TICKET, agent="security-reviewer", role="security_reviewer",
                                conversation_id="conv-sr", runtime="codex", measured_by="unavailable",
                                last_input_tokens=None, context_window=None, window_source="none",
                                supplied_chars=0))
    if running:
        gw.beat(run_dir)
        return run_dir
    at(900, events.LoopDecision(ticket_id=TICKET, blueprint="long-horizon", iteration=6, from_state="repair",
                                to_state="exhausted", guard="else", reason="no iterations left",
                                state_version=s["version"]))
    at(901, events.LoopOutcome(ticket_id=TICKET, blueprint="long-horizon", kind="resources_exhausted",
                               status="escalated_round_cap", detail="the iterations bound was reached with "
                               "M2 and M3 unverified", iterations=6,
                               best={"candidate_id": "candidate-a", "commit": "1a2b3c4d5e"},
                               state_version=s["version"]))
    at(902, af.outcome("escalated_round_cap"))
    at(903, af.run_end())
    return run_dir


# Writes a finished run with two baseline and three candidate measurements, for Activity's grouping.
# Returns: the run directory.
def measurements(root: Path, run_id: str = "run-ctx-measure") -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, gw.team(helpers={}), c)
    for i, (purpose, cid, secs) in enumerate((("baseline", "", 0.0611), ("baseline", "", 0.0613),
                                              ("candidate", "b-r2", 0.0121), ("candidate", "b-r2", 0.0125),
                                              ("candidate", "b-r2", 0.0117))):
        log.record(events.Measurement(ticket_id=TICKET, measurement_id=f"m{i + 1}", purpose=purpose,
                                      candidate_id=cid, commit="3c" * 20, command_id="bench",
                                      protected_sha256="f" * 64, seed=i, env_sha256="9" * 64,
                                      metrics={"seconds": secs, "correct": 1.0}, exit_code=0, seconds=1.0,
                                      raw_ref=f"rec:loop/measurements/m{i + 1}/", ts=c(10 + i)))
    log.record(af.outcome("report_ready").model_copy(update={"ts": c(30)}))
    log.record(af.run_end().model_copy(update={"ts": c(31)}))
    return run_dir


# Writes a computational-research loop that walked part of the catalogue's state machine
# and ended with a valid negative result (for the strip's plain words and its one line).
# Returns: the run directory.
def science_run(root: Path, run_id: str = "run-ctx-science") -> Path:
    from harness.workflow import blueprints as bp

    c = gw.Clock(datetime.now(UTC) - timedelta(minutes=20))
    d = gw.team(helpers={})
    spec = bp.blueprint("computational-research").loop.model_dump(mode="json", by_alias=True)
    d["stack"] = {"components": ["computational-research"], "plan_sha256": "",
                  "plan": {"phases": [{"blueprint": "computational-research", "sha256": "0" * 64,
                                       "consumes": {}, "loop": spec, "bounds": {}}]}}
    log, run_dir = gw._start(root, run_id, d, c)
    log.record(events.LoopStarted(ticket_id=TICKET, blueprint="computational-research", spec_sha256="e" * 64,
                                  scope_sha256="a" * 64, state_version=1, ts=c(1)))
    path = ["design", "critique", "freeze", "baseline", "experiment", "analyse", "analysis_run",
            "labels", "replicate", "interpret", "rule_check", "claims_check", "write", "negative"]
    path = [s for s in path if s in spec["states"]]
    for i, (a, b) in enumerate(itertools.pairwise(path)):
        log.record(events.LoopDecision(ticket_id=TICKET, blueprint="computational-research", iteration=1,
                                       from_state=a, to_state=b, guard="else", reason=f"{a} -> {b}: verified",
                                       state_version=2 + i, ts=c(10 + i)))
    log.record(events.LoopOutcome(ticket_id=TICKET, blueprint="computational-research", kind="negative_result",
                                  status="report_ready", detail="H1 not supported (simulated)", iterations=1,
                                  state_version=20, ts=c(60)))
    log.record(af.outcome("report_ready").model_copy(update={"ts": c(61)}))
    log.record(af.run_end().model_copy(update={"ts": c(62)}))
    return run_dir
