# tests/haskap_agents/test_schedule_workflow.py
# Purpose: Checks a schedule asked for in the chat (harness.haskap_agents.schedule_workflow): Haskap
#   proposes it on the person's own words only, on the chat's project and model; it is kept once they
#   confirm it, or by Haskap itself in Full auto, but never when an entry asks for the person's own
#   confirmation; what it still asks for, a time that is not one and a
#   second one while the first waits are refused in words that say what to do; off pauses it; and
#   Haskap is told once what they answered.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import setup
from harness.haskap_agents import (
    catalog_view,
    conversation,
    planner,
    schedule_workflow,
    workflow_recipes,
)
from harness.record import saved_workflows
from harness.record import workflow_schedules as store
from harness.ui import host_runs, plan_runs
from tests.haskap_agents.test_haskap_agents import (  # noqa: F401 - the fixture
    CLAUDE,
    full_auto,
    opener,
)

SAID = "Check my dependencies every weekday morning"
STEP = {"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
        "does": "updates the dependencies", "uses": []}


# A conversation of a project in which the person said ``SAID``, and a saved workflow it can run.
# Returns: (the conversation, the workflow, the tool's handler).
@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_installed", lambda e: True)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": r, "route": r.split("/")[0], "route_name": "x", "model": r.split("/")[1],
         "connection": "claude_sub", "connection_name": "x", "works": True, "why": ""}
        for r in ("chatgpt/gpt-6.2", CLAUDE)])
    monkeypatch.setattr(plan_runs, "compute_of_plan", lambda ms: [
        {"id": "local", "kind": "this_pc", "startable": True}])
    steps = catalog_view.check_plan([STEP], None)[0]
    rec = saved_workflows.save(
        workflow_recipes.workflow_of_steps("Check my dependencies", "Updates them.", steps),
        name="Check my dependencies", description="Updates them.",
        steps=workflow_recipes.plan_steps(steps), inputs=[{"name": "Package", "hint": "Which"}])
    project = tmp_path / "widgets"
    project.mkdir()
    op, _made = opener([[("text", "Hello.")]])
    conv = conversation.load(planner.Planner, planner.start(SAID, CLAUDE, opener=op)["id"])
    conv.doc["project"] = {"path": str(project), "name": "widgets"}
    (spec,) = schedule_workflow.specs(conv)
    ask = {"asked": SAID, "workflow": rec["id"], "when": "weekdays 08:00", "inputs": {"Package": "numpy"}}
    return conv, rec, lambda **kw: spec.handler({**ask, **kw})


def test_haskap_proposes_it_and_the_person_confirms(chat):
    conv, rec, call = chat
    said, error = call()
    assert not error and "once they confirm it" in said and store.every() == [], said
    [row] = conv.doc["schedules"]
    assert (row["state"], row["model"], row["project_name"], row["max_usd"]) == (
        "open", CLAUDE, "widgets", 5.0)
    assert row["rule"] == {"every": "week", "days": [0, 1, 2, 3, 4], "at": "08:00"}
    line = conv.doc["messages"][-1]
    assert line["who"] == "system" and line["schedule"] == "s1"
    said, error = call()
    assert error and "waits for the person" in said
    assert schedule_workflow.note(conv) == ""
    schedule_workflow.answer(conv.id, "s1", True)
    [kept] = store.every()
    assert kept["workflow"] == rec["id"] and kept["model"] == CLAUDE and kept["inputs"] == {
        "Package": "numpy"} and kept["project"].endswith("widgets")
    assert conv.doc["schedules"][0]["schedule"] == kept["id"]
    assert "scheduled" in schedule_workflow.note(conv) and schedule_workflow.note(conv) == ""
    with pytest.raises(conversation.AgentError):
        schedule_workflow.answer(conv.id, "s1", True)
    # Another one of the same workflow, at another time: said that it has one.
    said, error = call(when="monthly 1 09:00", max_usd=2, model="chatgpt/gpt-6.2")
    assert not error and "already runs mon,tue,wed,thu,fri 08:00" in said
    assert (conv.doc["schedules"][1]["model"], conv.doc["schedules"][1]["max_usd"]) == ("chatgpt/gpt-6.2", 2)
    schedule_workflow.answer(conv.id, "s2", False)
    assert len(store.every()) == 1 and "not now" in schedule_workflow.note(conv)
    # Off, on their words: paused, not deleted.
    said, error = call(off=True)
    assert not error and store.every()[0]["paused"] and "Paused" in said


def test_in_full_auto_haskap_sets_it_itself_and_says_so(chat, full_auto):  # noqa: F811
    conv, _rec, call = chat
    said, error = call(when="every 6 hours")
    assert not error and said.startswith("Scheduled:") and len(store.every()) == 1
    row = conv.doc["schedules"][0]
    assert (row["state"], row["by"], row["schedule"]) == ("set", "haskap", store.every()[0]["id"])
    assert len(row["rule"]["at"]) == 5, "the card says from when it counts"
    assert schedule_workflow.note(conv) == "", "Haskap knows what it did"


# What an entry has the person confirm: Haskap never does, in Full auto too; the card waits with the
# words, confirms exactly those, and stays with the new ones when they changed meanwhile.
def test_only_the_person_confirms_what_an_entry_asks(chat, full_auto, monkeypatch):  # noqa: F811
    from harness.ui import before_merge

    conv, _rec, call = chat
    words = {"superpowers": "Only yours."}
    monkeypatch.setattr(before_merge, "to_confirm", lambda steps, apps=None: [
        {"entry": k, "name": "Superpowers", "text": v} for k, v in words.items()])
    said, error = call()
    assert not error and said.startswith("Proposed:") and "which only they can give" in said, said
    row = conv.doc["schedules"][0]
    assert row["state"] == "open" and store.every() == []
    assert row["confirm"] == [{"entry": "superpowers", "name": "Superpowers", "text": "Only yours."}]
    schedule_workflow.answer(conv.id, "s1", True)
    assert conv.doc["schedules"][0]["state"] == "open" and store.every() == [], "not without the words"
    words["superpowers"] = "Newer words."
    schedule_workflow.answer(conv.id, "s1", True, {"superpowers": "Only yours."})
    row = conv.doc["schedules"][0]
    assert (row["state"], row["changed"], row["confirm"][0]["text"]) == ("open", True, "Newer words.")
    schedule_workflow.answer(conv.id, "s1", True, dict(words))
    assert conv.doc["schedules"][0]["state"] == "set" and conv.doc["schedules"][0]["by"] == "person"
    assert store.every()[0]["confirmed"]["words"] == words


def test_what_it_cannot_do_is_said(chat):
    conv, rec, call = chat
    for change, words in (({"asked": "Make me a sandwich"}, "exact words"), ({"workflow": "nope"}, "nope"),
                          ({"when": "sometimes"}, "daily 08:00"), ({"inputs": {}}, "Package"),
                          ({"when": "once 2020-01-01 08:00"}, "passed")):
        said, error = call(**change)
        assert error and words in said, (change, said)
    assert store.every() == [] and not conv.doc.get("schedules")
    # One that cannot be kept when they confirm it says why, and its card stays.
    call()
    saved_workflows.trash(rec["id"])
    with pytest.raises(conversation.AgentError, match="not there any more"):
        schedule_workflow.answer(conv.id, "s1", True)
    assert conv.doc["schedules"][0]["state"] == "open"
    # The guide with every form of a time comes with the first refusal.
    from harness.haskap_agents import guides

    spec = next(s for s in guides.attach(conv, schedule_workflow.specs(conv))
                if s.name == "schedule_workflow")
    assert "`monthly 1 08:00`" in spec.handler({"asked": SAID, "workflow": "nope"})[0]
