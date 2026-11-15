# tests/planning/test_task_planner_plans.py
# Purpose: Checks where a Task Planner turn on a subscription plan runs, how it moves along its
#   saved chain, and what a person is told when it cannot run.
# Used by: pytest (scripts/run_tests.py collects it); its fixtures and helpers are also imported
#   by tests/planning/test_planner_turn_collection.py, tests/providers/test_switch_race.py and
#   tests/providers/test_disconnect_planner.py, and tests/support/prelive.py names some of its tests by node id.
# The conversation's turn is a sandboxed child (`harness spec-turn`). These tests hold that:
# a plan entry in the chain is judged like any agent's (connected, signed in, at a limit now),
# a paid entry behind it needs the conversation's allowance, and no entry outside the chain is
# ever used; a plan's classified failure moves the turn along the chain only when the plan is
# unavailable or at a limit, never for the task's own failure; a chain that ran out says which
# connection stopped it, when its limit resets and what fixes it, and the page offers a retry
# that is not sent twice; the sandboxed turn is given its plan's broker and none of the
# credentials it does not use. The first half calls the chain logic with stand-in role calls;
# the second half runs the real UI server, sandboxed turn and pinned runtimes against
# provider stand-ins (the browser journey is in test_task_planner_plans_ui.py).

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
    ANSWER,
    OPENING,
    QUESTION,
    api,
    audit_of,
    connected,
    open_conversation,
    plan_ui_factory,
    retry,
    send,
    settle,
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
# saved as the Task Planner, and the saved chain judges it by the connection's own state (the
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


# A new conversation's planner record holds the saved chain and the paid backups that could
# bill per token.
def test_a_conversation_records_the_chain_it_opened_with_and_what_could_bill_per_token(
        monkeypatch, ui):
    tw.routes(monkeypatch, connected=("chatgpt", "openai"))
    ap.save("spec", CHATGPT, [OPENAI_API])
    chosen, why = ui["state"]._planner_for(None)
    assert why == "" and chosen["billing"] == "plan" and chosen["route"] == "chatgpt"
    assert chosen["chain"] == [{"route": "chatgpt", "model": "openai/gpt-5.6-terra"},
                               {"route": "openai", "model": "openai/gpt-5.6-terra"}]
    assert chosen["paid_backups"] == [{"route": "openai", "model": "openai/gpt-5.6-terra"}]


# With no usable Task Planner the options say why and no conversation opens: nothing saved
# names the connections that can run it, nothing connected says to connect one, and a saved
# plan at a limit gives that limit with its reset time.
def test_with_no_usable_task_planner_the_first_message_says_what_would_let_it_start(
        monkeypatch, ui):
    state = ui["state"]
    tw.routes(monkeypatch, connected=("chatgpt", "claude-code"))
    opts = state.planner_options()
    assert opts["configured"] is False and opts["selected"] is None
    assert "ChatGPT plan" in opts["why"] and "Claude subscription" in opts["why"]
    assert "can run it" in opts["why"] and opts["anchor"] == "#agent-profiles/spec"
    assert {c["route"] for c in opts["connections"] if c["available"]} == {"chatgpt", "claude-code"}
    chosen, why = state._planner_for(None)
    assert chosen is None and why == opts["why"]
    tw.routes(monkeypatch, connected=())
    bare = state.planner_options()
    assert not any(c["available"] for c in bare["connections"])
    # Still unconfigured and said why, naming no connection as able to run it (the
    # connected ones were named above).
    assert bare["selected"] is None and bare["chain"] == [] and bare["why"], bare
    assert not any(c["name"] in bare["why"] for c in bare["connections"]), bare["why"]
    tw.routes(monkeypatch, connected=("chatgpt",))
    ap.save("spec", CHATGPT, [])
    tw.routes(monkeypatch, connected=("chatgpt",),
              chatgpt=tw.route("chatgpt", "limited", "The ChatGPT plan is at a usage limit until 18:00."))
    limited = state.planner_options()
    assert limited["selected"] is None and "usage limit until 18:00" in limited["why"]
    assert state._planner_for(None)[0] is None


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
    assert "Retry this saved message" in f["recovery"] and "Agent profiles" in f["recovery"]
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


# The server judges a saved chain with a plan before spawning a turn (planner_blocker): a plan
# at a recorded limit stops with the provider's reset time, a signed-out one as plan_auth, and
# an API entry behind it waits for the Allow; an API-only chain, or one whose API entry behind
# the plan is allowed, is not blocked.
def test_a_conversation_whose_plan_cannot_run_is_not_started_and_names_the_reset(
        monkeypatch, ui, tmp_path):
    state = ui["state"]
    reset = time.time() + 5400
    limited = {"chatgpt": tw.route("chatgpt", "limited", "The ChatGPT plan is at a usage limit.")}
    tw.routes(monkeypatch, connected=("chatgpt", "openai"), **limited)
    monkeypatch.setattr(availability, "limit_reset", lambda route: reset if route == "chatgpt" else None)
    s, _ = _session(tmp_path, [CHATGPT])
    state_started = []
    monkeypatch.setattr(state, "run_spec_turn", lambda *a, **k: state_started.append(1) or (0, ""))
    blocked = state.planner_blocker(s)
    assert blocked["stop"] == "plan_limit" and blocked["reset_at"] == reset
    # The turn the page asks for ends at once as a plan_limit failure, and no turn child starts.
    state._take_turn(s.session_id)
    assert state_started == [], "a turn child was started"
    assert spec_session.load(tmp_path / "tickets", s.session_id).operation["failure"] == "plan_limit"
    api_only, _ = _session(tmp_path / "api", [OPENAI_API])
    assert state.planner_blocker(api_only) is None
    behind, _ = _session(tmp_path / "behind", [CHATGPT, OPENAI_API])
    pending = state.planner_blocker(behind)
    assert pending["stop"] == "plan_limit" and [r["route"] for r in pending["approval"]] == [
        "openai"], "the API entry behind it waits for the person's Allow"
    allowed, _ = _session(tmp_path / "allowed", [CHATGPT, OPENAI_API], approved=0.5)
    assert state.planner_blocker(allowed) is None, "allowed, the API entry behind it can take the turn"
    signed_out = {"chatgpt": tw.route("chatgpt", "expired", "The ChatGPT sign-in ended; sign in again.")}
    tw.routes(monkeypatch, connected=("chatgpt",), **signed_out)
    assert state.planner_blocker(s)["stop"] == "plan_auth"


# ================================================================== the real runtimes, the real server path
#
# The real UI server, the sandboxed `harness spec-turn` it starts, its
# supervisor's plan broker and the pinned runtime (Codex, Claude Code, the Kimi
# Code CLI) are the product. Only the providers are stand-ins (tests/support/planner_world.py),
# and no API key exists anywhere: a request that reached an API stand-in
# would be a defect.

# Provides `plan_ui_for(route, ...)`: the real UI on that plan's stand-ins
# (planner_world.plan_ui_factory), stopped after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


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


# A subscription-only installation runs the whole conversation on its plan's real runtime:
# the question, then the task and setup. Each turn is sent the conversation so far, the Task
# Planner's answer schema and only the read-only repository and attachment tools; it costs plan
# usage, never dollars.
@live
@pytest.mark.parametrize("route", CONNECTIONS)
def test_a_subscription_only_installation_has_its_whole_conversation_on_its_plan(plan_ui_for, route):
    ui, plan = plan_ui_for(route)
    _no_api_anywhere(ui)
    _, opts = api(ui, "GET", "/api/planner")
    assert opts["configured"] and opts["selected"]["route"] == route
    assert opts["selected"]["billing"] == "plan" and opts["paid_backups"] == []
    sid = open_conversation(ui)
    asked = settle(ui, sid)
    assert asked["status"] == "awaiting_human" and asked["turn"]["state"] == "completed"
    assert asked["turns"][-1]["who"] == "spec" and QUESTION[:30] in asked["turns"][-1]["text"]
    # A plan answers the turn whole: the stream says it does not stream (the
    # page shows "working" and no draft), and ends as answered.
    _, stream = api(ui, "GET", f"/api/session/{sid}/stream?turn={asked['turn']['id']}")
    assert stream["streamed"] is False and stream["text"] == "" and stream["done"] is True
    assert stream["outcome"] == "answered"
    done = send(ui, sid, ANSWER)
    assert done["status"] == "ready" and done["ticket_path"]
    # The planner's answer, read as the stack of workflows that runs it.
    assert "template" not in done["recommendation"]
    assert done["recommendation"]["stack"] == ["prepare", "implement", "independent-review"]
    assert done["recommendation"]["builders"] == 1 and done["recommendation"]["verification"]

    first, second = plan.requests()
    props = set(schema.strict(SpecOut)["properties"])
    for r in (first, second):
        assert set(r["schema"]["properties"]) == props, "the Task Planner's own answer schema"
        assert r["images"] == 0
        names = {n.rsplit("__", 1)[-1] for n in r["tools"]}
        assert "file_editor" in names and names <= {"file_editor", "inspect_archive",
                                                     "code_search", "git_history", "delegate",
                                                     "read_document", "query_data",
                                                     "StructuredOutput"}, (
            "the repository is read through the read-only viewer, archive reader, code search "
            "and git history (and a repository reader it may send), attached files through the "
            "document and data readers, and nothing else is offered")
    assert OPENING in first["transcript"] and ANSWER not in first["transcript"]
    assert all(x in second["transcript"] for x in (OPENING, ANSWER, "Two cases it leaves open")), (
        "each turn is the whole conversation so far, replayed")
    # Plan usage, not dollars.
    assert done["spend_usd"] == 0
    assert len(done["run_ids"]) == 2
    for run_id in done["run_ids"]:
        events = audit_of(ui, run_id)
        [call] = [e for e in events if e["event"] == "plan_call"]
        assert (call["role"], call["route"], call["agent_id"], call["outcome"]) == (
            "spec", route, "spec", "ok") and call["requests"] >= 1
        assert not [e for e in events if e["event"] in ("call_dispatched", "call_charged")]
    _no_api_anywhere(ui)


# A plan limit during a turn gives a failure the page can act on (which plan, when it resets,
# retry the saved message) and keeps the message; a retry before the reset sends nothing, and
# after it (for Kimi Code, which names no reset time, after Try again) the message is answered.
@live
@pytest.mark.parametrize("route", CONNECTIONS)
def test_a_limit_during_a_turn_is_said_plainly_and_a_retry_after_the_reset_answers(plan_ui_for, route):
    ui, plan = plan_ui_for(route)
    known = route != "kimi-code"
    reset = time.time() + 7200
    plan.limit(reset if known else None)
    sid = open_conversation(ui)
    stopped = settle(ui, sid)
    t = stopped["turn"]
    assert t["state"] == "failed" and t["failure"] == "plan_limit"
    assert plan.name in t["error"] and "usage limit" in t["error"] and t["route"] == route
    assert "Retry this saved message" in t["recovery"] or "retries this saved message" in t["recovery"]
    assert stopped["status"] == "awaiting_human" and stopped["turns"] == [
        {**stopped["turns"][0], "who": "human", "text": OPENING}], "the message is kept"
    assert stopped["spend_usd"] == 0
    if known:
        assert abs(t["reset_at"] - reset) < 120, "the provider's own reset time"
    else:
        assert t["reset_at"] is None and "did not say when" in t["recovery"]
        [help_] = stopped["limit_help"]
        assert help_["route"] == route and help_["limit"]["unknown_reset"] is True
        assert help_["limit"]["can_retry"] is True and help_["limit"]["attempts"] == 1
    seen = len(plan.requests())
    again = retry(ui, sid, "req-before")
    assert again["turn"]["failure"] == "plan_limit"
    assert len(plan.requests()) == seen, "a plan at a limit is not asked, with a reset time or without"
    assert len(again["run_ids"]) == len(stopped["run_ids"]), "no turn was started for it"
    # The reset passes (or, with none given, the person says Try again) and the provider answers again.
    plan.clear()
    if known:
        plan.expire_limit()
    else:
        status, got = api(ui, "POST", f"/api/providers/{route}/try-again", {"session": sid})
        assert status == 200 and got["ok"] and got["granted"], got
        assert len(plan.requests()) == seen, "Try again sends nothing"
    answered = retry(ui, sid, "req-after")
    assert answered["turn"]["state"] == "completed" and answered["turns"][-1]["who"] == "spec"
    assert QUESTION[:30] in answered["turns"][-1]["text"]
    assert plan.recorded_limit() in (None, {}), "a completed turn ends the recorded limit"
    _no_api_anywhere(ui)


# With OpenAI and Anthropic keys connected but a chain of the ChatGPT plan alone, the turn at
# the plan's limit stops and neither API is asked or proxied.
@live
def test_a_plan_at_its_limit_never_moves_a_conversation_to_an_api_model_that_is_connected(plan_ui_for):
    ui, plan = plan_ui_for("chatgpt", keys=True)
    plan.limit(time.time() + 7200)
    sid = open_conversation(ui)
    stopped = settle(ui, sid)
    assert stopped["turn"]["failure"] == "plan_limit"
    assert ui["isolation"]["provider_standin"].seen == []
    assert stopped["spend_usd"] == 0
    for run_id in stopped["run_ids"]:
        events = audit_of(ui, run_id)
        assert not [e for e in events if e["event"] in ("call_dispatched", "call_charged",
                                                        "chain_transition")]
        assert not (ui["state"].runs_root / run_id / "proxy.jsonl").exists() or not (
            ui["state"].runs_root / run_id / "proxy.jsonl").read_text().strip()


# The saved Anthropic backup takes a limited ChatGPT plan's turn only after the person's Allow,
# through the egress proxy and within the allowance; a new conversation without an Allow stops
# on the plan's limit and spends nothing.
@live
def test_a_paid_backup_takes_a_limited_plan_over_only_inside_the_conversation_s_allowance(plan_ui_for):
    from harness.runtime import agent_profiles as ap

    ui, plan = plan_ui_for("chatgpt", keys=True)
    ap.save("spec", {"route": "chatgpt", "model": "openai/gpt-5.6-terra"},
            [{"route": "anthropic", "model": "anthropic/claude-opus-5"}])
    opts = api(ui, "GET", "/api/planner")[1]
    assert [p["route"] for p in opts["paid_backups"]] == ["anthropic"]
    plan.limit(time.time() + 7200)
    sid = open_conversation(ui)
    # The allowance the conversation shows is not the person's Allow: the turn
    # stops on the plan's limit, sends nothing, and offers the paid backup.
    waiting = settle(ui, sid)
    assert waiting["turn"]["failure"] == "plan_limit", waiting["turn"]
    assert [r["route"] for r in waiting["turn"]["approval"]] == ["anthropic"]
    assert ui["isolation"]["provider_standin"].seen == [] and waiting["spend_usd"] == 0
    status, _ = api(ui, "POST", f"/api/session/{sid}/paid-backups",
                    {"approve": True, "request_id": "allow-1"})
    assert status == 202, status
    done = settle(ui, sid)
    assert done["turn"]["state"] == "completed", done["turn"]
    assert done["turns"][-1]["who"] == "spec"
    run_id = done["run_ids"][-1]
    events = audit_of(ui, run_id)
    [move] = [e for e in events if e["event"] == "chain_transition"]
    assert (move["from_route"], move["to_route"], move["outcome"]) == ("chatgpt", "anthropic", "switched")
    assert move["cause"]["class"] == "limit"
    rows = [json.loads(x) for x in (ui["state"].runs_root / run_id / "proxy.jsonl").read_text().splitlines()]
    assert rows and {r["billing"] for r in rows} == {"api"} and {r["provider"] for r in rows} == {"anthropic"}, (
        "the paid call is the saved backup's, through the egress proxy")
    assert 0 < done["spend_usd"] <= 2.0, "and it is counted against the conversation's allowance"
    # The plan is back (its recorded limit has passed), a new conversation is
    # not allowed paid backups (the Allow is per conversation), and the plan
    # hits its limit again: the paid backup is ruled out and said, and the turn
    # stops on the plan's limit instead of spending.
    plan.expire_limit()
    second = open_conversation(ui, "Another task: pagination drops a page.")
    stopped = settle(ui, second)
    assert stopped["planner"]["route"] == "chatgpt" and stopped["turn"]["failure"] == "plan_limit"
    assert "no api spending limit was set" in stopped["turn"]["error"].lower()
    for rid in stopped["run_ids"]:
        assert not [e for e in audit_of(ui, rid) if e["event"] == "call_dispatched"]


# ------------------------------------------------------------------ what the sandboxed turn is given

# Runs `cli._enter_sandbox` for a conversation's turn on `chain` with the sandbox and the plan
# broker stubbed out, `secrets` added to the credential store.
# Returns: (exit code, the environment the sandboxed process would get, the brokers started
#   as {allowed, roots}).
# Side effects: monkeypatches credentials._SECRETS, plan_broker.Broker and sandbox functions.
def _supervised(monkeypatch, tmp_path, chain, *, secrets: dict):
    from harness import cli
    from harness.runtime import credentials
    from harness.subscription import broker as plan_broker

    s, tickets = _session(tmp_path, chain)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    monkeypatch.setattr(credentials, "_SECRETS", {**credentials._SECRETS, **secrets})
    got: dict = {"brokers": []}

    # Stand-in plan broker: records the (route, model) pairs it would serve and its roots.
    class Broker:
        # Records the broker's allowed pairs and roots in `got`.
        def __init__(self, path, private_tmp, roots, **kw):
            got["brokers"].append({"allowed": set(kw["allowed"]), "roots": list(roots)})

        # Nothing to stop.
        def stop(self):
            pass

    monkeypatch.setattr(plan_broker, "Broker", Broker)
    monkeypatch.setattr(sandbox, "verify", lambda: ["not contained"])
    monkeypatch.setattr(sandbox, "available", lambda: (True, ""))

    # Stand-in sandbox.run_supervised: keeps the extra environment and runs the services hook in
    # a short private directory to collect what it adds.
    def run_supervised(argv, binds, *, env_extra=None, services=None, **kw):
        import shutil
        import tempfile

        got["env"] = dict(env_extra or {})
        if services is not None:
            # A short private /tmp, as the real supervisor makes (a Unix
            # socket's path is limited to about 100 bytes).
            private = Path(tempfile.mkdtemp(prefix="pv-"))
            try:
                extra, stop = services(private)
                got["env"].update(extra)
                stop()
            finally:
                shutil.rmtree(private, ignore_errors=True)
        return 0

    monkeypatch.setattr(sandbox, "run_supervised", run_supervised)
    args = cli.build_parser().parse_args([
        "--config", str(CONFIG), "--tickets-root", str(tickets), "--repo", str(repo),
        "spec-turn", "--session-id", s.session_id, "--max-turns", "1"])
    code = cli._enter_sandbox(args, ["spec-turn"])
    return code, got.get("env", {}), got["brokers"]


KEYS = {"OPENAI_API_KEY": "sk-openai-never-for-a-plan", "ANTHROPIC_API_KEY": "sk-ant-never-for-a-plan"}


# A chain of the ChatGPT plan and one paid OpenAI model gives the turn that model's key only,
# plus a broker for the plan; an API-only chain gets its key and no broker.
@pytest.mark.toolchain
@needs_codex()
def test_a_chain_with_a_plan_and_one_paid_model_is_given_that_model_s_key_only(
        monkeypatch, tmp_path):
    from tests.support.planner_world import ChatGPT

    plan = ChatGPT(tmp_path / "switches")
    for k, v in plan.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    try:
        plan.connect()
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        tw.routes(monkeypatch, connected=("chatgpt", "openai", "anthropic"))
        code, env, brokers = _supervised(monkeypatch, tmp_path, [CHATGPT, OPENAI_API], secrets=KEYS)
    finally:
        plan.close()
    assert code == 0 and env["HASKAP_PLAN_SOCKET"]
    assert env.get("OPENAI_API_KEY") == KEYS["OPENAI_API_KEY"], "the paid backup's own key"
    assert "ANTHROPIC_API_KEY" not in env, "a key the chain does not use is not given"
    assert brokers[0]["allowed"] == {("openai", "gpt-5.6-terra")}
    # A chain on an API connection alone gets its key and no broker.
    code, env, brokers = _supervised(monkeypatch, tmp_path / "api", [OPENAI_API], secrets=KEYS)
    assert code == 0 and env.get("OPENAI_API_KEY") and "HASKAP_PLAN_SOCKET" not in env and brokers == []


# Provides the `kimi` fixture's stand-in Kimi account with the Kimi Code CLI, parametrized over
# the stand-in CLI and the pinned CLI itself (marked toolchain). It does not sign in: a test
# calls `kimi_cli.sign_in()`.
@pytest.fixture(params=["standin", pytest.param("pinned", marks=[pytest.mark.toolchain,
                                                                 needs_real_cli()])])
def kimi_cli(request, kimi):
    if request.param == "pinned":
        kimi.real()
    return kimi


# The Kimi Code CLI runs the Task Planner signed in, with no Kimi key: Haskap's read-only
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
    assert [t for t in req["tools"] if t != "mcp__haskap__read_document"] == [
        "mcp__haskap__code_search", "mcp__haskap__delegate", "mcp__haskap__file_editor",
        "mcp__haskap__git_history", "mcp__haskap__inspect_archive", "mcp__haskap__query_data"]
    assert "fix total" in req["transcript"]
    assert set(req["schema"]["properties"]) == set(schema.strict(SpecOut)["properties"])
    events = [json.loads(x) for x in (tmp_path / "runs/run-kimi-planner/audit.jsonl").read_text().splitlines()]
    [call] = [e for e in events if e["event"] == "plan_call"]
    assert (call["provider"], call["route"], call["agent_id"], call["outcome"]) == (
        "kimi-code-signin", "kimi-code", "spec", "ok")
    assert done.spend_usd == 0
