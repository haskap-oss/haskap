# harness/runtime/profile_defaults.py
# Purpose: Proposes, previews, applies, backs up and restores the recommended setup of every agent profile.
# Used by: harness.ui.server (Agent profiles page: summary, apply, restore; fills after a new
#   connection and at server start; suggest_for_run for a run's setup), harness.cli (register:
#   `harness profiles`), harness.runtime.agent_profiles (save calls note_owner),
#   harness.providers.model_evidence (kind_of), scripts.demo_walkthrough (apply).
# Proposes the recommended setup of every agent profile (a primary and up to MAX_BACKUPS
# backups per role), previews it as a diff, applies it on request after backing the profiles
# file up, restores a backup, and fills profiles that are still empty when a subscription
# connects. harness.runtime.recommend only gathers the inputs; the
# engine is propose. Apply changes a profile only when it is empty or still holds exactly what
# the recommended setup or an automatic fill saved there; a profile the person saved or
# restored, or one with no record of who chose it, is kept unless named in include.
# Eligibility (eligible): available now or only at a standing usage limit (placed after the
# others), a supported connection, a subscription or (when allowed) a paid API, every
# capability the profile needs, and for image work a route that sends images (the GLM Coding
# Plan sends none). A connection or run mode that route_policy restricts is Unavailable in
# harness.providers.availability and so never proposed. No subscription is excluded by name
# here: Kimi Code, like the others, is placed only by ORDERS and these rules, in every role.
# Paid API routes come after a chain's subscriptions; one is a primary only when no eligible
# subscription model lies outside the families the seat must avoid (an independent reviewer).
# Spending on one still needs it enabled in Settings and the run's spending approved
# (harness.runtime.dispatch_gate). Reviewers and the Evaluator begin outside every writer
# primary's family, or get no proposal and a gap; harness.agents.chain re-checks independence
# at run time. ORDERS rest on the public evidence in SOURCES and EVIDENCE; evidence that is
# vendor-reported only, or without an accepted Haskap run, is marked provisional. Paid web
# search is only described (selectable per run), never part of a default setup. Nothing here
# sends anything to a provider.
# Eligibility is harness.providers.eligibility's one rule (option_ok here); nothing below
# overrides it. Backups 2-5 prefer a quota account the chain does not use yet (two models on one
# subscription are one account), then no standing limit, then an account whose last usage
# reading is not nearly used up, then rank; diversity never reaches Primary or Backup 1, which
# come from the first (suitability) tier. A task's requirements (the Task Planner's closed
# vocabulary, kind_for) may only choose which ORDERS kind a seat is ranked by; local evidence
# (harness.providers.model_evidence) may only move a model one place within its tier. Without
# requirements and evidence the proposal is exactly the tiers' (golden-tested). A custom agent is
# ranked by its declared work kind, else its base's (kind_of).

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from harness.catalog import capabilities
from harness.providers import eligibility
from harness.runtime import recommend as rc
from harness.runtime import role_setup
from harness.runtime.agent_profiles import MAX_BACKUPS
from harness.runtime.recommend import Option, Seat

# Routes whose adapter sends image bytes to the model (subscription or API).
IMAGE_ROUTES = capabilities.image_routes()

# What each profile asks of its model: light, standard or deep, with its
# reasoning setting and the guidance it follows (``role_setup.TIERS``).
DEMAND: dict[str, str] = {pid: t.demand for pid, t in role_setup.TIERS.items()}
# A role that contributes to a candidate when it sits under a Lead Builder
# (``workflow.agents.allowed_children``: a reader serves any lead).
CONTRIBUTING_READERS = ("research-helper", "lead-researcher")
# A reader that serves a Lead Reviewer too: after its builders'-family
# entries it may hold one of the reviewers' family (a move to it from under a
# Lead Builder is refused at run time, ``chain.independence_gap``).
DUAL_READERS = ("research-helper",)
# The writers whose families a reviewer's Backup 1 also stays outside.
CORE_WRITERS = ("builder", "lead-builder", "documentation", "author", "illustrator")
# The reviewers whose family the helpers and readers leave free: a review
# helper takes what is left (its findings carry no veto), so the reviewers'
# family stays one and the writers keep every other.
MAIN_REVIEWERS = ("reviewer-security", "reviewer-architecture", "lead-reviewer", "evaluator")

# The public evidence the orders rest on, read 2026-10-16 unless said.
# Vendor-reported figures are the vendor's own; the Artificial Analysis index
# is an independent composite (general reasoning and agentic tasks, not a
# coding-agent score). No numeric score of Haskap's own is invented here.
SOURCES: dict[str, str] = {
    "aa-index": "https://artificialanalysis.ai/leaderboards/models (Intelligence Index v4.2, "
                "independent, read 2026-10-16): Opus 5.5 54 at high, 51 at medium; GPT-6 Astra "
                "51 high, 50 medium; GPT-6.1 Sol 50 high, 48 medium; Sonnet 5.5 47 high, 41 "
                "medium; GLM-5.3 45 at max, 34 at low; Kimi K3 44 at max; GLM-5.3-Flash 42; "
                "Haiku 5.5 34 at medium; Kimi K2.7 Code 26; GPT-6 Luna 22 at low, 33 at high. "
                "Output tokens/s: Haiku 5.5 ~181, GPT-6 Luna ~115, Sonnet 5.5 ~110, Opus 5.5 "
                "~85, GLM-5.3 70-81, GLM-5.3-Flash ~71, GPT-6.1 Sol 45-58, Kimi K3 ~42",
    "anthropic-5-5": "https://www.anthropic.com/news/claude-sonnet-5-5 (2026-09-28, "
                     "vendor-reported, read 2026-10-16): Terminal-Bench 4.0 Sonnet 5.5 70.6%, "
                     "Opus 5.5 66.4%; FrontierCode 1.1 Opus 54.4%, Sonnet 52.1% (xhigh), "
                     "GPT-6 Sol 49.3%; OSWorld 2.1 Opus 81.8%, Sonnet 80.1%; Chartography "
                     "(charts, no tools) Opus 64.4%, Sonnet 61.6%, GPT-6 Sol 53.6%; HLE with "
                     "tools Opus 67.7%, Sonnet 64.5%; Sonnet 5.5 'strongest at well-scoped "
                     "everyday tasks, fixing bugs, and creating polished documents'; Opus 5.5 "
                     "'built for complex work requiring careful judgment'",
    "zai-glm-5.3": "https://huggingface.co/zai-org/glm-5.3 and https://docs.z.ai/guides/llm/glm-5.3 "
                   "(vendor-reported by Z.ai against earlier closed models, read 2026-10-16): "
                   "Terminal-Bench 2.1 GLM-5.3 88.2 (GPT-5.6 Sol 88.8, Kimi K3 88.3, Fable 5 "
                   "88.0, Opus 4.8 85.0); DeepSWE v1.1 66.9 (GPT-5.6 Sol 72.7, K3 67.5, Opus 4.8 "
                   "58.0); SWE-Marathon 42.5; CyberGym 84.5 (GPT-5.6 Sol 83.6); HLE with tools "
                   "62.5; 'complex software engineering and agent capabilities', 'long-horizon "
                   "tasks'; 1M context, 128K output, text only, always reasons",
    "openai-models": "https://learn.chatgpt.com/docs/models (read 2026-10-16): GPT-6.1 Sol for "
                     "'complex coding and agentic work', 'use GPT-6.1 Sol when available to your "
                     "account and client'; Astra 'when a task needs the strongest capability "
                     "across steps and tools'; Luna 'Our most efficient model for focused, "
                     "high-volume tasks'. Plan credits per 1M output (learn.chatgpt.com/docs/"
                     "pricing, read 2026-10-11): Astra 1,250, GPT-6.1 Sol 250, Luna 12.5",
    "kimi-code-models": "https://www.kimi.com/code/docs/en/kimi-code/models.html (read 2026-10-16): "
                        "k3 'The most capable flagship coding model'; 'k3 (1M) consumes about "
                        "twice as much quota as k3-256k'; kimi-for-coding 'Performance close to "
                        "K3 with more efficient thinking; good at code completion and routine "
                        "development tasks'; HighSpeed about 3x quota. Moonshot's K3 launch "
                        "(as quoted by https://apidog.com/blog/kimi-k3-benchmarks/, read "
                        "2026-10-16): K3 'still trails the most powerful proprietary models'",
    "glm-plan-usage": "https://docs.z.ai/devpack/overview: credits per output token 24 "
                      "(GLM-5.3) and 8 (GLM-5.3-Flash); 5-hour and weekly credit limits",
    "claude-usage": role_setup.SOURCES["claude-usage"],
    "live-evidence": role_setup.SOURCES["live-evidence"],
}

# Per model: the plain sentence its place rests on (shown), the figures it is
# cited from (shown under the preview's Sources, with ``SOURCES``), the
# sources, and whether the evidence is provisional (vendor-reported only, or
# no accepted Haskap run).
EVIDENCE: dict[str, tuple[str, str, tuple[str, ...], bool]] = {
    "anthropic/claude-opus-5-5": (
        "the strongest of the subscription models for complex work that needs careful judgment",
        ("Artificial Analysis index 54 at high effort, the highest among subscription models; "
         "Anthropic: for complex work requiring careful judgment"),
        ("aa-index", "anthropic-5-5", "claude-usage"), False),
    "anthropic/claude-sonnet-5-5": (
        "the best at everyday coding and documents, and fast; it has made accepted Haskap builds",
        "best vendor agentic-coding result (Terminal-Bench 4.0 70.6%); accepted Haskap builds",
        ("anthropic-5-5", "claude-usage", "live-evidence", "aa-index"), False),
    "anthropic/claude-haiku-5-5": (
        "the fastest Claude, for quick mechanical work",
        "about 181 output tokens per second (Artificial Analysis), the fastest listed",
        ("aa-index", "claude-usage"), False),
    "openai/gpt-6.1-sol": (
        ("OpenAI's model for complex coding and agentic work, close to its strongest at a fifth "
         "of the plan usage; it has made accepted Haskap plans and reviews"),
        ("Artificial Analysis index 48-50; 250 plan credits per million output tokens against "
         "Astra's 1,250; accepted Haskap plans and reviews"),
        ("aa-index", "openai-models", "live-evidence"), False),
    "openai/gpt-6-astra": (
        "OpenAI's strongest model, at five times GPT-6.1 Sol's plan usage",
        "Artificial Analysis index 50-51; 1,250 plan credits per million output tokens",
        ("aa-index", "openai-models"), False),
    "openai/gpt-6-luna": (
        "OpenAI's most efficient model for focused tasks",
        "Artificial Analysis index 22 at low effort",
        ("aa-index", "openai-models"), True),
    "glm-coding/glm-5.3": (
        "strong at agentic coding by Z.ai's own comparison, with its own subscription limit",
        "Artificial Analysis index 45; Z.ai's own comparison: Terminal-Bench 2.1 88.2",
        ("aa-index", "zai-glm-5.3", "glm-plan-usage"), True),
    "glm-coding/glm-5.3-flash": (
        "the strongest light model here, at a third of GLM-5.3's plan usage",
        "Artificial Analysis index 42; 8 plan credits per output token against GLM-5.3's 24",
        ("aa-index", "glm-plan-usage"), True),
    "kimi-code/k3": (
        ("Kimi's flagship coding model, close to GLM-5.3 by the independent index and Z.ai's "
         "own comparison, with its own subscription limit"),
        "Artificial Analysis index 44 at max effort; Z.ai's own comparison: Terminal-Bench 2.1 88.3",
        ("aa-index", "kimi-code-models", "zai-glm-5.3"), True),
    "kimi/kimi-k3": (
        "Kimi's flagship, another provider for a last resort",
        "Artificial Analysis index 44 at max effort",
        ("aa-index", "kimi-code-models"), True),
}

# The order each kind of role tries models in, by tiers: the first tier is
# what is genuinely suited to the role (Primary and Backup 1 come from it when
# it has an eligible model), the later ones are fallbacks in order. A model
# not listed comes after, in catalogue order; a legacy one last.
_OPUS, _SONNET, _HAIKU = ("anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5",
                          "anthropic/claude-haiku-5-5")
_SOL, _ASTRA, _GSOL, _LUNA = ("openai/gpt-6.1-sol", "openai/gpt-6-astra", "openai/gpt-6-sol",
                              "openai/gpt-6-luna")
_GLM, _FLASH = "glm-coding/glm-5.3", "glm-coding/glm-5.3-flash"
_K3, _K3S, _KFC = "kimi-code/k3", "kimi-code/k3-256k", "kimi-code/kimi-for-coding"
_PK3, _PK27 = "kimi/kimi-k3", "kimi/kimi-k2.7-code"
ORDERS: dict[str, tuple[tuple[str, ...], ...]] = {
    # Difficult planning, architecture, review, evaluation: the strongest by
    # the independent index at the effort Haskap sends (Claude high, ChatGPT
    # medium; role_setup.REASONING). GPT-6.1 Sol before Astra: "near-Astra"
    # at a fifth of the plan credits. Kimi Code's K3 after GLM-5.3 (index 44
    # against 45).
    "deep": ((_OPUS, _SOL, _SONNET, _GLM, _K3), (_ASTRA, _PK3, _GSOL, "openai/gpt-5.6-sol"),
             (_FLASH, _K3S, _HAIKU, _KFC, _PK27, "openai/gpt-5.6-terra", _LUNA)),
    # The Task Planner conversation: as deep work, among models that read images (it sees
    # attached pictures itself; the spec profile needs vision, so GLM is never placed).
    "conversation": ((_OPUS, _SOL, _SONNET, _K3), (_ASTRA, _K3S, _PK3, _GSOL),
                     (_HAIKU, _KFC, _LUNA)),
    # Build, tests, documentation: Sonnet's agentic-coding result and
    # accepted builds, then GLM-5.3 on its own subscription; Kimi Code's K3
    # last of these (level with GLM-5.3 by Z.ai's comparison; Moonshot says it
    # still trails the strongest proprietary models).
    "code": ((_SONNET, _GLM, _OPUS, _SOL, _K3), (_GSOL, _KFC, _PK3, _ASTRA, _PK27),
             (_FLASH, _HAIKU, _LUNA)),
    # Splitting an objective: planning at ordinary demand.
    "split": ((_SOL, _GLM, _SONNET, _OPUS, _K3), (_GSOL, _PK3, _ASTRA), (_FLASH, _HAIKU, _LUNA)),
    # Scoped helpers, summaries, checks: the most efficient models that do
    # the work well, strongest first.
    "light": ((_FLASH, _HAIKU, _LUNA), (_KFC, _SONNET, _GLM, _GSOL, _PK27),
              (_SOL, "openai/gpt-5.6-luna", _PK3)),
    # Checks that look at the application (image input; the GLM Coding Plan
    # sends none): outside the builders' family first, then Claude, whose
    # vendor results on computer use and charts lead; Kimi Code's K3 (it
    # takes images, no vendor result cited) after GPT-6 Sol.
    "vision": ((_SOL, _SONNET, _OPUS), (_GSOL, _K3, _PK3, _ASTRA, _HAIKU), (_LUNA,)),
}
ROLE_ORDER: dict[str, str] = {
    "spec": "conversation", "planner": "split",
    "research": "deep", "lead-researcher": "deep", "lead-builder": "deep",
    "reviewer-security": "deep", "reviewer-architecture": "deep", "lead-reviewer": "deep",
    "evaluator": "deep",
    "builder": "code", "documentation": "code", "author": "code", "illustrator": "code",
    "test-engineer": "code",
    "builder-helper": "light", "research-helper": "light", "reviewer-helper": "light",
    "coordinator": "light", "dependency-check": "light", "risk-checker": "light",
    "escalation": "light", "browser-acceptance": "vision", "visual-inspector": "vision",
    "designer": "light",
    # Haskap's own capability agents (harness.catalog.custom.builtin_agents).
    "cad-builder": "code", "cad-reviewer": "vision", "attacker": "deep",
}
# The Task Planner's work words (schemas.RequirementsOut) a custom agent may also declare, as
# the ORDERS kind each reads as.
WORK_KINDS = {"coding": "code", "planning": "split", "reasoning": "deep", "research": "deep",
              "scientific_analysis": "deep", "documentation": "code", "ui": "vision"}
# The work words and difficulty that make an implementation seat ("code") rank by "deep" for
# one task: reasoning-heavy or scientific work, or a task the planner calls hard.
DEEP_WORK = frozenset({"reasoning", "scientific_analysis"})

FAMILY_NAMES = {"anthropic": "Claude", "openai": "OpenAI", "moonshot": "Kimi", "zai": "GLM"}
CONNECT_HINT = "the ChatGPT plan, the Claude subscription, Kimi Code or the GLM Coding Plan"
IMAGE_HINT = "the ChatGPT plan, the Claude subscription or Kimi Code"
PAID_NOTE = "paid API: used only if enabled in Settings and the run's spending is approved"


# Returns the built-in profile a profile runs as: a custom agent's base
# (agent_profiles.base_of), else the profile itself.
def base_of(profile: str) -> str:
    from harness.runtime import agent_profiles as ap

    fn = getattr(ap, "base_of", None)
    try:
        return str(fn(profile)) if fn is not None else profile
    except Exception:  # noqa: BLE001 - an unreadable custom store: ranked as itself
        return profile


# Returns the ORDERS kind a profile is ranked by: ROLE_ORDER's; for a custom agent (or one of
# Haskap's own capability agents, custom.builtin_agents) its declared work_kind (an ORDERS key or a WORK_KINDS word), else its base's; "code" when none is known.
def kind_of(profile: str) -> str:
    if profile in ROLE_ORDER:
        return ROLE_ORDER[profile]
    declared = ""
    try:
        from harness.catalog import catalog, custom

        rec = custom.builtin_agent(profile) or (getattr(catalog(), "custom", None) or {}).get(profile)
        declared = str(getattr(rec, "work_kind", "") or "")
    except Exception:  # noqa: BLE001 - an unreadable catalogue: the base decides
        declared = ""
    if declared in ORDERS:
        return declared
    if declared in WORK_KINDS:
        return WORK_KINDS[declared]
    return ROLE_ORDER.get(base_of(profile), "code")


# Returns requirements (schemas.RequirementsOut, its dict, or None) as {"work": [known words],
# "difficulty": "routine"|"hard"|"", "long_context": bool, "vision": bool}, or {} when nothing
# usable is in it. Unknown words are dropped.
def requirements_of(requirements) -> dict:
    if requirements is None:
        return {}
    if hasattr(requirements, "model_dump"):
        requirements = requirements.model_dump()
    if not isinstance(requirements, dict):
        return {}
    work = [w for w in requirements.get("work") or () if isinstance(w, str) and w in WORK_KINDS]
    diff = requirements.get("difficulty")
    out = {"work": list(dict.fromkeys(work)),
           "difficulty": diff if diff in ("routine", "hard") else "",
           "long_context": requirements.get("long_context") is True,
           "vision": requirements.get("vision") is True}
    return out if (out["work"] or out["difficulty"] or out["long_context"]
                   or out["vision"]) else {}


# Returns the ORDERS kind a profile is ranked by for one task: kind_of, except that an
# implementation seat ("code") ranks by "deep" when the task is hard or its work includes
# DEEP_WORK. Nothing else changes: helpers stay light, image roles stay on image tiers.
def kind_for(profile: str, requirements=None) -> str:
    kind = kind_of(profile)
    req = requirements_of(requirements)
    if kind == "code" and req and (req["difficulty"] == "hard" or DEEP_WORK & set(req["work"])):
        return "deep"
    return kind


# Returns the ORDERS tiers for the seat: its evidence-adjusted tiers when propose set them, else
# ORDERS of its kind (the seat's own, else kind_of its profile).
def _order(a: Seat) -> tuple[tuple[str, ...], ...]:
    return a.tiers or ORDERS[a.kind or kind_of(a.profile)]


# Returns the sort key (tier index, place in the tier, catalogue order) of an option for a
# seat; lower is better. A model in no tier gets (number of tiers, 0, catalogue order).
def _ranked_model(model: str) -> str:
    if model.startswith("openrouter/"):
        from harness.catalog import enforcement

        return enforcement.model_info(model).get("underlying") or model
    return model


def rank(o: Option, a: Seat) -> tuple[int, int, int]:
    model = _ranked_model(o.model)
    for t, tier in enumerate(_order(a)):
        if model in tier:
            return (t, tier.index(model), o.order)
    return (len(_order(a)), 0, o.order)


# Returns whether the option's model is in the first tier of the seat's order.
def suited(o: Option, a: Seat) -> bool:
    return rank(o, a)[0] == 0


# Returns the profile's demand (light, standard or deep) from DEMAND, else its base's;
# "standard" when neither is listed.
def _demand(a: Seat) -> str:
    return DEMAND.get(a.profile) or DEMAND.get(base_of(a.profile), "standard")


# Returns the options a seat may be proposed, in their given order: those
# harness.providers.eligibility.option_ok admits (available now or only at a standing usage
# limit, a supported connection, a subscription or with allow_api a paid API, every capability
# the seat needs, images where it needs vision). An option route_policy restricts, or on a
# connection turned off or disconnected, is unavailable, so it is dropped.
def eligible(options: list[Option], a: Seat, *, allow_api: bool = True) -> list[Option]:
    return [o for o in options
            if eligibility.option_ok(o, a, allow_api=allow_api, image_routes=IMAGE_ROUTES)]


# Returns the seat's side for independence: its own "writer" or "reviewer"; else "writer" for
# a CONTRIBUTING_READERS seat whose id is its profile (the profiles' own scope); else "other".
def _side(a: Seat) -> str:
    if a.side in ("writer", "reviewer"):
        return a.side
    if a.profile in CONTRIBUTING_READERS and a.id == a.profile:
        return "writer"
    return "other"


# Returns the model families of a saved chain's entries (dicts with a model); "" for a model
# whose adapter declares none.
def _families_of(chain) -> set[str]:
    from harness import providers

    return {providers.family_of(str(c.get("model"))) for c in chain
            if isinstance(c, dict) and c.get("model")}


# Returns the sort key for choosing a primary: a subscription before a paid API, no standing
# usage limit before one, for a long-context task a window of at least LONG_CONTEXT, then rank
# and the route id.
def _primary_key(o: Option, a: Seat, long_context: bool) -> tuple:
    return (o.billing != "subscription", o.limit,
            long_context and o.context < rc.LONG_CONTEXT, rank(o, a), o.route)


# Returns the best option for a primary (_primary_key) among those whose family is not in
# avoid, or None when none is left.
def _pick(pool: list[Option], a: Seat, avoid=frozenset(), *, long_context=False) -> Option | None:
    ok = [o for o in pool if o.family not in avoid]
    return min(ok, key=lambda o: _primary_key(o, a, long_context), default=None)


# Builds a seat's chain: the primary and up to MAX_BACKUPS backups.
# Inputs: pool is the seat's eligible options. exclude: families never used. b1_avoid:
#   families Backup 1 avoids when it can. late and soft_avoid: families placed after the others
#   (late is compared first). long_context prefers windows of at least LONG_CONTEXT.
# Returns: A list of Options, primary first, at most MAX_BACKUPS + 1 long.
# Legacy models (catalogue order 500 or more) are used only when the pool holds nothing else.
# When the primary is a subscription, Backup 1 is the best suited subscription option: another
# route than the primary's first, then a family outside b1_avoid, no standing limit, then rank.
# Further subscription options follow by key below. When any paid API option is eligible, one
# position is kept for it, and paid options fill whatever positions the subscriptions leave,
# families outside soft_avoid, late and the chain's own first, then no standing limit and rank.
# A paid primary skips the Backup 1 step.
def _chain(a: Seat, primary: Option, pool: list[Option], *, b1_avoid=frozenset(),
           soft_avoid=frozenset(), exclude=frozenset(), late=frozenset(),
           long_context=False) -> list[Option]:
    pool = [o for o in pool if o.key != primary.key and o.family not in exclude]
    # A legacy model only when nothing current is left.
    pool = [o for o in pool if o.order < 500] or pool
    out = [primary]

    # Returns whether the chain built so far already has an entry on the option's quota
    # account (eligibility.account_of: one per subscription, so a second model on the same
    # subscription is no new quota).
    def used_route(o: Option) -> bool:
        return any((o.account or o.route) == (x.account or x.route) for x in out)

    # Returns the sort key for the next subscription backup: an account not in the chain yet,
    # not a late family, not a soft_avoid family, no standing limit, an account whose last usage
    # reading is not nearly used up (unknown is neutral), a model not in the chain yet, a long
    # enough window when needed, then rank and the route id.
    def key(o: Option) -> tuple:
        return (used_route(o), o.family in late, o.family in soft_avoid, o.limit, o.tight,
                any(o.model == x.model for x in out),
                long_context and o.context < rc.LONG_CONTEXT, rank(o, a), o.route)

    subs = [o for o in pool if o.billing == "subscription"]
    paid = [o for o in pool if o.billing != "subscription"]
    if primary.billing == "subscription":
        b1 = [o for o in subs if suited(o, a)]
        first = min(b1, key=lambda o: (used_route(o), o.family in b1_avoid, o.limit,
                                       rank(o, a), o.route), default=None)
        if first is not None:
            out.append(first)
            subs.remove(first)
    room = MAX_BACKUPS + 1 - len(out) - (1 if paid else 0)
    while subs and room > 0:
        nxt = min(subs, key=key)
        out.append(nxt)
        subs.remove(nxt)
        room -= 1
    fams = {x.family for x in out}
    while paid and len(out) < MAX_BACKUPS + 1:
        # A family not in the chain yet first, so a provider-wide outage still
        # leaves one.
        nxt = min(paid, key=lambda o: (o.family in soft_avoid or o.family in late,
                                       o.family in fams, o.limit, rank(o, a), o.route))
        out.append(nxt)
        paid.remove(nxt)
    return out


# Returns a family's display name (FAMILY_NAMES), the id itself when unlisted, "unknown" for "".
def _family(f: str) -> str:
    return FAMILY_NAMES.get(f, f or "unknown")


# Returns the families' display names as "A" or "A, B and C"; "" for none.
def _names(fams) -> str:
    out = [_family(f) for f in fams]
    return out[0] if len(out) == 1 else ", ".join(out[:-1]) + " and " + out[-1] if out else ""


# Returns the families as model families, "A models" or "A, B and C models" ("OpenAI models",
# never "OpenAI", which reads as the OpenAI API connection); "" for none.
def _family_models(fams) -> str:
    names = _names(fams)
    return f"{names} models" if names else ""


# Returns the names of the supported subscription connections whose family is not in fams, as
# "X" or "one of X, Y or Z", or "a subscription of another model family" when there is none.
# Reads the adapter registry, not what is connected.
def _others(fams) -> str:
    from harness import providers

    names = []
    for a in providers.registry().values():
        if a.route != providers.SUBSCRIPTION or a.id in rc.NEVER_ROUTES or a.unsupported:
            continue
        fam = a.family
        if fam and fam not in fams and a.name not in names:
            names.append(a.name)
    if not names:
        return "a subscription of another model family"
    return ("one of " + ", ".join(names[:-1]) + " or " + names[-1]) if len(names) > 1 else names[0]


# Returns an option's label "<model name> · <connection name>".
def _label(o: Option) -> str:
    return f"{_model(o)} · {o.route_name or o.route}"


# Returns an option's model name (catalogue name, else the id after "/") without a trailing
# " (Kimi Code)" or " (Coding Plan)".
def _model(o: Option) -> str:
    name = o.name or o.model.split("/", 1)[-1]
    return re.sub(r"\s*\((Kimi Code|Coding Plan)\)$", "", name)


WORK = {"spec": "planning the task", "research": "research", "lead-researcher": "leading research",
        "lead-builder": "architecture and integration", "reviewer-security": "security review",
        "reviewer-architecture": "design review", "lead-reviewer": "leading review",
        "evaluator": "independent evaluation",
        "builder": "implementation", "test-engineer": "tests", "planner": "splitting objectives",
        "documentation": "documentation", "author": "research writing", "illustrator": "illustration",
        "coordinator": "summaries", "browser-acceptance": "browser checks",
        "visual-inspector": "visual inspection",
        "designer": "designing workflows",
        "builder-helper": "a helper's part",
        "research-helper": "a helper's question", "reviewer-helper": "a helper's review part",
        "dependency-check": "dependency checks", "escalation": "short explanations"}


# Returns the EVIDENCE of an option's model for a seat: (sentence, cited figures, source keys,
# provisional). A model outside the seat's first tier gets "the best eligible model left for
# this role" before the sentence and is provisional; a model without evidence gives
# ("", "", (), True) before that rule.
def _why(o: Option, a: Seat) -> tuple[str, str, tuple[str, ...], bool]:
    line, cited, srcs, prov = EVIDENCE.get(_ranked_model(o.model), ("", "", (), True))
    if not suited(o, a):
        line = "the best eligible model left for this role" + (f" ({line})" if line else "")
        prov = True
    return line, cited, srcs, prov


# Describes each position of a proposed chain.
# Inputs: a, when given, is the seat (for each position's reason); store and cls select the
#   local evidence shown as confidence (model_evidence.stats; store None shows none).
# Returns: One dict per entry: route, model, label, billing, shared_with (the index of the
#   first earlier position on the same subscription account, else None), note (PAID_NOTE for
#   a paid API, the shared usage limit, or "subscription"), account (eligibility.account_of),
#   reason (one plain sentence: why this model here) and confidence ({"n", "accepted" (the
#   results that went well), "label": "none"|"low"|"medium", "line"}). Two models on one
#   subscription share its usage limit, so they are not independent capacity.
def positions(chain: list[Option], a: Seat | None = None, *, store: dict | None = None,
              cls: str | None = None) -> list[dict]:
    from harness.providers import model_evidence

    out = []
    kind = (a.kind or kind_of(a.profile)) if a is not None else ""
    for i, o in enumerate(chain):
        acct = o.account or o.route
        shared = next((j for j in range(i) if (chain[j].account or chain[j].route) == acct
                       and o.billing == "subscription"), None)
        note = PAID_NOTE if o.billing != "subscription" else (
            f"shares {o.route_name or o.route}'s usage limit with "
            + ("the primary" if shared == 0 else f"backup {shared}") if shared is not None
            else "subscription")
        st = (model_evidence.stats(o.route, o.model, kind, cls, store=store)
              if store is not None and kind else {"n": 0, "good": 0, "confidence": "none",
                                                   "line": ""})
        out.append({"route": o.route, "model": o.model, "label": _label(o), "billing": o.billing,
                    "shared_with": shared, "note": note, "account": acct,
                    "reason": _position_reason(i, o, chain, a, shared),
                    "confidence": {"n": st["n"], "accepted": st["good"],
                                   "label": st["confidence"], "line": st["line"]}})
    return out


# Returns the one sentence a position's reason says: for the primary and Backup 1 the model's
# EVIDENCE sentence for the seat (_why); for a later position why it adds resilience (another
# account, or the same account as an earlier position, which covers a model failure only); for
# a paid API the last-resort rule.
def _position_reason(i: int, o: Option, chain: list[Option], a: Seat | None,
                     shared: int | None) -> str:
    if o.billing != "subscription":
        return ("Paid API, a last resort: used only if it is turned on in Model providers and the "
                "run's API spending is approved.")
    if a is not None and i < 2:
        line = _why(o, a)[0]
        return (line[:1].upper() + line[1:] + ".") if line else ""
    if shared is not None:
        return (f"Same {o.route_name or o.route} account as "
                + ("the primary" if shared == 0 else f"backup {shared}")
                + ": it covers a model failure, not a used-up plan.")
    return (f"Another account ({o.route_name or o.route}): it still works when the accounts "
            "before it are at their usage limits.")


# Explains why a seat's Primary and Backup 1 are what they are.
# Inputs: chain is non-empty; w and r are the writers' and reviewers' primary families.
# Returns: (text, evidence). The text names the primary and Backup 1 with their EVIDENCE
#   sentences, says when Backup 1 shares the primary's subscription, names the reviewers'
#   families for a writer or the writers' for a reviewer, and says an image role's
#   connections send images. evidence holds both sentences, cited figures, provisional flags
#   and source keys; the later positions are described by positions.
def _reason(a: Seat, chain: list[Option], w: list[str], r: list[str]) -> tuple[str, dict]:
    work = WORK.get(a.profile, "this role")
    p = chain[0]
    # The reason is plain words; the figures each line is cited from, and
    # whether it is provisional, go with its sources (the preview's Sources).
    pw, pc, ps, pp = _why(p, a)
    text = (f"For {work}: {_model(p)} on {p.route_name or p.route}"
            + (f", {pw}" if pw else "") + ".")
    ev = {"primary": pw, "backup1": "", "primary_model": _model(p), "primary_cited": pc,
          "backup1_model": "", "backup1_cited": "", "provisional": pp,
          "primary_provisional": pp, "backup1_provisional": False, "sources": list(ps)}
    if len(chain) > 1:
        b = chain[1]
        bw, bc, bs, bp = _why(b, a)
        same = b.route == p.route and b.billing == "subscription"
        text += (f" Backup 1 {_model(b)}" + (f": {bw}" if bw else "")
                 + ("; the same subscription, so it covers a model failure, not a used-up plan."
                    if same else "."))
        ev.update(backup1=bw, backup1_model=_model(b), backup1_cited=bc, provisional=pp or bp,
                  backup1_provisional=bp, sources=list(dict.fromkeys((*ps, *bs))))
    side = _side(a)
    if side == "writer" and r:
        text += f" Reviewers begin on {_family_models(r)}."
    elif side == "reviewer" and w:
        text += f" Begins outside every builder's and helper's family ({_family_models(w)})."
    if "vision" in a.needs:
        text += " Its connections send images."
    return text, ev


# Computes the recommended setup for a set of seats.
# Inputs: options maps profile id to its Options (recommend.option_list). aux: paid auxiliary
#   routes (recommend.aux_routes). needs: "long_context" prefers long windows. allow_api False
#   leaves paid API routes out. api_would: seat id to whether a paid API could fill it, only
#   for gap wording (computed from options when None). kept: profiles whose saved chain stays;
#   their saved primary families steer the others.
# Returns: {"agents", "gaps", "limits", "aux", "families", "spread", "exclude_api",
#   "allow_api", "subscription_only"}. Each agent row holds the current and proposed chains
#   (proposed None when nothing suits), labels, billing, positions, reason, evidence, the
#   reasoning settings and sources, and "changed" when the proposal differs from the saved
#   chain. A kept seat still gets a proposal; plan decides it is not written.
# Order of choice: the writers' primaries (builder, Lead Builder, Documentation, then the
# helpers and readers), each in a family the writers already use or one that still leaves every
# unkept reviewer a model outside them; then reviewers and the Evaluator outside every writer
# primary family (none, and a gap, when impossible); then the rest, Research outside the
# Evaluator's family when it can. Chains come from _chain with those families as constraints.
# Reads no records and sends nothing.
# requirements (requirements_of) choose the ORDERS kind each seat is ranked by (kind_for) and add
# long_context; evidence (a model_evidence store) reorders within a tier only (nudge, for the
# requirements' difficulty, else "hard" for deep and conversation kinds and "routine" for the
# others). Neither is given: the tiers alone decide.
def propose(agents: list[Seat], options: dict[str, list[Option]], *, aux=(), needs=(),
            allow_api: bool = True, api_would=None, kept=frozenset(), requirements=None,
            evidence: dict | None = None) -> dict[str, Any]:
    import dataclasses

    from harness.providers import model_evidence

    req = requirements_of(requirements)
    if req.get("long_context"):
        needs = (*tuple(needs or ()), "long_context")
    classes: dict[str, str | None] = {}
    seated = []
    for a in agents:
        kind = a.kind or (kind_for(a.profile, req) if req else kind_of(a.profile))
        cls = req.get("difficulty") or ("hard" if kind in ("deep", "conversation")
                                        else "routine")
        classes[a.id] = cls
        tiers = (model_evidence.nudge(ORDERS[kind], kind, cls, store=evidence)
                 if evidence else ())
        seated.append(dataclasses.replace(a, kind=kind, tiers=tiers if tiers != ORDERS[kind]
                                          else ()))
    agents = seated
    long_context = "long_context" in (needs or ())
    opts = {a.id: eligible(options.get(a.profile, []), a, allow_api=allow_api) for a in agents}
    if api_would is None:
        api_would = {a.id: any(o.available and o.billing == "api" and o.route not in rc.NEVER_ROUTES
                               and rc._suits(o, a) for o in options.get(a.profile, []))
                     for a in agents}
    fixed = {a.id for a in agents if a.profile in kept and a.current}
    side = {a.id: _side(a) for a in agents}
    writers = [a for a in agents if side[a.id] == "writer"]
    reviewers = [a for a in agents if side[a.id] == "reviewer"]
    judged = {a.id for a in rc.judged_seats(agents, lambda a: side[a.id] == "writer")}

    prim: dict[str, Option | None] = {}
    left_out: dict[str, list[str]] = {}

    # Returns the families the seats in group begin on: a kept seat's saved primary family, else
    # the family of the primary chosen for it so far.
    def fam(group) -> set[str]:
        out: set[str] = set()
        for a in group:
            if a.id in fixed:
                out |= _families_of(a.current[:1])
            elif prim.get(a.id) is not None:
                out.add(prim[a.id].family)
        return out

    # 1. The writers' primaries: the builders and Documentation first (outside
    # a kept reviewer's family when they can be); then the families the
    # reviewers would begin on outside theirs are held for review, and the
    # helpers and readers begin outside those when they can, so a helper's
    # light model never takes the reviewers' only family.
    # Returns whether every unkept reviewer with options still has one outside fams, counting only
    # its subscription options when it has any (a paid API is no review capacity to plan on).
    def leaves_review(fams: set[str]) -> bool:
        # Returns whether reviewer r_ has an option outside fams (subscriptions only,
        # when it has any).
        def ok(r_: Seat) -> bool:
            pool = [o for o in opts[r_.id] if o.billing == "subscription"] or opts[r_.id]
            return any(o.family not in fams for o in pool)
        return all(ok(r_) for r_ in reviewers if opts[r_.id] and r_.id not in fixed)

    # Returns a writer's primary: from its options in a family the writers already begin on, or in
    # a new one that still leaves review possible (leaves_review), outside avoid when it can; else
    # the best of that pool; else the best of all its options. None when it has none.
    def first(a: Seat, avoid) -> Option | None:
        now = fam(writers)
        pool = [o for o in opts[a.id] if o.family in now or leaves_review(now | {o.family})]
        return (_pick(pool, a, avoid, long_context=long_context)
                or _pick(pool, a, long_context=long_context)
                or _pick(opts[a.id], a, long_context=long_context))

    held_r = fam([a for a in reviewers if a.id in fixed])
    by_core = sorted(writers, key=lambda a: (a.profile not in CORE_WRITERS,
                                             CORE_WRITERS.index(a.profile)
                                             if a.profile in CORE_WRITERS else 0))
    for a in by_core:
        if a.profile in CORE_WRITERS:
            prim[a.id] = first(a, held_r)
    core = fam([a for a in writers if a.profile in CORE_WRITERS])
    held_r |= {o.family for a in reviewers if a.id not in fixed and a.profile in MAIN_REVIEWERS
               and (o := _pick(opts[a.id], a, core, long_context=long_context))}
    for a in by_core:
        if a.profile not in CORE_WRITERS:
            prim[a.id] = first(a, held_r)
    w = sorted(fam(writers))
    # 2. Reviewers and the Evaluator: outside every writer's primary family
    # (the Evaluator also outside a kept Research's), or none (a gap).
    held_j = fam([a for a in agents if a.id in judged and a.id in fixed])
    for a in reviewers:
        avoid = set(w) | (held_j if a.profile == rc.EVALUATOR else set())
        prim[a.id] = _pick(opts[a.id], a, avoid, long_context=long_context)
    r = sorted(fam(reviewers))
    evaluator_f = fam([a for a in reviewers if a.profile == rc.EVALUATOR])
    # 3. The rest; Research (judged by the Evaluator) outside its family.
    for a in agents:
        if a.id in prim:
            continue
        got = _pick(opts[a.id], a, long_context=long_context)
        if a.id in judged and evaluator_f:
            outside = _pick(opts[a.id], a, evaluator_f, long_context=long_context)
            if outside is not None and got is not None and outside.key != got.key:
                left_out[a.id] = sorted(evaluator_f)
            got = outside or got
        prim[a.id] = got

    chosen: dict[str, list[Option] | None] = {}
    for a in agents:
        p = prim.get(a.id)
        if p is None:
            chosen[a.id] = None
            continue
        kw: dict[str, Any] = {"long_context": long_context}
        if side[a.id] == "writer":
            # Never the reviewers' family: no writer's fallback can leave a
            # reviewer without an independent model. A reader that serves a
            # Lead Reviewer too may hold it last.
            if a.profile in DUAL_READERS:
                kw["late"] = frozenset(r)
            else:
                kw["exclude"] = frozenset(r) - {p.family}
        elif side[a.id] == "reviewer":
            kw["b1_avoid"] = frozenset(core)
            kw["soft_avoid"] = frozenset(w)
        elif a.id in judged:
            kw["b1_avoid"] = kw["soft_avoid"] = frozenset(evaluator_f)
        chosen[a.id] = _chain(a, p, opts[a.id], **kw)

    gaps: list[str] = []
    why: dict[str, str] = {}
    missing = [a for a in agents if chosen.get(a.id) is None]
    if agents and not any(opts.values()):
        connection = "model connection" if allow_api else "subscription"
        gaps.append(f"No {connection} is connected: connect {CONNECT_HINT} in Model providers; "
                    "every agent keeps its current choice.")
        for a in agents:
            why[a.id] = f"No {connection} is connected; its current choice is kept."
        missing = []
    vision = [a for a in missing if "vision" in a.needs and not opts[a.id]]
    if vision:
        without = " without API connections" if not allow_api and any(
            api_would.get(a.id) for a in vision) else ""
        connection = "connection" if allow_api else "subscription"
        gaps.append(f"No {connection} that sends images to a model is connected{without}: "
                    f"connect {IMAGE_HINT} for {rc._who(vision)} (no model that reads images "
                    "is usable).")
        for a in vision:
            why[a.id] = "No connection that sends images is usable; its current choice is kept."
    rev = [a for a in missing if side[a.id] == "reviewer" and a not in vision and opts[a.id]]
    if rev:
        fams = sorted({o.family for a in agents for o in opts[a.id]})
        api = not allow_api and any(api_would.get(a.id) for a in rev) and any(
            o.family not in fams for a in rev for o in options.get(a.profile, [])
            if o.available and o.billing == "api" and o.route not in rc.NEVER_ROUTES)
        gaps.append(f"No independent reviewer{' without API connections' if api else ''}: every "
                    f"usable model is one of the builders' {_family_models(fams)}. Connect "
                    f"{_others(fams)} for reviews; reviewers keep their current choice.")
        for a in rev:
            why[a.id] = "No model outside the builders' family is usable; its current choice is kept."
    other = [a for a in missing if a not in vision and a not in rev]
    if other:
        gaps.append(f"No usable connection can run {rc._who(other)}: connect {CONNECT_HINT} "
                    "in Model providers.")
        for a in other:
            why[a.id] = "No usable connection can run it; its current choice is kept."
    if long_context:
        short = [a for a in agents if chosen.get(a.id) and chosen[a.id][0].context < rc.LONG_CONTEXT]
        if short:
            gaps.append(f"No model with a long context window suits {rc._who(short)}.")
    restricted = sorted({o.route_name or o.route for a in agents
                         for o in options.get(a.profile, []) if o.kind == "restricted"})
    for name in restricted:
        gaps.append(f"{name} is used only where its provider's terms allow it, and it is "
                    "never replaced by the same provider's paid API.")

    aux_out = []
    for x in aux:
        if x.billing != "subscription" and allow_api and x.kind == "web_search":
            # Paid web search with API routes allowed: the line says it can be
            # selected for one run; no default setup turns it on.
            aux_out.append({"kind": x.kind, "route": x.route, "name": x.name, "included": True,
                            "line": rc.search_aux_line(x, excluded=False)[0]})
            continue
        if x.billing == "subscription":
            aux_out.append({"kind": x.kind, "route": x.route, "name": x.name, "included": True,
                            "line": ""})
            continue
        line, gap = (rc.search_aux_line(x, excluded=True) if x.kind == "web_search"
                     else (f"{x.name} is left out: it is a paid API route.", True))
        if gap:
            gaps.append(line)
        aux_out.append({"kind": x.kind, "route": x.route, "name": x.name, "included": False,
                        "line": line})

    out_agents = []
    for a in agents:
        cur = [{"route": str(c.get("route") or ""), "model": str(c.get("model") or "")}
               for c in a.current if isinstance(c, dict) and c.get("model")]
        chain = chosen.get(a.id) or []
        prop = [o.entry() for o in chain] if chain else None
        reason, ev = _reason(a, chain, w if r else [], r) if chain else (why.get(a.id, ""), {})
        if chain and left_out.get(a.id):
            reason += (f" Not on {_family_models(left_out[a.id])}, so the Evaluator, which judges its "
                       "work, begins on another family.")
        if prop and cur and prop[0] == cur[0] and prop != cur:
            reason = "Keeps its model; its backups change. " + reason
        known = {o.key: o for o in options.get(a.profile, [])}
        cur_opts = [known.get((c["route"], c["model"])) for c in cur]
        out_agents.append({
            "id": a.id, "profile": a.profile, "name": a.name, "parent": a.parent,
            "current": cur, "proposed": prop, "demand": _demand(a), "kind": a.kind,
            "proposed_labels": [_label(o) for o in chain],
            "billing": [o.billing for o in chain],
            "positions": positions(chain, a, store=evidence, cls=classes.get(a.id)),
            "evidence": ev,
            "current_labels": [_label(o) if o else c["model"] for o, c in zip(cur_opts, cur,
                                                                                 strict=True)],
            "current_billing": [o.billing if o else "" for o in cur_opts],
            "current_unavailable": [("" if o is None or o.available else (o.reason or "Unavailable"))
                                    for o in cur_opts],
            "changed": prop is not None and prop != cur, "reason": reason,
            # The role's reasoning setting as each proposed entry would be
            # sent it (``role_setup.effort_for``: None where the route takes
            # none), and why the role has this demand, with its sources.
            "reasoning": [role_setup.effort_for(_tiered(a.profile), o.route, o.model)
                          for o in chain],
            "reasoning_words": (role_setup.effort_words(_tiered(a.profile), chain[0].route,
                                                        chain[0].model) if chain else ""),
            "rationale": role_setup.tier(_tiered(a.profile)).why,
            "sources": list(dict.fromkeys((*role_setup.tier(_tiered(a.profile)).sources,
                                           "claude-effort-api", "chatgpt-selection")))})
    spread: dict[str, int] = {}
    for c in chosen.values():
        if c:
            spread[c[0].route] = spread.get(c[0].route, 0) + 1
    # One line per connection placed after the others for a standing usage limit.
    limits = rc.limit_lines(opts)
    return {"agents": out_agents, "gaps": [*gaps, *limits], "limits": limits, "aux": aux_out,
            "families": {"writers": w if r else [], "reviewers": r},
            "spread": spread, "exclude_api": not allow_api, "allow_api": bool(allow_api),
            "subscription_only": not allow_api}


# Returns the profile role_setup's tables are read for: the profile when it has a TIERS entry,
# else its base (a custom agent runs as its base).
def _tiered(profile: str) -> str:
    return profile if profile in role_setup.TIERS else base_of(profile)


# ------------------------------------------------------------------ local records


# Returns one Seat per agent profile (agent_profiles.PROFILES) with its side, needs and saved
# chain. A custom agent takes its base's side. saved maps profile id to Config; None reads
# agent_profiles.saved().
def profile_seats(saved: dict | None = None) -> list[Seat]:
    from harness.runtime import agent_profiles as ap

    saved = ap.saved() if saved is None else saved
    return [Seat(id=p.id, profile=p.id, name=p.name,
                 side=rc.side_of(p.id if p.id in ROLE_ORDER else base_of(p.id)), needs=p.needs,
                 current=tuple(saved[p.id].chain()) if p.id in saved else ())
            for p in ap.PROFILES]


# Computes the recommended setup for every agent profile, from local records only.
# Inputs: rts is the connection routes map (None: accounts.routes()); saved as in
#   profile_seats; kept, allow_api and needs as in propose; evidence True reads the local
#   model evidence (model_evidence.load), False leaves it out, a dict is used as the store.
# Returns: propose's result. Paid web search is considered (recommend.aux_routes) when any
#   profile has the research engine role (rnd_compare).
def for_profiles(rts=None, saved: dict | None = None, kept=frozenset(), *,
                 allow_api: bool = True, needs=(), evidence=True) -> dict:
    from harness.providers import accounts, model_evidence
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    seats = profile_seats(saved)
    options = {p.id: rc.option_list(p.id, rts) for p in ap.PROFILES}
    research = any(p.role == "rnd_compare" for p in ap.PROFILES)
    store = (model_evidence.load() if evidence is True else evidence
             if isinstance(evidence, dict) else None)
    return propose(seats, options, aux=rc.aux_routes(rts, research), kept=kept,
                   allow_api=allow_api, needs=needs, evidence=store)


# Suggests, for one run, a better suited chain for each seat whose kind this task changes
# (kind_for differs from kind_of) and whose saved chain would run on a model outside the first
# tier of that kind. A seat the task does not change keeps its saved chain without a word: the
# person's saved order is theirs (the Agent profiles page recommends in general). Run-only:
# nothing is written, no profile, switch or authorization changes.
# Inputs: seats [{"id", "profile", "chain": [{"route", "model"}]}] (the run's agents); requirements
#   as requirements_of reads them; rts the routes map (None: accounts.routes()); allow_api True
#   only when the run's API spending is approved (paid entries then come last).
# Returns: {agent id: {"chain": [{"route", "model"}], "why", "kind"}} for those seats only; {} with
#   no requirements. A seat whose saved chain has no eligible entry gets none (its unavailability
#   is said where it is shown); every suggested entry passes eligibility.entry for a run.
def suggest_for_run(seats, requirements, rts=None, *, allow_api: bool = False) -> dict:
    from harness.providers import accounts, model_evidence
    from harness.runtime import agent_profiles as ap

    req = requirements_of(requirements)
    if not req:
        return {}
    rts = rts if rts is not None else accounts.routes()
    usd = 1.0 if allow_api else 0.0
    rows, target = [], set()
    for x in seats or ():
        if not isinstance(x, dict) or not x.get("id") or x.get("profile") not in ap.BY_ID:
            continue
        pid = str(x["profile"])
        chain = [{"route": str(c.get("route") or ""), "model": str(c.get("model") or "")}
                 for c in x.get("chain") or () if isinstance(c, dict) and c.get("model")]
        kind = kind_for(pid, req)
        changed = kind != kind_of(pid)
        seat = Seat(id=str(x["id"]), profile=pid, name=ap.BY_ID[pid].name,
                    side=rc.side_of(pid if pid in ROLE_ORDER else base_of(pid)),
                    needs=ap.BY_ID[pid].needs, current=tuple(chain), kind=kind)
        rows.append(seat)
        now = next((c for i, c in enumerate(chain) if eligibility.entry(
            c, profile=pid, rts=rts, where="setup", approved_usd=usd, position=i)["eligible"]),
            None)
        if changed and now is not None and now["model"] not in ORDERS[kind][0]:
            target.add(seat.id)
    if not target:
        return {}
    options = {p: rc.option_list(p, rts) for p in {a.profile for a in rows}}
    out = propose(rows, options, kept={a.profile for a in rows if a.id not in target},
                  allow_api=allow_api, requirements=req, evidence=model_evidence.load())
    got: dict = {}
    for a, row in zip(rows, out["agents"], strict=True):
        prop = row["proposed"]
        if a.id not in target or not prop or prop[0]["model"] not in ORDERS[a.kind][0]:
            continue
        prop = [c for i, c in enumerate(prop) if eligibility.entry(
            c, profile=a.profile, rts=rts, where="setup", approved_usd=usd, position=i)["eligible"]]
        if not prop or prop[0]["model"] not in ORDERS[a.kind][0]:
            continue
        got[a.id] = {"chain": prop, "kind": a.kind, "why": _suggest_why(a, row, req)}
    return got


# The words a task's requirements are said in (suggest_for_run's why).
REQ_WORDS = {"reasoning": "careful reasoning", "scientific_analysis": "scientific analysis",
             "research": "research", "coding": "coding", "planning": "planning",
             "documentation": "documentation", "ui": "work on screens"}


# Returns suggest_for_run's one line: what the task asks and the suggested primary with why.
def _suggest_why(a: Seat, row: dict, req: dict) -> str:
    asks = [REQ_WORDS[w] for w in req["work"] if w in DEEP_WORK] or (
        ["hard work"] if req["difficulty"] == "hard" else [REQ_WORDS[w] for w in req["work"]])
    head = (row.get("proposed_labels") or [""])[0]
    line = (row.get("evidence") or {}).get("primary") or ""
    return (f"This task needs {' and '.join(asks) or 'other work'}: {head}"
            + (f", {line}" if line else "") + ".")


# Returns the proposal as text lines: per agent with a proposal "Name: primary; then backups.
#   Reasoning: <setting>. <action words; now: current labels>. <reason>" (paid API positions
#   marked), else "Name: unchanged. <reason>"; then one "Note: <gap>" line per gap.
# The action part appears only when plan added "action"; the current labels only for keep,
# unknown, replace and update.
def mapping_lines(out: dict) -> list[str]:
    lines = []
    for a in out["agents"]:
        if a["proposed"]:
            labels = [x["label"] + (" (paid API, used only if enabled and approved)"
                                    if x["billing"] == "api" else "")
                      for x in a.get("positions") or ()] or a["proposed_labels"]
            text = f"{a['name']}: {labels[0]}"
            if labels[1:]:
                text += "; then " + ", ".join(labels[1:])
            if a.get("reasoning_words"):
                text += f". Reasoning: {a['reasoning_words']}"
            if a.get("action"):
                act = a["action_words"]
                if a["action"] in ("keep", "unknown", "replace", "update") and a.get("current_labels"):
                    act += "; now: " + ", ".join(a["current_labels"])
                text += f". {act}"
            lines.append(f"{text}. {a['reason']}")
        else:
            lines.append(f"{a['name']}: unchanged. {a['reason']}")
    lines += [f"Note: {g}" for g in out["gaps"]]
    return lines


# ------------------------------------------------------------------ apply, back up, restore

BACKUP_DIR = "agent-profiles-backups"
_NAME = re.compile(r"^agent-profiles-\d{8}-\d{6}(-\d+)?\.json$")


# Returns Haskap's config directory (harness.paths.config_dir).
def _config() -> Path:
    from harness.paths import config_dir

    return config_dir()


# Returns the backup directory, creating it if missing and setting its mode to 0700.
# Errors: OSError from mkdir or chmod.
def _backup_dir() -> Path:
    d = _config() / BACKUP_DIR
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns the path of this module's state file, profile-defaults.json in the config directory.
def _state_path() -> Path:
    return _config() / "profile-defaults.json"


# Writes data as JSON to path atomically: a 0600 temporary file in the same directory, fsynced,
# then os.replace. Creates the parent directory if missing.
# Errors: Re-raises any failure (OSError, TypeError for data JSON cannot encode) after removing
#   the temporary file.
def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# The state file's keys and the JSON type each must have: seen (usable subscription route ids
# when last looked), a list of strings; auto
# (profile -> {"chain", "saved_at"} an automatic fill wrote), recommended (the same for Apply)
# and owner (profile -> the saved_at of the person's own save), objects; events and applied,
# lists of objects.
_STATE_LISTS = ("seen",)
_STATE_MAPS = ("auto", "recommended", "owner")
_STATE_ROWS = ("events", "applied")


# Returns this module's state file as a dict; {} when it is missing, unreadable, not UTF-8 JSON
# or not an object. Each _STATE_* key whose value has the wrong type is left out (it reads as
# never recorded), and so are the items of a list that have the wrong type. Other keys are kept.
# Nothing is written here.
def state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for k in _STATE_LISTS + _STATE_MAPS + _STATE_ROWS:
        v = data.get(k)
        if k not in data:
            continue
        if k in _STATE_MAPS:
            ok = isinstance(v, dict)
        else:
            ok = isinstance(v, list)
            if ok:
                data[k] = [x for x in v if isinstance(x, str if k in _STATE_LISTS else dict)]
        if not ok:
            del data[k]
    return data


# Returns: v as a float when it is a finite JSON number (not a bool), the form every time stamp
#   here is written in; else None. Two stamps are equal only when both are numbers, so a
#   damaged stamp never matches (the profile then reads as kept, never as Haskap's to replace).
def _stamp(v) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


# Returns: Whether the saved_at of raw[pid] (an entry of the profiles file) and stamp are the
#   same number; False when either is missing or not a number.
def _same_stamp(raw: dict, pid: str, stamp) -> bool:
    row = raw.get(pid)
    mine = _stamp(row.get("saved_at")) if isinstance(row, dict) else None
    return mine is not None and mine == _stamp(stamp)


# Keeps only the last 20 entries of events and applied (in data itself), then writes the state
# file. Errors: through _write_json.
def _save_state(data: dict) -> None:
    for k in ("events", "applied"):
        if isinstance(data.get(k), list):
            data[k] = data[k][-20:]
    _write_json(_state_path(), data)


# Returns a copy of the profiles file's "profiles" mapping ({} when the file is missing or
# unreadable).
def _profiles_raw() -> dict:
    from harness.runtime import agent_profiles as ap

    return ap.profiles_raw()


# Returns a saved profile entry's chain, primary then backups, each normalised
# (agent_profiles.normalise) and invalid ones dropped; [] for an entry that is not a dict.
def _chain_of(raw: dict | None) -> list[dict]:
    from harness.runtime import agent_profiles as ap

    if not isinstance(raw, dict):
        return []
    listed = raw.get("backups") if isinstance(raw.get("backups"), list) else []
    return [x for x in (ap.normalise(raw.get("primary")),
                        *(ap.normalise(b) for b in listed)) if x]


# Writes a backup of profiles as agent-profiles-<local time>.json (with a "-<n>" suffix on a
# name clash), with the reason and the changes made after it.
# Returns: The backup's file name.
# Errors: OSError through _backup_dir and _write_json.
# Side effects: Creates the backup directory (0700); the file is 0600.
def _write_backup(profiles: dict, *, reason: str, changes: list[dict]) -> str:
    d = _backup_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name, n = f"agent-profiles-{stamp}.json", 1
    while (d / name).exists():
        name, n = f"agent-profiles-{stamp}-{n}.json", n + 1
    _write_json(d / name, {"version": 1, "taken_at": time.time(), "reason": reason,
                           "profiles": profiles, "changes": changes})
    return name


# Lists the readable backups, newest first.
# Returns: One {"name", "taken_at", "reason", "changed", "profiles"} per file whose name
#   matches _NAME and that holds a JSON object with a "profiles" object; changed and profiles
#   are counts. Other files are skipped; [] when the directory is missing. A taken_at that is
#   not a number reads as the file's modification time; changes that are not a list count 0.
def backups() -> list[dict]:
    d = _config() / BACKUP_DIR
    out = []
    for p in sorted(d.glob("agent-profiles-*.json"), reverse=True) if d.is_dir() else []:
        if not _NAME.match(p.name):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            continue
        taken = _stamp(data.get("taken_at"))
        out.append({"name": p.name, "taken_at": taken if taken else p.stat().st_mtime,
                    "reason": str(data.get("reason") or ""),
                    "changed": len(data["changes"]) if isinstance(data.get("changes"), list) else 0,
                    "profiles": len(data["profiles"])})
    out.sort(key=lambda b: (b["taken_at"], b["name"]), reverse=True)
    return out


REASON_WORDS = {"apply-defaults": "Before the recommended setup was applied",
                "restore": "Before an earlier backup was restored"}


# Raised by restore for a backup that cannot be restored; its message says why and is shown as
# it is.
class RestoreError(ValueError):
    pass


# Raised by apply when what it would change no longer matches the preview's digest; nothing is
# written.
class PreviewChanged(ValueError):
    pass


# What Apply does to each profile (``plan``), in the words the preview uses.
ACTIONS = {"fill": "Fills an empty profile",
           "update": "Updates the earlier recommended setup",
           "replace": "Replaces your own choice, as you asked",
           "keep": "Keeps your own choice",
           # Saved, with no record of who chose it: kept unless ticked.
           "unknown": "No record of who chose this; kept unless you tick it",
           "same": "Already matches",
           # A change the person unticked in the preview: left as it is.
           "skip": "Left as it is, as you chose",
           "none": "No connected subscription suits it; kept as it is"}


# Returns profile -> {"chain", "saved_at"} for what the recommended setup or an automatic fill
# wrote there: the state's "recommended" marks, then "auto" over them. A state without them
# marks nothing, so its profiles read as having no record of who chose them.
def _marks(st: dict) -> dict[str, dict]:
    marks = {k: v for k, v in (st.get("recommended") or {}).items() if isinstance(v, dict)}
    marks.update({k: v for k, v in (st.get("auto") or {}).items() if isinstance(v, dict)})
    return marks


# Records that the person saved profile pid at saved_at (agent_profiles.save calls it for every
# save): standing reads the profile as "custom" while its saved_at still equals it.
# Errors: ValueError or TypeError for a non-numeric saved_at; OSError through _save_state.
# Side effects: Rewrites the state file.
def note_owner(pid: str, saved_at: float) -> None:
    st = state()
    owner = st.get("owner") if isinstance(st.get("owner"), dict) else {}
    owner[pid] = float(saved_at)
    st["owner"] = owner
    _save_state(st)


# Returns whether the state's owner record for pid equals the saved_at of raw[pid]; False when
# either is missing or not a number.
def _owned(st: dict, pid: str, raw: dict) -> bool:
    owner = st.get("owner") if isinstance(st.get("owner"), dict) else {}
    return pid in owner and _same_stamp(raw, pid, owner[pid])


# Classifies a profile's saved entry.
# Returns: "empty" (no saved chain); "recommended" (chain and saved_at equal its mark, as an
#   automatic fill or Apply wrote it); "custom" (the state's owner record matches its
#   saved_at, or st is None); else "unknown" (saved, with no record of who chose it).
def standing(pid: str, raw: dict, marks: dict, st: dict | None = None) -> str:
    if pid not in raw or not _chain_of(raw.get(pid)):
        return "empty"
    m = marks.get(pid)
    chain = m.get("chain") if isinstance(m, dict) else None
    if isinstance(chain, list) and _chain_of(raw.get(pid)) == [x for x in chain
                                                             if isinstance(x, dict)] \
            and _same_stamp(raw, pid, m.get("saved_at")):
        return "recommended"
    if st is None or _owned(st, pid, raw):
        return "custom"
    return "unknown"


# Returns the first 16 hex characters of the SHA-256 of each agent whose proposal differs from
# its saved chain (profile, current, proposed, standing), so Apply applies only what the preview
# showed.
def _digest(agents: list[dict]) -> str:
    rows = [[a["profile"], a["current"], a["proposed"], a["standing"]]
            for a in agents if a["proposed"] and a["changed"]]
    text = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# Computes what Apply would do, without writing anything.
# Inputs: include: saved profiles otherwise kept (custom or unknown) to replace too. skip:
#   profiles Apply would fill or update to leave as they are (include wins). raw and st: the
#   profiles file and state when already read (apply passes them under its lock).
# Returns: {"proposal" (for_profiles, each agent with standing, action and action_words added),
#   "changes" ({profile, before, after, action} for fill, update and replace), "digest",
#   "kept", "skipped", "unknown", "marks"}.
# Saved profiles that are custom, unknown or skipped are passed to for_profiles as kept, so the
# rest is fitted around them.
# Errors: through agent_profiles.get and for_profiles.
def plan(rts=None, *, include=(), skip=(), raw: dict | None = None,
         st: dict | None = None) -> dict:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    raw = _profiles_raw() if raw is None else raw
    st = state() if st is None else st
    saved = {pid: c for pid in raw if (c := ap.get(pid)) is not None}
    marks = _marks(st)
    wanted = {str(x) for x in include or ()}
    skipped = {str(x) for x in skip or ()} - wanted
    # The person's own choices Apply keeps: the rest is fitted around them.
    # (A profile nobody is recorded as choosing is kept too: it may be theirs.)
    out = for_profiles(rts, saved, kept={pid for pid in saved if pid not in wanted and (
        pid in skipped or standing(pid, raw, marks, st) in ("custom", "unknown"))})
    changes = []
    for a in out["agents"]:
        pid = a["profile"]
        a["standing"] = standing(pid, raw, marks, st)
        if not a["proposed"]:
            a["action"] = "none"
        elif not a["changed"]:
            a["action"] = "same"
        elif a["standing"] in ("empty", "recommended") and pid in skipped:
            a["action"] = "skip"
        elif a["standing"] == "empty":
            a["action"] = "fill"
        elif a["standing"] == "recommended":
            a["action"] = "update"
        else:
            # Customised, or with no record of who chose it: replaced only
            # when the person ticks it; the preview shows which it is.
            a["action"] = "replace" if pid in wanted else (
                "keep" if a["standing"] == "custom" else "unknown")
        a["action_words"] = ACTIONS[a["action"]]
        if a["action"] in ("fill", "update", "replace"):
            changes.append({"profile": pid, "before": a["current"], "after": a["proposed"],
                            "action": a["action"]})
    return {"proposal": out, "changes": changes, "digest": _digest(out["agents"]),
            "kept": [a["profile"] for a in out["agents"] if a["action"] in ("keep", "unknown")],
            "skipped": [a["profile"] for a in out["agents"] if a["action"] == "skip"],
            "unknown": [a["profile"] for a in out["agents"] if a["action"] == "unknown"],
            "marks": marks}


# Applies the plan: writes the profiles plan marks fill, update or replace.
# Inputs: by records who applied (ui, cli, demo). dry_run only computes. include and skip as in
#   plan. expected: the preview's digest.
# Returns: {"proposal", "changes", "kept", "unknown", "skipped", "digest", "backup" (the backup
#   file name; None when nothing was written), "lines" (mapping_lines), "dry_run"}.
# Errors: PreviewChanged when expected is given and differs from the digest;
#   agent_profiles.SelectionRefused (its profile attribute names the profile) when
#   agent_profiles.validate refuses any changed chain.
#   Nothing is written in either case. OSError through the writes.
# Side effects: Unless dry_run or there is no change: under agent_profiles' lock, copies a
#   damaged profiles file aside, writes a 0600 backup of the current profiles, then the
#   profiles file with the new chains (saved_at now). After the lock is released, the state
#   file gets seen, recommended (what Apply wrote, plus earlier marks still unchanged), an
#   empty auto and an applied entry. A dry run takes no lock and writes nothing.
def apply(rts=None, *, by: str = "ui", dry_run: bool = False, include=(), skip=(),
          expected: str | None = None) -> dict:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()

    # Returns apply's result dict for plan p and the backup name.
    def result(p: dict, backup) -> dict:
        return {"proposal": p["proposal"], "changes": p["changes"], "kept": p["kept"],
                "unknown": p["unknown"], "skipped": p["skipped"], "digest": p["digest"],
                "backup": backup, "lines": mapping_lines(p["proposal"]),
                "dry_run": dry_run}

    if dry_run:
        # Reads only: no lock file, no backup, no record.
        return result(plan(rts, include=include, skip=skip), None)
    with ap._locked():
        raw = _profiles_raw()
        st = state()
        p = plan(rts, include=include, skip=skip, raw=raw, st=st)
        if expected is not None and expected != p["digest"]:
            raise PreviewChanged("The recommended setup or your profiles changed since the "
                                 "preview; review it again.")
        out = result(p, None)
        if not p["changes"]:
            return out
        for c in p["changes"]:
            # The same validation every saved chain passes; one refusal stops
            # the whole Apply before anything is written.
            problems = ap.validate(c["profile"], c["after"][0], c["after"][1:], rts=rts)
            if problems:
                refused = ap.SelectionRefused(problems)
                refused.profile = c["profile"]
                raise refused
        ap._keep_damaged()
        out["backup"] = _write_backup(raw, reason="apply-defaults", changes=p["changes"])
        now = time.time()
        for c in p["changes"]:
            raw[c["profile"]] = {"primary": c["after"][0], "backups": c["after"][1:],
                                 "saved_at": now}
        ap._write(raw)
    # What the recommended setup holds from now on: the profiles it wrote, and
    # the earlier ones nobody has changed since. A later Apply may update
    # these; anything else is the person's own.
    marks = {pid: m for pid, m in p["marks"].items()
             if standing(pid, raw, p["marks"]) == "recommended"}
    for c in p["changes"]:
        marks[c["profile"]] = {"chain": c["after"], "saved_at": now}
    st["seen"] = sorted(_connected(rts))
    st["recommended"] = marks
    # Applied on request: never changed by a later automatic fill.
    st["auto"] = {}
    st.setdefault("applied", []).append({"at": now, "by": by, "backup": out["backup"],
                                         "changed": len(p["changes"])})
    _save_state(st)
    return out


# Puts a backup's profiles back in place of the current ones.
# Inputs: name is a backup file name matching _NAME.
# Returns: {"restored": name, "backup": the backup taken of the profiles before it,
#   "changes": [{profile, before, after}] for the chains that differ}.
# Errors: RestoreError for a name that does not match, a missing or unreadable file, or one
#   without a "profiles" object. OSError through the writes.
# Side effects: Under agent_profiles' lock: copies a damaged profiles file aside, backs the
#   current profiles up, then replaces the profiles file with the backup's entries for known
#   profile ids (a profile absent from the backup is removed; restored chains are not
#   validated again). Then the state: auto and recommended cleared, owner set for every
#   restored profile with a chain, and an applied entry.
def restore(name: str, *, by: str = "ui") -> dict:
    from harness.runtime import agent_profiles as ap

    if not isinstance(name, str) or not _NAME.match(name):
        raise RestoreError("No such backup.")
    path = _config() / BACKUP_DIR / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RestoreError("No such backup.") from exc
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, dict):
        raise RestoreError("That backup cannot be read.")
    known = {p.id for p in ap.PROFILES}
    profiles = {k: v for k, v in profiles.items() if isinstance(v, dict) and k in known}
    with ap._locked():
        raw = _profiles_raw()
        changes = [{"profile": pid, "before": _chain_of(raw.get(pid)),
                    "after": _chain_of(profiles.get(pid))}
                   for pid in sorted(set(raw) | set(profiles))
                   if _chain_of(raw.get(pid)) != _chain_of(profiles.get(pid))]
        ap._keep_damaged()
        kept = _write_backup(raw, reason="restore", changes=changes)
        ap._write(profiles)
    st = state()
    st["auto"] = {}
    # Restored on request: the person's own choices, kept by a later Apply.
    st["recommended"] = {}
    st["owner"] = {pid: _stamp(v.get("saved_at")) for pid, v in profiles.items()
                   if _chain_of(v) and _stamp(v.get("saved_at")) is not None}
    st.setdefault("applied", []).append({"at": time.time(), "by": by, "restored": name,
                                         "backup": kept, "changed": len(changes)})
    _save_state(st)
    return {"restored": name, "backup": kept, "changes": changes}


# ------------------------------------------------------------------ new connections


# Returns the ids of model connections usable now (not in NEVER_ROUTES).
def _connected(rts) -> set[str]:
    return {rid for rid, r in rts.items()
            if r.usable
            and rid not in rc.NEVER_ROUTES}


# Fills profiles when a model connection has become usable since the last look (a
# sign-in completed, a key was saved).
# Returns: None when no usable connection is new; else the event {"at", "routes",
#   "route_names", "filled", "gaps"} (filled may be empty).
# Fills profiles with no saved entry, and refreshes ones whose chain and saved_at still equal
# what an automatic fill last wrote ("auto"); every other saved profile is kept and the proposal
# is fitted around it. A proposal agent_profiles.validate refuses is skipped. A seen connection
# now missing or not connected is forgotten, so signing in again counts as new; one turned off
# or at a limit stays seen.
# Errors: through for_profiles and the writes.
# Side effects: Under agent_profiles' lock, writes the profiles file when something is filled
#   (a damaged file is copied aside first). Then writes the state file: seen, auto, and the
#   event when something was filled. With nothing new, only forgotten connections are saved.
def fill_new_connections(rts=None) -> dict | None:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    now_on = _connected(rts)
    st = state()
    seen = set(st.get("seen") or [])
    new = sorted(now_on - seen)
    # Turned off or at a limit, a connection stays seen: turning it on again
    # changes no profile. Signed out or disconnected, it is forgotten, so a new
    # sign-in counts as a new connection.
    gone = {rid for rid in seen if rid not in rts or not rts[rid].connected}
    if not new:
        if gone:
            st["seen"] = sorted(seen - gone)
            _save_state(st)
        return None
    auto = dict(st.get("auto") or {})
    filled: list[str] = []
    with ap._locked():
        raw = _profiles_raw()
        saved = {pid: c for pid in raw if (c := ap.get(pid)) is not None}

        # Returns whether pid's saved chain and saved_at still equal what the last
        # automatic fill wrote.
        def untouched(pid: str) -> bool:
            mine = auto.get(pid)
            return (isinstance(mine, dict) and pid in raw
                    and _chain_of(raw.get(pid)) == mine.get("chain")
                    and _same_stamp(raw, pid, mine.get("saved_at")))

        # Every profile not written by an automatic fill stays: what is filled
        # is fitted around them.
        out = for_profiles(rts, saved, kept={pid for pid in saved if not untouched(pid)})
        stamp = time.time()
        for a in out["agents"]:
            pid = a["profile"]
            if not a["proposed"]:
                continue
            if pid in raw and not untouched(pid):
                continue          # not an automatic fill's: never replaced
            if pid in raw and _chain_of(raw.get(pid)) == a["proposed"]:
                continue
            if ap.validate(pid, a["proposed"][0], a["proposed"][1:], rts=rts):
                continue
            raw[pid] = {"primary": a["proposed"][0], "backups": a["proposed"][1:],
                        "saved_at": stamp}
            auto[pid] = {"chain": a["proposed"], "saved_at": stamp}
            filled.append(pid)
        if filled:
            ap._keep_damaged()
            ap._write(raw)
    from harness import providers

    event = {"at": time.time(), "routes": new,
             "route_names": [getattr(providers.adapter(x), "name", x) for x in new],
             "filled": filled, "gaps": out["gaps"]}
    st["seen"] = sorted(now_on | (seen - gone))
    st["auto"] = auto
    if filled:
        st.setdefault("events", []).append(event)
    _save_state(st)
    return event


# Returns the sentence a notice adds when the chain an automatic fill recorded for one of
# filled has an entry on a connection that is not a subscription; else "".
def _paid_note(st: dict, filled: list[str]) -> str:
    from harness import providers

    # Returns whether a chain entry's connection is not a subscription; False for an unknown one.
    def paid(entry) -> bool:
        try:
            return providers.adapter(str(entry.get("route") or "")).route != providers.SUBSCRIPTION
        except Exception:  # noqa: BLE001 - an unknown connection is not said to be paid
            return False

    auto = st.get("auto") or {}
    chains = [m.get("chain") for pid in filled if isinstance(m := auto.get(pid), dict)]
    if not any(paid(c) for chain in chains if isinstance(chain, list) for c in chain
               if isinstance(c, dict)):
        return ""
    if any(paid(chain[0]) for chain in chains if isinstance(chain, list) and chain):
        return (" Paid API choices are used only within approved API spending; "
                "selecting a model does not approve charges.")
    return (" Where a paid API backup was added, after the subscriptions, it is used only "
            "within a run's approved API spending.")


# How long the line about the last automatic fill stays on the page.
NOTICE_SECONDS = 24 * 3600


# Returns the Agent profiles page's line about the last event that filled a profile, or "" when
# there is none, the page has shown it once already (notice_seen), it is more than
# NOTICE_SECONDS away (now overrides the current time) or it names no connection. The line
# names the connections (fill_new_connections) and adds _paid_note's sentence. Reads the state
# file.
def notice(now: float | None = None) -> str:
    st = state()
    events = [e for e in st.get("events") or [] if isinstance(e.get("filled"), list)
              and e["filled"] and _stamp(e.get("at")) is not None]
    if not events or events[-1].get("noticed"):
        return ""
    e = events[-1]
    at = _stamp(e.get("at")) or 0.0
    # An event stamped further in the future than the notice lasts is not shown either.
    if abs((time.time() if now is None else now) - at) > NOTICE_SECONDS:
        return ""
    n = len(e["filled"])
    paid = _paid_note(st, [x for x in e["filled"] if isinstance(x, str)])
    from harness.ui import clock

    # Where the person viewing the page is (harness.ui.clock), not the computer's zone.
    when = clock.text(at, "%d %b %H:%M", "%d %b %H:%M").lstrip("0")
    got = [str(x) for x in next((v for v in (e.get("route_names"), e.get("routes"))
                                 if isinstance(v, list) and v), [])]
    if not got:
        return ""
    names = got[0] if len(got) == 1 else ", ".join(got[:-1]) + " and " + got[-1]
    return (f"{names} connected {when}: defaults filled {n} empty agent "
            f"profile{'s' if n != 1 else ''}. Saved choices were not changed." + paid)


# Returns: The time stamp of the event notice() speaks of, or None when it says nothing: what the
#   page sends back to notice_seen once it has shown the line.
def notice_at(now: float | None = None) -> float | None:
    if not notice(now):
        return None
    return _stamp(next(e for e in reversed(state().get("events") or [])
                       if isinstance(e.get("filled"), list) and e["filled"]
                       and _stamp(e.get("at")) is not None).get("at"))


# Marks the fill event stamped `at` as shown, so the page says it once: after a reload it is
#   gone. Returns: Whether such an event was found (marked now or before).
# Side effects: Writes the state file when it marks one.
def notice_seen(at) -> bool:
    stamp = _stamp(at)
    if stamp is None:
        return False
    from harness.runtime import agent_profiles as ap

    with ap._locked():
        st = state()
        hit = next((e for e in st.get("events") or [] if _stamp(e.get("at")) == stamp), None)
        if hit is None:
            return False
        if not hit.get("noticed"):
            hit["noticed"] = time.time()
            _save_state(st)
    return True


# Returns what the Agent profiles page shows: plan's proposal, lines, changes, kept, unknown,
# skipped and digest, with ACTIONS, the backups, the notice (and notice_at, its event's stamp),
# REASON_WORDS and the source texts.
# include and skip as in plan. Reads local records; writes nothing.
# runs_roots, when given, are scanned for finished runs not yet in the local model evidence
# (model_evidence.scan, within a short time budget) before the proposal is computed. The answer
# also carries "catalog" (catalog_refresh.view: each connection's last model-list refresh and
# "due") and "not_supported" (models a provider lists that Haskap does not support yet: never
# an option).
def summary(rts=None, *, include=(), skip=(), runs_roots=None) -> dict:
    from harness.providers import catalog_refresh, model_evidence

    if runs_roots:
        try:
            model_evidence.scan(runs_roots)
        except OSError:
            pass                      # evidence is a nudge; the proposal stands without it
    p = plan(rts, include=include, skip=skip)
    cat = catalog_refresh.view(rts)
    return {"proposal": p["proposal"], "lines": mapping_lines(p["proposal"]),
            "changes": p["changes"], "kept": p["kept"], "unknown": p["unknown"],
            "skipped": p["skipped"],
            "digest": p["digest"],
            "actions": ACTIONS, "backups": backups(), "notice": notice(), "notice_at": notice_at(),
            "reasons": REASON_WORDS, "sources": source_texts(p["proposal"]),
            "catalog": cat, "not_supported": catalog_refresh.not_supported(cat)}


# Returns source key -> text (SOURCES, else role_setup.SOURCES) for every source a proposal's
# evidence or roles cite, in order of first citation; keys without a text are left out.
def source_texts(proposal: dict) -> dict[str, str]:
    keys = [k for a in proposal.get("agents") or ()
            for k in (*(a.get("evidence") or {}).get("sources", ()), *a.get("sources", ()))]
    return {k: SOURCES.get(k) or role_setup.SOURCES.get(k, "") for k in dict.fromkeys(keys)
            if SOURCES.get(k) or role_setup.SOURCES.get(k)}


# ------------------------------------------------------------------ the command line


# Adds the "profiles" command to the CLI's subparsers: "apply-defaults" (--dry-run, --replace
# PROFILE, --json) and "restore [backup]".
def register(subparsers) -> None:
    p = subparsers.add_parser("profiles", help="agent profiles: apply the recommended "
                                               "setup, or restore a backup")
    sub = p.add_subparsers(dest="profiles_command", required=True)
    a = sub.add_parser("apply-defaults", help="back up the saved profiles, then apply the "
                                              "recommended setup to every agent")
    a.add_argument("--dry-run", action="store_true", help="print the complete mapping and "
                                                          "change nothing")
    a.add_argument("--replace", action="append", default=[], metavar="PROFILE",
                   help="also replace this profile's own (customised) choice; repeatable. "
                        "Without it a customised profile is kept")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_apply_defaults)
    r = sub.add_parser("restore", help="restore saved profiles from a backup")
    r.add_argument("backup", nargs="?", default="", help="the backup's file name (omit to list)")
    r.set_defaults(func=cmd_restore)


# Runs "harness profiles apply-defaults": apply (or a dry run) recorded as by "cli", then prints
# the mapping lines and what was kept, changed or backed up; with --json prints the result.
# A refused chain (agent_profiles.SelectionRefused: nothing is written) is printed with
# its profile and problems on stderr, or with --json as {"ok": false, "error", "profile",
# "problems"} on stdout.
# Returns: 0; 1 when a chain was refused.
# Errors: OSError through apply.
def cmd_apply_defaults(args) -> int:
    from harness.runtime import agent_profiles as ap

    try:
        out = apply(by="cli", dry_run=bool(args.dry_run),
                    include=getattr(args, "replace", None) or ())
    except ap.SelectionRefused as exc:
        profile = getattr(exc, "profile", "")
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc), "profile": profile,
                              "problems": exc.problems}, indent=1, default=str))
        else:
            print(f"not applied: the recommended models for {profile or 'an agent'} were "
                  f"refused ({exc}). Nothing was changed. Check the connections in Model "
                  "providers, or choose the models in Agent profiles.", file=sys.stderr)
        return 1
    if getattr(args, "json", False):
        print(json.dumps({k: v for k, v in out.items()}, indent=1, default=str))
        return 0
    for line in out["lines"]:
        print(line)
    mine = [x for x in out["kept"] if x not in out["unknown"]]
    if mine:
        print(f"Kept {len(mine)} customised profile(s): {', '.join(mine)}. "
              "Name one with --replace PROFILE to replace it too.")
    if out["unknown"]:
        print(f"Kept {len(out['unknown'])} profile(s) with no record of who chose them: "
              f"{', '.join(out['unknown'])}. Name one with --replace PROFILE to replace it too.")
    if args.dry_run:
        print(f"Dry run: {len(out['changes'])} agent(s) would change; nothing was written.")
    elif out["backup"]:
        print(f"Applied to {len(out['changes'])} agent(s). Previous profiles kept as "
              f"{BACKUP_DIR}/{out['backup']}; undo with: harness profiles restore {out['backup']}")
    else:
        print("Nothing to change: the saved profiles already match.")
    return 0


# Runs "harness profiles restore": lists the backups without an argument, else restores the
# named one.
# Returns: 0; 1 after printing the RestoreError message.
# Errors: OSError through restore and backups.
def cmd_restore(args) -> int:
    if not args.backup:
        rows = backups()
        if not rows:
            print("No backups.")
        for b in rows:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(b["taken_at"]))
            print(f"{b['name']}  {when}  {REASON_WORDS.get(b['reason'], b['reason'])} "
                  f"({b['changed']} agent(s) changed after it)")
        return 0
    try:
        out = restore(args.backup, by="cli")
    except RestoreError as exc:
        print(str(exc))
        return 1
    print(f"Restored {out['restored']} ({len(out['changes'])} agent(s) changed). The profiles "
          f"before it are kept as {out['backup']}.")
    return 0
