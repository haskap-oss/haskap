# tests/providers/test_reported_limits.py
# Purpose: Checks that a model's limits come first from what the connection's own client or
#   provider reported for this account (harness.providers.client_models.reported), then from
#   models.yaml, then from the pinned models.dev snapshot (harness.catalog.capabilities.limits),
#   with the source said ("as Kimi reported", "Haskap's notes", "models.dev"), and that every
#   place a limit decides something reads them so: the window (context compaction), the output
#   limit a request is sized to, the picker's details and availability by context need. Stand-in
#   clients report the limits: the Kimi Code CLI's server, the GitHub Copilot CLI's models.list,
#   Codex's and Claude Code's session reports, Claude Code's initialize, OpenRouter's,
#   Anthropic's and OpenAI's model lists. Nothing reaches a provider; no model turn is made.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness import providers
from harness.catalog import capabilities
from harness.providers import accounts, availability, client_models, models_dev
from harness.runtime import provider_keys, proxy
from harness.subscription import kimi_server as ks
from harness.subscription import kimi_signin, token_enforcement

K31 = "kimi-code/k3.1-pro"
# The snapshot the tests read: one model only a client lists, and one models.yaml has (whose
# snapshot figures must never be used while models.yaml has its own).
SNAPSHOT = {"fetched": "2026-11-18", "providers": {
    "openrouter": {"models": {"vendor/newcomer-1": {
        "name": "Newcomer 1", "tool_call": True, "input": ["text"],
        "limit": {"context": 64000, "output": 8000}, "cost": {"input": 1, "output": 2}}}},
    "openai": {"models": {"gpt-5.6-terra": {
        "name": "GPT-5.6 Terra", "limit": {"context": 999999, "output": 99999}}}}}}


# A connected, ready route of adapter rid offering ``offered``.
def _route(rid, offered=None):
    return accounts.Route(providers.adapter(rid), True, True, "ready", "",
                          frozenset(offered) if offered is not None else None)


@pytest.fixture
def kimi(monkeypatch, tmp_path):
    """A Kimi sign-in on the Plus tier whose CLI server answers ``GET /api/v1/models``."""
    path = tmp_path / "kimi-code-account.json"
    monkeypatch.setattr(kimi_signin, "_account_path", lambda: path)
    kimi_signin._save_account({"state": "connected", "account": "h", "level": "Plus"})
    served = {"items": []}
    monkeypatch.setattr(ks, "request", lambda method, p, *a, **k: served if p == "/api/v1/models"
                        else pytest.fail(f"unexpected CLI server request {p}"))
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    return served


# The Kimi Code CLI's server item for a model, as the pinned 2.1.1 gives it (toProtocolModel):
# its window is Kimi's ``context_length`` for this account.
def _kimi_item(mid, size):
    return {"provider": "managed:kimi-code", "model": "kimi-code/" + mid, "display_name": mid,
            "max_context_size": size, "capabilities": ["thinking", "image_in"]}


# Kimi Plus and K3.1 Pro: until Kimi reports a window, Haskap's provisional 256K stands and the
# picker says "until Kimi reports it"; once the account's list reports one, it replaces the 256K
# everywhere: the window (compaction), a request's input bound, the picker, availability by
# context need. Kimi reports no output limit, so models.yaml's (none: unknown) stands.
def test_kimi_plus_k31_pro_takes_the_window_kimi_reports(kimi, monkeypatch):
    before = capabilities.limits("kimi-code", K31, "Plus")
    assert before["context"] == 262144 and before["context_source"] == capabilities.FROM_NOTES
    assert before["context_words"] == "Haskap's notes, until Kimi reports it"

    kimi["items"] = [_kimi_item("k3.1-pro", 524288), _kimi_item("k3", 262144)]
    assert kimi_signin.refresh_models() == ["k3", "k3.1-pro"]
    assert kimi_signin.windows() == {"k3.1-pro": 524288, "k3": 262144}
    rts = {"kimi-code": _route("kimi-code", ["k3", "k3.1-pro"])}
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: rts)
    got = client_models.listing("kimi-code", refresh=True, rts=rts)
    row = next(r for r in got["models"] if r["model"] == K31)
    assert row["context"] == 524288 and row["context_words"] == "as Kimi reported"
    assert "max_output" not in row

    after = capabilities.limits("kimi-code", K31, "Plus")
    assert after["context"] == 524288 and after["context_source"] == capabilities.FROM_CLIENT
    assert after["context_words"] == "as Kimi reported" and after["max_output"] is None
    # The report is the account's: no tier's table moves it.
    assert capabilities.window("kimi-code", K31, "Pro") == 524288
    assert capabilities.capability("kimi-code", K31).standing("context") == capabilities.REPORTED
    # A request's input is bounded by it (less the output it asks for).
    assert token_enforcement.context_limit("kimi-code", K31, 4096) == 524288 - 4096
    # And a choice that needs more than the account has is refused, naming who said so.
    monkeypatch.setattr(accounts, "plan_level", lambda *a, **k: "Plus")
    a = availability.of({"route": "kimi-code", "model": K31, "min_context": 600 * 1024},
                        (), rts=rts)
    assert a["kind"] == "context_limited" and a["context"] == 524288, a
    assert a["reason"].startswith("Kimi reports a 512K-token context"), a
    ok = availability.of({"route": "kimi-code", "model": K31, "min_context": 400 * 1024}, (),
                         rts=rts)
    assert ok["available"] and ok["context"] == 524288, ok


# A model Kimi's list does not report a window for (or a sign-in whose list was never read)
# keeps Haskap's notes: the missing report falls back, and nothing is invented.
def test_a_missing_report_falls_back_to_haskaps_notes(kimi):
    kimi["items"] = [{"provider": "managed:kimi-code", "model": "kimi-code/k3.1-pro"}]
    kimi_signin.refresh_models()
    rts = {"kimi-code": _route("kimi-code", ["k3.1-pro"])}
    client_models.listing("kimi-code", refresh=True, rts=rts)
    got = capabilities.limits("kimi-code", K31, "Plus")
    assert got["context"] == 262144 and got["context_source"] == capabilities.FROM_NOTES
    assert capabilities.window("kimi-code", K31, "Pro") == 1048576


# The GitHub Copilot CLI's models.list limits (capabilities.limits.max_context_window_tokens,
# max_output_tokens) are the model's on that connection, as GitHub Copilot reported them.
def test_copilots_reported_limits_are_the_models(monkeypatch):
    from harness.subscription import copilot_cli

    answer = {"models": [{"id": "claude-sonnet-5.5", "name": "Claude Sonnet 5.5", "vendor": "Anthropic",
                          "capabilities": {"supports": {"toolCalls": True, "vision": True},
                                           "limits": {"max_context_window_tokens": 200000,
                                                      "max_output_tokens": 32000,
                                                      "max_prompt_tokens": 168000}}}]}
    client_models.note("copilot", client_models.copilot_rows(copilot_cli.model_rows(answer)))
    got = capabilities.limits("copilot", "copilot/claude-sonnet-5.5")
    assert (got["context"], got["max_output"]) == (200000, 32000)
    assert got["context_words"] == got["output_words"] == "as GitHub Copilot reported"
    # A request named without an output limit is sized to the model's.
    assert proxy._model_output_limit("copilot", "copilot/claude-sonnet-5.5") == 32000


# The fields each provider's /models documents: OpenRouter's context_length and
# top_provider.max_completion_tokens, Anthropic's max_input_tokens and max_tokens, Moonshot's
# context_length; OpenAI's list carries none.
def test_each_providers_model_list_fields():
    openrouter = {"data": [{"id": "anthropic/claude-sonnet-5.5", "context_length": 1000000,
                            "top_provider": {"context_length": 1000000,
                                             "max_completion_tokens": 64000}},
                           {"id": "vendor/plain", "context_length": 32768,
                            "top_provider": {"max_completion_tokens": None}}]}
    assert provider_keys._model_limits(openrouter, {"anthropic/claude-sonnet-5.5", "vendor/plain"}) == {
        "anthropic/claude-sonnet-5.5": {"context": 1000000, "max_output": 64000},
        "vendor/plain": {"context": 32768}}
    anthropic = {"data": [{"id": "claude-opus-5-5", "type": "model", "max_input_tokens": 1000000,
                           "max_tokens": 128000}]}
    assert provider_keys._model_limits(anthropic, {"claude-opus-5-5"}) == {
        "claude-opus-5-5": {"context": 1000000, "max_output": 128000}}
    openai = {"data": [{"id": "gpt-6.1-sol", "object": "model", "owned_by": "openai"}]}
    assert provider_keys._model_limits(openai, {"gpt-6.1-sol"}) == {}
    assert provider_keys._model_limits({"data": [{"id": "x", "context_length": True}]}, {"x"}) == {}


# An OpenRouter key: the provider's list wins over models.yaml for a model Haskap has notes on;
# a model only the list names takes the list's figures, and models.dev's only where the list
# gave none (the order: reported, Haskap's notes, models.dev).
def test_openrouters_reported_limits_win_then_the_fallback_order(monkeypatch):
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    known = "openrouter/anthropic/claude-haiku-5.5"
    assert capabilities.limits("openrouter", known)["context"] == 1000000
    lim = {"anthropic/claude-haiku-5.5": {"context": 200000, "max_output": 64000},
           "vendor/newcomer-1": {"max_output": 4000}}
    monkeypatch.setattr(provider_keys, "offered_limits", lambda pid: lim if pid == "openrouter" else {})
    rts = {"openrouter": _route("openrouter", ["anthropic/claude-haiku-5.5", "vendor/newcomer-1"])}
    client_models.listing("openrouter", refresh=True, rts=rts)

    got = capabilities.limits("openrouter", known)
    assert (got["context"], got["max_output"]) == (200000, 64000)
    assert got["context_words"] == "as OpenRouter reported"
    assert proxy._model_output_limit("openrouter", known) == 64000

    new = capabilities.limits("openrouter", "openrouter/vendor/newcomer-1")
    assert new["max_output"] == 4000 and new["output_source"] == capabilities.FROM_CLIENT
    assert new["context"] == 64000 and new["context_source"] == capabilities.FROM_MODELS_DEV
    assert new["context_words"] == "models.dev"
    # A model nothing reported and models.yaml has: Haskap's notes, never the snapshot's.
    assert capabilities.limits("openrouter", "openrouter/openai/gpt-6.1-sol")["context_source"] \
        == capabilities.FROM_NOTES


# The words the picker shows for each source, and "until <who> reports it" only for a
# provisional figure the connection's client reports.
@pytest.mark.parametrize("route,figure,source,by,standing,words", [
    ("kimi-code", "context", "client", "Kimi", "", "as Kimi reported"),
    ("kimi-code", "context", "haskap", "", "provisional", "Haskap's notes, until Kimi reports it"),
    ("kimi-code", "max_output", "haskap", "", "provisional", "Haskap's notes"),
    ("glm-coding", "context", "haskap", "", "provisional", "Haskap's notes"),
    ("chatgpt", "context", "haskap", "", "verified", "Haskap's notes"),
    ("openrouter", "context", "models.dev", "", "", "models.dev"),
    ("openrouter", "context", "", "", "", ""),
])
def test_source_words(route, figure, source, by, standing, words):
    assert capabilities.source_words(route, figure, source, by, standing) == words
