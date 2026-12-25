# tests/haskap_agents/test_spread.py
# Purpose: Checks every agent's roster of models and Spread models (harness.haskap_agents.spread)
#   offline: every built-in agent's default roster from the connected plans and local models (no
#   paid model, several families, following what is connected until edited). The chat's switch is
#   off until the person turns it on: an agent then uses the first available model of its roster
#   (an emptied roster: the cross-family choice of before); on, it takes the first model of its
#   list whose family no other agent in the conversation uses, counting every other agent whether
#   or not they spread (100 agents on Claude: it takes the first model on its list that isn't
#   Claude), says so on its join line, takes the least-used family with a quiet line when every
#   family on its list is in use, keeps a family no one else uses (no flip-flop), and picks a
#   pay-per-use model only from its own roster. The agents pick again when Haskap's model or the
#   switch changes. A plan's steps follow the plan card's own switch, which is separate; no agent
#   has a switch of its own. Hermetic: what this computer has
#   installed or signed in to never decides a pick (the connected models, the default lists and
#   whether a plan's steps call a model are fixed per test).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import install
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
    no_model = lambda s: False
    monkeypatch.setattr(spread, "_step_calls_model", no_model)
    monkeypatch.setattr(spread.assign_steps, "__kwdefaults__",
                        {"works": lambda s, r: False, "calls": no_model})
    # No conversation left open by another test picks again here.
    was = dict(conversation._LIVE)
    conversation._LIVE.clear()
    yield
    conversation._LIVE.clear()
    conversation._LIVE.update(was)


# Returns: A conversation's id, after Haskap proposed its plan, with its Spread models ``on``.
def _conv(tmp_path, on=True):
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    if on:
        groupchat.set_chat(cid, spread_on=True, root=tmp_path)
    return cid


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
    return {"connection": CLAUDE, "plan": [], "chat_spread": True,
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


# 100 agents on Claude: with the chat's switch on, an agent takes the first model on its list that
# isn't Claude, whatever the others are on; with it off, the first available model on its list.
def test_with_100_claude_agents_one_that_spreads_picks_a_non_claude_model():
    used = [("Haskap", "anthropic")] + [(f"Agent {i}", "anthropic") for i in range(99)]
    got = spread.pick([ROW["claude"], ROW["chatgpt"], ROW["kimi"]], used, usable=lambda r: True,
                      spread=True)
    assert got.connection == CHATGPT and got.spread and not got.stays
    assert got.why == "spread: a different family from Haskap"
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    row = spread.choose_guest(_crowd(100), "critic", [CLAUDE, CHATGPT])
    assert row["connection"] == CHATGPT and row["spread"] and row["cross_family"], row
    row = spread.choose_guest({**_crowd(100), "chat_spread": False}, "critic", [CLAUDE, CHATGPT])
    assert row["connection"] == CLAUDE and not row["spread"], row
    assert row["why"] == "its first model that is available"


# Every family on its list in use: it takes the one the fewest others use (its list's order
# breaking a tie), and its one quiet line keeps why (the page's tip on its model).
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
    joined = view["messages"][-1]
    assert joined["text"] == "Reviewer joined the conversation" and joined["join"]
    assert joined["model"] == spread.name_of(rev["connection"]) and joined["why"] == spread.LEAST_USED
    assert spread.stays_line("Reviewer", rev) == (
        f"Reviewer shares {spread.name_of(rev['connection'])} with another agent here: every "
        "model on its list is already in use")


# An agent already on a family no one else uses keeps it: picking again moves no one and says
# nothing, and the rule keeps the model held even when an earlier one on its list is free too.
def test_agents_keep_their_family_and_do_not_flip_flop(tmp_path, monkeypatch):
    # (The switch makes this conversation's agents pick again on what is connected.)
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


# The chat's switch, in its In this chat panel: off when a chat starts; turned on, its agents pick
# again and each move is said by a quiet line; off again, each uses the first available model of its
# list. The plan's own switch is another, and neither moves with the other.
def test_the_chats_switch_makes_its_agents_pick_again_and_is_not_the_plans(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    cid = _conv(tmp_path, on=False)
    view = groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    assert not spread.chat_on(view) and view["guests"][0]["connection"] == CLAUDE
    view = groupchat.set_chat(cid, spread_on=True, root=tmp_path)
    assert spread.chat_on(view) and view["guests"][0]["connection"] == CHATGPT
    assert _notices(view)[-1] == f"Critic is now on {spread.name_of(CHATGPT)} (spread)"
    assert not spread.is_on(view), "the plan's own switch stays off"
    assert not any(s.get("spread") for s in view["plan"])
    view = groupchat.set_chat(cid, spread_on=False, root=tmp_path)
    assert view["guests"][0]["connection"] == CLAUDE and "chat_spread" not in view
    assert _notices(view)[-1] == f"Critic is now on {spread.name_of(CLAUDE)}"
    spread.set_on(view, True, [CLAUDE, CHATGPT])
    assert spread.is_on(view) and not spread.chat_on(view)
    assert view["guests"][0]["connection"] == CLAUDE
    with pytest.raises(ValueError):
        groupchat.set_chat(cid, spread_on="yes", root=tmp_path)


# There is no switch per agent and none for all.
def test_no_agent_has_a_spread_setting_of_its_own():
    for gone in ("takes_part", "set_takes_part", "set_all", "state", "pill_ids", "repick_open"):
        assert not hasattr(spread, gone), gone
    for gone in ("spread_agent", "spread_agents", "set_spread_agent", "effort_agents",
                 "acting_agents"):
        assert not hasattr(ap, gone), gone
    assert spread.agent_ids()[0] == "haskap" and set(groupchat.GUESTS) <= set(spread.agent_ids())
    assert not spread.anyone({"guests": [{"id": "critic"}]})
    assert spread.anyone({"guests": [{"id": "critic"}], "chat_spread": True})
    assert not spread.anyone({"guests": [], "chat_spread": True})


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


# With the switch off: the first available model of the roster; a list the person emptied is the
# cross-family choice of before.
def test_with_spread_off_the_roster_s_first_available_model(tmp_path):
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
    assert view["guests"][0]["why"].startswith("spread: a different family from Haskap")


# With Spread on for the plan its steps take families no other agent uses, each recorded on its step;
# with it off again the models Spread recorded are taken back.
def test_plan_steps_spread_and_are_recorded():
    doc = {"connection": CLAUDE, "guests": [], "plan_spread": True,
           "plan": [{"n": 1, "entry": "a"}, {"n": 2, "entry": "b"}, {"n": 3, "entry": "c"}]}
    calls = lambda s: s["entry"] != "c"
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
    doc.pop("plan_spread")
    spread.assign_steps(doc, [CLAUDE, CHATGPT], works=lambda s, r: True, calls=calls)
    assert all(set(s) == {"n", "entry"} for s in doc["plan"])
    assert planner.modifiers_of(doc) == []


# A step counts the guests here, and a guest counts the steps: with the Critic on ChatGPT, the
# first step takes Kimi.
def test_steps_and_guests_count_each_other():
    doc = {"connection": CLAUDE, "plan": [{"n": 1, "entry": "a"}], "plan_spread": True,
           "chat_spread": True,
           "guests": [{"id": "critic", "name": "Critic", "family": "openai",
                       "connection": CHATGPT}]}
    spread.assign_steps(doc, [CLAUDE, CHATGPT, KIMI], works=lambda s, r: True,
                        calls=lambda s: True)
    assert doc["plan"][0]["model"] == KIMI
    assert doc["plan"][0]["model_why"] == "spread: a different family from Haskap and Critic"
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"], ROW["kimi"]])
    row = spread.choose_guest(doc, "reviewer", [CLAUDE, CHATGPT, KIMI])
    assert row["stays"], "Claude, ChatGPT and Kimi are all in use here"


# Only the plan card's own switch (plan_spread, a true yes) spreads the plan's steps.
def test_only_the_plan_cards_switch_spreads_the_plan():
    for old in ({"spread": True}, {"setup": {"spread_reviewers": True}}, {"plan_spread": "yes"}):
        assert not spread.is_on(old) and planner.modifiers_of(old) == [], old
        assert "Spread models" not in planner.chips_of(old), old
    on = {"plan_spread": True}
    assert planner.modifiers_of(on) == [{"kind": "spread_reviewers", "settings": {"models": []}}]
    assert planner.chips_of(on) == ["Spread models"]


# Haskap no longer asks whether to spread the reviewers: the plan card's switch decides.
def test_haskap_cannot_ask_the_old_spread_question(tmp_path):
    old = {"questions": [{"question": "Spread reviewers?", "sets": "spread_reviewers",
                          "options": [{"label": "Yes", "value": "on"},
                                      {"label": "No", "value": "off"}]}]}
    op, made = opener([[("call", "ask_questions", old), ("text", "?")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    res = made[0].results[0]
    assert res["isError"] and "sets is one of" in res["content"][0]["text"]
    assert "spread_reviewers" not in res["content"][0]["text"]


# The model the person picked runs every step, whatever else is connected (a small local model too),
# until they turn Spread models on for that plan on its card; the plan keeps its version. A plan
# that revises one not started keeps the choice; the next after a started one begins with it off, as
# does one asked for in words with it off.
def test_the_model_picked_runs_every_step_until_spread_is_turned_on_for_the_plan(tmp_path, monkeypatch):
    local = "local/qwen3-coder"
    monkeypatch.setattr(hosting, "connected_refs",
                        lambda prefer="", paid=False: [CLAUDE, local])
    monkeypatch.setattr(spread.assign_steps, "__kwdefaults__",
                        {"works": lambda s, r: True, "calls": lambda s: True})
    # (One step, whose entry counts as installed whatever this computer has.)
    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    task = {**TASK, "plan": TASK["plan"][:1], "alternatives": []}
    op, _made = opener([[("call", "propose_task", task), ("text", "Proposed.")]])
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    view = planner.get(cid, root=tmp_path)
    assert not any("model" in s or "model_why" in s for s in view["plan"])
    assert planner.modifiers_of(view) == [] and not spread.is_on(view)
    view = planner.spread_plan(cid, 1, True, root=tmp_path)
    assert view["plan"][0]["model"] == local and view["plan"][0]["spread"]
    assert view["task"]["version"] == 1 and spread.is_on(view)
    assert {"kind": "spread_reviewers", "settings": {"models": []}} in planner.modifiers_of(view)
    with pytest.raises(conversation.AgentError, match="no longer the current one"):
        planner.spread_plan(cid, 2, True, root=tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    assert not conv.propose_task(task)[1]
    assert spread.is_on(conv.doc) and conv.doc["plan"][0]["model"] == local, "revised: kept"
    assert conv.doc["plan_history"][-1]["plan_spread"] is True
    conv.doc["runs"] = [{"run_id": "host-1", "task_version": 2}]
    assert not conv.propose_task(task)[1]
    assert not spread.is_on(conv.doc) and "model" not in conv.doc["plan"][0], "a new run: off"
    assert not conv.propose_task({**task, "spread": True})[1] and spread.is_on(conv.doc)
    assert not conv.propose_task({**task, "spread": False})[1] and not spread.is_on(conv.doc)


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
             o("kimi-code", "kimi-code/k3.1-pro", "moonshot", i=5)]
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
