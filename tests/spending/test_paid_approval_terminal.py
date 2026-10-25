# tests/spending/test_paid_approval_terminal.py
# Purpose: Checks that a terminal run spends on a paid API only with the person's approval
#   for it (`harness run --api-spending-limit`), never with the configuration's budget, and
#   that the run's Start check refuses the start when it cannot be made.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The shipped configuration's team is all paid API entries. Without an approval its
# definition approves nothing, and each request of a run is refused where it leaves
# (harness.runtime.dispatch_gate, through the egress proxy), primary and backups alike,
# before anything reaches the stand-in upstream; the entry choice refuses the same entry.
# With the approval the same request is sent. Out in the supervisor (cli._enter_sandbox)
# the Start check refuses the unapproved team, takes the approved one, and refuses the
# start when the check itself raises. Nothing is sent beyond loopback stand-ins; no
# sandbox is started (its start is replaced by a refusal that says the check passed).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.config import load_config
from harness.providers import accounts
from harness.runtime import dispatch_gate
from harness.runtime import proxy as proxy_mod
from harness.workflow import definition as workflow_def
from tests.spending.test_dispatch_gate import _post, upstream  # noqa: F401
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
NOT_APPROVED = "No API spending limit was set for this run."


# The run's billing from the shipped configuration's own team, as a terminal run makes
# it (default_definition from the configuration), with approved_usd the person's limit.
# Returns: (billing, definition).
def _terminal_billing(approved_usd=None):
    from harness.subscription import policy

    cfg = load_config(CONFIG)
    definition = workflow_def.default_definition(cfg, CONFIG, from_config=True,
                                                 approved_usd=approved_usd)
    return policy.RunBilling.from_definition(definition, None), definition


# Sends the builder's first request as a run does: under the run's billing, on its chain's
# primary entry, with the authorization the model client is given (dispatch_gate.for_call).
# Returns: (HTTP status, the entry choice's spending check, the proxy's record of it).
def _builder_request(tmp_path, billing, monkeypatch):
    from harness.agents import chain
    from harness.subscription import policy

    c = billing.chains["builder-a"]
    entry = c.entries[0]
    assert chain.kind_of(entry.route) == "api", "the shipped builder is on a paid API"
    accounts.set_permitted(entry.route, True)
    rts = tw.routes(monkeypatch, connected=(entry.route,))
    held = policy.BILLING.set(billing)
    active = chain.ACTIVE.set(chain.Active(c.agent_id, 0, entry, c.profile))
    try:
        checks = chain.evaluate(c, 0, billing=billing, routes=rts, role="builder")
        auth = dispatch_gate.for_call()
    finally:
        chain.ACTIVE.reset(active)
        policy.BILLING.reset(held)
    with proxy_mod.egress(runs_root=tmp_path, run_id="run-t") as proxy:
        token, _ = proxy.state.mint(role="builder", adapter=entry.route, auth=auth)
        status = _post(proxy, entry.route, token)
    rows = [json.loads(x) for x in (tmp_path / "run-t" / "proxy.jsonl").read_text().splitlines()]
    return status, checks["spending"], rows[-1]


# The configuration's budget is no approval: the team's allowance is $0, the entry choice
# refuses the builder's paid primary, and the dispatch gate refuses its request where it
# leaves, before anything reaches the provider.
def test_an_all_api_terminal_run_without_approval_sends_nothing(tmp_path, upstream,  # noqa: F811
                                                                monkeypatch):
    billing, definition = _terminal_billing()
    assert definition["parameters"]["allowance_approved"] is False
    assert billing.allowance_usd == 0.0
    status, spending, row = _builder_request(tmp_path, billing, monkeypatch)
    assert upstream.seen == [], "nothing reached the provider"
    assert status == 403 and NOT_APPROVED.rstrip(".") in row["reason"], row
    assert not spending.ok and spending.reason == NOT_APPROVED


# The person's own approval, typed for the run, is the run's API spending limit: the same
# request is sent, and the allowance is that amount.
def test_the_persons_terminal_approval_lets_the_same_request_go(tmp_path, upstream,  # noqa: F811
                                                                monkeypatch):
    billing, definition = _terminal_billing(approved_usd=6.5)
    assert (definition["parameters"]["allowance_approved"], definition["parameters"]["run_usd"]) \
        == (True, 6.5)
    assert billing.allowance_usd == 6.5
    status, spending, _row = _builder_request(tmp_path, billing, monkeypatch)
    assert status == 200 and len(upstream.seen) == 1
    assert spending.ok


# An approval above the configuration's ceiling, or not above $0, is refused.
@pytest.mark.parametrize("usd", [0, -1, 40.01])
def test_an_approval_outside_the_configurations_ceiling_is_refused(usd):
    with pytest.raises(workflow_def.WorkflowError, match="at most 40"):
        _terminal_billing(approved_usd=usd)


# The Task Planner conversation's paid primary is billed up to the conversation's own
# limit; a backup there still needs the person's Allow.
def test_the_planner_conversation_keeps_its_own_rule():
    # Returns: whether the dispatch decision lets an Anthropic call at position go, in where
    # (the planner conversation or a run), with approved dollars.
    def ok(position, where, approved=0.0):
        return dispatch_gate.decide("anthropic", state="on", auth=dispatch_gate.Authorization(
            position=position, approved_usd=approved, where=where, in_run=True)).ok

    assert ok(0, "planner") and not ok(1, "planner") and ok(1, "planner", 2.0)
    assert not ok(0, "run") and ok(0, "run", 2.0)
    # Sent by an untrusted process without the field: read as a run's.
    assert dispatch_gate.Authorization.of({"position": 0, "approved_usd": 0}).in_run is True


# Runs the supervisor's start of `harness run --ticket` (cli._enter_sandbox) outside a
# sandbox up to the plan broker, whose call stands for "the Start check passed": no sandbox
# is started.
# Returns: (exit code, what was recorded as the refusal, the supervise calls' definitions).
def _start(tmp_path, monkeypatch, *extra: str):
    from harness import cli
    from harness.runtime import sandbox
    from harness.subscription import broker as plan_broker

    tickets, repo = tmp_path / "tickets", tmp_path / "repo"
    tickets.mkdir(parents=True)
    repo.mkdir(parents=True)
    ticket = tickets / "0001-T-1.md"
    ticket.write_text("# T-1: a task\n\n## Acceptance criteria\n\n- AC1: it works\n")
    # The team's two paid connections are connected (no real key is read).
    tw.routes(monkeypatch, connected=("anthropic", "openai"))
    monkeypatch.setattr(sandbox, "verify", lambda: ["not contained"])
    monkeypatch.setattr(sandbox, "available", lambda: (True, ""))
    monkeypatch.setattr(sandbox, "run_supervised",
                        lambda *a, **k: pytest.fail("a sandboxed run was started"))
    recorded: list[str] = []
    monkeypatch.setattr(cli, "_record_refused_before_sandbox",
                        lambda args, reason: recorded.append(reason))
    supervised: list[dict] = []

    # Stands in for the plan broker the start reaches only after the Start check.
    def supervise(saved, *a, **k):
        supervised.append(saved)
        return {}, "PASSED the Start check", None

    monkeypatch.setattr(plan_broker, "supervise", supervise)
    args = cli.build_parser().parse_args([
        "--config", str(CONFIG), "--tickets-root", str(tickets), "--repo", str(repo),
        "run", "--ticket", str(ticket), *extra])
    args._config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                          "repo_path": repo})
    code = cli._enter_sandbox(args, ["run", "--ticket", str(ticket), *extra])
    return code, recorded, supervised


# From the terminal, the shipped all-API team is not started without the person's approval,
# and is with it (the definition the run is handed carries that approval).
def test_the_start_check_refuses_an_unapproved_terminal_team_and_takes_an_approved_one(
        tmp_path, monkeypatch):
    code, recorded, supervised = _start(tmp_path / "a", monkeypatch)
    assert code == 2 and supervised == []
    assert "Set the API spending limit before starting" in recorded[0]
    code, recorded, supervised = _start(tmp_path / "b", monkeypatch,
                                        "--api-spending-limit", "5")
    assert code == 2 and recorded == ["not started: PASSED the Start check"]
    [saved] = supervised
    assert (saved["parameters"]["allowance_approved"], saved["parameters"]["run_usd"]) \
        == (True, 5.0)


# A Start check that raises refuses the start, saying the check could not be made.
def test_a_start_check_that_raises_refuses_the_start(tmp_path, monkeypatch):
    from harness.workflow import v4

    # Stands in for a check that cannot be made.
    def broken(*a, **k):
        raise RuntimeError("the accounts could not be read")

    monkeypatch.setattr(v4, "availability_problems", broken)
    code, recorded, supervised = _start(tmp_path, monkeypatch, "--api-spending-limit", "5")
    assert code == 2 and supervised == []
    assert "the Start check could not be made (RuntimeError: the accounts could not be read)" \
        in recorded[0]


# The Task Planner conversation's billing is not a run's: its paid primary is sent with no
# run approval, a call there with no chain entry active included (the terminal `harness
# spec`), while the same call under a run's billing is refused.
def test_a_task_planner_conversation_is_not_held_to_a_runs_approval():
    from harness.agents.spec import planner_billing
    from harness.decide.spec_session import Session
    from harness.subscription import policy

    cfg = load_config(CONFIG)
    for billing, sent in ((planner_billing(Session(session_id="s-1", objective="o"), cfg), True),
                          (policy.RunBilling(), False)):
        held = policy.BILLING.set(billing)
        try:
            auth = dispatch_gate.for_call()
        finally:
            policy.BILLING.reset(held)
        assert auth.in_run is not sent
        assert dispatch_gate.decide("anthropic", auth=auth, state="on").ok is sent
