# tests/planning/test_designer_agent_settings.py
# Purpose: Checks Designer catalogue settings, proposal inheritance and preservation of unchanged step parameters.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy

from harness.catalog import agent_settings
from harness.workflow import designer
from tests.planning.test_designer import GOOD


def test_designer_catalogue_has_current_settings_and_availability():
    text = designer.catalogue_text()
    assert "Current agent settings" in text
    assert "AGENT SETTING CHOICES" in text
    assert "web_search" in text and "communication" in text and "interrupts" in text
    assert "board" in text and "available" in text


def test_designer_edit_preserves_unmentioned_parameters_and_empty_object_clears():
    base = designer.to_record(copy.deepcopy(GOOD))
    base["stages"][0]["parameters"] = {
        "communication": "board", "interrupts": "asks", "reason": "Share and clarify."}
    record = designer.to_record(copy.deepcopy(GOOD), base=base)
    assert record["stages"][0]["parameters"] == base["stages"][0]["parameters"]
    assert designer.parameter_changes(base, record) == []

    clearing = copy.deepcopy(GOOD)
    clearing["steps"][0]["parameters"] = {}
    changed = designer.to_record(clearing, base=base)
    assert "parameters" not in changed["stages"][0]
    assert designer.parameter_changes(base, changed) == [
        "s1: communication board → from the agent profile",
        "s1: interrupts asks → from the agent profile",
    ]


def test_designer_edit_preserves_workflow_role_parameters():
    proposal = {"name": "Built in", "description": "Built-in stages.", "steps": [{
        "type": "workflow", "workflow": "independent-review", "purpose": "", "roles": [
            {"role": "reviewer-security", "agent": "reviewer-security", "parameters": None},
        ]}]}
    base = {"stages": [{"type": "workflow", "workflow": "independent-review", "parameters": {
        "reviewer-security": {"communication": "handoffs", "reason": "Allow typed hand-offs."}}}]}
    record = designer.to_record(proposal, base=base)
    assert record["stages"][0]["parameters"] == base["stages"][0]["parameters"]

    proposal["steps"][0]["roles"][0]["parameters"] = {}
    changed = designer.to_record(proposal, base=base)
    assert "parameters" not in changed["stages"][0]


def test_available_board_parameter_is_accepted_before_a_run():
    params = {"agents": {"step-one": {"profile": "builder"}},
              "agent_parameters": {"step-one": {"communication": "board"}}}
    assert agent_settings.parameter_problems(params) == []
