# tests/haskap_agents/test_spread.py
# Purpose: Checks every agent's roster of models, the general Spread models switch and each
#   agent's own pill (harness.haskap_agents.spread) offline:
#   every built-in agent's default roster from the connected plans and local models (no paid
#   model, several families, following what is connected until edited); without Spread an agent
#   uses the first available model of its roster (an emptied roster: the cross-family choice of
#   before); with Spread on each agent whose own pill is on takes the first model of a family no
#   one here uses yet (Haskap's first, then the guests in the order they joined, then the plan's
#   steps, which follow Haskap's pill), says so on its join line, stays on its first model with a
#   quiet line when no other family is connected, picks a pay-per-use model only from its own
#   roster, and everyone picks again when Haskap's model changes; an agent whose pill is off says
#   "Spread off for this agent"; the general switch off means no agent spreads; every
#   conversation follows the general switch (a conversation has no Spread setting of its own: an
#   old record's "spread" or its plan's "spread reviewers" answer is not read, and nothing
#   writes one); rosters and pills are saved per agent.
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


# Returns: A conversation with a proposed plan, the general switch then set ``on`` (Spread
#   follows it in every conversation).
def _conv(tmp_path, *, on=True):
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    view = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    spread.set_general(on)
    return view["id"]


# Everyone in conversation ``cid`` picks again, as when Haskap's model changes (spread.repick).
# Returns: Its view.
def _repick(cid, tmp_path, available):
    from harness.haskap_agents.conversation import load

    conv = load(planner.Planner, cid, tmp_path)
    for line in spread.repick(conv, available):
        conv.add("system", line)
    conv.save()
    return planner.get(cid, root=tmp_path)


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


# Without Spread: the first available model of the roster; a list the person emptied is the
# cross-family choice of before, and the join line is as before.
def test_without_spread_the_roster_s_first_available_model(tmp_path):
    spread.save_roster("critic", [])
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


# The plan's steps take their families after Haskap's, each recorded on its step; with the
# general switch off the models Spread recorded are taken back.
def test_plan_steps_spread_and_are_recorded(tmp_path):
    spread.set_general(True)
    doc = {"connection": CLAUDE, "guests": [],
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
    spread.set_general(False)
    spread.assign_steps(doc, [CLAUDE, CHATGPT])
    assert all("model" not in s and "spread" not in s for s in doc["plan"])
    assert planner.modifiers_of(doc) == []


# A conversation saved while the message box had a Spread models pill (its own "spread"), or an
# old plan's "spread reviewers" answer: neither is read, since nothing shows or changes them now;
# the person's general switch decides, the same for every conversation.
def test_an_old_conversation_s_own_choice_is_not_read(tmp_path):
    for old in ({"spread": True}, {"setup": {"spread_reviewers": True}},
                {"spread": True, "setup": {"spread_reviewers": True}}):
        assert not spread.is_on(old) and planner.modifiers_of(old) == [], old
        assert "Spread models" not in planner.chips_of(old), old
    assert not spread.is_on({})
    spread.set_general(True)
    assert spread.is_on({}) and ap.spread_choice()
    for old in ({"spread": False}, {"setup": {"spread_reviewers": False}}):
        assert spread.is_on(old) and planner.modifiers_of(old) == [
            {"kind": "spread_reviewers", "settings": {"models": []}}], old
        assert planner.chips_of(old) == ["Spread models"], old
    # The earlier global switch is read as the general switch until that is set.
    ap.set_spread_reviewers(False)
    assert ap.spread_choice() is True


# Haskap no longer asks whether to spread the reviewers: the general switch decides.
def test_haskap_cannot_ask_the_old_spread_question(tmp_path):
    old = {"questions": [{"question": "Spread reviewers?", "sets": "spread_reviewers",
                          "options": [{"label": "Yes", "value": "on"},
                                      {"label": "No", "value": "off"}]}]}
    op, made = opener([[("call", "ask_questions", old), ("text", "?")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    res = made[0].results[0]
    assert res["isError"] and "sets is one of" in res["content"][0]["text"]
    assert "spread_reviewers" not in res["content"][0]["text"]


# The general switch is a saved setting every conversation follows; no conversation has a Spread
# setting of its own, and nothing sets one (no per-conversation setter, no "spread" at creation).
def test_every_conversation_follows_the_general_switch(tmp_path):
    spread.set_general(True)
    assert ap.spread_choice() is True and spread.general() is True
    op, _made = opener([[("text", "Hi")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert "spread" not in view, "no choice of its own: it follows the general switch"
    assert spread.is_on(planner.get(view["id"], root=tmp_path))
    spread.set_general(False)
    assert not spread.is_on(planner.get(view["id"], root=tmp_path))
    assert not hasattr(planner, "set_spread") and not hasattr(spread, "set_on")
    for conv in (planner.create("y", CLAUDE, root=tmp_path),
                 planner.create_for_call(CLAUDE, root=tmp_path)):
        assert "spread" not in conv.doc and not spread.is_on(conv.doc)
    with pytest.raises(TypeError):
        planner.create("z", CLAUDE, root=tmp_path, spread=True)
    spread.set_general(True)
    assert spread.is_on(planner.create("w", CLAUDE, root=tmp_path).doc)


# Each agent's own pill is saved with the person's settings, on unless turned off; an agent
# that is not one is refused.
def test_each_agent_s_pill_is_saved_and_on_by_default():
    assert all(spread.takes_part(a) for a in ("haskap", "critic", "reviewer", "spec"))
    assert spread.state() == {"general": False, "agents": {}}
    spread.set_takes_part("critic", False)
    assert ap.spread_agent("critic") is False and not spread.takes_part("critic")
    assert spread.takes_part("reviewer") and spread.state()["agents"] == {"critic": False}
    spread.set_takes_part("spec", False)
    assert not spread.takes_part("haskap") and ap.spread_agents()["haskap"] is False
    spread.set_takes_part("critic", True)
    assert spread.takes_part("critic")
    with pytest.raises(spread.RosterRefused, match="no such agent"):
        spread.set_takes_part("nobody", False)


# The general switch on, the Critic's pill off: the Critic stays on the first available model of
# its list and says so; the Reviewer still spreads, away from Haskap's and the Critic's family.
# With the pill back on, the next time everyone picks again the Critic spreads too.
def test_an_agent_whose_pill_is_off_does_not_spread(tmp_path):
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"]])
    spread.set_takes_part("critic", False)
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    critic = view["guests"][0]
    assert critic["connection"] == CLAUDE and not critic["spread"] and critic["spread_off"]
    assert critic["why"] == "Spread off for this agent: its first model that is available"
    assert _notices(view)[-1] == "Critic joined the conversation"
    view = groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT], root=tmp_path)
    rev = view["guests"][1]
    assert rev["connection"] == CHATGPT and rev["spread"] and "spread_off" not in rev
    assert rev["why"] == "spread: a different family from Haskap and Critic"
    # Back on: everyone picks again, the Critic now spreads too and the mark is gone.
    spread.set_takes_part("critic", True)
    view = _repick(cid, tmp_path, [CLAUDE, CHATGPT])
    critic = view["guests"][0]
    assert critic["connection"] == CHATGPT and critic["spread"] and "spread_off" not in critic


# The general switch off: no agent spreads, whatever its own pill says.
def test_the_general_switch_off_means_no_agent_spreads(tmp_path):
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.set_general(False)
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    critic = view["guests"][0]
    assert critic["connection"] == CLAUDE and not critic["spread"] and "spread_off" not in critic
    assert critic["why"] == "its first model that is available"
    doc = {"connection": CLAUDE, "guests": [], "plan": [{"n": 1, "entry": "a"}]}
    spread.assign_steps(doc, [CLAUDE, CHATGPT], works=lambda s, r: True, calls=lambda s: True)
    assert doc["plan"][0] == {"n": 1, "entry": "a"}


# A plan's steps follow Haskap's own pill: off, with Spread on, each step that calls a model says
# "Spread off for this agent" where Spread's reason is said, and runs on the run's own model;
# back on, they spread again and the mark is gone.
def test_plan_steps_follow_haskap_s_pill(tmp_path):
    spread.set_general(True)
    doc = {"connection": CLAUDE, "guests": [],
           "plan": [{"n": 1, "entry": "a"}, {"n": 2, "entry": "b"}, {"n": 3, "entry": "c"}]}
    calls = lambda s: s["entry"] != "c"  # noqa: E731 - step 3 calls no model
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True, calls=calls)
    assert doc["plan"][0]["model"] == CHATGPT
    spread.set_takes_part("haskap", False)
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True, calls=calls)
    s1, s2, s3 = doc["plan"]
    assert s1 == {"n": 1, "entry": "a", "spread_off": True, "model_why": spread.OFF_FOR_AGENT}
    assert s2["spread_off"] and "model" not in s2 and s3 == {"n": 3, "entry": "c"}
    assert [m for m in planner.modifiers_of(doc) if m["kind"] == "model"] == []
    from harness.haskap_agents import ledger

    led = ledger.update("planner-00000000000000aa", {
        "kind": "plan", "task_version": 1, "setup": {}, "connection": CLAUDE,
        "steps": [{**s, "entry_point": "x"} for s in doc["plan"]]}, root=tmp_path)
    row = led["plan"]["steps"][0]
    assert row["spread_off"] and row["why"]["model"] == spread.OFF_FOR_AGENT
    spread.set_takes_part("haskap", True)
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True, calls=calls)
    assert doc["plan"][0]["model"] == CHATGPT and "spread_off" not in doc["plan"][0]
    assert doc["plan"][0]["model_why"] == "spread: a different family from Haskap"


# Every built-in agent starts with a real roster built from the connected plans and local models
# (as Haskap's default chain is), never a pay-per-use model, a family other than Haskap's first
# and several families when several are connected; it follows what is connected until the person
# edits it, then theirs is kept; the default list comes back when they ask for it.
def test_every_built_in_agent_has_a_default_roster(monkeypatch):
    from harness.runtime.recommend import Option

    caps = frozenset({"tool_calls", "vision", "long_context", "reasoning", "text"})

    def o(route, model, fam, billing="subscription", i=0):
        return Option(route=route, model=model, family=fam, billing=billing, caps=caps,
                      context=400000, order=i)

    plans = [o("claude-code", "anthropic/claude-opus-5-5", "anthropic", i=1),
             o("claude-code", "anthropic/claude-sonnet-5-5", "anthropic", i=2),
             o("chatgpt", "openai/gpt-6.1-sol", "openai", i=3),
             o("chatgpt", "openai/gpt-6-astra", "openai", i=4),
             o("kimi-code", "kimi-code/k3", "moonshot", i=5)]
    paid = [o("openrouter", "openrouter/google/gemini-4-argon", "google", "api", 6),
            o("anthropic", "anthropic/claude-opus-5-5", "anthropic", "api", 7)]
    local = [o("local", "local/qwen3-coder", "qwen", "local", 8)]
    now = {"opts": plans + paid + local}
    monkeypatch.setattr(spread, "default_options", lambda rts=None: list(now["opts"]))
    ap.save("spec", ROW["claude"], [])
    for gid in groupchat.GUESTS:
        rows = spread.roster(gid)
        refs = [spread.ref_of(r) for r in rows]
        assert rows and spread.follows_default(gid), gid
        assert not any(spread.is_paid(x) for x in refs), (gid, refs)
        assert not any(x.startswith(("openrouter/", "anthropic/")) for x in refs), (gid, refs)
        assert spread.family(refs[0]) != "anthropic", (gid, refs)
        assert {spread.family(x) for x in refs[:3]} >= {"openai", "anthropic", "moonshot"}, refs
        assert "local/qwen3-coder" in refs, (gid, refs)
        assert len(refs) <= ap.POSITIONS
    # The Critic's default as View agent shows it.
    v = spread.roster_view("critic")
    assert v[0]["ref"] == "chatgpt/gpt-6.1-sol" and v[0]["name"] and v[0]["plan"]
    # It follows what is connected: ChatGPT signed out, its models leave the default.
    now["opts"] = [x for x in plans + paid + local if x.route != "chatgpt"]
    assert not any(r["route"] == "chatgpt" for r in spread.roster("critic"))
    assert spread.family(spread.ref_of(spread.roster("critic")[0])) == "moonshot"
    # Nothing free connected: empty, and said as the default's.
    now["opts"] = paid
    assert spread.roster("critic") == [] and spread.follows_default("critic")
    # Edited: kept as the person left it, whatever is connected.
    now["opts"] = plans + paid + local
    assert spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]]) == [
        ROW["claude"], ROW["chatgpt"]]
    now["opts"] = paid
    assert spread.roster("critic") == [ROW["claude"], ROW["chatgpt"]]
    assert not spread.follows_default("critic")
    # Back to the default list on request.
    now["opts"] = plans
    assert spread.save_roster("critic", None)[0]["route"] == "chatgpt"
    assert spread.follows_default("critic")
    # A guest's default for a conversation avoids Haskap's family there.
    assert spread.family(spread.ref_of(spread.roster("critic", CHATGPT)[0])) != "openai"


# Rosters are kept per agent: a guest's with the person's settings, Haskap's as its profile's
# chain, an agent of the person's as its own; refused in plain words.
def test_rosters_are_saved_per_agent():
    assert spread.save_roster("critic", [ROW["chatgpt"], ROW["claude"]]) == [
        ROW["chatgpt"], ROW["claude"]]
    assert ap.guest_roster("critic") == [ROW["chatgpt"], ROW["claude"]]
    assert ap.guest_roster_saved("reviewer") is None and spread.follows_default("reviewer")
    v = spread.roster_view("critic")
    assert [r["ref"] for r in v] == [CHATGPT, CLAUDE] and not v[0]["paid"] and v[0]["name"]
    assert spread.save_roster("critic", []) == [] and spread.roster("critic") == []
    assert ap.guest_roster_saved("critic") == [] and not spread.follows_default("critic")
    with pytest.raises(spread.RosterRefused, match="twice"):
        spread.save_roster("critic", [ROW["claude"], ROW["claude"]])
    with pytest.raises(spread.RosterRefused, match="at least one"):
        spread.save_roster("haskap", [])
    with pytest.raises(spread.RosterRefused, match="no such agent"):
        spread.save_roster("nobody", [ROW["claude"]])
