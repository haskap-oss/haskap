# tests/subscriptions/test_plan_access.py
# Purpose: Checks what a subscription account's plan includes, model by model:
#   documented tiers and a provider's refusal of one model for the account's plan,
#   judged the same in every place that judges a choice.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_quota_cards_ui.py
#   and tests/providers/test_quota.py import _signed_in.
# The tier Kimi documents for each Kimi Code model (models.yaml plan_min) is compared
# with the account's recorded tier (userLevelName): a model above it is Unavailable on
# the card, in the pickers, in run setup and in a run's own checks (and its supervisor's
# snapshot); with no tier reported, a model documented for some tiers only is left
# unconfirmed (tier_unknown); a tier name the catalogue does not know is the plan as Kimi
# names it, and includes what the account lists. A provider's refusal of one model for the
# account's plan (Kimi Code's kimi_plan_access, Z.ai's 1311, Claude Code's
# model_not_found) is kept for that model and account until the plan as recorded
# changes, the account signs in again, or a person's Try again lets one real call find
# out; nothing else about the connection changes. Against the stand-in Kimi account and
# CLI (tests/support/kimi_world.py, kimi_cli_standin.py) and the records the broker
# writes; nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import time

import pytest

from harness.agents import chain as chain_mod
from harness.providers import accounts, availability, connections
from harness.runtime import agent_profiles as ap
from harness.subscription import (
    broker,
    classify,
    claude_runtime,
    kimi_server,
    kimi_signin,
)
from harness.subscription.codex_runtime import TurnResult
from harness.subscription.policy import RunBilling
from harness.workflow import agents as wa
from tests.subscriptions.test_kimi_runtime import _turn
from tests.support.kimi_world import reply_text
from tests.support.limit_world import connect

HS = "kimi-code/kimi-for-coding-highspeed"
KFC = "kimi-code/kimi-for-coding"
K3 = "kimi-code/k3"
ALL = ("k3", "k3-256k", "kimi-for-coding", "kimi-for-coding-highspeed")
# Kimi's answer in the live run, with the trailer its text carried there.
REFUSED = ("Your current subscription does not have access to kimi-for-coding-highspeed. "
           "Upgrade to higher-tier Kimi Code plans. Upgrade: Upgrade: https://www.kimi.com/code")


# Records a Kimi account at level as Continue with Kimi saves it, with the CLI reported
# as installed.
# Side effects: Writes the Kimi sign-in account record; patches kimi_server.installed.
def _signed_in(monkeypatch, level: str, models=ALL) -> None:
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "t", "standin": True})
    kimi_signin._save_account({"version": 1, "state": "connected", "nickname": "Owner",
                               "level": level, "region": "global", "account": "0123abcd",
                               "connected_at": time.time() - 60, "models": list(models)})


# Returns, for one route and model choice, whether each place finds it usable from the
# same records: the card, the picker, run setup, a run's own checks and a sandboxed
# run's checks from its supervisor's snapshot.
def _everywhere(sel: dict, profile: str = "test-engineer") -> dict:
    rts = accounts.routes()
    card = connections.route_entry(rts[sel["route"]], rts)
    [m] = [x for x in card["models"] if x["ref"] == sel["model"]]
    [o] = [x for x in availability.options(profile)
           if (x["route"], x["model"]) == (sel["route"], sel["model"])]
    problems = wa.availability({"agents": {"t": {"profile": profile, "chain": [sel]}}},
                               rts)["problems"]
    c = chain_mod.AgentChain("t", profile, profile, (chain_mod.Entry(sel["route"], sel["model"]),))
    out = {"card": m["available"], "picker": o["available"] and not o["incompatible"],
           "setup": not problems}
    snap = chain_mod._from_snapshot(json.loads(json.dumps(chain_mod.snapshot())))
    for name, table in (("run", rts), ("sandboxed run", snap)):
        checks = chain_mod.evaluate(c, 0, billing=RunBilling(allowance_usd=0.0), routes=table,
                                    role=profile)
        out[name] = not chain_mod.failed(checks)
    return out


# --------------------------------------------------------------- the documented tiers

# Checks per tier and model that every place agrees on available, not_in_plan or
# tier_unknown, that the reason names the tier, and that the connection stays ready.
@pytest.mark.parametrize("level,model,included", [
    ("Andante", HS, False), ("Allegretto", HS, True), ("Vivace", HS, True),
    ("Plus", HS, False), ("Pro", HS, True),
    ("Andante", KFC, True), ("Go", KFC, False), ("Plus", KFC, True),
    ("Andante", K3, False), ("Moderato", K3, True),
    # No tier reported: the tier is unknown, and a model documented for some
    # tiers only is never assumed entitled (tier_unknown); one documented for
    # every tier stays available.
    ("", HS, None), ("", KFC, True),
    # A name the catalogue's ladders do not know is still the plan, exactly as
    # Kimi names it (quota.tier): what it includes is what the account lists
    # (here every model, HighSpeed too). One the account does not list is
    # checked below.
    ("Adagio", HS, True), ("中板", HS, True), ("Plus Pro", HS, True), ("Adagio", KFC, True),
])
def test_a_model_above_the_accounts_documented_tier_is_unavailable_everywhere(
        monkeypatch, level, model, included):
    _signed_in(monkeypatch, level)
    sel = {"route": "kimi-code", "model": model}
    seen = _everywhere(sel)
    assert seen == dict.fromkeys(seen, bool(included)), seen
    a = availability.of(sel, ())
    assert a["kind"] == ("available" if included else
                         "tier_unknown" if included is None else "not_in_plan")
    if included is None:
        assert "Choose it on the connection's card" in a["reason"]
        assert accounts.routes()["kimi-code"].state == "ready"
    elif not included:
        assert f"({level})" in a["reason"], "the reason names the account's tier"
        # Only that model: the connection is ready, and so is a model the tier includes.
        assert accounts.routes()["kimi-code"].state == "ready"


# A tier name the ladders do not know never makes a model available that the account does
# not list: HighSpeed, not in the account's list, is Unavailable in every place alike, and
# the connection stays ready.
@pytest.mark.parametrize("level", ["Adagio", "中板", "Plus Pro"])
def test_an_unknown_tier_name_includes_only_what_the_account_lists(monkeypatch, level):
    _signed_in(monkeypatch, level, models=[m for m in ALL if m != "kimi-for-coding-highspeed"])
    seen = _everywhere({"route": "kimi-code", "model": HS})
    assert seen == dict.fromkeys(seen, False), seen
    assert not availability.of({"route": "kimi-code", "model": HS}, ())["available"]
    assert accounts.plan_tier("kimi-code")["name"] == level
    assert accounts.routes()["kimi-code"].state == "ready"
    assert all(_everywhere({"route": "kimi-code", "model": KFC}).values())


# Checks that a saved choice above a lowered tier stays saved but the backup is used,
# and that choosing it anew is refused.
def test_a_saved_choice_above_the_tier_stays_saved_and_unused_and_a_new_one_is_refused(
        monkeypatch):
    _signed_in(monkeypatch, "Allegretto")
    ap.save("test-engineer", {"route": "kimi-code", "model": HS},
            [{"route": "kimi-code", "model": KFC}])
    kimi_signin.update_account(level="Andante")      # the account as a later sign-in reads it
    saved = ap.get("test-engineer").chain()
    assert [c["model"] for c in saved] == [HS, KFC], "the saved choice stays as saved"
    st = availability.agent_status("test-engineer", saved)
    assert (st["index"], st["model"]) == (1, KFC), "the backup is used"
    assert (st["entries"][0]["available"], st["entries"][0]["kind"]) == (False, "not_in_plan")
    # Saving the same chain again keeps it; choosing it anew is refused.
    ap.save("test-engineer", {"route": "kimi-code", "model": HS},
            [{"route": "kimi-code", "model": KFC}])
    with pytest.raises(ap.SelectionRefused):
        ap.save("builder", {"route": "kimi-code", "model": HS})
    assert ap.get("builder") is None


# --------------------------------------------------------------- a plan's refusal, kept

# Sets the stand-in account at level with all four aliases and makes it refuse
# kimi-for-coding-highspeed with Kimi's plan-access message.
# Returns: A state dict whose "refuse" switch turns the refusal off.
def _refusing_world(kimi, level: str):
    kimi.world.models.append({"id": "kimi-for-coding-highspeed", "context_length": 262144,
                              "display_name": "Kimi for Coding HighSpeed",
                              "supports_reasoning": True, "supports_image_in": True,
                              "supports_tool_use": True})
    kimi.world.level = level
    state = {"refuse": True}

    # Stand-in Kimi reply: the refusal for HighSpeed while switched on, otherwise an
    # answer.
    def script(body, n):
        if state["refuse"] and body.get("model") == "kimi-for-coding-highspeed":
            return {"status": 401, "error": {"error": {"message": REFUSED,
                                                       "type": "invalid_request_error"}}}
        return reply_text(json.dumps({"answer": "ok"}))

    kimi.world.script = script
    return state


# Runs one turn on a new Kimi Code broker session for model and closes it.
# Returns: The turn result dict.
def _call(model: str) -> dict:
    s = broker.Session(provider=broker.KIMI, model=model, instructions="Answer.",
                       tools_socket=None)
    try:
        s.open()
        return _turn(s)
    finally:
        s.close()


# Checks that a refused model becomes not_in_plan everywhere with Kimi's first sentence
# as the reason, the connection and other models stay usable, Try again lets one call
# through without sending anything itself, and a completed call ends the record.
def test_kimis_refusal_of_a_model_is_kept_for_that_model_until_try_again_lets_one_call_through(kimi):
    state = _refusing_world(kimi, "Pro")     # Kimi documents HighSpeed for Pro: refused anyway
    kimi.sign_in()
    sel = {"route": "kimi-code", "model": HS}
    assert all(_everywhere(sel).values()), "Available before Kimi said otherwise"
    out = _call(HS)
    assert (out["failure"]["kind"], out["failure"]["code"]) == (classify.UNSUPPORTED,
                                                                "kimi_plan_access")
    sent = len(kimi.world.chat_requests())
    seen = _everywhere(sel)
    assert seen == dict.fromkeys(seen, False), seen
    a = availability.of(sel, ())
    assert a["kind"] == "not_in_plan" and "(Pro)" in a["reason"]
    assert "does not have access to kimi-for-coding-highspeed" in a["reason"]
    assert "Upgrade:" not in a["reason"], "Kimi's first sentence, not its repeated trailer"
    # Nothing else about the connection: it is ready, its other models usable,
    # and its card offers Try again for the refused model.
    rts = accounts.routes()
    assert rts["kimi-code"].state == "ready" and rts["kimi-code"].limit is None
    assert availability.of({"route": "kimi-code", "model": KFC}, ())["available"]
    card = connections.route_entry(rts["kimi-code"], rts)
    assert card["limit"]["can_retry"] and card["limit"]["persistent"]
    # A run's chain passes over it before sending anything.
    st = availability.agent_status("test-engineer", [sel, {"route": "kimi-code", "model": KFC}])
    assert st["index"] == 1
    assert len(kimi.world.chat_requests()) == sent

    # Try again: one attempt, nothing sent; the model is usable for it.
    got = accounts.grant_retry("kimi-code")
    assert got["granted"] and len(kimi.world.chat_requests()) == sent
    assert availability.of(sel, ())["available"]
    # Refused again: kept again, and Try again is offered again (no pause: the
    # plan, not a rate, is what changes it).
    _call(HS)
    assert availability.of(sel, ())["kind"] == "not_in_plan"
    assert accounts.grant_retry("kimi-code", model=HS)["granted"]
    # The plan now includes it: the call completes and the record is over.
    state["refuse"] = False
    assert _call(HS)["status"] == "completed"
    assert accounts.limit_record("kimi-code", model="kimi-for-coding-highspeed") is None
    assert all(_everywhere(sel).values())


# Checks that a kept refusal ends when a model refresh reads a new tier and when the
# account signs in again.
def test_a_kept_refusal_ends_with_a_new_plan_or_a_new_sign_in(kimi):
    _refusing_world(kimi, "Pro")
    kimi.sign_in()
    sel = {"route": "kimi-code", "model": HS}
    _call(HS)
    assert availability.of(sel, ())["kind"] == "not_in_plan"
    # Refresh model list reads the tier again: a refusal made under another plan
    # is not this plan's answer (Vivace includes HighSpeed by Kimi's documents).
    kimi.world.level = "Vivace"
    accounts.refresh_models("kimi-code")
    assert kimi_signin.account()["level"] == "Vivace"
    assert availability.of(sel, ())["available"]
    _call(HS)
    assert availability.of(sel, ())["kind"] == "not_in_plan"
    # Continue with Kimi again (the CLI still holds the sign-in: no page to approve).
    assert kimi_signin.start("global")["status"] == "authenticated"
    assert availability.of(sel, ())["available"], "signing in again starts afresh"


# Checks that other unsupported-model refusals are not kept as plan refusals.
@pytest.mark.parametrize("code", ["kimi_model_id", "kimi_code_model", "kimi_plan_context"])
def test_only_a_refusal_of_the_model_for_the_plan_is_kept(monkeypatch, code):
    _signed_in(monkeypatch, "Pro")
    f = classify.Failure(classify.UNSUPPORTED, "not this one", 401, code)
    broker.remember_refusal("kimi-code", f, HS)
    assert accounts.limit_record("kimi-code", model="kimi-for-coding-highspeed") is None
    assert availability.of({"route": "kimi-code", "model": HS}, ())["available"]


# --------------------------------------------------------------- other subscriptions

# Returns the failure Haskap derives from Z.ai's error 1311 (plan does not include the
# model).
def _glm_1311() -> classify.Failure:
    body = ('API Error: 400 {"error":{"code":"1311","message":"Your current plan does not '
            'include glm-5.3"}}')
    return claude_runtime.glm_failure(TurnResult(status="failed", error={"message": body}))


# Returns the failure Haskap derives from Claude Code's model_not_found error.
def _claude_not_found() -> classify.Failure:
    return claude_runtime.failure_of(TurnResult(status="failed", error={
        "message": "model not found", "category": "model_not_found", "http_status": 404}))


# Checks on the GLM Coding Plan and Claude Code that a plan refusal is kept for that
# model only, and that a completed call after Try again ends the record.
@pytest.mark.parametrize("route,provider,model,other,failure", [
    ("glm-coding", broker.GLM, "glm-coding/glm-5.3", "glm-coding/glm-5.3-flash", _glm_1311),
    ("claude-code", broker.CLAUDE, "anthropic/claude-sonnet-5", "anthropic/claude-sonnet-5-5",
     _claude_not_found),
])
def test_a_plans_refusal_on_another_subscription_is_kept_for_that_model(
        monkeypatch, route, provider, model, other, failure):
    connect(monkeypatch, route)
    f = failure()
    assert f.kind == classify.UNSUPPORTED and f.code in accounts.PLAN_REFUSALS[route]
    s = broker.Session(provider=provider, model=model, instructions="", tools_socket=None)
    remember = s._remember_glm if route == "glm-coding" else s._remember_claude
    remember(TurnResult(status="failed"), f)
    sel = {"route": route, "model": model}
    assert availability.of(sel, ())["kind"] == "not_in_plan"
    assert availability.of({"route": route, "model": other}, ())["available"]
    assert accounts.routes()[route].state == "ready"
    # A completed call on it (after Try again) ends the record.
    assert accounts.grant_retry(route)["granted"]
    remember(TurnResult(status="completed"), None)
    assert accounts.limit_record(route, model=model.split("/", 1)[1]) is None
    assert availability.of(sel, ())["available"]
