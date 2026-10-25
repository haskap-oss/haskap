# tests/execution/test_chain_execution.py
# Purpose: Checks that a call moves down its agent's ordered backup chain only when an entry
#   becomes unavailable or hits a limit, only to an entry that passes every constraint, and
#   that each step and each exhausted chain is recorded.
# Used by: pytest (scripts/run_tests.py collects it); tests/context/test_api_context_usage.py
#   imports apis, connected and kimi_api; tests/context/test_continuation_paths.py imports
#   OPUS, SONNET, _worktree, apis, connected and kimi_api; tests/loops/test_loop_live_faults.py
#   imports GPT and SONNET; tests/execution/test_chain_start_screen.py uses GPT, KIMI, SONNET,
#   world, apis, connected and kimi_api.
# Nothing the task did (a content filter, a too-long prompt, a bad parameter, an
# unstructured answer) moves a call. The constraints checked at each transition are
# capability, availability, permission, reviewer independence and spending. Calls go
# through the production path (`run_traced_role`): the egress proxy forwards by the
# grant's route, the ledger admits each call, and stand-ins answer
# (tests/support/kimi_standin.py for the Kimi Platform, tests/support/provider_standin.py
# for the Anthropic and OpenAI APIs). Plan routes in a chain are covered against the real
# pinned Claude Code in tests/planning/test_chain_plans.py.

from __future__ import annotations

import contextlib

import pytest

from harness.agents import chain
from harness.agents.chain import ChainExhaustedError
from harness.runtime import confine, sandbox
from harness.subscription import classify, plan_role, policy
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support.chain_world import agent, definition, entry

SONNET, OPUS = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
GPT, KIMI = "openai/gpt-5.6-terra", "kimi/kimi-k3"


# The Anthropic and OpenAI API stand-in behind the egress proxy (cw.Apis); closed after
# the test.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# The Kimi Platform stand-in behind the egress proxy (cw.KimiApi); closed after the test.
@pytest.fixture
def kimi_api(monkeypatch):
    srv = cw.KimiApi(monkeypatch)
    yield srv
    srv.close()


# Saves the Kimi, Anthropic and OpenAI API keys the stand-ins accept, the way a person
# saves them. Provides nothing; depends on both stand-ins.
@pytest.fixture
def connected(apis, kimi_api):
    from harness.runtime import provider_keys

    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])


# Builds a cw.ChainWorld over a definition of `agents`; `allowance`, `run_usd` and
# `on_exhausted` go to the definition, other keywords to ChainWorld.
def world(tmp_path, config, monkeypatch, agents, **kw):
    opts = {k: kw.pop(k) for k in ("allowance", "run_usd", "on_exhausted") if k in kw}
    return cw.ChainWorld(tmp_path, config, definition(agents, **opts), monkeypatch, **kw)


# A scripted reply that calls finish with the stand-in research answer.
def fin():
    return {"tool_call": ("finish", cw.FINISH_RESEARCH)}


# ------------------------------------------------------------------ ordered fallback

# A call whose entries hit a balance, an overload and a quota moves down all three backups
# in the saved order, recording each transition with its cause in the audit and billing.
def test_a_call_moves_down_three_backups_in_the_saved_order(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET), entry("openai", GPT),
        entry("anthropic", OPUS))})
    kimi_api.default = cw.kimi_balance()
    apis.fail["anthropic/claude-sonnet-5"] = cw.overloaded()
    apis.fail["openai"] = cw.insufficient_quota()

    out, _ = w.call("research")

    assert out is not None and len(out.approaches) == 3
    assert w.route_calls() == [("kimi", KIMI), ("anthropic", SONNET), ("openai", GPT),
                               ("anthropic", OPUS)], "each entry once, in the saved order"
    hops = w.transitions()
    assert [(t["from_index"], t["to_index"], t["outcome"]) for t in hops] == [
        (0, 1, "switched"), (1, 2, "switched"), (2, 3, "switched")]
    first, second, third = hops
    assert first["agent_id"] == "research" and first["role"] == "rnd_compare"
    assert (first["from_route"], first["from_model"]) == ("kimi", KIMI)
    assert (first["to_route"], first["to_model"]) == ("anthropic", SONNET)
    assert (first["cause"]["class"] == chain.LIMIT
            and first["cause"]["code"] == "exceeded_current_quota_error")
    assert second["cause"]["kind"] == classify_kind("provider_outage")
    assert third["cause"]["code"] == "openai_insufficient_quota"
    assert all(set(t["constraints"]) == set(chain.CHECKS) for t in hops)
    assert all(t["allowance_admitted"] is True for t in hops), "each API entry was admitted"
    # Each failed entry was asked and nothing outside the chain was: the
    # client library's own retries of a 429 are the only repeats.
    assert 1 <= len(kimi_api.posts) <= 3
    assert {p["body"]["model"] for p in apis.posts("anthropic")} == {
        "claude-sonnet-5", "claude-opus-5"}
    assert apis.posts("anthropic")[-1]["body"]["model"] == "claude-opus-5"
    assert 1 <= len(apis.posts("openai")) <= 3
    # The same transitions are rows of billing.jsonl, and the calls say which
    # route they ran on.
    rows = [r for r in w.billing_rows() if r.get("kind") == "chain_transition"]
    assert [(r["from_index"], r["to_index"]) for r in rows] == [(0, 1), (1, 2), (2, 3)]
    assert {d["route"] for d in w.events("call_dispatched")} == {"kimi", "anthropic", "openai"}
    assert {d["agent_id"] for d in w.events("call_dispatched")} == {"research"}


# Returns: the classify module's constant named `name` in upper case, or `name` itself when
# there is none.
def classify_kind(name):
    from harness.subscription import classify

    return getattr(classify, name.upper(), name)


# A chain whose every entry is at a limit pauses the run as a plan limit, with each entry's
# cause in the pause, the checkpoint and the chain_exhausted record.
def test_a_chain_with_every_entry_limited_pauses_the_run_with_the_reason_of_each(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))}, on_exhausted="save_and_resume")
    kimi_api.default = cw.kimi_balance()
    apis.fail["anthropic"] = cw.credit_balance_low()

    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")

    stop = paused.value
    assert stop.chain["agent"] == "research" and stop.chain["limit"] is True
    assert [(e["index"], e["route"], e["outcome"]) for e in stop.chain["entries"]] == [
        (0, "kimi", "failed"), (1, "anthropic", "failed")]
    assert {e["cause"]["code"] for e in stop.chain["entries"]} == {
        "exceeded_current_quota_error", "anthropic_credit_balance"}
    # The run's lifecycle sees an ordinary plan-limit pause, with the run's own
    # choice of what happens next, and the chain's account in its checkpoint.
    token = policy.BILLING.set(w.billing)          # as inside the run that records it
    try:
        extra = stop.checkpoint_extra()
    finally:
        policy.BILLING.reset(token)
    assert extra["kind"] == "plan_limit" and extra["on_limit"] == "resume_automatically"
    assert extra["chain"] == stop.chain
    [event] = w.events("chain_exhausted")
    assert event["action"] == "paused" and event["agent_id"] == "research"
    assert [e["route"] for e in event["entries"]] == ["kimi", "anthropic"]
    assert [r["kind"] for r in w.billing_rows() if r.get("kind") == "chain_exhausted"] == [
        "chain_exhausted"]
    assert 1 <= len(kimi_api.posts) <= 3 and len(apis.posts("anthropic")) == 1


# A chain whose every key is refused pauses the run through the plan-limit lifecycle with
# reason `credentials`, a key_rejected problem per entry and no reset time, and the keys
# stay recorded as rejected.
def test_a_chain_whose_every_entry_was_refused_its_credentials_pauses_the_run_instead_of_failing(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.runtime import provider_keys

    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = cw.kimi_key_refused()
    apis.fail["anthropic"] = {"status": 401, "error": {"type": "error", "error": {
        "type": "authentication_error", "message": "invalid x-api-key"}}}

    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")

    stop = paused.value
    view = stop.chain
    assert stop.reason == "credentials" and view["limit"] is False and view["connection"] is True
    assert view["reset_at"] is None, "a refused key has no reset time"
    assert [e["cause"]["class"] for e in view["entries"]] == [chain.UNAVAILABLE] * 2
    assert [e["problem"] for e in view["entries"]] == ["key_rejected", "key_rejected"]
    assert stop.failure.kind == "auth_expired", "the lifecycle sees an authentication stop"
    [event] = w.events("chain_exhausted")
    assert event["action"] == "paused" and event["reason"] == "credentials"
    assert [e["route"] for e in event["entries"]] == ["kimi", "anthropic"]
    token = policy.BILLING.set(w.billing)
    try:
        extra = stop.checkpoint_extra()
    finally:
        policy.BILLING.reset(token)
    assert extra["kind"] == "plan_limit" and extra["reason"] == "credentials"
    assert extra["agent"] == "research" and extra["chain"] == view and extra["reset_at"] is None
    # The refused keys are kept as refused: every page that judges the connection says so
    # until the person replaces the key.
    assert provider_keys.status("kimi")["state"] == "rejected"
    assert provider_keys.status("anthropic")["state"] == "rejected"


# A one-entry chain at a balance limit pauses with no transition; the route stays limited
# until Try again is granted, after which a call goes through.
def test_a_single_entry_chain_at_a_balance_limit_pauses_with_no_transition(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent("research", entry("kimi", KIMI))})
    kimi_api.default = cw.kimi_balance()
    with pytest.raises(plan_role.PlanPaused) as stopped:
        w.call("research")
    assert w.transitions() == [] and 1 <= len(kimi_api.posts) <= 3
    assert [e["route"] for e in stopped.value.chain["entries"]] == ["kimi"]
    # The balance is kept beyond the run (harness.providers.api_limits) until the
    # person tops up and says so with Try again, which lets the next call through.
    from harness.providers import accounts

    assert accounts.routes()["kimi"].state == "limited"
    assert accounts.grant_retry("kimi")["granted"]
    kimi_api.default = {"content": "done"}
    w2 = world(tmp_path / "ok", config, monkeypatch, {"research": agent("research", entry("kimi", KIMI))})
    kimi_api.replies = [fin()]
    assert w2.call("research")[0] is not None and w2.transitions() == []


# ------------------------------------------------------------------ what is not a reason

# A content filter, a too-long prompt, a bad parameter or an unstructured answer never
# moves the call to the backup entry.
@pytest.mark.parametrize("step", [
    {"status": 400, "error": {"type": "content_filter",           # content filtered
                              "message": "The request was rejected because it was considered "
                                         "high risk"}},
    {"status": 400, "error": {"type": "invalid_request_error",    # prompt too long
                              "message": "Invalid request: Your request exceeded model token "
                                         "limit: 262144"}},
    {"status": 400, "error": {"type": "invalid_request_error",    # a bad parameter
                              "message": "Invalid request: temperature must be within [0, 1]"}},
    {"content": "I could not decide."},           # never calls finish: an unstructured answer
], ids=["content-filter", "prompt-too-long", "bad-parameter", "no-structured-answer"])
def test_what_the_task_did_never_moves_a_call_to_another_model(
        tmp_path, config, monkeypatch, kimi_api, apis, connected, step):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = step
    kimi_api.replies = []
    with contextlib.suppress(Exception):   # how the call ends is not the question
        w.call("research")
    assert w.transitions() == [] and w.events("chain_exhausted") == []
    assert apis.posts() == [], "the backup was never asked"
    assert {c[0] for c in w.route_calls()} == {"kimi"}


# ------------------------------------------------------------------ connections

# A refused key is recorded as the connection's state, so a second call in the run goes
# straight to the backup without trying the key again.
def test_a_key_the_provider_refuses_is_left_for_the_backup_for_the_rest_of_the_run(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = cw.kimi_key_refused()
    w.call("research")
    w.call("research")                   # the second call does not try the refused key again
    assert len(kimi_api.posts) == 1 and len(apis.posts("anthropic")) == 2
    assert [t["to_route"] for t in w.transitions()] == ["anthropic", "anthropic"]
    again = w.transitions()[1]["cause"]
    # What the first call learned is kept as the connection's own state (the key is
    # refused until it is replaced), which is what the second call finds.
    assert again["class"] == chain.UNAVAILABLE and again["route_state"] == "rejected"


# ------------------------------------------------------------------ constraints at each transition

# With the allowance approved, a plan entry falls back to the paid API entry, the ledger
# admits and charges it, and the move is recorded as an api_fallback billing transition.
def test_with_the_approved_allowance_the_same_chain_continues_on_the_paid_backup(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("claude-code", SONNET), entry("anthropic", SONNET))}, allowance=True)
    out, _ = w.call("research")
    assert out is not None and len(apis.posts("anthropic")) == 1
    [hop] = w.transitions()
    assert hop["constraints"]["spending"] == {"ok": True, "applies": True, "reason": ""}
    assert hop["allowance_admitted"] is True and w.ledger.usd > 0
    # What moved from a plan to API keys is also a billing transition.
    assert [r["to"] for r in w.billing_rows() if "to" in r and r.get("kind") != "chain_transition"] == [
        "api_fallback"]


# When the ledger cannot admit any paid backup, the call ends with BudgetExceeded, each
# paid entry is recorded as skipped, and no API request is made.
def test_an_allowance_the_ledger_cannot_take_is_a_spending_stop_not_a_failure_of_the_models(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("claude-code", SONNET), entry("anthropic", SONNET),
        entry("openai", GPT))}, allowance=True, ceiling=0.0001)
    from harness.record.budget import BudgetExceeded

    with pytest.raises(BudgetExceeded):      # an ordinary spending stop: approve more to go on
        w.call("research")
    assert apis.posts() == [] and w.ledger.usd == 0
    [event] = w.events("chain_exhausted")
    assert event["action"] == "paused"
    refused = [t for t in w.transitions() if t["outcome"] == "skipped"]
    assert [t["to_route"] for t in refused] == ["anthropic", "openai"], \
        "each paid entry is asked of the ledger"
    assert refused[0]["allowance_admitted"] is False


# A reviewer's chain skips an entry in a family that wrote the candidate (independence
# fails) and moves on to the next independent entry.
def test_a_reviewer_is_never_moved_to_a_family_that_wrote_the_candidate(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.models import Role
    from harness.review.families import model_family

    w = world(tmp_path, config, monkeypatch, {"security-reviewer": agent(
        "reviewer-security", entry("openai", GPT), entry("kimi", KIMI), entry("anthropic", SONNET))})
    assert model_family(KIMI) == "moonshot"
    apis.replies["openai"] = [cw.insufficient_quota()]
    apis.default["anthropic"] = {"tool": "finish", "args": {
        "message": "reviewed", "verdict": "pass", "reasoning": "fine", "checked": ["a.py"]}}
    tok = chain.CANDIDATE_FAMILIES.set(frozenset({"moonshot"}))     # the candidate's authors
    try:
        from harness.agents.schemas import VerdictOut

        out, _ = w.call("security-reviewer", role=Role.SECURITY_REVIEWER, schema=VerdictOut,
                        stage="review", message="Review.")
    finally:
        chain.CANDIDATE_FAMILIES.reset(tok)

    assert out is not None and out.verdict == "pass"
    assert kimi_api.posts == [], "the candidate's own family was never asked to review it"
    skipped, switched = w.transitions()
    assert skipped["outcome"] == "skipped" and skipped["to_route"] == "kimi"
    assert skipped["constraints"]["independence"]["ok"] is False
    assert switched["outcome"] == "switched" and switched["to_route"] == "anthropic"
    assert switched["from_route"] == "openai", "the entry that stopped is the one it moved from"
    assert w.route_calls() == [("openai", GPT), ("anthropic", SONNET)]


# An agent whose profile needs image input skips a backup model without image input
# (capability fails) and moves to the next entry.
def test_capability_keeps_a_role_that_needs_images_off_a_model_that_has_none(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents.schemas import CompareOut
    from harness.models import Role

    # The profile (what the agent is for) says the role needs image input; the
    # GLM Coding Plan model in the middle of its chain has none.
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "visual-inspector", entry("openai", GPT), entry("glm-coding", "glm-coding/glm-5.3"),
        entry("anthropic", SONNET))})
    apis.replies["openai"] = [cw.insufficient_quota()]
    out, _ = w.call("research", role=Role.RND_COMPARE, schema=CompareOut)
    assert out is not None and w.events("plan_call") == []
    skipped, switched = w.transitions()
    assert skipped["to_route"] == "glm-coding"
    assert skipped["constraints"]["capability"]["ok"] is False
    assert "image" in skipped["constraints"]["capability"]["reason"].lower()
    assert switched["to_route"] == "anthropic"


# ------------------------------------------------------------------ a team

# With and without the allowance, every API call a team makes is either an API-assigned
# agent's primary or a paid backup listed in chain.routing_summary for the same chains;
# without the allowance no API call is made at all, an API-assigned primary's included
# (the run's budget is no approval: Start refuses such a team, and dispatch does too).
def test_the_routing_summary_agrees_with_what_a_team_does(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    agents = {
        "research": agent("research", entry("claude-code", SONNET), entry("anthropic", SONNET)),
        "coordinator": agent("coordinator", entry("openai", GPT), entry("anthropic", OPUS)),
        "dependency-check": agent("dependency-check", entry("claude-code", SONNET),
                                  entry("chatgpt", GPT)),
    }
    for allowance in (True, False):
        d = definition(agents, allowance=allowance)
        summary = chain.routing_summary(d)
        w = cw.ChainWorld(tmp_path / f"a{allowance}", config, d, monkeypatch)
        apis.srv.posts.clear()
        apis.replies = {"anthropic": [], "openai": []}
        outcomes = {}
        for who in ("research", "coordinator", "dependency-check"):
            try:
                w.call(who)
                outcomes[who] = "ok"
            except Exception as exc:  # noqa: BLE001 - the end of a chain is the question
                outcomes[who] = type(exc).__name__
        used = {(c[0]) for c in w.route_calls()}
        api_assigned = {a["agent"] for a in summary["api_assigned"]}
        possible = {(r["agent"], r["route"], r["model"]) for r in summary["possible_api_routes"]}
        assert api_assigned == {"coordinator"}
        # Every API call the run made was either an API-assigned agent's own
        # or one of the summary's possible paid backups; without the allowance
        # no possible route was used.
        for dispatched in w.events("call_dispatched"):
            who = dispatched["agent_id"]
            on_primary = who in api_assigned and dispatched["entry_index"] == 0
            assert on_primary or (who, dispatched["route"], dispatched["model"]) in possible
        backups_used = [d for d in w.events("call_dispatched") if d["entry_index"] > 0]
        assert bool(backups_used) is allowance
        assert summary["requires_allowance"] is True
        assert summary["allowance_usd"] == (3.0 if allowance else None)
        assert ("openai" in used) is allowance and (("anthropic" in used) is allowance)
        assert (outcomes["coordinator"] == "ok") is allowance, outcomes


# ------------------------------------------------------------------ work that a limit cut short

# Creates a git repository with one commit under `tmp_path` and a worktree of it on a run
# branch. Returns: the worktree from git_ops.create_worktree.
def _worktree(tmp_path):
    import subprocess

    from harness.runtime import git_ops

    repo = tmp_path / "copy"
    repo.mkdir(parents=True)
    for args in (("init", "-q", "-b", "main"),):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("print('hi')\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"],
                   cwd=repo, check=True, capture_output=True)
    return git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                   branch="harness/run-chain/aaaaaaaaaa", base_ref="HEAD")


# A builder cut short by a limit keeps its work in the worktree, the next entry is told of
# the earlier attempt, and both models count as the candidate's authors.
@pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                    reason="the confined shell needs bubblewrap and Landlock ABI 6")
def test_a_builder_cut_short_by_a_limit_hands_its_work_to_the_next_entry_and_both_are_authors(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    wt = _worktree(tmp_path)
    w = world(tmp_path, config, monkeypatch, {"builder-a": agent(
        "builder", entry("anthropic", SONNET), entry("anthropic", OPUS))})
    apis.replies["anthropic"] = [{"tool": "terminal",
                                  "args": {"command": "echo partial > partial.txt"}}]
    apis.fail["anthropic/claude-sonnet-5"] = cw.overloaded()
    apis.default["anthropic"] = {"tool": "finish", "args": {
        "message": "done", "implemented": True, "what_changed": "finished it"}}
    used: list = []

    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path, entries_used=used)

    assert out is not None and out.implemented
    assert (wt.path / "partial.txt").read_text().strip() == "partial", "what it did stays"
    # Both models wrote this candidate: the one that was cut short did work.
    assert [e.model for e in used] == [SONNET, OPUS]
    [hop] = w.transitions()
    assert hop["cause"]["class"] == chain.LIMIT and hop["to_model"] == OPUS
    # The entry that took over was told what the one before it did.
    last = apis.posts("anthropic")[-1]["body"]
    first_user = next(m for m in last["messages"] if m["role"] == "user")["content"]
    text = first_user if isinstance(first_user, str) else " ".join(
        b.get("text", "") for b in first_user if isinstance(b, dict))
    assert "earlier attempt" in text and "Add notes." in text
    # And the candidate's authors, for the reviewer's independence, are both.
    from harness.models import BuildResult, Diff, SuiteResults

    built = BuildResult(
        builder_id="builder-a", approach_id="A1", branch="b", model=OPUS, family="anthropic",
        ran=tuple(e.model for e in used), diff=Diff(patch="", files=(), lines_changed=0),
        test_results=SuiteResults(passed=True, command="x", summary="x"), worktree_path="w")
    assert built.authoring_families == {"anthropic"}
    mixed = built.model_copy(update={"ran": (KIMI, OPUS)})
    assert mixed.authoring_families == {"anthropic", "moonshot"}


# chain.agent_for picks the agent from the role, a builder's slot in the team, or the
# agent named by CURRENT_AGENT.
def test_the_agent_a_call_is_comes_from_its_role_and_a_builders_place_in_the_team(config):
    chains = chain.chains_of(definition({
        "builder-b": agent("builder", entry("openai", GPT))})["parameters"])
    # config.builders ids are builder-a, builder-b, builder-c, in team order.
    assert chain.agent_for(chains, "builder", builder_id="builder-b",
                           builders=config.builders) == "builder-b"
    assert chain.agent_for(chains, "builder", builder_id="builder-c",
                           builders=config.builders) is None, "no third slot"
    assert chain.agent_for(chains, "rnd_compare") == "research"
    assert chain.agent_for(chains, "architecture_reviewer") == "design-reviewer"
    tok = chain.CURRENT_AGENT.set("builder-a.h1")
    try:
        assert chain.agent_for(chains, "helper") == "builder-a.h1", "a call site names its own"
    finally:
        chain.CURRENT_AGENT.reset(tok)


# A call for an agent the run's definition does not declare is refused (PlanRefused)
# rather than run on the chain it was handed, and no request is sent.
def test_an_agent_the_run_does_not_declare_gets_no_model_chosen_for_it(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents.schemas import CompareOut
    from harness.models import Role

    w = world(tmp_path, config, monkeypatch, {"research": agent("research", entry("kimi", KIMI))})
    w.chains["coordinator"] = chain.AgentChain("coordinator", "coordinator", "synthesizer",
                                               (chain.Entry("openai", GPT),))
    with pytest.raises(plan_role.PlanRefused):
        w.call("coordinator", role=Role.SYNTHESIZER, schema=CompareOut)
    assert kimi_api.posts == [] and apis.posts() == []


# chain_transition, chain_exhausted and call_dispatched records parse as declared events
# and serialise back under the same event name.
def test_every_chain_event_is_a_declared_event_that_reads_back(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.record import events

    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = cw.kimi_balance()
    w.call("research")
    kimi_api.default = cw.kimi_balance()
    apis.fail["anthropic"] = cw.overloaded()
    with pytest.raises(plan_role.PlanPaused):
        w.call("research", message="again")
    for name in ("chain_transition", "chain_exhausted"):
        rows = w.events(name)
        assert rows
        for row in rows:
            event = events.parse(row)
            assert event.to_record(w.run_id)["event"] == name
    dispatched = [events.parse(r) for r in w.events("call_dispatched")]
    assert {d.route for d in dispatched} >= {"kimi", "anthropic"}


# A chain exhausted on refused keys says auth: it pauses for the credentials (an
# authentication failure, not a limit) and names each entry's problem as a refused key.
# It keeps each provider's own error text in the entries' causes and in the pause.
def test_a_chain_that_ran_out_on_refused_keys_keeps_the_providers_words_and_says_auth(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = cw.kimi_key_refused()
    apis.fail["anthropic"] = {"status": 401, "error": {"type": "error", "error": {
        "type": "authentication_error", "message": "invalid x-api-key"}}}
    with pytest.raises(plan_role.PlanPaused) as stopped:
        w.call("research")
    assert stopped.value.reason == "credentials" and stopped.value.chain["limit"] is False
    assert stopped.value.failure.kind == classify.AUTH
    assert [e["problem"] for e in stopped.value.chain["entries"]] == ["key_rejected",
                                                                      "key_rejected"]
    details = [e["cause"].get("detail", "") for e in stopped.value.chain["entries"]]
    assert all(details) and "invalid x-api-key" in " ".join(details)
    assert "invalid x-api-key" in stopped.value.failure.detail or "invalid x-api-key" in str(
        stopped.value.chain)


# One refused key and one limit pause for the limit (reason `limit`), and the record still
# names the refused key's problem.
def test_one_entry_refused_its_key_and_another_at_a_limit_pauses_for_the_limit_and_names_both(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI), entry("anthropic", SONNET))})
    kimi_api.default = cw.kimi_key_refused()
    apis.fail["anthropic"] = cw.credit_balance_low()
    with pytest.raises(plan_role.PlanPaused) as mixed:
        w.call("research")
    assert mixed.value.reason == "limit" and mixed.value.chain["limit"] is True
    assert [e["problem"] for e in mixed.value.chain["entries"]] == ["key_rejected", "balance"]


# A chain exhausted on a model the route does not serve is a ChainExhaustedError, not a
# pause, and its message names the agent and the connection, not the agent id.
def test_a_chain_that_ran_out_for_a_reason_that_is_not_the_persons_to_fix_still_fails(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents import chain as chain_mod

    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("kimi", KIMI))})
    c = w.chains["research"]
    tried = [chain_mod.Tried(0, c.entries[0], "failed", chain_mod.Cause(
        chain_mod.UNAVAILABLE, "model_unsupported", "resource_not_found_error",
        "Not found the model"))]
    view = chain_mod.exhausted_view(c, tried)
    assert view["connection"] is False and view["limit"] is False
    err = chain_mod.exhausted(c, tried, role="rnd_compare", stage="compare")
    assert isinstance(err, ChainExhaustedError)
    assert "research" not in str(err).replace("Research", "") and "on Kimi Platform" in str(err)


# ------------------------------------------------------------------ per-agent lead instructions

LEAD = "LEAD-BUILDER-INSTRUCTIONS: split the work among helpers and integrate it."


# A config with LEAD as the builder variant's instructions and a world with a lead builder
# (builder-a) beside a plain builder (builder-b). Returns: (config, ChainWorld).
def _lead_team(tmp_path, config, monkeypatch):
    cfg = config.model_copy(update={"variant_instructions": {"builder": LEAD}})
    return cfg, world(tmp_path, cfg, monkeypatch, {
        "builder-a": agent("lead-builder", entry("anthropic", SONNET)),
        "builder-b": agent("builder", entry("anthropic", OPUS))})


# The variant's instructions are keyed by engine role but go only to the agent whose
# profile is the lead builder, so they also change that agent's conversation key; a run
# without chains keeps them for the role.
def test_a_lead_builders_instructions_go_to_that_agent_and_not_to_the_plain_builder_beside_it(
        tmp_path, config, monkeypatch):
    from harness.agents import roles
    from harness.models import Role
    from harness.subscription import policy as pol

    cfg, w = _lead_team(tmp_path, config, monkeypatch)
    token = pol.BILLING.set(w.billing)
    try:
        lead = roles.role_instructions(Role.BUILDER, cfg, "builder-a")
        plain = roles.role_instructions(Role.BUILDER, cfg, "builder-b")
        # Inside a call, the entry it is on says which agent it is.
        tok = chain.ACTIVE.set(chain.Active("builder-b", 0, chain.Entry("anthropic", OPUS)))
        try:
            inside = roles.role_instructions(Role.BUILDER, cfg)
        finally:
            chain.ACTIVE.reset(tok)
    finally:
        pol.BILLING.reset(token)
    assert LEAD in lead and LEAD not in plain and inside == plain
    key = roles.conversation_key
    from harness.agents.schemas import BuilderOut

    assert key(Role.BUILDER, SONNET, BuilderOut, "x", instructions=lead) != key(
        Role.BUILDER, SONNET, BuilderOut, "x", instructions=plain)
    # A run without chains keeps the role's addition for the role, as it was.
    assert LEAD in roles.role_instructions(Role.BUILDER, cfg)


# When the team calls both builders, only the lead builder's request carries the lead
# instructions.
@pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                    reason="the confined shell needs bubblewrap and Landlock ABI 6")
def test_each_builder_is_told_its_own_prompt_when_the_team_calls_them(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    _cfg, w = _lead_team(tmp_path, config, monkeypatch)
    apis.default["anthropic"] = {"tool": "finish", "args": {
        "message": "done", "implemented": True, "what_changed": "x"}}
    for slot, model in (("builder-a", SONNET), ("builder-b", OPUS)):
        wt = _worktree(tmp_path / slot)
        w.call(slot, role=Role.BUILDER, schema=BuilderOut, stage="build", message=f"Do {slot}.",
               workspace=wt.path)
    import json

    said = {p["body"]["model"]: LEAD in json.dumps(p["body"]) for p in apis.posts("anthropic")}
    assert said == {"claude-sonnet-5": True, "claude-opus-5": False}
