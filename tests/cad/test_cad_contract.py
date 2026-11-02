# tests/cad/test_cad_contract.py
# Purpose: Checks that a Design a CAD part task states the CAD contract first and consistently: its ticket names cad/model.py and no other model source, export or CAD library, and its builder's message opens with the contract, says what its terminal truly reaches and asks for no failing test of a fix.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Task Planner's answer is a scripted SpecOut (no model is asked); the builder's message is
# built by the build stage's own helpers (sdk_stages._builder_head, _builder_tail) and the
# loop brief's network line by the engine's own words (Engine._network_words).

from __future__ import annotations

from types import SimpleNamespace

from harness.agents import sdk_stages
from harness.agents import spec as spec_mod
from harness.agents.schemas import SpecOut
from harness.cad import check as cad_check
from harness.runtime import terminal_net

TICKET = {"id": "T-1", "problem": "A desk lamp joint: two arms and a pin.",
          "expected_files": ["README.md"],
          "new_files": ["desk_lamp_joint.py", "desk_lamp_joint.step", "test_desk_lamp_joint.py"],
          "new_symbols": [], "external_names": ["cadquery", "OCP.BRepPrimAPI", "numpy"],
          "definition_of_done": "1. The joint has 3 parts.",
          "acceptance_criteria": [("The assembly has exactly 3 separate parts: arm_a, arm_b "
                                   "and pin.")]}


# Returns: The ticket the Task Planner's answer with setup becomes.
def _ticket(setup: dict):
    out = SpecOut.model_validate({"ready": True, "reply": "Ready.", "ticket": TICKET,
                                  "setup": setup, "notes": "", "refusal": ""})
    return spec_mod._to_ticket(out)


# A Design a CAD part plan's ticket names cad/model.py as the model and none of the other model
# sources, STEP files or CAD libraries the planner wrote; another plan's ticket is unchanged.
def test_a_cad_design_ticket_names_only_the_contracts_files():
    t = _ticket({"stack": ["cad-design"]})
    assert t.new_files == ("cad/model.py",) and t.expected_files == ("README.md",)
    assert t.external_names == ("numpy",)
    plain = _ticket({"stack": ["implement", "independent-review"]})
    assert plain.new_files == tuple(TICKET["new_files"])
    assert "cadquery" in plain.external_names
    again, changes = cad_check.cad_ticket(t)
    assert again is t and changes == []


# The CAD builder's message opens with the CAD contract, then the task as the contract has it,
# and ends without asking for a test that fails without a fix; any other builder's is as
# before. The loop brief's network line says what the CAD Builder's terminal reaches: none.
def test_the_cad_builders_message_states_the_contract_first(monkeypatch):
    t = _ticket({"stack": ["implement"]})
    head = sdk_stages._builder_head(t, None, cad=True)
    assert head.startswith(cad_check.CONTRACT)
    assert "desk_lamp_joint" not in head and "cadquery" not in head and "cad/model.py" in head
    assert "Files to create: cad/model.py" in head
    assert "fails without your fix" not in sdk_stages._builder_tail("/w", cad=True)
    assert "fails without your fix" in sdk_stages._builder_tail("/w", cad=False)
    assert sdk_stages._builder_head(t, None, cad=False).startswith("TICKET T-1")
    from harness.agents import chain as chain_mod

    monkeypatch.setattr(chain_mod, "calling_profile",
                        lambda role, agent=None: {"step-s1": "cad-builder"}.get(agent, "builder"))
    assert sdk_stages._cad_builder("step-s1") and not sdk_stages._cad_builder("b1")

    from harness.loop.engine import Engine

    roles = {"s1": SimpleNamespace(role="builder", profile="cad-builder"),
             "b1": SimpleNamespace(role="builder", profile="builder"),
             "s2": SimpleNamespace(role="evaluator", profile="cad-reviewer")}
    e = SimpleNamespace(agents=SimpleNamespace(roles=roles), doc={"permissions": {"network": "none"}})
    said = {a: Engine._network_words(e, SimpleNamespace(agent=a, read_only=False))
            for a in roles}
    assert said == {"s1": "none in your terminal",
                    "b1": "your terminal reaches only the package registries (PyPI, npm)",
                    "s2": "no terminal"}, said
    assert terminal_net.decide("builder", False, "cad-builder") == terminal_net.NONE


# The plan card of a CAD plan says which criteria Haskap's CAD check measures (their words take
# a form it reads), which the CAD Reviewer judges in 3D, and which other evidence shows; never
# that the check measures them all. A plan without CAD steps says nothing of it.
def test_the_plan_says_which_criteria_the_cad_check_measures():
    from harness.models import CriterionCheck, Ticket
    from harness.ui import plan_view

    t = Ticket(id="T-1", problem="An enclosure.", definition_of_done="As the criteria say.",
               acceptance_criteria=("The assembly has exactly 2 separate parts: box and lid.",
                                    "The box measures 64 x 44 x 24 mm.",
                                    "The lid has two snap hooks on its long sides.",
                                    "The README says how to print it."),
               criteria_checks=(CriterionCheck(id="AC3", verify_by="records:cad_review"),))
    cad = {"parameters": {"steps": [
        {"id": "s1", "mode": "write", "outputs": [{"kind": "cad-source"}]},
        {"id": "s2", "mode": "review", "of": "s1", "cad_view": True}]}}
    assert plan_view.cad_evidence(cad, t) == (
        "Haskap's CAD check measures AC1, AC2. The CAD Reviewer judges AC3 in 3D "
        "(reviewer-judged). Tests or reviews show AC4.")
    assert plan_view.cad_evidence({"parameters": {"stack": ["implement"]}}, t) == ""
