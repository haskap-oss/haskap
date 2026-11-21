# tests/haskap_agents/test_spread.py
# Purpose: Checks every agent's roster of models and the composer's Spread models pill
#   (harness.haskap_agents.spread) offline: without Spread an agent uses the first available model
#   of its roster (an empty roster: the cross-family choice of before); with Spread on each agent
#   takes the first model of a family no one here uses yet (Haskap's first, then the guests in
#   the order they joined, then the plan's steps), says so on its join line, stays on its first
#   model with a quiet line when no other family is connected, picks a pay-per-use model only
#   from its own roster, and everyone picks again when Haskap's model changes; an old plan's
#   "spread reviewers" answer is read as the pill; rosters are saved per agent.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, hosting, planner, spread
from harness.runtime import agent_profiles as ap
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, opener

KIMI = "kimi-code/kimi-k3"
PAID = "openrouter/google/gemini-4-argon"
ROW = {"claude": {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"},
       "chatgpt": {"route": "chatgpt", "model": "openai/gpt-6-luna"},
       "kimi": {"route": "kimi-code", "model": "kimi-code/kimi-k3"},
       "paid": {"route": "openrouter", "model": "openrouter/google/gemini-4-argon"}}


@pytest.fixture(autouse=True)
def _hostable(monkeypatch):
    # Every reference here can host Haskap's agents (no key or sign-in is read).
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    # Every model can be put on a guest's roster (no connection is read here).
    from harness.providers import availability

    monkeypatch.setattr(availability, "of", lambda *a, **k: {"available": True, "kind": "",
                                                              "reason": ""})


def _conv(tmp_path, *, on=True):
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    planner.set_spread(view["id"], on, root=tmp_path, available=[CLAUDE, CHATGPT])
    return view["id"]


def _notices(view):
    return [m["text"] for m in view["messages"] if m["who"] == "system"]


def test_refs_families_and_paid():
    assert spread.ref_of(ROW["chatgpt"]) == CHATGPT and spread.ref_of(ROW["paid"]) == PAID
    assert spread.family(CLAUDE) == "anthropic" and spread.family(CHATGPT) == "openai"
    assert spread.family(PAID) == "google"
    assert spread.is_paid(PAID) and not spread.is_paid(CHATGPT) and not spread.is_paid(CLAUDE)


# The rule itself: the first model of the roster of a family not in use; without Spread the
# first available one; a model that cannot be used now is passed over.
def test_spread_picks_the_first_model_of_another_family():
    used = [("Haskap", "anthropic")]
    rows = [ROW["claude"], ROW["chatgpt"], ROW["kimi"]]
    got = spread.pick(rows, used, usable=lambda r: True, spread=True)
    assert (got.connection, got.family, got.spread, got.stays) == (CHATGPT, "openai", True, False)
    assert got.why == "spread: a different family from Haskap"
    nxt = spread.pick(rows, [*used, ("Critic", "openai")], usable=lambda r: True, spread=True)
    assert nxt.connection == KIMI and nxt.why == "spread: a different family from Haskap and Critic"
    off = spread.pick(rows, used, usable=lambda r: r != CLAUDE, spread=False)
    assert off.connection == CHATGPT and not off.spread
    assert spread.pick([], used, usable=lambda r: True, spread=False) is None


def test_with_no_other_family_it_stays_on_its_first_model():
    got = spread.pick([ROW["claude"]], [("Haskap", "anthropic")], usable=lambda r: True,
                      extra=[CLAUDE], spread=True)
    assert got.connection == CLAUDE and got.stays
    assert got.why == "spread: no other model family it can use is connected"


# A pay-per-use model is tried only when it is in the agent's roster; a free plan outside the
# roster may be.
def test_a_pay_per_use_model_only_from_the_roster():
    used = [("Haskap", "anthropic")]
    got = spread.pick([ROW["claude"]], used, usable=lambda r: True, extra=[CLAUDE, PAID],
                      spread=True)
    assert got.connection == CLAUDE and got.stays
    plan = spread.pick([ROW["claude"]], used, usable=lambda r: True,
                       extra=[CLAUDE, PAID, CHATGPT], spread=True)
    assert plan.connection == CHATGPT
    mine = spread.pick([ROW["claude"], ROW["paid"]], used, usable=lambda r: True,
                       extra=[CLAUDE, CHATGPT], spread=True)
    assert mine.connection == PAID and mine.family == "google"


# In a conversation: the Critic joins on another family, said on its join line; the Reviewer
# joining while it is here finds no family left and stays on its first model, said in a quiet
# line of its own.
def test_guests_spread_and_the_quiet_line(tmp_path):
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"]])
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    critic = view["guests"][0]
    assert critic["connection"] == CHATGPT and critic["spread"] and not critic["stays"]
    assert critic["why"] == "spread: a different family from Haskap"
    assert _notices(view)[-1] == f"Critic joined · on {spread.name_of(CHATGPT)} (spread)"
    view = groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT], root=tmp_path)
    rev = view["guests"][1]
    assert rev["connection"] == CLAUDE and rev["stays"]
    assert _notices(view)[-2:] == [
        "Reviewer joined the conversation",
        (f"Reviewer stays on {spread.name_of(CLAUDE)}: no other model family it can use is "
         "connected")]


# Without Spread: the first available model of the roster; an empty roster is the cross-family
# choice of before, and the join line is as before.
def test_without_spread_the_roster_s_first_available_model(tmp_path):
    cid = _conv(tmp_path, on=False)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CHATGPT and not view["guests"][0]["spread"]
    assert _notices(view)[-1] == "Critic joined the conversation"
    groupchat.dismiss(cid, "critic", root=tmp_path)
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CLAUDE
    assert view["guests"][0]["why"] == "its first model that is available"


# Haskap moves to ChatGPT: everyone here picks again, the Critic now away from ChatGPT.
def test_everyone_picks_again_when_haskap_s_model_changes(tmp_path, monkeypatch):
    spread.save_roster("critic", [ROW["chatgpt"], ROW["claude"]])
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CHATGPT
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    view = planner.set_model(cid, CHATGPT, root=tmp_path)
    assert view["connection"] == CHATGPT
    assert view["guests"][0]["connection"] == CLAUDE
    assert view["guests"][0]["why"] == "spread: a different family from Haskap"


# The plan's steps take their families after Haskap's, each recorded on its step; with the pill
# off the models Spread recorded are taken back.
def test_plan_steps_spread_and_are_recorded(tmp_path):
    doc = {"connection": CLAUDE, "spread": True, "guests": [],
           "plan": [{"n": 1, "entry": "a"}, {"n": 2, "entry": "b"}, {"n": 3, "entry": "c"}]}
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True,
                        calls=lambda s: s["entry"] != "c")
    s1, s2, s3 = doc["plan"]
    assert (s1["model"], s1["spread"]) == (CHATGPT, True)
    assert s1["model_why"] == "spread: a different family from Haskap"
    assert s2["model"] == KIMI and s2["model_why"] == ("spread: a different family from Haskap "
                                                       "and step 1")
    assert "model" not in s3
    mods = planner.modifiers_of(doc)
    assert {"kind": "model", "step": "s1-a", "settings": {"model": CHATGPT}} in mods
    assert mods[0] == {"kind": "spread_reviewers", "settings": {"models": []}}
    # Two families only: step 2 stays on the run's own model (no model of its own), saying why.
    spread.assign_steps(doc, [CLAUDE, CHATGPT], works=lambda s, r: True,
                        calls=lambda s: s["entry"] != "c")
    assert doc["plan"][0]["model"] == CHATGPT and "model" not in doc["plan"][1]
    assert doc["plan"][1]["stays"] and doc["plan"][1]["model_why"] == (
        "spread: no other model family it can use is connected")
    assert [m["step"] for m in planner.modifiers_of(doc) if m["kind"] == "model"] == ["s1-a"]
    doc["spread"] = False
    spread.assign_steps(doc, [CLAUDE, CHATGPT])
    assert all("model" not in s and "spread" not in s for s in doc["plan"])
    assert planner.modifiers_of(doc) == []


# A conversation saved before the pill: its plan's "spread reviewers" answer is the pill's
# state; the conversation's own choice wins; without either, the person's last choice.
def test_an_old_plan_s_spread_reviewers_is_the_pill(tmp_path):
    old = {"setup": {"spread_reviewers": True}}
    assert spread.is_on(old) and planner.modifiers_of(old) == [
        {"kind": "spread_reviewers", "settings": {"models": []}}]
    assert planner.chips_of(old) == ["Spread models"]
    assert not spread.is_on({"setup": {"spread_reviewers": False}})
    assert not spread.is_on({"spread": False, "setup": {"spread_reviewers": True}})
    assert not spread.is_on({})
    spread.keep_choice(True)
    assert spread.is_on({}) and ap.spread_choice()
    # The earlier global switch is read as the last choice until the pill is used.
    ap.set_spread_reviewers(False)
    assert ap.spread_choice() is True


# Haskap no longer asks whether to spread the reviewers: the pill decides.
def test_haskap_cannot_ask_the_old_spread_question(tmp_path):
    old = {"questions": [{"question": "Spread reviewers?", "sets": "spread_reviewers",
                          "options": [{"label": "Yes", "value": "on"},
                                      {"label": "No", "value": "off"}]}]}
    op, made = opener([[("call", "ask_questions", old), ("text", "?")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    res = made[0].results[0]
    assert res["isError"] and "sets is one of" in res["content"][0]["text"]
    assert "spread_reviewers" not in res["content"][0]["text"]


def test_a_new_conversation_starts_with_the_last_choice(tmp_path):
    spread.keep_choice(True)
    op, _made = opener([[("text", "Hi")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert view["spread"] is True
    spread.keep_choice(False)
    assert spread.is_on(planner.get(view["id"], root=tmp_path)), "its own choice stays"


# Rosters are kept per agent: a guest's with the person's settings, Haskap's as its profile's
# chain, an agent of the person's as its own; refused in plain words.
def test_rosters_are_saved_per_agent():
    assert spread.save_roster("critic", [ROW["chatgpt"], ROW["claude"]]) == [
        ROW["chatgpt"], ROW["claude"]]
    assert ap.guest_roster("critic") == [ROW["chatgpt"], ROW["claude"]]
    assert spread.roster("reviewer") == []
    v = spread.roster_view("critic")
    assert [r["ref"] for r in v] == [CHATGPT, CLAUDE] and not v[0]["paid"] and v[0]["name"]
    assert spread.save_roster("critic", []) == [] and spread.roster("critic") == []
    with pytest.raises(spread.RosterRefused, match="twice"):
        spread.save_roster("critic", [ROW["claude"], ROW["claude"]])
    with pytest.raises(spread.RosterRefused, match="at least one"):
        spread.save_roster("haskap", [])
    with pytest.raises(spread.RosterRefused, match="no such agent"):
        spread.save_roster("nobody", [ROW["claude"]])
