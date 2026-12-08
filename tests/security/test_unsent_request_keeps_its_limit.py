# tests/security/test_unsent_request_keeps_its_limit.py
# Purpose: Checks that a model request the egress proxy refuses as its bytes would go
#   (the connection turned off after the dispatch decision) is not sent and gives its
#   counted request back (harness.runtime.proxy, harness.subscription.request_limit).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.providers import accounts
from harness.runtime import proxy as proxy_mod
from harness.runtime import switchgate
from harness.subscription import request_limit


# Stand-in Anthropic upstream on loopback: counts each POST in `seen` and answers with a
# minimal message.
class _Upstream(ThreadingHTTPServer):

    # Builds the handler, binds a loopback port and serves in a daemon thread.
    def __init__(self):
        self.seen = 0
        outer = self

        # Request handler that counts and answers POSTs.
        class H(BaseHTTPRequestHandler):
            # Silences the request log.
            def log_message(self, *a):
                pass

            # Reads the body, counts it and answers 200 with a message body.
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen += 1
                body = json.dumps({
                    "id": "x", "type": "message", "role": "assistant", "model": "m",
                    "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()


# Provides, per test, the upstream with the proxy's anthropic route pointed at it and a
# test key held, and a fresh request ledger; shut down afterwards.
@pytest.fixture
def upstream(monkeypatch):
    from harness.runtime import credentials

    up = _Upstream()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", f"http://127.0.0.1:{up.server_address[1]}")
    monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-test-anthropic-0123456789")
    accounts.set_permitted("anthropic", True)
    monkeypatch.setattr(request_limit, "STATE", request_limit._State())
    yield up
    up.shutdown()
    up.server_close()


# Sends one minimal Messages request through the proxy with token; returns the status.
def _post(proxy, token: str) -> int:
    body = json.dumps({"model": "claude-sonnet-5", "max_tokens": 16,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
    req = urllib.request.Request(proxy.base_url + "/v1/messages", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "x-api-key": token})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# A request refused at its lease is not sent and is not counted; the next request is sent and
# counted once.
def test_a_request_refused_at_its_lease_gives_its_slot_back(tmp_path, upstream, monkeypatch):

    # Stands in for the switch turned off between the decision and the write.
    @contextlib.contextmanager
    def turned_off(route, **kw):
        raise switchgate.TurnedOff(route)
        yield

    with proxy_mod.egress(runs_root=tmp_path, run_id="run-limit") as proxy:
        token, _ = proxy.state.mint(role="builder", adapter="anthropic")
        lease = proxy_mod._dispatch_lease
        monkeypatch.setattr(proxy_mod, "_dispatch_lease", turned_off)
        assert _post(proxy, token) == 403
        assert upstream.seen == 0
        assert request_limit.STATE.book.spent == 0, "an unsent request was counted"
        monkeypatch.setattr(proxy_mod, "_dispatch_lease", lease)
        assert _post(proxy, token) == 200
    assert upstream.seen == 1
    assert request_limit.STATE.book.spent == 1
