# tests/haskap_agents/test_spread.py
# Purpose: Checks every agent's roster of models and each agent's own Spread models pill
#   (harness.haskap_agents.spread) offline: every built-in agent's default roster from the
#   connected plans and local models (no paid model, several families, following what is
#   connected until edited); with its pill off an agent uses the first available model of its
#   roster (an emptied roster: the cross-family choice of before) and says "Spread off for this
#   agent"; with it on (the default) it takes the first model of its list whose family no other
#   agent in the conversation uses, counting every other agent whether or not they spread (100
#   agents on Claude: it takes the first model on its list that isn't Claude), says so on its join
#   line, takes the least-used family with a quiet line when every family on its list is in use,
#   keeps a family no one else uses (no flip-flop), picks a pay-per-use model only from its own
#   roster; everyone picks again when Haskap's model changes and when a pill or the button for
#   all changes (the open conversations, with a quiet line); the plan's steps follow Haskap's
#   pill; the button for all sets every pill; an earlier general switch saved off turns every
#   pill off once and is dropped; there is no general switch and a conversation has no Spread
#   setting of its own; rosters and pills are saved per agent. Hermetic: what this computer has
#   installed or signed in to never decides a pick (the connected models, the default lists and
#   whether a plan's steps call a model are fixed per test).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import conversation, groupchat, hosting, planner, spread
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
    # What this computer has installed and signed in to never decides a pick here: nothing is
    # connected unless a test says what is (connected_refs), a built-in agent's default list is
    # built from nothing, and a conversation's plan steps call no model unless a test says so
    # (steps whose entries are installed would otherwise take families of their own).
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [])
    monkeypatch.setattr(spread, "default_options", lambda rts=None: [])
    no_model = lambda s: False  # noqa: E731
    monkeypatch.setattr(spread, "_step_calls_model", no_model)
    monkeypatch.setattr(spread.assign_steps, "__kwdefaults__",
                        {"works": lambda s, r: False, "calls": no_model})
    # No conversation left open by another test picks again here.
    was = dict(conversation._LIVE)
    conversation._LIVE.clear()
    yield
    conversation._LIVE.clear()
    conversation._LIVE.update(was)


# Returns: A conversation's id, after Haskap proposed its plan.
def _conv(tmp_path):
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    return planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]


# Everyone in conversation ``cid`` picks again, as when Haskap's model changes (spread.repick).
# Returns: (its view, the quiet lines).
def _repick(cid, tmp_path, available):
    conv = conversation.load(planner.Planner, cid, tmp_path)
    lines = spread.repick(conv, available)
    for line in lines:
        conv.add("system", line)
    conv.save()
    return planner.get(cid, root=tmp_path), lines


def _notices(view):
    return [m["text"] for m in view["messages"] if m["who"] == "system"]


# A conversation record of Haskap on Claude with ``n`` other agents on Claude.
def _crowd(n):
    return {"connection": CLAUDE, "plan": [],
            "guests": [{"id": f"g{i}", "name": f"Agent {i}", "connection": CLAUDE,
                        "family": "anthropic"} for i in range(n)]}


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


# 100 agents on Claude: an agent with its pill on takes the first model on its list that isn't
# Claude, whatever the others are on and whether or not they spread.
def test_with_100_claude_agents_one_with_its_pill_on_picks_a_non_claude_model():
    used = [("Haskap", "anthropic")] + [(f"Agent {i}", "anthropic") for i in range(99)]
    got = spread.pick([ROW["claude"], ROW["chatgpt"], ROW["kimi"]], used, usable=lambda r: True,
                      spread=True)
    assert got.connection == CHATGPT and got.spread and not got.stays
    assert got.why == "spread: a different family from Haskap"
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    row = spread.choose_guest(_crowd(100), "critic", [CLAUDE, CHATGPT])
    assert row["connection"] == CHATGPT and row["spread"] and row["cross_family"], row
    assert "spread_off" not in row and spread.takes_part("critic")


# With its pill off, an agent takes the first available model on its list, and says so.
def test_with_its_pill_off_an_agent_uses_the_first_model_on_its_list():
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.set_takes_part("critic", False)
    row = spread.choose_guest(_crowd(100), "critic", [CLAUDE, CHATGPT])
    assert row["connection"] == CLAUDE and not row["spread"] and row["spread_off"], row
    assert row["why"] == "Spread off for this agent: its first model that is available"


# Every family on its list in use: it takes the one the fewest others use (its list's order
# breaking a tie), and a quiet line says so.
def test_every_family_in_use_gives_the_least_used_one_and_the_quiet_line(tmp_path):
    rows = [ROW["claude"], ROW["chatgpt"], ROW["kimi"]]
    used = [("Haskap", "anthropic"), ("A", "anthropic"), ("B", "openai"), ("C", "openai"),
            ("D", "moonshot")]
    got = spread.pick(rows, used, usable=lambda r: True, spread=True)
    assert (got.connection, got.stays, got.spread) == (KIMI, True, True)
    assert got.why == spread.LEAST_USED
    tie = spread.pick(rows, used[:1] + used[2:3] + used[4:], usable=lambda r: True, spread=True)
    assert tie.connection == CLAUDE and tie.stays, "a tie: the first on its list"
    # In a conversation: the Critic takes ChatGPT; the Reviewer, with only Claude and ChatGPT on
    # its list, finds both in use and takes the first of the least used, said quietly.
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"]])
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    critic = view["guests"][0]
    assert critic["connection"] == CHATGPT and critic["spread"] and not critic["stays"]
    assert critic["why"].startswith("spread: a different family from Haskap")
    assert _notices(view)[-1] == f"Critic joined · on {spread.name_of(CHATGPT)} (spread)"
    view = groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT], root=tmp_path)
    rev = view["guests"][1]
    assert rev["stays"] and rev["why"] == spread.LEAST_USED
    assert _notices(view)[-2:] == [
        "Reviewer joined the conversation",
        (f"Reviewer is on {spread.name_of(rev['connection'])}: every model family on its list "
         "is in use, so it takes the one fewest others use")]


# An agent already on a family no one else uses keeps it: picking again moves no one and says
# nothing, and the rule keeps the model held even when an earlier one on its list is free too.
def test_agents_keep_their_family_and_do_not_flip_flop(tmp_path, monkeypatch):
    # (A pill's change makes this open conversation pick again on what is connected.)
    monkeypatch.setattr(hosting, "connected_refs",
                        lambda prefer="", paid=False: [CLAUDE, CHATGPT, KIMI])
    rows =[ROW["claude"], ROW["chatgpt"], ROW["kimi"]]
    held = spread.pick(rows, [("Haskap", "anthropic")], usable=lambda r: True, spread=True,
                       keep=KIMI)
    assert held.connection == KIMI and not held.stays
    spread.save_roster("critic", rows)
    spread.save_roster("reviewer", rows)
    cid = _conv(tmp_path)
    groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT, KIMI], root=tmp_path)
    view = groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT, KIMI], root=tmp_path)
    first = [g["connection"] for g in view["guests"]]
    assert first == [CHATGPT, KIMI], first
    for _ in range(3):
        view, lines = _repick(cid, tmp_path, [CLAUDE, CHATGPT, KIMI])
        assert [g["connection"] for g in view["guests"]] == first and lines == []
    # The Critic leaves Spread (first on its list: Claude) and comes back: the Reviewer keeps
    # Kimi throughout, and the Critic takes the free family again.
    spread.set_takes_part("critic", False)
    view, _ = _repick(cid, tmp_path, [CLAUDE, CHATGPT, KIMI])
    assert [g["connection"] for g in view["guests"]] == [CLAUDE, KIMI]
    spread.set_takes_part("critic", True)
    view, _ = _repick(cid, tmp_path, [CLAUDE, CHATGPT, KIMI])
    assert [g["connection"] for g in view["guests"]] == [CHATGPT, KIMI]


# Turning a pill, or the button for all, makes the agents of the open conversations pick again,
# each move said by a quiet line; a conversation where nothing moves is not saved again.
def test_toggling_a_pill_or_the_button_makes_open_conversations_pick_again(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CHATGPT
    conv = conversation.load(planner.Planner, cid, tmp_path)
    conversation._LIVE[cid] = conv
    spread.set_takes_part("critic", False)
    view = planner.get(cid, root=tmp_path)
    assert view["guests"][0]["connection"] == CLAUDE and view["guests"][0]["spread_off"]
    assert _notices(view)[-1] == f"Critic is now on {spread.name_of(CLAUDE)}"
    spread.set_all(True)
    view = planner.get(cid, root=tmp_path)
    assert view["guests"][0]["connection"] == CHATGPT and "spread_off" not in view["guests"][0]
    assert _notices(view)[-1] == f"Critic is now on {spread.name_of(CHATGPT)} (spread)"
    at = view["updated"]
    assert spread.repick_open() == 0, "nothing moved: nothing saved"
    assert planner.get(cid, root=tmp_path)["updated"] == at


# The button for all sets every listed agent's pill (Haskap, the built-in agents, the person's
# own); with some on and some off the page's button turns them all on.
def test_the_button_for_all_sets_every_pill_and_mixed_turns_all_on():
    ids = spread.agent_ids()
    assert ids[0] == "haskap" and set(groupchat.GUESTS) <= set(ids)
    got = spread.set_all(False)
    assert got == {"agents": {a: False for a in ids}}
    assert not any(spread.takes_part(a) for a in ids)
    spread.set_takes_part("critic", True)
    pills = spread.state()["agents"]
    assert 0 < sum(pills.values()) < len(pills), "mixed"
    # Mixed: the button turns every pill on.
    got = spread.set_all(not all(pills.values()))
    assert all(got["agents"].values()) and all(spread.takes_part(a) for a in ids)


# An earlier build's general switch saved off turns every pill off, once; saved on it keeps the
# pills as they are; either way it is dropped.
@pytest.mark.parametrize("was", [False, True])
def test_a_saved_general_switch_is_migrated_once(was):
    ap._write(ap.profiles_raw(), {"spread_models": was, "spread_agents": {"critic": False},
                                  "spread_reviewers": True})
    pills = spread.state()["agents"]
    assert "spread_models" not in ap.settings() and ap.settings()["spread_reviewers"] is True
    if was:
        assert pills["critic"] is False and all(v for k, v in pills.items() if k != "critic")
    else:
        assert not any(pills.values()), pills
    # Once: a pill turned on afterwards stays on.
    spread.set_takes_part("reviewer", True)
    assert spread.takes_part("reviewer") and spread.state()["agents"]["reviewer"] is True


# There is no general switch: an agent spreads only when its own pill is on; a conversation has
# no Spread setting of its own and nothing sets one.
def test_there_is_no_general_switch_only_each_agent_s_pill(tmp_path):
    for gone in ("general", "set_general"):
        assert not hasattr(spread, gone), gone
    assert not hasattr(ap, "spread_choice") and not hasattr(ap, "set_spread_choice")
    op, _made = opener([[("text", "Hi")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert "spread" not in view, "no choice of its own"
    assert spread.is_on(view), "Haskap's own pill, on by default"
    spread.set_takes_part("haskap", False)
    assert not spread.is_on(view) and spread.anyone({"guests": [{"id": "critic"}]})
    spread.set_takes_part("critic", False)
    assert not spread.anyone({"guests": [{"id": "critic"}]})
    assert not hasattr(planner, "set_spread") and not hasattr(spread, "set_on")
    with pytest.raises(TypeError):
        planner.create("z", CLAUDE, root=tmp_path, spread=True)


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


# With its pill off: the first available model of the roster; a list the person emptied is the
# cross-family choice of before, and the join line is as before.
def test_with_its_pill_off_the_roster_s_first_available_model(tmp_path):
    spread.save_roster("critic", [])
    spread.set_takes_part("critic", False)
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CHATGPT and not view["guests"][0]["spread"]
    assert _notices(view)[-1] == "Critic joined the conversation"
    groupchat.dismiss(cid, "critic", root=tmp_path)
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert view["guests"][0]["connection"] == CLAUDE
    assert view["guests"][0]["why"] == "Spread off for this agent: its first model that is available"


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
    assert view["guests"][0]["why"].startswith("spread: a different family from Haskap")


# The plan's steps take families no other agent uses, each recorded on its step; with Haskap's
# pill off the models Spread recorded are taken back and each step says so.
def test_plan_steps_spread_and_are_recorded():
    doc = {"connection": CLAUDE, "guests": [],
           "plan": [{"n": 1, "entry": "a"}, {"n": 2, "entry": "b"}, {"n": 3, "entry": "c"}]}
    calls = lambda s: s["entry"] != "c"  # noqa: E731 - step 3 calls no model
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True, calls=calls)
    s1, s2, s3 = doc["plan"]
    assert (s1["model"], s1["spread"]) == (CHATGPT, True)
    assert s1["model_why"] == "spread: a different family from Haskap"
    assert s2["model"] == KIMI and s2["model_why"] == ("spread: a different family from Haskap "
                                                       "and step 1")
    assert "model" not in s3
    mods = planner.modifiers_of(doc)
    assert {"kind": "model", "step": "s1-a", "settings": {"model": CHATGPT}} in mods
    assert mods[0] == {"kind": "spread_reviewers", "settings": {"models": []}}
    # Again: each step keeps its family.
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True, calls=calls)
    assert [s.get("model") for s in doc["plan"]] == [CHATGPT, KIMI, None]
    # Two families only: step 2 finds both in use and takes the least used, Haskap's own (the
    # run's model: no model of its own), saying why.
    spread.assign_steps(doc, [CLAUDE, CHATGPT], works=lambda s, r: True, calls=calls)
    assert doc["plan"][0]["model"] == CHATGPT and "model" not in doc["plan"][1]
    assert doc["plan"][1]["stays"] and doc["plan"][1]["model_why"] == spread.LEAST_USED
    assert [m["step"] for m in planner.modifiers_of(doc) if m["kind"] == "model"] == ["s1-a"]
    spread.set_takes_part("haskap", False)
    spread.assign_steps(doc, [CLAUDE, CHATGPT], works=lambda s, r: True, calls=calls)
    assert all("model" not in s and "spread" not in s for s in doc["plan"])
    assert planner.modifiers_of(doc) == []


# A step counts the guests here, and a guest counts the steps: with the Critic on ChatGPT, the
# first step takes Kimi.
def test_steps_and_guests_count_each_other():
    doc = {"connection": CLAUDE, "plan": [{"n": 1, "entry": "a"}],
           "guests": [{"id": "critic", "name": "Critic", "family": "openai",
                       "connection": CHATGPT}]}
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True,
                        calls=lambda s: True)
    assert doc["plan"][0]["model"] == KIMI
    assert doc["plan"][0]["model_why"] == "spread: a different family from Haskap and Critic"
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"], ROW["kimi"]])
    row = spread.choose_guest(doc, "reviewer", [CLAUDE, CHATGPT, KIMI])
    assert row["stays"], "Claude, ChatGPT and Kimi are all in use here"


# A conversation saved while the message box had a Spread models pill (its own "spread"), or an
# old plan's "spread reviewers" answer: neither is read; Haskap's own pill decides.
def test_an_old_conversation_s_own_choice_is_not_read():
    spread.set_takes_part("haskap", False)
    for old in ({"spread": True}, {"setup": {"spread_reviewers": True}},
                {"spread": True, "setup": {"spread_reviewers": True}}):
        assert not spread.is_on(old) and planner.modifiers_of(old) == [], old
        assert "Spread models" not in planner.chips_of(old), old
    spread.set_takes_part("haskap", True)
    for old in ({"spread": False}, {"setup": {"spread_reviewers": False}}):
        assert spread.is_on(old) and planner.modifiers_of(old) == [
            {"kind": "spread_reviewers", "settings": {"models": []}}], old
        assert planner.chips_of(old) == ["Spread models"], old


# Haskap no longer asks whether to spread the reviewers: each agent's pill decides.
def test_haskap_cannot_ask_the_old_spread_question(tmp_path):
    old = {"questions": [{"question": "Spread reviewers?", "sets": "spread_reviewers",
                          "options": [{"label": "Yes", "value": "on"},
                                      {"label": "No", "value": "off"}]}]}
    op, made = opener([[("call", "ask_questions", old), ("text", "?")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    res = made[0].results[0]
    assert res["isError"] and "sets is one of" in res["content"][0]["text"]
    assert "spread_reviewers" not in res["content"][0]["text"]


# Each agent's own pill is saved with the person's settings, on unless turned off; an agent
# that is not one is refused.
def test_each_agent_s_pill_is_saved_and_on_by_default():
    assert all(spread.takes_part(a) for a in ("haskap", "critic", "reviewer", "spec"))
    assert all(spread.state()["agents"].values())
    spread.set_takes_part("critic", False)
    assert ap.spread_agent("critic") is False and not spread.takes_part("critic")
    assert spread.takes_part("reviewer") and spread.state()["agents"]["critic"] is False
    spread.set_takes_part("spec", False)
    assert not spread.takes_part("haskap") and ap.spread_agents()["haskap"] is False
    spread.set_takes_part("critic", True)
    assert spread.takes_part("critic")
    with pytest.raises(spread.RosterRefused, match="no such agent"):
        spread.set_takes_part("nobody", False)


# The Critic's pill off: it stays on the first available model of its list and says so; the
# Reviewer still spreads, away from Haskap's and the Critic's family. With the pill back on,
# the next time everyone picks again the Critic spreads too.
def test_an_agent_whose_pill_is_off_does_not_spread(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "connected_refs",
                        lambda prefer="", paid=False: [CLAUDE, CHATGPT, KIMI])
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"], ROW["kimi"]])
    spread.set_takes_part("critic", False)
    cid = _conv(tmp_path)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT, KIMI], root=tmp_path)
    critic = view["guests"][0]
    assert critic["connection"] == CLAUDE and not critic["spread"] and critic["spread_off"]
    assert critic["why"] == "Spread off for this agent: its first model that is available"
    assert _notices(view)[-1] == "Critic joined the conversation"
    view = groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT, KIMI], root=tmp_path)
    rev = view["guests"][1]
    assert rev["connection"] == CHATGPT and rev["spread"] and "spread_off" not in rev
    spread.set_takes_part("critic", True)
    view, _ = _repick(cid, tmp_path, [CLAUDE, CHATGPT, KIMI])
    critic = view["guests"][0]
    assert critic["connection"] == KIMI and critic["spread"] and "spread_off" not in critic
    assert view["guests"][1]["connection"] == CHATGPT, "the Reviewer keeps its family"


# A plan's steps follow Haskap's own pill: off, each step that calls a model says "Spread off
# for this agent" where Spread's reason is said, and runs on the run's own model; back on, they
# spread again and the mark is gone.
def test_plan_steps_follow_haskap_s_pill(tmp_path):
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
