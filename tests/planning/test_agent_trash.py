# tests/planning/test_agent_trash.py
# Purpose: Deleting an agent (harness.catalog.agent_trash), as a conversation is deleted: an
#   agent of the person's moves to Trash (its record out of the store, its saved models kept),
#   comes back with Restore and is gone with Delete permanently; a built-in guest is a per-person
#   "removed" record only (its code and catalog entry unchanged), left out of the @ list, the
#   cards, a conversation's roster and every invitation (the page's, a typed /invite or
#   @mention, Haskap's invite_guest and a survey's answer) until it is restored. Haskap itself
#   is refused. A saved workflow that names a deleted agent says so and does not crash; one of
#   the earlier Designer's that uses it keeps it in Trash, while a saved workflow of the
#   person's is named in Trash's list (its Delete permanently warns) and does not stop it.
#   list_agents never lists either kind.
# Used by: pytest.

from __future__ import annotations

import json

import pytest

from harness.catalog import agent_trash, custom
from harness.haskap_agents import groupchat, planner, tools
from harness.runtime import agent_profiles as ap
from harness.ui import agents_page, agents_routes
from harness.workflow import custom_workflows as cw
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.planning.test_custom_workflows import (  # noqa: F401
    CFG,
    _agent,
    _independent,
    team,
)
from tests.support import team_world as tw


def _mine(name="Release checker"):
    return custom.create({"name": name, "template": "builder", "description": f"{name}.",
                          "purpose": f"Works as {name}."})


# An agent of the person's: Delete moves its file to Trash (nothing lists it; its saved models
# are kept), Restore puts it back as it was, Delete permanently removes it and its models.
def test_an_agent_of_the_person_s_goes_to_trash_and_comes_back(team):  # noqa: F811
    a = _mine()
    ap.save(a.id, tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=team)
    rec = agent_trash.trash(a.id)
    assert rec["kind"] == "custom" and rec["name"] == "Release checker"
    assert custom.get(a.id) is None and a.id not in custom.listing()["agents"]
    assert (agent_trash.trash_dir() / f"{a.id}.json").is_file()
    assert ap.get(a.id) is not None or ap.profiles_raw().get(a.id), "its models are kept"
    assert [x["id"] for x in agent_trash.items()] == [a.id]
    assert a.id not in [x["id"] for x in agents_page.library(None)["agents"]]
    with pytest.raises(agent_trash.TrashRefused):
        agent_trash.trash(a.id)
    agent_trash.restore(a.id)
    assert custom.get(a.id).name == "Release checker" and agent_trash.items() == []
    assert ap.get(a.id).primary == tw.sel(tw.OPENAI_API, tw.GPT2)
    assert a.id in [x["id"] for x in agents_page.library(None)["agents"]]
    agent_trash.trash(a.id)
    agent_trash.purge(a.id)
    assert custom.get(a.id) is None and agent_trash.items() == [] and ap.get(a.id) is None
    assert not (agent_trash.trash_dir() / f"{a.id}.json").exists()
    with pytest.raises(agent_trash.TrashRefused):
        agent_trash.restore(a.id)


# Restore never renames: another agent that took the name meanwhile is said, and the one in
# Trash stays there.
def test_restore_says_when_its_name_was_taken():
    a = _mine()
    agent_trash.trash(a.id)
    _mine()
    with pytest.raises(agent_trash.TrashRefused, match="Another agent is named Release checker"):
        agent_trash.restore(a.id)
    assert [x["id"] for x in agent_trash.items()] == [a.id]


# Haskap cannot be deleted; nor can what is not an agent, and Delete permanently asks first.
def test_haskap_and_unknown_agents_are_refused():
    for aid in ("haskap", "spec"):
        status, out = agents_page.trash_answer("trash", aid)
        assert status == 409 and "Haskap cannot be deleted" in out["error"]
    assert agents_page.trash_answer("trash", "ca-0000000000")[0] == 409
    a = _mine()
    assert agents_page.trash_answer("trash", a.id)[0] == 200
    status, out = agents_page.trash_answer("purge", a.id, {})
    assert status == 400 and custom.get(a.id) is None and agent_trash.items()
    assert agents_page.trash_answer("purge", a.id, {"confirm": True})[0] == 200
    assert agents_page.trash_answer("list")[1] == {"items": []}


# A built-in guest: a per-person record only. It leaves the @ list, the cards and the page's
# guests; nothing of its code changes; Restore brings it back. It has nothing to delete
# permanently.
def test_a_built_in_guest_is_removed_for_this_person_and_restored():
    agent_trash.trash("critic")
    assert agent_trash.removed_guests() == {"critic"}
    assert "critic" in groupchat.GUESTS, "its code stays"
    assert "critic" not in [x["id"] for x in agents_page.joiners()["agents"]]
    assert "critic" not in [x["id"] for x in agents_page.library(None)["agents"]]
    assert "critic" not in [x["id"] for x in agents_routes.overview()["guests"]]
    assert agent_trash.items()[0]["kind"] == "guest"
    with pytest.raises(agent_trash.TrashRefused, match="stays in Trash until you restore it"):
        agent_trash.purge("critic")
    saved = json.loads(agent_trash._path().read_text())
    assert set(saved["items"]) == {"critic"}
    agent_trash.restore("critic")
    assert agent_trash.removed_guests() == set()
    assert "critic" in [x["id"] for x in agents_page.joiners()["agents"]]


# A removed guest cannot be invited: a typed /invite or @mention of it is refused in plain
# words, Haskap's invite_guest says there is no such guest (listing only the others), a survey
# answer naming it sets no guest, and a saved plan that had it says it was deleted.
def test_a_removed_guest_cannot_be_invited(tmp_path):
    agent_trash.trash("critic")
    for text in ("/invite @Critic", "/invite critic", "What do you think, @Critic?"):
        assert "You deleted the Critic" in agents_routes.removed_guest_in(text), text
    assert agents_routes.removed_guest_in("@Reviewer have a look") == ""
    assert agents_routes.removed_guest_in("email me @ noon") == ""
    op, made = opener([[("call", "propose_task", TASK),
                        ("call", "invite_guest", {"guest": "critic", "why": "risky"}),
                        ("text", "Proposed.")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    err, said = made[0].results[1]["isError"], made[0].results[1]["content"][0]["text"]
    assert err and "There is no guest 'critic'" in said and "Critic," not in said
    assert not view.get("invites")
    setup: dict = {}
    planner._set(setup, "guests", "Critic, Reviewer", "Which guests?", "Critic and Reviewer")
    assert setup["guests"] == ["reviewer"]
    chips = planner.chips_of({"setup": {"guests": ["critic", "reviewer"]}})
    assert "Guest: Critic (deleted: restore it from Trash to invite it)" in chips
    assert "Guest: Reviewer" in chips


# list_agents lists the agents extracted from catalog entries, never a guest or an agent of
# the person's, deleted or not.
def test_list_agents_never_lists_deleted_agents():
    a = _mine("Unique release checker")
    agent_trash.trash("critic")
    agent_trash.trash(a.id)
    out = tools.agents_tool().handler({})[0]
    assert "Unique release checker" not in out and '"Critic"' not in out


# A saved workflow that names an agent in Trash says so and does not crash; Delete permanently
# keeps an agent a saved workflow uses in Trash, and says which.
def test_a_workflow_naming_a_deleted_agent_says_so(team):  # noqa: F811
    planner_id = _agent("Planner", "research", team, model=(tw.KIMI_API, tw.KIMI))
    judge = _agent("Comparative Evaluator", "coordinator", team)
    wf = cw.create(_independent(planner_id, judge), config=tw.config(), config_path=CFG)
    agent_trash.trash(judge)
    views = cw.views(config=tw.config(), config_path=CFG)["workflows"]
    mine = next(v for v in views if v["id"] == wf.id)
    assert mine["state"] == "attention" and mine["problems"], mine
    with pytest.raises(agent_trash.TrashRefused, match="Independent implementation"):
        agent_trash.purge(judge)
    assert [x["id"] for x in agent_trash.items()] == [judge]


# A saved workflow of the person's with a step the agent does does not stop Delete permanently,
# as it does not stop Delete: Trash's list names it ("used_in", which the dialog says first),
# and once the agent is gone for good the workflow says its step is missing.
def test_purge_names_the_saved_workflows_that_use_the_agent_and_is_allowed(monkeypatch):
    from harness.haskap_agents import catalog_view, workflow_recipes
    from harness.record import saved_workflows

    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    a = custom.create({"name": "Secret Spotter", "description": "Finds secrets.",
                       "purpose": "Reports every hard-coded secret.",
                       "capabilities": ["read_files"]})
    steps, why = catalog_view.check_plan([{"saved_agent": "Secret Spotter",
                                           "does": "reviews the change for secrets"}])
    assert not why, why
    saved_workflows.save(workflow_recipes.workflow_of_steps("Secret review", "", steps),
                         name="Secret review", steps=workflow_recipes.plan_steps(steps))
    agent_trash.trash("critic")
    agent_trash.trash(a.id)
    items = {x["id"]: x for x in agents_page.trash_answer("list")[1]["items"]}
    assert items[a.id]["used_in"] == ["Secret review"]
    assert "used_in" not in items["critic"], "a built-in guest is never deleted permanently"
    status, out = agents_page.trash_answer("purge", a.id, {"confirm": True})
    assert status == 200 and out["ok"], out
    assert custom.get(a.id) is None and a.id not in [x["id"] for x in agent_trash.items()]
    [card] = agents_page.workflows(None)
    assert "was deleted" in card["steps"][0]["missing"], card["steps"]
