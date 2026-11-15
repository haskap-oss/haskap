# tests/entries/test_translate.py
# Purpose: Checks translation for an entry whose client speaks another protocol than its
#   connection (Codex's Responses API and Claude Code's Messages on OpenRouter, and on a local
#   model's server, which speaks Chat Completions too): through a
#   real Proxy against the OpenRouter stand-in, the request goes out as Chat Completions on
#   the proxy's ordinary priced path with OpenRouter's key (the grant token never), and the
#   answer comes back in the entry's protocol, streamed when it asked. Also the converters
#   both ways, a freeform tool kept freeform.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest

from harness.entries import rehost
from tests.providers.test_openrouter import GOOD, REF, service  # noqa: F401 - fixture

RESPONSES_DOC = {
    "model": REF.removeprefix("openrouter/"), "instructions": "You are Codex.", "stream": True,
    "max_output_tokens": 64,
    "input": [{"type": "message", "role": "user",
               "content": [{"type": "input_text", "text": "hi"}]}],
    "tools": [{"type": "function", "name": "exec_command", "parameters": {"type": "object"}},
              {"type": "custom", "name": "apply_patch", "description": "Patch",
               "format": {"type": "grammar", "definition": "start: ..."}}]}


def test_a_responses_request_becomes_chat_and_a_freeform_tool_a_function():
    req = rehost.parse(rehost.RESPONSES, RESPONSES_DOC)
    chat = rehost.to_chat(req, RESPONSES_DOC)
    assert chat["messages"][0] == {"role": "system", "content": "You are Codex."}
    assert chat["max_tokens"] == 64 and "stream" not in chat
    patch = next(t for t in chat["tools"] if t["function"]["name"] == "apply_patch")
    assert patch["function"]["parameters"]["required"] == ["input"]
    answer = {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {
            "name": "apply_patch", "arguments": json.dumps({"input": "*** Begin"})}}]}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
    turn = rehost.from_chat(req, answer)
    assert turn.calls == [("c1", "apply_patch", "*** Begin")] and turn.prompt == 5
    out, _bytes, _kind = rehost.encode(req, turn)
    assert out["output"][0]["type"] == "custom_tool_call"


def test_the_proxy_translates_an_entrys_responses_request_for_openrouter(service, monkeypatch,  # noqa: F811
                                                                         tmp_path):
    import os

    from harness.runtime import dispatch_gate, proxy
    from harness.runtime import provider_keys as pk

    base = json.loads(os.environ[pk.ENDPOINTS_ENV])["openrouter"]
    monkeypatch.setitem(proxy.UPSTREAM, "openrouter", base + "/api/v1")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    p = proxy.Proxy({"OPENROUTER_API_KEY": GOOD}, log_path=tmp_path / "proxy.jsonl").start()
    try:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", ttl=60,
                                adapter="openrouter", rehost="openrouter")
        req = Request(p.base_url + "/responses", method="POST",
                      data=json.dumps(RESPONSES_DOC).encode(),
                      headers={"Authorization": "Bearer " + token,
                               "Content-Type": "application/json"})
        with urlopen(req, timeout=10) as r:
            kind, body = r.headers.get("Content-Type"), r.read().decode()
    finally:
        p.stop()
    assert kind == "text/event-stream"
    assert "response.completed" in body and "fixture-ok" in body
    path, headers, doc = service[0]
    assert path == "/api/v1/chat/completions"
    assert headers["Authorization"] == "Bearer " + GOOD
    assert doc["messages"][0]["content"] == "You are Codex."
    assert token not in json.dumps(doc)
    call = p.state.calls[-1]
    assert call.provider == "openrouter" and call.billing == "api" and call.status == 200


# A local model's server speaks Chat Completions too, so Codex is translated there as well.
@pytest.mark.parametrize("connection,ok", [("openrouter", True), ("local", True)])
def test_translation_is_offered_on_openrouter_and_a_local_model(connection, ok):
    from harness.entries import registry, support

    e = registry.entries().get("codex")
    if e is None:
        pytest.skip("Codex is not listed in this checkout")
    assert (support.refusal(e.manifest, connection) == "") is ok
