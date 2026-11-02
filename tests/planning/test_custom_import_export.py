# tests/planning/test_custom_import_export.py
# Purpose: Checks that a custom workflow travels as a portable, versioned file that carries no secret or permission, and that an import gains none and is validated before anything is written.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.workflow.custom_workflows exports a workflow with its custom agents as local refs
# (the agents' own fields from harness.catalog.custom.export_fields) and imports it as new
# items. These tests use the real stores under the test's own XDG_CONFIG_HOME; connection
# states come from tests/support/team_world.py; no provider is contacted.

from __future__ import annotations

import copy
import json

import pytest

from harness.catalog import custom
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings
from harness.workflow import custom_workflows as cw
from tests.support import team_world as tw

CFG = tw.CONFIG
# What an exported file may hold, at each level (nothing else).
FILE_KEYS = {"format", "version", "workflow", "agents"}
WORKFLOW_KEYS = {"name", "description", "stages", "settings"}
AGENT_KEYS = {"ref", *custom.EXPORTED}


# A person's saved workflow using two custom agents that have a model chain, Web search on
# and project context on, as a person would have set them up.
@pytest.fixture
def saved(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    planner = custom.create({"name": "Planner", "template": "research", "purpose": "Plans.",
                             "instructions": "Write two approaches.",
                             "capabilities": ["read_files", "project_context"]})
    judge = custom.create({"name": "Comparative Evaluator", "capabilities": [],
                           "instructions": "Compare the candidates."})
    for a in (planner, judge):
        ap.save(a.id, tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=rts)
        search_settings.save_profile(a.id, "on")
    wf = cw.create({"name": "Independent implementation", "description": "Two builders.",
                    "stages": [{"workflow": "prepare", "purpose": "Plan two approaches.",
                                "agents": {"research": planner.id}},
                               {"workflow": "implement", "builders": 2, "rounds": 2},
                               {"workflow": "independent-review",
                                "agents": {"coordinator": judge.id}}],
                    "settings": {"web_research": "off"}}, config=tw.config(), config_path=CFG)
    return {"workflow": wf, "planner": planner, "judge": judge}


# Returns: The import's result for doc, confirmed.
def _import(doc):
    return cw.import_workflow(doc, config=tw.config(), config_path=CFG)


# An export holds only the portable fields: no id, version, history, time, enabled state,
# model chain, Web search mode, project-context permission, allowance or path; the agents are
# local refs. Importing it makes new items with the same definition.
def test_round_trip_keeps_the_definition_and_strips_the_rest(saved):
    doc = cw.export_workflow(saved["workflow"].id)
    assert set(doc) == FILE_KEYS and (doc["format"], doc["version"]) == ("haskap-workflow", 1)
    assert set(doc["workflow"]) == WORKFLOW_KEYS
    assert all(set(a) <= AGENT_KEYS for a in doc["agents"])
    text = json.dumps(doc)
    for gone in (saved["workflow"].id, saved["planner"].id, saved["judge"].id, tw.GPT2,
                 "chain", "history", "saved_at", "created", "enabled", "allowance",
                 "project_context\": true", "search_connection", "/tmp", "/home"):
        assert gone not in text, gone
    assert [s["agents"] for s in doc["workflow"]["stages"]] == [{"research": "a1"}, {},
                                                               {"coordinator": "a2"}]

    rec, made = _import(doc)
    assert rec.id != saved["workflow"].id and rec.version == 1 and rec.enabled
    assert len(made) == 2 and not set(made) & {saved["planner"].id, saved["judge"].id}
    assert [s.workflow for s in rec.stages] == ["prepare", "implement", "independent-review"]
    assert rec.stages[0].agents == {"research": made[0]}
    assert rec.stages[2].agents == {"coordinator": made[1]}
    assert (rec.stages[1].builders, rec.stages[1].rounds) == (2, 2)
    assert rec.settings.web_research == "off"
    # The originals are still here, so the copies get the next free names.
    new = custom.get(made[0])
    assert (new.name, new.template, new.instructions) == ("Planner 2", "research",
                                                          "Write two approaches.")
    assert new.capabilities == ("read_files",), "an import never gains project context"
    assert custom.get(made[1]).name == "Comparative Evaluator 2"
    assert cw.validate(rec.body(), config=tw.config(), config_path=CFG)["ok"]
    # Exported again, the file is the same definition.
    again = cw.export_workflow(rec.id)
    assert again["workflow"] == doc["workflow"]


# Imported agents gain nothing: no model chain, Web search Off, project context off; the
# person's originals keep theirs.
def test_imported_agents_never_gain_permissions(saved):
    _rec, made = _import(cw.export_workflow(saved["workflow"].id))
    for cid in made:
        assert ap.get(cid) is None
        assert search_settings.saved().mode_of(cid) == "off"
        assert custom.get(cid).project_context is False
    assert ap.get(saved["planner"].id) is not None
    assert search_settings.saved().mode_of(saved["planner"].id) == "on"
    assert custom.get(saved["planner"].id).project_context is True


# A file asking for more than its definition is refused whole, nothing written: a chain or
# an allowance at any level, a capability Haskap does not know, an id of another computer's
# agent, an approval skipped (refused by the validator after the agents were checked: the
# agents made for it are removed again).
@pytest.mark.parametrize("change, words", [
    (lambda d: d.update(allowance_usd=50), "fields Haskap does not read: allowance_usd"),
    (lambda d: d["agents"][0].update(chain=[{"route": "openai"}]), "cannot hold 'chain'"),
    (lambda d: d["workflow"]["stages"][1].update(chain=[]), "Chain is not a workflow setting."),
    (lambda d: d["workflow"]["settings"].update(search_connection="openai"),
     "Search connection is not a workflow setting."),
    (lambda d: d["agents"][1].update(capabilities=["read_files", "publish"]), "'publish'"),
    (lambda d: d["workflow"]["stages"][0]["agents"].update(research="ca-0123456789"),
     "an agent of another computer"),
    (lambda d: d["workflow"]["settings"].update(approval="skip"), "your approval"),
])
def test_a_file_asking_for_more_is_refused_and_writes_nothing(saved, change, words):
    doc = copy.deepcopy(cw.export_workflow(saved["workflow"].id))
    change(doc)
    agents_before = set(custom.listing()["agents"])
    workflows_before = set(cw.listing()["workflows"])
    with pytest.raises((cw.WorkflowRefused, custom.AgentRefused)) as exc:
        _import(doc)
    said = json.dumps(getattr(exc.value, "validation", None) or exc.value.problems)
    assert words in said, said
    assert set(custom.listing()["agents"]) == agents_before
    assert set(cw.listing()["workflows"]) == workflows_before


# Another format or version and a file over the size limit are refused with why, before any
# field is read.
def test_format_version_and_size_are_refused(saved):
    doc = cw.export_workflow(saved["workflow"].id)
    got = cw.parse_import({**doc, "version": 2})
    assert got["problems"] == ["This file has version 2; this Haskap reads version 1 only."]
    got = cw.parse_import({**doc, "format": "something-else"})
    assert got["problems"] == ["The file is not a Haskap workflow or agent."]
    big = copy.deepcopy(doc)
    big["workflow"]["description"] = "x" * (cw.MAX_FILE_BYTES + 1)
    got = cw.parse_import(big)
    assert got["problems"] == ["The file is larger than 256 KB."]
    assert not cw.parse_import("not an object")["ok"]


# An agent file the import refuses names the field of each problem, as the Import dialog shows
# only the sentences: a missing field, a value of the wrong kind, one too long, unknown limits.
def test_each_import_refusal_names_its_field(saved):
    agent = custom.export_agent(saved["planner"].id)["agent"]
    bad = {**agent, "name": 5, "description": "d" * 300, "limits": {"speed": 3}}
    got = cw.parse_import({"format": "haskap-agent", "version": custom.EXPORT_VERSION, "agent": bad})
    assert not got["ok"] and len(got["problems"]) == 3, got
    words = " ".join(got["problems"])
    for field in ("Name", "Short description", "Limits"):
        assert field in words, got["problems"]
    gone = {k: v for k, v in agent.items() if k != "work_kind"}
    got = cw.parse_import({"format": "haskap-agent", "version": custom.EXPORT_VERSION, "agent": gone})
    assert got["problems"] == ["The file has no work_kind."], got


# The preview says what an import makes and gives, and writes nothing.
def test_the_preview_writes_nothing(saved):
    parsed = cw.parse_import(cw.export_workflow(saved["workflow"].id))
    before = (set(custom.listing()["agents"]), set(cw.listing()["workflows"]))
    view = cw.preview(parsed)
    assert view["kind"] == "workflow" and view["name"] == "Independent implementation"
    assert [a["name"] for a in view["agents"]] == ["Planner 2", "Comparative Evaluator 2"]
    assert ("Imported agents get no model, Web search Off, project context Off, and no Web "
            "access, and Downloads set to Package registries.") in view["lines"]
    assert (set(custom.listing()["agents"]), set(cw.listing()["workflows"])) == before
