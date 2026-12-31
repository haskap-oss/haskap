# tests/entries/test_every_connection.py
# Purpose: The catalog's rule: every listed entry works on every kind of connection (an API
#   key, OpenRouter, a local model, a Claude plan, a ChatGPT plan, Kimi Code, the GLM Coding
#   Plan and GitHub Copilot). Read from each manifest by the support rules themselves
#   (harness.entries.support.adapter_refusal: its routes, its exceptions, the gaps Haskap has),
#   never from what this computer has now. The rule is checked on a compute the entry supports:
#   this computer for most, or only a machine for one that runs its appliance on a machine's own
#   Docker (compute.local False, sandbox.needs machine-appliance). An entry that cannot meet it on
#   any compute it supports is taken out of adapters/index.yaml, not excepted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import manifest, registry, support

LISTED = registry.listed()
EIGHT = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub",
         "copilot_sub", "antigravity_sub")


def test_haskap_has_the_eight_kinds_of_connection():
    assert tuple(manifest.CONNECTIONS) == EIGHT
    assert support.AVAILABLE_CONNECTIONS == frozenset(EIGHT)


@pytest.mark.parametrize("entry_id", LISTED)
def test_a_listed_entry_works_on_every_connection(entry_id):
    m = registry.load_one(entry_id).manifest
    # On this computer, or (a machine-appliance entry that cannot run here) on a machine.
    compute = "local" if m.compute.local else "machine"
    refused = {c: support.adapter_refusal(m, c, compute) for c in EIGHT}
    assert {c: why for c, why in refused.items() if why} == {}, entry_id
    # Nothing in its manifest says otherwise: no connection marked unsupported (an entry that
    # calls no model, protocol "none", uses none and works on every one), and no exception on the
    # compute it runs on (an exception on another compute is about that compute, not the
    # connection: tests/entries/test_contract.py holds those to the deliberate ones).
    if m.models is not None and m.kind != "skill-pack" and m.models.protocol != "none":
        assert "unsupported" not in m.models.connections.values(), entry_id
    assert not [x for x in m.exceptions if compute in x.compute], entry_id


# The rule is checked, not assumed: an entry marked unsupported on one connection, or excepted
# there, is caught.
def test_an_entry_that_misses_a_connection_is_caught():
    m = registry.load_one("bernstein").manifest
    off = m.model_copy(update={"models": m.models.model_copy(update={
        "connections": {**m.models.connections, "kimi_sub": "unsupported"}})})
    assert support.adapter_refusal(off, "kimi_sub", "local")
    assert not support.adapter_refusal(m, "kimi_sub", "local")


# Every connection Haskap offers is one of the eight kinds, so the rule above covers it: each
# pay-per-use key (the GLM API's and the Qwen API's among them) is an API key's, each plan its
# own kind.
def test_every_offered_connection_is_one_of_the_eight_kinds():
    from harness import providers

    offered = [a.id for a in providers.registry().values() if providers.supported(a.id)]
    assert "glm" in offered and "qwen" in offered
    assert {support.connection_of(r) for r in offered} <= frozenset(EIGHT)
    assert support.connection_of("glm") == support.connection_of("qwen") == "api_key"


# The Catalog asks for every connection at once: each answer is refusal()'s own, on either compute, for an
# entry, a skill pack and one with a connection it does not take.
@pytest.mark.parametrize("compute", support.COMPUTE)
@pytest.mark.parametrize("entry_id", ["claude-code", "aider", "gstack", "artex"])
def test_every_connection_at_once_says_what_each_says(entry_id, compute):
    m = registry.load_one(entry_id).manifest
    made = [m]
    if m.models is not None:
        off = {**m.models.connections, "kimi_sub": "unsupported", "local": "native"}
        made.append(m.model_copy(update={"models": m.models.model_copy(update={"connections": off})}))
    for one in made:
        whys = support.refusals(one, compute)
        assert whys == {c: support.refusal(one, c, compute) for c in EIGHT}
        assert [getattr(w, "say", None) for w in whys.values()] == [
            getattr(support.refusal(one, c, compute), "say", None) for c in EIGHT]


# The rules read a manifest by its attributes, so a copy of it, one of a class made from it (a custom entry's) and a
# plain object that has the same ones are each told what the manifest itself is.
@pytest.mark.parametrize("entry_id", ["claude-code", "bernstein", "gstack", "artex", "duckdb"])
def test_what_stands_for_a_manifest_is_told_the_same(entry_id):
    from harness.custom_entries.manifest import CustomManifest

    m = registry.load_one(entry_id).manifest
    m = m.model_copy(update={"exceptions": (manifest.SupportException(
        connection="kimi_sub", compute=("machine",), reason="It does not run there on that plan."),)})
    names = ("id", "name", "kind", "models", "install", "agents", "sandbox", "compute", "controls", "pack", "exception")
    like = SimpleNamespace(**{n: getattr(m, n) for n in names})

    def told(one):
        return (support.adapter_matrix(one), support._needs_of(one), support._checks_at_exec(one),
                [(support._machine_gap(one, c), support.relayed_on_machine(one, c)) for c in EIGHT])

    assert "does not run there" in support.adapter_refusal(m, "kimi_sub", "machine")
    for one in (m.model_copy(), CustomManifest.model_validate(m), like):
        assert told(one) == told(m), type(one)
