# tests/execution/test_paused_recovery_rules.py
# Purpose: Checks the rules for recovering a paused agent on records and functions alone (no
#   runtime): what an entry's failure says about its connection, when an exhausted chain pauses
#   or fails, how an approved allowance is bounded and applied, and how a chain move reads.
# Used by: pytest (scripts/run_tests.py collects it).
# A pause is what a person can put right (a key, a sign-in, a plan, a wait); anything else is a
# failure. Both are named by agent and connection, never by the ids a record carries.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents.chain import Cause, Entry, Tried
from harness.record import checkpoints, events
from harness.subscription import classify, continuation, policy
from harness.ui import reader
from tests.support import audit_fixture as af
from tests.support import trouble_world as tw

PLAN = Entry("glm-coding", "glm-coding/glm-5.3")
API = Entry("glm", "glm/glm-5.3")


# Returns a builder AgentChain for builder-a over the given entries.
def agent_chain(*entries: Entry):
    return chain_mod.AgentChain("builder-a", "builder", "builder", tuple(entries))


# Returns a failed Tried for the entry with a Cause of the given class (UNAVAILABLE by
# default), kind, code and label.
def failed(entry: Entry, kind: str, code: str = "", label: str = "x", klass=chain_mod.UNAVAILABLE):
    return Tried(0, entry, "failed", Cause(klass, kind, code, label))


# Returns a Tried that skipped the entry because its route was unavailable in the given state.
def skipped(entry: Entry, state: str):
    return Tried(1, entry, "skipped", Cause(chain_mod.UNAVAILABLE, "route_unavailable",
                                            "availability", "x", route_state=state))


# chain.problem_of names the connection problem an entry's cause shows on each route, and
# needs_connection holds exactly for the problems in CONNECTION_PROBLEMS.
@pytest.mark.parametrize("route,cause,problem", [
    ("glm", Cause(chain_mod.UNAVAILABLE, classify.AUTH, "zai_auth_failed"), "key_rejected"),
    ("glm-coding", Cause(chain_mod.UNAVAILABLE, classify.AUTH, "zai_plan_expired"), "plan_expired"),
    ("claude-code", Cause(chain_mod.UNAVAILABLE, classify.AUTH, ""), "signed_out"),
    ("chatgpt", Cause(chain_mod.UNAVAILABLE, classify.AUTH, ""), "signed_out"),
    ("glm", Cause(chain_mod.UNAVAILABLE, "route_unavailable", "availability", route_state="not_connected"),
     "not_connected"),
    ("glm-coding", Cause(chain_mod.UNAVAILABLE, "route_unavailable", "availability",
                         "Z.ai says the GLM Coding Plan has expired.", route_state="expired"),
     "plan_expired"),
    ("claude-code", Cause(chain_mod.UNAVAILABLE, "route_unavailable", "availability", "Claude ended it",
                          route_state="expired"), "signed_out"),
    ("glm", Cause(chain_mod.LIMIT, classify.EXHAUSTED, "zai_no_balance_api"), "balance"),
    ("glm-coding", Cause(chain_mod.LIMIT, classify.EXHAUSTED, "zai_usage_limit"), "limit"),
    ("glm", Cause(chain_mod.LIMIT, classify.LIMITED, "zai_rate_limit"), "rate"),
    ("glm", Cause(chain_mod.UNAVAILABLE, classify.UNSUPPORTED, "zai_unknown_model"), "unsupported"),
])
def test_what_an_entrys_cause_says_about_its_connection(route, cause, problem):
    assert chain_mod.problem_of(route, cause) == problem
    assert chain_mod.needs_connection(route, cause) is (problem in chain_mod.CONNECTION_PROBLEMS)


# An exhausted chain pauses for credentials when keys are rejected or a route is not connected,
# and for a limit (with its reset) when one is among the reasons; what no key or wait puts
# right is a ChainExhaustedError. Each is said by agent and connection names, not ids.
def test_a_limit_or_a_connection_the_person_must_fix_pauses_and_nothing_else_does():
    c = agent_chain(PLAN, API)
    refused = [failed(PLAN, classify.AUTH, "zai_auth_failed"), failed(API, classify.AUTH, "zai_auth_failed")]
    stop = chain_mod.exhausted(c, refused, role="builder", stage="build")
    assert stop.reason == "credentials" and stop.failure.kind == classify.AUTH
    assert stop.chain["connection"] is True and stop.chain["limit"] is False
    assert "builder-a" not in str(stop) and "glm-coding" not in str(stop), "said by name"
    assert "GLM Coding Plan" in str(stop) and "key rejected" in str(stop)
    # A limit among the reasons: the earliest reset, and the pause is for the limit.
    limited = [Tried(0, PLAN, "failed", Cause(chain_mod.LIMIT, classify.EXHAUSTED, "zai_usage_limit",
                                              "limit", reset_at=4_102_444_800.0)), refused[1]]
    stop = chain_mod.exhausted(c, limited, role="builder", stage="build")
    assert stop.reason == "limit" and stop.chain["reset_at"] == 4_102_444_800.0
    # A not-connected route that was skipped is the person's to connect.
    stop = chain_mod.exhausted(c, [skipped(PLAN, "not_connected"), skipped(API, "rejected")],
                               role="builder", stage="build")
    assert stop.reason == "credentials"
    # What no key or wait puts right is a failure, with the connection named.
    err = chain_mod.exhausted(c, [failed(API, classify.UNSUPPORTED, "zai_unknown_model", "gone")],
                              role="builder", stage="build")
    assert isinstance(err, chain_mod.ChainExhaustedError)
    assert str(err).startswith("No model in Builder's chain could run it")
    assert "GLM API" in str(err) and "glm/glm-5.3" not in str(err) and "builder-a" not in str(err)


# A run failed by an exhausted chain is headed by the agent's name, unlike the same run_failed
# without the chain's record, and its detail holds no agent or model ids.
def test_a_failure_of_a_chain_is_headed_by_the_agent_not_as_a_harness_fault(tmp_path):
    log, run = tw.start(tmp_path, "run-chain-failed")
    log.record(af.round_start(1))
    c = agent_chain(API)
    err = chain_mod.exhausted(c, [failed(API, classify.UNSUPPORTED, "zai_unknown_model", "gone")],
                              role="builder", stage="build")
    log.record(events.ChainExhausted(agent_id="builder-a", profile="builder", role="builder",
                                     stage="build", entries=err.view["entries"], action="failed"))
    log.record(events.RunFailed(stage="build", outcome="error", detail=str(err)))
    log.record(af.run_end())
    out = reader.live_view(run)["outcome"]
    assert out["status"] == "run_failed"
    from harness.runtime.agent_profiles import BY_ID

    assert BY_ID["builder"].name in out["reason"], "headed by the agent"
    # Not as the application's own fault is headed: the same failure without the
    # chain's record.
    flog, frun = tw.start(tmp_path, "run-fault")
    flog.record(af.round_start(1))
    flog.record(events.RunFailed(stage="build", outcome="error", detail=str(err)))
    flog.record(af.run_end())
    fault = reader.live_view(frun)["outcome"]
    assert fault["status"] == "run_failed" and out["reason"] != fault["reason"]
    assert "builder-a" not in out["detail"] and "glm/glm-5.3" not in out["detail"]


# ------------------------------------------------------------------ one allowance, approved more

# Writes the run tmp_path/run-cp paused at a plan_limit checkpoint with the given envelope,
# working allowance and spend, and records the budget_checkpoint event.
# Returns: the run directory.
def checkpoint_run(tmp_path: Path, *, envelope=0.5, working=0.5, spent=0.0) -> Path:
    log, run = tw.start(tmp_path, "run-cp")
    log.record(af.round_start(1))
    cp = checkpoints.write(run, {"ticket_id": "T-1", "round": 1, "stage": "build", "detail": "x",
                                 "envelope_usd": envelope, "working_usd": working,
                                 "spend": {"usd": spent}, "kind": "plan_limit",
                                 "failure": {"kind": "allowance_exhausted"}})
    log.record(events.BudgetCheckpoint(
        ticket_id="T-1", round=1, stage="build", checkpoint_id=cp["checkpoint_id"], sha256=cp["sha256"],
        path=cp["path"], detail="x", recorded_usd=spent, envelope_usd=envelope, working_usd=working))
    return run


# An approval of more allowance refuses negative, oversized, boolean and string amounts,
# records one approval raising the envelope, answers a second key with that standing approval,
# and refuses a total above three base allowances.
def test_more_allowance_is_bounded_like_any_approval_and_recorded_once(tmp_path):
    run = checkpoint_run(tmp_path)
    cp = checkpoints.latest(run)
    ids = {"checkpoint_id": cp["checkpoint_id"], "checkpoint_sha": cp["sha256"]}
    for bad in (-1, 0.51, True, "0.2"):
        with pytest.raises(checkpoints.AuthorisationError):
            checkpoints.continue_plan(run, key=f"k-{bad}", add_usd=bad, base_usd=0.5, **ids)
    rec = checkpoints.continue_plan(run, key="k-ok", add_usd=0.25, base_usd=0.5, **ids)
    assert (rec["state"], rec["how"], rec["amount_usd"]) == ("approved", "plan", 0.25)
    assert (rec["envelope_before"], rec["envelope_after"]) == (0.5, 0.75)
    again = checkpoints.continue_plan(run, key="k-other", add_usd=0.5, base_usd=0.5, **ids)
    assert again["already"] is True and again["approval_id"] == rec["approval_id"]
    assert len(checkpoints.records(run)) == 1
    # No more than three base allowances in total.
    run2 = checkpoint_run(tmp_path / "two", envelope=1.4, working=1.4)
    cp2 = checkpoints.latest(run2)
    with pytest.raises(checkpoints.AuthorisationError, match="above"):
        checkpoints.continue_plan(run2, checkpoint_id=cp2["checkpoint_id"], checkpoint_sha=cp2["sha256"],
                                  key="k", add_usd=0.2, base_usd=0.5)


# RunBilling's allowance starts at the approved one, rises to an approval's envelope_after but
# never falls, and stays zero for a run with no allowance approved.
def test_run_billings_allowance_rises_to_an_approvals_envelope_and_never_falls(tmp_path):
    from harness.agents.chain import approved_allowance
    from tests.support.chain_world import agent, definition, entry

    d = definition({"builder-a": agent("builder", entry("glm-coding", "glm-coding/glm-5.3"),
                                       entry("glm", "glm/glm-5.3"))}, allowance=True, run_usd=0.5)
    b = policy.RunBilling.from_definition(d, None)
    assert b.allowance_usd == approved_allowance(d["parameters"]) == 0.5
    assert b.apply_approval(None) == 0.5
    assert b.apply_approval({"envelope_after": 0.5}) == 0.5, "no more was approved"
    assert b.apply_approval({"envelope_after": 0.75}) == 0.75 and b.allowance_usd == 0.75
    assert b.apply_approval({"envelope_after": 0.6}) == 0.75, "an approval never lowers it"
    # A run with no allowance approved has none to raise, whatever an approval says.
    none = policy.RunBilling.from_definition(
        definition({"builder-a": agent("builder", entry("glm-coding", "glm-coding/glm-5.3"),
                                       entry("glm", "glm/glm-5.3"))}, allowance=False), None)
    assert none.apply_approval({"envelope_after": 2.0}) == 0.0


# continuation._figures gives approved, spent (with unresolved), left (from the working
# allowance) and reserve from the checkpoint; without a spend snapshot it uses the pause's record.
def test_the_allowance_figures_are_one_set_and_exclude_the_reserve_from_what_is_left():
    f = continuation._figures({"envelope_usd": 0.5, "working_usd": 0.45,
                               "spend": {"usd": 0.1, "unresolved_usd": 0.02}},
                              {"allowance": {"needed_usd": {"glm|glm/glm-5.3": 0.09}}})
    assert f["approved_usd"] == 0.5 and f["spent_usd"] == pytest.approx(0.12)
    assert f["left_usd"] == pytest.approx(0.33) and f["reserve_usd"] == pytest.approx(0.05)
    assert f["needed_usd"] == {"glm|glm/glm-5.3": 0.09}
    # A checkpoint with no ledger snapshot says what the pause recorded, and nothing invented.
    g = continuation._figures({"envelope_usd": 0.5, "working_usd": 0.5},
                              {"allowance": {"left_usd": 0.5, "spent_usd": 0.0}})
    assert (g["approved_usd"], g["spent_usd"], g["left_usd"]) == (0.5, 0.0, 0.5)


# ------------------------------------------------------------------ a move along a chain

# A chain_transition reads with the agent's and connections' names and the cause, and a skipped
# paid move gives the spending constraint's reason; no route or agent ids appear.
def test_a_move_along_a_chain_reads_with_the_agent_the_connections_and_the_cause():
    row = {"event": "chain_transition", "ts": "2026-10-09T10:00:00+00:00", "agent_id": "builder-a",
           "profile": "builder", "from_route": "claude-code", "from_model": "anthropic/claude-sonnet-5",
           "to_route": "glm-coding", "to_model": "glm-coding/glm-5.3", "outcome": "switched",
           "cause": {"class": "limit", "kind": "allowance_exhausted", "code": "", "label": "Plan usage limit",
                     "reset_at": 4_102_444_800.0}, "constraints": {}}
    [m] = continuation.transitions_view([row], None)
    assert (m["agent"], m["from"], m["to"], m["what"]) == (
        "Builder", "Claude subscription", "GLM Coding Plan", "usage limit")
    assert m["reset_at"] == 4_102_444_800.0 and m["paid"] is False
    blocked = {**row, "outcome": "skipped", "to_route": "glm", "to_model": "glm/glm-5.3",
               "constraints": {"spending": {"ok": False, "applies": True,
                                            "reason": "No API allowance was approved for this run."}}}
    [w] = continuation.transitions_view([blocked], None)
    assert w["outcome"] == "skipped" and w["to"] == "GLM API" and w["paid"] is True
    assert w["why"] == "No API allowance was approved for this run."
    text = json.dumps([m["agent"], m["from"], m["to"], m["what"], w["why"]])
    for gone in ("builder-a", "claude-code", "glm-coding"):
        assert gone not in text
