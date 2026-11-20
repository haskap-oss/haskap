# tests/planning/test_team_resolution.py
# Purpose: Checks that a definition built from its agents' chains validates and compiles what it
#   records, keeps reviewers out of the builder's model family, and is checked again at Start,
#   including the GLM API and GLM Coding Plan rules.
# Used by: pytest (scripts/run_tests.py collects it).
# The definitions are version 4, resolved by v4.resolve_parameters from the default stack's
# agents. How a new run's team is built from saved agent profiles is in
# tests/planning/test_team_agents.py; a definition without agents is refused
# (tests/planning/test_chain_policy.py). Start refuses an agent recorded on the GLM API (Haskap
# does not support that connection); Haskap's conversation can run on the GLM Coding
# Plan but never on the GLM API; the Coding Plan is not usable without the pinned Claude Code and
# says what to install. Z.ai and Anthropic are local stand-ins, and the Z.ai stand-in's request
# log confirms that resolving a team or saving a key asks Z.ai nothing.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.config import load_config
from harness.models import Role
from harness.providers import accounts, availability
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys
from harness.subscription import claude_code
from harness.workflow import definition as wf
from harness.workflow import v4
from tests.support import kimi_standin, provider_standin, zai_standin
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Provides (Z.ai stand-in, Anthropic stand-in) with scratch XDG dirs, a stand-in installed
# Claude Code and the endpoints pointed at the stand-ins. Shuts both down afterwards and asserts
# that the Z.ai stand-in received no request.
@pytest.fixture
def stand_ins(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(claude_code, "installed",
                        lambda: {"binary": "/nonexistent/claude", "version": "0.0.0-test"})
    zai, std = zai_standin.start(), provider_standin.start()
    monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps(
        {"glm-coding": zai.base,
         "anthropic": f"http://127.0.0.1:{std.server_address[1]}"}))
    yield zai, std
    zai.shutdown()
    std.shutdown()
    # Z.ai documents no model list and no free check: resolving a team, or
    # saving a key, never asks it anything.
    assert zai.requests == [] and zai.gets == [] and zai.violations == []


# Saves the stand-ins' keys for the named connections ("kimi", "kimi-code", "glm-coding",
# "anthropic").
# Side effects: writes the key file under the scratch XDG config.
def _connect(*which):
    if "kimi" in which:
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    if "kimi-code" in which:
        provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    if "glm-coding" in which:
        provider_keys.save("glm-coding", zai_standin.CODING_KEY)
    if "anthropic" in which:
        provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])


# Builds the default stack's parameters with every agent on model, the reviewers on Claude
# Sonnet, except the slots named in chains (slot id -> model ids); allowance approved.
# Returns: the v4 parameters.
def _team(cfg, model="kimi/kimi-k3", **chains):
    p = v4.build_parameters(cfg)
    for slot, a in p["agents"].items():
        models = chains.get(slot) or (["anthropic/claude-sonnet-5"] if "reviewer" in slot
                                      else [model])
        a["chain"] = [{"route": m.split("/")[0], "model": m} for m in models]
    p["allowance_approved"] = True
    return p


# A version 4 definition resolved from the agents' chains validates and compiles the models it
# records (the planner follows the coordinator); with the Kimi key deleted, Start reports every
# Kimi agent's chain and no reviewer's.
def test_a_version_4_definition_compiles_what_it_records_and_start_rechecks(stand_ins):
    _connect("kimi", "anthropic")
    cfg = load_config(CONFIG, mode="trial")
    params = _team(cfg, **{"security-reviewer": ["anthropic/claude-sonnet-5", "anthropic/claude-opus-5"]})
    definition = v4.resolve_parameters(params, cfg, CONFIG)
    assert definition["version"] == 4 and "agents" in definition["parameters"]
    assert wf.validate(definition, cfg, CONFIG)["version"] == 4
    compiled = wf.compile_config(definition, cfg, CONFIG)
    assert compiled.builders[0].llm.model == "kimi/kimi-k3"
    assert compiled.builders[0].llm.api_key_env == "KIMI_API_KEY"
    assert compiled.roles[Role.PLANNER].model == "kimi/kimi-k3", "planner follows the coordinator"
    assert [s.model for s in compiled.security_reviewers] == [
        e["model"] for e in params["agents"]["security-reviewer"]["chain"]]
    assert v4.availability_problems(definition) == []
    # Kimi's key removed after resolving: Start says so for every Kimi agent.
    provider_keys.delete("kimi")
    problems = v4.availability_problems(definition)
    assert problems and all("Kimi Platform" in p.message for p in problems)
    assert {p.path for p in problems} == {f"parameters.agents.{k}.chain" for k in params["agents"]
                                          if "reviewer" not in k}


# A Documentation backup that would leave the reviewers no model outside the families that
# build the change is named on the setup page, as a builder's backup is; a backup that keeps
# them independent is not.
def test_a_documentation_backup_that_would_cost_the_reviewers_independence_is_named(stand_ins):
    from harness.workflow import agents as team_agents

    _connect("kimi", "anthropic")
    cfg = load_config(CONFIG, mode="trial")
    params = _team(cfg, documentation=["kimi/kimi-k3", "anthropic/claude-opus-5"])
    notes = [n for n in team_agents.availability(params)["notes"]
             if n.get("kind") == "reviewer_independence"]
    assert [n["agent"] for n in notes] == ["documentation"], notes
    assert notes[0]["backup"]["model"] == "anthropic/claude-opus-5"
    assert "moves to its backup" in notes[0]["message"]
    assert set(notes[0]["reviewers"]) >= {"security-reviewer"}
    kept = _team(cfg, documentation=["kimi/kimi-k3", "kimi/kimi-k2.6"])
    assert not [n for n in team_agents.availability(kept)["notes"]
                if n.get("kind") == "reviewer_independence"]


# A builder's family, and a reviewer of the same family on another model.
# The Documentation role writes part of the change: on the builder's plan too.
FAMILIES = {
    "kimi": ({}, "kimi/kimi-k2.6", "(Kimi)"),
    "glm-coding": ({"builder-a": ["glm-coding/glm-5.3"], "documentation": ["glm-coding/glm-5.3"]},
                   "glm-coding/glm-5.3-flash", ""),
}


# A security reviewer from the builder's family (Kimi, or the GLM Coding Plan) on another model
# is refused as reviewer_independence; the same team without it has no problem.
@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_reviewers_from_the_builders_family_are_refused(stand_ins, family):
    builders, reviewer, says = FAMILIES[family]
    _connect("kimi", "glm-coding", "anthropic")
    cfg = load_config(CONFIG, mode="trial")
    model = "anthropic/claude-sonnet-5" if builders else "kimi/kimi-k3"
    assert [str(p) for p in v4.check_parameters(_team(cfg, model, **builders), cfg, CONFIG)] == []
    params = _team(cfg, model, **builders, **{"security-reviewer": [reviewer]})
    problems = v4.check_parameters(params, cfg, CONFIG)
    assert any(p.path == "parameters.agents.security-reviewer.chain"
               and p.code == "reviewer_independence" and says in p.message for p in problems), problems


# A definition recorded on GLM API models validates and compiles as recorded (nothing is
# substituted); with only the Coding Plan connected, Start refuses exactly the GLM API agents,
# and once a GLM API key is saved it refuses none.
def test_start_refuses_the_glm_api_agents_until_its_key_is_saved(stand_ins):
    _connect("glm-coding", "anthropic")
    cfg = load_config(CONFIG, mode="trial")
    params = _team(cfg, "glm/glm-5.3")
    definition = v4.resolve_parameters(params, cfg, CONFIG)
    assert wf.validate(definition, cfg, CONFIG)["version"] == 4
    compiled = wf.compile_config(definition, cfg, CONFIG)
    assert compiled.builders[0].llm.model == "glm/glm-5.3"
    assert compiled.roles[Role.PLANNER].model == "glm/glm-5.3", "planner follows the coordinator"
    assert [s.model for s in compiled.security_reviewers] == ["anthropic/claude-sonnet-5"]
    problems = v4.availability_problems(definition)
    glm_slots = {k for k, a in params["agents"].items() if a["chain"][0]["route"] == "glm"}
    assert {p.path for p in problems} == {f"parameters.agents.{k}.chain" for k in glm_slots}, \
        [str(p) for p in problems]
    provider_keys.save("glm", zai_standin.KEY + "-padded-to-length")
    assert [str(p) for p in v4.availability_problems(definition)] == []


# The GLM Coding Plan route is usable with the pinned Claude Code, and without it is
# not_installed with a reason naming `./setup.sh install claude-code`.
def test_the_coding_plan_is_not_usable_without_claude_code_and_says_what_to_install(
        stand_ins, monkeypatch):
    _connect("glm-coding")
    r = accounts.routes()["glm-coding"]
    assert r.usable
    assert availability.of({"route": "glm-coding", "model": "glm-coding/glm-5.3"})["available"]
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    r = accounts.routes()["glm-coding"]
    assert (r.state, r.usable) == ("not_installed", False)
    assert "./setup.sh install claude-code" in r.reason
    a = availability.of({"route": "glm-coding", "model": "glm-coding/glm-5.3"})
    assert not a["available"] and "install claude-code" in a["reason"]


# Haskap never runs on GLM: it sees attached pictures itself, so the Coding Plan's and the
# GLM API's models are refused for it as models that read no images; a model that reads
# images is saved, with a backup, and each refusal changes nothing.
def test_the_task_planner_conversation_never_runs_on_glm(stand_ins):
    plan = tw.sel("glm-coding", "glm-coding/glm-5.3")
    _connect("glm-coding")
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("spec", plan, [])
    assert "Haskap needs image input; this model does not offer it." in json.dumps(
        refused.value.problems)
    assert ap.get("spec") is None, "a refusal changes nothing"
    _connect("anthropic")
    sonnet = tw.sel("anthropic", "anthropic/claude-sonnet-5")
    opus = tw.sel("anthropic", "anthropic/claude-opus-5")
    ap.save("spec", sonnet, [opus])
    assert [e["available"] for e in ap.view("spec")["chain"]] == [True, True]
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("spec", sonnet, [tw.sel("glm", "glm/glm-5.3")])
    assert "Haskap needs image input; this model does not offer it." in json.dumps(
        refused.value.problems)
    assert ap.get("spec").backups == [opus], "a refusal changes nothing"
    assert not availability.of(plan, ap.BY_ID["spec"].needs, profile="spec")["available"]
