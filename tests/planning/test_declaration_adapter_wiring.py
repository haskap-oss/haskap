# tests/planning/test_declaration_adapter_wiring.py
# Purpose: Checks artifact declarations select existing check and reviewer adapters without
#   kind-id or legacy-flag routing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

from harness.decide import criteria_plan
from harness.loop import steps as loop_steps
from harness.workflow import artifacts, composed


def test_unfamiliar_kind_ids_use_their_declared_check_adapters(monkeypatch):
    model = replace(artifacts.get("cad-model"), id="declaration-audit-model")
    findings = replace(artifacts.get("security-findings"), id="declaration-audit-findings")
    monkeypatch.setitem(artifacts.KINDS, model.id, model)
    monkeypatch.setitem(artifacts.KINDS, findings.id, findings)
    # The loop engine's own checks are its table's, by kind (no kind declares one).
    monkeypatch.setitem(artifacts.LOOP_ENGINE_CHECKS, model.id, "cad")
    monkeypatch.setitem(artifacts.LOOP_ENGINE_REVIEWERS, model.id, "cad_view")
    monkeypatch.setitem(artifacts.LOOP_ENGINE_CHECKS, findings.id, "proofs")
    steps = [
        {"id": "model", "mode": "write", "outputs": [{"kind": model.id}]},
        {"id": "look", "mode": "review", "of": "model"},
        {"id": "attack", "mode": "write", "outputs": [{"kind": findings.id}]},
        {"id": "fix", "mode": "write", "outputs": [{"kind": "files", "path": "app.py"}]},
    ]

    loop = composed.machine(steps)

    assert loop["states"]["model-cad"]["check"] == "cad"
    assert loop["states"]["attack-proofs-find"]["check"] == "proofs"
    assert loop["states"]["fix-proofs-verify"]["check"] == "proofs"
    assert {"if": "cad_disputed", "to": "look"} in loop["states"]["model"]["next"]
    assert composed.reviewers_of(steps, steps[1]) == {"cad_view"}


def test_plan_cad_review_capability_comes_from_declarations_not_the_legacy_flag():
    def definition(writer, review):
        return {"stack": {"components": ["agent-steps"]},
                "parameters": {"steps": [writer, review]}}

    cad = definition(
        {"id": "model", "mode": "write", "outputs": [{"kind": "cad-model"}]},
        {"id": "look", "mode": "review", "of": "model"})
    ordinary = definition(
        {"id": "code", "mode": "write", "outputs": [{"kind": "files", "path": "app.py"}]},
        {"id": "look", "mode": "review", "of": "code", "cad_view": True})

    cad_cap = criteria_plan.of_definition(cad)
    ordinary_cap = criteria_plan.of_definition(ordinary)
    assert cad_cap["cad_check"] and cad_cap["cad_review"]
    assert not ordinary_cap["cad_check"] and not ordinary_cap["cad_review"]


def test_runtime_cad_review_uses_the_declared_reviewer_adapter(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool

    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, folder: {"candidate": candidate})

    class Engine:
        def __init__(self, writer, review):
            self.phase = SimpleNamespace(steps=composed.step_table([writer, review]))
            self.facts = {}
            self.doc = {"artifacts": {"current": {"candidate_id": "c1", "commit": "c" * 40},
                                      "steps": {}}}
            self.run_dir = tmp_path
            self.iteration = 1
            self.calls = []

        def _tree_sha(self, commit):
            return "t" * 40

        def _visit(self, name):
            return 1

        def _blocker(self, kind, why):
            raise AssertionError(why)

        async def _a_call(self, name, st, **kwargs):
            self.calls.append(kwargs)

    review = {"id": "look", "mode": "review", "of": "work"}
    cad = Engine({"id": "work", "mode": "write", "outputs": [{"kind": "cad-model"}]}, review)
    asyncio.run(loop_steps.act_review(cad, "look", SimpleNamespace(step="look")))
    assert cad.calls[0]["cad_review"]["candidate"]["commit"] == "c" * 40

    ordinary = Engine(
        {"id": "work", "mode": "write", "outputs": [{"kind": "files", "path": "app.py"}]},
        {**review, "cad_view": True})
    asyncio.run(loop_steps.act_review(ordinary, "look", SimpleNamespace(step="look")))
    assert ordinary.calls == [{}]


def test_read_only_findings_keep_their_declared_proof_check():
    attacker = {"id": "attack", "mode": "read", "outputs": [{"kind": "security-findings"}]}
    assert artifacts.checks_for([attacker]) == {"proofs"}
    loop = composed.machine([attacker])
    assert loop["states"]["attack-proofs-find"]["check"] == "proofs"
