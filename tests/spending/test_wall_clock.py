# tests/spending/test_wall_clock.py
# Purpose: Checks the wall-clock ceilings for a role and a run, by forcing them
#   rather than observing them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A provider that hangs instead of failing burns no tokens, so no cost ceiling
# stops it; only a time ceiling does. Every test here makes the event really
# happen: a role that does not return in time, and a deadline that has passed.
# Nothing sleeps long: the run deadline takes an injected clock, and the role
# ceiling is set to seconds.

from __future__ import annotations

import asyncio

import pytest

from harness.agents import sdk_stages
from harness.agents.sdk_stages import RoleTimeout, run_traced_role
from harness.config import ModelSpec
from harness.models import Role
from harness.record.budget import Ledger
from harness.record.deadline import Deadline
from harness.record.observability import TraceLog, Tracer

# ----------------------------------------------------------------- deadline

# Checks that a 60 s deadline is not expired after 59 s.
def test_a_deadline_that_has_not_passed_is_not_expired():
    now = [1000.0]
    d = Deadline(60, clock=lambda: now[0])
    now[0] += 59
    assert not d.expired()


# Checks that a 60 s deadline is expired after 61 s and its detail gives both
# numbers.
def test_a_deadline_expires_when_the_clock_passes_it():
    now = [1000.0]
    d = Deadline(60, clock=lambda: now[0])
    now[0] += 61
    assert d.expired()
    assert "61s elapsed of 60s" in d.detail()


# Checks that a zero ceiling is expired at once, never read as "no ceiling".
def test_a_zero_ceiling_is_expired_not_unlimited():
    assert Deadline(0, clock=lambda: 0.0).expired()


# --------------------------------------------------------------- role ceiling

# Longer than any ceiling these tests set, short enough that a run without a
# ceiling finishes and fails rather than hanging.
SLOWER_THAN_ANY_CEILING = 5


# Stand-in SDK conversation with no agent.
class _Conversation:
    agent = None


# Replaces the SDK role run with a stand-in that returns at once or, when `hang`,
# after SLOWER_THAN_ANY_CEILING seconds, with fixed usage figures.
def _patch(monkeypatch, *, hang: bool):
    # Stand-in for run_role: registers a conversation, optionally sleeps past the
    # ceiling, and returns no result.
    async def fake(*, on_event=None, grant_sink=None, conversation_sink=None,
                   **kwargs):
        if conversation_sink is not None:
            conversation_sink.append(_Conversation())
        if hang:
            # Longer than the ceiling under test, not infinite. A role that
            # truly never returns makes the *absence* of the ceiling hang the
            # suite instead of failing it, and a mutation that hangs the runner
            # is a mutation nobody can read the result of.
            await asyncio.sleep(SLOWER_THAN_ANY_CEILING)
        return None, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.42, 70000, 4704))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)


# The run's ledger, keeping every charge in `charges` for the test to read.
class _Ledger(Ledger):
    # Creates the ledger with a $100 run ceiling and no charges.
    def __init__(self):
        super().__init__(run_usd_ceiling=100.0)
        self.charges = []

    # Records the charge's arguments, then charges through the real ledger.
    def charge(self, **kw):
        self.charges.append(kw)
        super().charge(**kw)


# Runs one traced builder role with the role ceiling set to `ceiling` seconds.
# Returns: run_traced_role's (result, conversation).
# Errors: RoleTimeout through run_traced_role when the ceiling passes.
def _run(config, tmp_path, ledger, *, ceiling):
    cfg = config.model_copy(update={"role_timeout_seconds": ceiling})
    return asyncio.run(run_traced_role(
        stage="build", builder_id="builder-a",
        tracer=Tracer(TraceLog(tmp_path, "run-1")), ledger=ledger,
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=None, config=cfg,
        config_path=tmp_path / "c.yaml",
    ))


# Proves that a role that does not return within its ceiling raises RoleTimeout
# naming the wall-clock ceiling and the builder.
def test_a_hung_role_is_stopped_by_its_ceiling(monkeypatch, tmp_path, config):
    _patch(monkeypatch, hang=True)
    ledger = _Ledger()

    with pytest.raises(RoleTimeout) as caught:
        _run(config, tmp_path, ledger, ceiling=1)

    assert "wall-clock ceiling" in str(caught.value)
    assert "builder-a" in str(caught.value)


# Proves that a role stopped by its ceiling still charges the ledger, since a call
# that reached the provider has been billed.
def test_a_timed_out_role_still_charges_what_it_spent(monkeypatch, tmp_path, config):
    _patch(monkeypatch, hang=True)
    ledger = _Ledger()

    with pytest.raises(RoleTimeout):
        _run(config, tmp_path, ledger, ceiling=1)

    assert ledger.charges, "a role killed by its ceiling charged nothing"


# Checks that a role that returns within its ceiling completes, so the timeout
# comes from the hang and not the wrapper.
def test_a_role_inside_its_ceiling_is_untouched(monkeypatch, tmp_path, config):
    _patch(monkeypatch, hang=False)
    _out, conv = _run(config, tmp_path, _Ledger(), ceiling=30)
    assert conv is not None


# Checks that RoleTimeout is a RuntimeError but not a TimeoutError, so a hang is
# not counted as a provider error.
def test_a_timeout_is_distinguishable_from_a_provider_error():
    assert issubclass(RoleTimeout, RuntimeError)
    assert not issubclass(RoleTimeout, TimeoutError)


# ------------------------------------------------- run ceiling, through the pipeline

# Returns the stage doubles from tests/execution/test_pipeline.py, imported rather
# than copied: (_approaches, _stages).
def _pipeline_bits():
    from tests.execution.test_pipeline import _approaches, _stages

    return _approaches, _stages


# Checks that run_ticket with a passed deadline ends escalated_deadline with a
# summary, and its escalated event gives the reason and both numbers.
def test_an_expired_run_escalates_instead_of_crashing(config, ticket, tmp_path):
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    _approaches, _stages = _pipeline_bits()
    stages, _seen = _stages(synth_action="revise")
    audit = AuditLog(tmp_path, "run-deadline")

    now = [1000.0]
    deadline = Deadline(60, clock=lambda: now[0])
    now[0] += 61                       # the ceiling has genuinely passed

    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True, deadline=deadline,
    ))

    assert outcome.status == "escalated_deadline"
    assert outcome.escalation, "escalated with no summary for a human to read"

    events = [e for e in audit.entries() if e["event"] == "escalated"]
    assert events and events[0]["reason"] == "deadline"
    # Both numbers, because "took too long" is not actionable.
    assert "61s elapsed of 60s" in events[0]["detail"]


# Checks that run_ticket with a passed deadline builds nothing.
def test_an_expired_run_does_no_further_work(config, ticket, tmp_path):
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    _approaches, _stages = _pipeline_bits()
    stages, seen = _stages(synth_action="revise")
    audit = AuditLog(tmp_path, "run-deadline-2")

    now = [1000.0]
    deadline = Deadline(60, clock=lambda: now[0])
    now[0] += 61

    asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True, deadline=deadline,
    ))
    assert seen == [], f"built after the ceiling had passed: {seen}"


# Checks that a deadline that has not passed, or None (no ceiling), does not
# escalate and the run does work.
@pytest.mark.parametrize("deadline", [Deadline(60, clock=lambda: 1000.0), None], ids=["live", "none"])
def test_a_live_deadline_or_none_does_not_stop_the_run(config, ticket, tmp_path, deadline):
    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog

    _approaches, _stages = _pipeline_bits()
    stages, seen = _stages(synth_action="revise")
    audit = AuditLog(tmp_path, "run-deadline-3")

    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True, deadline=deadline,
    ))
    assert outcome.status != "escalated_deadline"
    assert seen, "a deadline that has not passed stopped the run from doing anything"


# ------------------------------------------------------------ the defaults

# Checks that the default role ceiling is above the longest legitimate retried
# call (timeout times num_retries) of any configured model.
def test_the_default_role_ceiling_clears_one_retried_call(config):
    worst_call = max(
        spec.timeout * max(spec.num_retries, 1) for spec in config.all_specs()
    )
    assert config.role_timeout_seconds > worst_call, (
        f"role ceiling {config.role_timeout_seconds}s is below the "
        f"{worst_call}s a single retried call may legitimately take")


# Checks that the role and run ceilings are below the unbounded case (a retried
# call times max_iterations_per_agent, and times max_rounds for the run).
def test_the_default_ceilings_are_actually_ceilings(config):
    worst_call = max(
        spec.timeout * max(spec.num_retries, 1) for spec in config.all_specs()
    )
    unbounded = worst_call * config.max_iterations_per_agent
    assert config.role_timeout_seconds < unbounded
    assert config.run_timeout_seconds < unbounded * config.max_rounds


# Checks that the run ceiling is at least the role ceiling.
def test_the_run_ceiling_is_not_below_the_role_ceiling(config):
    assert config.run_timeout_seconds >= config.role_timeout_seconds
