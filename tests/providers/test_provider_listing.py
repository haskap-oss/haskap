# tests/providers/test_provider_listing.py
# Purpose: Checks two runtime facts the free model lists (availability and
#   Refresh models) rely on.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The pinned Codex runtime's own model list is its bundled catalogue, so the
# ChatGPT plan's list is read from OpenAI directly; and the loopback-only
# endpoint override names a stand-in for a local-only process and nothing else.

from __future__ import annotations

import json

import pytest

from harness.runtime import provider_keys
from tests.support import provider_standin
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import Responses


# Started as Haskap starts it, the pinned Codex runtime answers `model/list`
# from its bundled catalogue: it lists none of the account's own models and
# sends nothing to the provider. This is why the ChatGPT plan's model list is
# read from OpenAI itself (OpenAI documents that this provider configuration
# "can return a bundled client catalog").
@pytest.mark.toolchain
@needs_codex()
def test_the_pinned_runtimes_model_list_is_its_bundled_catalogue(tmp_path, monkeypatch):
    from harness.subscription import codex_runtime

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    api = Responses(models=("only-this-account-has-it",))
    home = tmp_path / "home"
    srv = codex_runtime.AppServer(token="standin-token", base_url=api.base_url, home=home,
                                  workdir=codex_runtime.fresh_workdir(home), tools_socket=None)
    try:
        srv.start()
        listed = [m.get("id") or m.get("model") for m in srv.request("model/list", {})["data"]]
    finally:
        srv.close()
        api.close()
    bundled = set(codex_runtime.known_models(home))
    assert listed and set(listed) <= bundled
    assert "only-this-account-has-it" not in listed
    assert api.requests == [], "model/list asked the provider nothing"


# A process of its own cannot be handed the proxy's UPSTREAM in memory: in a
# local-only process the loopback-only endpoint override sends the request to
# the stand-in on the adapter's own path, and a non-loopback override is refused
# with 403.
def test_a_local_only_process_reaches_the_stand_in_named_by_the_endpoint_override(monkeypatch):
    from harness.runtime import proxy as proxy_mod

    srv = provider_standin.start()
    try:
        monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", "https://api.anthropic.com")
        monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", "https://api.openai.com/v1")
        monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, provider_standin.endpoints(srv))

        # Stands in for the proxy handler: only the request path and the ProxyState the
        # handler records connections in.
        class Fake:
            path = "/v1/messages"
            # Where the handler notes the connection each request goes out on.
            state = proxy_mod.ProxyState({})

        status, _, _ = proxy_mod._Handler._forward(
            Fake(), "anthropic", provider_standin.GOOD["anthropic"],
            json.dumps({"model": "claude-sonnet-5", "messages": []}).encode())
        assert status == 200 and [x["path"] for x in srv.posts] == ["/v1/messages"], srv.posts
        monkeypatch.setenv(provider_keys.ENDPOINTS_ENV,
                           json.dumps({"anthropic": "http://10.0.0.1:9"}))
        status, body, _ = proxy_mod._Handler._forward(Fake(), "anthropic", "k", b"{}")
        assert status == 403 and b"only reaches local stand-ins" in body
    finally:
        srv.shutdown()
