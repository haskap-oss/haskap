# tests/entries/test_every_declared_connection.py
# Purpose: Checks that every connection a host agent's manifest declares (native, proxy or
#   rehost) passes that agent's own preflight for every provider of that connection, so a
#   person with only one connection can run every entry that supports it: Codex on an
#   Anthropic key (its Responses requests translated to Messages by Haskap's proxy), on the
#   Claude plan (re-hosted), on any other key; and the host chosen for an orchestrator is one
#   that can serve the key (adapters/_shared/host_agents.choose).
# Used by: pytest. Offline: the pinned binaries are not needed (the preflight stops at the
#   missing task, after its connection checks).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness import providers
from harness.entries import registry, support


def _cells(entry_id: str):
    e = registry.get(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed here")
    conns = e.manifest.models.connections
    for route in providers.registry():
        kind = support.connection_of(route)
        if conns.get(kind) in ("native", "proxy", "rehost"):
            yield e, kind, f"{route}/some-model"


def test_codex_passes_its_preflight_on_every_connection_it_declares(monkeypatch):
    from adapters.codex_adapter import runner

    monkeypatch.setattr(runner, "pinned_codex", lambda: {"binary": "/x/codex"})
    seen = []
    for e, kind, model in _cells("codex"):
        ctx = SimpleNamespace(entry=e, connection=kind, model=model, inputs={},
                              entry_point=e.manifest.entry_points[0])
        with pytest.raises(ValueError) as got:
            runner.RUNNER.prepare(ctx)
        assert "needs a task" in str(got.value), (kind, model, str(got.value))
        seen.append(model.split("/", 1)[0])
    assert {"anthropic", "openai", "claude-code", "openrouter", "local"} <= set(seen), seen


def test_an_orchestrator_with_one_host_takes_it_on_any_key():
    from adapters._shared import host_agents

    e = registry.get("bernstein") or registry.get("codex")
    for model in ("anthropic/claude-x", "openai/gpt-x", "glm/glm-x", "gemini/g-x"):
        ctx = SimpleNamespace(connection="api_key", model=model, entry=SimpleNamespace(
            manifest=SimpleNamespace(models=SimpleNamespace(connections={"api_key": "proxy"}))))
        assert host_agents.choose(ctx, ("codex",)) == "codex", model
        assert host_agents.choose(ctx, ("claude-code",)) == "claude-code", model
    assert e is not None
