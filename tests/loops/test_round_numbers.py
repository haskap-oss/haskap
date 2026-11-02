# tests/loops/test_round_numbers.py
# Purpose: Checks round (build) numbers across pauses and resumes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model is harness.record.rounds: a round's number is used once its work
# starts sending; a pause takes no number of its own, and the resume does the
# paused round under the same number. Covered: stand-in runs of the composed plan
# of tests/support/handoff_world.py (Build in milestones's three increments are
# builds 1 to 3, Refine against a rubric's revision is build 4), resumed as `harness
# resume` resumes them; and the build workflow's run_ticket on the fakes of
# tests/execution/test_pipeline.py. Each pause is the one the real path raises
# (request_limit.ScopePaused, plan_role.PlanPaused); requests "sent" are counted
# in the run's request count as the plan path counts them (request_limit.settle).

from __future__ import annotations

import asyncio

import pytest

from harness.loop import state
from harness.record import rounds
from harness.record.audit import AuditLog
from harness.subscription import request_limit
from tests.loops import test_loop_handoff as ho
from tests.support import handoff_world as hw
from tests.support import loop_world as lw


# Raised to simulate the resumed process dying or being stopped; a BaseException,
# so handlers of Exception do not catch it.
class _Killed(BaseException):
    pass


# Autouse fixture (per test): resets the request limit's counters before and
# after each test.
@pytest.fixture(autouse=True)
def _fresh_count():
    request_limit.reset()
    yield
    request_limit.reset()


# Returns a stand-in build that raises ScopePaused before sending (sent 0) or
# after settling `sent` requests.
def _pause(*, sent: int = 0, reason: str = "limit"):
    # Settles `sent` requests when set, then raises ScopePaused naming the build's
    # round.
    def edit(wt, req):
        if sent:
            request_limit.settle(None, sent)
        raise request_limit.ScopePaused(
            reason, "Paused before sending: stand-in.", call={
                "role": "builder", "round": req.serial, "send": "new"}, used=sent, limit=5)
    return edit


# Returns a stand-in build that settles one request, then runs `edit`.
def _counted(edit):
    # Settles one request and runs the wrapped edit.
    def build(wt, req):
        request_limit.settle(None, 1)
        return edit(wt, req)
    return build


# Returns the hand-off test's stand-in agents with `increment` as the increment
# builds and `revise` as the revisions.
def _agents(repo, *, increment, revise=None):
    agents = ho._agents(repo, revise=revise)
    agents.builds["increment"] = list(increment)
    return agents


# Returns (state, iteration, serial) for each build request the agents saw, from
# index `since`.
def _builds(agents, since: int = 0) -> list[tuple[str, int, int]]:
    return [(r.state, r.iteration, r.serial) for r in agents.seen[since:]
            if type(r).__name__ == "BuildRequest"]


# Runs the composed plan expecting a ScopePaused.
# Returns: (the pause, the run's latest loop state).
def _paused(tmp_path, repo, agents, run_id, resumed_from=""):
    with pytest.raises(request_limit.ScopePaused) as got:
        ho._run(tmp_path, repo, agents, run_id=run_id, resumed_from=resumed_from)
    return got.value, state.latest(tmp_path / "runs" / run_id)


# Checks that a build paused twice before sending is built as build 2 in the same
# iteration by the third run, rounds used stay 1 while paused, and later builds
# number on from there.
def test_a_build_paused_before_sending_is_resumed_under_its_number_however_often(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo, increment=[_counted(hw.by_milestone), _pause(), _pause(),
                                      hw.by_milestone])
    stop, doc = _paused(tmp_path, repo, agents, "run-1")
    # One iteration finished; the second sent nothing: not used.
    assert stop.rounds_used == 1
    f = doc["facts"]
    assert (f["build_serial"], f["resume_serials"], f["iteration_sent"]) == (2, [2], False)
    assert doc["workflow"]["iteration"] == 2
    stop2, doc2 = _paused(tmp_path, repo, agents, "run-2", resumed_from="run-1")
    assert stop2.rounds_used == 1
    assert (doc2["facts"]["build_serial"], doc2["facts"]["resume_serials"]) == (2, [2])
    out, _log = ho._run(tmp_path, repo, agents, run_id="run-3", resumed_from="run-2")
    assert out.status == "awaiting_approval", out
    assert _builds(agents) == [("increment", 1, 1), ("increment", 2, 2), ("increment", 2, 2),
                               ("increment", 2, 2), ("increment", 3, 3), ("revise", 1, 4)]
    assert not ho._doc_of(tmp_path / "runs" / "run-3", "quality-refinement")["facts"].get(
        "resume_serials")


# Checks that a build stopped after it sent counts as used (2 rounds) and the
# resume continues it as build 2.
def test_a_build_cut_short_after_it_sent_is_continued_under_its_number_and_counts(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo, increment=[hw.by_milestone, _pause(sent=2), hw.by_milestone])
    stop, doc = _paused(tmp_path, repo, agents, "run-1")
    assert stop.rounds_used == 2
    assert (doc["facts"]["resume_serials"], doc["facts"]["iteration_sent"]) == ([2], True)
    out, _log = ho._run(tmp_path, repo, agents, run_id="run-2", resumed_from="run-1")
    assert out.status == "awaiting_approval", out
    assert [s for _st, _i, s in _builds(agents)] == [1, 2, 2, 3, 4]


# Checks that after a resume killed while building round 2, the killed run's record still
# hands number 2 on (unsent, no build of it recorded), and the next resume (of the killed
# run) builds round 2 under it and the later builds number on to 4.
def test_a_cancelled_resume_hands_the_paused_number_on(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo, increment=[hw.by_milestone, _pause(), _Killed(), hw.by_milestone])
    _paused(tmp_path, repo, agents, "run-1")
    with pytest.raises(_Killed):
        ho._run(tmp_path, repo, agents, run_id="run-2", resumed_from="run-1")
    # The killed resume's record still hands build 2 on, unsent, and records no build of it.
    killed = state.latest(tmp_path / "runs" / "run-2")
    f = killed["facts"]
    assert (f["build_serial"], f["resume_serials"], f["iteration_sent"]) == (2, [2], False)
    assert [a["iteration"] for a in killed["attempts"] if a["state"] == "increment"] == [1]
    out, _log = ho._run(tmp_path, repo, agents, run_id="run-3", resumed_from="run-2")
    assert out.status == "awaiting_approval", out
    assert [s for _st, _i, s in _builds(agents)] == [1, 2, 2, 2, 3, 4]


# Checks that a pause at Refine against a rubric's first build counts that loop's own
# iteration as used, keeps Build in milestones's numbers, and the resume builds 4
# in iteration 1 without starting any loop again.
def test_a_composed_plan_paused_in_its_later_loop_keeps_each_loops_numbers(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo, increment=[hw.by_milestone],
                     revise=[_pause(reason="outside"), hw.readme(hw.README_V2)])
    stop, doc = _paused(tmp_path, repo, agents, "run-1")
    assert doc["workflow"]["blueprint"] == "quality-refinement"
    # Refine against a rubric's own iterations (not Build in milestones's three).
    assert stop.rounds_used == 1
    assert [r.state for r in agents.seen][-2:] == ["score", "revise"]
    up = ho._doc_of(tmp_path / "runs" / "run-1", "long-horizon")
    assert (up["workflow"]["iteration"], up["facts"]["build_serial"]) == (3, 3)
    before = len(agents.seen)
    out, log = ho._run(tmp_path, repo, agents, run_id="run-2", resumed_from="run-1")
    assert out.status == "awaiting_approval", out
    assert _builds(agents, before) == [("revise", 1, 4)]
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == []
    down = ho._doc_of(log.dir, "quality-refinement")
    assert down["workflow"]["phase_index"] == 1 and down["facts"]["build_serial"] == 4


# Checks that a paused state without resume_serials and iteration_sent (written by
# an earlier version) is not renumbered: its resume numbers on, and its paused
# iteration counts as started.
def test_a_paused_state_without_resume_serials_is_not_renumbered(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo, increment=[hw.by_milestone, _pause(), _pause(), hw.by_milestone])
    _paused(tmp_path, repo, agents, "run-1")
    run1 = tmp_path / "runs" / "run-1"
    old = state.latest(run1)
    for k in (rounds.RESUME_SERIALS, rounds.ITERATION_SENT):
        old["facts"].pop(k)
    old.pop("written_at", None)
    old["version"], old["previous_sha256"] = old["version"] + 1, state.versions(run1)[-1]["sha256"]
    state.write(run1, old, "limit")
    stop, _doc = _paused(tmp_path, repo, agents, "run-2", resumed_from="run-1")
    assert stop.rounds_used == 2
    assert _builds(agents)[-1] == ("increment", 2, 3)


# ------------------------------------------------------------ the build workflow

# Runs run_ticket with the test_pipeline stage fakes (revise, blocking reviews)
# and `on_build` called for each build round.
# Returns: (audit log, rounds seen by the fakes, outcome).
def _pipeline(config, ticket, tmp_path, on_build):
    from harness.models import Verdict
    from harness.pipeline import run_ticket
    from tests.execution.test_pipeline import _approaches, _stages

    stages, seen = _stages(synth_action="revise", verdict=Verdict.BLOCK, on_build=on_build)
    audit = AuditLog(tmp_path, "run-p")
    return audit, seen, asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(),
                                               config=config, stages=stages, audit=audit,
                                               human_approved=True))


# Checks that round 2 paused before sending leaves one round used, and two once a
# request was sent or a builder built; the checkpoint names round 2 either way.
@pytest.mark.parametrize("sent, built, used", [(0, 0, 1), (1, 0, 2), (0, 1, 2)])
def test_a_revision_round_paused_before_sending_is_not_used(config, ticket, tmp_path, sent,
                                                           built, used):
    seen = []

    # Raises ScopePaused in round 2 after `built` builds, settling `sent` requests
    # first.
    def on_build(round_no):
        seen.append(round_no)
        if round_no == 2 and seen.count(2) > built:
            if sent:
                request_limit.settle(None, sent)
            raise request_limit.ScopePaused("limit", "Paused before sending: stand-in.",
                                            call={"role": "builder", "round": 2}, used=3, limit=3)

    from harness.record import checkpoints

    tok = checkpoints.RUN_DIR.set(tmp_path / "run-p")
    try:
        with pytest.raises(request_limit.ScopePaused):
            _pipeline(config, ticket, tmp_path, on_build)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    rows = list(AuditLog(tmp_path, "run-p").entries())
    [o] = [e for e in rows if e["event"] == "ticket_outcome"]
    assert (o["status"], o["rounds_used"]) == ("paused_scope", used), o
    assert [e["round"] for e in rows if e["event"] == "round_start"] == [1, 2]
    [cp] = [e for e in rows if e["event"] == "budget_checkpoint"]
    assert cp["round"] == 2


# Checks that ending the checkpoint of a round 2 pause before sending leaves one
# round used, and the scope view shows the builder's round 2 call as ended.
def test_a_rejected_expansion_ends_the_run_with_the_round_unused(config, ticket, tmp_path):
    from harness.record import checkpoints
    from harness.ui import scope_view

    # Raises ScopePaused at the start of round 2.
    def on_build(round_no):
        if round_no == 2:
            raise request_limit.ScopePaused("limit", "Paused before sending: stand-in.",
                                            call={"role": "builder", "round": 2}, used=3, limit=3)

    run_dir = tmp_path / "run-p"
    tok = checkpoints.RUN_DIR.set(run_dir)
    try:
        with pytest.raises(request_limit.ScopePaused):
            _pipeline(config, ticket, tmp_path, on_build)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    cp = checkpoints.latest(run_dir)
    checkpoints.end(run_dir, checkpoint_id=cp["checkpoint_id"], key="owner")
    v = scope_view.view(run_dir, "paused_scope")
    assert (v["state"], v["role"], v["round"]) == ("ended", "builder", 2), v
    [o] = [e for e in AuditLog(tmp_path, "run-p").entries() if e["event"] == "ticket_outcome"]
    assert o["rounds_used"] == 1


# Checks that a plan usage limit at round 2 before sending leaves one round used.
def test_a_plan_limit_before_round_two_sends_is_not_a_used_round(config, ticket, tmp_path):
    from harness.subscription import classify, plan_role

    # Raises PlanPaused with an exhausted-plan failure at round 2.
    def on_build(round_no):
        if round_no == 2:
            f = classify.Failure(classify.EXHAUSTED, "stand-in", 429, "usageLimitExceeded", None)
            raise plan_role.PlanPaused(f, provider="openai", model="m", role="builder")

    with pytest.raises(plan_role.PlanPaused):
        _pipeline(config, ticket, tmp_path, on_build)
    [o] = [e for e in AuditLog(tmp_path, "run-p").entries() if e["event"] == "ticket_outcome"]
    assert o["rounds_used"] == 1, o


# Checks that the spending check stopping the run at the top of round 2 records
# budget_exceeded with one round used.
def test_a_spending_stop_before_round_two_sends_is_not_a_used_round(config, ticket, tmp_path):
    from types import SimpleNamespace

    from harness.record.budget import BudgetExceeded

    # Stand-in ledger whose second check raises BudgetExceeded.
    class _Ledger:
        n = 0

        # Counts checks and raises BudgetExceeded on the second.
        def check(self, stage):
            self.n += 1
            if self.n == 2:
                raise BudgetExceeded("run", 1.0, 1.0, "USD", stage="build", detail="spent")

        # Returns a stand-in batch of the requested size.
        def open_batch(self, **kw):
            return SimpleNamespace(size=kw.get("size", 1))

        # Does nothing.
        def close_batch(self, batch):
            pass

    from harness.models import Verdict
    from harness.pipeline import run_ticket
    from tests.execution.test_pipeline import _approaches, _stages

    stages, _seen = _stages(synth_action="revise", verdict=Verdict.BLOCK)
    with pytest.raises(BudgetExceeded):
        asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                               stages=stages, audit=AuditLog(tmp_path, "run-p"),
                               human_approved=True, ledger=_Ledger()))
    [o] = [e for e in AuditLog(tmp_path, "run-p").entries() if e["event"] == "ticket_outcome"]
    assert (o["status"], o["rounds_used"]) == ("budget_exceeded", 1), o


# Checks that a pause in the test engineer's step between rounds carries one round
# used for the CLI to record.
def test_a_pause_as_round_two_begins_carries_the_rounds_used(config, ticket, tmp_path):
    from dataclasses import replace

    from harness.models import Verdict
    from harness.pipeline import run_ticket
    from tests.execution.test_pipeline import _approaches, _stages

    # Stand-in specialist hooks whose between-rounds step pauses.
    class _Specialists:
        # Does nothing.
        async def before_rounds(self, ticket):
            pass

        # Raises ScopePaused for the test engineer's call of `round_no`.
        async def between_rounds(self, ticket, round_no):
            raise request_limit.ScopePaused("limit", "Paused before sending: stand-in.",
                                            call={"role": "test_engineer", "round": round_no},
                                            used=3, limit=3)

        # Returns no candidate stages.
        def candidate_stages(self):
            return []

    # Round 1's candidates fail their own tests: no specialist checks them.
    stages, _seen = _stages(synth_action="revise", verdict=Verdict.BLOCK,
                            tests_pass=lambda round_no: False)
    stages = replace(stages, specialists=_Specialists())
    with pytest.raises(request_limit.ScopePaused) as got:
        asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                               stages=stages, audit=AuditLog(tmp_path, "run-p"),
                               human_approved=True))
    assert rounds.of_stop(got.value, 99) == 1


# Checks that rounds.of_stop returns the default without a note, the noted count
# after rounds.note, also through a wrapping exception's __cause__.
def test_of_stop_reads_what_the_pause_carries_else_the_records():
    stop = request_limit.ScopePaused("limit", "x", call={}, used=1, limit=1)
    assert rounds.of_stop(stop, 3) == 3
    rounds.note(stop, 2)
    assert rounds.of_stop(stop, 3) == 2
    wrapped = RuntimeError("build stopped")
    wrapped.__cause__ = stop
    assert rounds.of_stop(wrapped, 5) == 2

