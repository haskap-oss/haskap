# harness/providers/plan_names.py
# Purpose: Each connection's plan as a person reads it: the provider and the tier its own client
#   reports, properly cased ("Claude Max 20x", "ChatGPT Pro", "Kimi Code · Allegretto", "GLM
#   Coding Max", "GitHub Copilot Pro+"), an API key's provider ("Anthropic API", "OpenRouter"),
#   and a short name for the composer's chip ("Max", "Pro+", "OpenRouter").
# Used by: harness.ui.model_picker (the picker's section headers and chip);
#   tests/providers/test_plan_names.py.
#
# What each client reports about the plan (read live on 2026-11-18 with sign-in and status
# reads only, no model request; never a credential):
#   Claude Code 2.1.328 (not re-read on 2.1.332)
#                        `claude auth status --json`: ``subscriptionType`` ("max") and
#                        ``planTier`` ("max_5x"; "max_20x" on Max 20x); its stream-json
#                        ``initialize`` answer: ``account.subscriptionType`` ("Claude Max", no
#                        multiplier). Kept in the sign-in record (claude_signin: ``subscription``,
#                        ``plan_tier``) and with the last model list (client_models).
#   Codex 0.171.0        ``account/read`` answers {"account": null, "requiresOpenaiAuth": false}
#                        on Haskap's Codex, which holds no ChatGPT login of its own (the plan's
#                        token is given to each turn only). The plan is the Sign in with ChatGPT
#                        ID token's ``chatgpt_plan_type`` claim, or the ``planType`` Codex
#                        reports with its usage windows (broker), kept as the sign-in record's
#                        ``plan`` (openai_signin); a sign-in whose token carried none has no
#                        tier until the person chooses one on the card. The strings are at
#                        ``CHATGPT_TIERS``.
#   Kimi Code CLI        ``/api/v1/oauth/userinfo`` ``userLevelName`` ("Allegretto", "Pro"), kept
#                        as the sign-in record's ``level`` (kimi_signin). Kimi's own clients
#                        show it as given, with no list or translation of their own (Kimi
#                        Code 2.6.3 source, read 2026-11-19: packages/oauth/src/
#                        managed-userinfo.ts, apps/desktop/.../UserMenu.vue); Kimi's Chinese
#                        pages name the tiers in the same Latin words ("当前国内新会员套餐为
#                        Go、Plus、Pro、Max、Ultra", "Andante、Moderato、Allegretto、Allegro
#                        为旧套餐", https://www.kimi.com/help/membership/membership-overview).
#                        Kimi's own userinfo fixture for a mainland account (MoonshotAI/kimi-code
#                        08c5413f, packages/oauth/test/managed-userinfo.test.ts: region
#                        "REGION_CN", phone country code "86") carries the Latin word too
#                        (user_level_name "Vivace", beside a numeric user_level 30 and
#                        goods_version 2). A name in Chinese characters is shown as it is.
#                        (docs/models/plan-evidence.md)
#   GLM Coding Plan      Z.ai's quota read ``data.level`` ("lite", "pro", "max"), kept in the
#                        quota snapshot's tier (quota_zai). Z.ai also sells Team plan seats
#                        (Standard, Premium; 团队标准版, 团队高级版), whose level, if the quota
#                        read gives one, is documented nowhere: shown as named.
#   GitHub Copilot CLI   ``account.getCurrentAuth``'s ``copilotUser``: ``copilot_plan``
#                        ("individual", "individual_pro", "individual_max", "individual_edu",
#                        "business", "enterprise", "free") and ``access_type_sku``
#                        ("monthly_subscriber_quota", "plus_monthly_subscriber_quota",
#                        "free_educational_quota", "free_limited_copilot"), kept as the
#                        sign-in record's ``plan`` and ``sku`` (copilot_signin; the strings'
#                        source is at ``SKU_TIERS``).
# A tier word never seen here is shown title-cased as it is ("enterprise_gold_2027" is
# "Enterprise Gold 2027"); it is a name only and changes nothing about which models can be used
# (an unknown tier is never taken as a lower one: accounts.plan_limits).

from __future__ import annotations

import contextlib
import re

# The provider's word before the tier, by subscription connection; and the plan's name when no
# tier is reported.
PROVIDER = {"claude-code": "Claude", "chatgpt": "ChatGPT", "kimi-code": "Kimi Code",
            "glm-coding": "GLM Coding", "copilot": "GitHub Copilot"}
NO_TIER = {"claude-code": "Claude", "chatgpt": "ChatGPT", "kimi-code": "Kimi Code",
           "glm-coding": "GLM Coding Plan", "copilot": "GitHub Copilot"}
# Kimi names its tiers after tempo marks: "Kimi Code · Allegretto" reads better than run together.
SEP = {"kimi-code": " · "}
# An API key's connection, as a person names it.
KEYS = {"anthropic": "Anthropic API", "openai": "OpenAI API", "openrouter": "OpenRouter",
        "kimi": "Kimi API", "glm": "GLM API", "qwen": "Qwen API", "gemini": "Gemini API"}
# Words cased their own way.
WORDS = {"glm": "GLM", "api": "API", "ai": "AI", "pro+": "Pro+", "gpt": "GPT", "sku": "SKU"}


# Returns: ``raw`` as a name: words split at "_", "-" and spaces, each capitalised ("max" is
#   "Max", "ENTERPRISE" is "Enterprise"), a word with a digit first kept lower case ("5x"), a
#   word already in mixed case kept as it is; "" for nothing.
def title(raw) -> str:
    out = []
    for w in re.split(r"[_\s-]+", str(raw or "").strip()):
        if not w:
            continue
        if w.lower() in WORDS:
            out.append(WORDS[w.lower()])
        elif w[0].isdigit():
            out.append(w.lower())
        elif w.islower() or w.isupper():
            out.append(w[0].upper() + w[1:].lower())
        else:
            out.append(w)
    return " ".join(out)


# Returns: The Claude plan's tier: the subscription type ("max", or initialize's "Claude Max")
#   with the multiplier ``planTier`` reports ("max_20x": "Max 20x"); ``planTier`` alone when no
#   subscription type was given.
def claude_tier(subscription: str, plan_tier: str = "") -> str:
    base = re.sub(r"(?i)^claude\s+", "", str(subscription or "").strip())
    pt = str(plan_tier or "").strip()
    # Max 20x is sold as Ultra now ("Max 20x is now called Ultra",
    # support.claude.com/en/articles/17728952); Claude Code 2.1.328 still reported max_20x
    # (not re-read on 2.1.332).
    if re.search(r"(?i)(?:^|_)max_20x$", pt) and base.lower() in ("", "max", "ultra"):
        return "Ultra"
    # Claude Code's planTier placeholders "other" and "max_other" name no tier of their own.
    if pt.lower() == "other" or pt.lower().endswith("_other"):
        pt = ""
    mult = re.search(r"(?i)(?:^|[_\s-])(\d+x)$", pt)
    if not base and pt:
        base = re.sub(r"(?i)^default_claude_|[_\s-]?\d+x$", "", pt)
    tier = title(base)
    if mult and mult.group(1).lower() not in tier.lower().split():
        tier = f"{tier} {mult.group(1).lower()}".strip()
    return tier


# GitHub's own docs and its public OpenAPI description name none of these strings (they give
# only a seat's ``plan_type``: business, enterprise, unknown, access; github/rest-api-description
# c9c95fe3). They are GitHub's VS Code client's, re-read 2026-11-19 (microsoft/vscode 2e46dbd1,
# src/vs/workbench/services/chat/common/chatEntitlementService.ts ``getChatEntitlement``):
# ``access_type_sku`` "free_limited_copilot" is Free and "free_educational_quota" is Student
# (whatever ``copilot_plan`` says: accounts report "individual" with both, as people's own
# reads show: anomalyco/opencode#56355 for Free, github community discussion 208758 for
# Student); ``copilot_plan`` "individual_edu" is Student, "individual" Pro, "individual_pro"
# Pro+, "individual_max" Max, "business" and "enterprise" those plans. Its simulated accounts'
# SKUs ("monthly_subscriber_quota", "plus_monthly_subscriber_quota",
# "max_monthly_subscriber_quota", "copilot_for_business_seat_quota",
# "copilot_enterprise_seat_quota") name the same plans, and an independent client
# (heikopanjas/token-torch bc7cf44d, token-torch/Core/Utilities/PlanBranding.swift) reads them
# the same way, with the annual SKUs "yearly_subscriber_quota" (Pro) and
# "plus_yearly_subscriber_quota" (Pro+). "no_access" is an account without Copilot (VS Code's
# "Available" state; BerriAI/litellm's github_copilot per_user_auth refuses it): it names no
# plan, so it is never shown as Pro. GitHub sells Copilot Free, Student, Pro, Pro+, Max,
# Business, Enterprise and Copilot access (https://docs.github.com/en/copilot/get-started/plans);
# no client names Copilot access's ``copilot_plan`` (the seat API calls it "access"). Any other
# word is shown title-cased as reported, and refuses nothing. (docs/models/plan-evidence.md)
SKU_TIERS = {"free_limited_copilot": "Free", "free_educational_quota": "Student",
             "no_access": ""}
PLAN_TIERS = {"free": "Free", "individual_edu": "Student", "individual": "Pro",
              "individual_pro": "Pro+", "individual_max": "Max", "business": "Business",
              "enterprise": "Enterprise"}


# Every plan type the pinned Codex 0.171.0 knows (its app-server schema's PlanType enum, from
# `codex app-server generate-json-schema`, and codex-rs/protocol/src/auth.rs ``PlanType::
# from_raw_value`` at rust-v0.171.0, which also takes "hc" as Enterprise and "education" as
# Edu), named as Codex's own status line names it (codex-rs/tui/src/subscription.rs,
# ``SubscriptionDisplay::Status``, and its test ``plan_type_display_name_remaps_display_labels``):
# the three Pro sizes are told apart, "prolite" ($100), "pro" ($200), "promax" ($500)
# (ChatGPT Pro "Plans at $100, $200, or $500 USD per month", learn.chatgpt.com/docs/pricing);
# "team" is ChatGPT Business, and Codex shows the workspace plan "business" as Enterprise.
# "sci" and "sci_plus" are new in 0.171.0. "unknown" names no plan. Codex's bundled model
# catalogue names some more backend plan words in its per-model plan lists (free_workspace,
# k12, finserv, law, quorum, hc_consumption, enterprise_cbp_trial, rosalind_academic): shown
# title-cased, like any other word.
CHATGPT_TIERS = {
    "free": "Free", "go": "Go", "plus": "Plus",
    "prolite": "Pro (100)", "pro": "Pro (200)", "promax": "Pro (500)",
    "team": "Business", "self_serve_business_usage_based": "Business",
    "self_serve_business_prolite": "Business Premium",
    "business": "Enterprise", "enterprise": "Enterprise", "hc": "Enterprise",
    "ent26": "Enterprise", "enterprise_cbp_usage_based": "Enterprise",
    "enterprise_cbp_automation": "Enterprise (Automation)",
    "edu": "Edu", "education": "Edu", "edu_plus": "Edu Plus", "edu_pro": "Edu Pro",
    "sci": "Academic Researchers", "sci_plus": "Academic Researchers Plus",
    "unknown": "",
}
# The plans a person may choose for a ChatGPT sign-in that names none (the card's "Which
# ChatGPT plan?"), in price order, with the words the choice shows. Each value is the plan
# type Codex would report for it.
CHATGPT_CHOICES = {"free": "Free", "go": "Go ($8)", "plus": "Plus ($20)",
                   "prolite": "Pro $100", "pro": "Pro $200", "promax": "Pro $500",
                   "team": "Business", "enterprise": "Enterprise or Edu"}


# Returns: The ChatGPT plan's tier from the plan type Codex or the sign-in reports
#   (``CHATGPT_TIERS``); "Pro" for a Pro plan whose size is not said ("pro_*" words Codex does
#   not know); another word title-cased; "" for none or "unknown".
def chatgpt_tier(raw: str) -> str:
    w = str(raw or "").strip().lower()
    if w in CHATGPT_TIERS:
        return CHATGPT_TIERS[w]
    if w.startswith("pro") and w[3:4] in ("", "_", "-", " "):
        return "Pro"
    return title(w)


# Returns: The words a plan choice on route_id's card shows ("Pro $100" for "prolite"); the
#   word title-cased where Haskap has none of its own.
def choice_name(route_id: str, raw: str) -> str:
    if route_id == "chatgpt":
        return CHATGPT_CHOICES.get(str(raw or "").lower()) or chatgpt_tier(raw)
    return title(raw)


# Returns: GitHub Copilot's tier from what the client reports (``copilot_plan``,
#   ``access_type_sku``): Free, Student, Pro, Pro+, Max, Business or Enterprise; another word
#   title-cased.
def copilot_tier(plan: str, sku: str = "") -> str:
    p, s = str(plan or "").strip().lower(), str(sku or "").strip().lower()
    if s in SKU_TIERS:
        # "no_access" names no plan: no tier, whatever plan word comes with it.
        return SKU_TIERS[s]
    if p in ("individual", ""):
        # A Pro+ or Max SKU on a plan reported only as "individual".
        if s.startswith("plus_"):
            return "Pro+"
        if s.startswith("max_"):
            return "Max"
    if p in PLAN_TIERS:
        return PLAN_TIERS[p]
    return title(p or s)


# Returns: What the client reported about route_id's plan, as kept by its sign-in or usage read
#   (module comment): {"tier": the tier word} and, for Claude, "plan_tier"; for GitHub Copilot,
#   "plan" and "sku". {} for a connection without a plan. No client is asked.
def facts(route_id: str) -> dict:
    out: dict = {}
    with contextlib.suppress(Exception):
        if route_id == "claude-code":
            from harness.providers import client_models
            from harness.subscription import claude_signin

            rec = claude_signin.account() or {}
            last = client_models.last(route_id)
            # The sign-in record's, else what the last model list read kept with it.
            out = {"tier": str(rec.get("subscription") or last.get("subscription") or ""),
                   "plan_tier": str(rec.get("plan_tier") or last.get("plan_tier") or "")}
        elif route_id == "copilot":
            from harness.subscription import copilot_signin

            rec = copilot_signin.account() or {}
            out = {"plan": str(rec.get("plan") or ""), "sku": str(rec.get("sku") or "")}
        elif route_id in PROVIDER:
            from harness.providers import accounts

            # The provider's word (Kimi's userLevelName, the ChatGPT plan claim, Z.ai's level),
            # else the plan the person chose on the card.
            t = accounts.plan_tier(route_id)
            out = {"tier": str(t.get("name") or t.get("provider_name") or "")}
    return out


# Returns: route_id's plan as shown: {"name" ("Claude Max 20x"), "short" ("Max"), "tier" ("Max
#   20x", "" when none was reported), "provider" ("Claude")}. ``got`` is ``facts(route_id)``
#   (read when not given).
def plan(route_id: str, got: dict | None = None) -> dict:
    from harness import providers

    if route_id not in PROVIDER:
        a = providers.adapter(route_id)
        name = KEYS.get(route_id) or (a.name if a else route_id)
        return {"name": name, "short": name, "tier": "", "provider": name}
    got = facts(route_id) if got is None else got
    if route_id == "claude-code":
        tier = claude_tier(got.get("tier", ""), got.get("plan_tier", ""))
    elif route_id == "copilot":
        tier = copilot_tier(got.get("plan", ""), got.get("sku", ""))
    elif route_id == "chatgpt":
        tier = chatgpt_tier(got.get("tier", ""))
    else:
        tier = title(got.get("tier", ""))
    who = PROVIDER[route_id]
    if not tier:
        return {"name": NO_TIER[route_id], "short": NO_TIER[route_id], "tier": "", "provider": who}
    # The short name is the tier without its multiplier or size ("Max" of "Max 20x", "Pro" of
    # "Pro (200)").
    short = re.sub(r"\s+(?:\d+x|\(\d+\))$", "", tier) or tier
    return {"name": f"{who}{SEP.get(route_id, ' ')}{tier}", "short": short, "tier": tier,
            "provider": who}
