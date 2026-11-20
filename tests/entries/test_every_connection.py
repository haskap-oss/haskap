# tests/entries/test_every_connection.py
# Purpose: The catalog's rule: every listed entry works on every kind of connection (an API
#   key, OpenRouter, a local model, a Claude plan, a ChatGPT plan, Kimi Code, the GLM Coding
#   Plan and GitHub Copilot). Read from each manifest by the support rules themselves
#   (harness.entries.support.adapter_refusal: its routes, its exceptions, the gaps Haskap has),
#   never from what this computer has now. An entry that cannot meet it is taken out of
#   adapters/index.yaml, not excepted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import manifest, registry, support

LISTED = registry.listed()
EIGHT = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub",
         "copilot_sub")


def test_haskap_has_the_eight_kinds_of_connection():
    assert tuple(manifest.CONNECTIONS) == EIGHT
    assert support.AVAILABLE_CONNECTIONS == frozenset(EIGHT)


@pytest.mark.parametrize("entry_id", LISTED)
def test_a_listed_entry_works_on_every_connection(entry_id):
    m = registry.load_one(entry_id).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in EIGHT}
    assert {c: why for c, why in refused.items() if why} == {}, entry_id
    # Nothing in its manifest says otherwise: no connection marked unsupported (an entry that
    # calls no model, protocol "none", uses none and works on every one), and no exception on
    # this computer (an exception on a machine is about the machine, not the connection:
    # tests/entries/test_contract.py holds those to the deliberate ones).
    if m.models is not None and m.kind != "skill-pack" and m.models.protocol != "none":
        assert "unsupported" not in m.models.connections.values(), entry_id
    assert not [x for x in m.exceptions if "local" in x.compute], entry_id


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
