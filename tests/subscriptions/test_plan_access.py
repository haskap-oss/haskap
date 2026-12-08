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

from harness.providers import accounts, availability
from harness.runtime import agent_profiles as ap
from harness.subscription import (
    broker,
    classify,
    claude_runtime,
    kimi_server,
    kimi_signin,
)
from harness.subscription.codex_runtime import TurnResult
from tests.subscriptions.test_kimi_runtime import _turn
from tests.support.kimi_world import reply_text
from tests.support.limit_world import connect

HS = "kimi-code/kimi-for-coding-highspeed"
KFC = "kimi-code/kimi-for-coding"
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


# --------------------------------------------------------------- the documented tiers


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
