# tests/providers/test_translation.py
# Purpose: harness.providers.translation, the one rule for which entry client reaches which
#   provider through Haskap's proxy: every client protocol an entry speaks reaches every
#   provider an API key, OpenRouter or a local model connects, as it is or translated; and the
#   support matrix refuses a connection with a provider its client cannot reach, so such a gap
#   is a contract failure (tests/entries/test_contract.py), not a run that fails.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness import providers
from harness.entries import registry, support
from harness.providers import translation as t

PROXIED = ("api_key", "openrouter", "local")


def _proxied_providers():
    return [a for a in providers.registry().values()
            if providers.supported(a.id) and support.connection_of(a.id) in PROXIED]


@pytest.mark.parametrize("path,provider,want", [
    (t.MESSAGES_PATH, "anthropic", t.DIRECT),
    (t.RESPONSES_PATH, "anthropic", t.VIA_MESSAGES),     # Codex on an Anthropic key
    (t.CHAT_PATH, "anthropic", t.VIA_MESSAGES),
    (t.RESPONSES_PATH, "openai", t.DIRECT),
    (t.MESSAGES_PATH, "openai", t.VIA_CHAT),             # Claude Code on an OpenAI key
    (t.CHAT_PATH, "openai", t.DIRECT),
    (t.MESSAGES_PATH, "glm", t.VIA_CHAT),
    (t.RESPONSES_PATH, "kimi", t.VIA_CHAT),
    (t.RESPONSES_PATH, "openrouter", t.VIA_CHAT),
    (t.MESSAGES_PATH, "local", t.VIA_CHAT),
])
def test_each_client_reaches_each_provider_as_it_is_or_translated(path, provider, want):
    assert t.way(providers.adapter(provider), path) == want


@pytest.mark.parametrize("protocol", sorted(t.CLIENT_PATHS) + ["litellm"])
def test_every_client_protocol_reaches_every_proxied_provider(protocol):
    unreached = [a.id for a in _proxied_providers() if not t.way_for(a, protocol)]
    assert not unreached, (protocol, unreached)


# The matrix's rule: a connection is supported only when the entry's client reaches every
# provider of it. With the Responses API carried to no provider that does not speak it, Codex
# is refused on an API key, naming Anthropic: the gap the contract test would fail on.
def test_a_client_the_proxy_cannot_carry_is_a_gap_of_the_matrix(monkeypatch):
    codex = registry.load_one("codex").manifest
    assert not support.adapter_refusal(codex, "api_key", "local")
    real = t.way
    monkeypatch.setattr(t, "way", lambda a, path: "" if path == t.RESPONSES_PATH
                        and real(a, path) != t.DIRECT else real(a, path))
    why = support.adapter_refusal(codex, "api_key", "local")
    assert "anthropic" in why and "openai-responses" in why, why
