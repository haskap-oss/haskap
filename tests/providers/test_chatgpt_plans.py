# tests/providers/test_chatgpt_plans.py
# Purpose: Checks each ChatGPT plan's models and windows: which models a plan has comes from
#   the pinned Codex's own catalogue (codex_runtime.plan_lists, availability.codex_plan_refusal),
#   a plan-gated model's reason names the plan, and the windows shown are the ones Codex
#   reports (no 5-hour window for Pro, which has weekly limits only).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.providers import availability, usage_windows
from tests.support.plan_standin import needs_codex

# A stand-in for Codex's catalogue's plan lists (the shape plan_lists gives).
PLANS = {
    "gpt-6.2-sol": ["go", "plus", "prolite", "pro", "promax", "team", "enterprise", "hc", "edu"],
    "gpt-6-sol": ["free", "go", "plus", "prolite", "pro", "team", "enterprise"],
    "gpt-5.6-sol": ["free", "go", "plus", "prolite", "pro", "promax", "team", "enterprise"],
}


# Checks that a plan Codex lists a model for has it, and one it does not refuses it with the
# plan's name in the reason.
@pytest.mark.parametrize("model,level,refused,plan", [
    ("openai/gpt-6.2-sol", "free", True, "ChatGPT Free"),
    ("openai/gpt-6.2-sol", "go", False, ""),
    ("openai/gpt-6.2-sol", "prolite", False, ""),
    ("openai/gpt-6-sol", "promax", True, "ChatGPT Pro (500)"),
    ("openai/gpt-6-sol", "pro", False, ""),
    ("openai/gpt-5.6-sol", "promax", False, ""),
    # Codex reads "hc" as Enterprise and "education" as Edu.
    ("openai/gpt-6.2-sol", "education", False, ""),
    ("openai/gpt-6-sol", "hc", False, ""),
    # A plan Codex names for other models but not this one is refused, said by its name.
    ("openai/gpt-6-sol", "edu", True, "ChatGPT Edu"),
    # A plan word Codex's catalogue names for no model is never taken as one without it.
    ("openai/gpt-6-sol", "enterprise_galaxy", False, ""),
])
def test_a_model_is_on_the_plans_codex_lists_it_for(model, level, refused, plan):
    why = availability.codex_plan_refusal(model, level, PLANS)
    assert bool(why) is refused, why
    if refused:
        assert why.startswith(f"Not included in your {plan} plan")
        assert "Codex lists" in why


# Checks that with the plan not known, a model some personal plan lacks is not counted on,
# saying which plans lack it, and one every personal plan has is; a model Codex lists no plans
# for says nothing.
def test_with_the_plan_unknown_only_a_model_on_every_personal_plan_is_counted_on():
    why = availability.codex_plan_refusal("openai/gpt-6.2-sol", "", PLANS)
    assert "ChatGPT Free" in why and "not known" in why
    assert "ChatGPT Pro (500)" in availability.codex_plan_refusal("openai/gpt-6-sol", "", PLANS)
    assert availability.codex_plan_refusal("openai/gpt-5.6-sol", "", PLANS) == ""
    assert availability.codex_plan_refusal("openai/gpt-9", "free", PLANS) == ""
    assert availability.codex_plan_refusal("openai/gpt-6.2-sol", "free", {}) == ""


# Checks that the card's limits refuse a plan-gated model with the plan's reason, and that a
# model the plan has is not limited.
def test_plan_limits_name_the_plan(monkeypatch):
    from harness.providers import accounts

    monkeypatch.setattr(availability, "codex_plans", lambda: PLANS)
    monkeypatch.setattr(availability, "route_models",
                        lambda rid: ["openai/gpt-6.2-sol", "openai/gpt-5.6-sol"])
    monkeypatch.setattr(accounts, "plan_level", lambda *a, **k: "free")
    monkeypatch.setattr(accounts, "_level_key", lambda *a, **k: "free")
    monkeypatch.setattr(accounts, "_sub_account", lambda *a, **k: {})
    got = accounts.plan_limits("chatgpt")
    assert set(got) == {"gpt-6.2-sol"}
    assert got["gpt-6.2-sol"]["limited"] and got["gpt-6.2-sol"]["level"] == "free"
    assert "ChatGPT Free" in got["gpt-6.2-sol"]["reason"]
    # Once OpenAI listed the account's own models with its sign-in, that list says it.
    monkeypatch.setattr(accounts, "_chatgpt_account_models", lambda: ["gpt-6.2-sol"])
    assert "gpt-6.2-sol" not in accounts.plan_limits("chatgpt")


# Checks against the pinned Codex that its catalogue's plan lists are read for every model its
# listing gives, and that they are plan types (the newest model is not on Free).
@needs_codex()
def test_the_pinned_codex_catalogue_lists_each_models_plans(tmp_path):
    from harness.subscription import codex_runtime

    got = codex_runtime.plan_lists(tmp_path)
    assert set(got) == set(codex_runtime.known_models(tmp_path))
    assert all(isinstance(p, list) and p for p in got.values())
    every = set().union(*got.values())
    assert {"free", "go", "plus", "prolite", "pro", "promax", "team", "enterprise"} <= every
    if "gpt-6.2-sol" in got:
        assert "free" not in got["gpt-6.2-sol"] and "plus" in got["gpt-6.2-sol"]
    # Read once per version: the second call reads the kept file.
    assert codex_runtime.plan_lists(tmp_path) == got


# Checks that a Pro plan's windows are the ones Codex reports: a weekly window only, no 5-hour
# window, whichever of primary and secondary carries it.
@pytest.mark.parametrize("snapshot", [
    {"planType": "pro", "primary": {"usedPercent": 12, "windowDurationMins": 10080,
                                    "resetsAt": 1795000000}, "secondary": None},
    {"planType": "promax", "primary": None,
     "secondary": {"usedPercent": 3, "windowDurationMins": 10080, "resetsAt": 1795000000}},
])
def test_a_pro_plan_shows_only_the_weekly_window_codex_reports(snapshot):
    got = usage_windows.windows_of_codex(snapshot)
    assert [w["name"] for w in got] == ["Weekly window"]
    assert not any("5-hour" in w["name"] for w in got)


# Checks that a Plus plan's 5-hour and weekly windows are shown as Codex reports them.
def test_a_plus_plan_shows_the_windows_codex_reports():
    snap = {"planType": "plus",
            "primary": {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": 1795000000},
            "secondary": {"usedPercent": 5, "windowDurationMins": 10080, "resetsAt": 1795500000}}
    assert [w["name"] for w in usage_windows.windows_of_codex(snap)] == [
        "5-hour window", "Weekly window"]
