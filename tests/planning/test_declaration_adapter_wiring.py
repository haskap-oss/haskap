# tests/planning/test_declaration_adapter_wiring.py
# Purpose: Checks artifact declarations select existing check adapters without kind-id or
#   legacy-flag routing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from dataclasses import replace

from harness.workflow import artifacts, composed


def test_unfamiliar_kind_ids_use_their_declared_check_adapters(monkeypatch):
    findings = replace(artifacts.get("security-findings"), id="declaration-audit-findings")
    monkeypatch.setitem(artifacts.KINDS, findings.id, findings)
    # The loop engine's own checks are its table's, by kind (no kind declares one).
    monkeypatch.setitem(artifacts.LOOP_ENGINE_CHECKS, findings.id, "proofs")
    steps = [
        {"id": "attack", "mode": "write", "outputs": [{"kind": findings.id}]},
        {"id": "fix", "mode": "write", "outputs": [{"kind": "files", "path": "app.py"}]},
    ]

    loop = composed.machine(steps)

    assert loop["states"]["attack-proofs-find"]["check"] == "proofs"
    assert loop["states"]["fix-proofs-verify"]["check"] == "proofs"


def test_read_only_findings_keep_their_declared_proof_check():
    attacker = {"id": "attack", "mode": "read", "outputs": [{"kind": "security-findings"}]}
    assert artifacts.checks_for([attacker]) == {"proofs"}
    loop = composed.machine([attacker])
    assert loop["states"]["attack-proofs-find"]["check"] == "proofs"
