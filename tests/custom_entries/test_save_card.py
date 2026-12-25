# tests/custom_entries/test_save_card.py
# Purpose: Checks the one way to save something in a chat (harness.haskap_agents.saving): what "save
#   this" becomes by the one question (does something run without a model?), that it is offered only
#   when the person's words ask, what else it could be and why not, that each kind is saved where it
#   always is, and that an agent's program becomes its tool once the person added it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from harness.catalog import custom
from harness.custom_entries import making, planning, registry, shown, store
from harness.haskap_agents import conversation, entry_tools, planner, saving
from harness.record import saved_workflows
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener, say_installed
from tests.support import custom_entries_world as world

SAID = "Please save this so I can use it again"
AGENT = {"purpose": "Reviews changes the way I do.", "instructions": "Read the tests first.",
         "capabilities": ["read_files"]}
LEADS = {"purpose": "Leads the other agents.", "capabilities": ["read_files", "edit_files"],
         "instructions": "Give Codex the backend and Gemini the page, then check both."}
FLOW = {"description": "Checks the links of the docs.",
        "steps": [{"entry": "lychee", "entry_point": "check", "does": "checks the links"}]}
FOLDER = {"from": "folder", "at": "/home/me/tools/lint-notes"}
STATE = SimpleNamespace(tickets_root=None)


# A home of its own, with everything installed and no run started for real: what would start is kept.
@pytest.fixture
def started(home, monkeypatch):
    ran: list[dict] = []
    say_installed(monkeypatch)
    monkeypatch.setattr(planner, "run_keys_note", lambda: "")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(making, "start", lambda state, body: (
        ran.append(body), (202, {"run_id": "host-1", "slug": "lint-notes"}))[1])
    monkeypatch.setattr(making, "usual", lambda wanted: {"agent": "claude-code", "model": wanted})
    monkeypatch.setattr(making, "offer", lambda state, v: None)
    monkeypatch.setattr(saving, "_maker", lambda state, c: {"agent": "Claude Code", "model": "m", "usd": 0})
    return ran


# Returns: (the chat in which the person said ``said`` and Haskap called propose_save with ``a``, what
#   it was answered).
def chat(a: dict, said: str = SAID, asked: str = "save this") -> tuple[dict, str]:
    op, made = opener([[("call", saving.NAME, {"asked": asked, "name": "Code reviewer", **a}), ("text", "Done.")]])
    v = planner.start(said, CLAUDE, opener=op)
    return planner.get(v["id"]), str(made[0].results[0])


def card(v: dict) -> dict | None:
    return shown.card(STATE, planner.get(v["id"]))


def save(v: dict, **body) -> tuple[int, dict]:
    return saving.save(STATE, v["id"], {"offer": (card(v) or {}).get("offer"), **body})


# ------------------------------------------------------------------ the one question

# Each row of the rule: instructions are an agent, one that leads others too; steps a workflow; a
# program an entry; instructions with a program an agent that has it.
@pytest.mark.parametrize("a, kind, can", [
    ({"as": "agent", "agent": AGENT}, "agent", {"agent"}),
    ({"as": "agent", "agent": LEADS}, "agent", {"agent"}),
    ({"as": "workflow", "workflow": FLOW}, "workflow", {"workflow"}),
    ({"as": "entry", **FOLDER}, "entry", {"entry"}),
    ({"as": "agent", "agent": AGENT, **FOLDER}, "agent", {"agent", "entry"}),
])
def test_each_row_of_the_rule(started, a, kind, can):
    v, said = chat(a)
    assert "Offered" in said, said
    got = card(v)
    assert (got["kind"], got["as"], got["name"]) == ("save", kind, "Code reviewer")
    assert {k for k, why in got["kinds"].items() if not why} == can
    assert all(why.startswith("It cannot be ") for k, why in got["kinds"].items() if k not in can)
    assert not started and custom.listing()["agents"] == {} and saved_workflows.every() == []


# Instructions are never an entry, whoever follows them: refused with where they belong.
@pytest.mark.parametrize("agent", [AGENT, LEADS])
def test_instructions_never_become_an_entry(started, agent):
    v, said = chat({"as": "entry", "agent": agent, "about": agent["instructions"]})
    assert "runs without a model" in said and "saved as an agent" in said
    assert v.get("save") is None and card(v) is None
    v, _said = chat({"as": "agent", "agent": agent})
    status, out = save(v, **{"as": "entry"})
    assert status == 409 and "nothing here runs without a model" in out["error"] and not started


# What is missing is said to Haskap, and nothing is shown.
@pytest.mark.parametrize("a, why", [
    ({"as": "agent"}, "Give its instructions"),
    ({"as": "agent", "agent": {**AGENT, "capabilities": ["fly"]}}, "capabilities"),
    ({"as": "workflow"}, "has no plan"),
    ({"as": "workflow", "workflow": {"description": "x y", "steps": [{"entry": "nope", "does": "x"}]}}, "nope"),
    ({"as": "elsewhere"}, "as is agent"),
    ({"as": "entry", **FOLDER, "name": "Claude Code"}, "taken"),
])
def test_what_cannot_be_offered(started, a, why):
    v, said = chat(a)
    assert "Not offered" in said and why in said, said
    assert card(v) is None


# ------------------------------------------------------------------ quiet

# Haskap offers it only on the person's own words, in any language; without them nothing is shown.
def test_it_is_offered_only_when_asked(started):
    v, said = chat({"as": "agent", "agent": AGENT}, "Review my change", asked="save this")
    assert "did not say that" in said and card(v) is None
    v, said = chat({"as": "agent", "agent": AGENT}, "これを保存して、また使いたい", asked="これを保存して")
    assert "Offered" in said and card(v)["as"] == "agent"


# Not now is kept: the card does not come back, nor does one Haskap would offer for the same result.
def test_declined_does_not_come_back(started, monkeypatch):
    run = {"kind": "run", "run_id": "run-1"}
    monkeypatch.setattr(making, "offer", lambda state, v: None if store.declined("run:run-1") else {
        "key": "run:run-1", "from": run, "name": "Count", "need": "count words"})
    v, _said = chat({"as": "agent", "agent": AGENT})
    conv = conversation.load(planner.Planner, v["id"])
    conv.doc["save"]["from"] = run
    conv.save()
    store.decline(card(v)["offer"])
    assert card(v) is None
    conv.doc["save"] = None
    conv.save()
    got = card(v)
    assert (got["offer"], got["as"], got["need"]) == ("run:run-1", "entry", "count words")
    store.decline(got["offer"])
    assert card(v) is None


# An agent or a workflow Haskap proposed with a Save of its own is not shown a second time.
def test_never_two_cards_about_one_thing(started):
    op, made = opener([[("call", "propose_agent", {**AGENT, "name": "Code reviewer"}),
                        ("call", saving.NAME, {"as": "agent", "asked": "save this", "name": "Code reviewer",
                                               "agent": AGENT}), ("text", "Done.")]])
    v = planner.start(SAID, CLAUDE, opener=op)
    assert "shown already, with Save agent" in str(made[0].results[1])
    assert card(v) is None


# ------------------------------------------------------------------ Save

def test_an_agent_is_saved_with_the_persons_agents(started):
    v, _said = chat({"as": "agent", "agent": AGENT})
    status, out = save(v, name="My reviewer")
    assert (status, out["ok"]) == (200, True), out
    [a] = custom.listing()["agents"].values()
    assert (a.name, a.instructions, a.tools) == ("My reviewer", AGENT["instructions"], ())
    assert card(v) == {"kind": "saved", "as": "agent", "id": a.id, "name": "My reviewer"}
    # Said once to Haskap; pressing Save again saves nothing more.
    conv = conversation.load(planner.Planner, v["id"])
    assert "My reviewer is saved as their agent" in saving.note(conv) and saving.note(conv) == ""
    assert saving.save(STATE, v["id"], {"offer": v["save"]["id"]})[0] == 409
    assert len(custom.listing()["agents"]) == 1
    conv.doc["save"]["saved"]["at"] = time.time() - saving.SAID_S - 1
    conv.save()
    assert card(v) is None


def test_steps_are_saved_with_the_persons_workflows(started):
    v, _said = chat({"as": "workflow", "workflow": FLOW})
    assert card(v)["steps"]
    status, out = save(v, name="Link check")
    assert status == 200, out
    [w] = saved_workflows.every()
    assert w["name"] == "Link check" and card(v)["id"] == w["id"]


# Another kind keeps the name and everything gathered; a program offered as an entry can be the agent.
def test_the_kind_is_changed_on_the_card(started):
    v, _said = chat({"as": "agent", "agent": AGENT, **FOLDER, "about": "Checks notes."})
    status, out = save(v, **{"as": "entry"})
    assert (status, out["run_id"]) == (200, "host-1")
    [body] = started
    assert (body["name"], body["about"], body["from"]["path"]) == ("Code reviewer", "Checks notes.", FOLDER["at"])
    assert body["offer"] == v["save"]["id"] and body["conversation"] == v["id"]
    assert custom.listing()["agents"] == {}
    status, out = save(v, **{"as": "workflow"})
    assert status == 409 and "no steps here" in out["error"]


# A name that is taken is said, with nothing saved or started.
def test_a_taken_name_saves_nothing(started):
    custom.create({**AGENT, "name": "Code reviewer"})
    v, said = chat({"as": "agent", "agent": AGENT, "name": "Second reviewer", **FOLDER})
    assert "Offered" in said
    status, out = save(v, name="Code reviewer")
    assert status == 409 and out["error"] and not started
    assert card(v)["kind"] == "save" and len(custom.listing()["agents"]) == 1


# ------------------------------------------------------------------ an agent with its program

# Saves an agent with a program whose entry is then made and added. Returns: (the chat, the agent).
def with_program(monkeypatch, **body):
    v, _said = chat({"as": "agent", "agent": AGENT, **FOLDER})
    status, _out = save(v, **body)
    assert status == 200
    world.usable(origin="made")
    store.making("word-count", "host-1", "Word count", v["id"], v["save"]["id"])
    monkeypatch.setattr(making, "standing", lambda st, s: {"run_id": "host-1", "state": "running", "problems": []})
    return v, next(iter(custom.listing()["agents"].values()))


def test_the_agent_gets_its_program_once_it_is_added(started, monkeypatch):
    v, a = with_program(monkeypatch)
    assert started[0]["name"] == "Lint notes" and a.tools == ()
    got = card(v)
    assert (got["kind"], got["agent"]) == ("making", "Code reviewer")
    assert saving.added(v["id"], v["save"]["id"], "word-count") == ""
    a = custom.get(a.id)
    assert a.tools == ("custom-word-count",)
    # Its alone: no plan and no other agent is offered it, it is offered to the agent itself.
    assert store.only_for("word-count") == "Code reviewer" and "custom-word-count" not in planning.usable()
    assert entry_tools.offered() == {} and entry_tools.offered(a.tools)
    assert shown.row(STATE, store.view("word-count"))["only"] == "Code reviewer"


def test_others_may_use_it_when_the_person_says_so(started, monkeypatch):
    v, _a = with_program(monkeypatch, everyone=True)
    saving.added(v["id"], v["save"]["id"], "word-count")
    assert store.only_for("word-count") == "" and "custom-word-count" in planning.usable()


# Later too: asked in words, the card asks whether others may use it, and Allow does that alone.
def test_others_may_use_it_later(started, monkeypatch):
    v, a = with_program(monkeypatch)
    saving.added(v["id"], v["save"]["id"], "word-count")
    w, said = chat({"as": "entry", "from": "entry", "at": "Word count"}, "Save it for my plans too", "for my plans too")
    assert "Offered" in said, said
    got = card(w)
    assert (got["kind"], got["share"], got["name"]) == ("offer", "Code reviewer", "Word count")
    assert save(w) == (200, {"ok": True}) and card(w) is None
    assert store.only_for("word-count") == "" and custom.get(a.id).tools == ("custom-word-count",)


# An agent deleted meanwhile leaves an entry like any other.
def test_a_deleted_agent_leaves_the_entry_to_all(started, monkeypatch):
    v, a = with_program(monkeypatch)
    saving.added(v["id"], v["save"]["id"], "word-count")
    custom.delete(a.id)
    assert store.only_for("word-count") == "" and "custom-word-count" in planning.usable()
    assert registry.get("custom-word-count") is not None
