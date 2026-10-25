# tests/providers/test_limit_retry_world.py
# Purpose: Checks recovery from a usage limit that came with no reset time,
#   through the supported Try again, on the real runtimes against the stand-in
#   providers.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_kimi_recovery_repeat.py imports LimitedAnswers,
#   _KimiKey, live and the run helpers.
#
# The real UI server, the sandboxed conversation turn it starts, the
# supervisor's broker and the pinned runtimes (Codex, Claude Code, Claude Code
# as the GLM Coding Plan, the Kimi Code CLI's stand-in) are the product; only
# the providers are stand-ins (tests/support/planner_world.py), and no API key
# exists anywhere unless a test says so. A run paused at such a limit is the
# real `harness run` in the real sandbox on the stand-in Z.ai endpoint
# (tests/support/recovery_run_world.py). Each journey runs on one runtime so
# that every runtime family runs one (the shared rule is held for every
# connection, without a runtime, in tests/providers/test_limit_availability.py),
# and the paid-API one on three connections:
# - a limit with no reset time stops the turn (or pauses the run) with its
#   message and its work kept; every place that judges the connection then
#   says Unavailable, in the same sentence;
# - Try again sends nothing: the provider's request log is as it was between
#   the click and the next real use; that next call is the one attempt, and
#   when it completes the record ends and every consumer says Available;
# - repeated refusals are bounded: three in a row, then Try again is replaced
#   by a pause with its end time, which the server keeps; the provider saw
#   exactly those attempts; and the message, the checkpoint and the spend are
#   as the first refusal left them;
# - Try again re-enables one connection for one attempt, and neither the saved
#   chain's order nor the approved allowance is bypassed.
# They need the pinned runtimes and a sandbox, and are marked toolchain and
# slow.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.providers import accounts
from harness.runtime import confine, sandbox
from tests.support import recovery_run_world as rrw
from tests.support.claude_standin import needs_claude_code
from tests.support.glm_coding_fixture import needs_claude
from tests.support.limit_world import asked, consumers, kimi_key_plan, rid
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import (
    QUESTION,
    api,
    audit_of,
    open_conversation,
    plan_ui_factory,
    retry,
    settle,
)

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

CAN, WHY = sandbox.available()
LIVE = [pytest.mark.slow, pytest.mark.toolchain,
        pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
        pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
CONNECTIONS = [pytest.param("chatgpt", marks=needs_codex()),
               pytest.param("claude-code", marks=needs_claude_code()),
               pytest.param("glm-coding", marks=needs_claude()),
               "kimi-code",
               "kimi-code:key"]


# Returns the CONNECTIONS params (with their runtime marks) whose route is one
# of `routes`, so each journey runs on the connections it names.
def on(*routes):
    return [c for c in CONNECTIONS if (c.values[0] if hasattr(c, "values") else c) in routes]


# Applies the slow, toolchain, sandbox and Landlock marks to a test.
def live(test):
    for mark in LIVE:
        test = mark(test)
    return test


# Provides plan_ui_factory's Task Planner UI worlds with one more: Kimi Code
# reached with its membership key ("kimi-code:key"). Function scope.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support import planner_world

    # Kimi Code reached with its membership key is one more world of the Task Planner's turns.
    monkeypatch.setitem(planner_world.PLANS, "kimi-code:key", kimi_key_plan())
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Posts Try again for `route` with the given scope; returns (status, answer).
def try_again(ui, route, **scope):
    return api(ui, "POST", f"/api/providers/{route}/try-again", scope)


# Asserts every consumer says the connection is unavailable, with one shared
# sentence, and returns that sentence.
def unavailable_everywhere(ui, name) -> str:
    got = consumers(name, ui)
    assert {k: v[0] for k, v in got.items()} == {k: False for k in got}, got
    [sentence] = {v[1] for v in got.values()}
    return sentence


# Asserts every consumer says the connection is available, with no reason.
def available_everywhere(ui, name) -> None:
    got = consumers(name, ui)
    assert got == {k: (True, "") for k in got}, got


# ------------------------------------------------------------------ the Task Planner's conversation

# On the Claude subscription: a limit with no reset time stops the turn with no
# time invented and every consumer says Unavailable; Try again sends nothing and
# makes it available; the next turn is the one attempt, completes, ends the
# record, and every consumer says Available. No API provider is asked.
@live
@pytest.mark.parametrize("route", on("claude-code"))
def test_an_unknown_reset_limit_recovers_through_try_again_and_every_consumer_follows(plan_ui_for, route):
    name, route = route, rid(route)
    ui, plan = plan_ui_for(name)
    plan.limit(None)
    sid = open_conversation(ui)
    stopped = settle(ui, sid)
    assert stopped["turn"]["state"] == "failed" and stopped["turn"]["failure"] == "plan_limit"
    assert stopped["turn"]["reset_at"] is None, "no time is invented"
    state = accounts.limit_of(route)
    assert state["unknown_reset"] and state["attempts"] == 1 and state["can_retry"]
    sentence = unavailable_everywhere(ui, name)
    assert "no reset time was given" in sentence and "retry when you are ready" in sentence
    # The way on: the click. The request log is as it was; the connection can take one attempt.
    seen = asked(plan)
    status, got = try_again(ui, route, session=sid)
    assert status == 200 and got["ok"] and got["granted"], got
    assert asked(plan) == seen, "Try again sent nothing to the provider"
    assert accounts.limit_of(route)["retry_granted"] is True
    available_everywhere(ui, name)
    # The next real use: the provider answers this time; the completed call ends the record.
    plan.clear()
    answered = retry(ui, sid, "req-after-try-again")
    assert answered["turn"]["state"] == "completed" and answered["turns"][-1]["who"] == "spec"
    assert QUESTION[:30] in answered["turns"][-1]["text"]
    assert asked(plan) > seen, "the call that made it was the turn's own"
    assert plan.recorded_limit() in (None, {}), "a completed call ended the limit"
    assert accounts.limit_of(route)["limited"] is False and accounts.limit_of(route)["unknown_reset"] is False
    available_everywhere(ui, name)
    assert ui["isolation"]["provider_standin"].seen == [], "no API provider was asked"


# On Kimi Code: three refused tries, each Try again sending nothing and each
# attempt the same bounded call, keep the message and spend; then Try again is
# replaced by a pause with its end time that no request can change, a plain
# retry asks nothing, and the provider saw exactly the three attempts.
@live
@pytest.mark.parametrize("route", on("kimi-code"))
def test_repeated_refusals_are_bounded_and_the_conversation_keeps_its_message(plan_ui_for, route):
    name, route = route, rid(route)
    ui, plan = plan_ui_for(name)
    plan.limit(None)
    sid = open_conversation(ui)
    first = settle(ui, sid)
    assert first["turn"]["failure"] == "plan_limit"
    per_attempt = [asked(plan)]
    assert per_attempt[0] > 0
    for n in (2, 3):
        before = asked(plan)
        status, got = try_again(ui, route, session=sid)
        assert status == 200 and got["granted"], got
        assert asked(plan) == before, "the click sent nothing"
        again = retry(ui, sid, f"req-try-{n}")
        assert again["turn"]["failure"] == "plan_limit", again["turn"]
        per_attempt.append(asked(plan) - before)
        assert per_attempt[-1] > 0, "the one attempt reached the provider"
        assert accounts.limit_of(route)["attempts"] == n
        assert again["turns"] == first["turns"] and again["status"] == "awaiting_human", "the message is kept"
        assert again["spend_usd"] == 0
    assert len({per_attempt[0], *per_attempt[1:]}) == 1, per_attempt     # each try is the same bounded call
    # After the third refusal, Try again is replaced by a pause with its end.
    state = accounts.limit_of(route)
    assert state["attempts"] == accounts.MAX_REFUSALS and state["can_retry"] is False
    assert state["cooldown_until"] > time.time() + accounts.COOLDOWN_SECONDS - 120
    sentence = unavailable_everywhere(ui, name)
    assert "3 tries were refused" in sentence and "Try again returns at" in sentence
    total = asked(plan)
    status, denied = try_again(ui, route, session=sid)
    assert status == 409 and denied["granted"] is False
    # The refusal says the card's whole reason: the sentence every consumer shows, then
    # what the usage reading beside it shows. That reading was made for the refusal, so
    # it is not older than it, and it shows no window used up.
    assert denied["error"] == accounts.routes()[route].reason, denied["error"]
    assert denied["error"].startswith(sentence + " ")
    assert "after the refusal, shows no window used up" in denied["error"], denied["error"]
    # Whatever is sent, nothing changes: the pause is the server's, and nothing is asked.
    for body in ({"session": sid}, {"session": sid, "attempts": 0, "cooldown_until": 0}, {}):
        assert try_again(ui, route, **body)[0] == 409
    plain = retry(ui, sid, "req-during-the-pause")
    assert plain["turn"]["failure"] == "plan_limit" and asked(plan) == total, "nothing is asked of it"
    assert plain["turns"] == first["turns"] and plain["spend_usd"] == 0
    assert total == sum(per_attempt), "the provider saw exactly the three attempts"
    assert ui["isolation"]["provider_standin"].seen == []


# With an API backup saved after the plan: without an allowance, Try again
# outside the chain is refused, the plan takes its one attempt and its refusal
# stops the turn with nothing billed; with the allowance, the saved order holds
# (the plan first), and the paid backup waits for the person's Allow and then
# runs inside the allowance.
@live
@pytest.mark.parametrize("route", on("chatgpt", "kimi-code", "kimi-code:key"))
def test_try_again_never_moves_a_turn_to_an_api_model_or_spends_without_the_allowance(plan_ui_for, route):
    from harness.runtime import agent_profiles as ap

    name, route = route, rid(route)
    ui, plan = plan_ui_for(name, keys=True)
    backup = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
    ap.save("spec", {"route": route, "model": plan.model}, [backup])
    mode = ui["state"].conversation_mode("")
    ui["state"]._allowances[mode] = 0.0
    plan.limit(None)
    sid = open_conversation(ui)
    stopped = settle(ui, sid)
    assert stopped["turn"]["failure"] == "plan_limit" and "spending limit" in stopped["turn"]["error"].lower()
    assert ui["isolation"]["provider_standin"].seen == []
    seen = asked(plan)
    # An outsider is not in the saved chain: Try again for it changes nothing.
    status, got = try_again(ui, "glm-coding", session=sid)
    assert status == 409 and got["granted"] is False
    status, got = try_again(ui, route, session=sid)
    assert status == 200 and got["granted"] is True
    assert asked(plan) == seen
    done = retry(ui, sid, "req-no-allowance")
    assert done["turn"]["failure"] == "plan_limit", "the plan was refused again, and nothing paid took over"
    assert asked(plan) > seen, "the plan took its one attempt"
    assert done["spend_usd"] == 0 and ui["isolation"]["provider_standin"].seen == []
    assert not [e for rid in done["run_ids"] for e in audit_of(ui, rid) if e["event"] == "call_dispatched"]
    assert accounts.limit_of(route)["attempts"] == 2
    # With the allowance approved, the saved order is kept: the plan first, then (and only then) the
    # backup, inside that allowance.
    ui["state"]._allowances[mode] = 2.0
    assert try_again(ui, route, profile="spec")[0] == 200
    second = open_conversation(ui, "Another task: pagination drops a page.")
    # The conversation's limit is shown, not approved: the paid backup waits for
    # the person's Allow for this conversation, and nothing is billed until then.
    waiting = settle(ui, second)
    assert waiting["turn"]["state"] == "failed" and waiting["turn"]["approval"], waiting["turn"]
    assert ui["isolation"]["provider_standin"].seen == []
    status, _ = api(ui, "POST", f"/api/session/{second}/paid-backups",
                    {"approve": True, "request_id": "req-allow-paid"})
    assert status == 202, status
    moved = settle(ui, second)
    assert moved["turn"]["state"] == "completed", moved["turn"]
    run_id = moved["run_ids"][-1]           # the turn the Allow retried
    [move] = [e for e in audit_of(ui, run_id) if e["event"] == "chain_transition"]
    assert (move["from_route"], move["to_route"]) == (route, "anthropic"), "the saved order"
    assert 0 < moved["spend_usd"] <= 2.0, "inside the conversation's allowance"
    rows = [json.loads(x) for x in (ui["state"].runs_root / run_id / "proxy.jsonl").read_text().splitlines()]
    # (with the membership key the plan's own refused call went through the proxy too, at no per-token billing)
    assert {r["provider"] for r in rows if r["billing"] == "api"} == {"anthropic"}
    assert {r["provider"] for r in rows if r["billing"] != "api"} <= {route}


# ================================================================== a paused run: the real command, the real sandbox
#
# Builder A's chain is the GLM Coding Plan alone. The stand-in Z.ai coding endpoint lets the
# builder make its one tool call, then answers every request with Z.ai's usage-limit refusal
# that names no reset time, until a test says it has recovered. A GLM API key is connected and
# the team's allowance is approved, but the API is not in Builder A's chain, so it is never asked.

# Returns the run's audit records of event `name`.
def _run_events(run, name):
    return [e for e in audit_of_run(run) if e["event"] == name]


# Returns the run's audit records.
def audit_of_run(run) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


BASE_ANSWERS = rrw.PlanAnswers          # before a test replaces it with ``LimitedAnswers``


# Stand-in GLM Coding Plan answers for a builder: its fix (one terminal command)
# and report, but while `refusing` every request after that tool call is the
# usage-limit refusal with no reset time; `attempts` counts those refusals.
class LimitedAnswers:
    # Wraps the recovery world's base answers and starts refusing.
    def __init__(self, world, *, revoke_after_tool: bool):
        self.inner = BASE_ANSWERS(world, revoke_after_tool=revoke_after_tool)
        self.refusing = True
        self.attempts = 0

    # The wrapped answers' tool-call count.
    @property
    def tool_calls(self):
        return self.inner.tool_calls

    # The wrapped answers' world.
    @property
    def world(self):
        return self.inner.world

    # Sets the wrapped answers' world.
    @world.setter
    def world(self, value):
        self.inner.world = value

    # Returns the answer for request `n`: the one tool call, then refusals while
    # refusing, else the wrapped answer.
    def __call__(self, body, n):
        from tests.support.claude_standin import acted, answer_schema
        from tests.support.model_recorder import FIX
        from tests.support.zai_coding_world import limit

        if "implemented" in set(answer_schema(body).get("properties") or {}):
            if not acted(body) and self.inner.tool_calls == 0:
                self.inner.tool_calls += 1
                return {"tool": "mcp__haskap__terminal", "input": {"command": FIX}}
            if self.refusing:
                self.attempts += 1
                return limit("1308")
        return self.inner(body, n)


# Returns the team definition as the product freezes it, Builder A on `chain`
# alone, every other agent on a model of another family, with the allowance
# approved; asserts it validates.
def _definition(world, chain):
    import contextlib

    from harness.workflow import v4
    from tests.support.demo_scenarios import CLAUDE, KIMI, OPENAI

    with contextlib.chdir(world.work):
        params = v4.build_parameters(world.cfg, builders=1)
        for slot, a in params["agents"].items():
            a["chain"] = [CLAUDE if slot == "design-reviewer" else OPENAI]
        params["agents"]["builder-a"]["chain"] = list(chain)
        # Documentation builds the change too: of neither reviewer's family.
        params["agents"]["documentation"]["chain"] = [KIMI]
        params["allowance_approved"] = True
        params["run_usd"] = 3.0
        params["max_rounds"] = 2
        problems = v4.check_parameters(params, world.cfg, world.config_path)
        assert not problems, [(p.path, p.message) for p in problems]
        return v4.canonical(params, world.cfg, world.config_path)


# The GLM Coding Plan under test: the pinned Claude Code against the stand-in
# Z.ai coding endpoint, read through the world's plan answers.
class _Glm:
    route, name = "glm-coding", "GLM Coding Plan"

    # Keeps the run world.
    def __init__(self, w, monkeypatch):
        self.w = w

    # The GLM Coding Plan selection Builder A runs on.
    @property
    def entry(self):
        from tests.support.demo_scenarios import GLM_PLAN

        return GLM_PLAN

    # Returns the GLM Coding Plan's recorded limit, or None.
    def limit(self):
        from harness.subscription import glm_coding

        return (glm_coding.account() or {}).get("limit")

    # Returns how many model requests the stand-in received.
    def asked(self) -> int:
        return len(self.w.plan.messages_requests())

    # Turns the stand-in's refusals on or off.
    def refusing(self, flag: bool) -> None:
        self.w.plan_answers.refusing = flag

    # Returns how many requests the stand-in refused.
    def refused(self) -> int:
        return self.w.plan_answers.attempts

    # Returns how many tool calls the builder made.
    def tool_calls(self) -> int:
        return self.w.plan_answers.tool_calls

    # Asserts that neither the API stand-in nor any other Z.ai path was asked.
    def untouched(self) -> None:
        assert self.w.api.posts == [] and self.w.plan.foreign == []


# Kimi Code stand-in answers for a builder: its fix (one terminal command) and
# report, but once the tool call is made every request is the documented 5-hour
# limit while `refusing` (Kimi names no reset time).
class _KimiBuilder:
    # Hooks itself into the stand-in's mode and script, refusing from the start.
    def __init__(self, srv):
        self.srv, self.refusing, self.tool_calls, self.refused = srv, True, 0, 0
        srv.code_mode_for = self.mode
        srv.script = self.answer

    # Returns the stand-in mode for a request: "5h" while refusing after the tool
    # call (counting it), else "ok".
    def mode(self, body):
        if self.refusing and self.tool_calls > 0:
            self.refused += 1
            return "5h"
        return "ok"

    # Returns the builder's answer: finish once a tool result is in, else the one
    # terminal call.
    def answer(self, body):
        from tests.support.model_recorder import FIX

        if any(m.get("role") == "tool" for m in body.get("messages") or []):
            return {"tool_call": ("finish", {"message": "done", "implemented": True,
                                             "what_changed": "ceiling division",
                                             "test_added": "test_a_partial_last_page_counts"})}
        self.tool_calls += 1
        return {"tool_call": ("terminal", {"command": FIX})}


# Kimi Code reached with its membership key under test: Haskap's own model
# client and the run's egress proxy against the Kimi Code stand-in; no Kimi
# sign-in exists.
class _KimiKey:
    route, name = "kimi-code", "Kimi Code"

    # Starts the stand-in, saves the membership key and points the endpoints
    # override at the stand-in.
    def __init__(self, w, monkeypatch):
        import json

        from harness.runtime import provider_keys
        from harness.runtime.provider_keys import ENDPOINTS_ENV
        from tests.support import kimi_standin

        self.w = w
        self.srv = kimi_standin.start()
        self.builder = _KimiBuilder(self.srv)
        provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
        monkeypatch.setenv(ENDPOINTS_ENV, json.dumps({"kimi-code": self.srv.base}))

    # The Kimi Code selection Builder A runs on.
    @property
    def entry(self):
        return {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}

    # Returns the membership key's recorded limit, or None.
    def limit(self):
        from harness.subscription import kimi_key

        return (kimi_key.account() or {}).get("limit")

    # Returns how many POST requests the stand-in received.
    def asked(self) -> int:
        return len([x for x in self.srv.seen if x["method"] == "POST"])

    # Turns the stand-in's refusals on or off.
    def refusing(self, flag: bool) -> None:
        self.builder.refusing = flag

    # Returns how many requests the stand-in refused.
    def refused(self) -> int:
        return self.builder.refused

    # Returns how many tool calls the builder made.
    def tool_calls(self) -> int:
        return self.builder.tool_calls

    # Asserts that neither the API stand-in nor the Kimi Platform path was asked.
    def untouched(self) -> None:
        assert self.w.api.posts == [] and not [x for x in self.srv.seen if x["path"] == "/v1/chat/completions"]

    # Shuts the stand-in down.
    def close(self) -> None:
        self.srv.shutdown()


# Provides a run's whole world (the real command, the real sandbox, the real UI
# server) with Builder A's chain the connection under test alone, as w.kind;
# closes it afterwards. Function scope, parametrized indirectly by route.
@pytest.fixture
def world(request, tmp_path, monkeypatch):
    monkeypatch.setattr(rrw, "PlanAnswers", LimitedAnswers)
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=False, api_accepts="old")
    w.kind = (_Glm if request.param == "glm-coding" else _KimiKey)(w, monkeypatch)
    try:
        yield w
    finally:
        if hasattr(w.kind, "close"):
            w.kind.close()
        w.close()


# Calls the run world's UI API (GET, or POST with `body`) and returns the
# answer.
def _run_api(ui, path, body=None):
    from tests.support import github_world as gw

    return gw.get(ui, path) if body is None else gw.post(ui, path, body)[1]


# Returns the paused run's recovery view from its live page.
def _recovery(ui, run):
    return _run_api(ui, f"/api/run/{run.name}/live")["continuation"]["recovery"]


# Waits for the run a continuation started and returns its directory.
def _finish(world, response) -> Path:
    assert response["ok"] is True, response
    new_id = response["run_id"]
    code = world.state.started[new_id].process.wait(timeout=900)
    run = world.runs / new_id
    assert (run / "audit.jsonl").exists(), (code, world.children_log.read_text()[-2000:])
    return run


# Asserts the run paused (not failed) at the limit with no reset time: its work
# saved, a checkpoint, one failed entry on `route`.
def _pause(run, route: str) -> None:
    from harness.subscription import continuation

    names = [e["event"] for e in audit_of_run(run)]
    assert "run_failed" not in names, names[-12:]
    assert _run_events(run, "ticket_outcome")[-1]["status"] == "paused_limit"
    [stop] = _run_events(run, "chain_exhausted")[-1:]
    assert stop["action"] == "paused" and stop["reason"] == "limit" and stop["reset_at"] is None
    assert [(e["route"], e["outcome"]) for e in stop["entries"]] == [(route, "failed")]
    assert continuation.checkpoint(run) is not None


# A run paused at the GLM Coding Plan's limit: the page offers only Try again;
# Retry now and a connection outside the chain are refused; the click sends
# nothing and makes the route available; the resumed run's own call is the
# attempt, completes to approval, ends the limit, repeats no tool call and
# approves no new spending.
@live
@pytest.mark.parametrize("world", on("glm-coding"), indirect=True)
def test_a_paused_run_recovers_through_try_again_without_the_click_sending_anything(world, monkeypatch):
    from harness.providers import accounts
    from harness.record import checkpoints

    k = world.kind
    out, _code, run = world.run(_definition(world, [k.entry]))
    _pause(run, k.route)
    limit = k.limit()
    assert limit["reset_at"] is None and limit["attempts"] == 1, out[-1500:]
    builds = _run_events(run, "build")
    assert builds and builds[-1]["snapshot"] == "checkpoint", "the builder's work is kept"
    assert k.tool_calls() == 1

    # The page's own view: unavailable, with Try again (and no Retry now, no Wait: nothing is known).
    ui = world.server(monkeypatch)
    rec = _recovery(ui, run)
    [route] = rec["routes"]
    assert (route["state"], route["unknown_reset"], route["reset_at"]) == ("limited", True, None)
    acts = rec["actions"]
    assert acts["retry"]["enabled"] is False and acts["wait"]["enabled"] is False
    assert acts["try_again"]["enabled"] is True
    assert [r["route"] for r in acts["try_again"]["routes"]] == [k.route]
    assert "usage limit" in rec["routes"][0]["what"]
    asked_before = k.asked()

    # Retry now is not offered and does not start anything; a connection outside the chain is not touched.
    refused = _run_api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "t-1"})
    assert refused["ok"] is False and not world.state.started and checkpoints.records(run) == []
    outside = _run_api(ui, f"/api/run/{run.name}/continuation",
                       {"action": "try_again", "routes": ["claude-code"], "key": "t-2"})
    assert outside["ok"] is False and "not in this agent's chain" in outside["error"]
    assert k.limit() == limit and checkpoints.records(run) == []

    # The click, with the resume held back: the connection may take one attempt; nothing was sent.
    real = world.state._resume_with
    held: list = []
    monkeypatch.setattr(world.state, "_resume_with", lambda *a, **kw: held.append(a) or {})
    click = _run_api(ui, f"/api/run/{run.name}/continuation",
                     {"action": "try_again", "routes": [k.route], "key": "t-3"})
    assert click["ok"] is True and held and not world.state.started, click
    assert k.asked() == asked_before, "the click sent no request"
    assert k.limit().get("retry_granted_at")
    rec = _recovery(ui, run)
    assert [r["state"] for r in rec["routes"]] == ["available"]
    assert rec["actions"]["retry"]["enabled"] is True and rec["actions"]["try_again"]["shown"] is False

    # The next real use: the provider answers this time. The same run is resumed from its checkpoint.
    k.refusing(False)
    monkeypatch.setattr(world.state, "_resume_with", real)
    done = _run_api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "t-4"})
    resumed = _finish(world, done)
    final = _run_events(resumed, "ticket_outcome")[-1]
    assert final["status"] == "awaiting_approval", [e["event"] for e in audit_of_run(resumed)][-12:]
    assert k.asked() > asked_before, "the resumed run's own call was the attempt"
    assert k.limit() is None, "the completed call ended the limit"
    # The plan runtime's own thread continues where it stopped, and a builder on the membership key goes on
    # from its conversation and the work the checkpoint kept: on neither is the finished tool call made
    # again (tests/subscriptions/test_kimi_recovery_repeat.py).
    assert k.tool_calls() == 1
    k.untouched()          # the GLM API is not in Builder A's chain and was never asked
    approvals = checkpoints.records(run)
    assert [r["state"] for r in approvals] == ["approved", "applied"]
    assert approvals[0]["amount_usd"] == 0.0, "nothing new was approved to spend"
    # Every consumer says Available again, from the same record.
    assert accounts.routes()[k.route].state == "ready" and accounts.routes()[k.route].limit is None


# On Kimi Code by key, each Try again resumes a run that pauses again with its
# work; after three refused tries the panel offers a pause instead, a further
# Try again starts nothing, and the provider saw exactly three equal attempts
# and the one tool call.
@live
@pytest.mark.parametrize("world", on("kimi-code:key"), indirect=True)
def test_repeated_refusals_pause_the_run_each_time_with_its_work_and_then_try_again_waits(world, monkeypatch):
    from harness.record import checkpoints

    k = world.kind
    _out, _code, run = world.run(_definition(world, [k.entry]))
    _pause(run, k.route)
    ui = world.server(monkeypatch)
    runs = [run]
    refused = [k.refused()]       # the requests the provider refused for each attempt
    assert 1 <= refused[0] <= 3, "one call, with the few bounded retries the runtime makes itself"
    for n in (2, 3):
        assert k.limit()["attempts"] == n - 1
        before, before_refused = k.asked(), k.refused()
        done = _run_api(ui, f"/api/run/{runs[-1].name}/continuation",
                        {"action": "try_again", "routes": [k.route], "key": f"b-{n}"})
        nxt = _finish(world, done)
        assert k.asked() > before, "the allowed attempt reached the provider"
        _pause(nxt, k.route)
        refused.append(k.refused() - before_refused)
        assert k.limit()["attempts"] == n
        assert [r["state"] for r in checkpoints.records(runs[-1])] == ["approved", "applied"]
        runs.append(nxt)
    # Three refused tries in a row: the panel offers a pause instead of Try again.
    rec = _recovery(ui, runs[-1])
    t = rec["actions"]["try_again"]
    assert t["shown"] and t["enabled"] is False and t["routes"] == []
    [paused] = t["cooldown"]
    assert paused["attempts"] == 3 and paused["until"] > time.time() + accounts_cooldown() - 120
    assert rec["actions"]["retry"]["enabled"] is False
    started, asked = len(world.state.started), k.asked()
    denied = _run_api(ui, f"/api/run/{runs[-1].name}/continuation",
                      {"action": "try_again", "routes": [k.route], "key": "b-4"})
    assert denied["ok"] is False and "returns at" in denied["error"]
    assert len(world.state.started) == started and k.asked() == asked
    assert k.limit()["attempts"] == 3 and not k.limit().get("retry_granted_at")
    # The provider saw exactly three attempts, each the same bounded call, the first run's tool
    # call once, and nothing else: no loop, no poll, no request to a route the chain does not list.
    assert len(set(refused)) == 1 and k.refused() == 3 * refused[0], refused
    assert k.tool_calls() == 1
    k.untouched()
    assert [len(_run_events(r, "chain_exhausted")) for r in runs] == [1, 1, 1]


# Returns accounts.COOLDOWN_SECONDS.
def accounts_cooldown() -> float:
    from harness.providers import accounts

    return accounts.COOLDOWN_SECONDS
