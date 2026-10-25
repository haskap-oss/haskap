# tests/review_gate/test_postrun_stopped_loop.py
# Purpose: Checks that a run stopped from the run page (interrupted) is judged only on
#   the stages it reached: postrun scopes a stopped loop's unstarted stages and a
#   stopped build run's later stages as unreached, and a loop records at its start
#   the stages its plan never runs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A loop's stages have no fixed order, so in a stopped loop every loop stage that had
# not started is unreached. Synthetic records only.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.cli import _record_interruption
from harness.decide import postrun
from harness.loop import engine as le
from harness.models import Role
from harness.record import events
from tests.loops.test_loop_workflows_run import _phase
from tests.support import loop_world as lw

STAGE_USD = {"build": 15.0, "compare": 1.5, "escalate": 1.0, "plan": 1.0, "review": 18.0,
             "spec": 2.0, "synthesize": 2.0, "test_design": 6.0}
_M = SimpleNamespace(model="openai/standin")
ROLES = {r: _M for r in (Role.SPEC, Role.PLANNER, Role.RND_COMPARE, Role.SYNTHESIZER,
                         Role.ESCALATION, Role.DEPENDENCY_CHECK)}
CONFIG = SimpleNamespace(budget=SimpleNamespace(stage_usd=STAGE_USD), roles=ROLES, builders=(),
                         security_reviewers=(_M,), architecture_reviewers=(_M,))
SPANS = [{"stage": "test_design", "role": "test_engineer"}, {"stage": "build", "role": "builder"},
         {"stage": "document", "role": "documentation"}]
# What a subscription run charges is shown elsewhere (check_subscription_calls);
# here the stages that ran are charged, so only an unexcused absence is found.
SPEND = {"usd_by_stage": {"build": 0.1, "test_design": 0.1}}


# Returns the stage-spend and slot-invocation violations for `audit` as text, with
# ticket-origin and skipped stages excused and unreached stages scoped out.
def _problems(audit, spans=SPANS, spend=SPEND) -> list[str]:
    skipped = {**postrun.ticket_origin(audit), **postrun.skipped_stages(audit)}
    na = {**postrun.launch_failed_stages(audit), **postrun.not_applicable(audit)}
    found = [*postrun.check_stage_spend(CONFIG, spend, skipped, na, spans),
             *postrun.check_slot_invocation(CONFIG, spans, skipped, na)]
    return [f"{v.invariant}: {v.detail}" for v in found]


# Returns a role_started and role_ended pair for `stage`/`role` in round `rnd`.
def _ran(stage: str, role: str, rnd=None) -> list[dict]:
    return [{"event": "role_started", "stage": stage, "role": role, "round": rnd},
            {"event": "role_ended", "stage": stage, "role": role, "round": rnd}]


# Builds the audit of a run whose tests were written first and whose long-horizon loop
# built and documented two milestones before it was stopped.
# Inputs: loop=False omits loop_started (a build run); reviewed adds a security review;
# ending replaces the interrupted ticket outcome. Returns: the event list.
def _stopped_loop(*, loop: bool = True, reviewed: bool = False, ending=None) -> list[dict]:
    a = [{"event": "run_start"},
         {"event": "ticket_source", "origin": "file", "detail": "handed in"},
         {"event": "plan", "tickets": [{"id": "T-1"}]},
         {"event": "ticket_validated", "ticket_id": "T-1"},
         *_ran("test_design", "test_engineer")]
    if loop:
        a.append({"event": "loop_started", "ticket_id": "T-1", "blueprint": "long-horizon"})
    for rnd in (1, 2):
        a += [*_ran("build", "builder", rnd), {"event": "documentation_rule", "round": rnd},
              *_ran("document", "documentation", rnd)]
        if rnd == 1:
            a.append({"event": "build", "round": 1})
    if reviewed:
        a += _ran("review", "security_reviewer")
    a += ending if ending is not None else [
        {"event": "ticket_outcome", "ticket_id": "T-1", "status": "interrupted"},
        {"event": "run_interrupted"}]
    return [*a, {"event": "run_end", "spend": {}}]


# Checks that a loop stopped while documenting has no violations and its review,
# reviewer and compare stages are scoped as stopped in its document stage.
def test_a_loop_the_owner_stopped_owes_no_stage_it_had_not_reached():
    assert _problems(_stopped_loop()) == []
    na = postrun.not_applicable(_stopped_loop())
    for name in ("review", "security_reviewer", "architecture_reviewer", "compare", "rnd_compare"):
        assert "stopped (interrupted) in its document stage" in na[name], (name, na[name])


# Checks that a reviewer that started is still judged and that test design, which
# precedes the loop, is still owed when it did not run.
def test_a_stopped_loop_still_judges_what_ran_and_what_came_before_it():
    na = postrun.not_applicable(_stopped_loop(reviewed=True))
    assert "review" not in na and "security_reviewer" not in na
    no_tests = [e for e in _stopped_loop() if e.get("stage") != "test_design"]
    assert "test_design" not in postrun.not_applicable(no_tests)
    assert any("'test_design'" in p for p in
               _problems(no_tests, [s for s in SPANS if s["stage"] != "test_design"],
                         {"usd_by_stage": {"build": 0.1}}))


# Checks that a loop that concluded (round cap or awaiting approval) is not scoped as
# stopped, so a missing review and reviewer pool are reported.
def test_a_loop_that_ended_on_its_own_still_owes_every_stage():
    ended = [{"event": "ticket_outcome", "ticket_id": "T-1", "status": "escalated_round_cap"}]
    found = _problems(_stopped_loop(ending=ended))
    assert any("stage 'review'" in p for p in found)
    assert any("security reviewer pool" in p for p in found)
    done = [{"event": "ticket_outcome", "ticket_id": "T-1", "status": "awaiting_approval"}]
    assert postrun.not_applicable(_stopped_loop(ending=done)) == {}


# Checks that a stopped build-workflow run excuses review, acceptance, gate and
# dependency check, while compare, which precedes the stop, is still reported.
def test_a_stopped_build_run_excuses_the_stages_after_the_one_it_stopped_in():
    audit = _stopped_loop(loop=False)
    na = postrun.not_applicable(audit)
    assert {"review", "acceptance", "gate", "dependency_check"} <= set(na)
    assert "compare" not in na and "rnd_compare" not in na
    found = _problems(audit)
    assert any("stage 'compare'" in p for p in found)
    assert not any("stage 'review'" in p or "reviewer pool" in p for p in found)


# ------------------------------------------------------------------ the loop's own record

# loop_world.Config with this module's stage budgets, roles and reviewer pools.
class _Config(lw.Config):
    # Builds the base config for `repo` and sets the budget, roles and reviewers.
    def __init__(self, repo: Path):
        super().__init__(repo)
        self.budget = SimpleNamespace(stage_usd=dict(STAGE_USD))
        self.roles = dict(ROLES)
        self.security_reviewers = self.architecture_reviewers = (_M,)


# Stands in for the KeyboardInterrupt the run's process receives on Stop.
class _Stop(KeyboardInterrupt):
    pass


# Runs a long-horizon loop that is stopped while its test engineer works (before the
# loop's first state), then records the interruption as the CLI does.
# Returns: the run's audit events.
def _interrupted_in_test_design(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-stop1")
    log.record(events.TicketSource(origin="file", detail="handed in"))
    ticket = lw.ticket(criteria=("It works.",), files=("README.md",))

    # Stand-in specialists hook: records the test engineer's start, then raises _Stop.
    async def before_rounds(t):
        log.record(events.RoleStarted(stage="test_design", role=Role.TEST_ENGINEER,
                                      ticket_id=t.id))
        raise _Stop

    stages = SimpleNamespace(specialists=SimpleNamespace(before_rounds=before_rounds))
    agents = lw.Standin(repo)
    agents.run_dir = runs / "run-stop1"
    with pytest.raises(_Stop):
        asyncio.run(le.run(ticket=ticket, config=_Config(repo), config_path=tmp_path / "c.yaml",
                           stages=stages, audit=log, run_id="run-stop1", agents=agents,
                           phases=[_phase("long-horizon")]))
    _record_interruption(log, [ticket])
    return [json.loads(x) for x in log.path.read_text().splitlines() if x.strip()]


# Checks that a loop stopped before its first state has already recorded compare,
# synthesize and escalate as skipped, and that nothing else is reported.
def test_a_loop_says_at_its_start_what_its_plan_never_runs(tmp_path):
    audit = _interrupted_in_test_design(tmp_path)
    skips = {e["stage"]: e["condition"] for e in audit if e["event"] == "stage_skipped"}
    assert set(skips) == {"compare", "synthesize", "escalate"}, skips
    assert "no research-compare step" in skips["compare"]
    assert _problems(audit, [{"stage": "test_design", "role": "test_engineer"}]) == []


# Checks, for every loop blueprint, that never_run lists compare exactly when the loop
# has no rnd_compare role, and always lists synthesize and escalate.
def test_research_compare_is_said_never_run_only_for_a_loop_without_a_researcher():
    from harness import catalog
    from harness.workflow import blueprints

    cat = catalog.catalog()
    loops = {b: x for b, x in blueprints.blueprints().items() if x.loop is not None}
    assert any(cat.profile(r.profile).role == "rnd_compare" for x in loops.values()
               for r in x.roles), "a loop with a researcher is among them"
    for bid, x in loops.items():
        researcher = any(cat.profile(r.profile).role == "rnd_compare" for r in x.roles)
        want = {"synthesize", "escalate"} | (set() if researcher else {"compare"})
        assert le.never_run([_phase(bid)]) == want, bid
