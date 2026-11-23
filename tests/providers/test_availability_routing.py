# tests/providers/test_availability_routing.py
# Purpose: Checks that every place saying whether an agent can run, and on
#   what, agrees with what a run would do with the same records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# An agent is Available when its saved chain has an eligible entry, and the
# first eligible entry (in the person's own order) is the one used; it is
# Unavailable only when none is. availability.agent_status decides that for the
# Agent profiles overview and editor (agent_profiles.view), the pickers, the
# Haskap (planner_options; its turns move with spec.next_entry), team
# setup (workflow.agents.team_view and the Start problems) and the Model
# providers cards (a connection's own Available / Unavailable); a run's own
# moves are chain.evaluate, entry by entry. Each scenario is set up in real
# local records (saved keys, sign-in records, the switch file, a recorded usage
# limit) and every consumer is asked; the run's answer is the first entry
# chain.evaluate passes, on the connections as a run reads them (and as a
# sandboxed run reads them, from its supervisor's snapshot).
# The rule for spending: an API entry behind the primary needs the approved
# allowance of the run or conversation. Where no run exists (the profile pages)
# it counts pending that approval and says it needs the run's API spending
# limit; team setup counts it pending until the allowance is approved, and
# Start is refused without that approval; with an allowance of 0 (a run, a
# conversation) it is not counted. Reviewer independence counts where the
# candidate's families are known (setup, a run) and is said to be checked at
# Start elsewhere. Local records only: nothing is sent to any provider.

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from harness.agents import chain as chain_mod
from harness.providers import accounts, availability, connections
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys as pk
from harness.subscription.policy import RunBilling
from tests.support import kimi_standin, provider_standin, zai_standin
from tests.support import limit_world as lw
from tests.support import team_world as tw

SONNET, GPT, GPT2, KIMI = ("anthropic/claude-sonnet-5", "openai/gpt-5.6-terra",
                           "openai/gpt-5.6-sol", "kimi/kimi-k3")


# Returns a {"route", "model"} selection.
def sel(route, model):
    return {"route": route, "model": model}


SUB = sel("claude-code", SONNET)             # Claude subscription
ANTH = sel("anthropic", SONNET)              # Anthropic API, same model
KIMI_API = sel("kimi", KIMI)                 # Kimi Platform (API)
GLM_PLAN = sel("glm-coding", "glm-coding/glm-5.3")  # GLM Coding Plan: reads no images
OPENAI = sel("openai", GPT)


# Provides tmp_path as the working directory with the provider key variables
# unset, every connection connected and usable (Claude subscription signed in;
# Anthropic, OpenAI, Kimi Platform and GLM Coding Plan keys saved), and the
# rest of the team saved on models that never share the builder's family.
# Function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY", "KIMI_CODE_API_KEY",
                 "ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    lw.connect(monkeypatch, "claude-code")
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("openai", provider_standin.GOOD["openai"])
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("glm-coding", zai_standin.CODING_KEY)
    rts = accounts.routes()
    assert all(rts[r].usable for r in ("claude-code", "anthropic", "openai", "kimi", "glm-coding"))
    # The rest of the team, on models that never share the builder's family
    # (Documentation, whose work is in the candidate, on the builder's chain).
    tw.save_team(builder=(SUB, KIMI_API), documentation=(SUB, KIMI_API),
                 reviewer_security=[OPENAI], reviewer_architecture=[sel("openai", GPT2)],
                 research=[sel("openai", GPT2)])
    return tmp_path


# ------------------------------------------------------------------ every consumer, asked

# Returns the index of the entry a run's call would begin on (the first that
# chain.evaluate passes with the allowance, the candidate's families and the
# given routes), or None.
def run_pick(profile: str, chain: list[dict], allowance: float, *, candidate=None,
             routes=None) -> int | None:
    c = chain_mod.AgentChain("agent", profile, ap.BY_ID[profile].role,
                             tuple(chain_mod.Entry(e["route"], e["model"]) for e in chain))
    billing = RunBilling(allowance_usd=allowance)
    token = chain_mod.CANDIDATE_FAMILIES.set(frozenset(candidate)) if candidate else None
    try:
        for i in range(len(chain)):
            checks = chain_mod.evaluate(c, i, billing=billing, role=c.role,
                                        routes=routes if routes is not None else accounts.routes())
            if not chain_mod.failed(checks):
                return i
        return None
    finally:
        if token is not None:
            chain_mod.CANDIDATE_FAMILIES.reset(token)


# Returns the connections as a sandboxed run reads them: its supervisor's
# snapshot, round-tripped through JSON.
def snapshot_routes():
    return chain_mod._from_snapshot(json.loads(json.dumps(chain_mod.snapshot())))


# Returns the setup tree's team payload, with the allowance approved or not.
def team(allowance_approved: bool = True) -> dict:
    from harness.workflow import v4

    p = v4.build_parameters(tw.config())
    p["allowance_approved"] = allowance_approved
    t = v4.team_payload(p, tw.config(), tw.CONFIG)
    return t.get("team", t)


# Returns the team payload's agent for `profile`.
def agent_of(t: dict, profile: str) -> dict:
    return next(a for a in t["agents"] if a["profile"] == profile)


# Asks every consumer which entry `profile`'s saved chain uses now (profile
# summary and effective, setup tree, a run, a sandboxed run); asserts the
# pickers, the setup tree entries and the cards agree with the summary; returns
# the indexes and the payloads for closer checks.
def everyone(profile: str, allowance: float = 5.0) -> dict:
    chain = ap.get(profile).chain()
    view = ap.view(profile)
    opts = {(o["route"], o["model"]): o for o in availability.options(profile)}
    t = team()
    a = agent_of(t, profile)
    out = {
        "profile summary": view["status"]["index"],
        "profile effective": (view["effective"] or {}).get("index"),
        "setup tree": a["status"]["index"],
        "setup effective": (a["effective"] or {}).get("index"),
        "execution": run_pick(profile, chain, allowance),
        "execution (sandboxed)": run_pick(profile, chain, allowance, routes=snapshot_routes()),
    }
    # The pickers: each saved entry's own answer is the summary's for that entry.
    for e, row in zip(chain, view["chain"], strict=True):
        assert opts[(e["route"], e["model"])]["available"] == row["available"], e
    # Its setup tree entries say what the summary's entries say (no run-level rule applies here).
    assert [x["available"] for x in a["chain"]] == [x["available"] for x in view["chain"]]
    # A card that is Unavailable never has an entry used; the one used is on an Available card.
    cards = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    if view["status"]["available"]:
        assert cards[view["status"]["route"]]["status"] == "Available"
    for e, row in zip(chain, view["chain"], strict=True):
        if cards[e["route"]]["status"] == "Unavailable":
            assert not row["available"], e
    return {"index": out, "view": view, "team": t, "agent": a}


# Asserts that every consumer gave the same index and returns it.
def agree(seen: dict) -> int | None:
    values = set(seen["index"].values())
    assert len(values) == 1, seen["index"]
    return values.pop()


# ------------------------------------------------------------------ the scenarios

# With the primary available, every consumer uses the primary and no note is
# shown.
def test_primary_available_everyone_uses_the_primary(here):
    seen = everyone("builder")
    assert agree(seen) == 0
    s = seen["view"]["status"]
    assert s["available"] and s["note"] == "" and s["primary_note"] == ""
    assert seen["agent"]["status"]["available"]


# With the primary turned off, every consumer uses backup 1: the agent stays
# Available, the primary is said apart, the paid backup needs the run's API
# spending limit, Start is not refused, and turning it on again restores the
# primary without rewriting profiles.
def test_primary_turned_off_with_an_eligible_backup_is_available_on_backup_1(here):
    saved = hashlib.sha256(ap._path().read_bytes()).hexdigest()
    accounts.set_permitted("claude-code", False)
    seen = everyone("builder")
    assert agree(seen) == 1
    s = seen["view"]["status"]
    # The agent is Available (never Unavailable while a backup it may use is eligible) ...
    assert s["available"] and s["state"] == "Available"
    # ... the primary is said apart, and the backup in use is named with its billing kind.
    assert s["primary_note"] == ("Primary: Claude Sonnet 5 · Claude subscription (Subscription) "
                                 "is unavailable: turned off")
    assert s["note"] == "Using backup 1: Kimi K3 · Kimi Platform (API)"
    # The composer's one plain line: why, and which model answers instead.
    assert s["fallback_note"] == "Claude is turned off, so this uses Kimi K3."
    # No run here: the paid backup counts, pending the approval asked at Start.
    assert s["caveat"] == "Backup 1 is a paid API route: it needs the run’s API spending limit."
    a = seen["agent"]
    assert a["status"]["available"] and a["effective"]["note"] == s["note"]
    assert a["chain"][0]["available"] is False and a["chain"][1]["available"] is True
    assert not any(p["message"].startswith("Builder cannot start") for p in seen["team"]["problems"])
    accounts.set_permitted("claude-code", True)
    assert agree(everyone("builder")) == 0, "on again: the primary again, at its own place"
    assert hashlib.sha256(ap._path().read_bytes()).hexdigest() == saved, "profiles never rewritten"


# With the primary at a usage limit, every consumer moves to the backup and the
# primary's note names the limit.
def test_primary_at_a_usage_limit_moves_everyone_to_the_backup(here):
    lw.hit_limit("claude-code", reset_at=None)
    seen = everyone("builder")
    assert agree(seen) == 1
    s = seen["view"]["status"]
    assert s["available"] and "unavailable:" in s["primary_note"] and "limit" in s["primary_note"]


# With every entry turned off, every consumer says Unavailable with the reason
# and setup says the Builder cannot start.
def test_every_entry_ineligible_is_unavailable_with_a_reason_everywhere(here):
    accounts.set_permitted("claude-code", False)
    accounts.set_permitted("kimi", False)
    seen = everyone("builder")
    assert agree(seen) is None
    s = seen["view"]["status"]
    assert not s["available"] and s["state"] == "Unavailable"
    assert s["reason"] == "Every connection in its list is turned off."
    a = seen["agent"]
    assert a["effective"] is None and a["blocked"]["message"].startswith("Cannot start")
    assert any(p["message"].startswith("Builder cannot start") for p in seen["team"]["problems"]), \
        seen["team"]["problems"]


# A saved backup that cannot read images (the GLM Coding Plan) never makes a
# vision agent available (in the profile view, a run and setup); with a
# vision-capable backup the profile view and a run both use that backup.
def test_a_backup_that_cannot_read_images_never_makes_a_vision_agent_available(here):
    # A saved record whose backup cannot do the role (kept from before, never offered now).
    ap.save("visual-inspector", SUB, [])
    raw = json.loads(ap._path().read_text())
    raw["profiles"]["visual-inspector"]["backups"] = [GLM_PLAN]
    ap._write(raw["profiles"])
    accounts.set_permitted("claude-code", False)
    chain = ap.get("visual-inspector").chain()
    view = ap.view("visual-inspector")
    assert view["chain"][1]["available"] is False and view["chain"][1]["kind"] == "capability"
    assert view["status"]["available"] is False
    assert run_pick("visual-inspector", chain, 5.0) is None
    st = availability.agent_status("visual-inspector", chain,
                                   availability.Context("setup", 5.0), rts=accounts.routes())
    assert st["available"] is False
    # With a vision-capable backup the same agent is available on it, everywhere.
    ap.save("visual-inspector", SUB, [OPENAI])
    view = ap.view("visual-inspector")
    assert view["status"]["index"] == 1
    assert run_pick("visual-inspector", ap.get("visual-inspector").chain(), 5.0) == 1


# A reviewer entry in the candidate's family is not counted at setup or in a run
# (the profile page says independence is checked at Start); with only that
# family left, the reviewer is unavailable.
def test_a_reviewer_backup_in_the_candidates_family_is_not_counted_at_setup_or_in_a_run(here):
    # The builder writes with Claude; the security reviewer's primary is Claude too.
    ap.save("builder", SUB, [])
    ap.save("reviewer-security", ANTH, [OPENAI])
    chain = ap.get("reviewer-security").chain()
    # The profile page cannot know who builds: the primary counts, and it says so.
    view = ap.view("reviewer-security")
    assert view["status"]["index"] == 0 and "checked at Start" in view["status"]["independence"]
    # Setup knows: Claude cannot review Claude's candidate, so the reviewer uses its backup.
    a = agent_of(team(), "reviewer-security")
    assert a["status"]["available"] and a["status"]["index"] == 1
    assert a["chain"][0]["available"] is False and a["chain"][0]["kind"] == "independence"
    # And a run, reviewing that candidate, begins on the same entry.
    assert run_pick("reviewer-security", chain, 5.0, candidate={"anthropic"}) == 1
    st = availability.agent_status("reviewer-security", chain, availability.Context(
        "run", 5.0, candidates=(("Builder", frozenset({"anthropic"})),)), rts=accounts.routes())
    assert st["index"] == 1
    # With only the candidate's family left, nobody is counted, here and in the run.
    accounts.set_permitted("openai", False)
    a = agent_of(team(), "reviewer-security")
    assert a["status"]["available"] is False
    assert run_pick("reviewer-security", chain, 5.0, candidate={"anthropic"}) is None


# An API backup counts only with an allowance: with 0 a run, Haskap
# and next_entry skip it for spending; team setup counts it pending until the
# allowance is approved, and reports allowance_not_approved until then.
@pytest.mark.parametrize("allowance", [0.0, 5.0])
def test_an_api_backup_counts_only_with_the_allowance_a_run_or_conversation_has(here, allowance):
    from harness.agents import spec

    accounts.set_permitted("claude-code", False)
    chain = [SUB, KIMI_API]
    # A run with this allowance, and Haskap's conversation with it.
    want = 1 if allowance > 0 else None
    assert run_pick("builder", chain, allowance) == want
    for where in ("run", "planner"):
        st = availability.agent_status("builder" if where == "run" else "spec", chain,
                                       availability.Context(where, allowance), rts=accounts.routes())
        assert st["index"] == want, where
        if want is None:
            assert st["entries"][1]["check"] == "spending" and "spending limit" in st["entries"][1]["reason"]
    gate = SimpleNamespace(blocks={}, allowance_usd=allowance, chains={})
    assert spec.next_entry(chain, 0, [], gate) == want
    # Team setup: pending until approved (and Start is refused without it), then counted.
    pending, approved = team(False), team(True)
    assert agent_of(pending, "builder")["status"]["index"] == 1
    assert agent_of(pending, "builder")["status"]["caveat"].endswith("API spending limit.")
    assert any(p.get("code") == "allowance_not_approved" for p in pending["problems"])
    assert agent_of(approved, "builder")["status"]["index"] == 1
    assert agent_of(approved, "builder")["status"]["caveat"] == ""
    assert not any(p.get("code") == "allowance_not_approved" for p in approved["problems"])


# Haskap's composer choice (planner_options) and its turn's own move
# (spec.next_entry) agree, with the primary on and off.
def test_the_task_planner_options_and_its_turns_agree(here, monkeypatch):
    from harness.agents import spec
    from harness.ui import server

    ap.save("spec", SUB, [KIMI_API])
    state = SimpleNamespace(config=SimpleNamespace(mode="trial", budget=SimpleNamespace(run_usd=4.0)),
                            allowance_for=lambda mode: 2.0)
    for off in (False, True):
        accounts.set_permitted("claude-code", not off)
        opts = server.UIState.planner_options(state)
        turn = spec.next_entry(ap.get("spec").chain(), 0, [],
                               SimpleNamespace(blocks={}, allowance_usd=2.0, chains={}))
        assert opts["status"]["index"] == turn == (1 if off else 0)
        assert opts["selected"]["route"] == ("kimi" if off else "claude-code")
        if off:
            assert opts["status"]["primary_note"].endswith("unavailable: turned off")
            assert opts["status"]["fallback_note"] == "Claude is turned off, so this uses Kimi K3."
        else:
            assert opts["status"]["fallback_note"] == ""


# ------------------------------------------------------------------ both connections of one provider

# With the Claude subscription and the Anthropic API both connected, turning
# either off alone leaves the other usable (the sign-in or key kept, its switch
# off) and the agent uses it; turned on again the saved choices are as they
# were.
def test_with_subscription_and_api_both_configured_turning_one_off_leaves_the_other_usable(here):
    ap.save("builder", SUB, [ANTH])
    saved = hashlib.sha256(ap._path().read_bytes()).hexdigest()

    # Returns the Model providers card entry for `route`.
    def card(route):
        return next(r for c in connections.cards() for r in c["routes"] if r["id"] == route)

    assert card("claude-code")["status"] == card("anthropic")["status"] == "Available"
    accounts.set_permitted("claude-code", False)
    off, on = card("claude-code"), card("anthropic")
    assert (off["status"], off["status_reason"], off["switch"], off["connected"]) == (
        "Unavailable", "Turned off.", False, True)
    assert off["detail"] == "Signed in", "the sign-in is kept: its switch, not a new sign-in"
    assert on["status"] == "Available" and on["switch"] is True
    assert agree(everyone("builder")) == 1
    accounts.set_permitted("claude-code", True)
    accounts.set_permitted("anthropic", False)
    assert card("anthropic")["masked"], "the key is kept while it is off"
    assert agree(everyone("builder")) == 0
    accounts.set_permitted("anthropic", True)
    assert agree(everyone("builder")) == 0
    assert hashlib.sha256(ap._path().read_bytes()).hexdigest() == saved
    assert ap.get("builder").chain() == [SUB, ANTH]
