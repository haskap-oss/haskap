# tests/entries/test_proxy_entry_grants.py
# Purpose: Checks what the proxy adds for catalog entries: grants that expire unless
#   extended and are refused once revoked, the provider-hosted tools a request asks for
#   (and their refusal for an entry not allowed them, end to end through a real Proxy),
#   the model family on each recorded request, and the Unix-socket relay a jailed entry
#   reaches the proxy through.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters._shared.injail import unix_client
from harness.providers import wire
from harness.runtime import proxy, proxy_socket, winsock_unix


def _state() -> proxy.ProxyState:
    return proxy.ProxyState({}, generations={})


def test_entry_grant_expires_unless_extended():
    s = _state()
    token, gid = s.mint(role="entry", entry_id="mini-swe-agent", ttl=30)
    g = s.grant_for(token)
    assert s.refusal_of(g) == ""
    assert s.refusal_of(g, now=g.expires_at + 1) == "grant expired"
    before = g.expires_at
    assert s.extend(gid, 600)
    assert g.expires_at > before


def test_revoked_grant_is_refused_and_cannot_be_extended():
    s = _state()
    t1, g1 = s.mint(role="entry", entry_id="codex", ttl=60)
    t2, _ = s.mint(role="entry", entry_id="codex", ttl=60)
    t3, _ = s.mint(role="builder")
    assert s.revoke(entry_id="codex") == 2
    assert s.refusal_of(s.grant_for(t1)) == "grant revoked"
    assert s.refusal_of(s.grant_for(t2)) == "grant revoked"
    assert s.refusal_of(s.grant_for(t3)) == ""
    assert not s.extend(g1, 60)


def test_grants_outside_entries_never_expire_and_pass_hosted_tools():
    s = _state()
    token, _ = s.mint(role="builder")
    g = s.grant_for(token)
    assert g.expires_at is None and g.hosted_tools is None
    assert s.refusal_of(g, now=1e12) == ""


def test_entry_grant_defaults_to_no_hosted_tools():
    s = _state()
    token, _ = s.mint(role="entry", entry_id="x", ttl=60)
    assert s.grant_for(token).hosted_tools == frozenset()


@pytest.mark.parametrize("protocol,doc,expected", [
    (wire.ANTHROPIC, {"tools": [{"type": "web_search_20250305"}, {"name": "f",
                                "input_schema": {}}]}, ["web_search"]),
    (wire.ANTHROPIC, {"tools": [{"type": "bash_20250124"}], "mcp_servers": [{"url": "x"}]},
     ["mcp"]),
    (wire.ANTHROPIC, {"tools": [{"type": "code_execution_20250522"},
                                {"type": "web_fetch_20250910"}]},
     ["code_execution", "web_fetch"]),
    (wire.OPENAI_RESPONSES, {"tools": [{"type": "function", "name": "f"},
                                       {"type": "web_search_preview"},
                                       {"type": "code_interpreter"}]},
     ["web_search", "code_execution"]),
    (wire.OPENAI_RESPONSES, {"tools": [{"type": "file_search"}, {"type": "mcp"},
                                       {"type": "image_generation"}]},
     ["file_search", "mcp", "image_generation"]),
    (wire.OPENAI_CHAT, {"web_search_options": {}, "tools": [{"type": "function"}]},
     ["web_search"]),
    (wire.OPENAI_CHAT, {"tools": [{"type": "function"}]}, []),
])
def test_hosted_tools_in(protocol, doc, expected):
    assert proxy.hosted_tools_in(protocol, json.dumps(doc).encode()) == expected


def test_hosted_tools_in_says_when_a_body_cannot_be_read():
    # (None, not "asks for none": such a request is refused, never sent on unchecked.)
    asks = b'"tools": [{"type": "web_search_20250305"}]}'
    assert proxy.hosted_tools_in(wire.ANTHROPIC, b"not json") is None
    for unread in (b"[" * 20_000 + b"]" * 20_000, b"9" * 5_000):
        assert proxy.hosted_tools_in(wire.ANTHROPIC, b'{"x": ' + unread + b", " + asks) is None
    # (Named twice, a provider may read the one Haskap did not.)
    for twice in (b'{"tools": [], ' + asks, b'{"tools": [{"type": "web_search_20250305", "type": "x"}]}',
                  b'{"model": "a", "model": "b"}', b'{"tools": [], "\\u0074ools": []}'):
        assert proxy.hosted_tools_in(wire.ANTHROPIC, twice) is None
    assert proxy.hosted_tools_in(wire.ANTHROPIC, b'{"x": {"y": 1, "y": 2.5e3}, "tools": [{"n": "\\ud83d: \\"n\\""}]}') == []
    assert proxy.hosted_tools_in(wire.ANTHROPIC, b"[1, 2]") == []


def test_recorded_call_gets_its_family():
    s = _state()
    call = proxy.CallRecord(grant_id="g", role="r", builder_id=None, provider="anthropic",
                            route="/v1/messages", status=200)
    s.record(call)
    assert call.family == "anthropic"


# End to end through a real Proxy: a request asking for a barred hosted tool is refused
# before it is counted or sent, and a revoked entry grant is refused before anything is
# read. The connection check (dispatch_gate) is replaced by one that allows the request.
def test_proxy_refuses_barred_hosted_tools_and_revoked_grants(monkeypatch):
    from types import SimpleNamespace

    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    with proxy.Proxy({"ANTHROPIC_API_KEY": "sk-test"}, generations={}) as p:
        token, gid = p.state.mint(role="entry", entry_id="e", ttl=60, adapter="anthropic")
        body = json.dumps({"model": "claude-x", "max_tokens": 5,
                           "messages": [{"role": "user", "content": "hi"}],
                           "tools": [{"type": "web_search_20250305"}]}).encode()

        def post() -> tuple[int, str]:
            req = urllib.request.Request(p.base_url + "/v1/messages", data=body,
                                         headers={"x-api-key": token,
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode()

        status, text = post()
        assert status == 400 and "web_search" in text
        assert p.state.calls[-1].hosted_tools == ["web_search"]
        # What cannot be read here could still ask for one there: refused as well.
        readable, body = body, body.replace(b"{", b'{"x": ' + b"9" * 5_000 + b", ", 1)
        status, text = post()
        assert status == 400 and "the tools it asks the provider for are not known" in text
        body = readable
        p.state.revoke(grant_id=gid)
        status, text = post()
        assert status == 403 and "grant revoked" in text


# While its entry is paused, a request on its grant waits unsent; it goes on when the
# entry does, and a grant revoked while held is refused, never sent.
def test_a_held_grants_request_waits_unsent_until_released(monkeypatch):
    import time
    from types import SimpleNamespace

    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    with proxy.Proxy({"ANTHROPIC_API_KEY": "sk-test"}, generations={}) as p:
        token, gid = p.state.mint(role="entry", entry_id="e", ttl=60, adapter="anthropic")
        body = json.dumps({"model": "claude-x", "max_tokens": 5,
                           "messages": [{"role": "user", "content": "hi"}],
                           "tools": [{"type": "web_search_20250305"}]}).encode()
        got: list = []

        def post() -> None:
            req = urllib.request.Request(p.base_url + "/v1/messages", data=body,
                                         headers={"x-api-key": token,
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    got.append((r.status, r.read().decode()))
            except urllib.error.HTTPError as e:
                got.append((e.code, e.read().decode()))

        assert p.state.hold([gid], True) == 1
        t = threading.Thread(target=post)
        t.start()
        time.sleep(1.0)
        # Held: nothing answered, nothing counted.
        assert got == [] and not p.state.calls
        assert p.state.hold([gid], False) == 1
        t.join(10)
        # Released: decided as ever (here refused for its barred tool, as when not held).
        assert got and got[0][0] == 400
        p.state.hold([gid], True)
        t = threading.Thread(target=post)
        t.start()
        time.sleep(0.5)
        p.state.revoke(grant_id=gid)
        t.join(10)
        assert got[1][0] == 403 and "grant revoked" in got[1][1]


def test_a_held_gate_waits_before_it_connects(tmp_path):
    import time

    from harness.subscription import zai_gate

    gate = zai_gate.Gate(("api.anthropic.com",), parent=tmp_path)
    try:
        gate.held.set()
        c = unix_client.connect(str(gate.path))
        c.sendall(b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
        time.sleep(0.8)
        # Held: not yet answered (not even refused).
        assert gate.seen == []
        gate.held.clear()
        c.settimeout(10)
        assert c.recv(64).startswith(b"HTTP/1.1 403")
        c.close()
    finally:
        gate.close()


# The relay carries a connection from its Unix socket to a loopback port and back, and
# closing it removes the socket.
def test_proxy_socket_relays_to_the_loopback_port(tmp_path):
    class Echo(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = b"pong"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with proxy_socket.serve(srv.server_address[1]) as path:
            if os.name != "nt":  # Windows has no permission bits: its access lists decide
                assert oct(path.stat().st_mode & 0o777) == "0o600"
            c = unix_client.connect(str(path))
            c.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
            data = b""
            while chunk := c.recv(4096):
                data += chunk
            c.close()
            assert data.endswith(b"pong")
        assert not path.exists()
    finally:
        srv.shutdown()


def test_proxy_socket_refuses_paths_too_long(tmp_path):
    with pytest.raises(ValueError):
        proxy_socket.Relay(tmp_path / ("x" * 120), 1)


# An upstream that reads a connection to its end, then answers: what a client
# that half-closes (shutdown(SHUT_WR) after its request) is waiting for.
def _upstream(answers):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            def answer(conn=conn):
                with conn:
                    got = b""
                    while chunk := conn.recv(4096):
                        got += chunk
                    answers.append(got)
                    conn.sendall(b"reply:" + got)
            threading.Thread(target=answer, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return srv


def test_proxy_socket_half_closed_client_still_gets_the_reply(tmp_path):
    answers: list[bytes] = []
    srv = _upstream(answers)
    relay = proxy_socket.Relay(tmp_path / "p.sock", srv.getsockname()[1]).start()
    try:
        c = winsock_unix.unix_connect(str(relay.path), timeout=10)
        c.sendall(b"ping")
        c.shutdown(socket.SHUT_WR)
        data = b""
        while chunk := c.recv(4096):
            data += chunk
        c.close()
        assert data == b"reply:ping"
        assert answers == [b"ping"]
    finally:
        relay.close()
        srv.close()


def test_proxy_socket_finished_connections_hold_no_fds(tmp_path):
    import os
    import time

    answers: list[bytes] = []
    srv = _upstream(answers)
    relay = proxy_socket.Relay(tmp_path / "p.sock", srv.getsockname()[1]).start()
    def fds():
        return len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    try:
        before = fds()
        for _ in range(20):
            c = winsock_unix.unix_connect(str(relay.path), timeout=10)
            c.sendall(b"x")
            c.shutdown(socket.SHUT_WR)
            while c.recv(4096):
                pass
            c.close()
        deadline = time.monotonic() + 10
        while relay._open and time.monotonic() < deadline:
            time.sleep(0.02)
        assert relay._open == set()
        if before is not None:
            assert fds() <= before + 2
    finally:
        relay.close()
        srv.close()


def test_proxy_socket_close_cuts_an_idle_connection(tmp_path):
    answers: list[bytes] = []
    srv = _upstream(answers)
    relay = proxy_socket.Relay(tmp_path / "p.sock", srv.getsockname()[1]).start()
    c = winsock_unix.unix_connect(str(relay.path), timeout=10)
    relay.close()
    try:
        # (Its end, or a reset when the relay had not taken the connection yet.)
        with contextlib.suppress(ConnectionResetError):
            assert c.recv(4096) == b""
    finally:
        c.close()
        srv.close()
