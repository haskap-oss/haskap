# tests/providers/test_ranking_independence.py
# Purpose: Checks the recommendation ranking (harness.runtime.profile_defaults): suitability first,
#   real quota independence per account after it, task requirements only choosing the kind.
# Used by: pytest (scripts/run_tests.py collects it); tests/providers/test_model_evidence.py imports
#   world and row.
# What it must hold, as behaviour (connections are simulated: accounts.routes answers from a fixed
# state; nothing is sent anywhere):
# - with no task requirements and no local evidence every proposal is exactly what it was before
#   requirements, accounts, headroom and evidence were added (tests/fixtures/
#   recommended_setup_golden.json), in every simulated world;
# - Backups 2-5 prefer a quota account the chain does not use yet: two models on one subscription
#   are one account, so the second comes after every other usable account, and says so;
# - a nearly used-up account (its last usage reading) moves only Backups 2-5, never the Primary or
#   Backup 1; diversity never puts an unsuited model at Backup 1 when a suited one exists;
# - task requirements choose the kind a seat is ranked by (a builder on scientific work ranks by
#   "deep"); helpers and image roles keep their own kind; the run suggestion is run-only, from
#   eligible entries, never a turned-off connection or an unapproved paid API;
# - custom agents are ranked by their declared work kind (else their template's), Designer
#   as light work, and a chain the person saved for a custom agent is never replaced by Apply.

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from harness import providers
from harness.providers import accounts, route_policy
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from harness.runtime import recommend as rc

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((ROOT / "tests/fixtures/recommended_setup_golden.json").read_text())
SUBS = ("claude-code", "chatgpt", "glm-coding", "kimi-code")
APIS = ("anthropic", "openai", "kimi")
WORLDS = {"all": SUBS + APIS, "subscriptions": SUBS, "claude-chatgpt": ("claude-code", "chatgpt"),
          "no-claude": tuple(x for x in SUBS + APIS if x != "claude-code"),
          "claude-glm-kimi-api": ("claude-code", "glm-coding", "kimi"),
          "chatgpt-off": SUBS + APIS, "claude-at-limit": SUBS + APIS}
PLUS_HS = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                          "reason": "Not included in your Kimi Code plan (Plus)."}}
SONNET, OPUS = "anthropic/claude-sonnet-5-5", "anthropic/claude-opus-5-5"
SOL, GLM, FLASH = "openai/gpt-6.1-sol", "glm-coding/glm-5.3", "glm-coding/glm-5.3-flash"
K3, KFC = "kimi-code/k3", "kimi-code/kimi-for-coding"


# Builds a route as accounts.routes answers it (refused run modes included; Kimi Code's high-speed
# model outside the Plus plan).
def _route(aid: str, state: str = "ready") -> accounts.Route:
    a = providers.adapter(aid)
    if a.unsupported and state != "not_connected":
        state = "unsupported"
    r = accounts.Route(adapter=a, connected=state != "not_connected", permitted=True, state=state,
                       reason="" if state == "ready" else "Connect it.",
                       model_limits=PLUS_HS if aid == "kimi-code" else None)
    modes = {m: why for m in (route_policy.INTERACTIVE, route_policy.UNATTENDED)
             if (why := route_policy.reason(aid, m))}
    return dataclasses.replace(r, refused_modes=modes) if modes else r


# Returns the routes of a world name (a GOLDEN key without " no-api"), with accounts.routes
# patched to answer them: "chatgpt-off" turns the ChatGPT plan off, "claude-at-limit" puts the
# Claude subscription at a standing limit.
def world(monkeypatch, name: str) -> dict:
    connected = WORLDS[name]
    rts = {a.id: _route(a.id, "ready" if a.id in connected else "not_connected")
           for a in providers.registry().values()}
    if name == "chatgpt-off":
        rts["chatgpt"] = dataclasses.replace(rts["chatgpt"], switch=False, state="not_permitted",
                                             permitted=False)
    elif name == "claude-at-limit":
        rts["claude-code"] = dataclasses.replace(rts["claude-code"], state="limited", limit={
            "limited": True, "problem": "rate", "reason": "At its 5-hour limit."})
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    return rts


# Returns propose's answer for every profile with no saved profile, from the world's options.
def proposal(rts, *, allow_api=True, requirements=None, evidence=None) -> dict:
    seats = pd.profile_seats({})
    options = {s.profile: rc.option_list(s.profile, rts) for s in seats}
    return pd.propose(seats, options, allow_api=allow_api, requirements=requirements,
                      evidence=evidence)


# Returns the proposal's chain of profile pid as "route model" strings joined like the golden.
def chain_text(out: dict, pid: str) -> str | None:
    row = next(a for a in out["agents"] if a["profile"] == pid)
    return " | ".join(f"{e['route']} {e['model']}" for e in row["proposed"]) if row["proposed"] \
        else None


# Returns the agent row of profile pid.
def row(out: dict, pid: str) -> dict:
    return next(a for a in out["agents"] if a["profile"] == pid)


# With no requirements (None, empty, or only unknown words) and no evidence, every world's
# proposal is the golden one, profile by profile.
@pytest.mark.parametrize("key", sorted(GOLDEN["worlds"]))
def test_without_requirements_or_evidence_the_proposal_is_unchanged(monkeypatch, key):
    name, api = key.removesuffix(" no-api"), not key.endswith(" no-api")
    rts = world(monkeypatch, name)
    want = GOLDEN["worlds"][key]
    for req in (None, {}, {"work": ["astrology"], "difficulty": "unknown"}):
        out = proposal(rts, allow_api=api, requirements=req)
        got = {pid: chain_text(out, pid) for pid in want}
        assert got == want, (key, req)
    # The page's own path (local evidence read, empty here) gives the same.
    out = pd.for_profiles(rts, saved={}, allow_api=api)
    assert {pid: chain_text(out, pid) for pid in want} == want


# Backups after the first prefer an account the chain does not use yet: on every seat of every
# world, once a subscription backup repeats an account no later one brings a new account. The
# builder's Opus, ranked above Kimi Code's K3, comes after it: it shares the primary's Claude
# subscription, and says so.
def test_backups_two_to_five_prefer_another_account(monkeypatch):
    for name in WORLDS:
        rts = world(monkeypatch, name)
        out = proposal(rts)
        for a in out["agents"]:
            pos = a["positions"]
            seen, repeated = {p["account"] for p in pos[:2]}, False
            for p in pos[2:]:
                if p["billing"] != "subscription":
                    continue
                if p["account"] in seen:
                    repeated = True
                else:
                    assert not repeated, (name, a["profile"], [x["account"] for x in pos])
                seen.add(p["account"])
    rts = world(monkeypatch, "all")
    b = row(proposal(rts), "builder")
    models = [p["model"] for p in b["positions"]]
    assert models[:4] == [SONNET, GLM, K3, OPUS]
    opus = b["positions"][3]
    assert (opus["account"], opus["shared_with"]) == ("claude-code", 0)
    assert opus["reason"].startswith("Same ") and "not a used-up plan" in opus["reason"]
    assert b["positions"][2]["reason"].startswith("Another account")
    assert b["positions"][0]["reason"] and b["positions"][1]["reason"]
    assert all(p["confidence"] == {"n": 0, "accepted": 0, "label": "none", "line": ""}
               for p in b["positions"])


# Options on separate accounts for one builder seat (no reviewers, so no family constraint).
def _opts(**tight) -> list[rc.Option]:
    fam = {"claude-code": "anthropic", "glm-coding": "zai", "kimi-code": "moonshot",
           "chatgpt": "openai"}
    pairs = [("claude-code", SONNET), ("claude-code", OPUS), ("glm-coding", GLM),
             ("kimi-code", K3), ("chatgpt", SOL), ("glm-coding", FLASH), ("kimi-code", KFC)]
    return [rc.Option(route=r, model=m, family=fam[r], billing="subscription",
                      caps=frozenset({"tool_calls"}), context=200_000, order=i, account=r,
                      tight=bool(tight.get(r.replace("-", "_"))))
            for i, (r, m) in enumerate(pairs)]


SEAT = rc.Seat(id="builder", profile="builder", name="Builder", side="writer")


# A nearly used-up account moves only Backups 2-5: the Primary and Backup 1 stay the suited
# ones even when their accounts are tight; among new accounts a tight one comes later.
def test_usage_headroom_moves_only_backups_two_to_five():
    plain = [o.model for o in pd._chain(SEAT, _opts()[0], pd.eligible(_opts(), SEAT))]
    assert plain[:4] == [SONNET, GLM, SOL, K3]
    opts = _opts(chatgpt=True, claude_code=True, glm_coding=True)
    out = pd.propose([SEAT], {"builder": opts})
    got = [e["model"] for e in out["agents"][0]["proposed"]]
    assert got[:2] == [SONNET, GLM], "Primary and Backup 1 are suitability, whatever the headroom"
    assert got[2:4] == [K3, SOL], "the tight ChatGPT plan comes after Kimi Code's free account"


# Diversity never puts an unsuited model at Backup 1: when the only other suited model is on the
# primary's own subscription it is Backup 1 (said as the same account), before any other account.
def test_diversity_never_puts_an_unsuited_model_at_backup_one():
    opts = [o for o in _opts() if o.model in (SONNET, OPUS, FLASH, KFC)]
    out = pd.propose([SEAT], {"builder": opts})
    a = out["agents"][0]
    assert [e["model"] for e in a["proposed"]][:2] == [SONNET, OPUS]
    assert a["positions"][1]["shared_with"] == 0
    assert all(pd.suited(o, SEAT) for o in opts if o.model in (SONNET, OPUS))
    assert not any(pd.suited(o, SEAT) for o in opts if o.model in (FLASH, KFC))


# Requirements choose the kind: a builder on scientific (or hard) work ranks by "deep" and begins
# on Opus; on routine coding it keeps "code" and Sonnet. Helpers and image roles keep theirs.
def test_requirements_change_the_kind_of_a_builder_on_scientific_work(monkeypatch):
    rts = world(monkeypatch, "all")
    plain = proposal(rts)
    sci = proposal(rts, requirements={"work": ["scientific_analysis"], "difficulty": "routine"})
    hard = proposal(rts, requirements={"work": ["coding"], "difficulty": "hard"})
    routine = proposal(rts, requirements={"work": ["coding"], "difficulty": "routine"})
    assert (row(plain, "builder")["kind"], row(plain, "builder")["proposed"][0]["model"]) == (
        "code", SONNET)
    for out in (sci, hard):
        b = row(out, "builder")
        assert (b["kind"], b["proposed"][0]["model"]) == ("deep", OPUS)
        assert b["proposed"][0]["model"] in pd.ORDERS["deep"][0]
    assert chain_text(routine, "builder") == chain_text(plain, "builder")
    for pid in ("builder-helper", "coordinator", "browser-acceptance", "reviewer-security"):
        assert row(sci, pid)["kind"] == row(plain, pid)["kind"], pid
    assert pd.kind_for("builder", None) == "code"
    assert pd.kind_for("research", {"work": ["coding"]}) == "deep"


# The run suggestion: only for a seat whose saved chain would run outside the first tier of the
# task's kind; the suggested chain is eligible now, from subscriptions unless the run's spending
# is approved, never on a turned-off connection; nothing is written.
def test_the_run_suggestion_is_eligible_and_run_only(monkeypatch):
    rts = world(monkeypatch, "chatgpt-off")
    seats = [{"id": "builder", "profile": "builder", "chain": [
                 {"route": "kimi-code", "model": KFC}, {"route": "glm-coding", "model": FLASH}]},
             {"id": "builder-2", "profile": "builder", "chain": [
                 {"route": "claude-code", "model": SONNET}]},
             {"id": "reviewer-security", "profile": "reviewer-security", "chain": [
                 {"route": "chatgpt", "model": SOL}, {"route": "kimi-code", "model": K3}]}]
    sci = {"work": ["scientific_analysis"], "difficulty": "hard"}
    assert pd.suggest_for_run(seats, None, rts) == {}
    assert pd.suggest_for_run(seats, {"work": ["coding"], "difficulty": "routine"}, rts) == {}
    got = pd.suggest_for_run(seats, sci, rts)
    assert set(got) == {"builder"}, "Sonnet is suited to deep work; K3 serves the reviewer"
    s = got["builder"]
    assert s["kind"] == "deep" and s["chain"][0]["model"] in pd.ORDERS["deep"][0]
    assert all(e["route"] in SUBS and e["route"] != "chatgpt" for e in s["chain"])
    assert s["why"].startswith("This task needs scientific analysis: ")
    paid = pd.suggest_for_run(seats, sci, rts, allow_api=True)["builder"]["chain"]
    kinds = [providers.adapter(e["route"]).route for e in paid]
    assert kinds == sorted(kinds, key=lambda k: k != providers.SUBSCRIPTION), "paid entries last"
    assert not ap._path().exists(), "a suggestion writes no profile"


# Custom agents are ranked by their declared work kind (else their template's); Designer
# is light work; a chain the person saved for a custom agent is kept by Apply.
def test_custom_agents_rank_by_their_declared_kind_and_saved_chains_are_kept(monkeypatch):
    from harness.catalog import custom

    rts = world(monkeypatch, "all")
    deep = custom.create({"name": "Computational Experimenter", "template": "builder",
                          "description": "Runs experiments.", "purpose": "Runs computations "
                          "and records the actual results.", "instructions": "Record results.",
                          "work_kind": "deep"})
    plain = custom.create({"name": "Comparative Evaluator", "template": "coordinator",
                           "description": "Compares candidates.", "purpose": "Compares the "
                           "reviewed candidates.", "instructions": "Compare."})
    assert (pd.kind_of(deep.id), pd.kind_of(plain.id), pd.kind_of("designer")) == (
        "deep", "light", "light")
    assert pd.DEMAND["designer"] == "light"
    out = pd.for_profiles(rts, saved={})
    d, p = row(out, deep.id), row(out, plain.id)
    assert (d["kind"], d["demand"]) == ("deep", pd.DEMAND["builder"])
    assert d["proposed"][0]["model"] in pd.ORDERS["deep"][0]
    assert p["proposed"][0]["model"] in pd.ORDERS["light"][0]
    assert row(out, "designer")["proposed"][0]["model"] in pd.ORDERS["light"][0]
    mine = [{"route": "kimi-code", "model": KFC}]
    ap.save(deep.id, mine[0], [], rts=rts)
    plan = pd.plan(rts)
    assert row(plan["proposal"], deep.id)["action"] == "keep"
    pd.apply(rts, by="cli")
    assert ap.get(deep.id).chain() == mine, "never overwritten automatically"
