# tests/planning/test_agent_edit_with_haskap.py
# Purpose: Edit with Haskap (harness.haskap_agents.planner, intent "edit_agent"): a conversation
#   started from an agent of the person's tells Haskap the agent as saved; Haskap's proposal is
#   checked as an edit of that agent (its own name is not "taken"); Save agent saves it as a new
#   version of the same agent (custom.update), its limits, template and models kept, and is
#   refused when the agent changed meanwhile or is in Trash.
# Used by: pytest.

from __future__ import annotations

import pytest

from harness.catalog import agent_trash, custom
from harness.haskap_agents import planner
from harness.haskap_agents.conversation import AgentError
from harness.runtime import agent_profiles as ap
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.support import team_world as tw

MINE = {"name": "Release checker", "template": "builder", "description": "Checks a release.",
        "purpose": "Checks that a release is ready.", "instructions": "Read the changelog.",
        "capabilities": ["read_files", "git_history"],
        "limits": {"requests_per_call": 5, "timeout_minutes": 10}}


def _change(**more):
    return {"name": "Release checker", "description": "Checks a release and its notes.",
            "purpose": "Checks that a release is ready and its notes are right.",
            "instructions": "Read the changelog, then the release notes.",
            "capabilities": ["read_files", "git_history", "code_search"], **more}


# Starts an edit conversation of agent `aid` whose first turn proposes `proposal`.
# Returns: (the view, the scripted sessions).
def _edit(tmp_path, aid, proposal):
    op, made = opener([[("call", "propose_agent", proposal), ("text", "Here are the changes.")]])
    conv = planner.create("Also check the release notes", CLAUDE, root=tmp_path,
                          intent="edit_agent", agent=aid)
    return planner.first_turn(conv, op), made


# Haskap is told the agent as saved; its proposal keeps the agent's own name, is an edit of it,
# and Save agent makes version 2 of the same agent with the limits and models kept.
def test_an_edit_is_saved_as_a_new_version_of_the_same_agent(tmp_path, monkeypatch):
    rts = tw.routes(monkeypatch)
    a = custom.create(MINE)
    ap.save(a.id, tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=rts)
    view, made = _edit(tmp_path, a.id, _change())
    first = made[0].texts[0]
    assert "Edit with Haskap on an agent of their own" in first
    assert "Name: Release checker" in first and "Instructions: Read the changelog." in first
    assert "Also check the release notes" in first
    assert made[0].results[0]["isError"] is False, made[0].results[0]
    prop = view["agent"]
    assert prop["edit_of"] == a.id and prop["base_version"] == 1, prop
    out = planner.save_agent(view["id"], prop["version"], root=tmp_path)
    saved = out["agent"]["saved"]
    assert saved["id"] == a.id and saved["version"] == 2, saved
    now = custom.get(a.id)
    assert now.version == 2 and now.instructions == "Read the changelog, then the release notes."
    assert set(now.capabilities) == {"read_files", "git_history", "code_search"}
    assert now.limits.requests_per_call == 5 and now.limits.timeout_minutes == 10, "limits kept"
    assert ap.get(a.id).primary == tw.sel(tw.OPENAI_API, tw.GPT2), "its models kept"
    assert [x.id for x in custom.listing()["agents"].values()] == [a.id], "no new agent"
    assert "Saved Release checker as version 2" in out["messages"][-1]["text"]


# Another agent's name is refused for the edit (its own is not); an agent changed since Haskap
# read it, or deleted to Trash, is not saved over.
def test_an_edit_is_refused_for_a_taken_name_a_changed_agent_or_one_in_trash(tmp_path):
    a = custom.create(MINE)
    custom.create({**MINE, "name": "Other checker"})
    view, made = _edit(tmp_path / "a", a.id, _change(name="Other checker"))
    assert made[0].results[0]["isError"] is True and not view.get("agent")
    view, made = _edit(tmp_path / "b", a.id, _change())
    custom.update(a.id, {"description": "Changed meanwhile."})
    with pytest.raises(AgentError, match="changed since Haskap read it"):
        planner.save_agent(view["id"], view["agent"]["version"], root=tmp_path / "b")
    assert custom.get(a.id).description == "Changed meanwhile."
    view, made = _edit(tmp_path / "c", a.id, _change())
    agent_trash.trash(a.id)
    with pytest.raises(AgentError, match="restore it from Trash"):
        planner.save_agent(view["id"], view["agent"]["version"], root=tmp_path / "c")


# An edit conversation needs an agent of the person's.
def test_an_edit_needs_an_agent_of_the_person_s(tmp_path):
    for aid in ("", "ca-0000000000", "builder"):
        with pytest.raises(AgentError, match="no such agent of yours"):
            planner.create("Change it", CLAUDE, root=tmp_path, intent="edit_agent", agent=aid)
