# tests/planning/test_custom_agent_skills.py
# Purpose: Custom agents carry skills from installed skill packs (harness.catalog.custom
#   ``skills``): a save keeps only skills a pack's manifest offers from a pack installed here; a run
#   gives the agent each skill as a guest is given its own (the pack's credit, then its SKILL.md
#   unmodified: harness.workflow.v4.custom_addition, harness.haskap_agents.catalog_view); Agents
#   and workflows lists each skill with its pack, licence and risk; export keeps them, and an
#   import never gains a skill from a pack that is not installed or not listed; Haskap's New agent
#   conversation proposes an agent with skills and Save agent keeps them.
# Used by: pytest. The store is the test's own (tests/conftest.py's XDG_CONFIG_HOME); packs are
#   installed for the test only (tests/support/skill_packs.py); no provider is contacted.

from __future__ import annotations

import pytest

from harness.catalog import custom
from harness.haskap_agents import catalog_view, groupchat, planner
from harness.ui import agents_page
from harness.workflow import v4
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener
from tests.support.skill_packs import install_packs

PREMORTEM = "---\nname: premortem\ndescription: Run a premortem.\n---\n# Premortem\nAssume it failed.\n"
RED_TEAM = "---\nname: red-team-review\ndescription: Red-team a plan.\n---\n# Red team\nAttack it.\n"
AGENT = {"name": "Launch checker", "description": "Checks a launch plan.",
         "purpose": "Checks a launch plan for what could go wrong before it ships.",
         "instructions": "Read the plan, then report the risks.",
         "capabilities": ["read_files"],
         "skills": [{"entry": "premortem", "skill": "premortem"},
                    {"entry": "plan-critique", "skill": "red-team-review"}]}


@pytest.fixture
def packs(monkeypatch, tmp_path):
    return install_packs(monkeypatch, tmp_path, {
        "premortem": {"premortem": PREMORTEM},
        "plan-critique": {"red-team-review": RED_TEAM, "assumption-audit": "# Audit\n"}})


# Returns: The message refused for the skills field.
def _skills_refused(fields: dict) -> str:
    with pytest.raises(custom.AgentRefused) as exc:
        custom.create(fields)
    got = [p["message"] for p in exc.value.problems if p["field"] == "skills"]
    assert got, exc.value.problems
    return got[0]


# A save keeps the skills, in order, as {entry, skill}; each is a skill its pack's manifest offers,
# from a pack installed here.
def test_an_agent_carries_skills_from_installed_packs(packs):
    a = custom.create(AGENT)
    assert [s.model_dump() for s in a.skills] == AGENT["skills"]
    again = custom.get(a.id)
    assert [(s.entry, s.skill) for s in again.skills] == [("premortem", "premortem"),
                                                          ("plan-critique", "red-team-review")]
    assert custom.unusable(again, custom._library()) == []
    # A change keeps them as a new version.
    b = custom.update(a.id, {"skills": AGENT["skills"][:1]})
    assert b.version == 2 and [s.skill for s in b.skills] == ["premortem"]


# Only skills a skill pack's manifest offers, from a pack installed here; each once; at most 12.
def test_a_skill_that_cannot_be_carried_is_refused(packs):
    one = {**AGENT, "skills": [{"entry": "premortem", "skill": "made-up"}]}
    assert "Premortem does not offer the skill 'made-up'" in _skills_refused(one)
    gone = {**AGENT, "skills": [{"entry": "slidev", "skill": "slidev"}]}
    assert "Slidev is not installed here. Install it from the Catalog first." in _skills_refused(gone)
    scanner = {**AGENT, "skills": [{"entry": "gitleaks", "skill": "scan"}]}
    assert "is not a skill pack" in _skills_refused(scanner)
    unknown = {**AGENT, "skills": [{"entry": "no-such-pack", "skill": "x"}]}
    assert "is not in this catalog" in _skills_refused(unknown)
    twice = {**AGENT, "skills": [AGENT["skills"][0], AGENT["skills"][0]]}
    assert "listed twice" in _skills_refused(twice)
    shape = {**AGENT, "skills": [{"entry": "premortem"}]}
    assert "{entry, skill}" in _skills_refused(shape)
    assert custom.listing()["agents"] == {}, "nothing refused was written"


# When the agent runs, each skill is given as a guest's is: the pack's credit, then its SKILL.md
# unmodified, after the agent's own words, through the same loader the guests use.
def test_a_run_gives_the_agent_its_skills_as_a_guest_is_given_its_own(packs):
    a = custom.create(AGENT)
    told = v4.custom_addition(a)
    assert told.index("Read the plan, then report the risks.") < told.index("Skills from Haskap")
    assert ("--- Skill from the catalog: premortem, from Premortem "
            "(https://github.com/PabloNAX/premortem-skill, MIT, pinned c43a3945eff7) ---") in told
    assert PREMORTEM in told and RED_TEAM in told
    assert told.index(PREMORTEM) < told.index(RED_TEAM)
    # The Critic's skill is the same pack's same text, read the same way.
    assert groupchat.skill_text(groupchat.GUESTS["critic"]) == PREMORTEM
    # A run's snapshot holds them, and the agent in it is given them too.
    snap = custom.snapshot([a.id])
    assert snap[a.id]["skills"] == AGENT["skills"]
    with custom.using({"custom_agents": snap}):
        from harness import catalog as cat_mod

        assert PREMORTEM in v4.custom_addition(cat_mod.catalog().custom[a.id])


# An agent with no words of its own but a skill is still given its skill.
def test_skills_alone_are_given(packs):
    a = custom.create({**AGENT, "purpose": "", "instructions": "", "description": "",
                       "skills": AGENT["skills"][:1]})
    assert v4.custom_addition(a).startswith("Skills from Haskap's catalog that Launch checker")


# A pack uninstalled after the save: the agent is unusable, saying which pack to install again,
# so no run starts without its skill.
def test_an_agent_whose_pack_is_gone_says_so(packs, monkeypatch, tmp_path):
    a = custom.create(AGENT)
    install_packs(monkeypatch, tmp_path / "later", {"plan-critique": {"red-team-review": RED_TEAM}})
    why = custom.unusable(custom.get(a.id), custom._library())
    assert why and "Premortem is not installed here" in why[0], why
    with pytest.raises(KeyError):
        custom.snapshot([a.id])


# Agents and workflows' View agent lists each skill with its pack, licence and risk, linked to the
# pack at its pinned version.
def test_the_agent_view_lists_its_skills(packs, monkeypatch):
    monkeypatch.setattr(agents_page, "workflows", lambda state, you="@you": [])
    a = custom.create(AGENT)
    row = next(x for x in agents_page.library(None)["agents"] if x["id"] == a.id)
    got = [(s["skill"], s["pack"], s["licence"], s["risk"], s["problem"]) for s in row["skills"]]
    assert got == [("premortem", "Premortem", "MIT", "Low", ""),
                   ("red-team-review", "Plan Critique", "MIT", "Low", "")]
    assert row["skills"][0]["pinned_url"].startswith("https://github.com/PabloNAX/premortem-skill/tree/")
    # A built-in guest has none (its skill is its Runs row).
    critic = next(x for x in agents_page.library(None)["agents"] if x["id"] == "critic")
    assert "skills" not in critic


# Export keeps the skills; an import keeps only skills from packs installed here and listed, says
# which it left out, and never gains one.
def test_export_keeps_skills_and_an_import_never_gains_an_uninstalled_packs_skill(
        packs, monkeypatch, tmp_path):
    a = custom.create(AGENT)
    doc = custom.export_agent(a.id)
    assert doc["agent"]["skills"] == AGENT["skills"]
    doc["agent"]["name"] = "Launch checker imported"
    doc["agent"]["skills"] = [*AGENT["skills"], {"entry": "no-such-pack", "skill": "x"}]
    # Premortem is not installed on the computer it is imported on.
    install_packs(monkeypatch, tmp_path / "other", {"plan-critique": {"red-team-review": RED_TEAM}})
    got = custom.parse_import(doc)
    assert got["ok"], got
    assert got["agent"]["skills"] == [{"entry": "plan-critique", "skill": "red-team-review"}]
    assert got["left_out"] == [
        ("Left out the skill premortem from premortem: Premortem is not installed here. Install it "
        "from the Catalog first."),
        "Left out the skill x from no-such-pack: 'no-such-pack' is not in this catalog."]
    b = custom.import_agent(doc)
    assert [(s.entry, s.skill) for s in b.skills] == [("plan-critique", "red-team-review")]
    # The import's preview says what it left out (the Import dialog's lines).
    from harness.ui import custom_routes

    doc["agent"]["name"] = "Third"
    status, out = custom_routes.answer(None, "POST", "/api/custom/import",
                                       {"file": doc, "confirm": False})
    assert status == 200, out
    lines = out["preview"]["lines"]
    assert any("Left out the skill premortem" in x for x in lines), lines
    assert out["preview"]["agents"][0]["can"] == ["Read files", "red-team-review skill"]


# Haskap's New agent conversation proposes an agent with skills (found with search_tools), shown
# with each skill's pack, licence and risk; Save agent keeps them. A skill from a pack not installed
# is refused in the same turn, with why.
def test_haskap_proposes_an_agent_with_skills_and_saving_keeps_them(packs, tmp_path):
    bad = {**AGENT, "skills": [{"entry": "slidev", "skill": "slidev"}]}
    op, made = opener([[("call", "search_tools", {"query": "find what could go wrong with a plan"}),
                        ("call", "propose_agent", bad), ("call", "propose_agent", AGENT),
                        ("text", "Here is the agent.")]])
    conv = planner.create("An agent that checks my launch plans", CLAUDE, root=tmp_path,
                          intent="agent")
    v = planner.first_turn(conv, op)
    first = made[0].texts[0]
    assert "call search_tools for skills from skill packs" in first
    refused, why = _error(made[0].results[1])
    assert refused and "Slidev is not installed here" in why, why
    assert not _error(made[0].results[2])[0]
    shown = [(s["skill"], s["pack"], s["licence"], s["risk"]) for s in v["agent"]["skills"]]
    assert shown == [("premortem", "Premortem", "MIT", "Low"),
                     ("red-team-review", "Plan Critique", "MIT", "Low")]
    planner.save_agent(conv.id, v["agent"]["version"], root=tmp_path)
    [saved] = custom.listing()["agents"].values()
    assert [s.model_dump() for s in saved.skills] == AGENT["skills"]


# The propose_agent tool offers skills, and the planner's skill file tells it to suggest packs.
def test_the_tool_and_the_skill_file_offer_skills():
    from harness.haskap_agents import conversation, tools

    spec = tools.agent_tool(lambda a: ("", False))
    assert "skills" in spec.schema["properties"]
    assert spec.schema["properties"]["skills"]["items"]["required"] == ["entry", "skill"]
    text = conversation.skill("task_planner.md")
    assert "Suggest the skill packs that fit" in text and "## Making a workflow" in text


# An edit conversation tells Haskap the skills the agent carries now.
def test_an_edit_conversation_tells_haskap_the_agents_skills(packs, tmp_path):
    a = custom.create(AGENT)
    conv = planner.create("Add the assumption audit", CLAUDE, root=tmp_path,
                          intent="edit_agent", agent=a.id)
    words = planner.agent_words(conv.doc["edits_agent"])
    assert "Skills: premortem from premortem, red-team-review from plan-critique" in words
    # Proposed changes that do not name skills keep the ones it carries.
    change = {k: v for k, v in AGENT.items() if k != "skills"}
    op, _made = opener([[("call", "propose_agent", {**change, "instructions": "Read it twice."}),
                        ("text", "Here are the changes.")]])
    v = planner.first_turn(conv, op)
    assert [s["skill"] for s in v["agent"]["skills"]] == ["premortem", "red-team-review"]
    planner.save_agent(conv.id, v["agent"]["version"], root=tmp_path)
    now = custom.get(a.id)
    assert now.version == 2 and now.instructions == "Read it twice." and len(now.skills) == 2


# The skill facts of an entry this catalog does not list say so, and nothing else.
def test_skill_facts_of_an_unlisted_pack():
    got = catalog_view.skill_facts("no-such-pack", "x")
    assert got["pack"] == "no-such-pack" and got["licence"] == "" and "not in this catalog" in got["problem"]
