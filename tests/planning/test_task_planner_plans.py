# tests/planning/test_task_planner_plans.py
# Purpose: Checks where a turn of Haskap on a subscription plan runs, how it moves along its
#   saved chain, and what a person is told when it cannot run.
# Used by: pytest (scripts/run_tests.py collects it); its fixtures and helpers are also imported
#   by tests/planning/test_planner_turn_collection.py and tests/providers/test_disconnect_planner.py, and tests/support/prelive.py names some of its tests by node id.
# A plan entry in the chain is judged like any agent's (connected, signed in, at a limit now),
# a paid entry behind it needs the conversation's allowance, and no entry outside the chain is
# ever used; a plan's classified failure moves the turn along the chain only when the plan is
# unavailable or at a limit, never for the task's own failure; a chain that ran out says which
# connection stopped it, when its limit resets and what fixes it. These call the chain logic
# with stand-in role calls. (The real UI server's sandboxed `harness spec-turn` half went with
# that command, M13 S5: the UI no longer starts such a turn; Haskap that replaced it
# is tests/haskap_agents/ and tests/ui/test_plan_on_host.py's.)

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SpecOut
from harness.decide import spec_session
from harness.providers import accounts, availability
from harness.runtime import agent_profiles as ap
from harness.runtime import confine, sandbox
from harness.subscription import classify, plan_role, schema
from tests.support import team_world as tw
from tests.support.claude_fixture import toolchains_root
from tests.support.claude_standin import needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import (
    connected,
)

# Imported for its autouse, module-scoped lift: the Kimi Code membership key sent by Haskap's
# own client, a path the provider rules keep Haskap from using, exercised against stand-ins
# only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

CHATGPT = tw.sel("chatgpt", "openai/gpt-5.6-terra")
CLAUDE_SUB = tw.sel("claude-code", "anthropic/claude-sonnet-5")
KIMI_PLAN = tw.sel("kimi-code", "kimi-code/kimi-for-coding")
OPENAI_API = tw.sel("openai", "openai/gpt-5.6-terra")
ANTHROPIC_API = tw.sel("anthropic", "anthropic/claude-opus-5")


# ------------------------------------------------------------------ the profile and its availability

# Each subscription plan whose model reads images, once connected, is available for and can be
# saved as Haskap, and the saved chain judges it by the connection's own state (the
# GLM Coding Plan, whose models read no images, never can:
# tests/research_vision/test_planner_sees_attachments.py).
@pytest.mark.parametrize("choice", [CHATGPT, CLAUDE_SUB, KIMI_PLAN],
                         ids=["chatgpt", "claude-code", "kimi-code"])
def test_every_subscription_connection_can_be_saved_as_the_task_planner_once_connected(
        monkeypatch, choice):
    tw.routes(monkeypatch, connected=("chatgpt", "claude-code", "glm-coding", "kimi-code"))
    assert availability.of(choice, ap.BY_ID["spec"].needs, profile="spec")["available"]
    assert ap.save("spec", choice, []).primary == choice
    view = ap.view("spec")
    assert view["chain"][0]["available"] is True


# Saving a plan that is not connected is refused with the connection's own reason, and
# nothing is saved.
def test_a_plan_that_is_not_connected_is_refused_for_the_task_planner_with_the_connection_s_reason(
        monkeypatch):
    tw.routes(monkeypatch, connected=("openai",), chatgpt=tw.route(
        "chatgpt", "not_connected", "Sign in with ChatGPT in Settings, Model providers."))
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("spec", CHATGPT, [])
    [problem] = refused.value.problems
    assert problem == {"slot": "primary",
                       "message": "Sign in with ChatGPT in Settings, Model providers."}
    assert ap.get("spec") is None


# ------------------------------------------------------------------ the first message

# Planner options label each saved model plan or api and list the paid backups that could
# take over from a plan primary; a paid primary or a lone plan lists none.
def test_planner_options_say_how_each_saved_model_is_billed_and_which_paid_ones_could_take_over(
        monkeypatch, ui):
    tw.routes(monkeypatch, connected=("chatgpt", "openai", "anthropic"))
    ap.save("spec", CHATGPT, [OPENAI_API, ANTHROPIC_API])
    opts = ui["state"].planner_options()
    assert [c["billing"] for c in opts["chain"]] == ["plan", "api", "api"]
    assert opts["selected"]["route"] == "chatgpt"
    assert [p["route"] for p in opts["paid_backups"]] == ["openai", "anthropic"], (
        "a plan that reaches its limit may continue on these and on no other")
    only = ap.save("spec", CHATGPT, [])
    assert only.backups == []
    assert ui["state"].planner_options()["paid_backups"] == []
    ap.save("spec", OPENAI_API, [CHATGPT])
    assert ui["state"].planner_options()["paid_backups"] == [], "a paid primary names no further spending"


# ------------------------------------------------------------------ moving along the chain

# Creates and saves a conversation whose planner record holds `chain` and `allowance`.
# Inputs: approved is what the person allowed the conversation's paid backups to spend (their
#   Allow, `spec.approve_paid_backups`); None for no Allow.
# Returns: (session, tickets root).
def _session(tmp_path, chain, *, allowance=0.5, approved=None):
    tickets = tmp_path / "tickets"
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="fix total",
        planner={"model": chain[0]["model"], "route": chain[0]["route"], "chain": chain,
                 "allowance_usd": allowance,
                 **({} if approved is None else {"paid_backups_approved_usd": approved})})
    spec_session.append(s, "human", "fix total")
    spec_session.save(s, tickets)
    return s, tickets


# Returns: the PlanPaused a ChatGPT plan call ends with at its usage limit (optional reset
#   time), as the plan path raises it.
def _limit(*, reset=None):
    f = classify.Failure(classify.EXHAUSTED, "stand-in", 429, "usageLimitExceeded", reset)
    return plan_role.PlanPaused(f, provider="openai", model="gpt-5.6-terra", role="spec")


# Returns: the PlanPaused a Claude subscription call ends with when its sign-in ended (AUTH).
def _signed_out():
    f = classify.Failure(classify.AUTH, "The sign-in ended", 401, "unauthorized")
    return plan_role.PlanPaused(f, provider="claude-code", model="claude-sonnet-5", role="spec")


# Returns: a planner answer that asks the person a question.
def _ask(reply="Which file?"):
    return SpecOut(ready=False, reply=reply)


# Runs one turn through `spec.advance` with sdk_stages.run_traced_role replaced: each chain
# entry's call is answered by script[route] (an exception to raise, or the answer).
# Returns: (session, the (route, model) pairs asked in order, the audit events).
# Side effects: patches run_traced_role and image_inspection.AUDIT for the call, restoring both.
def _turn(tmp_path, config, chain, script, *, allowance=0.5, approved=None):
    asked: list[tuple[str, str]] = []
    events = []

    # Audit recorder: keeps every recorded event in `events`.
    class Audit:
        # Appends the event.
        def record(self, e):
            events.append(e)

    # Stand-in role call: records the entry asked and raises or returns its scripted answer.
    async def fake(**kw):
        entry = kw["_entry"]
        asked.append((entry.route, entry.model))
        out = script[entry.route]
        if isinstance(out, BaseException):
            raise out
        return out, object()

    import harness.agents.sdk_stages as stages
    from harness.decide import image_inspection

    s, tickets = _session(tmp_path, chain, allowance=allowance, approved=approved)
    token = image_inspection.AUDIT.set(Audit())
    old = stages.run_traced_role
    stages.run_traced_role = fake
    try:
        done = asyncio.run(spec_mod.advance(
            session=s, config=config.model_copy(update={"runs_root": tmp_path / "runs"}),
            config_path=CONFIG, tickets_root=tickets))
    finally:
        stages.run_traced_role = old
        image_inspection.AUDIT.reset(token)
    return done, asked, events


# A plan call that ends at its confirmed usage limit moves the turn to the next saved entry,
# in the saved order, recorded as a limit transition.
def test_a_plan_call_at_its_limit_moves_the_turn_to_the_saved_backup(
        tmp_path, config, monkeypatch):
    connected(monkeypatch, "chatgpt", "claude-code")
    chain = [CHATGPT, CLAUDE_SUB]
    done, asked, events = _turn(tmp_path, config, chain, {
        "chatgpt": _limit(), "claude-code": _ask("Answered on the Claude subscription.")})
    assert asked == [("chatgpt", CHATGPT["model"]), ("claude-code", CLAUDE_SUB["model"])]
    assert done.turns[-1].text == "Answered on the Claude subscription."
    [move] = [e for e in events if e.EVENT == "chain_transition"]
    assert (move.from_route, move.to_route, move.cause["class"]) == ("chatgpt", "claude-code", "limit")


# A plan whose sign-in ended is unavailable: the turn moves on to the next entry, recorded as
# an unavailable transition.
def test_a_plan_whose_sign_in_ended_is_unavailable_and_the_turn_moves_on(tmp_path, config, monkeypatch):
    connected(monkeypatch, "claude-code", "chatgpt")
    _, asked, events = _turn(tmp_path, config, [CLAUDE_SUB, CHATGPT], {
        "claude-code": _signed_out(), "chatgpt": _ask("On the ChatGPT plan.")})
    assert [r for r, _ in asked] == ["claude-code", "chatgpt"]
    [move] = [e for e in events if e.EVENT == "chain_transition"]
    assert move.cause["class"] == "unavailable"


# A role that could not finish or a connection interrupted mid-call is not the plan being
# unavailable: the turn ends on the entry that ran it, and the next entry is never asked.
def test_a_failure_that_is_the_task_s_own_never_changes_the_model(tmp_path, config, monkeypatch):
    connected(monkeypatch, "chatgpt", "claude-code")
    never = AssertionError("the next entry was asked")
    for kind, code in ((classify.ROLE, "haskapRequestBound"), (classify.AMBIGUOUS, "")):
        f = classify.Failure(kind, "stand-in", None, code)
        err = (plan_role.PlanPaused(f, provider="openai", model="m", role="spec")
               if kind in classify.PAUSES else plan_role.PlanRefused(f))
        with pytest.raises((plan_role.PlanPaused, plan_role.PlanRefused)):
            _turn(tmp_path, config, [CHATGPT, CLAUDE_SUB], {"chatgpt": err, "claude-code": never})


# A subscription-only chain at its limit stops with a plan_limit view naming the plan and its
# reset time; the connected OpenAI and Anthropic keys are never asked.
def test_a_plan_never_moves_a_turn_to_an_api_model_that_is_not_in_its_chain(
        tmp_path, config, monkeypatch):
    connected(monkeypatch, "chatgpt", "openai", "anthropic")
    reset = time.time() + 7200
    with pytest.raises(spec_mod.PlannerStop) as stop:
        _turn(tmp_path, config, [CHATGPT], {"chatgpt": _limit(reset=reset),
                                            "openai": _ask(), "anthropic": _ask()})
    view = stop.value.view
    assert view["stop"] == "plan_limit" and view["plan"] is True and view["reset_at"] == reset
    assert [(r["route"], r["outcome"]) for r in view["entries"]] == [("chatgpt", "failed")]


# A paid backup behind a plan takes the turn only with the person's Allow; with no Allow or an
# Allow of zero it is skipped, said, and the turn stops on the plan's limit offering the Allow.
def test_a_paid_backup_behind_a_plan_is_used_only_with_the_conversation_s_allowance(
        tmp_path, config, monkeypatch):
    connected(monkeypatch, "chatgpt", "openai")
    chain = [CHATGPT, OPENAI_API]
    done, asked, _ = _turn(tmp_path, config, chain, {
        "chatgpt": _limit(), "openai": _ask("On the API, within the allowance.")}, approved=0.5)
    assert [r for r, _ in asked] == ["chatgpt", "openai"]
    assert done.turns[-1].text == "On the API, within the allowance."
    # The person did not allow paid backups for this conversation (the
    # allowance it shows is not that), or allowed nothing: the paid entry is
    # ruled out, said, and the turn stops on the plan's limit instead of
    # spending, offering the Allow.
    for approved in (None, 0.0):
        with pytest.raises(spec_mod.PlannerStop) as stop:
            _turn(tmp_path / f"again-{approved}", config, chain,
                  {"chatgpt": _limit(), "openai": _ask()}, approved=approved)
        rows = {r["route"]: r for r in stop.value.view["entries"]}
        assert rows["chatgpt"]["outcome"] == "failed" and rows["openai"]["outcome"] == "skipped"
        assert "no api spending limit was set" in rows["openai"]["reason"].lower()
        assert stop.value.view["stop"] == "plan_limit"
        assert [r["route"] for r in stop.value.view["approval"]] == ["openai"]


# accounts.limit_state decides: a plan at a limit is skipped without a request whether its
# reset time is ahead or unknown, and a person's Try again makes it ready for one attempt.
def test_a_plan_at_a_limit_is_not_asked_with_or_without_a_reset_time_until_a_person_says_try_again(
        tmp_path, config, monkeypatch):
    ahead = time.time() + 3600
    rts = connected(monkeypatch, "chatgpt", "claude-code")
    at_limit = accounts.limit_state({"kind": "x", "at": time.time(), "reset_at": ahead})
    limited = {**rts, "chatgpt": tw.route("chatgpt", "limited", "The ChatGPT plan is at its usage limit.")}
    limited["chatgpt"] = accounts.Route(**{**vars(limited["chatgpt"]), "limit": at_limit})
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: limited)
    _, asked, events = _turn(tmp_path, config, [CHATGPT, CLAUDE_SUB],
                             {"chatgpt": _ask("unreachable"), "claude-code": _ask("Claude answered.")})
    assert [r for r, _ in asked] == ["claude-code"], "the plan with a reset ahead was not asked"
    [move] = [e for e in events if e.EVENT == "chain_transition"]
    assert (move.from_route, move.to_route, move.cause["class"]) == ("chatgpt", "claude-code", "limit")
    assert move.cause["reset_at"] == ahead, "the provider's own time, from the one rule"
    # No time was given: still not asked, and said as a limit with no time.
    unknown = accounts.limit_state({"kind": "x", "at": time.time(), "reset_at": None})
    limited["chatgpt"] = accounts.Route(**{**vars(limited["chatgpt"]), "limit": unknown})
    _, asked, events = _turn(tmp_path / "unknown", config, [CHATGPT, CLAUDE_SUB],
                             {"chatgpt": _ask("unreachable"), "claude-code": _ask("Claude answered.")})
    assert [r for r, _ in asked] == ["claude-code"], "a limit with no reset time is not asked either"
    [move] = [e for e in events if e.EVENT == "chain_transition"]
    assert move.cause["class"] == "limit" and move.cause.get("reset_at") is None
    # Try again: the connection reads ready for the one attempt, and is asked.
    allowed = accounts.limit_state({"kind": "x", "at": time.time() - 5, "reset_at": None,
                                    "retry_granted_at": time.time()})
    assert allowed["retry_granted"] and not allowed["limited"]
    limited["chatgpt"] = accounts.Route(**{**vars(rts["chatgpt"]), "limit": allowed})
    done, asked, _ = _turn(tmp_path / "again", config, [CHATGPT, CLAUDE_SUB],
                           {"chatgpt": _ask("The plan had reset."), "claude-code": _ask()})
    assert [r for r, _ in asked] == ["chatgpt"] and done.turns[-1].text == "The plan had reset."


# spec.limit_reset reads the reset times the supervisor passes in LIMITS_ENV, ignoring one
# already passed.
def test_the_supervisor_s_note_of_a_reset_reaches_a_turn_that_cannot_read_the_records(monkeypatch):
    soon = time.time() + 600
    monkeypatch.setenv(spec_mod.LIMITS_ENV, json.dumps({"claude-code": soon, "chatgpt": 1.0}))
    assert spec_mod.limit_reset("claude-code") == soon
    assert spec_mod.limit_reset("chatgpt") is None, "a time already passed is not a limit"
    assert spec_mod.limit_reset("glm-coding") is None


# leaves_model moves on for a plan's limit, outage or rate limit and for an expired sign-in or
# unsupported model, judged by the failure's class; a role failure, an interrupted connection
# or a refused request stays.
def test_leaves_model_reads_a_plan_s_classified_failure_not_its_words():
    for failure, leaves in (
            (classify.Failure(classify.EXHAUSTED, "x", 429, "usageLimitExceeded"), "limit"),
            (classify.Failure(classify.LIMITED, "x", 429, "rateLimitExceeded"), "limit"),
            (classify.Failure(classify.OUTAGE, "x", 503, ""), "limit"),
            (classify.Failure(classify.AUTH, "x", 401, "unauthorized"), "unavailable"),
            (classify.Failure(classify.UNSUPPORTED, "x", 404, ""), "unavailable")):
        got = spec_mod.leaves_model(plan_role.PlanPaused(failure, provider="openai", model="m",
                                                          role="spec")
                                    if failure.kind in classify.PAUSES else plan_role.PlanRefused(failure))
        assert got is not None and got["kind"] == leaves and got["plan"] is True, failure
    for failure in (classify.Failure(classify.ROLE, "x", None, "haskapRequestBound"),
                    classify.Failure(classify.AMBIGUOUS, "x", None, ""),
                    classify.Failure(classify.REFUSED, "x", 400, "")):
        err = (plan_role.PlanPaused(failure, provider="openai", model="m", role="spec")
               if failure.kind in classify.PAUSES else plan_role.PlanRefused(failure))
        assert spec_mod.leaves_model(err) is None, failure


# ------------------------------------------------------------------ what the page is told

# Returns: a PlannerStop view of the ChatGPT plan stopped as `stop`.
# Inputs: reset is the reset time (None when unknown); more holds further chain entries.
def _view(stop, **kw):
    return {"agent": "spec", "stop": stop, "plan": True, "reset_at": kw.get("reset"),
            "entries": [{"route": "chatgpt", "route_name": "ChatGPT plan",
                         "route_kind": "subscription", "model": "openai/gpt-5.6-terra",
                         "outcome": "failed", "kind": "limit",
                         "reason": "Plan usage limit reached", "reset_at": kw.get("reset")},
                        *kw.get("more", [])]}


# classify_turn_failure reads the PlannerStop marker on the turn's last output line into a
# failure the page can act on: plan limit with or without a reset, sign-in ended, interrupted,
# planner unavailable.
def test_a_plan_stop_is_a_failure_the_page_can_act_on_not_a_generic_error():
    from types import SimpleNamespace

    from harness.ui.server import classify_turn_failure

    session = SimpleNamespace(spec_model=None, mode="")
    marker = spec_mod.PlannerStop.MARKER

    # Returns: the failure classified from output ending in the stop view's marker line.
    def failure(view):
        return classify_turn_failure(4, "noise\n" + marker + json.dumps(view), session, 0.5)

    reset = time.time() + 5400
    f = failure(_view("plan_limit", reset=reset))
    assert f["failure"] == "plan_limit" and "ChatGPT plan has reached its usage limit" in f["error"]
    assert "Retry this saved message" in f["recovery"] and "Agents and workflows" in f["recovery"]
    assert f["stop"]["reset_at"] == reset and f["stop"]["route"] == "chatgpt"
    nodate = failure(_view("plan_limit"))
    assert "did not say when it resets" in nodate["recovery"]
    auth = failure(_view("plan_auth"))
    assert auth["failure"] == "plan_auth" and "signed in again" in auth["error"]
    assert "Reconnect ChatGPT plan in Model providers" in auth["recovery"]
    assert failure(_view("plan_interrupted"))["failure"] == "plan_interrupted"
    none = failure({"agent": "spec", "stop": "unavailable", "plan": True, "reset_at": None,
                    "entries": [{"route": "chatgpt", "route_name": "ChatGPT plan",
                                 "route_kind": "subscription", "model": "m",
                                 "outcome": "skipped", "kind": "unavailable",
                                 "reason": "Sign in with ChatGPT in Settings, Model providers."}]})
    assert none["failure"] == "planner_unavailable" and "ChatGPT plan: Sign in with ChatGPT" in none["error"]
    # Only the last line is the stop: what came after it is not read as one.
    later = classify_turn_failure(4, marker + json.dumps(_view("plan_limit")) + "\nanother line",
                                  session, 0.5)
    assert later["failure"] != "plan_limit"


# Ending a turn's operation with a stop keeps the stop's known fields (reset time, entries),
# drops unknown keys, and the conversation's view offers the stopped connection (ChatGPT) in
# its limit help; a later ending keeps no old stop.
def test_the_turn_records_what_stopped_it_and_the_view_offers_the_connection_to_renew(
        tmp_path, ui):
    s, tickets = _session(tmp_path, [CHATGPT])
    spec_session.begin_operation(s, op_id="turn-1", request_id="req-1", kind="first")
    stop = {"agent": "spec", "route": "chatgpt", "route_name": "ChatGPT plan", "reset_at": 123.0,
            "entries": [{"route": "chatgpt"}], "stray": "dropped"}
    spec_session.end_operation(s, "failed", error="e", recovery="r", failure="plan_limit",
                               provider="chatgpt", detail="d", stop=stop)
    op = s.operation
    assert op["failure"] == "plan_limit" and op["reset_at"] == 123.0 and "stray" not in op
    spec_session.save(s, tickets)
    view = ui["state"].session_view(spec_session.load(tickets, s.session_id))
    assert [h["route"] for h in view["limit_help"]] == ["chatgpt"], view.get("limit_help")
    spec_session.end_operation(s, "failed", error="e2", failure="failed", provider="", detail="d")
    assert "reset_at" not in s.operation and "entries" not in s.operation, "a later ending keeps no old stop"


# ================================================================== the real runtimes, the real server path
#
# The real UI server, the sandboxed `harness spec-turn` it starts, its
# supervisor's plan broker and the pinned runtime (Codex, Claude Code, the Kimi
# Code CLI) are the product. Only the providers are stand-ins (tests/support/planner_world.py),
# and no API key exists anywhere: a request that reached an API stand-in
# would be a defect.

CAN, WHY = sandbox.available()
LIVE = [pytest.mark.slow, pytest.mark.toolchain,
        pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
        pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
CONNECTIONS = [pytest.param("chatgpt", marks=needs_codex()),
               pytest.param("claude-code", marks=needs_claude_code()),
               "kimi-code"]


# Applies the LIVE marks (slow, toolchain, sandbox and Landlock skips) to a test.
# Returns: the marked test.
def live(test):
    for mark in LIVE:
        test = mark(test)
    return test


# Asserts no API key is exported, no API connection exists and the API stand-in saw nothing.
def _no_api_anywhere(ui) -> None:
    from harness.providers import accounts

    assert not [n for n in os.environ if n.endswith("_API_KEY")], "no key is exported"
    rts = accounts.routes()
    assert not any(rts[r].connected for r in ("anthropic", "openai", "kimi", "glm")), (
        "no API connection exists in this installation")
    assert ui["isolation"]["provider_standin"].seen == []


# ------------------------------------------------------------------ what the sandboxed turn is given

# Provides the `kimi` fixture's stand-in Kimi account with the Kimi Code CLI, parametrized over
# the stand-in CLI and the pinned CLI itself (marked toolchain). It does not sign in: a test
# calls `kimi_cli.sign_in()`.
@pytest.fixture(params=["standin", pytest.param("pinned", marks=[pytest.mark.toolchain,
                                                                 needs_real_cli()])])
def kimi_cli(request, kimi):
    if request.param == "pinned":
        kimi.real()
    return kimi


# The Kimi Code CLI runs Haskap signed in, with no Kimi key: Haskap's read-only
# tools are its only tools, the answer schema is in the message, and it is a plan call.
def test_kimi_code_runs_the_task_planner_through_its_cli_signed_in_not_with_a_key(
        kimi_cli, tmp_path, config, monkeypatch):
    from tests.support.planner_world import kimi_script

    seen: list[dict] = []
    kimi_cli.world.script = kimi_script(seen)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    kimi_cli.sign_in()
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    model = "kimi-code/kimi-for-coding"
    s, tickets = _session(tmp_path, [{"route": "kimi-code", "model": model}])

    # Advances the session one turn under the metered run.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=config, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    done = asyncio.run(spec_mod.metered_run(
        session=s, run_id="run-kimi-planner", config=config, config_path=CONFIG,
        tickets_root=tickets, drive=drive))
    assert done.status in ("awaiting_human", "ready")
    [req] = seen
    # Its own web search (on for every agent, with no search limit), then Haskap's tools.
    assert [t for t in req["tools"] if t != "mcp__haskap__read_document"] == [
        "WebSearch", "mcp__haskap__code_search", "mcp__haskap__delegate",
        "mcp__haskap__fetch_url", "mcp__haskap__file_editor",
        "mcp__haskap__git_history", "mcp__haskap__inspect_archive", "mcp__haskap__query_data"]
    assert "fix total" in req["transcript"]
    assert set(req["schema"]["properties"]) == set(schema.strict(SpecOut)["properties"])
    events = [json.loads(x) for x in (tmp_path / "runs/run-kimi-planner/audit.jsonl").read_text().splitlines()]
    [call] = [e for e in events if e["event"] == "plan_call"]
    assert (call["provider"], call["route"], call["agent_id"], call["outcome"]) == (
        "kimi-code-signin", "kimi-code", "spec", "ok")
    assert done.spend_usd == 0
