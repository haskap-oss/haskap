# tests/planning/test_plan_options.py
# Purpose: Checks typed Task Planner choices, their validation, resolved-plan deduplication,
#   request estimates and affordability, and compatibility with a single-plan answer.
# Used by: pytest (scripts/run_tests.py collects it).
# All planner output is scripted; no provider or real model is called.

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from harness.agents import spec
from harness.agents.schemas import PlanOptionOut, SetupOut, SpecOut
from harness.decide import spec_session
from harness.workflow import plan_options

ROOT = Path(__file__).resolve().parents[2]
TICKET = {"id": "T-1", "problem": "app.py:total adds one too many. Fix it.",
          "expected_files": ["app.py"], "new_files": [], "new_symbols": [], "external_names": [],
          "definition_of_done": "total([1, 2]) returns 3.",
          "acceptance_criteria": ["total([1, 2]) returns 3"]}


# Returns: A minimal planning conversation whose human words are text.
def _conversation(text: str = ""):
    return SimpleNamespace(preferred_workflow="", plan_state={},
                           turns=[SimpleNamespace(who="human", text=text)] if text else [])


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


# A legacy single-plan answer returns exactly the recommendation it returned before, with no
# comparison or estimation fields added.
def test_no_options_preserves_the_single_plan_recommendation(config):
    session = _conversation()
    setup = SetupOut(stack=["implement"], builders=1)
    assert spec.recommendation_for(session, setup, config) == spec.recommendation_from(setup, config)


# Every proposed setup is validated, even when the final three-entry cap leaves one out. A
# duplicate after ordinary stack repair merges its useful label into the recommended entry.
def test_options_are_validated_then_merged_and_capped(config, monkeypatch):
    seen = []
    original = spec.recommendation_from

    def checked(setup, cfg, *, preferred=""):
        seen.append(setup)
        return original(setup, cfg, preferred=preferred)

    monkeypatch.setattr(spec, "recommendation_from", checked)
    monkeypatch.setattr(plan_options, "_estimate", lambda _plan, _config: (10, 20))
    setup = SetupOut(stack=["implement"], builders=1, rounds=2, options=[
        _option("Small", "Choose this for a clear small task.",
                stack=["independent-review", "implement"]),
        _option("Compare", "Choose this when two approaches are worth building.", builders=2),
        _option("One round", "Choose this for a narrow change.", rounds=1),
    ])
    rec = spec.recommendation_for(_conversation(), setup, config)
    assert len(seen) == 4, "the primary and all three proposed options were validated"
    assert len(rec["options"]) == plan_options.MAX_PLAN_OPTIONS == 3
    first, second, third = rec["options"]
    assert first["title"] == "Small" and first["recommended"] is True
    assert first["plan"]["stack"] == ["implement", "independent-review"]
    assert second["title"] == "Compare" and second["recommended"] is False
    assert third["title"] == "One round"
    assert rec["recommendation_reason"].count("\n") == 0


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


# The person's request ceiling follows every alternative, including one whose own setup omitted
# it. No subscription-remaining figure is invented.
def test_a_persons_request_cap_applies_to_every_option(config):
    setup = SetupOut(stack=["implement"], request_limit=1,
                     options=[_option("One round", "For a narrow task.", rounds=1)])
    rec = spec.recommendation_for(_conversation("Keep it under 1 request."), setup, config)
    assert len(rec["options"]) == 2
    for option in rec["options"]:
        assert option["plan"]["request_limit"] == 1
        assert option["affordable"] is False
        assert option["estimate"]["expected_requests"] > 1
        assert option["time_estimated"] is False
        assert "subscription" not in option["reason"].lower()


# A complete scripted planner turn stores the primary recommendation and options through the
# ordinary accepted_plan path. Existing saved records without options need no migration.
def test_scripted_planner_turn_saves_options(tmp_path, config, monkeypatch):
    from harness.models import Role

    config = config.model_copy(update={"roles": {**config.roles, Role.SPEC: next(
        iter(config.roles.values()))}})
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    setup = SetupOut(stack=["implement"], builders=1, options=[_option()])
    answer = SpecOut(ready=True, reply="Ready.", ticket=TICKET, setup=setup)

    async def scripted(**_kwargs):
        return answer, object()

    monkeypatch.setattr("harness.agents.sdk_stages.run_traced_role", scripted)
    session = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix total.")
    spec_session.append(session, "human", "Fix total.")
    tickets = tmp_path / "tickets"
    done = asyncio.run(spec.advance(
        session=session, config=config, config_path=ROOT / "config/pipeline.yaml",
        tickets_root=tickets))
    assert done.status == "ready"
    saved = spec_session.load(tickets, session.session_id).recommendation
    assert saved["stack"] == ["implement", "independent-review"]
    assert len(saved["options"]) == 1
    assert saved["options"][0]["recommended"] is True
    assert saved["options"][0]["plan"] == {k: v for k, v in saved.items()
                                          if k not in ("options", "recommendation_reason")}
    assert saved["options"][0]["estimate"]["expected_requests"] > 0
    assert saved["options"][0]["time_estimated"] is False


# Adjust plan's workflow-keeping rule also changes the recommended entry, rather than leaving it
# pointing at the workflow the planner proposed before that rule ran.
def test_adjust_plan_rebases_the_recommended_option(tmp_path, config, monkeypatch):
    monkeypatch.setattr(plan_options, "_estimate", lambda _plan, _config: (10, 20))
    before = spec.recommendation_from(SetupOut(stack=["evidence-research"]), config)
    session = SimpleNamespace(
        recommendation=before, ticket_versions=[], ticket_path="", preferred_workflow="",
        plan_state={}, turns=[SimpleNamespace(who="human", text="Use one round.")])
    setup = SetupOut(stack=["implement"], rounds=1, options=[_option(rounds=1)])
    rec, _ticket, _reply = spec.accepted_plan(session, setup, object(), "Ready.", config, tmp_path)
    assert rec["stack"] == ["evidence-research"]
    assert rec["options"][0]["plan"]["stack"] == rec["stack"]
    assert rec["options"][0]["recommended"] is True


# The planner is asked for one choice on clear small work and more only for real trade-offs.
def test_planner_prompt_bounds_options_to_real_tradeoffs():
    prompt = spec.workflows_section()
    assert "1 to 3 complete choices" in prompt
    assert "clear small task, give exactly one" in prompt
    assert "only for real trade-offs" in prompt
    assert "top-level setup as the recommended fallback" in prompt
