# tests/support/graph_world.py
# Purpose: Run records for the Graph view (harness/ui/run_graph.py, harness/ui/page/graph.js), and the team the other worlds share.
# Used by: scripts/demo_walkthrough.py, tests/support/context_world.py, tests/support/exec_world.py,
#   tests/support/due_world.py, tests/ui/test_run_graph.py and 24 other test modules.
# Written by the harness's own writers (AuditLog.record with the declared event classes, TraceLog
# for spans, workflow.save for the definition). Every one is SIMULATED: no agent ran. The shapes
# are the ones real runs write (the event names, fields and their order follow a live run's
# records and the delegation tree's), with synthetic content: no prompt, ticket or answer of any
# real run is here.
# * `failed_run`: research on the Kimi Platform API, then the test engineer refused on Kimi Code
#   (the plan lacks the model), handed to the GLM Coding Plan by its chain, and stopped at its
#   request bound: `paused=True` records the run pausing with its work saved (the current
#   behaviour), `paused=False` a harness fault (the failure recorded with no stage).
# * `busy_run`: a run that resumes an interrupted one (`origin_run`): the research reused,
#   acceptance tests written, round 1 built, reviewed by two reviewers (one blocks) and sent back
#   by the coordinator; in round 2 the lead builder is working with three helpers working at once,
#   one of which has a helper of its own queued. Live while `beat` keeps its heartbeat fresh.
# * `finish_helper` and `more_help`: one more record for `busy_run`, as the next poll finds it.
# * `completed_run` and `reviewed_once_run`: a run waiting for approval, and one that reached its
#   round limit.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.record.observability import Span, TraceLog
from harness.workflow import definition as wf
from tests.support import audit_fixture as af

CLAUDE = {"model": "anthropic/claude-opus-5-5", "route": "claude-code"}
SOL = {"model": "openai/gpt-6.1-sol", "route": "openai"}
ASTRA = {"model": "openai/gpt-6-astra", "route": "chatgpt"}
KIMI_K3 = {"model": "kimi/kimi-k3", "route": "kimi"}
KIMI_FAST = {"model": "kimi-code/kimi-for-coding-highspeed", "route": "kimi-code"}
KIMI_CODE = {"model": "kimi-code/k3", "route": "kimi-code"}
GLM_FLASH = {"model": "glm-coding/glm-5.3-flash", "route": "glm-coding"}
GLM = {"model": "glm-coding/glm-5.3", "route": "glm-coding"}
BUILDER_ID = "builder-anthropic"           # what builder-a on Claude compiles to (workflow.agents)


# A live run's team as blueprints: tests first, a Lead Builder, review.
STACK = ["prepare", "test-design", "implement-delegated", "independent-review"]


# A saved version 4 definition: the blueprint stack STACK, its steps, its slots, and each agent's
# chain, with `helpers` (default: two builder helpers and a nested checker) and `max_rounds`.
def team(*, helpers: dict | None = None, max_rounds: int = 3) -> dict:
    agents = {
        "research": {"profile": "research", "parent": None, "edited": False, "chain": [KIMI_K3, CLAUDE]},
        "test-engineer": {"profile": "test-engineer", "parent": None, "edited": False,
                          "chain": [KIMI_FAST, GLM_FLASH]},
        "builder-a": {"profile": "lead-builder", "parent": None, "edited": False, "chain": [CLAUDE, SOL]},
        "security-reviewer": {"profile": "reviewer-security", "parent": None, "edited": True,
                              "chain": [KIMI_CODE, GLM, ASTRA]},
        "design-reviewer": {"profile": "reviewer-architecture", "parent": None, "edited": False,
                            "chain": [SOL, CLAUDE]},
        "coordinator": {"profile": "coordinator", "parent": None, "edited": False, "chain": [CLAUDE, ASTRA]},
        "dependency-check": {"profile": "dependency-check", "parent": None, "edited": False,
                             "chain": [CLAUDE]},
        "escalation": {"profile": "escalation", "parent": None, "edited": False,
                       "chain": [{"model": "anthropic/claude-sonnet-5-5", "route": "claude-code"}]},
    }
    agents.update(helpers if helpers is not None else {
        "builder-a--builder-helper": {"profile": "builder-helper", "parent": "builder-a", "edited": False,
                                      "chain": [GLM_FLASH, KIMI_CODE]},
        "builder-a--research-helper": {"profile": "research-helper", "parent": "builder-a",
                                       "edited": False, "chain": [KIMI_CODE, SOL]},
        "builder-a--builder-helper--checker": {"profile": "research-helper",
                                               "parent": "builder-a--builder-helper",
                                               "edited": True, "chain": [GLM_FLASH]},
    })
    steps = [{k: v for k, v in s.items() if k != "label"} for s in wf.STEPS]
    at = next(i for i, s in enumerate(steps) if s["id"] == "rounds")
    steps.insert(at, {"id": "test_design", "kind": "agent", "after": ["compare"], "slot": "test-engineer"})
    steps[at + 1] = {**steps[at + 1], "after": ["test_design"]}
    slots = [
        {"id": "research", "role": "rnd_compare", "class": "Plan", "part": "required", "profile": "research@2"},
        {"id": "test-engineer", "role": "test_engineer", "class": "Test", "part": "required",
         "profile": "test-engineer@1"},
        {"id": "builder-a", "role": "builder", "class": "Build", "part": "required", "profile": "lead-builder@1",
         "variant_of": "builder@1"},
        {"id": "security-reviewer", "role": "security_reviewer", "class": "Inspect", "part": "required",
         "profile": "reviewer-security@1"},
        {"id": "design-reviewer", "role": "architecture_reviewer", "class": "Inspect", "part": "required",
         "profile": "reviewer-architecture@1"},
        {"id": "coordinator", "role": "synthesizer", "class": "Decide", "part": "required",
         "profile": "coordinator@1"},
        {"id": "dependency-check", "role": "dependency_check", "class": "Inspect", "part": "conditional",
         "profile": "dependency-check@1"},
        {"id": "escalation", "role": "escalation", "class": "Decide", "part": "conditional",
         "profile": "escalation@1"},
    ]
    return {"id": "coding/pipeline", "version": 4, "mode": "balanced",
            "workflow": {"id": "stack", "version": 1, "kind": "build"},
            "parameters": {"stack": list(STACK), "agents": agents, "builders": 1,
                           "max_rounds": max_rounds,
                           "delegation": {"enabled": True, "max_children": 4, "max_depth": 2,
                                          "concurrency": 3, "subscription_concurrency": 3},
                           "variants": {"builder": "lead-builder"}, "run_usd": 40,
                           "on_threshold": "checkpoint", "reserve_pct": 10},
            "steps": steps, "slots": slots, "completion": wf.COMPLETION, "stop": wf.STOP}


# Event times from a fixed start, so elapsed times read as a real run's.
class Clock:
    # Keeps the start time.
    def __init__(self, start: datetime) -> None:
        self.start = start

    # The time `seconds` after the start.
    def __call__(self, seconds: float) -> datetime:
        return self.start + timedelta(seconds=seconds)


# The resolved_routes event for every agent's chain in `definition`.
def _resolved(definition: dict) -> events.ResolvedRoutes:
    rows = []
    for aid, a in definition["parameters"]["agents"].items():
        for i, e in enumerate(a["chain"]):
            rows.append({"slot": aid, "agent": aid, "role": aid, "model": e["model"], "route": e["route"],
                         "position": "primary" if i == 0 else f"backup {i}", "begins": i == 0,
                         "state": "Available", "reason": "", "checks": []})
    return events.ResolvedRoutes(routes=rows)


# Writes span rows through the hash-chained trace writer, with sequential span ids.
def _spans(run_dir: Path, rows: list[dict]) -> None:
    log = TraceLog(run_dir.parent, run_dir.name)
    for i, r in enumerate(rows):
        log.append(Span(**{"run_id": run_dir.name, "span_id": f"{i:016x}", **r}))


# Saves the definition and records run_start (with `kw`) at the clock's start.
# Returns: (audit log, run directory).
def _start(root: Path, run_id: str, definition: dict, clock: Clock, **kw) -> tuple[AuditLog, Path]:
    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    sha = wf.save(run_dir, definition)
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective="Produce realistic defects for CAD files (simulated)",
                            workflow_sha256=sha, ts=clock(0), **kw))
    return log, run_dir


# Writes the failed run described in the module comment.
# Returns: the run directory.
def failed_run(root: Path, run_id: str = "run-graph-failed", *, paused: bool = True) -> Path:
    c = Clock(datetime(2026, 10, 11, 10, 2, 2, tzinfo=UTC))
    d = team()
    log, run_dir = _start(root, run_id, d, c)
    log.record(_resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    # Research on the Kimi Platform API (a paid route), three web searches.
    log.record(events.CallDispatched(call_id="call-r1", stage="compare", role="rnd_compare",
                                     model=KIMI_K3["model"], route="kimi", agent_id="research",
                                     entry_index=0, ceiling_usd=1.5, overshoot_usd=0.0,
                                     hold_usd=0.58, basis="ceiling", ts=c(1.1)))
    log.record(af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                               round=None, ts=c(1.2)))
    log.record(events.CallCharged(call_id="call-r1", stage="compare", role="rnd_compare",
                                  calculated_usd=0.15, tokens=12000, requests=4, outcome="ok", ts=c(453)))
    log.record(af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                             round=None, ts=c(453.1)))
    log.record(events.Approaches(ticket_id="T-1", offered=["A1"], ts=c(453.2), approaches=[
        {"id": f"A{i}", "overview": "simulated", "tradeoffs": "", "risks": ""} for i in (1, 2, 3)]))
    # The test engineer: refused on Kimi Code, handed to the GLM Coding Plan.
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None,
                               builder_id=None, round=None, ts=c(453.3)))
    log.record(events.PlanCall(call_id="plan-te0", stage="test_design", role="test_engineer",
                               model=KIMI_FAST["model"], provider="kimi-code", outcome="error",
                               requests=2, tool_calls=0, failure="model_unsupported",
                               route="kimi-code", agent_id="test-engineer", entry_index=0, ts=c(458)))
    log.record(af.role_ended(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                             round=None, outcome="error",
                             detail="model_unsupported: this plan has no access to this model (simulated)",
                             ts=c(458.1)))
    log.record(events.ChainTransition(
        agent_id="test-engineer", profile="test-engineer", role="test_engineer", stage="test_design",
        from_index=0, from_route="kimi-code", from_model=KIMI_FAST["model"], to_index=1,
        to_route="glm-coding", to_model=GLM_FLASH["model"], outcome="switched",
        cause={"class": "unavailable", "kind": "model_unsupported", "code": "kimi_plan_access",
               "label": "model not available here", "detail": "simulated refusal"},
        constraints={}, ts=c(458.2)))
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None,
                               builder_id=None, round=None, ts=c(458.3)))
    _spans(run_dir, [{"stage": "test_design", "role": "test_engineer", "tool_name": "terminal",
                      "ts": c(470 + 15 * i).isoformat(), "tool_input": {"command": "true"}}
                     for i in range(43)])
    log.record(events.PlanCall(call_id="plan-te1", stage="test_design", role="test_engineer",
                               model=GLM_FLASH["model"], provider="glm-coding", outcome="error",
                               requests=40, tool_calls=43, failure="request_bound",
                               route="glm-coding", agent_id="test-engineer", entry_index=1, ts=c(1193)))
    log.record(af.role_ended(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                             round=None, outcome="error",
                             detail="stopped at the request bound: Reached maximum number of turns (40)",
                             ts=c(1193.1)))
    if paused:
        log.record(events.RunFailed(stage="test_design", outcome="request_bound",
                                    detail="Reached maximum number of turns (40)", ts=c(1193.2)))
    else:
        log.record(events.RunFailed(stage=None, outcome="error",
                                    detail="Reached maximum number of turns (40)", ts=c(1193.2)))
    log.record(af.run_end().model_copy(update={"ts": c(1193.3)}))
    return run_dir


# The run busy_run resumes: interrupted while its builder worked.
# Returns: the run directory.
def origin_run(root: Path, run_id: str = "run-graph-origin") -> Path:
    c = Clock(datetime.now(UTC) - timedelta(minutes=60))
    d = team()
    log, run_dir = _start(root, run_id, d, c)
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                               round=None, ts=c(2)))
    log.record(af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                             round=None, ts=c(240)))
    log.record(af.round_start(1).model_copy(update={"ts": c(300)}))
    log.record(af.role_started(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(301)))
    log.record(af.outcome("interrupted").model_copy(update={"ts": c(600)}))
    log.record(events.RunInterrupted(ts=c(600.1)))
    log.record(af.run_end().model_copy(update={"ts": c(600.2)}))
    return run_dir


# Writes the heartbeat a running run's process keeps fresh, dated now.
def beat(run_dir: Path) -> None:
    now = datetime.now(UTC).isoformat()
    (Path(run_dir) / "heartbeat.json").write_text(json.dumps(
        {"run_id": Path(run_dir).name, "pid": 0, "ended": False, "started": now, "ts": now}))


HELPERS = (("d1", "builder-a--builder-helper", GLM_FLASH, "Write the defect generators for holes"),
           ("d2", "builder-a--research-helper", KIMI_CODE, "Find which STEP entities the zips use"),
           ("d3", "builder-a--builder-helper", SOL, "Write the tests for the defect catalogue"))


# Writes the busy run described in the module comment, with a fresh heartbeat.
# Returns: the run directory.
def busy_run(root: Path, run_id: str = "run-graph-busy", origin: str = "run-graph-origin") -> Path:
    c = Clock(datetime.now(UTC) - timedelta(minutes=24))
    d = team()
    log, run_dir = _start(root, run_id, d, c, resumed_from=origin)
    log.record(events.RunResumed(resumed_from=origin, conversations="copied",
                                 detail="took over from the interrupted run (simulated)", ts=c(0.1)))
    log.record(_resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                               round=None, ts=c(1.5)))
    log.record(af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None,
                             round=None, outcome="replayed", ts=c(1.6)))
    log.record(events.Approaches(ticket_id="T-1", offered=["A1"], ts=c(1.7), approaches=[
        {"id": f"A{i}", "overview": "simulated", "tradeoffs": "", "risks": ""} for i in (1, 2, 3)]))
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None,
                               builder_id=None, round=None, ts=c(2)))
    log.record(events.PlanCall(call_id="plan-te", stage="test_design", role="test_engineer",
                               model=GLM_FLASH["model"], provider="glm-coding", outcome="ok", requests=9,
                               tool_calls=7, route="glm-coding", agent_id="test-engineer", entry_index=1,
                               ts=c(180)))
    log.record(af.role_ended(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                             round=None, ts=c(180.1)))
    log.record(events.AcceptanceTests(ticket_id="T-1", commit="0" * 40, files=["tests/test_defects.py"],
                                      tests=[{"id": f"t{i}"} for i in range(3)], untestable=[],
                                      base_results={}, ts=c(181)))
    # Round 1: built, reviewed (one block), sent back by the coordinator.
    log.record(af.round_start(1).model_copy(update={"ts": c(182)}))
    log.record(af.role_started(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(183)))
    log.record(events.PlanCall(call_id="plan-b1", stage="build", role="builder", model=CLAUDE["model"],
                               provider="claude-code", outcome="ok", requests=31, tool_calls=26,
                               route="claude-code", agent_id="builder-a", entry_index=0,
                               builder_id=BUILDER_ID, candidate_id="candidate-a", round=1, ticket_id="T-1",
                               ts=c(600)))
    log.record(af.role_ended(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(600.1)))
    log.record(af.build(builder_id=BUILDER_ID, candidate_id="candidate-a", model=CLAUDE["model"],
                        family="anthropic", tests_passed=False, ts=c(601)))
    log.record(events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a",
                                   builder_id=BUILDER_ID, ts=c(601.5)))
    log.record(events.CheckEnded(check="tests", outcome="failed", duration_ms=21000, detail="2 failed",
                                 ticket_id="T-1", round=1, candidate_id="candidate-a",
                                 builder_id=BUILDER_ID, ts=c(622)))
    for role, verdict, model, t in (("security_reviewer", "block", GLM, 623),
                                    ("architecture_reviewer", "pass", SOL, 624)):
        log.record(af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                   ts=c(t)))
        log.record(af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                 ts=c(t + 200)))
        log.record(af.verdict(role=role, verdict=verdict, model=model["model"], family="x", ts=c(t + 201)))
    log.record(af.role_started(stage="synthesize", role="synthesizer", builder_id=None, ts=c(830)))
    log.record(af.role_ended(stage="synthesize", role="synthesizer", builder_id=None, ts=c(900)))
    log.record(events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=["b1"],
                                rationale="simulated",
                                ts=c(901)))
    # Round 2: the lead builder at work, three helpers at once, one of them with a helper queued.
    log.record(af.round_start(2).model_copy(update={"ts": c(902)}))
    log.record(af.role_started(builder_id=BUILDER_ID, candidate_id="candidate-a2", round=2, ts=c(903)))
    for i, (nid, agent, entry, task) in enumerate(HELPERS):
        t = 960 + i * 20
        log.record(events.DelegationRequested(node_id=nid, parent=BUILDER_ID, parent_role="builder", depth=1,
                                              task=f"{task} [helper {agent}] (simulated)", agent=agent,
                                              round=2, ticket_id="T-1", ts=c(t)))
        log.record(events.DelegationAdmitted(node_id=nid, permissions="builder", model=entry["model"],
                                             route=entry["route"], parent=BUILDER_ID, parent_role="builder",
                                             depth=1, round=2, agent=agent, builder_id=f"{BUILDER_ID}.{nid}",
                                             ts=c(t + 1)))
        log.record(events.DelegationRouted(node_id=nid, route=entry["route"], model=entry["model"],
                                           agent=agent, builder_id=f"{BUILDER_ID}.{nid}", reason="primary",
                                           ts=c(t + 1.5)))
        log.record(events.RoleStarted(stage="build", role="helper", ticket_id="T-1",
                                      builder_id=f"{BUILDER_ID}.{nid}", round=2, ts=c(t + 2)))
    # The first helper asks one of its own, which waits its turn.
    log.record(events.DelegationRequested(node_id="d4", parent=f"{BUILDER_ID}.d1", parent_role="helper",
                                          depth=2, task="Check the hole generator on one part (simulated)",
                                          agent="builder-a--builder-helper--checker", parent_node="d1",
                                          round=2, ticket_id="T-1", ts=c(1100)))
    tools = []
    for i, (nid, _a, _e, _t) in enumerate(HELPERS):
        tools += [{"stage": "build", "role": "helper", "builder_id": f"{BUILDER_ID}.{nid}", "round": 2,
                   "tool_name": "terminal", "ts": c(970 + i * 20 + 9 * k).isoformat(),
                   "tool_input": {"command": "true"}} for k in range(4 + 3 * i)]
    tools += [{"stage": "build", "role": "builder", "builder_id": BUILDER_ID, "candidate_id": "candidate-a2",
               "round": 2, "tool_name": "file_editor", "ts": c(920 + 5 * k).isoformat()} for k in range(6)]
    _spans(run_dir, tools)
    beat(run_dir)
    return run_dir


# Records the next event a poll finds (helper `nid` finished) and refreshes the heartbeat.
def finish_helper(run_dir: Path, nid: str = "d2") -> None:
    log = AuditLog(Path(run_dir).parent, Path(run_dir).name)
    log.record(events.DelegationFinished(node_id=nid, outcome="done",
                                         summary="Listed the entities the parts use (simulated)"))
    beat(run_dir)


# Records the run's ending as the run writes it (waiting for the person's approval, then
# run_end) and marks its heartbeat ended.
def end_run(run_dir: Path) -> None:
    log = AuditLog(Path(run_dir).parent, Path(run_dir).name)
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    beat = json.loads((Path(run_dir) / "heartbeat.json").read_text())
    (Path(run_dir) / "heartbeat.json").write_text(json.dumps(dict(beat, ended=True)))


# A run that finished: every agent did its part, the final checks passed, and it waits for the
# person's approval (its integrity validation written).
# Returns: the run directory.
def completed_run(root: Path, run_id: str = "run-graph-done") -> Path:
    c = Clock(datetime(2026, 10, 10, 9, 0, 0, tzinfo=UTC))
    d = team()
    log, run_dir = _start(root, run_id, d, c)
    log.record(_resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    for t, (stage, role, entry, agent) in enumerate((("compare", "rnd_compare", KIMI_K3, "research"),
                                                     ("test_design", "test_engineer", GLM_FLASH,
                                                      "test-engineer"))):
        log.record(af.role_started(stage=stage, role=role, ticket_id=None, builder_id=None, round=None,
                                   ts=c(2 + t * 200)))
        log.record(events.PlanCall(call_id=f"plan-{t}", stage=stage, role=role, model=entry["model"],
                                   provider=entry["route"], outcome="ok", requests=5, tool_calls=3,
                                   route=entry["route"], agent_id=agent, ts=c(150 + t * 200)))
        log.record(af.role_ended(stage=stage, role=role, ticket_id=None, builder_id=None, round=None,
                                 ts=c(151 + t * 200)))
    # The working copy the round builds in: its base is part of the candidate's identity.
    copy = Path(root) / "copies" / "widgets"
    copy.mkdir(parents=True, exist_ok=True)
    log.record(events.WorkingCopy(path=str(copy), origin="", base_sha="b" * 40, reused=False,
                                  ts=c(399)))
    log.record(af.round_start(1).model_copy(update={"ts": c(400)}))
    log.record(af.role_started(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(401)))
    log.record(af.role_ended(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(700)))
    log.record(af.build(builder_id=BUILDER_ID, candidate_id="candidate-a", model=CLAUDE["model"],
                        family="anthropic", ts=c(701)))
    log.record(events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a",
                                   builder_id=BUILDER_ID, ts=c(702)))
    log.record(events.CheckEnded(check="tests", outcome="passed", duration_ms=9000, detail="ok",
                                 ticket_id="T-1", round=1, candidate_id="candidate-a",
                                 builder_id=BUILDER_ID, ts=c(711)))
    for role, model, t in (("security_reviewer", GLM, 712), ("architecture_reviewer", SOL, 713)):
        # The reviewer's snapshot of the build's commit and tree, which name the candidate the
        # gate judged (harness.record.taken_up_candidate.judged).
        log.record(events.ScrubVerified(ticket_id="T-1", round=1, candidate_id="candidate-a",
                                        role=role, files_scrubbed=1, tokens_checked=0,
                                        verified=True, paths_in_scope=1, paths_out_of_scope=0,
                                        commit="c" * 40, tree="d" * 40, ts=c(t)))
        log.record(af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                   ts=c(t)))
        log.record(af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                 ts=c(t + 150)))
        log.record(af.verdict(role=role, verdict="pass", model=model["model"], family="x", ts=c(t + 151)))
    log.record(af.role_started(stage="synthesize", role="synthesizer", builder_id=None, ts=c(870)))
    log.record(af.role_ended(stage="synthesize", role="synthesizer", builder_id=None, ts=c(900)))
    log.record(events.Synthesis(ticket_id="T-1", round=1, action="select", branches=["b1"],
                                rationale="simulated", ts=c(901)))
    log.record(events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                           failures=["human_approval"], findings=[], ts=c(902)))
    log.record(af.outcome("awaiting_approval").model_copy(update={"ts": c(903)}))
    log.record(af.run_end().model_copy(update={"ts": c(904)}))
    af.validated(run_dir)                  # the post-run validation, as the run writes it
    return run_dir


# Records the lead asking for one more helper (its cluster grows by a row) and refreshes the
# heartbeat.
def more_help(run_dir: Path, nid: str = "d5") -> None:
    log = AuditLog(Path(run_dir).parent, Path(run_dir).name)
    agent = "builder-a--research-helper"
    log.record(events.DelegationRequested(node_id=nid, parent=BUILDER_ID, parent_role="builder", depth=1,
                                          task=f"Check the tolerances [helper {agent}] (simulated)",
                                          agent=agent, round=2, ticket_id="T-1"))
    log.record(events.DelegationAdmitted(node_id=nid, permissions="builder", model=SOL["model"],
                                         route=SOL["route"], parent=BUILDER_ID, parent_role="builder",
                                         depth=1, round=2, agent=agent, builder_id=f"{BUILDER_ID}.{nid}"))
    log.record(events.RoleStarted(stage="build", role="helper", ticket_id="T-1",
                                  builder_id=f"{BUILDER_ID}.{nid}", round=2))
    beat(run_dir)


# The shape of a live run: tests first, one round built and documented, its tests failing, the
# security reviewer's first answer not accepted (review_invalid, retried) and both reviewers
# blocking, the coordinator deciding, the round limit reached and the escalation summary written;
# the final checks and approval never reached. SIMULATED.
# Inputs: definition is the plan the compiler makes for test design, implementation and independent
#   review (tests/planning/test_blueprints._definition), else one written here in its shape.
# Returns: the run directory.
def reviewed_once_run(root: Path, run_id: str = "run-graph-reviewed", *,
                      definition: dict | None = None) -> Path:
    c = Clock(datetime(2026, 10, 17, 15, 53, 0, tzinfo=UTC))
    if definition is not None:
        log, run_dir = _start(root, run_id, definition, c)
        return _reviewed_once(log, run_dir, c, definition)
    d = team(helpers={}, max_rounds=1)
    # A live team's plan: tests first, a builder and the Documentation role
    # in each round, then the reviews; no research.
    agents = d["parameters"]["agents"]
    agents.pop("research")
    agents["builder-a"]["profile"] = "builder"
    agents["documentation"] = {"profile": "documentation", "parent": None, "edited": False,
                               "chain": [CLAUDE]}
    d["parameters"].update(stack=["test-design", "implement", "independent-review"], variants={})
    d["slots"] = [s for s in d["slots"] if s["id"] != "research"]
    next(s for s in d["slots"] if s["id"] == "builder-a").update(profile="builder@1")
    next(s for s in d["slots"] if s["id"] == "builder-a").pop("variant_of", None)
    d["slots"].insert(2, {"id": "documentation", "role": "documentation", "class": "Build",
                          "part": "conditional", "profile": "documentation@1"})
    d["steps"] = [
        {"id": "ticket", "kind": "check", "after": []},
        {"id": "test_design", "kind": "agent", "after": ["ticket"], "slot": "test-engineer"},
        {"id": "rounds", "kind": "loop", "after": ["test_design"]},
        {"id": "build", "kind": "parallel", "after": [], "within": "rounds"},
        {"id": "document", "kind": "agent", "after": ["build"], "slot": "documentation", "within": "rounds"},
        {"id": "checks", "kind": "check", "after": ["document"], "within": "rounds"},
        {"id": "review", "kind": "parallel", "after": ["checks"], "within": "rounds"},
        {"id": "decide", "kind": "agent", "after": ["review"], "slot": "coordinator", "within": "rounds"},
        {"id": "deps", "kind": "check", "after": ["rounds"]},
        {"id": "gate", "kind": "check", "after": ["rounds", "deps"]},
        {"id": "approve", "kind": "human", "after": ["gate"]}]
    log, run_dir = _start(root, run_id, d, c)
    return _reviewed_once(log, run_dir, c, d)


# reviewed_once_run's records, after its start.
# Returns: the run directory.
def _reviewed_once(log: AuditLog, run_dir: Path, c: Clock, d: dict) -> Path:
    log.record(_resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None,
                               builder_id=None, round=None, ts=c(2)))
    log.record(af.role_ended(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                             round=None, ts=c(60)))
    log.record(events.AcceptanceTests(ticket_id="T-1", commit="0" * 40, files=["tests/test_count.py"],
                                      tests=[{"id": f"t{i}"} for i in range(3)], untestable=[],
                                      base_results={}, ts=c(60.5)))
    log.record(af.round_start(1).model_copy(update={"ts": c(61)}))
    log.record(af.role_started(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(62)))
    log.record(af.role_ended(builder_id=BUILDER_ID, candidate_id="candidate-a", ts=c(300)))
    log.record(af.role_started(stage="document", role="documentation", builder_id=None,
                               candidate_id="candidate-a", round=1, ts=c(300.5)))
    log.record(af.role_ended(stage="document", role="documentation", builder_id=None,
                             candidate_id="candidate-a", round=1, ts=c(300.8)))
    log.record(af.build(builder_id=BUILDER_ID, candidate_id="candidate-a", model=CLAUDE["model"],
                        family="anthropic", tests_passed=False, ts=c(301)))
    log.record(events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a",
                                   builder_id=BUILDER_ID, ts=c(302)))
    log.record(events.CheckEnded(check="tests", outcome="failed", duration_ms=9000, detail="1 failed",
                                 ticket_id="T-1", round=1, candidate_id="candidate-a",
                                 builder_id=BUILDER_ID, ts=c(311)))
    log.record(events.CheckStarted(check="acceptance_tests", ticket_id="T-1", round=1,
                                   candidate_id="candidate-a", builder_id=BUILDER_ID, ts=c(311.2)))
    log.record(events.CheckEnded(check="acceptance_tests", outcome="passed", duration_ms=4000,
                                 detail="3 passed", ticket_id="T-1", round=1, candidate_id="candidate-a",
                                 builder_id=BUILDER_ID, ts=c(311.6)))
    review = {"stage": "review", "builder_id": None, "candidate_id": "candidate-a"}
    log.record(af.role_started(role="security_reviewer", **review, ts=c(312)))
    log.record(af.role_started(role="architecture_reviewer", **review, ts=c(313)))
    log.record(af.role_ended(role="security_reviewer", **review, ts=c(323)))
    log.record(events.ReviewInvalid(
        ticket_id="T-1", round=1, branch="b1", role="security_reviewer", model=SOL["model"], attempt=1,
        reasons=[("unobserved: S4: its tool calls opened no changed file and ran no command naming "
                  "the change")], outcome="retried",
        response={"role": "security_reviewer", "verdict": "pass", "reasoning": "simulated"}, ts=c(323.1)))
    log.record(af.role_started(role="security_reviewer", **review, ts=c(324)))
    log.record(af.role_ended(role="architecture_reviewer", **review, ts=c(357)))
    log.record(af.verdict(role="architecture_reviewer", verdict="block", model=SOL["model"], family="openai",
                          ts=c(358)))
    log.record(af.role_ended(role="security_reviewer", **review, ts=c(365)))
    log.record(af.verdict(role="security_reviewer", verdict="block", model=SOL["model"], family="openai",
                          ts=c(366)))
    log.record(af.role_started(stage="synthesize", role="synthesizer", builder_id=None, ts=c(367)))
    log.record(af.role_ended(stage="synthesize", role="synthesizer", builder_id=None, ts=c(380)))
    log.record(events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=["b1"],
                                rationale="simulated",
                                ts=c(381)))
    log.record(af.role_started(stage="escalate", role="escalation", builder_id=None, ticket_id=None,
                               round=None, ts=c(382)))
    log.record(af.role_ended(stage="escalate", role="escalation", builder_id=None, ticket_id=None,
                             round=None, ts=c(390)))
    log.record(af.outcome("escalated_round_cap").model_copy(update={"ts": c(391)}))
    log.record(af.run_end().model_copy(update={"ts": c(392)}))
    return run_dir
