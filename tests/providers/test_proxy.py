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
        entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    finally:
        p.stop()
    assert len(entries) == 1
    assert entries[0]["role"] == "planner"
    assert entries[0]["route"] == "/v1/embeddings"
    assert entries[0]["status"] == 403
    assert "token" not in entries[0]


# The log carries the grant's public id (the id spans record), never the token
# or a fragment of it, and that id is not accepted as a grant.
def test_the_log_names_the_grant_and_never_carries_the_token(tmp_path):
    log = tmp_path / "proxy.jsonl"
    p = Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=log, run_id="run-x").start()
    try:
        token, grant_id = p.state.mint(role="planner")
        _post(p.base_url, "/v1/embeddings", token)
        line = log.read_text(encoding="utf-8").splitlines()[0]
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
        entry = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    finally:
        p.stop()
    assert entry["run_id"] == "run-x"
    assert entry["ts"]
    assert set(entry) == {"ts", "run_id", "grant_id", "role", "builder_id",
                          "provider", "route", "status", "tokens", "reason",
                          "request_id", "call_id", "model", "usage", "calculated_usd",
                          "reserved_usd", "forwarded_output", "exceeded", "usage_unknown",
                          "truncated", "billing", "answered_model", "family",
                          "hosted_tools", "sampling", "searches", "failure", "refusal",
                          "sent_mono", "in_flight_when_turned_off", "in_flight_when_disconnected",
                          "steering", "elapsed_ms",
                          "own_steps"}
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
        [row] = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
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

    from harness.providers import wire
    from harness.runtime import proxy as px

    deep = b"[" * 100000 + b"]" * 100000
    assert px._content_length({"Content-Length": "abc"}) == 0
    assert px._content_length({"Content-Length": "-5"}) == 0
    assert px._content_length({"Content-Length": "12"}) == 12
    assert px.hosted_tools_in(wire.OPENAI_CHAT, deep) is None
    assert px._model_named(SimpleNamespace(serves=""), deep) == ""
    grant = SimpleNamespace(model_names={"a": "b"})
    assert px._named_model(grant, deep) == deep
    assert px._without_fields(b"[" * 100000 + b'"x"' + b"]" * 100000, ("x",)) \
        == b"[" * 100000 + b'"x"' + b"]" * 100000
    assert px._documented_tool_outputs(deep) == deep
    stream_body = b"[" * 100000 + b'"stream"' + b"]" * 100000
    assert px._stream_request(wire.OPENAI_CHAT, stream_body)[0] is False


# An entry with several model roles: a request naming a role model is forwarded to that model on
# the run's connection (not rewritten to the run's one model), while an alias still maps to the
# run's model; a role model the connection does not serve is refused when the grant is given them.
def test_role_models_forward_distinct_models_on_the_same_connection(monkeypatch):
    import json as _json
    from types import SimpleNamespace

    from harness.runtime import proxy as px

    grant = SimpleNamespace(model_names={"run": "gpt-5"}, role_models={"fast": "gpt-5-mini"},
                            client="openai")
    assert px._client_model(grant, "run") == "gpt-5"
    assert px._client_model(grant, "fast") == "gpt-5-mini"
    assert px._client_model(grant, "other") == "other"
    body = px._named_model(grant, _json.dumps({"model": "fast", "x": 1}).encode())
    assert _json.loads(body)["model"] == "gpt-5-mini"
    # A grant with no role models is unchanged (back-compat with a minimal namespace).
    assert px._client_model(SimpleNamespace(model_names={}, client="openai"), "m") == "m"


def test_name_role_models_refuses_a_model_the_connection_does_not_serve(monkeypatch):
    from harness.catalog import capabilities
    from harness.runtime import proxy as px

    st = px.ProxyState({}, generations={})
    g = px.Grant(grant_id="g1", role="entry:x", adapter="openai", model="openai/gpt-5")
    with st._lock:
        st._grants["tok"] = g
    monkeypatch.setattr(capabilities, "models_on", lambda route: ["openai/gpt-5",
                                                                  "openai/gpt-5-mini"])
    monkeypatch.setattr(capabilities, "models", lambda: {
        m: {} for m in ("openai/gpt-5", "openai/gpt-5-mini", "anthropic/claude-opus-5-5")})
    assert st.name_role_models("g1", {"fast": "gpt-5-mini"}) and g.role_models == {"fast": "gpt-5-mini"}
    import pytest
    with pytest.raises(ValueError, match="connection serves"):
        st.name_role_models("g1", {"big": "claude-opus-5-5"})
    # One the registry does not know at all is the connection's own to refuse.
    assert st.name_role_models("g1", {"new": "gpt-next"})
    # An unreadable/empty registry falls back to the adapter's own check (accepts).
    monkeypatch.setattr(capabilities, "models_on", lambda route: [])
    assert st.name_role_models("g1", {"any": "whatever-model"})


# Haskap's own registry names each model with its connection first: a model it lists on the run's
# connection is taken by the name a request gives it, OpenRouter's with their maker.
def test_role_models_are_taken_from_haskaps_own_registry():
    from harness.catalog import capabilities
    from harness.runtime import proxy as px

    for route in ("openai", "anthropic", "openrouter"):
        ref = capabilities.models_on(route)[0]
        st = px.ProxyState({}, generations={})
        with st._lock:
            st._grants["tok"] = px.Grant(grant_id="g1", role="entry:x", adapter=route, model=ref)
        bare = ref.split("/", 1)[1]
        assert st.name_role_models("g1", {bare: bare}), ref


# A request refused before its body is read (no grant, a path the proxy does not relay) whose
# body comes only after the refusal was sent still gets the refusal: the proxy reads what is
# still coming before it closes, so the system does not reset the connection under the answer
# (Windows throws away an answer not yet read when a reset comes; a client's request whose
# body is sent apart from its headers, as Python's http.client sends one, meets this under load).
def test_a_refusal_sent_before_the_body_arrives_is_still_read(proxy):
    import socket
    import time
    import urllib.parse

    u = urllib.parse.urlsplit(proxy.base_url)
    body = b"{" + b" " * 4000 + b"}"
    with socket.create_connection((u.hostname, u.port), timeout=10) as s:
        s.sendall(b"POST /v1/not-a-route HTTP/1.1\r\nHost: x\r\nContent-Type: application/json"
                  b"\r\nContent-Length: %d\r\n\r\n" % len(body))
        time.sleep(0.5)  # (the refusal is sent meanwhile)
        s.sendall(body)
        time.sleep(0.5)  # (and the body has reached the proxy before the answer is read)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
    assert got.split(b" ", 2)[1] == b"403" and b"route not permitted" in got
