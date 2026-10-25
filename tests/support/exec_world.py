# tests/support/exec_world.py
# Purpose: Run records for the shared execution model (harness/ui/execution.py) and its readers.
# Used by: tests/ui/test_execution_model.py, tests/ui/test_execution_ui.py,
#   tests/ui/test_check_outcome_pages.py, tests/ui/test_nested_lead_requirement.py,
#   tests/review_gate/test_truthful.py, tests/support/fix_world.py.
# Its readers are the Graph, Activity, Review and the run header. Every run here is SIMULATED:
# written by the harness's own writers (AuditLog.record with the declared events, the spans file
# through graph_world, the run definition); no agent ran and no content of any real run is used.
# The shapes follow the records real runs write.
# * `fault_run`: round 1 built, tests failed, browser acceptance skipped (recorded), both reviewers
#   blocked, the coordinator asked for round 2; round 2 built and its tests passed, then Haskap
#   failed in the acceptance tests on a copy of the candidate. `where` says what the record holds:
#   "recorded" (the current format: the step's start and its error end), "inferred" (the older
#   format: no start, the error names the copy) or "unknown" (nothing names the step).
# * `delegation_run`: a finished run whose Lead Builder asked two helpers at once (one asked a
#   helper of its own, one moved to another model, one was merged), whose research lead asked one
#   and whose security reviewer (a lead reviewer) asked one; then review, selection and the final
#   checks.
# * `conditional_run`: conditional work taken and not taken, each skip with the reason the run
#   recorded: browser acceptance skipped in round 1 (tests failed) and run in round 2; the
#   coordinator run in round 1 and skipped in round 2 (exactly one eligible); the dependency check
#   and the escalation summary skipped.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.workflow import presentation
from tests.support import audit_fixture as af
from tests.support import graph_world as gw

BUILDER = gw.BUILDER_ID
ACC_FILE = "tests/test_acceptance.py"


# graph_world's team with browser acceptance added and the stacked plan's run rules (the build
# workflow's own words for each step).
def team(*, helpers: dict | None = None) -> dict:
    d = gw.team(helpers=helpers)
    d["parameters"]["agents"]["browser-acceptance"] = {
        "profile": "browser-acceptance", "parent": None, "edited": False, "chain": [gw.SOL]}
    d["slots"].insert(3, {"id": "browser-acceptance", "role": "browser_acceptance", "class": "Test",
                          "part": "required", "profile": "browser-acceptance@1"})
    steps = [s for s in d["steps"]]
    at = next(i for i, s in enumerate(steps) if s["id"] == "review")
    steps.insert(at, {"id": "acceptance", "kind": "parallel", "after": ["checks"],
                      "slot": "browser-acceptance", "within": "rounds"})
    steps[at + 1] = {**steps[at + 1], "after": ["checks", "acceptance"]}
    d["steps"] = steps
    rules = {"acceptance": presentation._acceptance(1, {})[1],
             "decide": presentation._decide(1, {})[1],
             "deps": presentation.BUILD_STEPS["deps"][1],
             "approve": presentation.BUILD_STEPS["approve"][1]}
    d["stack"] = {"components": [], "plan_sha256": "0" * 64, "plan": {
        "steps": [{**s, "components": [], "when": rules.get(s["id"], "")} for s in steps],
        "slots": [], "agents": {}}}
    return d


# Records one role's start, its plan call (when `model` is given) and its end, from t0 to t1.
def _role(log, c, t0, t1, *, stage, role, builder_id=None, candidate_id=None, rnd=None,
          model=None, tools=0, outcome="ok"):
    log.record(af.role_started(stage=stage, role=role, builder_id=builder_id,
                               candidate_id=candidate_id, round=rnd,
                               ticket_id="T-1", ts=c(t0)))
    if model:
        log.record(events.PlanCall(call_id=f"plan-{role}-{t0}", stage=stage, role=role,
                                   model=model["model"], provider=model["route"], outcome="ok",
                                   requests=3, tool_calls=tools, route=model["route"],
                                   builder_id=builder_id, candidate_id=candidate_id, round=rnd,
                                   ticket_id="T-1", ts=c(t1 - 0.5)))
    log.record(af.role_ended(stage=stage, role=role, builder_id=builder_id,
                             candidate_id=candidate_id, round=rnd, ticket_id="T-1",
                             outcome=outcome, ts=c(t1)))


# Starts a run: the definition, ticket validation, research (or, with `during_research`, a lead
# whose helper events are recorded while it works), the approaches and the test engineer's tests.
# Returns: (audit log, run directory).
def _head(root: Path, run_id: str, d: dict, c, during_research=None) -> tuple[AuditLog, Path]:
    log, run_dir = gw._start(root, run_id, d, c)
    log.record(gw._resolved(d).model_copy(update={"ts": c(0.3)}))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    if during_research is None:
        _role(log, c, 2, 60, stage="compare", role="rnd_compare", model=gw.KIMI_K3)
    else:
        # Research as a lead: what it asks for happens while it works.
        log.record(af.role_started(stage="compare", role="rnd_compare", builder_id=None,
                                   candidate_id=None, round=None, ticket_id=None, ts=c(2)))
        during_research(log)
        log.record(af.role_ended(stage="compare", role="rnd_compare", builder_id=None,
                                 candidate_id=None, round=None, ticket_id=None, ts=c(60)))
    log.record(events.Approaches(ticket_id="T-1", offered=["A1"], ts=c(61), approaches=[
        {"id": "A1", "overview": "simulated", "tradeoffs": "", "risks": ""}]))
    _role(log, c, 62, 120, stage="test_design", role="test_engineer", model=gw.GLM_FLASH, tools=5)
    log.record(events.AcceptanceTests(ticket_id="T-1", commit="0" * 40, files=[ACC_FILE],
                                      tests=[{"test_id": f"{ACC_FILE}::test_{i}"} for i in range(3)],
                                      untestable=[], base_results={}, ts=c(121)))
    (run_dir / "conversations").mkdir(exist_ok=True)       # kept: the run can be resumed
    return log, run_dir


# Records round `rnd`: the build, its tests and efficacy checks and the build event; appends the
# builder's tool spans to `spans`.
def _round(log, c, rnd: int, t: float, *, tests_passed: bool, lines: int, spans: list) -> None:
    log.record(af.round_start(rnd).model_copy(update={"ts": c(t)}))
    _role(log, c, t + 1, t + 300, stage="build", role="builder", builder_id=BUILDER,
          candidate_id="candidate-a", rnd=rnd, model=gw.CLAUDE, tools=14)
    spans += [{"stage": "build", "role": "builder", "builder_id": BUILDER, "candidate_id": "candidate-a",
               "round": rnd, "tool_name": "terminal" if k % 2 else "file_editor",
               "ts": c(t + 2 + 10 * k).isoformat()} for k in range(14)]
    for check, outcome, dt in (("tests", "passed" if tests_passed else "failed", 30),
                               ("efficacy", "new_code", 1)):
        log.record(events.CheckStarted(check=check, ticket_id="T-1", round=rnd,
                                       candidate_id="candidate-a", builder_id=BUILDER,
                                       ts=c(t + 301)))
        log.record(events.CheckEnded(check=check, outcome=outcome, duration_ms=dt * 1000,
                                     detail="simulated", ticket_id="T-1", round=rnd,
                                     candidate_id="candidate-a", builder_id=BUILDER,
                                     ts=c(t + 301 + dt)))
    log.record(af.build(round=rnd, branch=f"b{rnd}", builder_id=BUILDER, model=gw.CLAUDE["model"],
                        family="anthropic", tests_passed=tests_passed, lines_changed=lines,
                        failing_tests=[] if tests_passed else [f"{ACC_FILE}::test_0"],
                        efficacy_outcome="new_code", ts=c(t + 333)))


# Records round 1 with failing tests, a skipped browser acceptance, both reviewers blocking and
# the coordinator asking for a revision.
def _round_one_blocked(log, c, spans: list) -> None:
    _round(log, c, 1, 200, tests_passed=False, lines=400, spans=spans)
    log.record(events.StageSkipped(ticket_id="T-1", round=1, stage="acceptance",
                                   role="browser_acceptance",
                                   condition="no candidate's own tests passed in round 1, so there "
                                             "was nothing to check", ts=c(534)))
    for role, model, t in (("security_reviewer", gw.SOL, 540), ("architecture_reviewer", gw.ASTRA, 541)):
        _role(log, c, t, t + 120, stage="review", role=role, candidate_id="candidate-a", rnd=1,
              model=model, tools=4)
        log.record(af.verdict(role=role, verdict="block", model=model["model"], round=1,
                              reasoning=f"Simulated block by the {role}.", ts=c(t + 121)))
    log.record(events.CandidateStatuses(ticket_id="T-1", round=1, statuses=[
        {"branch": "b1", "candidate_id": "candidate-a", "builder_id": BUILDER, "state": "failed_check",
         "reasons": ["tests: 1 test(s) failed", "review: 2/2 blocked"]}], ts=c(670)))
    _role(log, c, 671, 700, stage="synthesize", role="synthesizer", rnd=1, model=gw.CLAUDE)
    log.record(events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=[],
                                rationale="Both reviewers blocked (simulated).", ts=c(701)))
    log.record(events.RepairBaseline(ticket_id="T-1", round=1, branch="b1", candidate_id="candidate-a",
                                     commit="f" * 40, chosen_by="coordinator", ts=c(702)))


# Writes the fault run described in the module comment.
# Returns: the run directory.
def fault_run(root: Path, run_id: str = "run-exec-fault", *, where: str = "inferred") -> Path:
    c = gw.Clock(datetime(2026, 10, 11, 2, 1, 15, tzinfo=UTC))
    d = team(helpers={"builder-a--builder-helper": {
        "profile": "builder-helper", "parent": "builder-a", "edited": False, "chain": [gw.KIMI_CODE]}})
    log, run_dir = _head(root, run_id, d, c)
    spans: list = []
    _round_one_blocked(log, c, spans)
    _round(log, c, 2, 710, tests_passed=True, lines=420, spans=spans)
    copy = "/tmp/haskap-acceptance-0sim0000/tree"
    if where == "recorded":
        log.record(events.CheckStarted(check="acceptance_tests", ticket_id="T-1", round=2,
                                       candidate_id="candidate-a", builder_id=BUILDER, ts=c(1044)))
        log.record(events.CheckEnded(check="acceptance_tests", outcome="error", duration_ms=900,
                                     detail="", ticket_id="T-1", round=2, candidate_id="candidate-a",
                                     builder_id=BUILDER, ts=c(1045)))
    detail = (f"[Errno 16] Device or resource busy: '{copy}'" if where != "unknown"
              else "[Errno 16] Device or resource busy (simulated)")
    log.record(events.RunFailed(stage=None, outcome="error", detail=detail, ts=c(1046)))
    log.record(af.run_end().model_copy(update={"ts": c(1047)}))
    gw._spans(run_dir, spans)
    return run_dir


# Writes the delegation run described in the module comment.
# Returns: the run directory.
def delegation_run(root: Path, run_id: str = "run-exec-delegation") -> Path:
    c = gw.Clock(datetime(2026, 10, 11, 9, 0, 0, tzinfo=UTC))
    helpers = dict(gw.team()["parameters"]["agents"])
    helpers = {k: v for k, v in helpers.items() if v["parent"]}
    helpers.update({
        "research--research-helper": {"profile": "research-helper", "parent": "research",
                                      "edited": False, "chain": [gw.KIMI_CODE]},
        "security-reviewer--research-helper": {"profile": "research-helper",
                                               "parent": "security-reviewer", "edited": False,
                                               "chain": [gw.GLM]}})
    d = team(helpers=helpers)
    d["parameters"]["agents"]["research"]["profile"] = "lead-researcher"
    d["parameters"]["agents"]["security-reviewer"]["profile"] = "lead-reviewer"
    spans: list = []
    box: dict = {}

    # Records one helper's request, admission, routing (and a move to `moved`), work, finish and,
    # with `merged`, its integration.
    def helper(nid, parent, parent_role, agent, entry, t, *, depth=1, parent_node="", moved=None,
               merged=False, summary="Done (simulated)", tools=3, permissions="builder", rnd=1):
        log = box["log"]
        log.record(events.DelegationRequested(node_id=nid, parent=parent, parent_role=parent_role,
                                              depth=depth, task=f"Simulated task {nid}", agent=agent,
                                              parent_node=parent_node, round=rnd, ticket_id="T-1",
                                              ts=c(t)))
        log.record(events.DelegationAdmitted(node_id=nid, permissions=permissions, model=entry["model"],
                                             route=entry["route"], parent=parent,
                                             parent_role=parent_role, depth=depth, round=rnd,
                                             agent=agent, builder_id=f"{parent}.{nid}", ts=c(t + 1)))
        for i, e in enumerate([entry] + ([moved] if moved else [])):
            log.record(events.DelegationRouted(node_id=nid, route=e["route"], model=e["model"],
                                               agent=agent, builder_id=f"{parent}.{nid}",
                                               reason="primary" if not i else "rate limited (simulated)",
                                               ts=c(t + 1.5 + i)))
        bid = f"{parent}.{nid}"
        log.record(events.RoleStarted(stage="build", role="helper", ticket_id="T-1", builder_id=bid,
                                      round=rnd, ts=c(t + 3)))
        spans.extend({"stage": "build", "role": "helper", "builder_id": bid, "round": rnd,
                      "tool_name": "terminal", "ts": c(t + 4 + k).isoformat()} for k in range(tools))
        log.record(events.RoleEnded(stage="build", role="helper", ticket_id="T-1", builder_id=bid,
                                    round=rnd, outcome="ok", ts=c(t + 40)))
        log.record(events.DelegationFinished(node_id=nid, outcome="done", summary=summary,
                                             changed_files=["src/x.py"] if merged else [],
                                             ts=c(t + 41)))
        if merged:
            log.record(events.DelegationIntegrated(node_id=nid, builder_id=parent, branch="b1",
                                                   ts=c(t + 42)))

    # The research lead's helper, recorded while research works.
    def research(log):
        box["log"] = log
        helper("q1", "rnd_compare", "rnd_compare", "research--research-helper", gw.KIMI_CODE, 5,
               permissions="reader", rnd=None, tools=2)
    log, run_dir = _head(root, run_id, d, c, during_research=research)
    log.record(af.round_start(1).model_copy(update={"ts": c(200)}))
    log.record(af.role_started(stage="build", role="builder", builder_id=BUILDER,
                               candidate_id="candidate-a", round=1, ticket_id="T-1", ts=c(201)))
    # Two at once under the lead; the first asks one of its own; the second moves model.
    helper("d1", BUILDER, "builder", "builder-a--builder-helper", gw.GLM_FLASH, 210, merged=True,
           tools=4)
    helper("d2", BUILDER, "builder", "builder-a--research-helper", gw.KIMI_CODE, 212, moved=gw.SOL,
           tools=6)
    helper("d3", f"{BUILDER}.d1", "helper", "builder-a--builder-helper--checker", gw.GLM_FLASH, 220,
           depth=2, parent_node="d1", tools=2)
    spans += [{"stage": "build", "role": "builder", "builder_id": BUILDER, "candidate_id": "candidate-a",
               "round": 1, "tool_name": "file_editor", "ts": c(205 + k).isoformat()} for k in range(5)]
    log.record(events.PlanCall(call_id="plan-lead", stage="build", role="builder", model=gw.CLAUDE["model"],
                               provider="claude-code", outcome="ok", requests=12, tool_calls=5,
                               route="claude-code", builder_id=BUILDER, candidate_id="candidate-a",
                               round=1, ticket_id="T-1", ts=c(299)))
    log.record(af.role_ended(stage="build", role="builder", builder_id=BUILDER,
                             candidate_id="candidate-a", round=1, ticket_id="T-1", ts=c(300)))
    for check in ("tests", "efficacy"):
        log.record(events.CheckStarted(check=check, ticket_id="T-1", round=1, candidate_id="candidate-a",
                                       builder_id=BUILDER, ts=c(301)))
        log.record(events.CheckEnded(check=check, outcome="passed" if check == "tests" else "new_code",
                                     duration_ms=1000, detail="simulated", ticket_id="T-1", round=1,
                                     candidate_id="candidate-a", builder_id=BUILDER, ts=c(302)))
    log.record(af.build(builder_id=BUILDER, model=gw.CLAUDE["model"], family="anthropic",
                        efficacy_outcome="new_code", ts=c(303)))
    log.record(events.StageSkipped(ticket_id="T-1", round=1, stage="acceptance", role="browser_acceptance",
                                   condition="simulated: not run in this record", ts=c(304)))
    # The security reviewer leads a helper of its own (evidence for its one verdict).
    log.record(af.role_started(stage="review", role="security_reviewer", builder_id=None,
                               candidate_id="candidate-a", round=1, ticket_id="T-1", ts=c(310)))
    log.record(af.role_started(stage="review", role="architecture_reviewer", builder_id=None,
                               candidate_id="candidate-a", round=1, ticket_id="T-1", ts=c(311)))
    helper("r1", "security_reviewer of candidate-a", "security_reviewer",
           "security-reviewer--research-helper", gw.GLM, 320, permissions="reviewer", tools=3)
    for role, t in (("security_reviewer", 400), ("architecture_reviewer", 405)):
        log.record(af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                                 round=1, ticket_id="T-1", ts=c(t)))
        log.record(af.verdict(role=role, verdict="pass", model=gw.SOL["model"], ts=c(t + 1)))
    log.record(events.StageSkipped(ticket_id="T-1", round=1, stage="synthesize", role="synthesizer",
                                   condition="exactly one candidate is eligible, so there is nothing to "
                                             "choose between", ts=c(410)))
    log.record(events.StageSkipped(ticket_id="T-1", round=1, stage="dependency_check",
                                   role="dependency_check",
                                   condition="no dependency manifest changed in the selected diff",
                                   ts=c(411)))
    log.record(events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                           failures=["human_approval"], findings=[], ts=c(412)))
    log.record(events.StageSkipped(ticket_id="T-1", round=1, stage="escalate", role="escalation",
                                   condition="every check passed except human approval, which a "
                                             "person gives after reading the diff", ts=c(413)))
    log.record(af.outcome("awaiting_approval").model_copy(update={"ts": c(414)}))
    log.record(af.run_end().model_copy(update={"ts": c(415)}))
    gw._spans(run_dir, spans)
    return run_dir


# Writes the conditional run described in the module comment.
# Returns: the run directory.
def conditional_run(root: Path, run_id: str = "run-exec-conditional") -> Path:
    c = gw.Clock(datetime(2026, 10, 11, 12, 0, 0, tzinfo=UTC))
    d = team(helpers={})
    log, run_dir = _head(root, run_id, d, c)
    spans: list = []
    _round_one_blocked(log, c, spans)
    _round(log, c, 2, 710, tests_passed=True, lines=420, spans=spans)
    log.record(events.CheckStarted(check="acceptance_tests", ticket_id="T-1", round=2,
                                   candidate_id="candidate-a", builder_id=BUILDER, ts=c(1044)))
    log.record(events.CheckEnded(check="acceptance_tests", outcome="passed", duration_ms=4000,
                                 detail="simulated", ticket_id="T-1", round=2,
                                 candidate_id="candidate-a", builder_id=BUILDER, ts=c(1048)))
    _role(log, c, 1050, 1200, stage="acceptance", role="browser_acceptance", candidate_id="candidate-a",
          rnd=2, model=gw.SOL, tools=6)
    for role, t in (("security_reviewer", 1210), ("architecture_reviewer", 1211)):
        _role(log, c, t, t + 100, stage="review", role=role, candidate_id="candidate-a", rnd=2,
              model=gw.SOL, tools=3)
        log.record(af.verdict(role=role, verdict="pass", model=gw.SOL["model"], round=2, branch="b2",
                              ts=c(t + 101)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="synthesize", role="synthesizer",
                                   condition="exactly one candidate is eligible, so there is nothing to "
                                             "choose between", ts=c(1320)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="dependency_check",
                                   role="dependency_check",
                                   condition="no dependency manifest changed in the selected diff",
                                   ts=c(1321)))
    log.record(events.Gate(ticket_id="T-1", round=2, branch="b2", passed=False,
                           failures=["human_approval"], findings=[], ts=c(1322)))
    log.record(events.StageSkipped(ticket_id="T-1", round=2, stage="escalate", role="escalation",
                                   condition="every check passed except human approval, which a "
                                             "person gives after reading the diff", ts=c(1323)))
    log.record(af.outcome("awaiting_approval", rounds_used=2).model_copy(update={"ts": c(1324)}))
    log.record(af.run_end().model_copy(update={"ts": c(1325)}))
    gw._spans(run_dir, spans)
    return run_dir


__all__ = ("conditional_run", "delegation_run", "fault_run", "team")
