# tests/subscriptions/test_glm_coding_gate.py
# Purpose: Checks the GLM Coding Plan's one way out of its sandbox: the allow-list gate
#   (harness.subscription.zai_gate) that connects to api.z.ai:443 and to nothing else.
# Used by: pytest (scripts/run_tests.py collects it).
# Unit tests drive the gate on its own against a local resolver. The real, pinned Claude
# Code is then run with the gate as its only way out; the gate's upstream is the
# stand-in for Z.ai (tests/support/zai_coding_world.py) on a loopback port, whose
# certificate is for api.z.ai, which Claude Code checks as it does Z.ai's. A turn goes
# through untouched, and a Claude Code pointed at an Anthropic host (a test-only
# profile) reaches nothing, the gate refusing and recording the request.

from __future__ import annotations

import dataclasses
import json
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import ClassVar

import pytest

from harness.decide.postrun import glm_evidence_problems
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from harness.subscription import zai_gate
from tests.support import glm_coding_fixture as fixture
from tests.support.glm_coding_fixture import (
    SCHEMA,
    needs_claude,
)
from tests.support.zai_coding_world import KEY, MESSAGES, ZaiCodingWorld

glm = fixture.glm  # the stand-in Z.ai coding endpoint and its saved key (tests/support/glm_coding_fixture.py)


# Local TCP echo server the gate may connect to; counts accepted connections.
class Upstream:
    # Binds a loopback port and starts the accept thread.
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections until the socket is closed, echoing each in its own thread.
    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    # Echoes every chunk back prefixed with "echo:" until the peer closes.
    @staticmethod
    def _echo(conn) -> None:
        try:
            while data := conn.recv(4096):
                conn.sendall(b"echo:" + data)
        except OSError:
            pass
        finally:
            conn.close()

    # Closes the listening socket.
    def close(self) -> None:
        self.sock.close()


# Function-scoped fixture: a Gate allowing api.z.ai whose resolver records each host
# asked and points to the echo upstream; closes both afterwards.
@pytest.fixture
def gate():
    up = Upstream()
    asked: list[tuple[str, int]] = []

    # Stand-in resolver: records the host and port and returns the echo upstream's
    # address.
    def resolve(host: str, port: int):
        asked.append((host, port))
        return "127.0.0.1", up.port

    g = zai_gate.Gate(("api.z.ai",), resolve=resolve)
    g.asked, g.upstream = asked, up
    try:
        yield g
    finally:
        g.close()
        up.close()


# Sends request over the gate's Unix socket and returns the first reply bytes.
def ask(gate, request: bytes, *, read: int = 4096) -> bytes:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(str(gate.path))
    try:
        s.sendall(request)
        return s.recv(read)
    finally:
        s.close()


# Returns an HTTP CONNECT request for target.
def connect(target: str) -> bytes:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()


# ------------------------------------------------------------------ the gate on its own

# Checks that CONNECT api.z.ai:443 is established, bytes pass unchanged, and only that
# host is resolved and recorded as reached.
def test_the_allowed_host_is_connected_through_the_resolver_and_bytes_pass_untouched(gate):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(str(gate.path))
    s.sendall(connect("api.z.ai:443"))
    assert s.recv(4096).startswith(b"HTTP/1.1 200 Connection established")
    s.sendall(b"\x16\x03\x01 not parsed, only carried")
    assert s.recv(4096) == b"echo:\x16\x03\x01 not parsed, only carried"
    s.close()
    assert gate.asked == [("api.z.ai", 443)], "the resolver was asked for the allowed host only"
    assert gate.reached() == ["api.z.ai:443"] and gate.refused() == []
    assert gate.seen[0] == {"target": "api.z.ai:443", "allowed": True, "why": ""}


# Checks that every other host, port or malformed target is refused with 403, recorded,
# and never resolved or connected.
@pytest.mark.parametrize("target", [
    "api.anthropic.com:443", "claude.ai:443", "platform.claude.com:443", "statsig.anthropic.com:443",
    "api.z.ai:80", "api.z.ai:8443", "api.z.ai.evil.example:443", "evil.example:443",
    "api.z.ai:443@evil.example:443", "127.0.0.1:443", "[::1]:443", "api.z.ai:",
])
def test_every_other_host_or_port_is_refused_with_403_and_recorded(gate, target):
    reply = ask(gate, connect(target))
    assert reply.startswith(b"HTTP/1.1 403 Forbidden"), reply
    assert gate.asked == [] and gate.upstream.connections == 0, "nothing was connected"
    assert gate.reached() == [] and len(gate.refused()) == 1
    assert gate.seen[0]["allowed"] is False and gate.seen[0]["why"] == "not on the allow-list"


# Checks that the gate follows the GLM Coding Plan's own switch at connect time (the API
# connection's switch has no effect) and connects nothing while it is off.
def test_while_the_plan_is_turned_off_the_gate_connects_nothing(gate):
    from harness.providers import accounts
    from harness.runtime import switchgate

    gate.admit = lambda: switchgate.local().is_on("glm-coding")
    accounts.set_permitted("glm", False)
    assert ask(gate, connect("api.z.ai:443")).startswith(b"HTTP/1.1 200")
    accounts.set_permitted("glm-coding", False)
    assert ask(gate, connect("api.z.ai:443")).startswith(b"HTTP/1.1 403 Forbidden")
    assert gate.seen[-1] == {"target": "api.z.ai:443", "allowed": False,
                             "why": "the connection is turned off"}
    assert gate.upstream.connections == 1, "nothing was connected while it was off"
    accounts.set_permitted("glm-coding", True)
    assert ask(gate, connect("api.z.ai:443")).startswith(b"HTTP/1.1 200")


# Checks that the allowed host matches regardless of letter case.
def test_the_host_is_matched_case_insensitively_and_nothing_else(gate):
    assert ask(gate, connect("API.Z.AI:443")).startswith(b"HTTP/1.1 200")
    assert gate.reached() == ["api.z.ai:443"]


# Checks that plain HTTP requests, even for api.z.ai, are refused with 403.
@pytest.mark.parametrize("line", [b"GET http://api.z.ai/ HTTP/1.1", b"POST http://api.anthropic.com/ HTTP/1.1",
                                  b"GET / HTTP/1.1", b"get http://api.z.ai/ HTTP/1.0"])
def test_a_request_that_is_not_a_connect_is_refused_even_for_the_allowed_host(gate, line):
    reply = ask(gate, line + b"\r\nHost: api.z.ai\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 403 Forbidden")
    assert gate.asked == [] and gate.seen[0]["why"] == "not a CONNECT" and gate.reached() == []


# Checks that an unreachable upstream answers 502 and is recorded as refused, not
# reached.
def test_a_host_that_cannot_be_reached_is_a_502_and_not_counted_as_reached():
    g = zai_gate.Gate(("api.z.ai",), resolve=lambda h, p: ("127.0.0.1", 1))
    try:
        assert ask(g, connect("api.z.ai:443")).startswith(b"HTTP/1.1 502 Bad Gateway")
        assert g.reached() == [] and g.refused() == ["api.z.ai:443"]
        assert g.seen[0]["why"].startswith("unreachable")
    finally:
        g.close()


# A stand-in upstream whose send fails and that records its close: the gate's upstream
# socket on a connection that reaches dialling but not an established tunnel.
class _DeadUpstream:
    def __init__(self):
        self.closed = False

    def settimeout(self, _seconds) -> None:
        pass

    def sendall(self, _data) -> None:
        raise OSError("the upstream went away mid-handshake")

    def close(self) -> None:
        self.closed = True


# Checks that an upstream dialled but lost before the tunnel is established is closed,
# not leaked, when the handshake fails.
def test_a_failed_handshake_closes_the_upstream_socket(monkeypatch):
    dead = _DeadUpstream()
    g = zai_gate.Gate(("api.z.ai",), resolve=lambda h, p: ("127.0.0.1", 443))
    monkeypatch.setattr(zai_gate.socket, "create_connection", lambda *a, **k: dead)
    try:
        # Trailing bytes after the header are forwarded to the upstream, where the send
        # fails, so no tunnel is established.
        reply = ask(g, connect("api.z.ai:443") + b"\x16\x03\x01early")
        assert reply.startswith(b"HTTP/1.1 200")
        deadline = time.time() + 5
        while not dead.closed and time.time() < deadline:
            time.sleep(0.01)
        assert dead.closed, "the upstream socket was not closed on a failed handshake"
    finally:
        g.close()


# Checks that the record of targets is bounded: the oldest are dropped and counted, so a
# sandbox cannot grow it without end.
def test_the_record_of_targets_is_bounded(gate):
    for i in range(zai_gate.SEEN_MAX + 50):
        gate._note(f"h{i}.example:443", False, "refused")
    assert len(gate.seen) == zai_gate.SEEN_MAX
    assert gate.dropped == 50
    assert gate.seen[-1]["target"] == f"h{zai_gate.SEEN_MAX + 49}.example:443"


# Checks that an oversized header and a silent connection are dropped without resolving
# anything.
def test_a_header_that_never_ends_or_a_connection_that_says_nothing_is_dropped(gate):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(str(gate.path))
    s.sendall(b"CONNECT api.z.ai:443 HTTP/1.1\r\nX: " + b"a" * 20000)
    try:
        assert s.recv(4096) == b"", "closed, not answered"
    except ConnectionResetError:
        pass        # the same: dropped
    s.close()
    quiet = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    quiet.connect(str(gate.path))
    quiet.close()       # a connection that says nothing and goes
    assert gate.asked == [] and gate.reached() == []


# Checks that the gate's socket is mode 0600 in a 0700 folder and is removed on close.
def test_the_gate_is_private_and_is_gone_when_closed():
    g = zai_gate.Gate(("api.z.ai",))
    path = Path(g.path)
    assert path.exists() and oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct(path.parent.stat().st_mode & 0o777) == "0o700"
    g.close()
    assert not path.exists()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with pytest.raises(OSError):
        s.connect(str(path))
    s.close()


# Checks that the gate only carries bytes: the client's TLS session is verified against
# the host's certificate, and a wrong server name fails verification.
def test_a_tls_session_through_the_gate_is_the_clients_own(tmp_path):
    world = ZaiCodingWorld(tmp_path / "w")
    g = zai_gate.Gate(("api.z.ai",), resolve=lambda h, p: world.serve_tls())
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(10)
        s.connect(str(g.path))
        s.sendall(connect("api.z.ai:443"))
        assert s.recv(4096).startswith(b"HTTP/1.1 200")
        ctx = ssl.create_default_context(cafile=str(world.authority.pem))
        tls = ctx.wrap_socket(s, server_hostname="api.z.ai")
        body = json.dumps({"model": "glm-5.3", "stream": False, "messages": []}).encode()
        tls.sendall(b"POST " + MESSAGES.encode() + b"?beta=true HTTP/1.1\r\nHost: api.z.ai\r\n"
                    b"Authorization: Bearer " + KEY.encode() + b"\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        got = b""
        while b"\r\n\r\n" not in got:
            got += tls.recv(65536)
        head, _, rest = got.partition(b"\r\n\r\n")
        want = int(next(h.split(b":")[1] for h in head.split(b"\r\n")
                        if h.lower().startswith(b"content-length")))
        while len(rest) < want:
            rest += tls.recv(65536)
        assert head.startswith(b"HTTP/1.1 200") and b"Hello from the stand-in." in rest
        # The same, as the wrong host: the certificate is not for it.
        s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s2.connect(str(g.path))
        s2.sendall(connect("api.z.ai:443"))
        s2.recv(4096)
        with pytest.raises(ssl.SSLCertVerificationError):
            ctx.wrap_socket(s2, server_hostname="api.anthropic.com")
        assert world.foreign == [] and world.messages_requests()[0]["key_ok"]
    finally:
        g.close()
        world.close()


# ------------------------------------------------------------------ the real Claude Code through the gate

# Production Gate subclass that resolves every host to the stand-in Z.ai and records
# each address asked (class-level, reset by the gated fixture).
class LocalGate(zai_gate.Gate):
    world: ZaiCodingWorld
    asked: ClassVar[list] = []

    # Builds the gate with the local resolver in place of the given one.
    def __init__(self, hosts, *, resolve=None, admit=None):
        super().__init__(hosts, resolve=self._local, admit=admit)

    # Records the host and port and returns the stand-in's TLS address.
    def _local(self, host, port):
        LocalGate.asked.append((host, port))
        return type(self).world.serve_tls()


# Function-scoped fixture: the pinned Claude Code on the GLM Coding Plan with LocalGate
# as its way out (local-only mode off, no stand-in proxy).
# Returns: The glm fixture (yielded).
@pytest.fixture
def gated(glm, monkeypatch):
    monkeypatch.delenv("HASKAP_LOCAL_ONLY")
    assert cc.standin() is None, "no stand-in proxy: the gate is the way out"
    LocalGate.world, LocalGate.asked = glm.world, []
    monkeypatch.setattr(zai_gate, "Gate", LocalGate)
    yield glm


# Starts the runtime, checks it uses LocalGate, and makes it trust the stand-in's
# certificate authority.
# Returns: The runtime.
def _start(rt, world):
    rt.start()
    assert isinstance(rt.gate, LocalGate) and rt.net["ca"] is None
    # Claude Code checks the certificate as it would Z.ai's; the stand-in's
    # authority is the one this test trusts.
    rt.net["ca"] = world.authority.pem
    return rt


# Checks that a turn completes through the gate to api.z.ai only, the boundary records
# it, the evidence passes the post-run check, and the gate is closed with the runtime.
@pytest.mark.toolchain
@needs_claude()
def test_a_turn_goes_through_the_gate_to_api_z_ai_and_the_gate_records_it(gated):
    gated.world.queue({"structured": {"ok": True}})
    rt = gated.runtime()
    _start(rt, gated.world)
    sid = rt.start_thread(model="glm-5.3", instructions="R")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "hi"}], output_schema=SCHEMA)
    try:
        assert out.status == "completed" and json.loads(out.text) == {"ok": True}, out.error
        assert rt.boundary["network_reached"] == ["api.z.ai:443"]
        assert rt.boundary["network_refused"] == []
        assert LocalGate.asked and set(LocalGate.asked) == {("api.z.ai", 443)}
        w = gated.world
        assert w.foreign == [] and w.hosts() == {"api.z.ai"} and w.count("ok") == 1
        assert w.messages_requests()[0]["key_ok"] is True
        rec = {"provider": "glm-coding", "thread_id": sid, "requests": out.requests,
               "runtime": {**rt.boundary, "cli_version": cc.pinned_version(),
                           "account": rt.auth["org"]}}
        assert glm_evidence_problems(rec, {"accounts": {"glm-coding": rt.auth["org"]}}) == []
        path = Path(rt.gate.path)
    finally:
        rt.close()
    assert not path.exists(), "the gate is closed with the runtime"


# Checks that Claude Code with a test-only Anthropic endpoint reaches nothing: the gate
# refuses and records it, nothing is resolved, and the evidence check names the wrong
# endpoint.
@pytest.mark.toolchain
@needs_claude()
def test_claude_code_pointed_at_anthropic_reaches_nothing_and_the_gate_records_the_refusal(gated):
    profile = dataclasses.replace(cc.GLM_CODING, endpoint="https://api.anthropic.com")
    rt = cr.ClaudeRuntime(instructions="R", profile=profile, credential=KEY)
    _start(rt, gated.world)
    sid = rt.start_thread(model="glm-5.3", instructions="R")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "hi"}], output_schema=None, timeout=120)
    try:
        assert out.status == "failed", "no answer came from anywhere"
        assert rt.boundary["network_refused"] and set(rt.boundary["network_refused"]) == {
            "api.anthropic.com:443"}
        assert rt.boundary["network_reached"] == []
        assert gated.world.requests == [] and gated.world.foreign == []
        assert LocalGate.asked == [], "the resolver was never asked for Anthropic's address"
        # And the evidence says so: the endpoint was not Z.ai's.
        rec = {"provider": "glm-coding", "thread_id": sid, "requests": out.requests,
               "runtime": {**rt.boundary, "cli_version": cc.pinned_version(),
                           "account": rt.auth["org"]}}
        assert glm_evidence_problems(rec, None) == ["it did not use Z.ai's coding endpoint"]
    finally:
        rt.close()


# Checks the control for world.foreign: through the stand-in's proxy a request to
# Anthropic's host arrives and is recorded as foreign.
@pytest.mark.toolchain
@needs_claude()
def test_the_stand_in_s_own_check_sees_a_request_to_another_host(glm):
    profile = dataclasses.replace(cc.GLM_CODING, endpoint="https://api.anthropic.com")
    rt = cr.ClaudeRuntime(instructions="R", profile=profile, credential=KEY)
    rt.start()
    sid = rt.start_thread(model="glm-5.3", instructions="R")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "hi"}], output_schema=None, timeout=120)
    assert out.status == "failed"
    assert glm.world.foreign and {r["host"] for r in glm.world.foreign} == {"api.anthropic.com"}
    assert glm.world.count("foreign") == len(glm.world.foreign) and glm.world.count("ok") == 0
