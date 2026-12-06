# tests/planning/test_plan_options.py
# Purpose: Checks typed plan choices (SetupOut.options) and harness.workflow.plan_options: the
#   give-ups from plan differences, request estimates and affordability.
# Used by: pytest (scripts/run_tests.py collects it).
# No provider or real model is called.

from __future__ import annotations

import pytest
from pydantic import ValidationError

from harness.agents.schemas import PlanOptionOut, SetupOut
from harness.workflow import plan_options


# Returns: An option with a complete setup, defaulting to one ordinary implementation builder.
def _option(title="One", when="Choose this for a small task.", **setup):
    values = {"stack": ["implement"], "builders": 1, "rounds": 2, **setup}
    return PlanOptionOut(title=title, when=when, setup=SetupOut(**values))


# The new field is optional for old answers, capped, and cannot recursively contain choices.
def test_setup_options_are_backward_compatible_typed_and_one_level():
    assert SetupOut().options == []
    schema = SetupOut.model_json_schema()
    definition = schema.get("$defs", {}).get("SetupOut", schema)
    assert definition["properties"]["options"]["maxItems"] == 3
    with pytest.raises(ValidationError):
        SetupOut(options=[_option() for _ in range(4)])
    with pytest.raises(ValidationError, match="cannot contain more options"):
        _option(options=[_option()])


# Give-ups come from resolved differences, not planner prose: fewer builders and rounds, no
# independent review, and a workflow present only in the recommended plan.
def test_giveups_are_derived_from_plan_differences(monkeypatch):
    monkeypatch.setattr(plan_options, "_estimate", lambda _plan, _config: (10, 20))
    primary = {"stack": ["prepare", "implement", "independent-review"], "builders": 2,
               "rounds": 3, "explanation": "model prose must not be copied"}
    alternative = {"stack": ["implement"], "builders": 1, "rounds": 1,
                   "explanation": "an invented give-up"}
    rec = plan_options.build(primary, [{"title": "Less", "when": "For a narrow task.",
                                       "plan": alternative}], object())
    assert rec["options"][0]["giveups"] == []
    assert rec["options"][1]["giveups"] == [
        "1 fewer builder", "independent review", "2 fewer revision rounds",
        "the Plan a change workflow"]
    assert "invented" not in str(rec["options"][1]["giveups"])


# Both estimate functions receive the resolved workflow parameters. Only an explicit cap below
# expected requests is unaffordable; worst case and unknown subscription balances are not used.
def test_estimates_and_explicit_request_cap_affordability(monkeypatch):
    calls = []

    def expected(params):
        calls.append(("expected", params))
        return {"requests": 12 if params["builders"] == 2 else 8}

    def worst(params, _config):
        calls.append(("worst", params))
        return 40 if params["builders"] == 2 else 25

    monkeypatch.setattr(plan_options, "parameters_for",
                        lambda plan, _config: {"stack": plan["stack"],
                                               "builders": plan["builders"]})
    monkeypatch.setattr("harness.workflow.estimate.expected_requests", expected)
    monkeypatch.setattr("harness.workflow.estimate.worst_case", worst)
    primary = {"stack": ["implement"], "builders": 2, "request_limit": 10}
    alternative = {"stack": ["implement"], "builders": 1}
    rec = plan_options.build(primary, [{"title": "One", "when": "For one approach.",
                                       "plan": alternative}], object())
    capped, uncapped = rec["options"]
    assert capped["estimate"] == {"expected_requests": 12, "worst_case": 40}
    assert capped["affordable"] is False and "10-request cap" in capped["reason"]
    assert "12 expected requests" in capped["reason"]
    assert uncapped["estimate"] == {"expected_requests": 8, "worst_case": 25}
    assert uncapped["affordable"] is True and uncapped["reason"] == ""
    assert all(o["time_estimated"] is False for o in rec["options"])
    assert [kind for kind, _params in calls] == ["expected", "worst"] * 2


