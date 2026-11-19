# tests/providers/test_plan_names.py
# Purpose: Checks each plan's name as the picker shows it (harness.providers.plan_names), from the
#   fields each client really reports (recorded live on 2026-11-18, sign-in and status reads
#   only): Claude Code's `claude auth status --json` ``subscriptionType`` "max" with ``planTier``
#   "max_5x" (and initialize's ``account.subscriptionType`` "Claude Max"), the ChatGPT sign-in's
#   ``chatgpt_plan_type``, Kimi's ``userLevelName``, Z.ai's ``data.level`` and the GitHub Copilot
#   CLI's ``copilot_plan`` and ``access_type_sku``. Provider plus tier, properly cased, with the
#   multiplier where reported; a tier never seen is title-cased as it is and refuses nothing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.providers import plan_names


@pytest.mark.parametrize("route,facts,name,short", [
    # Claude Code 2.1.328 on the owner's account: subscriptionType "max", planTier "max_5x".
    ("claude-code", {"tier": "max", "plan_tier": "max_5x"}, "Claude Max 5x", "Max"),
    ("claude-code", {"tier": "max", "plan_tier": "max_20x"}, "Claude Ultra", "Ultra"),
    ("claude-code", {"tier": "max", "plan_tier": "max_other"}, "Claude Max", "Max"),
    ("claude-code", {"tier": "team", "plan_tier": "other"}, "Claude Team", "Team"),
    # initialize's account.subscriptionType, before a status read kept planTier.
    ("claude-code", {"tier": "Claude Max", "plan_tier": ""}, "Claude Max", "Max"),
    ("claude-code", {"tier": "pro", "plan_tier": "pro"}, "Claude Pro", "Pro"),
    ("claude-code", {"tier": "", "plan_tier": "default_claude_max_20x"}, "Claude Ultra", "Ultra"),
    ("claude-code", {"tier": "team", "plan_tier": "team_premium"}, "Claude Team", "Team"),
    ("chatgpt", {"tier": "pro"}, "ChatGPT Pro", "Pro"),
    ("chatgpt", {"tier": "plus"}, "ChatGPT Plus", "Plus"),
    ("chatgpt", {"tier": ""}, "ChatGPT", "ChatGPT"),
    ("kimi-code", {"tier": "Allegretto"}, "Kimi Code · Allegretto", "Allegretto"),
    ("glm-coding", {"tier": "max"}, "GLM Coding Max", "Max"),
    ("glm-coding", {"tier": "Max"}, "GLM Coding Max", "Max"),
    ("copilot", {"plan": "individual", "sku": "plus_monthly_subscriber_quota"}, "GitHub Copilot Pro+", "Pro+"),
    ("copilot", {"plan": "individual_pro", "sku": ""}, "GitHub Copilot Pro+", "Pro+"),
    ("copilot", {"plan": "individual", "sku": "monthly_subscriber_quota"}, "GitHub Copilot Pro", "Pro"),
    ("copilot", {"plan": "", "sku": "free_limited_copilot"}, "GitHub Copilot Free", "Free"),
    ("copilot", {"plan": "business", "sku": "copilot_for_business_seat_quota"}, "GitHub Copilot Business", "Business"),
    # GitHub's VS Code client's strings (plan_names.SKU_TIERS): Max, and Student by its SKU
    # (on a plan reported as "individual") or by its plan.
    ("copilot", {"plan": "individual_max", "sku": "max_monthly_subscriber_quota"}, "GitHub Copilot Max", "Max"),
    ("copilot", {"plan": "individual", "sku": "max_monthly_subscriber_quota"}, "GitHub Copilot Max", "Max"),
    ("copilot", {"plan": "individual", "sku": "free_educational_quota"}, "GitHub Copilot Student", "Student"),
    ("copilot", {"plan": "individual_edu", "sku": ""}, "GitHub Copilot Student", "Student"),
    ("copilot", {"plan": "free", "sku": "free_limited_copilot"}, "GitHub Copilot Free", "Free"),
    ("copilot", {"plan": "enterprise", "sku": "copilot_enterprise_seat_quota"}, "GitHub Copilot Enterprise", "Enterprise"),
    # Kimi's Chinese pages use the same tier words; a name in Chinese characters is kept.
    ("kimi-code", {"tier": "Moderato"}, "Kimi Code · Moderato", "Moderato"),
    ("kimi-code", {"tier": "Plus 会员"}, "Kimi Code · Plus 会员", "Plus 会员"),
])
def test_each_plan_is_named_provider_and_tier(route, facts, name, short):
    got = plan_names.plan(route, facts)
    assert (got["name"], got["short"]) == (name, short), got


# An API key or OpenRouter is named for its provider; no tier.
@pytest.mark.parametrize("route,name", [("openrouter", "OpenRouter"), ("anthropic", "Anthropic API"),
                                        ("openai", "OpenAI API"), ("kimi", "Kimi API")])
def test_a_key_is_named_for_its_provider(route, name):
    assert plan_names.plan(route) == {"name": name, "short": name, "tier": "", "provider": name}


# A tier never seen is shown title-cased and as it is, never a raw lowercase value.
@pytest.mark.parametrize("route,facts,name", [
    ("claude-code", {"tier": "ultra", "plan_tier": "ultra_50x"}, "Claude Ultra 50x"),
    ("chatgpt", {"tier": "enterprise_galaxy"}, "ChatGPT Enterprise Galaxy"),
    ("kimi-code", {"tier": "vivace_plus"}, "Kimi Code · Vivace Plus"),
    ("copilot", {"plan": "enterprise_gold_2027", "sku": "copilot_mystery_seat"}, "GitHub Copilot Enterprise Gold 2027"),
    # No official source names these; each is shown as reported, never mapped on a guess.
    ("copilot", {"plan": "individual_pro_plus", "sku": ""}, "GitHub Copilot Individual Pro Plus"),
    ("copilot", {"plan": "access", "sku": ""}, "GitHub Copilot Access"),
])
def test_an_unknown_tier_is_title_cased_as_it_is(route, facts, name):
    got = plan_names.plan(route, facts)
    assert got["name"] == name, got
    assert got["tier"] and got["tier"][0].isupper(), got
