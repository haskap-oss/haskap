# tests/planning/test_chain_policy.py
# Purpose: Checks the rules of model chains: what moves a call to the next entry, what each next
#   entry must satisfy, what the Start screen reads from the frozen chains and where a call is
#   billed.
# Used by: pytest (scripts/run_tests.py collects it).
# No runtime and no request: the rules themselves (harness.agents.chain, the subscription billing
# policy and broker). Their execution through the production path and the stand-ins is
# tests/execution/test_chain_execution.py.

from __future__ import annotations

import json

import pytest

from harness.agents import chain
from harness.providers import limits, zai
from harness.subscription import classify, policy
from tests.support.chain_world import agent, definition, entry

F = classify.Failure


# ------------------------------------------------------------------ the reasons to move

# Limits (usage, balance, rate, lasting outage) move a call as LIMIT; refused or unknown routes and
# models move it as UNAVAILABLE.
@pytest.mark.parametrize("failure, klass", [
    # Limits: a confirmed usage limit, a balance used up, a rate limit or an
    # outage that is still there after the bounded retries.
    (F(classify.EXHAUSTED, "usage limit", 429, "usageLimitExceeded"), chain.LIMIT),
    (F(classify.EXHAUSTED, "balance", 429, "zai_no_balance_api"), chain.LIMIT),
    (F(classify.LIMITED, "slow down", 429, "zai_rate_limit"), chain.LIMIT),
    (F(classify.RATE_UNKNOWN, "429", 429), chain.LIMIT),
    (F(classify.OUTAGE, "overloaded", 529), chain.LIMIT),
    # Unavailable: the route disconnected or refused, the model not served.
    (F(classify.AUTH, "expired", 401), chain.UNAVAILABLE),
    (F(classify.UNSUPPORTED, "no such model", 404), chain.UNAVAILABLE),
    (F(classify.REFUSED, "plan conditions", 403, "zai_no_balance_plan"), chain.UNAVAILABLE),
    (F(classify.REFUSED, "no access", 403), chain.UNAVAILABLE),
])
def test_what_a_chain_leaves_an_entry_for(failure, klass):
    cause = chain.cause_of(failure)
    assert cause is not None and cause.klass == klass
    assert cause.kind == failure.kind and cause.code == failure.code


# Failures that are the task's own (step bound, long prompt, content filter, bad request, a turn
# failing without a reason) never move a call.
@pytest.mark.parametrize("failure", [
    F(classify.ROLE, "the step bound", None, "haskapRequestBound"),
    F(classify.ROLE, "prompt too long", 400, "zai_prompt_too_long"),
    F(classify.REFUSED, "content filter", 400, "zai_content_filter"),
    F(classify.REFUSED, "a parameter is invalid", 400, "zai_bad_parameter"),
    F(classify.REFUSED, "cyber policy", 403, "cyberPolicy"),
    F(classify.REFUSED, "bad request", 400),
    F(classify.AMBIGUOUS, "the turn failed without a reason"),
    None,
])
def test_what_is_the_tasks_and_never_moves_a_call(failure):
    assert chain.cause_of(failure) is None


# Every documented Z.ai business code is decided by its failure kind, not its wording: limits and
# sign-ins move a call, bad requests and filtered answers do not, and a usage-window code moves
# only on the Coding Plan.
def test_every_documented_zai_code_is_decided_by_its_kind_not_by_its_wording():
    moves, stays = [], []
    for code in zai.CODES:
        for route in ("glm", "glm-coding"):
            f = zai.classify(429, {"error": {"code": code, "message": "x"}}, route=route)
            (moves if chain.cause_of(f) else stays).append((code, route))
    assert ("1308", "glm-coding") in moves and ("1302", "glm") in moves
    assert ("1113", "glm") in moves and ("1000", "glm") in moves and ("1309", "glm-coding") in moves
    assert ("1301", "glm") in stays and ("1261", "glm") in stays and ("1210", "glm") in stays
    # A usage window is the Coding Plan's: on the API the same code is a refusal.
    assert ("1308", "glm") in stays


# OpenAI and Anthropic balances, missing models and outages are classified from their own error
# words; an undocumented 429 is not a balance and a plain bad request stays the task's.
def test_the_other_providers_balances_and_missing_models_are_read_from_their_own_words():
    openai = limits.classify_http("openai", 429, {"error": {
        "type": "insufficient_quota", "code": "insufficient_quota", "message": "quota"}})
    assert openai.kind == classify.EXHAUSTED and openai.label == "OpenAI balance used up"
    plain = limits.classify_http("openai", 429, {"error": {"message": "slow down"}})
    assert plain.kind == classify.RATE_UNKNOWN, "an undocumented 429 is not a balance"
    anthropic = limits.classify_http("anthropic", 400, {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API."}})
    assert anthropic.kind == classify.EXHAUSTED and anthropic.code == "anthropic_credit_balance"
    other_400 = limits.classify_http("anthropic", 400, {"type": "error", "error": {
        "type": "invalid_request_error", "message": "messages: roles must alternate"}})
    assert chain.cause_of(other_400) is None, "a bad request is the task's"
    assert limits.classify_http("anthropic", 404, {"error": {
        "type": "not_found_error", "message": "model: x"}}).kind == classify.UNSUPPORTED
    assert limits.classify_http("anthropic", 529, {"error": {
        "type": "overloaded_error", "message": "Overloaded"}}).kind == classify.OUTAGE


# ------------------------------------------------------------------ the frozen chains

# Returns: Three agents' chains (research mixing plan and API entries, an API coordinator, a
#   plan-only builder).
def two_agents():
    return {
        "research": agent("research", entry("glm-coding", "glm-coding/glm-5.3"),
                          entry("kimi", "kimi/kimi-k3"),
                          entry("claude-code", "anthropic/claude-sonnet-5")),
        "coordinator": agent("coordinator", entry("anthropic", "anthropic/claude-sonnet-5"),
                             entry("openai", "openai/gpt-5.6-terra")),
        "builder-a": agent("builder", entry("chatgpt", "openai/gpt-5.6-terra")),
    }


# Chains are read in order from the definition's agents; a definition without agents (or with
# empty chains) has none and is not in chain mode.
def test_chains_are_read_in_order_from_the_definition_and_a_definition_without_agents_has_none():
    chains = chain.chains_of(definition(two_agents())["parameters"])
    assert [e.route for e in chains["research"].entries] == ["glm-coding", "kimi", "claude-code"]
    assert chains["research"].role == "rnd_compare" and chains["builder-a"].role == "builder"
    assert chain.chains_of({"models": {"builder-a": "openai/gpt-5.6-terra"}}) == {}
    assert chain.chain_mode({"parameters": {}}) is False
    assert chain.chains_of({"agents": {"x": {"profile": "builder", "chain": []}}}) == {}


# The routing summary lists API primaries, subscription primaries with their backups and the
# possible API fallbacks separately, with the allowance, the exhaustion action and a search note.
@pytest.mark.usefixtures("web_search_on")
def test_the_routing_summary_distinguishes_paid_assignment_from_possible_fallback():
    summary = chain.routing_summary(definition(two_agents(), allowance=True, run_usd=4.0))
    assert set(summary) == {"api_assigned", "subscription_with_backup", "possible_api_routes",
                            "requires_allowance", "allowance_usd", "on_exhaustion",
                            "web_search_note"}
    # Nothing is connected here, so no connection of the research agent can
    # search: the note says so (search follows the shared search record,
    # harness.research.routes), and the paid Kimi Platform search, not
    # selected, is never offered in its place.
    assert summary["web_search_note"].startswith("Web search is not available")
    assert not any(r.get("kind") == "web_search" for r in summary["possible_api_routes"])
    assert [a["agent"] for a in summary["api_assigned"]] == ["coordinator"]
    assert summary["api_assigned"][0]["route"] == "anthropic"
    [with_backup] = summary["subscription_with_backup"]
    assert with_backup["agent"] == "research" and with_backup["route"] == "glm-coding"
    assert with_backup["backups"] == [
        {"route": "kimi", "model": "kimi/kimi-k3", "kind": "api"},
        {"route": "claude-code", "model": "anthropic/claude-sonnet-5", "kind": "subscription"}]
    # An agent that is subscription throughout has nothing to say here.
    assert "builder-a" not in {a["agent"] for a in summary["api_assigned"]}
    assert "builder-a" not in {a["agent"] for a in summary["subscription_with_backup"]}
    assert {(r["agent"], r["route"]) for r in summary["possible_api_routes"]} == {
        ("research", "kimi"), ("coordinator", "openai")}
    assert summary["requires_allowance"] is True and summary["allowance_usd"] == 4.0
    assert summary["on_exhaustion"] == "pause"


# A team with no API entry asks for no allowance, and its summary carries the save-and-resume
# exhaustion action.
def test_a_team_with_no_api_route_asks_for_no_allowance_and_a_resuming_one_says_so():
    only_plans = {"research": agent("research", entry("glm-coding", "glm-coding/glm-5.3"),
                                    entry("claude-code", "anthropic/claude-sonnet-5"))}
    s = chain.routing_summary(definition(only_plans, allowance=False, on_exhausted="save_and_resume"))
    assert s["requires_allowance"] is False and s["allowance_usd"] is None
    assert s["api_assigned"] == [] and s["possible_api_routes"] == []
    assert s["on_exhaustion"] == "save_and_resume"
    assert chain.routing_summary({"parameters": {}})["subscription_with_backup"] == []


# The approved allowance is exactly what was approved (all of run_usd for True, none for False or
# 0, the amount for a number), never implied by a saved profile.
@pytest.mark.parametrize("approval, expected", [(True, 3.0), (False, 0.0), (1.5, 1.5), (0, 0.0)])
def test_the_allowance_is_the_approval_and_nothing_a_saved_profile_implies(approval, expected):
    d = definition(two_agents(), allowance=approval, run_usd=3.0)
    assert chain.approved_allowance(d["parameters"]) == expected
    assert policy.RunBilling.from_definition(d, None).allowance_usd == expected


# An API-only run whose definition has no allowance_approved field has no allowance: its run
# budget is a limit, never the person's approval; an explicit False allows nothing either,
# and only an explicit approval allows the run budget.
def test_an_api_only_run_without_the_approval_field_has_no_allowance():
    api = {"research": agent("research", entry("anthropic", "anthropic/claude-sonnet-5"),
                             entry("openai", "openai/gpt-5.6-terra"))}
    params = definition(api)["parameters"]
    del params["allowance_approved"]
    assert chain.approved_allowance(params) == 0.0
    assert chain.approved_allowance({**params, "allowance_approved": False}) == 0.0
    assert chain.approved_allowance({**params, "allowance_approved": True}) == 3.0



# ------------------------------------------------------------------ where a call is billed

# A call is billed by the route of the entry it runs on: the same model is a plan call on one
# entry and an API call on another.
def test_a_call_is_billed_by_the_route_of_the_entry_it_runs_on_not_by_its_model_or_the_policy():
    agents = {"builder-a": agent("builder", entry("chatgpt", "openai/gpt-5.6-terra"),
                                 entry("openai", "openai/gpt-5.6-terra"))}
    b = policy.RunBilling.from_definition(definition(agents), None)
    model = "openai/gpt-5.6-terra"
    assert b.backend_for("builder", model) == "plan", "asked outside a call: its primary's"
    api = chain.Active("builder-a", 1, chain.Entry("openai", model))
    plan = chain.Active("builder-a", 0, chain.Entry("chatgpt", model))
    tok = chain.ACTIVE.set(api)
    try:
        assert b.backend_for("builder", model) == "api"
    finally:
        chain.ACTIVE.reset(tok)
    tok = chain.ACTIVE.set(plan)
    try:
        assert b.backend_for("builder", model) == "plan"
    finally:
        chain.ACTIVE.reset(tok)
    assert b.plan_roles == frozenset({("builder", model)})


# A definition with a run-level usage policy and no agents is an earlier build's: it is refused,
# and its billing routes no call to a plan.
def test_a_definition_without_agents_is_an_earlier_builds_and_routes_nothing_to_a_plan():
    from harness.record import run_build

    legacy = {"version": 4, "parameters": {"models": {}, "usage": {
        "policy": "subscription_first", "provider": "openai", "fallback_usd": 1.0,
        "fallback_on": ["usage_limit"], "on_limit": "ask_me"}}}
    assert "unsupported development version" in run_build.definition_refusal(legacy)
    current = definition(two_agents())
    current["parameters"].update(stack=["prepare", "implement", "independent-review"])
    assert run_build.definition_refusal(current) == ""
    b = policy.RunBilling.from_definition(legacy, None)
    assert b.chains == {} and b.plan_roles == frozenset()
    assert b.backend_for("builder", "openai/gpt-5.6-terra") == "api"


# ------------------------------------------------------------------ what the next entry must satisfy

# Provides routes(**state): every provider route connected, permitted and ready, as the
# supervisor's snapshot says, except the states a test passes.
@pytest.fixture
def connected(monkeypatch):
    from harness import providers
    from harness.providers import accounts

    # Returns: The route dict with the given per-route states.
    def routes(**state):
        return {rid: accounts.Route(a, True, True, state.get(rid, "ready"),
                                    "stand-in reason" if state.get(rid, "ready") != "ready" else "")
                for rid, a in providers.registry().items()}
    return routes


# Evaluates entry idx of agent_id's chain with billing from the chains' own definition unless
# one is given.
# Returns: The checks by name, as chain.evaluate returns them.
def check(chains, agent_id, idx, *, role, billing=None, routes=None, **kw):
    b = billing or policy.RunBilling.from_definition(definition(
        {k: agent(v.profile, *({"route": e.route, "model": e.model} for e in v.entries))
         for k, v in chains.items()}), None)
    return chain.evaluate(chains[agent_id], idx, billing=b, routes=routes, role=role, **kw)


# Returns: The chains of a definition built from agents.
def chains_of_agents(agents):
    return chain.chains_of(definition(agents)["parameters"])


# A backup that cannot do what the role needs (image input for the Visual inspector) fails only
# the capability check; a capable one passes.
def test_capability_refuses_a_backup_that_cannot_do_what_the_role_needs(connected):
    chains = chains_of_agents({"visual-inspector": agent(
        "visual-inspector", entry("anthropic", "anthropic/claude-sonnet-5"),
        entry("glm", "glm/glm-5.3"), entry("openai", "openai/gpt-5.6-terra"))})
    got = check(chains, "visual-inspector", 1, role="visual_inspector", routes=connected())
    assert got["capability"].ok is False and "image" in got["capability"].reason.lower()
    assert chain.failed(got) == ["capability"]
    assert chain.failed(check(chains, "visual-inspector", 2, role="visual_inspector",
                              routes=connected())) == []


# Availability reads the connection now (not connected, not permitted, limited as a LIMIT cause)
# and a limit the run found counts until its reset time.
def test_availability_reads_the_connection_now_and_a_limit_the_run_found(connected):
    chains = chains_of_agents({"research": agent("research", entry("anthropic", "anthropic/claude-sonnet-5"),
                                                 entry("claude-code", "anthropic/claude-sonnet-5"))})
    ok = check(chains, "research", 0, role="rnd_compare", routes=connected())
    assert chain.failed(ok) == []
    gone = check(chains, "research", 0, role="rnd_compare", routes=connected(anthropic="not_connected"))
    assert chain.failed(gone) == ["availability"] and gone["availability"].reason
    denied = check(chains, "research", 0, role="rnd_compare", routes=connected(anthropic="not_permitted"))
    assert chain.failed(denied) == ["permitted"]
    limited = check(chains, "research", 1, role="rnd_compare", routes=connected(**{"claude-code": "limited"}))
    assert chain.failed(limited) == ["availability"]
    assert chain.skip_cause(limited).klass == chain.LIMIT, "a limit, so a pause can resume it"
    # What the run itself learned counts until it says it is over.
    billing = policy.RunBilling.from_definition(definition(
        {"research": agent("research", entry("anthropic", "anthropic/claude-sonnet-5"))}), None)
    now = 1_000.0
    chain.block(billing, "anthropic", "anthropic/claude-sonnet-5",
                chain.cause_of(F(classify.EXHAUSTED, "x", 429, "", now + 60)), now)
    assert chain.blocked(billing, "anthropic", "anthropic/claude-sonnet-5", now + 30) is not None
    assert chain.blocked(billing, "anthropic", "anthropic/claude-sonnet-5", now + 61) is None


# An API entry behind a primary needs the approved allowance; a plan entry never does.
def test_spending_needs_the_approved_allowance_behind_a_primary_and_never_for_a_plan(connected):
    agents = {"research": agent("research", entry("claude-code", "anthropic/claude-sonnet-5"),
                                entry("anthropic", "anthropic/claude-sonnet-5"),
                                entry("chatgpt", "openai/gpt-5.6-terra"))}
    chains = chains_of_agents(agents)
    without = policy.RunBilling.from_definition(definition(agents, allowance=False), None)
    with_ = policy.RunBilling.from_definition(definition(agents, allowance=True), None)
    refused = chain.evaluate(chains["research"], 1, billing=without, routes=connected(), role="rnd_compare")
    assert chain.failed(refused) == ["spending"]
    assert chain.failed(chain.evaluate(chains["research"], 1, billing=with_, routes=connected(),
                                       role="rnd_compare")) == []
    plan = chain.evaluate(chains["research"], 2, billing=without, routes=connected(), role="rnd_compare")
    assert chain.failed(plan) == [] and plan["spending"].applies is False


# Independence refuses a reviewer's entry (and a reviewer helper's) of a family that wrote the
# candidate, not other roles; with no candidate families known nothing is refused.
def test_independence_applies_to_reviewers_and_their_helpers_and_counts_every_family(connected):
    chains = chains_of_agents({
        "security-reviewer": agent("reviewer-security", entry("openai", "openai/gpt-5.6-terra"),
                                   entry("glm", "glm/glm-5.3"),
                                   entry("anthropic", "anthropic/claude-sonnet-5")),
        "research": agent("research", entry("glm", "glm/glm-5.3"))})
    tok = chain.CANDIDATE_FAMILIES.set(frozenset({"zai"}))
    try:
        same = check(chains, "security-reviewer", 1, role="security_reviewer", routes=connected())
        assert chain.failed(same) == ["independence"] and "zai" in same["independence"].reason
        assert chain.failed(check(chains, "security-reviewer", 2, role="security_reviewer",
                                  routes=connected())) == []
        # A reviewer's helper is held to the same rule; any other role is not.
        assert chain.failed(check(chains, "security-reviewer", 1, role="helper",
                                  permissions="reviewer", routes=connected())) == ["independence"]
        assert chain.failed(check(chains, "research", 0, role="rnd_compare",
                                  routes=connected())) == []
    finally:
        chain.CANDIDATE_FAMILIES.reset(tok)
    # Where nothing is known of the candidate no check can be made.
    assert chain.failed(check(chains, "security-reviewer", 1, role="security_reviewer",
                              routes=connected())) == []


# Inside a sandbox, connections are the supervisor's snapshot (CHAIN_ROUTES_ENV); with none,
# every route is assumed usable.
def test_a_run_that_cannot_read_connections_is_handed_a_snapshot_and_otherwise_assumes_nothing(
        monkeypatch):
    import json

    from harness.runtime.sandbox import MARKER

    monkeypatch.setenv(MARKER, "1")
    monkeypatch.delenv(chain.CHAIN_ROUTES_ENV, raising=False)
    rts = chain.routes_now()
    assert all(r.usable for r in rts.values())
    snap = {"anthropic": {"connected": False, "permitted": False, "state": "not_connected",
                          "reason": "no Anthropic key is saved", "offered": None}}
    monkeypatch.setenv(chain.CHAIN_ROUTES_ENV, json.dumps(snap))
    rts = chain.routes_now()
    assert rts["anthropic"].state == "not_connected" and rts["openai"].usable


# ------------------------------------------------------------------ the supervisor

# Returns: A supervisor snapshot of every provider route, ready unless given another state.
def _snapshot(**states):
    from harness import providers

    return {rid: {"connected": states.get(rid, "ready") != "not_connected",
                  "permitted": True, "state": states.get(rid, "ready"),
                  "reason": f"{rid} is {states.get(rid, 'ready')}", "offered": None}
            for rid in providers.registry()}


# The supervisor serves every usable subscription entry of every chain, not only primaries, hands
# the run every connection's state, and marks a connection that cannot run without refusing while
# each agent still has a runnable entry.
def test_the_supervisor_serves_every_subscription_entry_of_every_chain_not_only_the_primaries(
        monkeypatch, tmp_path, config):
    from harness.subscription import broker

    agents = {
        "research": agent("research", entry("anthropic", "anthropic/claude-sonnet-5"),
                          entry("glm-coding", "glm-coding/glm-5.3")),
        "coordinator": agent("coordinator", entry("claude-code", "anthropic/claude-sonnet-5"),
                             entry("glm-coding", "glm-coding/glm-5.3-flash")),
    }
    monkeypatch.setattr("harness.providers.chain.snapshot", lambda ids=None: _snapshot(**{"claude-code": "expired"}))
    monkeypatch.setattr(broker, "_route_refusal",
                        lambda route: "the Claude sign-in ended" if route == "claude-code" else "")
    env, refusal, start = broker.supervise(definition(agents), config, "config/pipeline.yaml")
    assert refusal == "" and start is not None
    roles = {tuple(r) for r in json.loads(env[broker.ROLES_ENV])}
    assert roles == {("rnd_compare", "glm-coding/glm-5.3"), ("synthesizer", "glm-coding/glm-5.3-flash")}
    state = json.loads(env[chain.CHAIN_ROUTES_ENV])
    assert state["claude-code"]["state"] == "expired" and state["glm-coding"]["state"] == "ready"
    server = start(tmp_path, [tmp_path])
    try:
        assert server.allowed == {(broker.GLM, "glm-5.3"), (broker.GLM, "glm-5.3-flash")}
    finally:
        server.stop()


# The supervisor refuses a run only when an agent has no entry that can run; a limit does not
# refuse, and an API-only chain still gets a broker that answers connection state.
def test_the_supervisor_refuses_a_run_only_when_an_agent_has_no_entry_that_can_run(
        monkeypatch, config):
    from harness.subscription import broker

    agents = {"research": agent("research", entry("claude-code", "anthropic/claude-sonnet-5"),
                                entry("glm-coding", "glm-coding/glm-5.3"))}
    monkeypatch.setattr("harness.providers.chain.snapshot", lambda ids=None: _snapshot(
        **{"claude-code": "expired", "glm-coding": "not_connected"}))
    monkeypatch.setattr(broker, "_route_refusal", lambda route: "")
    env, refusal, start = broker.supervise(definition(agents), config, "config/pipeline.yaml")
    assert env == {} and start is None
    assert "research" in refusal and "claude-code is expired" in refusal
    # A run at a limit still starts: the call finds that out and moves or pauses.
    monkeypatch.setattr("harness.providers.chain.snapshot", lambda ids=None: _snapshot(
        **{"claude-code": "limited", "glm-coding": "limited"}))
    assert broker.supervise(definition(agents), config, "config/pipeline.yaml")[1] == ""
    # An API-only chain has no plan session to serve, but the broker still
    # answers what the supervisor sees of its connections (a running run asks).
    api = {"research": agent("research", entry("anthropic", "anthropic/claude-sonnet-5"))}
    monkeypatch.setattr("harness.providers.chain.snapshot", lambda ids=None: _snapshot())
    env, refusal, start = broker.supervise(definition(api), config, "config/pipeline.yaml")
    assert refusal == "" and start is not None and "HASKAP_PLAN_SOCKET" in env
    assert json.loads(env[broker.ROLES_ENV]) == []


# Validation judges each chain entry: a primary that cannot run is fine while a backup can, and the
# team is refused only where an agent has no runnable entry.
def test_validation_judges_each_chain_entry_and_the_team_only_where_an_agent_has_none(
        connected):
    agents = {"research": agent("research", entry("claude-code", "anthropic/claude-sonnet-5"),
                                entry("anthropic", "anthropic/claude-sonnet-5"))}
    d = definition(agents)
    ok = chain.validate(d, rts=connected())
    assert ok["ok"] and [r["backend"] for r in ok["roles"]] == ["plan", "api"]
    assert ok["requires_api"] is True
    backup_only = chain.validate(d, rts=connected(**{"claude-code": "expired"}))
    assert backup_only["ok"], "a primary that cannot run is not a problem while a backup can"
    assert backup_only["roles"][0]["status"] == "unavailable" and backup_only["roles"][0]["why"]
    none = chain.validate(d, rts=connected(**{"claude-code": "expired", "anthropic": "not_connected"}))
    assert none["ok"] is False and "research" in none["problems"][0]["message"].lower()


# ------------------------------------------------------------------ the Task Planner's chain

# Returns: A failed chain-attempt record for model, with the cause spec.leaves_model gives exc.
def _failed(model: str, exc: BaseException) -> dict:
    from harness.agents import spec

    cause = spec.leaves_model(exc)
    return {"index": 0, "route": model.split("/")[0], "model": model, "outcome": "failed",
            "reason": cause["label"], "cause": cause, "auth": bool(cause.get("auth")),
            "detail": cause.get("detail", "")}


# A planner turn whose every model refused its key ends as an authentication failure keeping the
# provider's words (a skipped model does not change that); any other mix is a plain failure.
def test_a_task_planner_whose_models_all_refused_their_keys_stays_an_authentication_failure():
    from types import SimpleNamespace

    from harness.agents import spec
    from harness.ui.server import classify_turn_failure

    # Stand-in provider exception with HTTP status 401.
    class AuthenticationError(Exception):
        status_code = 401

    # Stand-in provider exception with HTTP status 429.
    class RateLimitError(Exception):
        status_code = 429

    session = SimpleNamespace(spec_model=None, mode="")
    refused = [
        _failed("anthropic/claude-sonnet-5", AuthenticationError(
            "litellm.AuthenticationError: AnthropicException - invalid x-api-key")),
        _failed("openai/gpt-5.6-terra", AuthenticationError("Incorrect API key provided"))]
    f = classify_turn_failure(1, "SpecError: " + spec.exhausted_text(refused), session, None)
    assert f["failure"] == "auth" and f["provider"] == "anthropic"
    assert "invalid x-api-key" in f["detail"], "the provider's own message is kept"
    mixed = [refused[0], _failed("glm/glm-5.3", RateLimitError("429 slow down"))]
    f = classify_turn_failure(1, "SpecError: " + spec.exhausted_text(mixed), session, None)
    assert f["failure"] == "failed"
    # A model that cannot do the planner's work and was skipped is not a reason
    # to call the keys fine: what ran refused its key.
    skipped = [refused[0], {"index": 1, "route": "glm", "model": "glm/glm-5.3",
                            "outcome": "skipped", "reason": "Needs an API connection."}]
    assert classify_turn_failure(1, "SpecError: " + spec.exhausted_text(skipped), session,
                                 None)["failure"] == "auth"


# ------------------------------------------------------------------ a disconnection in a running run

# A sandboxed run asks its supervisor's broker for connection state on each call: a route
# disconnected after the run began fails availability on the next call, and a reader without the
# run's key is told nothing.
def test_a_running_sandboxed_run_learns_of_a_disconnection_from_its_supervisor_before_its_next_call(
        monkeypatch, tmp_path):
    from harness.runtime.sandbox import MARKER
    from harness.subscription import broker

    states = {"glm": "ready"}
    monkeypatch.setattr("harness.providers.chain.snapshot", lambda ids=None: _snapshot(**states))
    srv = broker.Broker(tmp_path / "plan.sock", tmp_path, [tmp_path], key="k" * 20,
                        models=set(), provider="openai", allowed=set())
    srv.refusals = {"claude-code": "Claude Code is not installed on the execution computer"}
    try:
        monkeypatch.setenv(MARKER, "1")
        monkeypatch.setenv(broker.SOCKET_ENV, str(tmp_path / "plan.sock"))
        monkeypatch.setenv(broker.KEY_ENV, "k" * 20)
        monkeypatch.setattr("harness.providers.chain._live", None)
        monkeypatch.setattr("harness.providers.chain.LIVE_SECONDS", 0.0)
        assert chain.routes_now()["glm"].usable
        assert chain.routes_now()["claude-code"].state == "not_installed", \
            "what could not run when the run started stays so"
        states["glm"] = "not_connected"          # the person disconnects it now
        gone = chain.routes_now()["glm"]
        assert gone.usable is False and gone.state == "not_connected"
        agents = {"research": agent("research", entry("glm", "glm/glm-5.3"),
                                    entry("anthropic", "anthropic/claude-sonnet-5"))}
        chains = chain.chains_of(definition(agents)["parameters"])
        b = policy.RunBilling.from_definition(definition(agents), None)
        assert chain.failed(chain.evaluate(chains["research"], 0, billing=b, routes=chain.routes_now(),
                                           role="rnd_compare")) == ["availability"]
        # A reader without the run's key is told nothing.
        monkeypatch.setenv(broker.KEY_ENV, "wrong-key-wrong-key-00")
        assert broker.remote_routes() is None
    finally:
        srv.stop()


# A Documentation move along its chain is held to the reviewers it would leave, as a
# builder's is: its families join those already in the candidate (CONTRIBUTING_TO, set
# around its call; the builders' primaries when not set), and an entry that would leave
# a reviewer with no model outside them is refused; one that leaves a reviewer one is not.
@pytest.mark.parametrize("given", [frozenset({"openai"}), None])
def test_a_documentation_move_is_held_to_the_reviewers_it_would_leave(connected, given):
    chains = chains_of_agents({
        "builder-a": agent("builder", entry("openai", "openai/gpt-5.6-terra")),
        "documentation": agent("documentation", entry("openai", "openai/gpt-5.6-terra"),
                               entry("glm", "glm/glm-5.3"),
                               entry("anthropic", "anthropic/claude-sonnet-5")),
        "security-reviewer": agent("reviewer-security", entry("glm", "glm/glm-5.3"),
                                   entry("openai", "openai/gpt-5.6-terra"))})
    tok = chain.CONTRIBUTING_TO.set(given)
    try:
        moved = check(chains, "documentation", 1, role="documentation", routes=connected())
        assert chain.failed(moved) == ["independence"], moved
        assert "Security" in moved["independence"].reason or "security" in \
            moved["independence"].reason.lower()
        assert chain.failed(check(chains, "documentation", 2, role="documentation",
                                  routes=connected())) == []
        b = policy.RunBilling.from_definition(definition(
            {k: agent(v.profile, *({"route": e.route, "model": e.model} for e in v.entries))
             for k, v in chains.items()}), None)
        written, rows = chain.reviewer_choices(chains["documentation"],
                                               chains["documentation"].entries[2], billing=b,
                                               routes=connected())
        assert written == {"openai", "anthropic"} and rows[0]["index"] == 0
    finally:
        chain.CONTRIBUTING_TO.reset(tok)


# A helper serving a Lead Reviewer is held to independence on every entry it moves to, whatever
# its own profile's permissions; serving a reader it is not.
def test_a_helper_that_serves_a_reviewer_is_held_to_independence_on_every_entry(
        connected, monkeypatch):
    from types import SimpleNamespace

    from harness import delegation as dlg

    chains = chains_of_agents({"review.h1": agent(
        "research-helper", entry("openai", "openai/gpt-5.6-terra"), entry("glm", "glm/glm-5.3"),
        entry("anthropic", "anthropic/claude-sonnet-5"))})
    tok = chain.CANDIDATE_FAMILIES.set(frozenset({"zai"}))
    try:
        monkeypatch.setattr(dlg, "helper_node", lambda: SimpleNamespace(serves="reader"))
        assert chain.failed(check(chains, "review.h1", 1, role="helper", permissions="reader",
                                  routes=connected())) == [], "a reader's own work is not reviewing"
        monkeypatch.setattr(dlg, "helper_node", lambda: SimpleNamespace(serves="reviewer"))
        refused = check(chains, "review.h1", 1, role="helper", permissions="reader",
                        routes=connected())
        assert chain.failed(refused) == ["independence"]
        assert chain.failed(check(chains, "review.h1", 2, role="helper", permissions="reader",
                                  routes=connected())) == []
    finally:
        chain.CANDIDATE_FAMILIES.reset(tok)


# A run on chains needs only its API entries' keys, and can start when each agent has at least
# one entry whose key is held (or a plan entry).
def test_a_run_on_chains_needs_only_the_keys_of_its_api_entries_and_none_for_a_plan(monkeypatch):
    from harness.agents import roles
    from harness.runtime import credentials

    agents = {"research": agent("research", entry("chatgpt", "openai/gpt-5.6-terra"),
                                entry("anthropic", "anthropic/claude-sonnet-5")),
              "coordinator": agent("coordinator", entry("anthropic", "anthropic/claude-opus-5"),
                                   entry("glm", "glm/glm-5.3"))}
    b = policy.RunBilling.from_definition(definition(agents), None)
    assert roles.required_key_names(None, b) == ["ANTHROPIC_API_KEY", "ZAI_API_KEY"]
    monkeypatch.setattr(credentials, "_SECRETS", {})
    # The research agent can run on its plan; the coordinator has no key at all.
    assert roles.env_is_ready(None, b) == ["ANTHROPIC_API_KEY"]
    # Its backup's key is held: it can start (its primary is skipped).
    monkeypatch.setitem(credentials._SECRETS, "ZAI_API_KEY", "z" * 24)
    assert roles.env_is_ready(None, b) == []
    monkeypatch.setitem(credentials._SECRETS, "ZAI_API_KEY", "")
    assert roles.env_is_ready(None, b) == ["ANTHROPIC_API_KEY"], \
        "an agent with no entry whose key is held cannot start"
