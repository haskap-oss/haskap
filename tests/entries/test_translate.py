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
def test_translation_is_offered_on_openrouter_and_a_local_model(connection, ok, monkeypatch):
    from harness.entries import install, registry, support

    e = registry.entries().get("codex")
    if e is None:
        pytest.skip("Codex is not listed in this checkout")
    # (Codex's entry runs on Linux and macOS: on one of them, the connection is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert (support.refusal(e.manifest, connection) == "") is ok


GEMINI_DOC = {
    "systemInstruction": {"parts": [{"text": "You are Gemini CLI."}]},
    "contents": [
        {"role": "user", "parts": [{"text": "list the files"}]},
        {"role": "model", "parts": [{"text": "thinking...", "thought": True},
                                    {"functionCall": {"name": "run_shell_command",
                                                      "args": {"command": "ls"}}}]},
        {"role": "user", "parts": [{"functionResponse": {
            "name": "run_shell_command", "response": {"output": "a.txt"}}}]}],
    "tools": [{"functionDeclarations": [{
        "name": "run_shell_command", "description": "Runs a command",
        "parameters": {"type": "OBJECT", "properties": {"command": {"type": "STRING"}},
                       "required": ["command"]}}]}],
    "generationConfig": {"maxOutputTokens": 64}}
GEMINI_PATH = "/v1beta/models/{}:streamGenerateContent"


# Google's Gemini API (Gemini CLI's own client) read into the neutral form and back: its
# thoughts left out, a result with no id answering its call, its OpenAPI types lowered.
def test_a_gemini_request_becomes_chat_and_its_answer_gemini_again():
    req = rehost.parse(rehost.GEMINI, GEMINI_DOC, GEMINI_PATH.format("gemini-x") + "?alt=sse")
    assert (req.model, req.stream, req.system) == ("gemini-x", True, "You are Gemini CLI.")
    chat = rehost.to_chat(req, GEMINI_DOC)
    assert chat["max_tokens"] == 64
    assert [m["role"] for m in chat["messages"]] == ["system", "user", "assistant", "tool"]
    call = chat["messages"][2]["tool_calls"][0]
    assert chat["messages"][2]["content"] is None
    assert chat["messages"][3] == {"role": "tool", "tool_call_id": call["id"], "content": "a.txt"}
    params = chat["tools"][0]["function"]["parameters"]
    assert params["type"] == "object" and params["properties"]["command"]["type"] == "string"
    answer = {"choices": [{"message": {"content": "Done.", "tool_calls": [
        {"id": "c7", "type": "function",
         "function": {"name": "run_shell_command", "arguments": '{"command": "pwd"}'}}]}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4}}
    out, raw, kind = rehost.encode(req, rehost.from_chat(req, answer))
    assert kind == "text/event-stream" and raw.startswith(b"data: ")
    parts = out["candidates"][0]["content"]["parts"]
    assert parts == [{"text": "Done."}, {"functionCall": {
        "id": "c7", "name": "run_shell_command", "args": {"command": "pwd"}}}]
    assert out["usageMetadata"] == {"promptTokenCount": 9, "candidatesTokenCount": 4,
                                    "totalTokenCount": 13}
    # Gemini's own tools (its search grounding) are served by Gemini alone.
    with pytest.raises(rehost.RehostError, match="googleSearch"):
        rehost.parse(rehost.GEMINI, {**GEMINI_DOC, "tools": [{"googleSearch": {}}]},
                     GEMINI_PATH.format("gemini-x"))


def test_the_proxy_translates_gemini_clis_request_for_openrouter(service, monkeypatch,  # noqa: F811
                                                                 tmp_path):
    import os

    from harness.runtime import dispatch_gate, proxy
    from harness.runtime import provider_keys as pk

    base = json.loads(os.environ[pk.ENDPOINTS_ENV])["openrouter"]
    monkeypatch.setitem(proxy.UPSTREAM, "openrouter", base + "/api/v1")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    p = proxy.Proxy({"OPENROUTER_API_KEY": GOOD}, log_path=tmp_path / "proxy.jsonl").start()
    model = REF.removeprefix("openrouter/").replace("/", "-")
    try:
        token, _ = p.state.mint(role="entry:gemini-cli", entry_id="gemini-cli", ttl=60,
                                adapter="openrouter", rehost="openrouter", client="gemini")
        # Its model, named in its path, which takes no "/": the name it was given for it.
        bare = REF.removeprefix("openrouter/")
        assert p.state.name_models(_grant_id(p, token), {model: bare}, bare)
        req = Request(p.base_url + GEMINI_PATH.format(model) + "?alt=sse", method="POST",
                      data=json.dumps(GEMINI_DOC).encode(),
                      headers={"x-goog-api-key": token, "Content-Type": "application/json"})
        with urlopen(req, timeout=10) as r:
            kind, body = r.headers.get("Content-Type"), r.read().decode()
    finally:
        p.stop()
    assert kind == "text/event-stream" and body.startswith("data: ")
    doc = json.loads(body.split("data: ", 1)[1].split("\n\n", 1)[0])
    assert doc["candidates"][0]["content"]["role"] == "model"
    path, headers, sent = service[0]
    assert path == "/api/v1/chat/completions"
    assert headers["Authorization"] == "Bearer " + GOOD and token not in json.dumps(sent)
    assert sent["messages"][0]["content"] == "You are Gemini CLI."
    assert p.state.calls[-1].provider == "openrouter" and p.state.calls[-1].status == 200


def _grant_id(p, token: str) -> str:
    return p.state.grant_for(token).grant_id
