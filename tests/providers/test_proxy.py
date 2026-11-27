# tests/providers/test_proxy.py
# Purpose: Checks the harness-owned egress proxy for model calls and the
#   post-run reconciliation of its log (check_proxy_calls).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Agents hold a minted grant, not a provider key, so a call made outside the
# orchestrator has nothing to authenticate with. Both directions are covered:
# permitted routes with a valid grant are forwarded, everything else is refused
# and logged. Scope is model calls; the terminals' network is covered in
# tests/security/test_terminal_egress.py and test_terminal_net.py.

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness.decide.postrun import check_proxy_calls
from harness.runtime.proxy import Proxy, classify_route


# Posts `body` to base + path with the token as x-api-key (when given) and
# returns the HTTP status.
def _post(base: str, path: str, token: str | None, body: bytes = b"{}") -> int:
    req = urllib.request.Request(base + path, data=body, method="POST")
    if token:
        req.add_header("x-api-key", token)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


# Provides a started Proxy holding a dummy Anthropic key; stops it afterwards.
# Function scope.
@pytest.fixture
def proxy():
    p = Proxy({"ANTHROPIC_API_KEY": "sk-real-key"}).start()
    yield p
    p.stop()


# The Anthropic Messages and OpenAI Chat Completions and Responses paths are
# classified to their providers (paths verified by pointing base_url at a
# listener and reading what arrived).
@pytest.mark.parametrize(("path", "provider"), [
    ("/v1/messages", "anthropic"),
    ("/chat/completions", "openai"),
    ("/responses", "openai"),
])
def test_the_known_routes_are_recognised(path, provider):
    assert classify_route(path) == provider


# Unknown paths, a traversal and a Gemini route are not classified to any
# provider.
@pytest.mark.parametrize("path", [
    "/v1/embeddings", "/admin", "/", "/models/x:streamGenerateContent",
    "/v1/messages/../admin",
    # A Gemini route is refused like any other unknown one.
    "/models/gemini-3.7-flash:generateContent",
])
def test_an_unknown_route_is_not_recognised(path):
    assert classify_route(path) is None


# Boundary: route allow-list. An unknown route is refused with 403 even with a
# valid grant, and the call is recorded as "route not permitted".
def test_an_unknown_route_is_refused_even_with_a_valid_grant(proxy):
    token = proxy.state.mint(role="planner")[0]
    assert _post(proxy.base_url, "/v1/fine_tuning/jobs", token) == 403
    assert any(c.status == 403 and "route not permitted" in c.reason
               for c in proxy.state.calls)
    # Embeddings are an entry's that makes them (network.embeddings), never a role's grant.
    assert _post(proxy.base_url, "/v1/embeddings", token) == 403
    assert any(c.status == 403 and "does not make embeddings" in c.reason
               for c in proxy.state.calls)


# Boundary: grants. A known route with no token, or a token that was never
# minted, is refused with 403.
def test_a_known_route_without_a_grant_is_refused(proxy):
    assert _post(proxy.base_url, "/v1/messages", None) == 403
    assert _post(proxy.base_url, "/v1/messages", "hx-not-a-real-token") == 403


# A minted grant ("hx-" token) carries no part of the provider key, which only
# the proxy's state holds.
def test_the_agent_never_receives_a_provider_key(proxy):
    token = proxy.state.mint(role="security_reviewer")[0]
    assert token.startswith("hx-")
    assert "sk-real-key" not in token
    assert proxy.state.upstream_key("anthropic") == "sk-real-key"


# Every call is logged with its role, route and status, and never with the
# token.
def test_every_call_is_logged_with_role_and_route(proxy, tmp_path):
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=log).start()
    try:
        token = p.state.mint(role="planner")[0]
        _post(p.base_url, "/v1/embeddings", token)
        entries = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    finally:
        p.stop()
    assert len(entries) == 1
    assert entries[0]["role"] == "planner"
    assert entries[0]["route"] == "/v1/embeddings"
    assert entries[0]["status"] == 403
    assert "token" not in entries[0]


# 34 proxy calls under one span's grant reconcile with no violation: a span
# wraps a whole run_role, so identity, not counts, reconciles.
def test_many_calls_under_one_grant_reconcile_cleanly():
    spans = [{"model": "m", "grant_id": "grant-aaaa"}]
    calls = [{"status": 200, "role": "builder", "route": "/responses",
              "grant_id": "grant-aaaa"} for _ in range(34)]
    assert check_proxy_calls(spans, calls) == []


# A call carrying a grant no span claimed is flagged as
# "proxy-call-without-span".
def test_a_call_carrying_an_unclaimed_grant_is_flagged():
    spans = [{"model": "m", "grant_id": "grant-aaaa"}]
    calls = [{"status": 200, "role": "builder", "route": "/responses",
              "grant_id": "grant-aaaa"},
             {"status": 200, "role": "?", "route": "/v1/messages",
              "grant_id": "grant-zzzz"}]
    got = [v.invariant for v in check_proxy_calls(spans, calls)]
    assert got == ["proxy-call-without-span"]


# A 403 is reported as "proxy-refused-a-call", separately from an unclaimed
# call.
def test_postrun_reports_a_refusal_separately_from_an_unclaimed_call():
    got = [v.invariant for v in check_proxy_calls(
        [{"model": "m", "grant_id": "grant-aaaa"}],
        [{"status": 403, "role": "builder", "route": "/admin",
          "reason": "route not permitted", "grant_id": "grant-aaaa"}],
    )]
    assert got == ["proxy-refused-a-call"]


# A span without a grant is reported ("span-without-grant"), and the call is
# still reconciled and flagged as unclaimed: an empty set of known grants must
# not skip the comparison.
def test_a_span_without_a_grant_is_reported_not_excused():
    got = [v.invariant for v in check_proxy_calls(
        [{"model": "m", "stage": "review"}],
        [{"status": 200, "role": "r", "route": "/responses",
          "grant_id": "grant-whatever"}])]
    assert "span-without-grant" in got, got
    # And the call itself is still reconciled: an empty set of known grants (the
    # case an ungranted span creates) must not skip the comparison, so asserting
    # the span violation alone would not prove it.
    assert "proxy-call-without-span" in got, (
        f"an unattributable call was excused because no span had a grant: {got}")


# The log carries the grant's public id (the id spans record), never the token
# or a fragment of it, and that id is not accepted as a grant.
def test_the_log_names_the_grant_and_never_carries_the_token(tmp_path):
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=log, run_id="run-x").start()
    try:
        token, grant_id = p.state.mint(role="planner")
        _post(p.base_url, "/v1/embeddings", token)
        line = log.read_text().splitlines()[0]
        entry = json.loads(line)

        assert entry["grant_id"] == grant_id
        assert token not in line, "the token was written to the log"
        assert token[3:15] not in line, "a fragment of the token was written"
        # And the id is not accepted as a grant.
        assert p.state.grant_for(grant_id) is None
    finally:
        p.stop()


# Every proxy log line carries exactly the shared envelope fields, with its
# time and run id.
def test_every_proxy_line_carries_the_shared_envelope(tmp_path):
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=log, run_id="run-x").start()
    try:
        token, _ = p.state.mint(role="planner")
        _post(p.base_url, "/v1/embeddings", token)
        entry = json.loads(log.read_text().splitlines()[0])
    finally:
        p.stop()
    assert entry["run_id"] == "run-x"
    assert entry["ts"]
    assert set(entry) == {"ts", "run_id", "grant_id", "role", "builder_id",
                          "provider", "route", "status", "tokens", "reason", "instructions",
                          "request_id", "call_id", "model", "usage", "calculated_usd",
                          "reserved_usd", "forwarded_output", "exceeded", "usage_unknown",
                          "truncated", "billing", "answered_model", "family",
                          "hosted_tools", "sampling", "searches", "failure", "refusal",
                          "sent_mono", "in_flight_when_turned_off", "in_flight_when_disconnected",
                          "steering", "elapsed_ms"}
    # A request no steering note went into carries none; its time is a whole count of ms.
    assert entry["steering"] == []
    assert isinstance(entry["elapsed_ms"], int) and entry["elapsed_ms"] >= 0


# When the proxy stops while a provider holds a request unanswered and its
# caller has gone, the request ends at once (within 5 s), its thread does not
# outlive the proxy, and it is recorded as 502 "the run ended before the
# provider answered".
def test_a_stopping_proxy_ends_a_request_the_provider_never_answers(tmp_path, monkeypatch):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from harness.runtime import proxy as proxy_mod

    arrived, release = threading.Event(), threading.Event()

    # Upstream stand-in that takes a POST and never answers until released.
    class Silent(BaseHTTPRequestHandler):
        # Signals arrival, then waits up to 60 s for release without answering.
        def do_POST(self):
            arrived.set()
            release.wait(60)

        # Turns off request logging.
        def log_message(self, *a):
            return

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Silent)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic",
                        f"http://127.0.0.1:{upstream.server_address[1]}")
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=log, run_id="run-x").start()
    try:
        token, _ = p.state.mint(role="builder")
        body = json.dumps({"model": "claude-sonnet-5", "max_tokens": 16,
                           "messages": [{"role": "user", "content": "hi"}]}).encode()
        client = threading.Thread(target=lambda: pytest.raises(
            OSError, _post, p.base_url, "/v1/messages", token, body), daemon=True)
        client.start()
        assert arrived.wait(10), "the request reached the provider"
        client.join(10)                          # the caller gave up (timeout 5 s)
        handling = [t for t in threading.enumerate()
                    if getattr(getattr(t, "_target", None), "__self__", None) is p._server]
        assert handling, "the proxy is still waiting on the provider"
        t0 = time.monotonic()
        p.stop()
        took = time.monotonic() - t0
        assert took < 5, took
        assert not [t for t in handling if t.is_alive()], "a request thread outlived the proxy"
        [row] = [json.loads(x) for x in log.read_text().splitlines()]
        assert row["status"] == 502 and row["reason"] == "the run ended before the provider answered"
    finally:
        release.set()
        upstream.shutdown()
        upstream.server_close()


# stop() waits for its request threads, not only for their records: with each
# request's close slowed to 0.5 s, no request thread outlives stop, which
# returns within STOP_SECONDS + 1 (the server's threads are daemons that
# server_close never joins).
def test_a_stopping_proxy_waits_for_its_request_threads_not_only_their_records(tmp_path, monkeypatch):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from harness.runtime import proxy as proxy_mod

    arrived, release = threading.Event(), threading.Event()

    # Upstream stand-in that takes a POST and never answers until released.
    class Silent(BaseHTTPRequestHandler):
        # Signals arrival, then waits up to 60 s for release without answering.
        def do_POST(self):
            arrived.set()
            release.wait(60)

        # Turns off request logging.
        def log_message(self, *a):
            return

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Silent)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic",
                        f"http://127.0.0.1:{upstream.server_address[1]}")
    slow_close = proxy_mod._Server.shutdown_request

    # Slow replacement for _Server.shutdown_request: sleeps 0.5 s, then closes.
    def shutdown_request(self, request):           # the load: a slow last step
        time.sleep(0.5)
        slow_close(self, request)

    monkeypatch.setattr(proxy_mod._Server, "shutdown_request", shutdown_request)
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=tmp_path / "proxy.jsonl", run_id="run-x").start()
    try:
        token, _ = p.state.mint(role="builder")
        body = json.dumps({"model": "claude-sonnet-5", "max_tokens": 16,
                           "messages": [{"role": "user", "content": "hi"}]}).encode()
        client = threading.Thread(target=lambda: pytest.raises(
            OSError, _post, p.base_url, "/v1/messages", token, body), daemon=True)
        client.start()
        assert arrived.wait(10)
        client.join(10)
        handling = [t for t in threading.enumerate()
                    if getattr(getattr(t, "_target", None), "__self__", None) is p._server]
        assert handling
        t0 = time.monotonic()
        p.stop()
        assert time.monotonic() - t0 < proxy_mod.STOP_SECONDS + 1
        assert not [t for t in handling if t.is_alive()], "a request thread outlived the proxy"
    finally:
        release.set()
        upstream.shutdown()


def test_a_bad_content_length_or_deep_json_in_a_request_body_is_not_a_crash():
    # A non-numeric or negative Content-Length reads as 0; JSON nested past the parser's
    # stack (RecursionError) is read as not JSON, as a malformed body is.
    from types import SimpleNamespace

    from harness.models import Role
    from harness.providers import wire
    from harness.runtime import proxy as px

    deep = b"[" * 100000 + b"]" * 100000
    assert px._content_length({"Content-Length": "abc"}) == 0
    assert px._content_length({"Content-Length": "-5"}) == 0
    assert px._content_length({"Content-Length": "12"}) == 12
    assert px.hosted_tools_in(wire.OPENAI_CHAT, deep) == []
    assert px._model_named(SimpleNamespace(serves=""), deep) == ""
    grant = SimpleNamespace(model_names={"a": "b"})
    assert px._named_model(grant, deep) == deep
    assert px._without_fields(b"[" * 100000 + b'"x"' + b"]" * 100000, ("x",)) \
        == b"[" * 100000 + b'"x"' + b"]" * 100000
    assert px._documented_tool_outputs(deep) == deep
    stream_body = b"[" * 100000 + b'"stream"' + b"]" * 100000
    assert px._stream_request(wire.OPENAI_CHAT, stream_body)[0] is False
    assert px.instructions_in(next(iter(Role)).value, deep) == ""
    # Nested past the walk's depth but not the parser's: still read (as no told text).
    shallow = b"[" * 3000 + b"]" * 3000
    assert px.instructions_in(next(iter(Role)).value, shallow) == "absent"
