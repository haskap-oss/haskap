# tests/planning/test_protocol_eligibility.py
# Purpose: Checks that which slot or step an agent may fill is decided by the slot's protocol and the agent's capabilities, never by a name.
# Used by: pytest (scripts/run_tests.py collects it).
# Journey 4 (agent part): a custom agent with Edit files leads a Lead Builder slot, and the slot
# keeps its lead variant and the run's delegation rule; a Coordinator refuses an agent that
# runs commands; a reviewer without Read files is refused; a helper never has more than its
# lead; Haskap's own functions are never fillable. Checked through harness.catalog.protocols
# and the run's own parameter check (harness.workflow.v4.check_parameters), with the real
# store under the test's own XDG_CONFIG_HOME. No provider is contacted.

from __future__ import annotations

import pytest

from harness.catalog import custom, protocols
from harness.delegation import agents as dlg_agents
from harness.workflow import agents as wf_agents
from harness.workflow import v4
from tests.planning.test_lead_profiles import CONFIG, _params

WRITER = {"name": "Careful writer", "capabilities": ["read_files", "edit_files",
                                                     "run_commands", "project_context"]}


# Provides the trial-mode pipeline config (module-scoped).
@pytest.fixture(scope="module")
def trial():
    from harness.config import load_config

    return load_config(CONFIG, mode="trial")


# Returns: params with the slot's agent replaced by custom agent cid and its snapshot taken,
#   derived again (variants follow the agents).
def _with(params: dict, slot: str, cid: str) -> dict:
    params["agents"][slot]["profile"] = cid
    params = wf_agents.derive(params)
    return {**params, "custom_agents": custom.snapshot([cid])}


# Returns: The problems check_parameters finds, as {path: message}.
def _problems(params: dict, trial) -> dict:
    return {p.path: p.message for p in v4.check_parameters(params, trial, CONFIG)}


# A custom agent with Edit files may fill the Lead Builder's slot: the slot keeps its lead
# variant (so the delegated implementation and its helper stay), the agent may ask for the
# helper declared under it with a builder's permissions, and a run that admits no helper is
# refused as for the built-in lead. A custom agent that only reads cannot take that slot.
def test_a_custom_agent_leads_a_lead_slot_and_keeps_the_delegation_rule(trial):
    cid = custom.create(WRITER).id
    led = _with(_params(trial, variants={"builder": "lead-builder"}), "builder-a", cid)
    assert led["variants"]["builder"] == "lead-builder"
    assert "implement-delegated" in led["stack"]
    assert _problems(led, trial) == {}
    assert wf_agents.lead_slots(led) == ["builder-a"]
    roster = dlg_agents.Roster(led["agents"])
    assert roster.may_ask("builder-a")
    assert roster.get("builder-a").kind == "builder"
    assert roster.get("builder-a--builder-helper").kind == "builder"

    none = {**led, "delegation": {**led["delegation"], "max_children": 0}}
    assert _problems(none, trial)["parameters.agents.builder-a.profile"] == (
        "Careful writer works through helpers and this run allows no helpers (max_children is "
        "0); turn delegation on or choose a workflow where the Builder works alone")

    reader = custom.create({"name": "Only reads", "capabilities": ["read_files"]}).id
    bad = _with(_params(trial, variants={"builder": "lead-builder"}), "builder-a", reader)
    assert _problems(bad, trial)["parameters.agents.builder-a.profile"] == (
        "Builder: A writer changes files to make its candidate; turn on Edit files for Only "
        "reads.")


# A Coordinator works only from what it is sent: an agent that runs commands is refused for
# its slot with the reason, and one without tools fills it.
def test_a_coordinator_refuses_an_agent_that_runs_commands(trial):
    runner = custom.create(WRITER).id
    assert protocols.eligible(runner, "coordinator") == [{
        "field": "capabilities", "blocks": "save", "message": (
            "Careful writer has Read files, Edit files and Run commands; a Coordinator works "
            "only from what it is sent. Choose an agent without them, or another step.")}]
    got = _problems(_with(_params(trial), "coordinator", runner), trial)
    assert got["parameters.agents.coordinator.profile"].startswith("Coordinator: Careful writer")
    judge = custom.create({"name": "Judge", "capabilities": ["project_context"]}).id
    assert _problems(_with(_params(trial), "coordinator", judge), trial) == {}


# A reviewer reads the work it judges: without Read files an agent is refused for a reviewer
# slot and a review step; with it, it may review.
def test_a_reviewer_without_read_files_is_refused():
    blind = custom.create({"name": "Blind", "capabilities": ["project_context"]})
    for pid in ("reviewer", "lead_reviewer"):
        assert protocols.eligible(blind, pid)[0]["message"] == (
            "A reviewer reads the work it judges; turn on Read files for Blind.")
    assert protocols.eligible(blind, "step_review")[0]["message"] == (
        "A review step reads the work it reviews; turn on Read files for Blind.")
    seeing = custom.create({"name": "Seeing", "capabilities": ["read_files", "see_images"]})
    assert protocols.eligible(seeing, "reviewer") == []
    assert protocols.eligible(seeing, "step_review", ("vision",)) == []
    assert protocols.eligible(blind, "step_work", ("vision",))[0]["message"] == (
        "This step needs an agent that sees images; turn on See images for Blind.")


# A helper has its lead's permissions or fewer: an agent that edits or runs commands may help a
# Lead Builder (as a builder) and a Lead Reviewer (in its own copy), not a Lead Researcher,
# which only reads; an agent that only reads may help any lead.
def test_a_helper_never_has_more_than_its_lead():
    doer = custom.create(WRITER).id
    reader = custom.create({"name": "Fact finder", "capabilities": ["read_files"]}).id
    assert doer in wf_agents.allowed_children("lead-builder")
    assert doer in wf_agents.allowed_children("lead-reviewer")
    assert doer not in wf_agents.allowed_children("lead-researcher")
    assert wf_agents.child_refusal("lead-researcher", doer) == (
        "it changes files, and Lead Researcher only reads: a helper has its lead's permissions "
        "or fewer, never more")
    for lead in ("lead-builder", "lead-reviewer", "lead-researcher"):
        assert reader in wf_agents.allowed_children(lead)
    assert protocols.helper_kind({"read_files"}, "builder") == "reader"
    assert protocols.helper_kind({"read_files", "run_commands"}, "reviewer") == "reviewer"
    assert dlg_agents.child_kind(doer, "reader") == "builder"
    assert not dlg_agents.may_serve(dlg_agents.child_kind(doer, "reader"), "reader")


# Haskap's own functions are never fillable, whatever the agent's capabilities; every built-in
# team agent may fill its own slot's protocol (the table matches what each executor builds).
def test_system_owned_functions_are_never_fillable_and_builtins_fit_their_slots():
    everything = custom.create({"name": "Everything", "capabilities": [
        "read_files", "edit_files", "run_commands", "web_access",
        "project_context", "run_records", "see_images", "browser"]}).id
    assert protocols.for_slot("designer") == "" and "designer" not in protocols.PROTOCOLS
    for slot in ("spec", "planner", "dependency-check", "escalation"):
        pid = protocols.for_slot(slot)
        assert protocols.PROTOCOLS[pid].system_owned, slot
        assert protocols.eligible(everything, pid)[0]["message"].startswith("Haskap runs ")
        assert custom.custom_options(slot) == []
    for slot, pid in protocols.SLOT_PROTOCOLS.items():
        if not protocols.PROTOCOLS[pid].system_owned:
            assert protocols.eligible(slot, pid) == [], (slot, protocols.eligible(slot, pid))


GLM = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}            # reads no images
CLAUDE = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}   # reads images


# One rule for a model that cannot do an agent's work (here: read images): it is skipped
# when the agent runs, as the Agents page says, so a chain with another model that can is
# accepted; only a chain where no model can is refused, with one sentence, before Start and
# for a custom agent's step alike.
def test_a_text_only_model_is_skipped_and_only_a_chain_without_any_is_refused(trial):
    params = _params(trial, ["implement", "browser-validation", "browser-screenshots",
                             "independent-review"])
    params["agents"]["visual-inspector"]["chain"] = [GLM, CLAUDE]
    got = _problems(params, trial)
    assert not [p for p in got if p.startswith("parameters.agents.visual-inspector")], got

    params["agents"]["visual-inspector"]["chain"] = [GLM]
    said = _problems(params, trial)["parameters.agents.visual-inspector.chain"]
    assert said.startswith("None of Visual inspector's models reads images, so it cannot run. "
                           "Add one in Agents."), said
    assert "GLM models are used for programming and text here" in said

    from harness.runtime import agent_profiles as ap
    from tests.execution.test_backup_layers import table

    rts = table({})
    seer = custom.create({"name": "Seer", "capabilities": ["read_files", "see_images"]})
    ap.save(seer.id, CLAUDE, [], rts=rts)
    ap._write({**ap.profiles_raw(), seer.id: {"primary": GLM, "backups": [], "saved_at": 1.0}})
    assert protocols.eligible(seer, "step_review", ("vision",)) == [{
        "field": "models", "blocks": "run",
        "message": "None of Seer's models reads images, so it cannot run. Add one in Agents."}]
