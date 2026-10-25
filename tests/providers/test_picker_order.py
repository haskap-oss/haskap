# tests/providers/test_picker_order.py
# Purpose: Checks that every model picker lists every subscription choice before
#   every API choice.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The order is one function (availability.pick_rank / pick_order), used by
# availability.options, which feeds Agent profiles (primary and backups), a
# run's team editor (/api/agent-profiles/<id>/options), the Task Planner's
# profile and its connections line (planner_options) and the recommendations
# (recommend.option_list). Within each kind the eligible choices come first,
# then the unavailable ones with their short reason, and choices that can never
# work for the role are marked incompatible. Simulated connections
# (team_world.routes): nothing is sent anywhere.

from __future__ import annotations

import itertools

import pytest

from harness import providers
from harness.providers import accounts, availability
from harness.runtime import recommend
from tests.support import team_world as tw

HS = "kimi-for-coding-highspeed"
REFUSED = {HS: {"problem": "plan", "limited": True,
                "reason": "Not included in your Kimi Code plan: Kimi refused it for this account."}}


# Provides simulated routes in every kind of state: the Claude subscription and
# GLM Coding Plan usable, the ChatGPT plan not connected, Kimi Code connected
# with HighSpeed refused for the account, and the Anthropic, OpenAI and Kimi
# Platform keys held. Function scope.
@pytest.fixture
def mixed(monkeypatch):
    r = tw.route("kimi-code")
    kimi = accounts.Route(adapter=r.adapter, connected=True, permitted=True, state="ready",
                          model_limits=REFUSED)
    return tw.routes(monkeypatch, connected=("claude-code", "glm-coding", "kimi-code", "anthropic",
                                             "openai", "kimi"), **{"kimi-code": kimi})


# Returns each row's route kind.
def _kinds(rows) -> list[str]:
    return [r["route_kind"] for r in rows]


# Asserts that rows are subscriptions then APIs, each kind ordered eligible,
# unavailable, incompatible, with a kind label and a reason when unavailable;
# returns the index of the first API row.
def _assert_grouped(rows, where=""):
    kinds = _kinds(rows)
    assert kinds, where
    first_api = kinds.index("api") if "api" in kinds else len(kinds)
    assert all(k == "subscription" for k in kinds[:first_api]), (where, kinds)
    assert all(k == "api" for k in kinds[first_api:]), (where, kinds)
    # Within each kind: eligible, then unavailable, then what can never work here.
    for kind in ("subscription", "api"):
        part = [(not r["available"], bool(r["incompatible"])) for r in rows if r["route_kind"] == kind]
        assert part == sorted(part), (where, kind, part)
    # Every row carries its concise label and a short reason when unavailable.
    for r in rows:
        assert r["kind_label"] == {"subscription": "Subscription", "api": "API"}[r["route_kind"]]
        assert r["available"] or r["reason"], r
    return first_api


# For each listed profile, the choices are grouped subscriptions first, both
# kinds are offered, and no subscription connection follows an API one.
@pytest.mark.parametrize("profile", ["builder", "lead-builder", "spec", "reviewer-security",
                                     "research", "browser-acceptance", "builder-helper"])
def test_every_profile_s_choices_list_subscriptions_first_and_apis_last(mixed, profile):
    rows = availability.options(profile, rts=mixed)
    first_api = _assert_grouped(rows, profile)
    assert 0 < first_api < len(rows), "both kinds are offered here"
    # Not alternating: the connections of one kind are contiguous blocks too.
    routes = [r["route"] for r in rows]
    blocks = [routes[0]] + [b for a, b in itertools.pairwise(routes) if a != b]
    for kind in ("subscription", "api"):
        mine = [b for b in blocks if providers.adapter(b).route == kind]
        assert mine, kind
    seen_api = False
    for b in blocks:
        if providers.adapter(b).route == providers.API:
            seen_api = True
        else:
            assert not seen_api, ("a subscription after an API connection", blocks)


# The unconnected ChatGPT plan still comes before the available Anthropic API,
# and Kimi Code HighSpeed refused for the account is listed as not in the plan,
# incompatible, with its reason.
def test_an_unavailable_subscription_still_comes_before_an_available_api(mixed):
    rows = availability.options("builder", rts=mixed)
    chatgpt = [i for i, r in enumerate(rows) if r["route"] == "chatgpt"]
    anthropic = [i for i, r in enumerate(rows) if r["route"] == "anthropic"]
    assert chatgpt and anthropic
    assert not any(rows[i]["available"] for i in chatgpt), "the ChatGPT plan is not connected"
    assert all(rows[i]["available"] for i in anthropic)
    assert max(chatgpt) < min(anthropic)
    # Kimi Code's HighSpeed, refused for this account, is listed with why and cannot be chosen.
    hs = next(r for r in rows if r["model"] == f"kimi-code/{HS}")
    assert hs["available"] is False and hs["kind"] == "not_in_plan" and hs["incompatible"]
    assert "Not included in your Kimi Code plan" in hs["reason"]


# For a role that needs images, the text-only GLM Coding Plan is listed as
# incompatible with a reason, after the subscriptions that can be chosen.
def test_a_role_that_needs_images_lists_the_text_only_plan_as_incompatible_with_its_reason(mixed):
    rows = availability.options("browser-acceptance", rts=mixed)
    glm = [r for r in rows if r["route"] == "glm-coding"]
    assert glm and all(r["incompatible"] and not r["available"] and r["reason"] for r in glm)
    # Still among the subscriptions, after the ones that can be chosen.
    sub = [r for r in rows if r["route_kind"] == "subscription"]
    assert sub[-len(glm):] == glm or all(not r["available"] for r in sub[sub.index(glm[0]):])


# The recommendations and the Task Planner's choices both list subscriptions
# before APIs.
def test_the_recommendations_and_the_task_planner_read_the_same_order(mixed):
    opts = recommend.option_list("builder", rts=mixed)
    kinds = [o.billing for o in opts]
    assert kinds == sorted(kinds, key=lambda k: k != "subscription"), kinds
    spec = availability.options("spec", rts=mixed)
    # The planner's connections line is built from these rows, in this order.
    seen: list[str] = []
    for o in spec:
        if o["route"] not in seen:
            seen.append(o["route"])
    kinds = [providers.adapter(r).route for r in seen]
    assert kinds == sorted(kinds, key=lambda k: k != "subscription"), seen


# pick_order sorts by kind first, then eligible, unavailable and incompatible,
# whatever each row's state.
def test_the_rank_is_kind_first_whatever_the_state():
    rows = [
        {"route": "anthropic", "route_kind": "api", "available": True, "incompatible": False},
        {"route": "claude-code", "route_kind": "subscription", "available": False,
         "incompatible": True},
        {"route": "openai", "route_kind": "api", "available": False, "incompatible": False},
        {"route": "chatgpt", "route_kind": "subscription", "available": True, "incompatible": False},
        {"route": "glm-coding", "route_kind": "subscription", "available": False,
         "incompatible": False},
    ]
    got = [r["route"] for r in availability.pick_order(rows)]
    assert got == ["chatgpt", "glm-coding", "claude-code", "anthropic", "openai"]
