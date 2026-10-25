# tests/subscriptions/test_glm_coding_policy.py
# Purpose: Checks the GLM Coding Plan in a team's chains, the supervisor and broker, the
#   post-run evidence checks, and the plan path's places and retry waits.
# Used by: pytest (scripts/run_tests.py collects it).
# A team with glm-coding entries needs a saved key and the installed pinned Claude Code,
# and says what to do when it lacks either; a usage limit on the plan pauses there and
# sends nothing to an API (the agent's chain moves work, by its own checks:
# tests/execution/test_chain_execution.py). glm_evidence_problems names each way a
# call's runtime evidence can be wrong, and a correct record has none. The plan path
# counts places per subscription, and a rate refusal lowers one subscription's places,
# never below one. No runtime is started except in the tests marked as using the pinned
# Claude Code, which run against the stand-in for Z.ai
# (tests/support/zai_coding_world.py).

from __future__ import annotations

import asyncio
import json
import socket
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.config import ModelSpec, load_config
from harness.decide import postrun
from harness.decide.postrun import glm_evidence_problems
from harness.models import Role
from harness.subscription import broker, classify, plan_role, policy
from harness.subscription import claude_code as cc
from tests.support import glm_coding_fixture as fixture
from tests.support.chain_billing import billing
from tests.support.chain_world import agent, definition, entry
from tests.support.claude_standin import minimal
from tests.support.glm_coding_fixture import needs_claude
from tests.support.zai_coding_world import KEY, limit

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
FP = "0123456789abcdef"
GLM = "glm-coding/glm-5.3"
FLASH = "glm-coding/glm-5.3-flash"
GPT = "openai/gpt-5.6-terra"
glm = fixture.glm  # the stand-in Z.ai coding endpoint and its saved key (tests/support/glm_coding_fixture.py)


# ------------------------------------------------------------------ the usage policy

# Function-scoped fixture: scratch XDG folders, the Codex runtime declared present, and
# the pinned Claude Code declared present or absent by the test.
# Returns: A helper class with tmp, save_key(value) and claude_installed(on).
@pytest.fixture
def state(monkeypatch, tmp_path):
    from harness.runtime import toolchains

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "t", "home": tmp_path,
                                                      "binary": tmp_path / "codex"})
    present = {"on": True}
    monkeypatch.setattr(cc, "installed", lambda: {
        "version": "2.1.285", "home": tmp_path, "binary": tmp_path / "claude"} if present["on"] else None)

    # Helper the fixture returns: tmp, saving the GLM key, and switching Claude Code
    # presence.
    class S:
        tmp = tmp_path

        # Saves value as the GLM Coding Plan key.
        @staticmethod
        def save_key(value: str = KEY) -> None:
            from harness.runtime import provider_keys

            provider_keys.save("glm-coding", value)

        # Declares the pinned Claude Code installed or not.
        @staticmethod
        def claude_installed(on: bool) -> None:
            present["on"] = on

    return S


# Returns a definition whose builder and dependency check are on the GLM Coding Plan,
# with extra agents added.
def team(**extra) -> dict:
    return definition({"builder-a": agent("builder", entry("glm-coding", GLM)),
                       "dependency-check": agent("dependency-check", entry("glm-coding", FLASH)),
                       **extra})


# Returns a validation result's problem messages joined with " | ".
def problems(v: dict) -> str:
    return " | ".join(p["message"] for p in v["problems"])


# Checks that without a key the team is refused with where to add it, and each agent on
# the plan is unavailable and named.
def test_a_team_with_glm_roles_needs_a_saved_key_and_says_where_to_add_it(state):
    v = chain.validate(team())
    assert not v["ok"]
    text = problems(v)
    assert "Add your GLM Coding Plan key" in text
    assert "Settings, Model providers" in text, "what to do"
    # Each agent on the plan is held back, and named in a problem of its own.
    on_plan = [r for r in v["roles"] if r["model"].startswith("glm-coding/")]
    assert {r["role"] for r in on_plan} == {"builder", "dependency_check"}
    assert all(r["backend"] == "plan" and r["status"] == "unavailable" and r["why"] for r in on_plan)
    assert [r["name"] for r in on_plan if any(r["name"] in p["message"] for p in v["problems"])] == \
        [r["name"] for r in on_plan], text


# Checks that with a key but without the pinned Claude Code the team is refused with the
# install command.
def test_the_key_alone_is_not_enough_without_the_pinned_claude_code(state):
    state.save_key()
    state.claude_installed(False)
    v = chain.validate(team())
    assert not v["ok"] and "./setup.sh install claude-code" in problems(v)


# Checks that a rejected key blocks the team until a new key is saved.
def test_a_rejected_key_is_not_usable_until_it_is_replaced(state):
    from harness.subscription import glm_coding

    state.save_key()
    glm_coding.update_account(state="rejected")
    v = chain.validate(team())
    assert not v["ok"] and "Z.ai refused the GLM Coding Plan key" in problems(v)
    state.save_key("zai-replacement-key-0123456789abcdef.New")
    assert chain.validate(team())["ok"], "a new key starts a fresh record: nothing of the old one applies"


# Checks that a connected plan runs both roles on the plan with no API needed, and that
# a recorded limit is stated with no invented reset.
def test_a_connected_plan_runs_the_glm_roles_on_it_and_a_limit_is_said(state):
    from harness.subscription import glm_coding

    state.save_key()
    v = chain.validate(team())
    assert v["ok"] and v["requires_api"] is False, problems(v)
    assert {(r["role"], r["backend"], r["status"]) for r in v["roles"]} == {
        ("builder", "plan", "available"), ("dependency_check", "plan", "available")}
    glm_coding.update_account(limit={"kind": classify.EXHAUSTED, "reset_at": None, "at": time.time()})
    v = chain.validate(team())
    why = " | ".join(r["why"] for r in v["roles"])
    assert "usage limit" in why and "no reset time was given" in why, v


# ------------------------------------------------------------------ the supervisor and the broker

# Sends one JSON request line to the broker's socket and returns its answer.
def _ask(path: Path, first: dict) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(str(path))
    f = s.makefile("rw", encoding="utf-8")
    f.write(json.dumps(first) + "\n")
    f.flush()
    out = json.loads(f.readline())
    s.close()
    return out


# Checks that the supervisor refuses without the key or Claude Code, and names an agent
# whose only route is not connected; with both, it starts the team and the roles it allows
# on the plan are exactly the team's two Coding Plan models, never an API route.
def test_the_supervisor_needs_the_key_and_claude_code_and_allows_only_the_plans_models(state, tmp_path):
    cfg = load_config(CONFIG, mode="trial")
    d = team()
    # Without a key: refused with what to do, nothing allowed.
    env, refusal, start = broker.supervise(d, cfg, CONFIG)
    assert start is None and env == {} and "Settings, Model providers" in refusal
    state.save_key()
    state.claude_installed(False)
    env, refusal, start = broker.supervise(d, cfg, CONFIG)
    assert start is None and "./setup.sh install claude-code" in refusal
    state.claude_installed(True)
    # The key and the runtime are there; an agent whose only entry is the
    # ChatGPT plan as it is (not connected here) is named, and the reason said.
    env, refusal, start = broker.supervise(
        team(research=agent("research", entry("chatgpt", GPT))), cfg, CONFIG)
    assert start is None and "Research" in refusal and "Sign in with ChatGPT" in refusal, refusal
    env, refusal, start = broker.supervise(d, cfg, CONFIG)
    assert refusal == "" and start is not None, refusal
    allowed = {m for _role, m in json.loads(env[broker.ROLES_ENV])}
    assert allowed == {GLM, FLASH}, allowed


# Checks that the broker gets the key's fingerprint, never the key, allows only the
# team's GLM models on glm-coding, and refuses other routes, models and a wrong run key.
def test_the_broker_serves_glm_plan_sessions_for_the_team_s_models_only(state, tmp_path, monkeypatch):
    state.save_key()
    env, refusal, start = broker.supervise(team(), load_config(CONFIG, mode="trial"), CONFIG)
    assert refusal == "" and start is not None, refusal
    accounts = json.loads(env[broker.ACCOUNTS_ENV])
    from harness.runtime import provider_keys

    assert accounts["glm-coding"] == provider_keys.fingerprint(KEY), "a fingerprint, not the key"
    assert KEY not in json.dumps(env)
    roles = [tuple(x) for x in json.loads(env[broker.ROLES_ENV])]
    assert ("builder", GLM) in roles and ("dependency_check", FLASH) in roles
    b = start(tmp_path, [tmp_path])
    try:
        assert ("glm-coding", "glm-5.3") in b.allowed and ("glm-coding", "glm-5.3-flash") in b.allowed
        assert not {p for p, m in b.allowed if m.startswith("glm") and p != "glm-coding"}
        assert all(p in broker.PROVIDERS for p, _ in b.allowed), "no API route among them"
        key = env[broker.KEY_ENV]
        # Another provider's runtime, or an API model, or another GLM model: refused.
        for provider, model in (("claude-code", "glm-5.3"), ("openai", "glm-5.3"),
                                ("glm-coding", "glm-5.2"), ("glm-coding", "glm-5.3-flashx"),
                                ("glm", "glm-5.3")):
            out = _ask(b.path, {"op": "open", "key": key, "provider": provider, "model": model})
            assert out["ready"] is False and out["failure"]["kind"] == classify.REFUSED, (provider, model)
        out = _ask(b.path, {"op": "open", "key": "wrong", "provider": "glm-coding", "model": "glm-5.3"})
        assert out["ready"] is False and "not this run's orchestrator" in out["failure"]["detail"]
    finally:
        b.stop()


# ------------------------------------------------------------------ the evidence

# Returns a correct GLM call's runtime evidence.
def good() -> dict:
    return {
        "runtime": "glm-coding", "cli_version": "2.1.285", "cli_version_reported": "2.1.285",
        "endpoint": "https://api.z.ai/api/anthropic", "network": "allow-list",
        "allowed_hosts": ["api.z.ai"], "anthropic_credential_in_use": False,
        "network_reached": ["api.z.ai:443"], "network_refused": [], "api_key_source": "none",
        "session": "S-1", "model": "glm-5.3[1m]",
        "tools_offered": ["mcp__haskap__terminal", "mcp__haskap__file_editor", "StructuredOutput"],
        "mcp_servers": {"haskap": "connected"}, "subagents_spawned": 0, "account": FP}


# Returns a plan record with good() evidence, runtime changes applied and dropped keys
# removed.
def record(**changes) -> dict:
    rt = {**good(), **changes.pop("runtime", {})}
    for k in changes.pop("drop", ()):
        rt.pop(k, None)
    return {"provider": "glm-coding", "model": GLM, "thread_id": "S-1", "requests": 3,
            "runtime": rt, **changes}


ROUTES = {"accounts": {"glm-coding": FP}}


# Checks that correct evidence has no problem, with or without account routes, and when
# the network lists are absent.
def test_a_correct_record_has_no_problem():
    assert glm_evidence_problems(record(), ROUTES) == []
    assert glm_evidence_problems(record(), None) == []
    # What Claude Code left out of a stand-in's allow-list report is not a problem.
    assert glm_evidence_problems(record(drop=("network_reached", "network_refused")), ROUTES) == []


# Checks that refused connections to other hosts are not a problem.
def test_a_refused_attempt_to_reach_another_host_is_shown_not_held_against_the_call():
    rt = {"network_refused": ["api.anthropic.com:443", "claude.ai:443"]}
    assert glm_evidence_problems(record(runtime=rt), ROUTES) == []


# Checks that a call that sent no request needs no session evidence.
def test_a_call_with_no_requests_needs_no_session():
    rec = record(requests=0, thread_id="", drop=("session", "api_key_source", "tools_offered"))
    assert glm_evidence_problems(rec, ROUTES) == []


# Checks that each wrong or missing evidence field is reported with its own message.
@pytest.mark.parametrize("change,drop,expect", [
    ({"runtime": "claude-code"}, (), "did not run in the GLM Coding Plan's own Claude Code profile"),
    ({}, ("runtime",), "did not run in the GLM Coding Plan's own Claude Code profile"),
    ({}, ("cli_version",), "reported version is not the pinned one"),
    ({"cli_version_reported": "2.1.999"}, (), "reported version is not the pinned one"),
    ({"endpoint": "https://api.anthropic.com"}, (), "did not use Z.ai's coding endpoint"),
    ({"endpoint": "https://api.z.ai/api/paas/v4"}, (), "did not use Z.ai's coding endpoint"),
    ({"endpoint": "https://api.z.ai/api/coding/paas/v4"}, (), "did not use Z.ai's coding endpoint"),
    ({}, ("endpoint",), "did not use Z.ai's coding endpoint"),
    ({"network": "host"}, (), "sandbox network was not the api.z.ai allow-list"),
    ({"network": "none"}, (), "sandbox network was not the api.z.ai allow-list"),
    ({}, ("network",), "sandbox network was not the api.z.ai allow-list"),
    ({"allowed_hosts": ["api.z.ai", "claude.ai"]}, (), "sandbox network was not the api.z.ai allow-list"),
    ({"allowed_hosts": []}, (), "sandbox network was not the api.z.ai allow-list"),
    ({"allowed_hosts": ["api.anthropic.com"]}, (), "sandbox network was not the api.z.ai allow-list"),
    ({"anthropic_credential_in_use": True}, (), "not shown to run without an Anthropic credential"),
    ({}, ("anthropic_credential_in_use",), "not shown to run without an Anthropic credential"),
    ({"network_reached": ["api.z.ai:443", "api.anthropic.com:443"]}, (), "connected to a host other than api.z.ai"),
    ({"network_reached": ["api.z.ai.evil.example:443"]}, (), "connected to a host other than api.z.ai"),
    ({"api_key_source": "ANTHROPIC_API_KEY"}, (), "reported credential source 'ANTHROPIC_API_KEY'"),
    ({"api_key_source": "/login managed key"}, (), "reported credential source"),
    ({"session": "S-2"}, (), "session is not the one its plan record names"),
    ({}, ("session",), "session is not the one its plan record names"),
    ({"tools_offered": ["mcp__haskap__terminal", "Bash"]}, (), "tools other than Haskap's"),
    ({"tools_offered": ["WebFetch", "StructuredOutput"]}, (), "tools other than Haskap's"),
    ({"mcp_servers": {"haskap": "connected", "other": "connected"}}, (), "MCP servers other than Haskap's"),
    ({"subagents_spawned": 1}, (), "started sub-agents of its own"),
    ({"account": "ffffffffffffffff"}, (), "another GLM Coding Plan key than the run started with"),
    ({}, ("account",), "another GLM Coding Plan key than the run started with"),
])
def test_each_way_the_evidence_can_be_wrong_is_a_problem(change, drop, expect):
    found = glm_evidence_problems(record(runtime=change, drop=drop), ROUTES)
    assert any(expect in p for p in found), found


# Checks that a record with no evidence, or a thread that does not match the session, is
# a problem.
def test_a_record_with_no_evidence_at_all_is_a_problem_and_a_mismatched_thread_too():
    assert glm_evidence_problems({"provider": "glm-coding", "requests": 2}, ROUTES) == [
        "its plan record carries no evidence from Claude Code of where it ran"]
    assert any("session" in p for p in glm_evidence_problems(record(thread_id="S-9"), ROUTES))


# Checks that a GLM record fails the Claude check and passes the GLM one.
def test_the_claude_check_is_not_what_holds_a_glm_call():
    assert postrun.claude_evidence_problems(record(), ROUTES), "it is not a Claude call"
    assert glm_evidence_problems(record(), ROUTES) == []


# In the post-run check of a whole call.

RUN = "run-glm"


# Returns a builder span on the GLM plan, with kw overriding fields.
def span(**kw):
    return {"span_id": "s-build", "run_id": RUN, "stage": "build", "role": "builder", "model": GLM,
            "builder_id": "builder-a", "outcome": "ok", "grant_id": None, "cost_usd": 0.0,
            "conversation_id": "c0ffee", "tokens_in": 100,
            "attributes": {"harness.billing": "plan", "harness.plan.call_id": "plan-1",
                           "harness.plan.thread_id": "S-1", "harness.plan.requests": 3}, **kw}


# Returns a plan_call audit event with good() evidence and changes applied.
def plan_call(**changes):
    rec = {"event": "plan_call", "call_id": "plan-1", "stage": "build", "role": "builder",
           "model": GLM, "provider": "glm-coding", "thread_id": "S-1", "conversation_id": "c0ffee",
           "outcome": "ok", "requests": 3, "runtime": good()}
    rec["runtime"] = {**rec["runtime"], **changes.pop("runtime", {})}
    return {**rec, **changes}


GLM_ROUTES = {"event": "billing_routes", "policy": policy.CHAINS, "plan_roles": [["builder", GLM]],
              "accounts": {"glm-coding": FP},
              "chain_routes": billing(("builder", "glm-coding", GLM)).chain_route_rows()}


# Returns n allowed path-guard records for the builder's conversation.
def _guard(n=0):
    return [{"run_id": RUN, "role": "builder", "conversation_id": "c0ffee", "tool_name": "terminal",
             "decision": "allow"} for _ in range(n)]


# Checks that correct evidence makes the call a verified subscription call that bought
# nothing.
def test_a_glm_plan_call_with_correct_evidence_is_a_subscription_call():
    out, ok = postrun.check_subscription_calls([span()], [GLM_ROUTES, plan_call()], _guard())
    assert out == [] and ok == {"s-build"}
    calls = postrun.stage_calls([span()], [], ok)
    assert calls["build"].plan == 1 and calls["build"].bought_nothing


# Checks that wrong evidence makes the call unverified with the reason.
@pytest.mark.parametrize("runtime,why", [
    ({"endpoint": "https://api.z.ai/api/paas/v4"}, "did not use Z.ai's coding endpoint"),
    ({"network_reached": ["api.anthropic.com:443"]}, "connected to a host other than api.z.ai"),
    ({"account": "ffffffffffffffff"}, "another GLM Coding Plan key"),
    ({"subagents_spawned": 2}, "sub-agents"),
])
def test_a_glm_call_with_wrong_evidence_is_not_counted_as_a_plan_call(runtime, why):
    out, ok = postrun.check_subscription_calls([span()], [GLM_ROUTES, plan_call(runtime=runtime)],
                                               _guard())
    assert ok == frozenset() and [v.invariant for v in out] == ["subscription-call-unverified"]
    assert why in out[0].detail if hasattr(out[0], "detail") else why in str(out[0])


# ------------------------------------------------------------------ the places

# Checks that each subscription has its own gate, filling one does not lock another, and
# a gate can still be made in another event loop (whether it is a new one is not checked).
def test_the_places_are_counted_per_subscription(monkeypatch):
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})

    # Takes every place on the GLM gate and checks the others stay free.
    async def go():
        g, c, o = (plan_role._gate(p) for p in ("glm-coding", "claude-code", "openai"))
        assert len({id(g), id(c), id(o)}) == 3 and plan_role._gate("glm-coding") is g
        for _ in range(plan_role.PLAN_CONCURRENCY):
            await g.acquire()
        assert g.locked() and not c.locked() and not o.locked(), "one account's sessions do not use up another's"
        return g, c, o

    asyncio.run(go())
    again = asyncio.run(_two_loops())
    assert again, "another event loop has places of its own"


# Returns True when a GLM gate can be made in this event loop.
async def _two_loops():
    return plan_role._gate("glm-coding") is not None


# Returns how many sessions the gate lets in at once now, by taking places until it
# would wait and giving them back.
async def _places(gate: asyncio.Semaphore) -> int:
    taken = 0
    while not gate.locked():
        await gate.acquire()
        taken += 1
    for _ in range(taken):
        gate.release()
    return taken


# Checks that a rate refusal lowers only that subscription's places, never below one,
# including for gates made later and after the concurrency drops to one.
def test_a_rate_refusal_lowers_one_subscriptions_places_never_below_one(monkeypatch):
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})
    assert plan_role.PLAN_CONCURRENCY == 2

    # Runs the place checks inside one event loop.
    async def go():
        g, c = plan_role._gate("glm-coding"), plan_role._gate("claude-code")
        assert await _places(g) == 2 and await _places(c) == 2
        assert plan_role.throttle("glm-coding") == 1
        await asyncio.sleep(0.01)
        assert await _places(g) == 1 and await _places(c) == 2, "only that subscription's gate"
        assert plan_role.throttle("glm-coding") == 1, "the floor is one place"
        await asyncio.sleep(0.01)
        assert await _places(g) == 1, "the floor is one place"
        # A gate made after the refusal starts with the lowered count.
        plan_role._gates.clear()
        later = plan_role._gate("glm-coding")
        await asyncio.sleep(0.01)
        assert await _places(later) == 1 and await _places(plan_role._gate("openai")) == 2
        # Never to zero: one session still runs.
        async with later:
            assert later.locked()
        # A throttle counted while the account had two places, and the
        # places lowered to one since: a new gate still lets one session in.
        monkeypatch.setattr(plan_role, "PLAN_CONCURRENCY", 1)
        plan_role._gates.clear()
        one = plan_role._gate("glm-coding")
        await asyncio.sleep(0.01)
        assert await _places(one) == 1
        await asyncio.wait_for(one.acquire(), timeout=5)
        one.release()

    asyncio.run(go())


# ------------------------------------------------------------------ a limit's reset time, in the plan path

# Stand-in plan session that answers each turn from a list: a classify.Failure becomes a
# failed turn, anything else a minimal answer. Keeps each turn's text.
class Session:
    # Keeps the answers and starts with no turns.
    def __init__(self, answers: list):
        self.answers, self.turns, self.on_item, self.server = list(answers), [], None, None

    # Records the text and returns the next answer as a turn result.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        self.turns.append(text)
        a = self.answers.pop(0)
        if isinstance(a, classify.Failure):
            return {"status": "failed", "text": "", "usage": {}, "requests": 0,
                    "failure": a.view(), "runtime": {}}
        return {"status": "completed", "text": json.dumps(minimal(output_schema)), "usage": {},
                "requests": 1, "failure": None, "runtime": {}}

    # Does nothing.
    def close(self):
        pass


# Runs a synthesizer call on glm-coding with Session answering, recording each sleep
# instead of waiting, and a backoff of 60 then 180 seconds.
# Returns: The call's result, the session and the waits.
def _plan(monkeypatch, tmp_path, answers, **kw):
    from harness.agents import schemas

    sess = Session(answers)
    waits: list[float] = []
    real = asyncio.sleep

    # Stand-in asyncio.sleep: records the delay and yields once.
    async def sleep(d, *a, **k):
        waits.append(d)
        await real(0)

    monkeypatch.setattr(plan_role, "session", lambda **k: (sess, {"thread_id": "T", "resumed": False}))
    monkeypatch.setattr(plan_role.asyncio, "sleep", sleep)
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (60, 180))
    cfg = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    out = asyncio.run(plan_role.run_role_on_plan(
        role=Role.SYNTHESIZER, spec=ModelSpec(model=GLM, api_key_env="ZAI_CODING_API_KEY"),
        message="m", response_schema=schemas.SynthesisOut, config=cfg, config_path=CONFIG,
        workspace=None, provider="glm-coding", **kw))
    return out, sess, waits


# Checks that a rate limit with a reset 30 s ahead waits that long, continues the task,
# and lowers that subscription's places.
def test_a_rate_limit_waits_for_the_reset_it_was_given_when_that_is_soon_enough(monkeypatch, tmp_path):
    soon = classify.Failure(classify.LIMITED, "slow", 429, "zai_rate_limit", time.time() + 30)
    (result, _), sess, waits = _plan(monkeypatch, tmp_path, [soon, "ok"])
    assert result is not None and 28 <= waits[0] <= 31, waits
    assert "Continue the task" in sess.turns[1] and sess.turns[1] != sess.turns[0]

    # Returns the GLM gate's current places.
    async def places_now():
        gate = plan_role._gate("glm-coding")
        await asyncio.sleep(0.01)
        return await _places(gate)

    assert asyncio.run(places_now()) == 1, "the refusal lowered that subscription's places"


# Checks that a reset too far ahead, or none, uses the backoff steps instead.
def test_a_reset_beyond_the_bound_or_none_at_all_uses_the_backoff_not_the_wait(monkeypatch, tmp_path):
    far = classify.Failure(classify.LIMITED, "slow", 429, "zai_rate_limit",
                           time.time() + plan_role.MAX_RETRY_WAIT_SECONDS + 600)
    (result, _), _, waits = _plan(monkeypatch, tmp_path, [far, "ok"])
    assert result is not None and waits == [60]
    none = classify.Failure(classify.LIMITED, "slow", 429, "zai_rate_limit")
    (result, _), _, waits = _plan(monkeypatch, tmp_path, [none, none, "ok"])
    assert result is not None and waits == [60, 180]


# Checks that with retries off the first rate limit pauses the call.
def test_retries_off_pauses_at_the_first_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    soon = classify.Failure(classify.LIMITED, "slow", 429, "zai_rate_limit", time.time() + 30)
    with pytest.raises(plan_role.PlanPaused) as stop:
        _plan(monkeypatch, tmp_path, [soon])
    assert stop.value.failure.kind == classify.LIMITED and stop.value.provider == "glm-coding"


# ------------------------------------------------------------------ a usage limit, through the real binary

# Checks with the pinned Claude Code that a usage limit pauses with the provider's reset
# time and only the plan's endpoint was reached.
@pytest.mark.toolchain
@needs_claude()
def test_a_usage_limit_pauses_on_the_plan_and_sends_nothing_to_an_api(glm):
    at = int(time.time()) + 3600
    glm.world.reply = lambda body, n: limit("1308", reset_at=at)
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.EXHAUSTED and stop.value.failure.reset_at == at
    assert glm.world.hosts() == {"api.z.ai"} and glm.world.paths() == {
        "/api/anthropic/v1/messages"}, "the plan's endpoint only: nothing went to an API"
