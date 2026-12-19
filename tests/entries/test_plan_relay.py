# tests/entries/test_plan_relay.py
# Purpose: Checks how a catalog entry that is a plan's own official client uses the plan:
#   Haskap's proxy relays its grant's requests to the plan's API with the plan's current
#   token, read by the supervisor at each request (the entry never holds it), counted as
#   plan usage; only an entry's grant is relayed, only on the paths the plan speaks, and
#   only for the plan's own client (the support matrix refuses any other entry).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import manifest as entry_manifest
from harness.entries import support
from harness.runtime import proxy


class _Plan(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        _Plan.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                           "agent": self.headers.get("User-Agent"), "body": body})
        if body.get("stream"):
            done = {"type": "response.completed", "response": {
                "id": "resp_1", "object": "response", "status": "completed", "model": "gpt-5.5",
                "output": [], "usage": {"input_tokens": 7, "output_tokens": 2,
                                        "total_tokens": 9}}}
            self.send_response(200)
            # As OpenAI answers a plan's streamed request: no Content-Type at all.
            self.end_headers()
            for ev in ({"type": "response.created", "response": {"id": "resp_1"}}, done):
                self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
            self.wfile.flush()
            return
        out = json.dumps({"id": "resp_1", "object": "response", "status": "completed",
                          "output": [{"type": "message", "role": "assistant",
                                      "content": [{"type": "output_text", "text": "ok"}]}],
                          "usage": {"input_tokens": 7, "output_tokens": 2,
                                    "total_tokens": 9}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def plan(monkeypatch):
    from harness.providers import accounts
    from harness.runtime import dispatch_gate
    from harness.subscription import openai_signin

    _Plan.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Plan)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", f"http://127.0.0.1:{srv.server_address[1]}/v1")
    monkeypatch.setattr(openai_signin, "access_token", lambda **k: "plan-access-token")
    monkeypatch.setattr(accounts, "credential_stale", lambda *a, **k: False)
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    try:
        yield srv
    finally:
        srv.shutdown()


def _post(p, token: str, path: str = "/responses", body: dict | None = None):
    data = json.dumps(body or {"model": "gpt-5.5", "input": "hi", "max_output_tokens": 20})
    req = urllib.request.Request(p.base_url + path, data=data.encode(),
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_an_entry_grant_on_the_plan_is_relayed_with_the_plans_token(plan):
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", ttl=60, adapter="chatgpt")
        status, text = _post(p, token)
    assert status == 200, text
    [sent] = _Plan.seen
    assert sent["path"] == "/v1/responses"
    # The plan's token went upstream; the entry's grant token did not.
    assert sent["auth"] == "Bearer plan-access-token"
    assert "hx-" not in json.dumps(sent)
    call = p.state.calls[-1]
    assert call.provider == "chatgpt" and call.billing == "subscription"
    assert call.family == "openai"


def test_a_grant_outside_an_entry_is_not_relayed_on_the_plan(plan):
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="builder", adapter="chatgpt")
        status, text = _post(p, token)
    assert status == 403 and "route not permitted" in text
    assert _Plan.seen == []


def test_only_the_plans_own_paths_are_relayed(plan):
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", ttl=60, adapter="chatgpt")
        status, _text = _post(p, token, path="/chat/completions",
                              body={"model": "gpt-5.5", "messages": []})
    assert status == 403
    assert _Plan.seen == []


def test_no_plan_sign_in_sends_nothing(plan, monkeypatch):
    from harness.subscription import openai_signin

    def expired(**k):
        raise openai_signin.AuthExpired("no ChatGPT account is connected")

    monkeypatch.setattr(openai_signin, "access_token", expired)
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", ttl=60, adapter="chatgpt")
        status, text = _post(p, token)
    assert status == 502 and "no upstream key" in text
    assert _Plan.seen == []


def _manifest(toolchain: str, chatgpt: str = "native") -> entry_manifest.EntryManifest:
    from harness.entries import registry

    e = registry.entries().get("mini-swe-agent")
    doc = e.manifest.model_dump(by_alias=True)
    doc["install"] = {"method": "binary", "toolchain": toolchain}
    doc["models"]["connections"]["chatgpt_sub"] = chatgpt
    return entry_manifest.EntryManifest.model_validate(doc)


def test_the_native_route_is_only_for_the_plans_own_client(monkeypatch):
    from harness.entries import install

    # (mini-swe-agent runs on Linux: on it, the plan's client is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert support.refusal(_manifest("codex"), "chatgpt_sub") == ""
    why = support.refusal(_manifest("kimi_code"), "chatgpt_sub")
    assert "not a ChatGPT plan's own client" in why


def test_a_streamed_plan_answer_is_counted(plan):
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", ttl=60, adapter="chatgpt")
        status, text = _post(p, token, body={"model": "gpt-5.5", "input": "hi", "stream": True})
    assert status == 200 and "response.completed" in text
    call = p.state.calls[-1]
    assert call.usage.get("prompt") == 7 and call.usage.get("output") == 2, call
    assert not call.usage_unknown
