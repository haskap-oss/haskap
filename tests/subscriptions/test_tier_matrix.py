# tests/subscriptions/test_tier_matrix.py
# Purpose: Every tier each subscription's provider sells today, as its own client reports it:
#   the plan is recognised and shown by its name, and exactly the models the provider says that
#   tier includes are Available, the rest Unavailable with the reason that says why. One
#   parametrised test per subscription, over every documented tier string and an unknown future
#   one (shown as named, never refused for being unknown).
# Used by: pytest (scripts/run_tests.py collects it).
# Sources, read 2026-11-19 (models.yaml ``plans``, ``plan_min``, ``plan_context`` and their
# sources):
#   Kimi Code  https://www.kimi.com/en/help/membership/membership-overview and
#              https://www.kimi.ai/help/membership/membership-overview (new: Go, Plus, Pro, Max,
#              Ultra; "Go does not include Kimi Code"; legacy Andante, Moderato, Allegretto,
#              Allegro, Vivace), https://www.kimi.com/code/docs/en/kimi-code/models.html (per
#              model: "Plus and above" / "Pro and above"; legacy "Andante", "Moderato",
#              "Allegretto and above"; "1M context for Pro and above" / "Allegretto and above";
#              K3.1 Pro and K3.1 Pro Highspeed, live 2026-10-23). In Chinese, for mainland
#              accounts: https://www.kimi.com/help/membership/membership-overview and
#              /code/docs/kimi-code/models.html, the same tier words.
#              The tier is the Kimi Code CLI's ``userLevelName`` (its user_level_name).
#   Claude     https://claude.com/pricing, https://support.claude.com/en/articles/15424964 (Fable
#              included on Max, Ultra and premium seats, "paid with usage credits" on Pro and
#              standard seats), /17728952 ("The Max 20x plan is now called the Ultra plan"). The
#              pinned Claude Code 2.1.328 itself, signed in to the stand-in Anthropic whose
#              profile names the organization's type and rate-limit tier, reports
#              subscriptionType and planTier.
#   ChatGPT    The pinned Codex 0.160.0's PlanType (app-server generate-json-schema), each as
#              Codex reports it with its usage (rateLimits.planType); the models are Codex's own
#              list for the account (https://learn.chatgpt.com/docs/pricing: Free and Go "GPT-6
#              Luna"; Plus, Pro, Business, Edu the rest; Enterprise "GPT-6.1 Sol ... off by
#              default").
#   GLM        https://docs.z.ai/devpack/overview ("All plans support GLM-5.3, GLM-5.3-Flash"),
#              Z.ai's quota read ``data.level`` (tests/support/zai_quota_standin.py).
#   Copilot    https://docs.github.com/en/copilot/reference/ai-models/supported-models (Free and
#              Student: "auto model selection only"; Pro without Opus 5.5 and Fable; Pro+ and Max
#              every model; Business and Enterprise Fable once an admin enables it), the stand-in
#              GitHub Copilot CLI's account.getCurrentAuth (copilot_plan, access_type_sku) and
#              models.list. The plan strings are GitHub's VS Code client's (plan_names.SKU_TIERS):
#              GitHub's docs and OpenAPI description name none of them.
# Nothing leaves 127.0.0.1; no model turn is run.

from __future__ import annotations

import re
import time
from types import SimpleNamespace

import pytest

from harness.providers import accounts, availability, client_models, plan_names
from harness.subscription import kimi_server, kimi_signin, store
from tests.support.claude_fixture import needs_claude


# Whether ``name`` shows the tier word ``raw`` as the client reported it (letters and digits in
# order, whatever the casing or spacing: "prolite" shown as "Prolite" or "Pro Lite").
def _shows(raw: str, name: str) -> bool:
    return re.sub(r"[^a-z0-9+]", "", raw.lower()) in re.sub(r"[^a-z0-9+]", "", name.lower())


# Returns: {model: availability.of answer} for ``refs`` on ``route`` (no role's needs).
def _judge(route: str, refs) -> dict:
    return {m: availability.of({"route": route, "model": m}, ()) for m in refs}


# ------------------------------------------------------------------------------ Kimi Code

K3, K3_256, KFC, HS = ("kimi-code/k3", "kimi-code/k3-256k", "kimi-code/kimi-for-coding",
                       "kimi-code/kimi-for-coding-highspeed")
K31, K31_HS = "kimi-code/k3.1-pro", "kimi-code/k3.1-pro-highspeed"
KIMI = (K31, K31_HS, K3, K3_256, KFC, HS)
# "Plus and above" (Moderato on the legacy ladder): K3.1 Pro, K3, K3 256K, Kimi for Coding;
# the two Highspeed models "Pro and above" (Allegretto).
PLUS = frozenset({K31, K3, K3_256, KFC})
EVERY = frozenset(KIMI)
# tier: (the models Kimi says it includes, the window of K3 and K3.1 Pro there).
KIMI_TIERS = {
    "Go": (frozenset(), None), "Plus": (PLUS, 262144), "Pro": (EVERY, 1048576),
    "Max": (EVERY, 1048576), "Ultra": (EVERY, 1048576),
    "Andante": (frozenset({KFC}), None), "Moderato": (PLUS, 262144),
    "Allegretto": (EVERY, 1048576), "Allegro": (EVERY, 1048576), "Vivace": (EVERY, 1048576),
    # A tier Kimi may add: the plan as Kimi names it, refused nothing the account lists, and
    # held to no lower tier's window.
    "Presto": (EVERY, None),
}
# A mainland China account (userinfo region "REGION_CN", as the Kimi Code CLI reads it): Kimi's
# Chinese pages name the tiers sold there in the same words (models.yaml kimi-code-plans: new
# Go, Plus, Pro, Max, Ultra; legacy Andante, Moderato, Allegretto, Allegro; no Vivace), so each
# is the same tier. Kimi documents no Chinese tier name; a name with Chinese around the tier
# word is still that tier, and a name with no tier word in it is unknown: shown as given,
# refused nothing.
CN_TIERS = {t: KIMI_TIERS[t] for t in ("Go", "Plus", "Pro", "Max", "Ultra", "Andante",
                                       "Moderato", "Allegretto", "Allegro")}
CN_TIERS.update({"Plus会员": (PLUS, 262144), "Allegretto 会员": (EVERY, 1048576),
                 "会员": (EVERY, None)})


# Every Kimi Code tier, as the Kimi Code CLI reports it (userLevelName) and Continue with Kimi
# keeps it, on an international and on a mainland China account: shown as "Kimi Code · <tier>",
# the connection ready, each model Available exactly where Kimi documents it and otherwise
# not_in_plan naming the tier; K3's and K3.1 Pro's window by tier.
@pytest.mark.parametrize("tier,region", [(t, "global") for t in KIMI_TIERS]
                         + [(t, "REGION_CN") for t in CN_TIERS])
def test_every_kimi_code_tier(monkeypatch, tier, region):
    included, k3_window = (KIMI_TIERS if region == "global" else CN_TIERS)[tier]
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "t", "standin": True})
    # The CLI server's userinfo answer, as Continue with Kimi reads it.
    prof = kimi_signin._profile({"kind": "ok", "userInfo": {
        "userId": "kimi-user-1", "nickname": "Owner", "userLevelName": tier, "region": region}})
    kimi_signin._save_account({"version": 1, "state": "connected", **prof,
                               "connected_at": time.time() - 60,
                               "models": [m.split("/", 1)[1] for m in KIMI]})
    assert accounts.plan_tier("kimi-code")["name"] == tier
    assert plan_names.plan("kimi-code")["name"] == f"Kimi Code · {tier}"
    assert accounts.routes()["kimi-code"].state == "ready", accounts.routes()["kimi-code"].reason
    got = _judge("kimi-code", KIMI)
    assert {m for m, a in got.items() if a["available"]} == included, got
    for m in set(KIMI) - included:
        assert got[m]["kind"] == "not_in_plan" and f"({tier})" in got[m]["reason"], got[m]
    for m in (K3, K31):
        if m in included:
            assert got[m].get("context") == k3_window, got[m]


# Not signed in, the Kimi Code card asks for the sign-in Kimi uses for a subscription (its own CLI
# signs in with OAuth), never for a key the page does not offer.
def test_kimi_code_not_connected_asks_for_the_sign_in():
    route = accounts.routes()["kimi-code"]
    assert route.state == "not_connected"
    assert route.reason == "Choose Continue with Kimi in Settings, Model providers."


# ------------------------------------------------------------------------------ ChatGPT

GPT = ("openai/gpt-6.1-sol", "openai/gpt-6-sol", "openai/gpt-6-astra", "openai/gpt-6-luna",
       "openai/gpt-5.6-sol", "openai/gpt-5.6-terra", "openai/gpt-5.6-luna")
ALL_GPT = frozenset(GPT)
NO_61 = ALL_GPT - {"openai/gpt-6.1-sol"}
LUNA = frozenset({"openai/gpt-6-luna"})
# Codex 0.160.0's PlanType, each with the models Codex lists for such an account.
CHATGPT_TIERS = {
    "free": LUNA, "go": LUNA, "plus": ALL_GPT, "prolite": ALL_GPT, "pro": ALL_GPT,
    "promax": ALL_GPT, "team": ALL_GPT, "self_serve_business_prolite": ALL_GPT,
    "self_serve_business_usage_based": ALL_GPT, "business": ALL_GPT, "ent26": NO_61,
    "enterprise_cbp_automation": NO_61, "enterprise_cbp_usage_based": NO_61,
    "enterprise": NO_61, "edu": ALL_GPT, "edu_plus": ALL_GPT, "edu_pro": ALL_GPT,
    "galaxy_2027": ALL_GPT,
}
CHATGPT_NAMES = {"free": "ChatGPT Free", "go": "ChatGPT Go", "plus": "ChatGPT Plus",
                 "pro": "ChatGPT Pro", "team": "ChatGPT Team", "business": "ChatGPT Business",
                 "enterprise": "ChatGPT Enterprise", "edu": "ChatGPT Edu"}


# Every ChatGPT plan type Codex can report, kept as Codex reports it with its usage
# (rateLimits.planType): shown by its name, the connection ready, each model Codex lists for the
# account Available and the others not_offered.
@pytest.mark.parametrize("tier", list(CHATGPT_TIERS))
def test_every_chatgpt_plan(monkeypatch, tier):
    from harness.subscription import broker as broker_mod

    listed = CHATGPT_TIERS[tier]
    store.save("openai", {"refresh_token": "r", "access_token": "a",
                          "expires_at": time.time() + 3600, "email": "owner@example.test",
                          "connected_at": time.time(),
                          "models": sorted(m.split("/", 1)[1] for m in listed)})
    monkeypatch.setattr(broker_mod, "_note_windows", lambda route, result: None)
    s = broker_mod.Session.__new__(broker_mod.Session)
    s.provider, s.model = "openai", "openai/gpt-6-luna"
    s._used = lambda route: None
    s._remember_refusal = lambda route, failure: None
    s._remember(SimpleNamespace(status="completed", rate_limits={"planType": tier}), None)
    assert accounts.plan_tier("chatgpt")["name"] == tier
    shown = plan_names.plan("chatgpt")
    assert shown["name"] == CHATGPT_NAMES.get(tier, shown["name"]), shown
    assert shown["name"].startswith("ChatGPT ") and _shows(tier, shown["name"]), shown
    assert accounts.routes()["chatgpt"].state == "ready", accounts.routes()["chatgpt"].reason
    refs = [m for m in GPT if availability.catalogue_refusal("chatgpt", m) is None]
    got = _judge("chatgpt", refs)
    assert {m for m, a in got.items() if a["available"]} == listed & set(refs), got
    for m in set(refs) - listed:
        assert got[m]["kind"] == "not_offered", got[m]


# ------------------------------------------------------------------------------ GLM Coding Plan

GLM = ("glm-coding/glm-5.3", "glm-coding/glm-5.3-flash")


# Every GLM Coding Plan tier as Z.ai's quota read names it (data.level), and a tier Z.ai may add:
# shown as "GLM Coding <Tier>", both plan models Available on each ("All plans support GLM-5.3,
# GLM-5.3-Flash").
@pytest.mark.parametrize("level,shown", [("lite", "GLM Coding Lite"), ("pro", "GLM Coding Pro"),
                                         ("max", "GLM Coding Max"),
                                         ("ultra", "GLM Coding Ultra")])
def test_every_glm_coding_plan_tier(monkeypatch, tmp_path, level, shown):
    from harness.providers import quota
    from harness.runtime import provider_keys
    from harness.subscription import claude_code
    from tests.support import zai_quota_standin as zs
    from tests.support.limit_world import INSTALLED

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZAI_CODING_API_KEY", raising=False)
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    srv = zs.QuotaStandin()
    try:
        monkeypatch.setenv("HASKAP_ZAI_QUOTA_ORIGIN", srv.origin)
        srv.body = zs.answer(level)
        provider_keys.save("glm-coding", srv.key)
        quota.refresh("glm-coding")
    finally:
        srv.close()
    assert accounts.plan_tier("glm-coding")["name"].lower() == level
    assert plan_names.plan("glm-coding")["name"] == shown
    assert accounts.routes()["glm-coding"].state == "ready", accounts.routes()["glm-coding"].reason
    got = _judge("glm-coding", GLM)
    assert all(a["available"] for a in got.values()), got


# ------------------------------------------------------------------------------ Claude

FABLE = "anthropic/claude-fable-5-1"
# Claude plans as the stand-in Anthropic's profile names them (organization type, rate-limit tier),
# what the pinned Claude Code then reports (subscriptionType, planTier), the names the plan may be
# shown by, and whether Fable is Available: Anthropic includes it on Max and Ultra; on Pro and on
# standard seats it is paid with usage credits, which Claude Code would spend without asking.
# Team and Enterprise premium seats include it, but Claude Code reports no seat, so a seat that
# may be standard is never used for it (the spending control).
CLAUDE_TIERS = {
    "pro": ("pro", "default_claude_pro", "pro", "pro", {"Claude Pro"}, False),
    "max-5x": ("max", "default_claude_max_5x", "max", "max_5x", {"Claude Max 5x", "Claude Max"},
               True),
    "ultra": ("max", "default_claude_max_20x", "max", "max_20x",
              {"Claude Ultra"}, True),
    "team-standard": ("team", "default_claude_team", "team", "other", {"Claude Team"}, False),
    "team-premium": ("team", "default_claude_max_5x", "team", "other", {"Claude Team"}, False),
    "enterprise": ("enterprise", "default_claude_enterprise", "enterprise", "other",
                   {"Claude Enterprise"}, False),
    # A plan Claude Code does not map yet: it reports no subscription type; still signed in to
    # the subscription, every model but Fable Available.
    "future": ("galaxy", "default_claude_galaxy", None, "other", {"Claude"}, False),
}


# Every Claude plan, signed in through the pinned Claude Code to the stand-in Anthropic: Claude
# Code reports it, Haskap shows it by its name, the subscription is ready, every Claude model is
# Available but Fable where the plan does not include it (credit_billed, saying why).
@pytest.mark.toolchain
@needs_claude()
@pytest.mark.parametrize("tier", [
    t for t in CLAUDE_TIERS])
def test_every_claude_plan(claude, tier):
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_signin as si

    org, rate, sub, ptier, names, fable = CLAUDE_TIERS[tier]
    claude.world.subscription, claude.world.rate_limit_tier = org, rate
    claude.sign_in()
    st = cc.auth_status()
    assert (st.get("subscriptionType"), st.get("planTier")) == (sub, ptier), st
    rec = si.account()
    assert rec["state"] == "connected" and rec["subscription"] == (sub or "")
    assert plan_names.plan("claude-code")["name"] in names, plan_names.plan("claude-code")
    assert accounts.routes()["claude-code"].state == "ready", accounts.routes()["claude-code"].reason
    refs = [m for m in availability.route_models("claude-code")
            if availability.catalogue_refusal("claude-code", m) is None]
    assert FABLE in refs
    got = _judge("claude-code", refs)
    assert {m for m, a in got.items() if not a["available"]} == (set() if fable else {FABLE}), got
    if not fable:
        assert got[FABLE]["kind"] == "credit_billed" and "usage credits" in got[FABLE]["reason"]
        if sub in ("team", "enterprise"):
            assert "premium seats" in got[FABLE]["reason"], got[FABLE]


# ------------------------------------------------------------------------------ GitHub Copilot

# A model row as the GitHub Copilot CLI's models.list gives it; ``on`` False is a model the plan
# or the organization's policy turns off.
def _copilot_model(mid: str, on: bool = True) -> dict:
    return {"id": mid, "name": mid, "vendor": "stand-in",
            "capabilities": {"supports": {"vision": True, "toolCalls": True},
                             "limits": {"max_context_window_tokens": 200000,
                                        "max_output_tokens": 32000}},
            "billing": {"multiplier": 1}, "policy": {"state": "enabled" if on else "disabled"}}


INCLUDED = ("claude-haiku-5.5", "gpt-6-luna", "claude-sonnet-5.5")
PREMIUM = ("claude-opus-5.5", "claude-fable-5.1")
# (copilot_plan, access_type_sku) as the CLI reports them, the name shown, and the models the
# plan includes (the rest listed as turned off).
COPILOT_TIERS = {
    "free": ("free", "free_limited_copilot", "GitHub Copilot Free", ("auto",)),
    "pro": ("individual", "monthly_subscriber_quota", "GitHub Copilot Pro", INCLUDED),
    "pro-annual": ("individual", "yearly_subscriber_quota", "GitHub Copilot Pro", INCLUDED),
    "pro-plus": ("individual_pro", "plus_monthly_subscriber_quota", "GitHub Copilot Pro+",
                 INCLUDED + PREMIUM),
    "max": ("individual_max", "max_monthly_subscriber_quota", "GitHub Copilot Max",
            INCLUDED + PREMIUM),
    # Copilot Student: "auto model selection only", like Free. Told by its SKU even on a plan
    # reported as "individual" (as GitHub's VS Code client reads it), or by its plan.
    "student": ("individual", "free_educational_quota", "GitHub Copilot Student", ("auto",)),
    "student-plan": ("individual_edu", "", "GitHub Copilot Student", ("auto",)),
    "business": ("business", "copilot_for_business_seat", "GitHub Copilot Business",
                 INCLUDED + ("claude-opus-5.5",)),
    "enterprise": ("enterprise", "copilot_enterprise_seat", "GitHub Copilot Enterprise",
                   INCLUDED + ("claude-opus-5.5",)),
    "future": ("enterprise_gold_2027", "copilot_mystery_seat", "", INCLUDED + PREMIUM),
}


# Every GitHub Copilot plan, as the stand-in GitHub Copilot CLI reports it after a sign-in:
# shown by its name, the connection ready, each model the CLI lists for the plan Available and
# one it turns off not listed, so not Available.
@pytest.mark.parametrize("tier", list(COPILOT_TIERS))
def test_every_copilot_plan(copilot, tier):
    plan, sku, shown, on = COPILOT_TIERS[tier]
    every = ("auto",) + INCLUDED + PREMIUM
    copilot.world(user={"copilot_plan": plan, "access_type_sku": sku},
                  models=[_copilot_model(m, m in on) for m in every])
    copilot.sign_in()
    client_models.listing("copilot", refresh=True)
    name = plan_names.plan("copilot")["name"]
    assert name == shown if shown else (name.startswith("GitHub Copilot ") and _shows(plan, name))
    assert accounts.routes()["copilot"].state == "ready", accounts.routes()["copilot"].reason
    got = _judge("copilot", [f"copilot/{m}" for m in every])
    assert {m for m, a in got.items() if a["available"]} == {f"copilot/{m}" for m in on}, got
