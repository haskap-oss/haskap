# tests/entries/test_every_provider_carried.py
# Purpose: The owner's rule, held offline for every listed entry with a model client, on every
#   provider of every connection Haskap offers, with nothing installed: a request in the
#   protocol the entry's client really speaks there (an orchestrator's chosen agent's, a skill
#   pack's host's, LiteLLM's own per provider), on a grant minted as a run mints it
#   (harness.entries.run._model_grant), goes through the real proxy to that provider's stand-in
#   (or a plan's runtime, faked, for a re-hosted plan) and comes back in the client's protocol.
#   tests/entries/test_routes_by_kind.py runs each adapter too, but only where its entry is
#   installed; this one holds the proxy's side for every cell everywhere, so a client the proxy
#   cannot carry to a provider (Codex on an Anthropic key, once) fails here, not in a run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import pytest
import yaml

from harness import providers
from harness.entries import packs, registry, support
from harness.entries import run as entry_run
from harness.paths import harness_root
from harness.runtime import proxy
from tests.entries import test_routes_by_kind as _routes
from tests.entries.test_routes_by_kind import (
    KEYS,
    OPENROUTER_MODEL,
    PLAN_TOKEN,
    Provider,
    _plans_signed_in,
    _protocol,
    _request,
)

# The stand-in providers (each provider's own shape, every request kept), as there.
stand_in = _routes.stand_in

LISTED = (yaml.safe_load((harness_root() / "adapters" / "index.yaml").read_text(encoding="utf-8"))
          or {}).get("entries") or []
# Every provider an entry can be given, with a model on it: each API key's, OpenRouter's, a
# local model's, and each plan's.
MODELS = {"anthropic": "anthropic/claude-haiku-4-5", "openai": "openai/gpt-5.5",
          "kimi": "kimi/kimi-k3", "glm": "glm/glm-5.3", "gemini": "gemini/gemini-3-flash",
          "qwen": "qwen/qwen3-coder-plus", "openrouter": OPENROUTER_MODEL,
          "local": "local/qwen3-coder:30b", "claude-code": "claude-code/claude-haiku-5-5",
          "chatgpt": "chatgpt/gpt-6-luna", "kimi-code": "kimi-code/kimi-for-coding",
          "glm-coding": "glm-coding/glm-5.3", "copilot": "copilot/gpt-5.5"}
EXTRA_KEYS = {"GEMINI_API_KEY": "gemini-fixture-never-real-0123456789",
              "DASHSCOPE_API_KEY": "sk-dashscope-fixture-never-real-0123456789"}


def _model_entries() -> list[str]:
    out = []
    for entry_id in LISTED:
        m = registry.load_one(entry_id).manifest
        if m.kind == "skill-pack" or getattr(m.models, "protocol", "none") != "none":
            out.append(entry_id)
    return out


def test_every_provider_has_a_model_here():
    assert {a.id for a in providers.registry().values() if providers.supported(a.id)} \
        == set(MODELS)


@pytest.mark.parametrize("provider", sorted(MODELS))
@pytest.mark.parametrize("entry_id", _model_entries())
def test_every_entry_is_carried_to_every_provider(stand_in, monkeypatch, entry_id,
                                                  provider):
    model, connection = MODELS[provider], support.connection_of(provider)
    listed = registry.entries()[entry_id]
    if listed.manifest.exception(connection, "local") is not None:
        pytest.skip(f"{entry_id} lists {connection} as an exception")
    assert not support.adapter_refusal(listed.manifest, connection, "local"), entry_id
    host = (packs.choose_host(listed, connection, model)
            if listed.manifest.kind == "skill-pack" else listed)
    way = host.manifest.models.connections.get(connection)
    if way == "native" and connection == "claude_sub":
        # Claude Code's own sign-in, in its own sandbox: no request of it passes the proxy.
        return
    protocol = _protocol(host, SimpleNamespace(entry=host, connection=connection, model=model))
    _plans_signed_in(monkeypatch)
    for route, path in (("gemini", "/v1beta/openai"), ("qwen", "/compatible-mode/v1")):
        monkeypatch.setitem(proxy.UPSTREAM, route, Provider.base + path)
    Provider.seen = []
    with proxy.Proxy({**KEYS, **EXTRA_KEYS}, generations={}) as p:
        token, _ = entry_run._model_grant(host.manifest, p.state, host.id, provider,
                                          connection, "call-1")
        path, body = _request(protocol, model)
        req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "x-api-key": token,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                answer = r.read().decode()
        except urllib.error.HTTPError as exc:
            pytest.fail(f"{entry_id} ({host.id}, {protocol}) on {provider}: HTTP {exc.code} "
                        f"{exc.read().decode(errors='replace')[:300]}")
        call = p.state.calls[-1]
    assert "stand-in ok" in answer, (entry_id, provider, answer,
                                     [(s["path"], s["body"]) for s in Provider.seen])
    assert call.provider == provider and call.status == 200, call
    for sent in Provider.seen:
        assert token not in json.dumps(sent)
        assert PLAN_TOKEN not in json.dumps(sent) or provider == "chatgpt"
