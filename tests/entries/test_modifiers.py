# tests/entries/test_modifiers.py
# Purpose: The run modifiers' support matrix (harness.host.modifiers), held for every entry
#   adapters/index.yaml lists, in the style of connections (test_contract.py): for every kind
#   that can be attached and every connection, an entry supports it, or it does not apply to it
#   by what its own manifest says (a model for an entry that calls none, tests for one that
#   changes no files), or its manifest declares an exception with its reason; the list is
#   exact, so an exception the adapter would in fact honour fails too. The registry is closed;
#   a machine per step is honoured as the entry's compute support on a machine allows.
# Used by: pytest (scripts/run_tests.py collects it). Nothing runs: manifests only.

from __future__ import annotations

import pytest
import yaml

from harness.entries import manifest, registry
from harness.host import modifiers
from harness.paths import harness_root

LISTED = (yaml.safe_load((harness_root() / "adapters" / "index.yaml").read_text())
          or {}).get("entries") or []


def test_the_registry_is_closed_and_a_machine_per_step_is_available():
    assert set(modifiers.KINDS) == {"spread_reviewers", "model", "spending_cap", "time_limit",
                                    "checkpoint", "approval_mode", "tests_must_pass",
                                    "deliverables_to", "machine"}
    slot = modifiers.KINDS["machine"]
    assert slot.available and slot.scopes == ("step",)
    for k in modifiers.KINDS.values():
        assert set(k.scopes) <= {"run", "step"} and k.name


@pytest.mark.parametrize("entry_id", LISTED)
def test_every_modifier_is_honoured_or_its_exception_says_why(entry_id):
    m = registry.load_one(entry_id).manifest
    gaps = [(k, c) for k in modifiers.KINDS for c in ("", *manifest.CONNECTIONS)
            if modifiers.support(m, k, c)[0] == "unsupported"]
    assert not gaps, (f"{m.name} does not honour {gaps}: deliver it, or declare a modifier "
                      "exception with its reason")
    for x in (m.modifiers.exceptions if m.modifiers is not None else ()):
        conns = [x.connection] if x.connection else list(manifest.CONNECTIONS)
        assert any(modifiers.gap(m, x.modifier, c) for c in conns), (
            f"{m.name}'s exception for {x.modifier} is stale: its adapter honours it")
        assert modifiers.support(m, x.modifier, conns[0]) == (
            "exception", " ".join(x.reason.split()))


def test_what_does_not_apply_is_said_from_the_manifest():
    gl = registry.load_one("gitleaks").manifest
    assert modifiers.support(gl, "model") == ("not_applicable", "it calls no model")
    assert modifiers.support(gl, "tests_must_pass")[0] == "not_applicable"
    assert modifiers.support(gl, "time_limit") == ("supported", "")
    mini = registry.load_one("mini-swe-agent").manifest
    assert modifiers.matrix(mini)["tests_must_pass"] == {"status": "supported", "why": ""}
    # Claude Code's requests on its own sign-in are still counted by Haskap's meter, so a cap
    # in requests is honoured there; an orchestrator's on that plan declare they are not.
    cc = registry.load_one("claude-code").manifest
    assert modifiers.support(cc, "spending_cap", "claude_sub") == ("supported", "")
    ralph = registry.load_one("ralph-orchestrator").manifest
    assert modifiers.support(ralph, "spending_cap", "claude_sub")[0] == "exception"
    assert modifiers.support(ralph, "spending_cap", "api_key") == ("supported", "")


def test_an_exception_names_a_modifier_with_a_reason():
    data = registry.load_one("gitleaks").manifest.model_dump(by_alias=True, exclude_none=True)
    data["modifiers"] = {"exceptions": [{"modifier": "teleport", "reason": "it cannot do it"}]}
    with pytest.raises(ValueError, match="no modifier"):
        manifest.EntryManifest.model_validate(data)
    data["modifiers"] = {"exceptions": [{"modifier": "time_limit", "reason": "no"}]}
    with pytest.raises(ValueError, match="plain words"):
        manifest.EntryManifest.model_validate(data)


def test_a_machine_per_step_follows_the_compute_contract():
    # Penpot's stack is given only on this computer: its compute exceptions say why, here too.
    pp = registry.load_one("penpot").manifest
    status, why = modifiers.support(pp, "machine", "api_key")
    assert status == "exception" and "only on this computer" in why
    # Claude Code on the Claude plan keeps its sign-in here; on an API key it goes anywhere.
    cc = registry.load_one("claude-code").manifest
    assert modifiers.support(cc, "machine", "claude_sub")[0] == "exception"
    assert modifiers.support(cc, "machine", "api_key") == ("supported", "")
    assert modifiers.support(registry.load_one("gitleaks").manifest, "machine") == (
        "supported", "")
