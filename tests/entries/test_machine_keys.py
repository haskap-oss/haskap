# tests/entries/test_machine_keys.py
# Purpose: Account keys on a machine (harness.entries.intercept: KeyPlan, KeyGate): what a
#   launch there is given of each connected account (a placeholder of the key's shape for a
#   service Haskap stands in for, its plain settings as they are, nothing for any other key or a
#   key file), the hosts of a pack's remote MCP servers with the header each names, and the gate
#   that puts each key back in on this computer: only on its account's own hosts, only in a
#   header that carries a credential, and in a query parameter, a path prefix, a JSON or form
#   field or a websocket message only where its service's documented authentication puts it;
#   Basic credentials decoded and encoded again around it; another host's connection passed
#   through untouched; the service reached over TLS checked against the run's trusted
#   authorities; SigV4's presigned URLs, aws-chunked uploads and bodies too large to read whole
#   (signed again as they stream, or spooled), and presigned URLs the jail wrote into what the
#   run hands the person signed again as it is brought back; a database server whose
#   certificate cannot be checked given the password only when that certificate's fingerprint
#   is the one its account trusted for its host and port. The whole path on a machine
#   (LocalTransport) is in tests/entries/test_remote_entry.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import contextlib
import dataclasses
import json
import os
import socket
import ssl
import struct
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared.injail import unix_client
from harness.entries import accounts, intercept
from harness.runtime import winsock_unix

TG = "123456789:AAHreal-telegram-token-0123456789abcd"
SERP = "serpREALkey0123456789abcdef0123456789abcd"
TAVILY = "tvly-REALkey0123456789abcdefABCDEF012345"
DEEPL = "deeplREALkey-0123-4567-89ab-cdef01234567:fx"
DISCORD = "MTIzNDU2Nzg5.REALdiscord.token0123456789abcdef"
D4S_LOGIN, D4S_PASS = "person@example.com", "d4sREALpassword0123456789"
MCP_TOKEN = "mcpREALtoken0123456789abcdefABCDEF0123"


def _manifest(mid, accts, remote_mcp=None):
    return SimpleNamespace(id=mid, accounts=tuple(accts),
                           pack=SimpleNamespace(remote_mcp=remote_mcp or {}))


@pytest.fixture
def saved(monkeypatch):
    got = {"telegram": {"TELEGRAM_BOT_TOKEN": TG, "TELEGRAM_ALLOWED_USERS": "4242"},
           "serpapi": {"SERPAPI_API_KEY": SERP}, "tavily": {"TAVILY_API_KEY": TAVILY},
           "deepl": {"DEEPL_AUTH_KEY": DEEPL}, "discord": {"DISCORD_BOT_TOKEN": DISCORD,
                                                           "DISCORD_ALLOWED_USERS": "7"},
           "dataforseo": {"DATAFORSEO_LOGIN": D4S_LOGIN, "DATAFORSEO_PASSWORD": D4S_PASS},
           "remote-mcp": {"REMOTE_MCP_URL": "https://mcp.example.org/mcp",
                          "REMOTE_MCP_TOKEN": MCP_TOKEN},
           "definite": {"DEFINITE_API_KEY": "definiteREALkey0123456789abc"},
           "google-service-account": {"GOOGLE_APPLICATION_CREDENTIALS": '{"private_key": "x"}',
                                      "GA4_PROPERTY_ID": "123"}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(got)))
    return got


def test_a_placeholder_keeps_the_keys_shape_and_never_holds_it():
    for key in (TG, SERP, TAVILY, "ghp_" + "A1b2" * 9, "xoxb-1234-5678-abcdefABCDEF0123",
                "Basic dXNlcjpwYXNzd29yZDEyMzQ1Njc4OTA=", "shortkey9"):
        ph = intercept.placeholder(key)
        assert ph != key and key not in ph
        if len(key) > 24:
            assert len(ph) == len(key), (key, ph)
        assert [c for c in ph if not c.isalnum()] == [c for c in key if not c.isalnum()] \
            or len(key) <= 24
    assert intercept.placeholder(TG).split(":")[0].isdigit()
    assert intercept.placeholder("xoxb-1234-5678-abcdefABCDEF0123").startswith("xoxb-")
    assert intercept.placeholder(TAVILY).startswith("tvly-")
    assert intercept.placeholder(TAVILY) != intercept.placeholder(TAVILY)


def test_the_plan_gives_placeholders_for_stood_in_services_and_withholds_the_rest(saved):
    pack = _manifest("p", ["telegram", "serpapi", "definite", "google-service-account"])
    kp = intercept.plan(pack, None)
    given = kp.given["p"]
    # The key: a placeholder; the plain setting as it is.
    assert given["TELEGRAM_BOT_TOKEN"] != TG and given["TELEGRAM_ALLOWED_USERS"] == "4242"
    assert given["SERPAPI_API_KEY"] != SERP
    # An account whose service Haskap does not stand in for, and a key file: not given.
    assert "DEFINITE_API_KEY" not in given and "GOOGLE_APPLICATION_CREDENTIALS" not in given
    assert given["GA4_PROPERTY_ID"] == "123"
    gone = kp.replacing()
    assert gone["definiteREALkey0123456789abc"] == "" and gone['{"private_key": "x"}'] == ""
    tg = next(s for s in kp.swaps if s.account == "telegram")
    assert tg.service.hosts == ("api.telegram.org",) and tg.value == TG
    # Recorded, never a value.
    said = {e["account"]: e for e in kp.said}
    assert said["telegram"]["given"] == ["TELEGRAM_BOT_TOKEN"]
    assert said["definite"]["withheld"] == ["DEFINITE_API_KEY"]
    # (A key file whose key cannot be stood in for: withheld too.)
    assert said["google-service-account"]["withheld"] == ["GOOGLE_APPLICATION_CREDENTIALS"]
    assert TG not in json.dumps(kp.said) and SERP not in json.dumps(kp.said)
    # scrub: every key replaced, inside other values too.
    assert kp.scrub(f"token={TG};x") == f"token={given['TELEGRAM_BOT_TOKEN']};x"


# A place is sent without its keys also where an agent left a pipe in it, which is not sent, nor waited for.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no pipes on this system")
def test_a_place_with_a_pipe_in_it_is_sent_without_its_keys(saved, tmp_path):
    from harness.entries import remote

    kp = intercept.plan(_manifest("p", ["telegram"]), None)
    place = tmp_path / "place"
    (place / "__pycache__").mkdir(parents=True)
    (place / ".env").write_text(f"T={TG}\n", encoding="utf-8")
    (place / "link").symlink_to(".env")
    os.mkfifo(place / "pipe")
    with remote._without_keys(place, kp) as sent:
        assert sorted(p.name for p in sent.iterdir()) == [".env", "link"] and (sent / "link").is_symlink()
        assert TG not in (sent / ".env").read_text(encoding="utf-8")


def test_a_packs_remote_mcp_servers_are_its_accounts_hosts(saved):
    rm = {"d4s": SimpleNamespace(account="dataforseo", url="https://mcp.dataforseo.com/mcp",
                                 url_env="", token_env="DATAFORSEO_PASSWORD",
                                 header="Authorization", scheme="Basic", token_optional=False,
                                 basic_user_env="DATAFORSEO_LOGIN"),
          "own": SimpleNamespace(account="remote-mcp", url="", url_env="REMOTE_MCP_URL",
                                 token_env="REMOTE_MCP_TOKEN", header="X-Mcp-Auth",
                                 scheme="Bearer", token_optional=False, basic_user_env="")}
    kp = intercept.plan(_manifest("p", ["dataforseo", "remote-mcp"], rm), None)
    by = {s.account: s for s in kp.swaps if s.variables != ("DATAFORSEO_PASSWORD_BASIC_AUTH",)}
    assert "mcp.dataforseo.com" in by["dataforseo"].service.hosts
    assert "api.dataforseo.com" in by["dataforseo"].service.hosts
    assert by["remote-mcp"].service.hosts == ("mcp.example.org",)
    assert by["remote-mcp"].headers == ("x-mcp-auth",)
    given = kp.given["p"]
    # The Basic header Haskap makes for the host: a placeholder of its own, its scheme kept.
    basic = given["DATAFORSEO_PASSWORD_BASIC_AUTH"]
    assert basic.startswith("Basic ") and D4S_PASS not in basic
    assert given["DATAFORSEO_LOGIN"] == D4S_LOGIN and given["DATAFORSEO_PASSWORD"] != D4S_PASS


# ---------------------------------------------------------------------------------------
# The gate


# A TLS service on loopback standing in for ``hosts`` (a certificate of an authority of its own),
# recording each request's raw bytes; a websocket upgrade is answered 101 and its first frame's
# payload recorded unmasked.
class _Svc:

    def __init__(self, tmp: Path, hosts) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        ca_key, ca_name, ca = intercept._authority()
        self.cafile = tmp / "ca.pem"
        self.cafile.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        self.ctxs = {}
        for h in hosts:
            pem = tmp / f"{h}.pem"
            pem.write_bytes(intercept._leaf(ca_key, ca_name, h))
            c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            c.load_cert_chain(pem)
            self.ctxs[h] = c
        del x509
        first = next(iter(self.ctxs.values()))
        first.sni_callback = lambda s, name, _c: setattr(s, "context", self.ctxs[name]) \
            if name in self.ctxs else None
        self.ctx = first
        self.seen: list[bytes] = []
        self.frames: list[bytes] = []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            t = self.ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
            f = t.makefile("rb")
            while True:
                head = b""
                while not head.endswith(b"\r\n\r\n"):
                    line = f.readline()
                    if not line:
                        return
                    head += line
                n = 0
                for ln in head.split(b"\r\n"):
                    if ln.lower().startswith(b"content-length:"):
                        n = int(ln.split(b":")[1])
                body = f.read(n) if n else b""
                self.seen.append(head + body)
                if b"upgrade: websocket" in head.lower():
                    t.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                              b"Connection: Upgrade\r\n\r\n")
                    h = f.read(2)
                    size = h[1] & 0x7F
                    if size == 126:
                        size = struct.unpack("!H", f.read(2))[0]
                    mask = f.read(4)
                    payload = f.read(size)
                    self.frames.append(bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
                    t.sendall(b"\x81\x02ok")
                    return
                if head.startswith((b"GET /echo", b"POST /echo")):
                    # A service that keeps what it is sent and shows it again: the request
                    # itself, in a header and as the body, in chunks for /echo-chunked.
                    note = next((ln.split(b":", 1)[1].strip() for ln in head.split(b"\r\n")
                                 if ln.lower().startswith(b"authorization:")), b"")
                    out = head + body
                    if head.startswith((b"GET /echo-chunked", b"POST /echo-chunked")):
                        half = len(out) // 2
                        t.sendall(b"HTTP/1.1 200 OK\r\nX-Echo-Auth: " + note
                                  + b"\r\nTransfer-Encoding: chunked\r\n\r\n"
                                  + b"".join(f"{len(p):x}\r\n".encode() + p + b"\r\n"
                                             for p in (out[:half], out[half:]))
                                  + b"0\r\n\r\n")
                    else:
                        t.sendall(b"HTTP/1.1 200 OK\r\nX-Echo-Auth: " + note
                                  + f"\r\nContent-Length: {len(out)}\r\n\r\n".encode() + out)
                    continue
                out = b"ok"
                t.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n" + out)
        except (OSError, ssl.SSLError):
            pass

    def close(self):
        self.srv.close()


# The run's way out, as a stand-in: a Unix socket answering each CONNECT 200 and piping it to
# the service (whatever host it names), recording the CONNECT lines and what passed raw.
class _WayOut:

    def __init__(self, tmp: Path, port: int) -> None:
        self.path = tmp / "w.sock"
        self.port = port
        self.connects: list[bytes] = []
        self.srv = winsock_unix.unix_listen(str(self.path), 8)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        head = b""
        while b"\r\n\r\n" not in head:
            got = c.recv(1)
            if not got:
                return
            head += got
        self.connects.append(head)
        up = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        from harness.entries.intercept import _splice

        _splice(c, up)

    def close(self):
        self.srv.close()


HOSTS = ("api.telegram.org", "serpapi.com", "api.tavily.com", "api.deepl.com", "discord.com",
         "gateway.discord.gg", "api.dataforseo.com", "elsewhere.example")


@pytest.fixture
def gate(tmp_path, saved, monkeypatch):
    svc = _Svc(tmp_path, HOSTS)
    out = _WayOut(tmp_path, svc.port)
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(svc.cafile))
    kp = intercept.plan(_manifest("p", ["telegram", "serpapi", "tavily", "deepl", "discord",
                                        "dataforseo"]), None)
    g = intercept.KeyGate(out.path, kp.swaps, parent=tmp_path)
    (tmp_path / "gate-ca.pem").write_bytes(g.ca_pem)
    yield SimpleNamespace(gate=g, svc=svc, out=out, given=kp.given["p"],
                          ca=str(tmp_path / "gate-ca.pem"))
    g.close()
    out.close()
    svc.close()


# Returns: The TLS connection to ``host`` through the gate, as the jail's client makes it (a
#   CONNECT, then TLS trusting the run's authority).
def _connect(g, host: str, connect: bytes | None = None):
    s = unix_client.connect(str(g.gate.path))
    s.sendall(connect or f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
    got = b""
    while b"\r\n\r\n" not in got:
        got += s.recv(1)
    assert got.startswith(b"HTTP/1.1 200"), got
    ctx = ssl.create_default_context(cafile=g.ca)
    return ctx.wrap_socket(winsock_unix.tls_ready(s), server_hostname=host)


def _ask(g, host: str, request: bytes, connect: bytes | None = None) -> bytes:
    t = _connect(g, host, connect)
    t.sendall(request)
    f = t.makefile("rb")
    answer = f.readline()
    t.close()
    assert answer.startswith(b"HTTP/1.1 200"), answer
    return g.svc.seen[-1]


# Returns: The gate's latest record of a request to ``host`` (recorded as it is sent on, by the
#   gate's own thread, so waited for a moment).
def _last_record(g, host: str) -> dict:
    import time

    for _ in range(100):
        got = [r for r in g.records if r["host"] == host]
        if got:
            return got[-1]
        time.sleep(0.02)
    raise AssertionError(f"no record of {host}")


def test_the_key_goes_in_its_header_and_its_documented_query_and_path_only(gate):
    ph = gate.given["SERPAPI_API_KEY"]
    sent = _ask(gate, "serpapi.com",
                f"GET /search?q={ph}&api_key={ph} HTTP/1.1\r\nHost: serpapi.com\r\n"
                f"Authorization: Bearer {ph}\r\nX-Note: {ph}\r\nContent-Length: 0\r\n\r\n"
                .encode())
    head = sent.decode()
    # Its documented query parameter and its credential header: the key; the search query and a
    # header that carries none: left as they are.
    assert f"q={ph}&api_key={SERP} " in head and f"Authorization: Bearer {SERP}" in head
    assert f"X-Note: {ph}" in head
    tg = gate.given["TELEGRAM_BOT_TOKEN"]
    sent = _ask(gate, "api.telegram.org",
                f"GET /bot{tg}/getMe?x={tg} HTTP/1.1\r\nHost: api.telegram.org\r\n\r\n".encode())
    assert sent.startswith(f"GET /bot{TG}/getMe?x={tg} ".encode()), sent
    rec = _last_record(gate.gate, "api.telegram.org")
    assert rec["path"] == "/bot<key>/getMe" and rec["where"] == ["path"] and TG not in str(rec)


# A client that hangs up before its answer leaves the record all the same: the key went out.
def test_a_key_sent_by_a_client_that_hangs_up_is_recorded(tmp_path, make_gate):
    answered = threading.Event()

    def answer(_method, _path, _headers, _body):
        answered.wait(30)
        return 200, {}, b"late"

    svc = _Https(tmp_path, ["api.telegram.org"], answer)
    try:
        g = make_gate({"telegram": {"TELEGRAM_BOT_TOKEN": TG, "TELEGRAM_ALLOWED_USERS": "4242"}},
                      svc.port, svc.cafile)
        t = _connect(g, "api.telegram.org")
        t.sendall(f"GET /bot{g.given['TELEGRAM_BOT_TOKEN']}/getMe HTTP/1.1\r\n"
                  "Host: api.telegram.org\r\n\r\n".encode())
        t.close()
        rec = _last_record(g.gate, "api.telegram.org")
        assert (rec["path"], rec["where"], rec["status"]) == ("/bot<key>/getMe", ["path"], 0)
    finally:
        answered.set()
        svc.close()


def test_a_key_is_put_in_only_on_its_own_accounts_hosts(gate):
    serp, tg = gate.given["SERPAPI_API_KEY"], gate.given["TELEGRAM_BOT_TOKEN"]
    # Another account's placeholder sent to this account's host: left as it is.
    sent = _ask(gate, "serpapi.com", f"GET /s?api_key={tg} HTTP/1.1\r\nHost: serpapi.com\r\n"
                                     f"Authorization: {tg}\r\n\r\n".encode())
    assert TG.encode() not in sent and tg.encode() in sent
    # A host no account declares: the gate does not stand in for it (the jail's client sees
    # the service's own certificate, through the way out, untouched).
    s = unix_client.connect(str(gate.gate.path))
    s.sendall(b"CONNECT elsewhere.example:443 HTTP/1.1\r\nHost: elsewhere.example:443\r\n\r\n")
    got = b""
    while b"\r\n\r\n" not in got:
        got += s.recv(1)
    t = ssl.create_default_context(cafile=str(gate.svc.cafile)).wrap_socket(winsock_unix.tls_ready(s), server_hostname="elsewhere.example")
    t.sendall(f"GET /?k={serp} HTTP/1.1\r\nAuthorization: {serp}\r\n\r\n".encode())
    assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
    t.close()
    assert SERP.encode() not in gate.svc.seen[-1]
    assert gate.out.connects[-1].startswith(b"CONNECT elsewhere.example:443")


def test_a_transparent_jails_connection_is_stood_in_for_by_its_name(gate):
    ph = gate.given["SERPAPI_API_KEY"]
    connect = (b"CONNECT 203.0.113.9:443 HTTP/1.1\r\nHost: 203.0.113.9:443\r\n"
               b"X-Haskap-Name: serpapi.com\r\n\r\n")
    sent = _ask(gate, "serpapi.com", f"GET /s?api_key={ph} HTTP/1.1\r\n\r\n".encode(), connect)
    assert f"api_key={SERP}".encode() in sent
    # The way out was asked exactly what the jail asked (it checks the address and the name).
    assert gate.out.connects[-1] == connect


def test_a_body_field_and_basic_credentials_take_the_key(gate):
    ph = gate.given["TAVILY_API_KEY"]
    body = json.dumps({"api_key": ph, "query": ph}).encode()
    sent = _ask(gate, "api.tavily.com",
                b"POST /search HTTP/1.1\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    got = json.loads(sent.split(b"\r\n\r\n", 1)[1])
    assert got == {"api_key": TAVILY, "query": ph}
    assert f"Content-Length: {len(json.dumps(got))}".encode() in sent
    dl = gate.given["DEEPL_AUTH_KEY"]
    form = f"text=hi&auth_key={dl}".encode()
    sent = _ask(gate, "api.deepl.com",
                b"POST /v2/translate HTTP/1.1\r\nContent-Type: application/x-www-form-urlencoded"
                + f"\r\nTransfer-Encoding: chunked\r\n\r\n{len(form):x}\r\n".encode() + form
                + b"\r\n0\r\n\r\n")
    assert sent.split(b"\r\n\r\n", 1)[1] == b"text=hi&auth_key=" + DEEPL.replace(
        ":", "%3A").encode()
    pw = gate.given["DATAFORSEO_PASSWORD"]
    pair = base64.b64encode(f"{D4S_LOGIN}:{pw}".encode()).decode()
    sent = _ask(gate, "api.dataforseo.com",
                f"GET /v3/x HTTP/1.1\r\nAuthorization: Basic {pair}\r\n\r\n".encode())
    want = base64.b64encode(f"{D4S_LOGIN}:{D4S_PASS}".encode()).decode()
    assert f"Authorization: Basic {want}".encode() in sent


# A service that keeps what it was sent and shows it again (a room message holding a field named
# like the key's, an object's metadata) never hands the jail the key: every form of it in the
# answer's head and body comes back as the placeholder, however the body is framed; a stored
# metadata header named like a credential is never given the key at all.
@pytest.mark.parametrize("path", ["/echo", "/echo-chunked"])
def test_an_answer_that_shows_the_key_again_gives_the_jail_the_placeholder(gate, path):
    ph = gate.given["TAVILY_API_KEY"]
    gate.gate.swaps = [dataclasses.replace(s, service=dataclasses.replace(s.service, body=(f"{path} api_key",))) if s.account == "tavily" else s
                       for s in gate.gate.swaps]
    body = json.dumps({"api_key": ph, "query": "x"}).encode()
    t = _connect(gate, "api.tavily.com")
    t.sendall(f"POST {path} HTTP/1.1\r\nHost: api.tavily.com\r\nAuthorization: Bearer {ph}\r\n"
              f"x-ms-meta-key: {ph}\r\nx-goog-meta-token: {ph}\r\nAccept-Encoding: gzip\r\n"
              f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
              "Connection: close\r\n\r\n".encode() + body)
    answer = b""
    while True:
        try:
            got = t.recv(65536)
        except OSError:
            # (The gate ends the connection without a TLS goodbye.)
            break
        if not got:
            break
        answer += got
    t.close()
    sent = gate.svc.seen[-1]
    # The service was given the key where it takes it, and asked for an uncompressed answer.
    assert f"Authorization: Bearer {TAVILY}".encode() in sent
    assert json.loads(sent.split(b"\r\n\r\n", 1)[1])["api_key"] == TAVILY
    assert f"x-ms-meta-key: {ph}".encode() in sent
    assert f"x-goog-meta-token: {ph}".encode() in sent
    assert b"Accept-Encoding: identity" in sent and b"gzip" not in sent
    assert answer.startswith(b"HTTP/1.1 200")
    assert TAVILY.encode() not in answer
    assert f"X-Echo-Auth: Bearer {ph}".encode() in answer
    assert f"Authorization: Bearer {ph}".encode() in answer
    assert f'"api_key": "{ph}"'.encode() in answer


def test_a_stored_metadata_header_is_never_given_the_key():
    real = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo0NTY3ODkwYWJjZGVm=="
    ph = intercept.placeholder(real)
    s = intercept.Swap(placeholder=ph, value=real, account="azure-storage", variables=("K",),
                       service=intercept.Service(hosts=("x.blob.core.windows.net",)))
    for name in ("x-ms-meta-key", "x-goog-meta-token", "x-amz-meta-secret",
                 "X-Object-Meta-Auth"):
        assert intercept._header(name, ph, [s], []) == ph, name
    for name in ("Authorization", "x-api-key", "x-goog-api-key", "Ocp-Apim-Subscription-Key"):
        assert intercept._header(name, ph, [s], []) == real, name


# The answer relay on its own: each form of the key (as it is, JSON-escaped, URL-encoded,
# base64) taken out whatever the framing, a key split across reads included, and a placeholder
# of another length given a Content-Length of its own.
@pytest.mark.parametrize("real", ["sk-REAL/key+0123456789abcdefABCDEF==", "hunter2pw"])
def test_the_answer_relay_takes_every_form_of_the_key_out(real):
    import io
    from urllib.parse import quote

    ph = intercept.placeholder(real)
    s = intercept.Swap(placeholder=ph, value=real, account="a", variables=("K",),
                       service=intercept.Service(hosts=("h.example",)))
    forms = [real, json.dumps(real)[1:-1], quote(real, safe=""),
             base64.b64encode(real.encode()).decode(),
             base64.urlsafe_b64encode(real.encode()).decode()]
    payload = ("start " + " | ".join(forms) + " end").encode()

    class _Cli:
        def __init__(self):
            self.out = b""

        def sendall(self, data):
            self.out += data

    class _Trickle(io.RawIOBase):
        # Gives at most 7 bytes a read, so a key is split across reads.
        def __init__(self, data):
            self.data = data

        def readable(self):
            return True

        def readinto(self, b):
            n = min(len(b), 7, len(self.data))
            b[:n], self.data = self.data[:n], self.data[n:]
            return n

    framings = {
        "length": f"HTTP/1.1 200 OK\r\nX-K: {real}\r\nContent-Length: {len(payload)}\r\n\r\n"
                  .encode() + payload,
        "chunked": f"HTTP/1.1 200 OK\r\nX-K: {real}\r\nTransfer-Encoding: chunked\r\n\r\n"
                   f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n"
                   + f"X-T: {real}\r\n\r\n".encode(),
        "close": f"HTTP/1.1 200 OK\r\nX-K: {real}\r\nConnection: close\r\n\r\n".encode()
                 + payload,
    }
    for kind, raw in framings.items():
        cli = _Cli()
        sf = io.BufferedReader(_Trickle(raw), buffer_size=7)
        status, _keep = intercept._relay_answer(sf, cli, "GET", [s])
        assert status == 200
        assert real.encode() not in cli.out, kind
        for f in forms:
            assert f.encode() not in cli.out, (kind, f)
        assert f"X-K: {ph}".encode() in cli.out, kind
        head, _, body = cli.out.partition(b"\r\n\r\n")
        if kind == "chunked":
            data, rest = b"", body
            while True:
                size, _, rest = rest.partition(b"\r\n")
                if int(size, 16) == 0:
                    break
                data, rest = data + rest[:int(size, 16)], rest[int(size, 16) + 2:]
            assert rest == f"X-T: {ph}\r\n\r\n".encode()
            body = data
        if kind == "length":
            n = int(next(ln for ln in head.split(b"\r\n")
                         if ln.lower().startswith(b"content-length:")).split(b":")[1])
            assert n == len(body), kind
        assert ph.encode() in body and body.count(b"start ") == 1, kind
    # No swaps: the answer passes as it is.
    cli = _Cli()
    intercept._relay_answer(io.BufferedReader(io.BytesIO(framings["length"])), cli, "GET", [])
    assert cli.out == framings["length"]



# A body whose framing lies about its size is refused, never read as another size: a
# negative Content-Length or chunk size (read(-1) would take the rest of the
# connection), a chunk past the cap (checked before its bytes are read into memory),
# and a body that ends before its framing promised (its shortfall would be taken for
# the next request). The same in the jail's own relay (netjail_forward._read_request,
# which refuses by returning None) and in the spool a signed body is held in.
def test_a_body_whose_framing_lies_about_its_size_is_refused(tmp_path):
    import io

    from harness.platform.linux import netjail_forward

    big = intercept.MAX_BODY + 1
    # Content-Length: negative, oversized and short.
    f = io.BytesIO(b"hello world")
    with pytest.raises(ValueError):
        intercept._read_body(f, False, -1)
    assert f.tell() == 0                       # nothing was drained
    with pytest.raises(ValueError):
        intercept._read_body(io.BytesIO(b"x"), False, big)
    with pytest.raises(OSError):
        intercept._read_body(io.BytesIO(b"hi"), False, 5)
    assert intercept._read_body(io.BytesIO(b"hello"), False, 5) == b"hello"
    # Chunks: negative, oversized (refused before the chunk's bytes are read), short,
    # and a last chunk with no closing line after its trailers.
    with pytest.raises(ValueError):
        intercept._read_body(io.BytesIO(b"-1\r\nhello\r\n0\r\n\r\n"), True, -1)
    line = f"{big:x}\r\n".encode()
    f = io.BytesIO(line + b"x" * 64)
    with pytest.raises(ValueError):
        intercept._read_body(f, True, -1)
    assert f.tell() == len(line)
    with pytest.raises(OSError):
        intercept._read_body(io.BytesIO(b"5\r\nhi"), True, -1)
    with pytest.raises(OSError):
        intercept._read_body(io.BytesIO(b"2\r\nhi\r\n0\r\nX-T: 1\r\n"), True, -1)
    assert intercept._read_body(
        io.BytesIO(b"2\r\nhi\r\n0\r\nX-T: 1\r\n\r\n"), True, -1) == b"hi"
    # The spool a signed body is held in: the same refusals at SPOOL_MAX.
    with pytest.raises(ValueError):
        intercept._spool_chunked(io.BytesIO(b"-1\r\nhi\r\n0\r\n\r\n"), tmp_path)
    with pytest.raises(ValueError):
        intercept._spool_chunked(
            io.BytesIO(f"{intercept.SPOOL_MAX + 1:x}\r\n".encode() + b"x" * 8), tmp_path)
    with pytest.raises(OSError):
        intercept._spool_chunked(io.BytesIO(b"5\r\nhi"), tmp_path)
    _digest, held, n = intercept._spool_chunked(
        io.BytesIO(b"2\r\nhi\r\n0\r\n\r\n"), tmp_path)
    assert n == 2 and held.read() == b"hi"
    held.close()
    # Relayed on as it comes: a negative length or chunk size sends nothing on.
    class _To:
        def __init__(self):
            self.out = b""

        def sendall(self, data):
            self.out += data

    for chunked, length, raw in ((False, -1, b"hello"), (True, 0, b"-1\r\nhello")):
        to = _To()
        with pytest.raises(ValueError):
            intercept._relay_body(io.BytesIO(raw), to, chunked, length)
        assert to.out == b""
    with pytest.raises(OSError):
        intercept._relay_body(io.BytesIO(b"5\r\nhi"), _To(), True, 0)
    to = _To()
    raw = b"2\r\nhi\r\n0\r\nX-T: 1\r\n\r\n"
    intercept._relay_body(io.BytesIO(raw), to, True, 0)
    assert to.out == raw
    # Read unframed for aws-chunked signing: a negative chunk is not read-to-the-end.
    with pytest.raises(ValueError):
        intercept._Unchunked(io.BytesIO(b"-1\r\nhello")).read1()
    # The jail's relay reads the request whole or not at all.
    def request(head: bytes, body: bytes = b""):
        return netjail_forward._read_request(io.BytesIO(head + body))

    assert request(b"POST / HTTP/1.1\r\nContent-Length: -1\r\n\r\n", b"hello") is None
    assert request(f"POST / HTTP/1.1\r\nContent-Length: {big}\r\n\r\n".encode(),
                   b"x") is None
    assert request(b"POST / HTTP/1.1\r\nContent-Length: 5\r\n\r\n", b"hi") is None
    chunked_head = b"POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n"
    assert request(chunked_head, b"-1\r\nhello\r\n0\r\n\r\n") is None
    assert request(chunked_head, f"{big:x}\r\n".encode() + b"x" * 8) is None
    assert request(chunked_head, b"5\r\nhi") is None
    lines, body = request(chunked_head, b"2\r\nhi\r\n0\r\nX-T: 1\r\n\r\n")
    assert body == b"hi" and lines[0].startswith("POST")
    lines, body = request(b"POST / HTTP/1.1\r\nContent-Length: 5\r\n\r\n", b"hello")
    assert body == b"hello"

# A request that its service could end at another place than the gate is not sent on: what comes after it, with its key put in,
#   would be a part of an upload to the service, which keeps it and shows it to others. (The fields of a first request, and
#   what is in its body: nothing, or for a service that does not see its length, a request that swallows the next one.)
HIDDEN = "POST /upload HTTP/1.1\r\nContent-Length: 90\r\n\r\n"


@pytest.mark.parametrize(("fields", "body"), [
    (["Content-Length: {n}", "Content-Length: 0"], ""), (["Content-Length: {n}", "Transfer-Encoding: xchunked"], "0\r\n\r\n"),
    (["Content-Length: {n}", "Transfer-Encoding: identity", "Transfer-Encoding: chunked"], "0\r\n\r\n"),
    (["X-A: 1\rContent-Length: {n}"], ""), ([" X: 1", "Content-Length: {n}", "Content-Length: 0"], ""),
    (["Content-Length: +0"], ""), (["Content-Length: -1"], ""), (["Content-Length: 0_0"], ""),
    (["Transfer-Encoding: chunked, identity"], "0\r\n\r\n"), (["Transfer-Encoding: chunked"], "0_0\r\n\r\n"),
    (["Transfer-Encoding: chunked"], "0\r\nPOST /upload HTTP/1.1\r\n\r\n"), (["Transfer-Encoding: chunked"], "0\r\nA B: 1\r\n\r\n"),
    *((["Content-Length: {hidden}", *more], HIDDEN) for more in (["GET"], ["GET", "Expect: 200-ok"])),
    *(([one, "Content-Length: {hidden}"], HIDDEN) for one in ("X Y: 1", "X\x01: 1", "two words", "\u00e9: 1", "X: 1\0", ": 1"))])
def test_a_request_with_two_ends_hides_no_other_in_it(tmp_path, make_gate, fields, body):
    kept = []
    svc = _Https(tmp_path, ("discord.com",), lambda m, p, _h, b: (kept.append((m, p, b)), (200, {}, b"ok"))[1])
    g = make_gate({"discord": {"DISCORD_BOT_TOKEN": "real-bot-token-0123456789", "DISCORD_ALLOWED_USERS": "1"}}, svc.port, svc.cafile)
    bot = g.given["DISCORD_BOT_TOKEN"]
    second = f"GET /me HTTP/1.1\r\nHost: discord.com\r\nAuthorization: Bot {bot}\r\n\r\n"
    sizes = {"{n}": str(len(second.replace(bot, "real-bot-token-0123456789"))), "{hidden}": str(len(HIDDEN))}
    line = "GET /unread" if "GET" in fields else "POST /first"
    first = "\r\n".join([f"{line} HTTP/1.1", "Host: discord.com", *(f for f in fields if f != "GET"), "", body])
    for name, size in sizes.items():
        first = first.replace(name, size)
    t = _connect(g, "discord.com")
    t.settimeout(3)
    with contextlib.suppress(OSError):
        t.sendall((first + second).encode("latin-1"))
        while t.recv(4096):
            pass
    t.close()
    svc.close()
    assert not [p for _m, p, _b in kept if p not in ("/first", "/unread")], kept
    assert not any(b"real-bot-token" in b for _m, _p, b in kept), kept


# A body in chunks is sent on with its sizes and its trailer written anew, so that no service ends it elsewhere.
def test_chunks_are_written_anew():
    import io

    def on(body: bytes) -> bytes:
        out = []
        intercept._relay_body(io.BytesIO(body), SimpleNamespace(sendall=out.append), True, -1)
        return b"".join(out)

    assert on(b"5;x\nhello\r\n0;y\r\nX: 1\n\n") == b"5\r\nhello\r\n0\r\nX: 1\r\n\r\n"
    for body in (b"5\r\nhelloXX0\r\n\r\n", b"5;" + b"x" * 2000 + b"\r\nhello\r\n0\r\n\r\n", b"0x5\r\nhello\r\n0\r\n\r\n",
                 b"0\r\nX: 1\rY: 2\r\n\r\n", b"0\r\n\r\r\n\r\n", b"0\r\nX: 1\r\n", b"\r\n\r\n"):
        with pytest.raises((OSError, ValueError)):
            on(body)


# An ordinary client's requests go on as they did: a body of a length or in chunks, several on one connection.
def test_ordinary_requests_go_on_as_they_did(tmp_path, make_gate):
    kept = []
    svc = _Https(tmp_path, ("discord.com",), lambda m, p, h, b: (kept.append((m, p, h.get("Authorization"), b)), (200, {}, b"ok"))[1])
    g = make_gate({"discord": {"DISCORD_BOT_TOKEN": "real-bot-token-0123456789", "DISCORD_ALLOWED_USERS": "1"}}, svc.port, svc.cafile)
    t = _connect(g, "discord.com")
    head = f"Host: discord.com\r\nAuthorization: Bot {g.given['DISCORD_BOT_TOKEN']}\r\n"
    for ask in (f"GET /\u00c3\u00a9?a=1 HTTP/1.1\r\n{head}\r\n", f"POST /a HTTP/1.1\r\n{head}Content-Length: 2\r\nContent-Length: 2\r\n\r\nhi",
                f"POST /b HTTP/1.1\r\n{head}Transfer-Encoding: Chunked\r\nContent-Length: 9\r\n\r\n2;x=y\r\nhi\r\n00A \r\n0123456789\r\n0\r\nX-T: 1\r\n\r\n",
                f"PUT /d HTTP/1.1\r\n{head}Connection: TE, keep-alive\r\nExpect: 100-continue\r\nContent-Length: 0\r\n\r\n",
                f"DELETE /c HTTP/1.1\r\n{head}Content-Length: 2\r\n\r\nhi"):
        t.sendall(ask.encode("latin-1"))
        said = t.recv(4096).removeprefix(b"HTTP/1.1 100 Continue\r\n\r\n") or t.recv(4096)
        assert said.startswith((b"HTTP/1.1 200", b"HTTP/1.1 501")), ask
        assert (b"Connection: close" in said) is ask.startswith("DELETE")
    svc.close()
    assert [(m, p, b) for m, p, _a, b in kept] == [("GET", "/\u00c3\u00a9?a=1", b""), ("POST", "/a", b"hi"), ("POST", "/b", b"hi0123456789"), ("PUT", "/d", b"")]
    assert {a for _m, _p, a, _b in kept} == {"Bot real-bot-token-0123456789"}
    assert intercept._framed(["GET /\u00c3\u00a0 HTTP/1.1", "A : b", "C:"]) == ([("A", "b"), ("C", "")], False, 0)


def test_a_websocket_message_takes_the_key_in_its_documented_field(gate):
    ph = gate.given["DISCORD_BOT_TOKEN"]
    t = _connect(gate, "gateway.discord.gg")
    t.sendall(b"GET /?v=10 HTTP/1.1\r\nHost: gateway.discord.gg\r\nUpgrade: websocket\r\n"
              b"Connection: Upgrade\r\nSec-WebSocket-Key: x\r\nSec-WebSocket-Version: 13\r\n"
              b"Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n")
    f = t.makefile("rb")
    assert f.readline().startswith(b"HTTP/1.1 101")
    while f.readline() not in (b"\r\n", b""):
        pass
    msg = json.dumps({"op": 2, "d": {"token": ph, "note": ph}}).encode()
    mask = os.urandom(4)
    t.sendall(bytes([0x81, 0x80 | 126]) + struct.pack("!H", len(msg)) + mask
              + bytes(b ^ mask[i % 4] for i, b in enumerate(msg)))
    assert f.read(4) == b"\x81\x02ok"
    t.close()
    assert json.loads(gate.svc.frames[-1]) == {"op": 2, "d": {"token": DISCORD, "note": ph}}
    # No compression agreed: its messages are read to put the key in.
    assert b"permessage-deflate" not in gate.svc.seen[-1]


def test_a_service_with_a_certificate_the_run_does_not_trust_is_never_sent_the_key(gate,
                                                                                    monkeypatch):
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", None)
    t = _connect(gate, "serpapi.com")
    t.sendall(f"GET /?api_key={gate.given['SERPAPI_API_KEY']} HTTP/1.1\r\n\r\n".encode())
    assert t.makefile("rb").readline() == b""
    t.close()
    assert not any(SERP.encode() in s for s in gate.svc.seen)


# ---------------------------------------------------------------------------------------
# Signed requests, key files, HTTP/2, protocols of their own, pinned trees: the real clients
# (botocore, google-auth, PyJWT, grpc, imaplib, smtplib) through the gate, as from a jail.

AWS_ID, AWS_SECRET = "AKIAEXAMPLE0123456789", "awsREALsecret/0123456789abcdefABCDEF0123"
TENCENT_ID, TENCENT_SECRET = "AKIDexample0123456789", "tcREALsecret0123456789abcdefABCD"
KLING_AK, KLING_SK = "kling-access-0123", "klingREALsecret0123456789abcdefAB"
MAIL_PW, IRC_PW = "mailREALpassword-0123456789", "ircREALnickservPW-0123456789"


def _real_rsa_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()).decode()


SA_PEM = _real_rsa_pem()
SA_JSON = json.dumps({"type": "service_account", "project_id": "p-1",
                      "private_key_id": "kid-0123456789abcdef", "private_key": SA_PEM,
                      "client_email": "bot@p-1.iam.gserviceaccount.com", "client_id": "1234",
                      "token_uri": "https://oauth2.googleapis.com/token"})


# A local TCP listener piping each connection to the gate's socket: the jail's forwarder, so a
# client that honours a proxy (https_proxy, grpc's http_proxy) reaches the gate as from a jail.
class _Forwarder:

    def __init__(self, gate_path) -> None:
        self.gate_path = str(gate_path)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        from harness.entries.intercept import _splice

        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            up = unix_client.connect(self.gate_path)
            threading.Thread(target=_splice, args=(c, up), daemon=True).start()

    def close(self):
        self.srv.close()


# An HTTPS stand-in for ``hosts`` (the test's own authority) answering each request with
# ``answer(method, path, headers, body) -> (status, headers, body)``.
class _Https:

    def __init__(self, tmp: Path, hosts, answer) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from cryptography.hazmat.primitives import serialization

        ca_key, ca_name, ca = intercept._authority()
        self.cafile = tmp / "https-ca.pem"
        self.cafile.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        ctxs = {}
        for h in hosts:
            pem = tmp / f"https-{h}.pem"
            pem.write_bytes(intercept._leaf(ca_key, ca_name, h))
            c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            c.load_cert_chain(pem)
            ctxs[h] = c
        first = next(iter(ctxs.values()))
        first.sni_callback = lambda s, n, _c: setattr(s, "context", ctxs[n]) if n in ctxs else None

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _do(self):
                n = int(self.headers.get("Content-Length") or 0) if self.path != "/unread" else 0
                body = self.rfile.read(n) if n else b""
                if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                    # (A body in HTTP chunks: decoded, as a service reads it.)
                    while size := int(self.rfile.readline().split(b";")[0] or b"0", 16):
                        body += self.rfile.read(size)
                        self.rfile.readline()
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                status, heads, out = answer(self.command, self.path, self.headers, body)
                self.send_response(status)
                for k, v in heads.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = _do

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.socket = first.wrap_socket(winsock_unix.tls_ready(self.srv.socket), server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


# The gate for accounts ``saved`` (the person's), its way out piping every connection to
# ``port`` here, its TLS client trusting ``cafile``; and a forwarder to it.
@pytest.fixture
def make_gate(tmp_path, monkeypatch):
    made = []

    def make(accts: dict, port: int, cafile, *, files=None, manifest_accounts=None):
        got = json.loads(json.dumps(accts))
        monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(got)))
        if files is not None:
            monkeypatch.setattr(accounts, "files_for", lambda m: dict(files))
        out = _WayOut(tmp_path, port)
        monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(cafile))
        kp = intercept.plan(_manifest("p", manifest_accounts or list(accts)), None)
        g = intercept.KeyGate(out.path, kp.swaps, parent=tmp_path)
        (tmp_path / "gate-ca.pem").write_bytes(g.ca_pem)
        fwd = _Forwarder(g.path)
        made.append((g, out, fwd))
        return SimpleNamespace(gate=g, out=out, fwd=fwd, plan=kp, given=kp.given["p"],
                               ca=str(tmp_path / "gate-ca.pem"))

    yield make
    for g, out, fwd in made:
        fwd.close()
        g.close()
        out.close()


def test_an_aws_sigv4_request_is_signed_again_with_the_real_secret(tmp_path, make_gate,
                                                                   monkeypatch):
    import datetime as dt

    import botocore.auth
    import botocore.awsrequest
    import botocore.credentials

    host = "runtime.sagemaker.eu-west-1.amazonaws.com"
    got = {}

    def answer(method, path, headers, body):
        got.update(method=method, path=path, headers=dict(headers.items()), body=body)
        return 200, {}, b"{}"

    svc = _Https(tmp_path, [host], answer)
    try:
        g = make_gate({"aws-sagemaker": {"AWS_ACCESS_KEY_ID": AWS_ID,
                                         "AWS_SECRET_ACCESS_KEY": AWS_SECRET}},
                      svc.port, svc.cafile)
        ph = g.given["AWS_SECRET_ACCESS_KEY"]
        assert g.given["AWS_ACCESS_KEY_ID"] == AWS_ID and ph != AWS_SECRET
        frozen = dt.datetime(2026, 11, 26, 12, 0, 0, tzinfo=dt.UTC)
        monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda: frozen)
        url = f"https://{host}/endpoints/my-endpoint/invocations"
        body = b'{"inputs": "hi"}'

        def signed(secret):
            req = botocore.awsrequest.AWSRequest("POST", url, data=body,
                                                 headers={"Content-Type": "application/json"})
            botocore.auth.SigV4Auth(botocore.credentials.Credentials(AWS_ID, secret),
                                    "sagemaker", "eu-west-1").add_auth(req)
            return req

        jail = signed(ph)                       # as the jail there signs it
        t = _connect(g, host)
        heads = "".join(f"{k}: {v}\r\n" for k, v in jail.headers.items())
        t.sendall(f"POST /endpoints/my-endpoint/invocations HTTP/1.1\r\nHost: {host}\r\n"
                  f"{heads}Content-Length: {len(body)}\r\n\r\n".encode() + body)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    # What AWS receives is exactly botocore's own signature with the real secret.
    assert got["headers"]["Authorization"] == signed(AWS_SECRET).headers["Authorization"]
    assert ph not in json.dumps(got["headers"]) and got["body"] == body


def test_a_request_the_jail_did_not_sign_is_not_signed_here(tmp_path, make_gate):
    host = "runtime.sagemaker.eu-west-1.amazonaws.com"
    got = {}
    svc = _Https(tmp_path, [host], lambda m, p, h, b: (got.update(h=dict(h.items())) or
                                                       (403, {}, b"no")))
    try:
        g = make_gate({"aws-sagemaker": {"AWS_ACCESS_KEY_ID": AWS_ID,
                                         "AWS_SECRET_ACCESS_KEY": AWS_SECRET}},
                      svc.port, svc.cafile)
        forged = ("AWS4-HMAC-SHA256 Credential=" + AWS_ID + "/20261126/eu-west-1/sagemaker/"
                  "aws4_request, SignedHeaders=host;x-amz-date, Signature=" + "0" * 64)
        t = _connect(g, host)
        t.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nX-Amz-Date: 20261126T120000Z\r\n"
                  f"Authorization: {forged}\r\n\r\n".encode())
        t.makefile("rb").readline()
        t.close()
    finally:
        svc.close()
    assert got["h"]["Authorization"] == forged


# A request signed for a service that makes credentials (AWS STS, IAM; Tencent Cloud STS, CAM),
# or signed over a host other than the one the connection is to, is never signed again: the
# jail would be given keys no placeholder stands for. A host that makes credentials is never
# stood in for at all.
def test_a_signature_is_made_again_only_for_its_own_host_and_never_to_make_keys():
    from harness.entries import key_sign

    def sigv4(service, host, signed_host):
        ph = "awsPHsecret/0123456789abcdefABCDEF01234"
        s = intercept.Swap(placeholder=ph, value=AWS_SECRET, account="aws-sagemaker",
                           variables=("AWS_SECRET_ACCESS_KEY",),
                           service=intercept.SERVICES["aws-sagemaker"])
        scope = [AWS_ID, "20261128", "us-east-1", service, "aws4_request"]
        target = "/?Action=GetSessionToken&Version=2011-06-15"
        heads = [("Host", signed_host), ("X-Amz-Date", "20261128T000000Z")]
        sig = key_sign._sigv4_signature(ph, scope, ["host", "x-amz-date"], "GET", target,
                                        heads, b"")
        auth = (f"AWS4-HMAC-SHA256 Credential={'/'.join(scope)}, "
                f"SignedHeaders=host;x-amz-date, Signature={sig}")
        used = []
        key_sign.resign([s], "GET", target, target, heads + [("Authorization", auth)],
                        heads + [("Authorization", auth)], b"", b"", used, host=host)
        return used

    def tc3(service, host):
        ph = "tcPHsecret0123456789abcdefABCDEFGH"
        s = intercept.Swap(placeholder=ph, value=TENCENT_SECRET, account="hunyuan3d",
                           variables=("TENCENTCLOUD_SECRET_KEY",),
                           service=intercept.SERVICES["hunyuan3d"])
        heads = [("Host", host), ("X-TC-Timestamp", "1764158400")]
        scope = ["AKIDexample", "2025-11-26", service, "tc3_request"]
        sig = key_sign._tc3_signature(ph, scope, ["host"], "POST", "/", heads, b"{}")
        auth = (f"TC3-HMAC-SHA256 Credential={'/'.join(scope)}, SignedHeaders=host, "
                f"Signature={sig}")
        used = []
        key_sign.resign([s], "POST", "/", "/", heads + [("Authorization", auth)],
                        heads + [("Authorization", auth)], b"{}", b"{}", used, host=host)
        return used

    rt = "runtime.sagemaker.us-east-1.amazonaws.com"
    assert sigv4("sagemaker", rt, rt) == [("aws-sagemaker", "signature")]
    assert sigv4("sagemaker", rt, rt + ":443") == [("aws-sagemaker", "signature")]
    assert sigv4("sts", "sts.amazonaws.com", "sts.amazonaws.com") == []
    assert sigv4("iam", "iam.amazonaws.com", "iam.amazonaws.com") == []
    assert sigv4("sts", rt, rt) == []
    # (Signed over another host than the one it goes to.)
    assert sigv4("sagemaker", rt, "runtime.sagemaker.eu-west-1.amazonaws.com") == []
    assert tc3("ai3d", "ai3d.tencentcloudapi.com") == [("hunyuan3d", "signature")]
    assert tc3("sts", "sts.tencentcloudapi.com") == []
    assert tc3("cam", "cam.tencentcloudapi.com") == []
    gate = SimpleNamespace(swaps=[intercept.Swap(
        placeholder="x", value="y", account="google-service-account", variables=(),
        service=intercept.SERVICES["google-service-account"])])
    on = intercept.KeyGate._on
    assert on(gate, "analyticsdata.googleapis.com")
    for host in ("iam.googleapis.com", "iamcredentials.googleapis.com", "sts.googleapis.com"):
        assert on(gate, host) == [], host


# Signed as Blender MCP's add-on signs Hunyuan3D's requests (addon.py's TC3-HMAC-SHA256, its
# canonical x-tc-action in lower case): what Tencent receives is the same signature made with the
# real SecretKey.
def _tencent_headers(secret: str, body: bytes, host: str) -> dict:
    import hashlib
    import hmac

    service, date, timestamp, action = "ai3d", "2025-11-26", 1764158400, "SubmitHunyuanTo3DJob"
    ct = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = ("POST\n/\n\n" + canonical_headers + "\n" + signed_headers + "\n"
                         + hashlib.sha256(body).hexdigest())
    scope = f"{date}/{service}/tc3_request"
    to_sign = ("TC3-HMAC-SHA256\n" + str(timestamp) + "\n" + scope + "\n"
               + hashlib.sha256(canonical_request.encode()).hexdigest())

    def sign(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k = sign(sign(sign(("TC3" + secret).encode(), date), service), "tc3_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": (f"TC3-HMAC-SHA256 Credential={TENCENT_ID}/{scope}, "
                              f"SignedHeaders={signed_headers}, Signature={sig}"),
            "Content-Type": ct, "Host": host, "X-TC-Action": action,
            "X-TC-Timestamp": str(timestamp), "X-TC-Version": "2025-05-13",
            "X-TC-Region": "ap-guangzhou"}


def test_a_tencent_tc3_request_is_signed_again(tmp_path, make_gate):
    host = "ai3d.tencentcloudapi.com"
    got = {}
    svc = _Https(tmp_path, [host], lambda m, p, h, b: (got.update(h=dict(h.items()), b=b) or
                                                       (200, {}, b"{}")))
    try:
        g = make_gate({"hunyuan3d": {"TENCENTCLOUD_SECRET_ID": TENCENT_ID,
                                     "TENCENTCLOUD_SECRET_KEY": TENCENT_SECRET}},
                      svc.port, svc.cafile)
        ph = g.given["TENCENTCLOUD_SECRET_KEY"]
        body = json.dumps({"Prompt": "a cat"}).encode()
        heads = _tencent_headers(ph, body, host)
        t = _connect(g, host)
        t.sendall(b"POST / HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in heads.items())
                  .encode() + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    assert got["h"]["Authorization"] == _tencent_headers(TENCENT_SECRET, body,
                                                         host)["Authorization"]


def test_an_hs256_jwt_made_with_the_placeholder_is_made_again_with_the_key(tmp_path, make_gate):
    import time

    import jwt

    host = "api-singapore.klingai.com"
    got = {}
    svc = _Https(tmp_path, [host], lambda m, p, h, b: (got.update(h=dict(h.items())) or
                                                       (200, {}, b"{}")))
    try:
        g = make_gate({"kling": {"KLING_ACCESS_KEY": KLING_AK, "KLING_SECRET_KEY": KLING_SK}},
                      svc.port, svc.cafile)
        token = jwt.encode({"iss": KLING_AK, "exp": int(time.time()) + 1800,
                            "nbf": int(time.time()) - 5}, g.given["KLING_SECRET_KEY"],
                           algorithm="HS256", headers={"typ": "JWT"})
        t = _connect(g, host)
        t.sendall(f"GET /v1/images/generations HTTP/1.1\r\nHost: {host}\r\n"
                  f"Authorization: Bearer {token}\r\n\r\n".encode())
        t.makefile("rb").readline()
        t.close()
    finally:
        svc.close()
    sent = got["h"]["Authorization"].removeprefix("Bearer ")
    assert jwt.decode(sent, KLING_SK, algorithms=["HS256"])["iss"] == KLING_AK


# A Google service account's key file, through google-auth itself: its jail there holds a key
# file of the same shape with a private key made for the run; its JWT-bearer grant reaches
# oauth2.googleapis.com signed with the real key.
def test_a_service_account_key_file_is_stood_in_for_and_its_grant_signed_again(
        tmp_path, make_gate, monkeypatch):
    import jwt
    from cryptography.hazmat.primitives import serialization
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    got = {}

    def answer(method, path, headers, body):
        from urllib.parse import parse_qs

        got["assertion"] = parse_qs(body.decode())["assertion"][0]
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"access_token": "ya29.test", "expires_in": 3600, "token_type": "Bearer"}).encode()

    svc = _Https(tmp_path, ["oauth2.googleapis.com"], answer)
    try:
        g = make_gate({"google-service-account": {"GOOGLE_APPLICATION_CREDENTIALS": SA_JSON,
                                                  "GA4_PROPERTY_ID": "123"}},
                      svc.port, svc.cafile)
        assert g.given["GA4_PROPERTY_ID"] == "123"
        stand_in = g.plan.replacing()[SA_JSON]
        doc = json.loads(stand_in)
        # The same shape: its key a private key made for the run, everything else as it is.
        assert doc["private_key"] != json.loads(SA_JSON)["private_key"]
        assert "PRIVATE KEY" in doc["private_key"]
        assert {k: v for k, v in doc.items() if k != "private_key"} == \
            {k: v for k, v in json.loads(SA_JSON).items() if k != "private_key"}
        assert SA_PEM not in stand_in
        (tmp_path / "sa.json").write_text(stand_in, encoding="utf-8")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{g.fwd.port}")
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", g.ca)
        creds = service_account.Credentials.from_service_account_file(
            str(tmp_path / "sa.json"), scopes=["https://www.googleapis.com/auth/analytics"])
        creds.refresh(Request())
    finally:
        svc.close()
    assert creds.token == "ya29.test"
    real_pub = serialization.load_pem_private_key(SA_PEM.encode(), None).public_key()
    claims = jwt.decode(got["assertion"], real_pub, algorithms=["RS256"],
                        audience="https://oauth2.googleapis.com/token")
    assert claims["iss"] == "bot@p-1.iam.gserviceaccount.com"


def test_a_json_valued_key_is_stood_in_for_member_by_member(saved, monkeypatch):
    ctx = json.dumps({"auth_token": "dnxREALtoken0123456789abcdef", "auth_token_type": "Bearer"})
    monkeypatch.setattr(accounts, "_read", lambda: {"dnanexus": {"DX_SECURITY_CONTEXT": ctx}})
    kp = intercept.plan(_manifest("p", ["dnanexus"]), None)
    given = json.loads(kp.given["p"]["DX_SECURITY_CONTEXT"])
    assert given["auth_token_type"] == "Bearer"
    assert given["auth_token"] != "dnxREALtoken0123456789abcdef"
    (swap,) = kp.swaps
    assert swap.value == "dnxREALtoken0123456789abcdef" and swap.placeholder == given["auth_token"]


# gRPC (HTTP/2) through the gate: a real grpc client and server, the key in its metadata.
def test_a_grpc_call_takes_its_key_in_its_metadata_over_http2(tmp_path, make_gate):
    from concurrent import futures

    import grpc
    from cryptography.hazmat.primitives import serialization

    host = "gdmscience.googleapis.com"
    ca_key, ca_name, ca = intercept._authority()
    cafile = tmp_path / "grpc-ca.pem"
    cafile.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    pem = intercept._leaf(ca_key, ca_name, host)
    seen = []

    def echo(request, context):
        seen.append(dict(context.invocation_metadata()))
        return request[::-1]

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    server.add_generic_rpc_handlers([grpc.method_handlers_generic_handler(
        "t.Echo", {"Call": grpc.unary_unary_rpc_method_handler(echo)})])
    key_pem = pem[pem.index(b"-----BEGIN PRIVATE KEY"):]
    cert_pem = pem[:pem.index(b"-----BEGIN PRIVATE KEY")]
    port = server.add_secure_port("127.0.0.1:0", grpc.ssl_server_credentials([(key_pem,
                                                                              cert_pem)]))
    server.start()
    try:
        g = make_gate({"alphagenome": {"ALPHAGENOME_API_KEY": "agREALkey0123456789abcdefABCD"}},
                      port, cafile)
        ph = g.given["ALPHAGENOME_API_KEY"]
        creds = grpc.ssl_channel_credentials(Path(g.ca).read_bytes())
        with grpc.secure_channel(f"{host}:443", creds, options=[
                ("grpc.http_proxy", f"http://127.0.0.1:{g.fwd.port}"),
                ("grpc.enable_http_proxy", 1)]) as ch:
            call = ch.unary_unary("/t.Echo/Call")
            out = call(b"abc", metadata=[("x-goog-api-key", ph), ("x-note", ph)], timeout=20)
            out2 = call(b"xyz", metadata=[("x-goog-api-key", ph)], timeout=20)
    finally:
        server.stop(0)
    assert out == b"cba" and out2 == b"zyx"
    assert seen[0]["x-goog-api-key"] == "agREALkey0123456789abcdefABCD"
    assert seen[0]["x-note"] == ph
    rec = _last_record(g.gate, host)
    assert rec["path"] == "/t.Echo/Call" and rec["status"] == 200


# ---- protocols of their own

class _LineServer:
    # A TLS server on loopback (the test's authority, for ``host``) that runs ``script(f, w)``
    # for each connection: f reads lines, w writes them; what it read is in ``lines``.

    def __init__(self, tmp: Path, host: str, script, tls_first: bool = True) -> None:
        from cryptography.hazmat.primitives import serialization

        ca_key, ca_name, ca = intercept._authority()
        self.cafile = tmp / f"{host}-ca.pem"
        self.cafile.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        pem = tmp / f"{host}-leaf.pem"
        pem.write_bytes(intercept._leaf(ca_key, ca_name, host))
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(pem)
        self.script, self.tls_first, self.lines = script, tls_first, []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            s = self.ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True) if self.tls_first else c
            f = s.makefile("rb")

            def read():
                line = f.readline().decode().rstrip("\r\n")
                self.lines.append(line)
                return line

            self.script(read, lambda text: s.sendall((text + "\r\n").encode()))
        except (OSError, ssl.SSLError):
            pass

    def close(self):
        self.srv.close()


# A connection to ``host``:``port`` through the gate, as the jail's client makes it (CONNECT,
# then TLS trusting the run's authority).
def _wire_socket(g, host: str, port: int, tls: bool = True):
    s = unix_client.connect(str(g.gate.path))
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    got = b""
    while b"\r\n\r\n" not in got:
        got += s.recv(1)
    assert got.startswith(b"HTTP/1.1 200"), got
    return ssl.create_default_context(cafile=g.ca).wrap_socket(winsock_unix.tls_ready(s), server_hostname=host) \
        if tls else s


def test_imap_login_and_smtp_auth_take_the_mail_password_here(tmp_path, make_gate):
    import imaplib
    import smtplib

    def imap(read, write):
        write("* OK IMAP4rev1 ready")
        while True:
            tag, _, rest = read().partition(" ")
            if rest.upper().startswith("LOGIN"):
                write(f"{tag} OK LOGIN completed")
            elif rest.upper().startswith("LOGOUT"):
                write("* BYE")
                write(f"{tag} OK LOGOUT")
                return
            else:
                write("* CAPABILITY IMAP4rev1 AUTH=PLAIN")
                write(f"{tag} OK done")

    def smtp(read, write):
        write("220 mail ready")
        while True:
            line = read().upper()
            if line.startswith("EHLO"):
                write("250-mail")
                write("250 AUTH PLAIN LOGIN")
            elif line.startswith("AUTH PLAIN"):
                # (Refused: its client falls back to AUTH LOGIN, still given the password.)
                write("535 no PLAIN here")
            elif line.startswith("AUTH LOGIN"):
                if len(line.split()) < 3:
                    write("334 VXNlcm5hbWU6")
                    read()
                write("334 UGFzc3dvcmQ6")
                read()
                write("235 ok")
            elif line.startswith("QUIT"):
                write("221 bye")
                return
            else:
                write("250 ok")

    im = _LineServer(tmp_path, "imap.mail.example", imap)
    sm = _LineServer(tmp_path, "smtp.mail.example", smtp)
    try:
        acct = {"hermes-email": {"EMAIL_ADDRESS": "me@mail.example", "EMAIL_PASSWORD": MAIL_PW,
                                 "EMAIL_IMAP_HOST": "imap.mail.example",
                                 "EMAIL_SMTP_HOST": "smtp.mail.example",
                                 "EMAIL_SMTP_PORT": "465"}}
        g = make_gate(acct, im.port, im.cafile)
        ph = g.given["EMAIL_PASSWORD"]
        sock = _wire_socket(g, "imap.mail.example", 993)

        class Imap(imaplib.IMAP4):
            def _create_socket(self, timeout):
                return sock

        c = Imap("imap.mail.example", 993)
        assert c.login("me@mail.example", ph)[0] == "OK"
        c.logout()
        g.out.port = sm.port
        intercept.KeyGate.UPSTREAM_CAFILE = str(sm.cafile)
        ssock = _wire_socket(g, "smtp.mail.example", 465)

        class Smtp(smtplib.SMTP):
            def _get_socket(self, host, port, timeout):
                return ssock

        s = Smtp("smtp.mail.example", 465)
        s.ehlo()
        s.login("me@mail.example", ph)            # AUTH LOGIN here (smtplib's choice)
        s.quit()
    finally:
        im.close()
        sm.close()
    assert any(ln.split(" ", 1)[1] == f'LOGIN me@mail.example "{MAIL_PW}"' for ln in im.lines
               if " LOGIN " in ln), im.lines
    assert ph not in "\n".join(im.lines)
    plain = next(x for x in sm.lines if x.upper().startswith("AUTH PLAIN"))
    assert base64.b64decode(plain.split()[2]).decode() == f"\0me@mail.example\0{MAIL_PW}"
    at = next(i for i, x in enumerate(sm.lines) if x.upper().startswith("AUTH LOGIN"))
    sent = [base64.b64decode(x).decode() for x in sm.lines[at + 1:at + 2]]
    assert MAIL_PW in sent and ph not in sent, sm.lines


def test_irc_pass_sasl_and_nickserv_take_their_passwords_here(tmp_path, make_gate):
    def irc(read, write):
        for _ in range(5):
            line = read()
            if line.startswith("QUIT"):
                return
        write(":srv NOTICE * :done")

    srv = _LineServer(tmp_path, "irc.example.net", irc)
    try:
        g = make_gate({"hermes-irc": {"IRC_SERVER": "irc.example.net", "IRC_PORT": "6697",
                                      "IRC_CHANNEL": "#chan", "IRC_NICKNAME": "bot",
                                      "IRC_SERVER_PASSWORD": "srvREALpass0123456789",
                                      "IRC_NICKSERV_PASSWORD": IRC_PW}}, srv.port, srv.cafile)
        ph_srv, ph_ns = g.given["IRC_SERVER_PASSWORD"], g.given["IRC_NICKSERV_PASSWORD"]
        t = _wire_socket(g, "irc.example.net", 6697)
        plain = base64.b64encode(f"bot\0bot\0{ph_ns}".encode()).decode()
        for line in (f"PASS {ph_srv}", "NICK bot", f"AUTHENTICATE {plain}",
                     f"PRIVMSG NickServ :IDENTIFY {ph_ns}", f"PRIVMSG #chan :{ph_ns}"):
            t.sendall((line + "\r\n").encode())
        t.makefile("rb").readline()
        t.close()
    finally:
        srv.close()
    got = srv.lines
    assert got[0] == "PASS srvREALpass0123456789"
    assert base64.b64decode(got[2].split(" ")[1]).decode() == f"bot\0bot\0{IRC_PW}"
    assert got[3] == f"PRIVMSG NickServ :IDENTIFY {IRC_PW}"
    # A message to a channel is never given the password.
    assert got[4] == f"PRIVMSG #chan :{ph_ns}"


# IRC lines whose password parameter is not exactly the placeholder are not given the password,
# and a CR or NUL inside a line (where many servers end a line, so the jail could send the
# password on in a message of its own) ends the connection.
def test_irc_gives_the_password_only_as_the_password_parameter(tmp_path, make_gate):
    done = threading.Event()

    def irc(read, write):
        while read():
            pass
        done.set()

    srv = _LineServer(tmp_path, "irc.example.net", irc)
    try:
        g = make_gate({"hermes-irc": {"IRC_SERVER": "irc.example.net", "IRC_PORT": "6697",
                                      "IRC_CHANNEL": "#chan", "IRC_NICKNAME": "bot",
                                      "IRC_SERVER_PASSWORD": "srvREALpass0123456789",
                                      "IRC_NICKSERV_PASSWORD": IRC_PW}}, srv.port, srv.cafile)
        ph_srv, ph_ns = g.given["IRC_SERVER_PASSWORD"], g.given["IRC_NICKSERV_PASSWORD"]
        t = _wire_socket(g, "irc.example.net", 6697)
        for line in (f"PASS :{ph_srv}", f"PRIVMSG NickServ :IDENTIFY {ph_ns} x",
                     f"NS IDENTIFY bot {ph_ns}", f"PASS x\rPRIVMSG #chan :{ph_srv}",
                     f"PRIVMSG NickServ :IDENTIFY x\0PRIVMSG #chan :{ph_ns}", "NICK after"):
            t.sendall((line + "\r\n").encode())
        assert done.wait(10)
        t.close()
    finally:
        srv.close()
    got = srv.lines
    assert got[:3] == ["PASS :srvREALpass0123456789", f"PRIVMSG NickServ :IDENTIFY {ph_ns} x",
                       f"NS IDENTIFY bot {IRC_PW}"], got
    assert not any(x for x in got[3:]), got
    assert "srvREALpass0123456789" not in "\n".join(got[1:])


# An IMAP server that answers each LOGIN OK (and anything else OK).
def _imap_ok(read, write):
    write("* OK IMAP4rev1 ready")
    while True:
        line = read()
        if not line:
            return
        write(f"{line.partition(' ')[0]} OK done")


MAIL_ACCT = {"hermes-email": {"EMAIL_ADDRESS": "me@mail.example", "EMAIL_PASSWORD": MAIL_PW,
                              "EMAIL_IMAP_HOST": "imap.mail.example",
                              "EMAIL_SMTP_HOST": "smtp.mail.example"}}


# Logs in as ``ph`` on a connection asked for by ``connect`` (TLS when ``tls``, for
# imap.mail.example) and returns the server's answer to it.
def _imap_login(g, connect: bytes, ph: str, tls: bool) -> bytes:
    s = unix_client.connect(str(g.gate.path))
    s.sendall(connect)
    got = b""
    while b"\r\n\r\n" not in got:
        got += s.recv(1)
    assert got.startswith(b"HTTP/1.1 200"), got
    if tls:
        s = ssl.create_default_context(cafile=g.ca).wrap_socket(winsock_unix.tls_ready(s), server_hostname="imap.mail.example")
    f = s.makefile("rb")
    f.readline()
    s.sendall(f"a1 LOGIN me@mail.example {ph}\r\n".encode())
    answer = f.readline()
    s.close()
    return answer


# A bare address the jail itself names as the account's IMAP host (X-Haskap-Name) is not taken
# as it: only an address the jail looked the name up as here (RESOLVE) is.
def test_a_wire_password_goes_only_to_an_address_looked_up_here(tmp_path, make_gate):
    srv = _LineServer(tmp_path, "imap.mail.example", _imap_ok)
    try:
        g = make_gate(MAIL_ACCT, srv.port, srv.cafile)
        ph = g.given["EMAIL_PASSWORD"]
        named = (b"CONNECT 203.0.113.9:993 HTTP/1.1\r\n"
                 b"X-Haskap-Name: imap.mail.example\r\n\r\n")
        # (Not stood in for: the jail's TLS reaches the server itself, which refuses it.)
        with pytest.raises((OSError, ssl.SSLError)):
            _imap_login(g, named, ph, tls=True)
        assert MAIL_PW not in "\n".join(srv.lines)
        g.gate._named["203.0.113.9"] = "imap.mail.example"
        assert _imap_login(g, b"CONNECT 203.0.113.9:993 HTTP/1.1\r\n\r\n", ph, tls=True) \
            .startswith(b"a1 OK")
    finally:
        srv.close()
    assert f"a1 LOGIN me@mail.example {MAIL_PW}" in srv.lines, srv.lines


# Plain IMAP (143 without STARTTLS) is never given the password: whoever answers there could be
# anyone.
def test_plain_imap_without_starttls_is_not_given_the_password(tmp_path, make_gate):
    srv = _LineServer(tmp_path, "imap.mail.example", _imap_ok, tls_first=False)
    try:
        g = make_gate(MAIL_ACCT, srv.port, srv.cafile)
        ph = g.given["EMAIL_PASSWORD"]
        _imap_login(g, b"CONNECT imap.mail.example:143 HTTP/1.1\r\n\r\n", ph, tls=False)
    finally:
        srv.close()
    assert f"a1 LOGIN me@mail.example {ph}" in srv.lines, srv.lines
    assert MAIL_PW not in "\n".join(srv.lines)
    (rec,) = [r for r in g.gate.records if r["control"] == "wire_withheld"]
    assert rec["accounts"] == ["hermes-email"] and rec["method"] == "IMAP"
    assert "STARTTLS" in rec["problem"] and ph not in json.dumps(rec)


# A MySQL server's login, as the gate's client sees it, on each connection made to it: its
# handshake (offering TLS with a certificate for db.example.org, its authority's file
# ``tmp``/db-ca.pem, when ``tmp`` is given; else no TLS), then ``after(read, send)`` given the
# gate's login; what the gate sent is in ``got``, and each connection's TLS taken in ``tls``.
def _mysql_server(after, tmp=None):
    got, tls = [], []
    srv = socket.create_server(("127.0.0.1", 0))
    ctx = None
    if tmp is not None:
        from cryptography.hazmat.primitives import serialization

        ca_key, ca_name, ca = intercept._authority()
        (tmp / "db-ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        (tmp / "db-leaf.pem").write_bytes(intercept._leaf(ca_key, ca_name, "db.example.org"))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp / "db-leaf.pem")

    def one(c):
        conn = [c, None, False]

        def pkt(seq, payload):
            n = len(payload)
            conn[0].sendall(bytes([n & 255, n >> 8 & 255, n >> 16 & 255, seq]) + payload)

        # (Exactly ``n`` bytes, none read ahead: the TLS that follows an SSL request at once is
        # the TLS socket's to read.)
        def exact(n):
            out = b""
            while len(out) < n:
                got = conn[0].recv(n - len(out))
                if not got:
                    return out
                out += got
            return out

        def read():
            h = exact(4)
            seq, body = h[3], exact(h[0] | h[1] << 8 | h[2] << 16)
            if ctx is not None and not conn[2] and len(body) == 32:     # its SSLRequest
                conn[2] = True
                conn[0] = ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
                tls.append(True)
                return read()
            got.append(body)
            return seq

        caps = 0x0200 | 0x8000 | 0x80000 | (0x800 if ctx is not None else 0)
        salt = b"A" * 20
        pkt(0, b"\x0a8.0.0\0" + struct.pack("<I", 1) + salt[:8] + b"\0"
            + struct.pack("<H", caps & 0xFFFF) + b"\x21\x02\x00" + struct.pack("<H", caps >> 16)
            + bytes([21]) + bytes(10) + salt[8:] + b"\0" + b"caching_sha2_password\0")
        with contextlib.suppress(OSError, IndexError, ssl.SSLError):
            after(read, pkt)
        c.close()

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()

    threading.Thread(target=run, daemon=True).start()
    return srv, got, tls


# Returns: The gate's answer to the jail's client logging in to MySQL (no TLS) with ``ph``.
def _mysql_login(g, ph: str) -> bytes:
    from harness.entries import key_wire

    s = unix_client.connect(str(g.gate.path))
    s.sendall(b"CONNECT db.example.org:3306 HTTP/1.1\r\n\r\n")
    head = b""
    while b"\r\n\r\n" not in head:
        head += s.recv(1)
    f = s.makefile("rb")

    def read():
        h = f.read(4)
        return f.read(h[0] | h[1] << 8 | h[2] << 16)

    hs = read()
    i = hs.index(b"\0", 1) + 5
    mine = hs[i:i + 8] + hs[i + 27:i + 39]
    auth = key_wire._native(ph, mine)
    caps = 0x0200 | 0x8000 | 0x80000
    login = (struct.pack("<I", caps) + struct.pack("<I", 1 << 24) + b"\x21" + bytes(23)
             + b"me\0" + bytes([len(auth)]) + auth + b"mysql_native_password\0")
    s.sendall(bytes([len(login), 0, 0, 1]) + login)
    answer = read()
    s.close()
    return answer


# A MySQL server reached without TLS checked for its name is never sent the password in clear
# (mysql_clear_password) nor by caching_sha2_password's full authentication (its RSA key read
# where anyone between could give their own); the jail's client is refused.
@pytest.mark.parametrize("step", ["clear", "full"])
def test_mysql_without_checked_tls_is_never_sent_the_password(tmp_path, make_gate, step):
    pw = "mysqlREALpassword0123456789abcdef"

    def after(read, send):
        seq = read()
        if step == "clear":
            send(seq + 1, b"\xfemysql_clear_password\0")
        else:
            send(seq + 1, b"\x01\x04")
        seq = read()
        send(seq + 1, b"\x00\x00\x00\x02\x00\x00\x00")

    srv, got, _tls = _mysql_server(after)
    try:
        g = make_gate({"mysql": {"MYSQL_HOST": "db.example.org", "MYSQL_USER": "me",
                                 "MYSQL_PWD": pw}}, srv.getsockname()[1], tmp_path / "none.pem")
        answer = _mysql_login(g, g.given["MYSQL_PWD"])
    finally:
        srv.close()
    assert answer[:1] == b"\xff" and b"TLS" in answer, answer
    # Said in the run's records, in words: not only "access denied".
    (rec,) = [r for r in g.gate.records if r["control"] == "wire_withheld"]
    assert rec["accounts"] == ["mysql"] and rec["method"] == "MYSQL"
    assert "TLS" in rec["problem"] and pw not in json.dumps(rec)
    assert len(got) == 1 and pw.encode() not in got[0], got


# A server that takes TLS is reached over TLS checked for its name even when the jail's client
# asked for none (its side is a local socket), so a first caching_sha2_password login (full
# authentication) or a mysql_clear_password server is given the password over it. One whose
# certificate cannot be checked (MySQL 8's own, self-signed) is reached again over TLS
# unchecked: given a scramble of the password (caching_sha2_password's fast authentication),
# never the password itself (its full authentication refused, and said).
@pytest.mark.parametrize("step", ["clear", "full", "untrusted-fast", "untrusted-full"])
def test_mysql_is_reached_over_checked_tls_whatever_the_jail_asked(tmp_path, make_gate, step):
    pw = "mysqlREALpassword0123456789abcdef"

    def after(read, send):
        seq = read()
        if step == "untrusted-fast":
            send(seq + 1, b"\x01\x03")
            return send(seq + 2, b"\x00\x00\x00\x02\x00\x00\x00")
        send(seq + 1, b"\xfemysql_clear_password\0" if step == "clear" else b"\x01\x04")
        seq = read()
        send(seq + 1, b"\x00\x00\x00\x02\x00\x00\x00")

    srv, got, tls = _mysql_server(after, tmp_path)
    untrusted = step.startswith("untrusted")
    # (Untrusted: the gate's TLS client trusting only the run's own authority, not the server's.)
    try:
        g = make_gate({"mysql": {"MYSQL_HOST": "db.example.org", "MYSQL_USER": "me",
                                 "MYSQL_PWD": pw}}, srv.getsockname()[1],
                      tmp_path / ("gate-ca.pem" if untrusted else "db-ca.pem"))
        answer = _mysql_login(g, g.given["MYSQL_PWD"])
    finally:
        srv.close()
    withheld = [r for r in g.gate.records if r["control"] == "wire_withheld"]
    assert all(pw.encode() not in x for x in got[1:] if untrusted), got
    if step == "untrusted-full":
        assert answer[:1] == b"\xff" and b"certificate" in answer, answer
        assert len(got) == 1 and len(tls) == 1 and len(g.out.connects) == 2
        (rec,) = withheld
        assert "full authentication" in rec["problem"] and "certificate" in rec["problem"]
        assert pw not in json.dumps(rec)
        return
    assert answer[:1] == b"\x00", answer
    assert not withheld
    if step == "untrusted-fast":
        # The scramble only, over the second connection's TLS (the first's certificate refused).
        assert len(tls) == 1 and len(g.out.connects) == 2
        assert len(got) == 1 and pw.encode() not in got[0]
        return
    assert tls and len(got) == 2 and got[1].rstrip(b"\0") == pw.encode(), got


# A PostgreSQL server, as the gate's client sees it, on each connection made to it: TLS taken
# (with a certificate for db.example.org, its authority's file ``tmp``/db-ca.pem) when ``tmp``
# is given, else refused ('N'); then its startup message, the authentication request ``sub``
# (3 clear, 5 MD5, 10 SASL), the gate's answer kept in ``got``, then AuthenticationOk (SCRAM
# not checked through: its first message is all that is kept). Each connection's TLS taken is
# in ``tls``.
def _pg_server(sub: int, tmp=None):
    got, tls = [], []
    srv = socket.create_server(("127.0.0.1", 0))
    ctx = None
    if tmp is not None:
        from cryptography.hazmat.primitives import serialization

        ca_key, ca_name, ca = intercept._authority()
        (tmp / "db-ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        (tmp / "db-leaf.pem").write_bytes(intercept._leaf(ca_key, ca_name, "db.example.org"))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp / "db-leaf.pem")

    def one(c):
        s, f = c, c.makefile("rb")
        n = struct.unpack("!I", f.read(4))[0]
        body = f.read(n - 4)
        if struct.unpack("!I", body[:4])[0] == 80877103:            # SSLRequest
            if ctx is None:
                s.sendall(b"N")
            else:
                s.sendall(b"S")
                s = ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
                f = s.makefile("rb")
                tls.append(True)
            n = struct.unpack("!I", f.read(4))[0]
            f.read(n - 4)
        extra = b"salt" if sub == 5 else b"SCRAM-SHA-256\0\0" if sub == 10 else b""
        s.sendall(b"R" + struct.pack("!II", 8 + len(extra), sub) + extra)
        kind = f.read(1)
        n = struct.unpack("!I", f.read(4))[0]
        got.append(kind + f.read(n - 4))
        s.sendall(b"R" + struct.pack("!II", 8, 0))

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_quiet, args=(one, c), daemon=True).start()

    threading.Thread(target=run, daemon=True).start()
    return srv, got, tls


# Runs ``fn(c)``, a connection's end of its errors kept quiet; closes ``c``.
def _quiet(fn, c):
    with contextlib.suppress(OSError, ssl.SSLError, struct.error):
        fn(c)
    c.close()


# Returns: The gate's answer (its first message's kind and body) to the jail's client logging in
#   to PostgreSQL (no TLS) as "me" with ``ph``.
def _pg_login(g, ph: str) -> bytes:
    s = unix_client.connect(str(g.gate.path))
    s.sendall(b"CONNECT db.example.org:5432 HTTP/1.1\r\n\r\n")
    head = b""
    while b"\r\n\r\n" not in head:
        head += s.recv(1)
    f = s.makefile("rb")
    start = struct.pack("!I", 196608) + b"user\0me\0\0"
    s.sendall(struct.pack("!I", len(start) + 4) + start)

    def read():
        kind = f.read(1)
        return kind + f.read(struct.unpack("!I", f.read(4))[0] - 4)

    assert read() == b"R" + struct.pack("!I", 3)
    s.sendall(b"p" + struct.pack("!I", len(ph) + 5) + ph.encode() + b"\0")
    answer = read()
    s.close()
    return answer


# With no PGSSLMODE (prefer), a server is reached over TLS checked for its name whenever it
# takes TLS, and given the password in clear or as MD5 only over that; one whose certificate
# cannot be checked (reached again over TLS unchecked), or that takes no TLS, is given SCRAM
# only: its request for the password in clear or as MD5 refused, and said. verify-full still
# gives it over checked TLS.
@pytest.mark.parametrize("case", ["clear-checked", "md5-checked", "clear-untrusted",
                                  "md5-untrusted", "clear-no-tls", "md5-no-tls",
                                  "scram-untrusted", "clear-verify-full"])
def test_postgres_without_checked_tls_is_given_scram_only(tmp_path, make_gate, case):
    pw = "pgREALpassword0123456789abcdef"
    sub = {"clear": 3, "md5": 5, "scram": 10}[case.split("-")[0]]
    untrusted, no_tls = case.endswith("untrusted"), case.endswith("no-tls")
    srv, got, tls = _pg_server(sub, None if no_tls else tmp_path)
    acct = {"PGHOST": "db.example.org", "PGUSER": "me", "PGPASSWORD": pw}
    if case.endswith("verify-full"):
        acct["PGSSLMODE"] = "verify-full"
    try:
        g = make_gate({"postgres": acct}, srv.getsockname()[1],
                      tmp_path / ("gate-ca.pem" if untrusted or no_tls else "db-ca.pem"))
        answer = _pg_login(g, g.given["PGPASSWORD"])
    finally:
        srv.close()
    withheld = [r for r in g.gate.records if r["control"] == "wire_withheld"]
    if (untrusted or no_tls) and sub != 10:
        assert answer[:1] == b"E" and b"Haskap did not log in" in answer, answer
        (rec,) = withheld
        assert rec["accounts"] == ["postgres"] and rec["method"] == "POSTGRES"
        assert ("certificate" if untrusted else "does not take TLS") in rec["problem"]
        assert pw not in json.dumps(rec) and got == []
        assert len(g.out.connects) == (2 if untrusted else 1)
        return
    assert answer == b"R" + struct.pack("!I", 0), answer
    assert not withheld
    if sub == 10:
        assert len(tls) == 1 and len(g.out.connects) == 2
        assert got[0].startswith(b"pSCRAM-SHA-256\0") and pw.encode() not in got[0], got
        return
    assert tls and len(got) == 1
    import hashlib

    md5 = b"md5" + hashlib.md5(hashlib.md5((pw + "me").encode()).hexdigest().encode()
                               + b"salt").hexdigest().encode()
    assert got[0][1:].rstrip(b"\0") == (pw.encode() if sub == 3 else md5), got


# Returns: The SHA-256 (64 hex digits) of the certificate the stand-in database servers show
#   (``tmp``/db-leaf.pem, its own certificate as DER).
def _db_sha256(tmp: Path) -> str:
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    cert = x509.load_pem_x509_certificate((tmp / "db-leaf.pem").read_bytes())
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


# A database server whose certificate cannot be checked for its name (a self-signed one, as
# MySQL 8's own) is given the password in clear, as MD5 or by caching_sha2_password's full
# authentication only when the person trusted that very certificate for the account's host and
# port by its SHA-256 fingerprint (accounts.trust_certificate): with none, the refusal says the
# fingerprint it showed and where to trust it; with another (a man in the middle's certificate,
# or one trusted for another port), it is refused, and says so.
@pytest.mark.parametrize("protocol", ["postgres", "mysql"])
@pytest.mark.parametrize("pin", ["none", "right", "wrong", "other-port", "other-account"])
def test_a_server_certificate_trusted_by_its_fingerprint_is_taken_as_checked(
        tmp_path, make_gate, protocol, pin):
    pw = "dbREALpassword0123456789abcdef"
    if protocol == "postgres":
        srv, got, _tls = _pg_server(3, tmp_path)
        port, acct = 5432, {"PGHOST": "db.example.org", "PGUSER": "me", "PGPASSWORD": pw}
    else:
        def after(read, send):
            seq = read()
            send(seq + 1, b"\x01\x04")                   # full authentication
            seq = read()
            send(seq + 1, b"\x00\x00\x00\x02\x00\x00\x00")

        srv, got, _tls = _mysql_server(after, tmp_path)
        port, acct = 3306, {"MYSQL_HOST": "db.example.org", "MYSQL_USER": "me",
                            "MYSQL_PWD": pw}
    right = _db_sha256(tmp_path)
    if pin != "none":
        acct["_tls_pin_at"] = f"db.example.org:{port + (1 if pin == 'other-port' else 0)}"
        acct["_tls_pin"] = "ab" * 32 if pin == "wrong" else right
    accts = {protocol: acct}
    if pin == "other-account":
        # Trusted by another account of the same server: not this account's password's.
        accts[protocol]["_tls_pin_at"] = ""
        other = "mysql" if protocol == "postgres" else "postgres"
        accts[other] = ({"PGHOST": "db.example.org", "PGPORT": "3306", "PGUSER": "x",
                         "PGPASSWORD": "otherREALpassword0123456789"}
                        if other == "postgres" else
                        {"MYSQL_HOST": "db.example.org", "MYSQL_TCP_PORT": "5432",
                         "MYSQL_USER": "x", "MYSQL_PWD": "otherREALpassword0123456789"})
        accts[other]["_tls_pin_at"], accts[other]["_tls_pin"] = f"db.example.org:{port}", right
    try:
        g = make_gate(accts, srv.getsockname()[1], tmp_path / "gate-ca.pem")
        ph = g.given["PGPASSWORD" if protocol == "postgres" else "MYSQL_PWD"]
        answer = (_pg_login if protocol == "postgres" else _mysql_login)(g, ph)
    finally:
        srv.close()
    withheld = [r for r in g.gate.records if r["control"] == "wire_withheld"]
    sent = b"\n".join(got)
    if pin == "right":
        assert answer == (b"R" + struct.pack("!I", 0) if protocol == "postgres"
                          else b"\x00\x00\x00\x02\x00\x00\x00"), answer
        assert not withheld and pw.encode() in sent, got
        return
    assert answer[:1] in (b"E", b"\xff") and b"Haskap did not log in" in answer, answer
    assert pw.encode() not in sent, got
    (rec,) = withheld
    assert rec["sha256"] == right and pw not in json.dumps(rec)
    shown = ":".join(right[i:i + 2] for i in range(0, 64, 2)).upper()
    # The whole fingerprint it showed, and where to trust it; said to the jail's client too.
    assert shown in rec["problem"] and "Server certificate" in rec["problem"], rec
    assert shown.encode() in answer, answer
    if pin == "wrong":
        assert "not the certificate you trusted" in rec["problem"], rec
        assert "AB:AB:AB" in rec["problem"]
    else:
        assert "not the certificate you trusted" not in rec["problem"], rec


def test_a_pinned_tree_holding_a_key_is_never_shipped(tmp_path, saved):
    from harness.entries import remote

    kp = intercept.plan(_manifest("p", ["serpapi"]), None)
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    for d in (clean, dirty):
        d.mkdir()
        (d / "a.txt").write_text("nothing here\n", encoding="utf-8")
    (dirty / "conf.ini").write_text(f"key={SERP}\n", encoding="utf-8")
    launch = SimpleNamespace(keys=kp, entry_name="E")
    remote._assert_no_keys(clean, remote.tree_digest(clean), launch)
    with pytest.raises(remote.RemoteRefused, match="would carry one of its account keys"):
        remote._assert_no_keys(dirty, remote.tree_digest(dirty), launch)


@pytest.mark.filterwarnings("ignore::cryptography.utils.CryptographyDeprecationWarning")
def test_the_java_trust_store_holds_the_runs_authority(tmp_path):
    from cryptography.hazmat.primitives.serialization import pkcs12

    g = intercept.KeyGate(tmp_path / "none.sock", [], parent=tmp_path)
    try:
        where = g.write_ca(tmp_path / "ca")
        store = pkcs12.load_pkcs12((where / intercept.JAVA_STORE).read_bytes(),
                                   intercept.JAVA_STORE_PASSWORD.encode())
        pem = [c.certificate.public_bytes(__import__("cryptography.hazmat.primitives.serialization",
                                                     fromlist=["Encoding"]).Encoding.PEM)
               for c in store.additional_certs]
        assert g.ca_pem in pem
    finally:
        g.close()
    env = intercept.keys_env(Path(intercept.KEYS_CA_INSIDE), {"JAVA_TOOL_OPTIONS": "-Xmx1g"})
    assert env["JAVA_TOOL_OPTIONS"].startswith("-Xmx1g -Djavax.net.ssl.trustStore=")
    assert env["PGSSLROOTCERT"].endswith(intercept.BUNDLE)


# ---- Nostr (Buzz): events signed by the key itself

BUZZ_KEY = "3d9f2b7c1e8a4f6b0c2d4e6f8a1b3c5d7e9f0a2b4c6d8e0f1a3b5c7d9e1f2a4b"
RELAY = "relay.buzz.test"


# Returns: Upstream's own Nostr signing (hermes-agent plugins/platforms/buzz/nostr_auth.py, the
#   pinned copy), run from its text (nothing written beside it).
def _upstream_nostr():
    import types

    from harness.paths import harness_root

    path = harness_root() / "catalog_upstream/hermes-agent/plugins/platforms/buzz/nostr_auth.py"
    if not path.is_file():
        pytest.skip("hermes-agent's pinned copy is not here")
    mod = types.ModuleType("nostr_auth_upstream")
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)  # noqa: S102
    return mod


def test_bip340_matches_its_published_vectors_and_upstreams_signing():
    from harness.entries import key_nostr as kn

    # BIP-340's test vectors 0 and 1 (bips/bip-0340/test-vectors.csv).
    assert kn.public_key(3).hex().upper() == (
        "F9308A019258C31049344F85F89D5229B531C845836F99B08601F113BCE036F9")
    assert kn.sign(bytes(32), 3, bytes(32)).hex().upper() == (
        "E907831F80848D1069A5371B402410364BDF1C5F8307B0084C55F1CE2DCA8215"
        "25F66A4A85EA8B71E482A74F382D2CE5EBEEE8FDB2172F477DF4900D310536C0")
    d = 0xB7E151628AED2A6ABF7158809CF4F3C762E7160F38B4DA56A784D9045190CFEF
    msg = bytes.fromhex("243F6A8885A308D313198A2E03707344A4093822299F31D0082EFA98EC4E6C89")
    sig = kn.sign(msg, d, bytes(31) + b"\x01")
    assert sig.hex().upper() == (
        "6896BD60EEAE296DB48A229FF71DFE071BDE413E6D43F917DC8DCF8C78DE3341"
        "8906D11AC976ABCCB20B091292BFF4EA897EFCB639EA871CFA95F6DE339E4B0A")
    assert kn.verify(msg, kn.public_key(d), sig)
    assert not kn.verify(msg, kn.public_key(d), sig[:-1] + bytes([sig[-1] ^ 1]))
    # Its placeholder is a key of the same encoding; upstream reads it and signs with it.
    up = _upstream_nostr()
    for real in (BUZZ_KEY, BUZZ_KEY.upper()):
        ph = kn.placeholder(real)
        assert ph != real and len(ph) == 64 and ph.isupper() == real.isupper()
        assert up.public_key_hex(ph) == kn.public_key(kn.secret(ph)).hex()
    nsec = kn._nsec(bytes.fromhex(BUZZ_KEY))
    assert up.decode_private_key(nsec) == int(BUZZ_KEY, 16) == kn.secret(nsec)
    ph = kn.placeholder(nsec)
    assert ph.startswith("nsec1") and up.decode_private_key(ph) == kn.secret(ph)
    assert kn.placeholder("not a key") is None


# A Nostr relay over TLS standing in for ``RELAY``: NIP-42's challenge, then each AUTH or EVENT
# message checked against ``pub`` (the real key's) and answered ["OK", id, accepted, why].
class _Relay(_Svc):

    def __init__(self, tmp: Path, pub: str) -> None:
        self.pub = pub
        self.events: list[dict] = []
        super().__init__(tmp, [RELAY])

    def _one(self, c):
        from harness.entries import key_nostr as kn

        try:
            t = c = self.ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
            f = t.makefile("rb")
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                line = f.readline()
                if not line:
                    return
                head += line
            self.seen.append(head)
            t.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      b"Connection: Upgrade\r\n\r\n")

            def send(doc):
                data = json.dumps(doc).encode()
                t.sendall(bytes([0x81]) + (bytes([len(data)]) if len(data) < 126 else
                                           bytes([126]) + struct.pack("!H", len(data))) + data)

            send(["AUTH", "challenge-0123"])
            while True:
                h = f.read(2)
                if len(h) < 2:
                    return
                size = h[1] & 0x7F
                if size == 126:
                    size = struct.unpack("!H", f.read(2))[0]
                mask = f.read(4)
                msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(f.read(size))))
                ev = msg[-1]
                self.events.append(ev)
                good = (ev["pubkey"] == self.pub and kn.event_id(ev).hex() == ev["id"]
                        and kn.verify(bytes.fromhex(ev["id"]), bytes.fromhex(ev["pubkey"]),
                                      bytes.fromhex(ev["sig"])))
                send(["OK", ev["id"], good, "" if good else "invalid: signature"])
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            # (Its end, as a relay closes: the gate's reading side sees it at once.)
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)


def _ws_send(t, doc) -> None:
    msg = json.dumps(doc, separators=(",", ":")).encode()
    mask = os.urandom(4)
    t.sendall(bytes([0x81, 0x80 | 126]) + struct.pack("!H", len(msg)) + mask
              + bytes(b ^ mask[i % 4] for i, b in enumerate(msg)))


def _ws_recv(f):
    h = f.read(2)
    size = h[1] & 0x7F
    if size == 126:
        size = struct.unpack("!H", f.read(2))[0]
    return json.loads(f.read(size))


# Buzz's NIP-42 sign-in and an event it publishes, from the jail on a machine: built and signed
# by upstream's own code with the placeholder key; the relay here receives them signed by the
# real key (pubkey, id and signature made again, the placeholder's pubkey in its tags replaced),
# and the jail is told its own event's id was accepted.
def test_a_nostr_relays_sign_in_and_events_are_signed_again_with_the_real_key(tmp_path,
                                                                             make_gate):
    from harness.entries import key_nostr as kn

    up = _upstream_nostr()
    real_pub = kn.public_key(int(BUZZ_KEY, 16)).hex()
    relay = _Relay(tmp_path, real_pub)
    try:
        g = make_gate({"hermes-buzz": {"BUZZ_RELAY_URL": f"wss://{RELAY}",
                                       "BUZZ_PRIVATE_KEY": BUZZ_KEY}}, relay.port, relay.cafile)
        ph = g.given["BUZZ_PRIVATE_KEY"]
        assert ph != BUZZ_KEY and kn.secret(ph) is not None
        assert g.given["BUZZ_RELAY_URL"] == f"wss://{RELAY}"
        ph_pub = up.public_key_hex(ph)
        t = _connect(g, RELAY)
        t.sendall(f"GET / HTTP/1.1\r\nHost: {RELAY}\r\nUpgrade: websocket\r\nConnection: "
                  "Upgrade\r\nSec-WebSocket-Key: x\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        f = t.makefile("rb")
        assert f.readline().startswith(b"HTTP/1.1 101")
        while f.readline() not in (b"\r\n", b""):
            pass
        challenge = _ws_recv(f)
        assert challenge[0] == "AUTH"
        auth = up.build_auth_event(private_key=ph, challenge=challenge[1],
                                   relay_url=f"wss://{RELAY}")
        _ws_send(t, ["AUTH", auth])
        assert _ws_recv(f) == ["OK", auth["id"], True, ""]
        # A note mentioning itself (a "p" tag of its own pubkey), signed as upstream signs.
        note = {"pubkey": ph_pub, "created_at": 1790000000, "kind": 9,
                "tags": [["p", ph_pub], ["h", "channel-1"]], "content": "hello"}
        note["id"] = kn.event_id(note).hex()
        note["sig"] = up.schnorr_sign(bytes.fromhex(note["id"]), ph).hex()
        _ws_send(t, ["EVENT", note])
        assert _ws_recv(f) == ["OK", note["id"], True, ""]
        # One the jail did not sign with its placeholder is passed as it is (and refused).
        forged = {**note, "content": "changed"}
        _ws_send(t, ["EVENT", forged])
        assert _ws_recv(f)[2] is False
        f.close()
        t.close()
    finally:
        relay.close()
    signed_in, sent = relay.events[0], relay.events[1]
    assert signed_in["pubkey"] == sent["pubkey"] == real_pub
    assert ["challenge", "challenge-0123"] in signed_in["tags"]
    assert sent["tags"] == [["p", real_pub], ["h", "channel-1"]] and sent["content"] == "hello"
    assert ph_pub not in json.dumps(relay.events[:2])
    assert relay.events[2]["pubkey"] == ph_pub
    rec = _last_record(g.gate, RELAY)
    assert rec["accounts"] == ["hermes-buzz"] and "signature" in rec["where"]


# NIP-98's HTTP auth (an event in "Authorization: Nostr <base64>") to the relay: signed again.
def test_a_nip98_http_authorization_is_signed_again(tmp_path, make_gate):
    from harness.entries import key_nostr as kn

    got = {}
    svc = _Https(tmp_path, [RELAY], lambda m, p, h, b: (got.update(h=dict(h.items())) or
                                                        (200, {}, b"{}")))
    try:
        g = make_gate({"hermes-buzz": {"BUZZ_RELAY_URL": f"https://{RELAY}",
                                       "BUZZ_PRIVATE_KEY": BUZZ_KEY}}, svc.port, svc.cafile)
        ph = g.given["BUZZ_PRIVATE_KEY"]
        ev = {"pubkey": kn.public_key(kn.secret(ph)).hex(), "created_at": 1790000000,
              "kind": 27235, "tags": [["u", f"https://{RELAY}/api/x"], ["method", "GET"]],
              "content": ""}
        ev["id"] = kn.event_id(ev).hex()
        ev["sig"] = kn.sign(bytes.fromhex(ev["id"]), kn.secret(ph)).hex()
        auth = base64.b64encode(json.dumps(ev).encode()).decode()
        t = _connect(g, RELAY)
        t.sendall(f"GET /api/x HTTP/1.1\r\nHost: {RELAY}\r\nAuthorization: Nostr {auth}\r\n\r\n"
                  .encode())
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    sent = json.loads(base64.b64decode(got["h"]["Authorization"].split(" ", 1)[1]))
    real_pub = kn.public_key(int(BUZZ_KEY, 16)).hex()
    assert sent["pubkey"] == real_pub and sent["tags"] == ev["tags"]
    assert kn.verify(bytes.fromhex(sent["id"]), bytes.fromhex(real_pub),
                     bytes.fromhex(sent["sig"])) and kn.event_id(sent).hex() == sent["id"]


# Only the event kinds a chat bot sends are signed again anywhere; a NIP-42 AUTH only for the
# relay the connection is to, and a NIP-98 HTTP auth only in the Authorization header of the
# request it names (else the jail could have a real-signed token for anywhere, and read it back
# from the relay by its author).
def test_a_nostr_event_is_signed_again_only_of_its_kinds_and_where_it_goes():
    from harness.entries import key_nostr as kn

    ph = kn.placeholder(BUZZ_KEY)
    s = SimpleNamespace(kind="nostr", placeholder=ph, value=BUZZ_KEY, account="hermes-buzz",
                        service=intercept.SERVICES["hermes-buzz"])
    d = kn.secret(ph)

    def event(kind, tags):
        ev = {"pubkey": kn.public_key(d).hex(), "created_at": 1790000000, "kind": kind,
              "tags": tags, "content": ""}
        ev["id"] = kn.event_id(ev).hex()
        ev["sig"] = kn.sign(bytes.fromhex(ev["id"]), d).hex()
        return ev

    def message(kind, tags, verb="EVENT", host=RELAY):
        got = kn.client_message(json.dumps([verb, event(kind, tags)]).encode(), [s], [], {},
                                host)
        return json.loads(got)[1]["pubkey"] != kn.public_key(d).hex()

    def header(kind, tags, url=f"https://{RELAY}/api/x", method="GET"):
        value = "Nostr " + base64.b64encode(json.dumps(event(kind, tags)).encode()).decode()
        return kn.header(value, [s], [], url, method) != value

    assert message(9, [["h", "channel-1"]]) and message(45001, [["h", "c"]])
    assert not message(23194, [["p", "ab"]]) and not message(24133, [])
    assert message(22242, [["relay", f"wss://{RELAY}"], ["challenge", "x"]], "AUTH")
    assert not message(22242, [["relay", "wss://other.example"], ["challenge", "x"]], "AUTH")
    assert not message(22242, [["relay", f"wss://{RELAY}"], ["challenge", "x"]])
    u = [["u", f"https://{RELAY}/api/x"], ["method", "GET"]]
    assert not message(27235, u)
    assert header(27235, u)
    assert not header(27235, [["u", "https://victim.example/v1/withdraw"], ["method", "POST"]])
    assert not header(27235, u, method="POST")
    assert not header(27235, u, url=f"https://{RELAY}/api/y")
    assert not header(27235, [*u, ["u", "https://victim.example/"]])
    body = json.dumps(event(27235, u)).encode()
    assert kn.body(body, [s], []) == body


# ---- SigV4: presigned URLs and aws-chunked uploads

def test_aws_chunked_signatures_match_aws_s_own_example():
    from harness.entries import key_sign

    # S3's documented example ("Signature calculations for the Authorization header:
    # Transferring payload in multiple chunks"): its seed and three chunk signatures.
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    scope = ["AKIAIOSFODNN7EXAMPLE", "20130524", "us-east-1", "s3", "aws4_request"]
    signed = ["content-encoding", "content-length", "host", "x-amz-content-sha256",
              "x-amz-date", "x-amz-decoded-content-length", "x-amz-storage-class"]
    heads = [("Host", "s3.amazonaws.com"), ("x-amz-date", "20130524T000000Z"),
             ("x-amz-storage-class", "REDUCED_REDUNDANCY"), ("Content-Encoding", "aws-chunked"),
             ("x-amz-decoded-content-length", "66560"), ("Content-Length", "66824"),
             ("x-amz-content-sha256", "STREAMING-AWS4-HMAC-SHA256-PAYLOAD")]
    seed = key_sign._sigv4_signature(secret, scope, signed, "PUT",
                                     "/examplebucket/chunkObject.txt", heads, b"")
    assert seed == "4f232c4386841ef735655705268965c44a0e4690baa4adea153f7db9fa80a0a9"
    zero = b"0" * 64
    body = (b"10000;chunk-signature=" + zero + b"\r\n" + b"a" * 65536 + b"\r\n"
            + b"400;chunk-signature=" + zero + b"\r\n" + b"a" * 1024 + b"\r\n"
            + b"0;chunk-signature=" + zero + b"\r\n\r\n")
    out = key_sign.aws_chunked(body, secret, scope, "20130524T000000Z", seed)
    import re

    assert re.findall(rb"chunk-signature=([0-9a-f]{64})", out) == [
        b"ad80c730a21e5b8d04586a2213dd63b9a0e99e0e2307b0ade35a65485a288648",
        b"0055627c9e194cb4542bae2aa5492e3c1575bbb81b612b7d234b86a503ef5497",
        b"b6c6ea8a5354eaf15b3cb7646744f4275b71ea724fed81ceb9323e279d449df9"]
    assert len(out) == len(body)


# An S3 presigned URL the jail made (botocore's own presigning, with the placeholder secret) and
# fetched: what S3 receives is the URL botocore presigns with the real secret.
def test_an_s3_presigned_url_is_signed_again_with_the_real_secret(tmp_path, make_gate,
                                                                 monkeypatch):
    import datetime as dt

    import botocore.auth
    import botocore.awsrequest
    import botocore.credentials

    host = "examplebucket.s3.eu-west-1.amazonaws.com"
    got = {}
    svc = _Https(tmp_path, [host], lambda m, p, h, b: (got.update(path=p) or (200, {}, b"hi")))
    try:
        g = make_gate({"aws-sagemaker": {"AWS_ACCESS_KEY_ID": AWS_ID,
                                         "AWS_SECRET_ACCESS_KEY": AWS_SECRET}},
                      svc.port, svc.cafile)
        ph = g.given["AWS_SECRET_ACCESS_KEY"]
        frozen = dt.datetime(2026, 11, 26, 12, 0, 0, tzinfo=dt.UTC)
        monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda: frozen)

        def presign(secret):
            req = botocore.awsrequest.AWSRequest("GET", f"https://{host}/reports/a%20b.csv")
            botocore.auth.S3SigV4QueryAuth(botocore.credentials.Credentials(AWS_ID, secret),
                                           "s3", "eu-west-1", expires=900).add_auth(req)
            return req.prepare().url

        jail_url = presign(ph)
        assert "X-Amz-Signature=" in jail_url
        t = _connect(g, host)
        t.sendall(f"GET {jail_url.split(host, 1)[1]} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        f = t.makefile("rb")
        assert f.readline().startswith(b"HTTP/1.1 200")
        while f.readline() not in (b"\r\n", b""):
            pass
        assert f.read(2) == b"hi"           # (the whole answer read: then it is recorded)
        f.close()
        t.close()
    finally:
        svc.close()
    assert got["path"] == presign(AWS_SECRET).split(host, 1)[1]
    assert _last_record(g.gate, host)["where"] == ["signature"]


# An aws-chunked upload (STREAMING-AWS4-HMAC-SHA256-PAYLOAD, as the AWS SDKs for Java and Go
# send one): its request signed and each chunk signed in a chain, by the jail with the
# placeholder; S3 receives the same request signed with the real secret.
@pytest.mark.parametrize("trailer", [False, True])
def test_an_aws_chunked_upload_is_signed_again_chunk_by_chunk(tmp_path, make_gate, trailer):
    from harness.entries import key_sign

    host = "examplebucket.s3.eu-west-1.amazonaws.com"
    got = {}
    svc = _Https(tmp_path, [host], lambda m, p, h, b: (got.update(h=dict(h.items()), b=b)
                                                       or (200, {}, b"")))
    data = [b"x" * 70000, b"y" * 300]
    mode = "STREAMING-AWS4-HMAC-SHA256-PAYLOAD" + ("-TRAILER" if trailer else "")
    scope = [AWS_ID, "20261126", "eu-west-1", "s3", "aws4_request"]
    when = "20261126T120000Z"
    signed = ["content-encoding", "host", "x-amz-content-sha256", "x-amz-date",
              "x-amz-decoded-content-length"] + (["x-amz-trailer"] if trailer else [])

    def request(secret):
        heads = [("Host", host), ("Content-Encoding", "aws-chunked"),
                 ("x-amz-content-sha256", mode), ("x-amz-date", when),
                 ("x-amz-decoded-content-length", str(sum(map(len, data))))]
        if trailer:
            heads.append(("x-amz-trailer", "x-amz-checksum-crc32"))
        seed = key_sign._sigv4_signature(secret, scope, signed, "PUT", "/up.bin", heads, b"")
        body = b"".join(f"{len(d):x};chunk-signature={'0' * 64}\r\n".encode() + d + b"\r\n"
                        for d in data) + f"0;chunk-signature={'0' * 64}\r\n".encode()
        body += (b"x-amz-checksum-crc32:AAAAAA==\r\nx-amz-trailer-signature:" + b"0" * 64
                 + b"\r\n\r\n") if trailer else b"\r\n"
        body = key_sign.aws_chunked(body, secret, scope, when, seed)
        auth = (f"AWS4-HMAC-SHA256 Credential={'/'.join(scope)}, SignedHeaders="
                f"{';'.join(signed)}, Signature={seed}")
        return heads, auth, body

    try:
        g = make_gate({"aws-sagemaker": {"AWS_ACCESS_KEY_ID": AWS_ID,
                                         "AWS_SECRET_ACCESS_KEY": AWS_SECRET}},
                      svc.port, svc.cafile)
        heads, auth, body = request(g.given["AWS_SECRET_ACCESS_KEY"])
        t = _connect(g, host)
        t.sendall(("PUT /up.bin HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in heads)
                   + f"Authorization: {auth}\r\nContent-Length: {len(body)}\r\n\r\n").encode()
                  + body)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    _heads, real_auth, real_body = request(AWS_SECRET)
    assert got["h"]["Authorization"] == real_auth
    assert got["b"] == real_body and got["b"] != body


# ---- SigV4: presigned URLs handed on, and bodies too large to read whole

S3_HOST = "examplebucket.s3.eu-west-1.amazonaws.com"
_AWS = {"aws-sagemaker": {"AWS_ACCESS_KEY_ID": AWS_ID, "AWS_SECRET_ACCESS_KEY": AWS_SECRET}}


# Returns: A URL botocore presigns with ``secret`` for ``method`` on ``url``, at ``when``.
def _presign(monkeypatch, secret: str, url: str, when, method: str = "GET",
             expires: int = 900) -> str:
    import botocore.auth
    import botocore.awsrequest
    import botocore.credentials

    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda: when)
    req = botocore.awsrequest.AWSRequest(method, url)
    botocore.auth.S3SigV4QueryAuth(botocore.credentials.Credentials(AWS_ID, secret),
                                   "s3", "eu-west-1", expires=expires).add_auth(req)
    return req.prepare().url


# A presigned URL the jail made with the placeholder and wrote into what it hands the person (a
# report, an HTML page, an answer): brought back here, it is the URL botocore presigns with the
# real secret, for the same method and time; one expired, one on another host, one another
# secret signed and one whose signed headers this cannot know are left as they are, every
# other byte unchanged, and each one signed again recorded (never its query).
def test_a_presigned_url_handed_on_is_signed_again_in_what_the_run_wrote(tmp_path, saved,
                                                                        monkeypatch):
    import datetime as dt
    import time

    saved.update(json.loads(json.dumps(_AWS)))
    kp = intercept.plan(_manifest("p", ["aws-sagemaker"]), None)
    ph = kp.given["p"]["AWS_SECRET_ACCESS_KEY"]
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    old = now - dt.timedelta(hours=2)
    get = f"https://{S3_HOST}/reports/a%20b.csv"
    put = f"https://{S3_HOST}/uploads/in.bin"
    mine = _presign(monkeypatch, ph, get, now)
    mine_put = _presign(monkeypatch, ph, put, now, "PUT", 3600)
    expired = _presign(monkeypatch, ph, get, old, expires=60)
    other = _presign(monkeypatch, "someone/else's0secret0123456789abcdef", get, now)
    elsewhere = mine.replace(S3_HOST, "files.example.org")
    out = tmp_path / "back"
    (out / "site").mkdir(parents=True)
    report = (f"Download: [the CSV]({mine})\nUpload to: {mine_put}\nOld: {expired}\n"
              f"Another's: {other}\nElsewhere: {elsewhere}\n").encode()
    (out / "result.md").write_bytes(report)
    page = f'<a href="{mine.replace("&", "&amp;")}">csv</a>'.encode()
    (out / "site" / "index.html").write_bytes(page)
    (out / "link").symlink_to(out / "result.md")
    records = intercept.resign_outputs(out, kp, now=time.time())
    real = _presign(monkeypatch, AWS_SECRET, get, now)
    real_put = _presign(monkeypatch, AWS_SECRET, put, now, "PUT", 3600)
    got = (out / "result.md").read_bytes()
    assert got == report.replace(mine.encode(), real.encode()).replace(mine_put.encode(),
                                                                       real_put.encode())
    assert len(got) == len(report) and ph not in got.decode()
    assert (out / "site" / "index.html").read_bytes() == page.replace(
        mine.replace("&", "&amp;").encode(), real.replace("&", "&amp;").encode())
    assert sorted((r["method"], r["path"], r["file"]) for r in records) == [
        ("GET", "/reports/a%20b.csv", "result.md"),
        ("GET", "/reports/a%20b.csv", "site/index.html"),
        ("PUT", "/uploads/in.bin", "result.md")]
    for r in records:
        assert r["control"] == "account_key" and r["accounts"] == ["aws-sagemaker"]
        assert r["host"] == S3_HOST and "X-Amz" not in json.dumps(r)
    assert next(r for r in records if r["method"] == "PUT")["until"] == \
        (now + dt.timedelta(seconds=3600)).isoformat(timespec="seconds")


# A presigned URL signed over headers beyond its host (botocore signs Content-Type, Content-MD5
# and S3's unhoistable x-amz-server-side-encryption into it): the values what the run wrote
# gives them beside it (a JSON object, a curl line) are tried, and the one the jail's
# placeholder signature checks out for is signed again with the real secret, the URL botocore
# presigns with it for those same headers; one whose header values the file does not give is
# left as it is, and said (its host, file and those headers' names: never its path or query),
# as is not one of another account's key id.
def test_a_presigned_url_signed_over_more_headers_is_signed_again(tmp_path, saved,
                                                                  monkeypatch):
    import datetime as dt
    import time

    import botocore.auth
    import botocore.awsrequest
    import botocore.credentials

    saved.update(json.loads(json.dumps(_AWS)))
    kp = intercept.plan(_manifest("p", ["aws-sagemaker"]), None)
    ph = kp.given["p"]["AWS_SECRET_ACCESS_KEY"]
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda: now)
    sent = {"Content-Type": "text/csv", "Content-MD5": "1B2M2Y8AsgTpgAmY7PhCfg==",
            "x-amz-server-side-encryption": "aws:kms"}

    def presign(secret, url, headers):
        req = botocore.awsrequest.AWSRequest("PUT", url, headers=dict(headers))
        botocore.auth.S3SigV4QueryAuth(botocore.credentials.Credentials(AWS_ID, secret), "s3",
                                       "eu-west-1", expires=900).add_auth(req)
        return req.prepare().url

    put = f"https://{S3_HOST}/uploads/in.csv"
    mine = presign(ph, put, sent)
    assert "content-md5%3Bcontent-type%3Bhost%3Bx-amz-server-side-encryption" in mine
    unknown = presign(ph, f"https://{S3_HOST}/uploads/other.csv",
                      {"Content-Type": "application/x-unseen"})
    doc = json.dumps({"upload": {"url": mine, "method": "PUT", "headers": {
        "Content-Type": "text/plain", **sent}}}, indent=1)
    curl = (f"curl -X PUT -H 'Content-Type: text/csv' -H 'Content-MD5: {sent['Content-MD5']}' "
            f"-H 'x-amz-server-side-encryption: aws:kms' --upload-file in.csv '{mine}'\n")
    out = tmp_path / "back"
    out.mkdir()
    (out / "upload.json").write_bytes(doc.encode())
    (out / "upload.sh").write_bytes(curl.encode())
    (out / "other.md").write_bytes(f"Put it at {unknown}\n".encode())
    strangers = presign(ph, f"https://{S3_HOST}/uploads/x.csv",
                        {"Content-Type": "application/x-unseen"}).replace(AWS_ID,
                                                                          "AKIAOTHERSOMEONE0000")
    (out / "theirs.md").write_bytes(f"Theirs: {strangers}\n".encode())
    records = intercept.resign_outputs(out, kp, now=time.time())
    left = [r for r in records if r["control"] == "presigned_left"]
    records = [r for r in records if r["control"] == "account_key"]
    assert [(r["file"], r["host"], r["headers"], r["accounts"]) for r in left] == [
        ("other.md", S3_HOST, ["content-type"], ["aws-sagemaker"])]
    assert "content-type" in left[0]["problem"] and S3_HOST in left[0]["problem"]
    assert "/uploads/other.csv" not in json.dumps(left) and "X-Amz" not in json.dumps(left)
    assert (out / "theirs.md").read_bytes() == f"Theirs: {strangers}\n".encode()
    real = presign(AWS_SECRET, put, sent)
    assert (out / "upload.json").read_bytes() == doc.encode().replace(mine.encode(),
                                                                      real.encode())
    assert (out / "upload.sh").read_bytes() == curl.encode().replace(mine.encode(),
                                                                     real.encode())
    assert (out / "other.md").read_bytes() == f"Put it at {unknown}\n".encode()
    assert sorted((r["method"], r["path"], r["file"]) for r in records) == [
        ("PUT", "/uploads/in.csv", "upload.json"), ("PUT", "/uploads/in.csv", "upload.sh")]


# What a run on a machine wrote is signed again as it is brought back (remote._bring_back),
# before it is put in its places here, and recorded with the run's key events.
def test_a_runs_outputs_from_a_machine_have_their_presigned_urls_signed_again(tmp_path, saved,
                                                                             monkeypatch):
    import datetime as dt
    import shutil

    from harness.entries import remote

    saved.update(json.loads(json.dumps(_AWS)))
    kp = intercept.plan(_manifest("p", ["aws-sagemaker"]), None)
    ph = kp.given["p"]["AWS_SECRET_ACCESS_KEY"]
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    url = f"https://{S3_HOST}/reports/r.csv"
    there = tmp_path / "there"
    there.mkdir()
    (there / "result.md").write_text(f"Get it at {_presign(monkeypatch, ph, url, now)}\n", encoding="utf-8")
    here = tmp_path / "here"
    here.mkdir()

    def fetch(paths, d):
        for i, p in enumerate(paths):
            shutil.copytree(p, Path(d) / str(i))

    m = SimpleNamespace(fetch=fetch)
    plan = SimpleNamespace(back=[(str(there), here)], sent={}, told=[])
    launch = SimpleNamespace(keys=kp, guard=None, entry_name="Echo",
                             spec=SimpleNamespace(chdir="", mounts=()))
    monkeypatch.setattr(remote, "spool_dir", lambda: tmp_path)
    assert remote._bring_back(m, plan, launch, "/run", None) == ""
    assert (here / "result.md").read_text(encoding="utf-8") == \
        f"Get it at {_presign(monkeypatch, AWS_SECRET, url, now)}\n"
    assert [r["file"] for r in kp.resigned] == ["result.md"]


# A presigned URL a run on a machine wrote, signed over a header whose value nothing it wrote
# gives, is left as it is and said: its record's problem and its event in words (the run's
# outcome through a machine: test_remote_entry's).
def test_a_presigned_url_that_cannot_be_signed_again_is_said_in_words(
        tmp_path, saved, monkeypatch):
    import datetime as dt

    import botocore.auth
    import botocore.awsrequest
    import botocore.credentials

    from harness.ui import host_runs

    saved.update(json.loads(json.dumps(_AWS)))
    kp = intercept.plan(_manifest("p", ["aws-sagemaker"]), None)
    ph = kp.given["p"]["AWS_SECRET_ACCESS_KEY"]
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda: now)
    req = botocore.awsrequest.AWSRequest("PUT", f"https://{S3_HOST}/in/secret-name.bin",
                                         headers={"x-amz-meta-owner": "someone"})
    botocore.auth.S3SigV4QueryAuth(botocore.credentials.Credentials(AWS_ID, ph), "s3",
                                   "eu-west-1", expires=600).add_auth(req)
    url = req.prepare().url
    out = tmp_path / "back"
    out.mkdir()
    (out / "answer.txt").write_text(f"Upload with PUT to {url}\n", encoding="utf-8")
    kp.resigned.extend(intercept.resign_outputs(out, kp))
    assert (out / "answer.txt").read_text(encoding="utf-8") == f"Upload with PUT to {url}\n"
    (rec,) = kp.resigned
    assert rec["control"] == "presigned_left" and rec["headers"] == ["x-amz-meta-owner"]
    words = host_runs.event_words(rec)
    assert S3_HOST in words and "x-amz-meta-owner" in words and "answer.txt" in words
    assert "secret-name" not in words and "X-Amz" not in words and not words.endswith("..")


# A PUT through the gate whose body is too large to read whole (MAX_BODY, lowered here): its
# signature over S3's UNSIGNED-PAYLOAD, or a payload hash its fields declare, signed again from
# its fields alone and its body sent on as it came; one over the body's own hash (no hash
# declared: SageMaker's, botocore's SigV4Auth) spooled to disk while it is hashed, then signed
# with the real secret, also when it came in HTTP chunks.
@pytest.mark.parametrize("declared", ["UNSIGNED-PAYLOAD", "hash", "", "chunked"])
def test_a_large_signed_body_is_signed_again_without_reading_it_whole(tmp_path, make_gate,
                                                                    monkeypatch, declared):
    import hashlib

    from harness.entries import key_sign

    monkeypatch.setattr(intercept, "MAX_BODY", 4096)
    monkeypatch.setattr(key_sign, "MEMORY_CHUNK", 1024)
    got = {}
    svc = _Https(tmp_path, [S3_HOST], lambda m, p, h, b: (got.update(h=dict(h.items()), b=b)
                                                          or (200, {}, b"")))
    body = os.urandom(50000)
    scope = [AWS_ID, "20261126", "eu-west-1", "s3", "aws4_request"]
    when = "20261126T120000Z"
    payload = {"UNSIGNED-PAYLOAD": "UNSIGNED-PAYLOAD",
               "hash": hashlib.sha256(body).hexdigest()}.get(declared, "")
    heads = [("Host", S3_HOST), ("x-amz-date", when)] + (
        [("x-amz-content-sha256", payload)] if payload else [])
    signed = sorted(k.lower() for k, _ in heads)

    def auth(secret):
        sig = key_sign._sigv4_signature(secret, scope, signed, "PUT", "/big.bin", heads, body)
        return (f"AWS4-HMAC-SHA256 Credential={'/'.join(scope)}, SignedHeaders="
                f"{';'.join(signed)}, Signature={sig}")

    try:
        g = make_gate(_AWS, svc.port, svc.cafile)
        head = "PUT /big.bin HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in heads) \
            + f"Authorization: {auth(g.given['AWS_SECRET_ACCESS_KEY'])}\r\n"
        if declared == "chunked":
            framed = b"".join(f"{len(body[i:i + 7000]):x}\r\n".encode() + body[i:i + 7000]
                              + b"\r\n" for i in range(0, len(body), 7000)) + b"0\r\n\r\n"
            raw = (head + "Transfer-Encoding: chunked\r\n\r\n").encode() + framed
        else:
            raw = (head + f"Content-Length: {len(body)}\r\n\r\n").encode() + body
        t = _connect(g, S3_HOST)
        t.sendall(raw)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    assert got["h"]["Authorization"] == auth(AWS_SECRET)
    assert got["b"] == body
    assert _last_record(g.gate, S3_HOST)["where"] == ["signature"]
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.stat().st_size >= len(body)
                and p.read_bytes() == body], "a spooled body was left behind"


# An aws-chunked upload too large to read whole: each chunk signed again in the chain as it
# passes (one held at a time, a large one spooled), the trailer's signature too; S3 receives
# the request the real secret signs. Also inside HTTP chunked framing (Transfer-Encoding:
# chunked, its length unknown, so never read whole however long: sent on in HTTP chunks of its
# own, its HTTP trailer fields kept).
@pytest.mark.parametrize("framing", ["length", "chunked"])
@pytest.mark.parametrize("trailer", [False, True])
def test_a_large_aws_chunked_upload_is_signed_again_as_it_streams(tmp_path, make_gate,
                                                                  monkeypatch, trailer,
                                                                  framing):
    from harness.entries import key_sign

    monkeypatch.setattr(intercept, "MAX_BODY", 4096)
    monkeypatch.setattr(key_sign, "MEMORY_CHUNK", 1024)

    def whole(*a, **k):
        raise AssertionError("an aws-chunked body was read whole")

    monkeypatch.setattr(intercept, "_read_body", whole)
    got = {}
    svc = _Https(tmp_path, [S3_HOST], lambda m, p, h, b: (got.update(h=dict(h.items()), b=b)
                                                          or (200, {}, b"")))
    data = [os.urandom(70000), os.urandom(500), os.urandom(3000)]
    mode = "STREAMING-AWS4-HMAC-SHA256-PAYLOAD" + ("-TRAILER" if trailer else "")
    scope = [AWS_ID, "20261126", "eu-west-1", "s3", "aws4_request"]
    when = "20261126T120000Z"
    signed = ["content-encoding", "host", "x-amz-content-sha256", "x-amz-date",
              "x-amz-decoded-content-length"] + (["x-amz-trailer"] if trailer else [])
    heads = [("Host", S3_HOST), ("Content-Encoding", "aws-chunked"),
             ("x-amz-content-sha256", mode), ("x-amz-date", when),
             ("x-amz-decoded-content-length", str(sum(map(len, data))))]
    if trailer:
        heads.append(("x-amz-trailer", "x-amz-checksum-crc32"))

    def request(secret):
        seed = key_sign._sigv4_signature(secret, scope, signed, "PUT", "/up.bin", heads, b"")
        body = b"".join(f"{len(d):x};chunk-signature={'0' * 64}\r\n".encode() + d + b"\r\n"
                        for d in data) + f"0;chunk-signature={'0' * 64}\r\n".encode()
        body += (b"x-amz-checksum-crc32:AAAAAA==\r\nx-amz-trailer-signature:" + b"0" * 64
                 + b"\r\n\r\n") if trailer else b"\r\n"
        auth = (f"AWS4-HMAC-SHA256 Credential={'/'.join(scope)}, SignedHeaders="
                f"{';'.join(signed)}, Signature={seed}")
        return auth, key_sign.aws_chunked(body, secret, scope, when, seed)

    try:
        g = make_gate(_AWS, svc.port, svc.cafile)
        auth, body = request(g.given["AWS_SECRET_ACCESS_KEY"])
        t = _connect(g, S3_HOST)
        head = "PUT /up.bin HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in heads) \
            + f"Authorization: {auth}\r\n"
        if framing == "chunked":
            # HTTP chunks cut across the aws-chunked framing (sizes unrelated to its chunks).
            framed = b"".join(f"{len(body[i:i + 6151]):x}\r\n".encode() + body[i:i + 6151]
                              + b"\r\n" for i in range(0, len(body), 6151)) + b"0\r\n\r\n"
            t.sendall((head + "Transfer-Encoding: chunked\r\n\r\n").encode() + framed)
        else:
            t.sendall((head + f"Content-Length: {len(body)}\r\n\r\n").encode() + body)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    real_auth, real_body = request(AWS_SECRET)
    assert got["h"]["Authorization"] == real_auth
    assert got["b"] == real_body and got["b"] != body
    if framing == "chunked":
        assert "chunked" in got["h"].get("Transfer-Encoding", "")
    assert _last_record(g.gate, S3_HOST)["where"] == ["signature"]


# A presigned PUT URL with a body too large to read whole: its query signed again, the body sent
# on as it came. One whose signature covers a body larger than Haskap spools is refused with 413
# and why, and nothing is sent on.
def test_a_large_presigned_put_streams_and_an_oversized_spool_is_refused(tmp_path, make_gate,
                                                                       monkeypatch):
    import datetime as dt
    import re

    from harness.entries import key_sign

    monkeypatch.setattr(intercept, "MAX_BODY", 4096)
    got = []
    svc = _Https(tmp_path, [S3_HOST], lambda m, p, h, b: (got.append((p, b)) or (200, {}, b"")))
    body = os.urandom(20000)
    when = dt.datetime(2026, 11, 26, 12, 0, 0, tzinfo=dt.UTC)
    try:
        g = make_gate(_AWS, svc.port, svc.cafile)
        ph = g.given["AWS_SECRET_ACCESS_KEY"]
        url = _presign(monkeypatch, ph, f"https://{S3_HOST}/up.bin", when, "PUT")
        t = _connect(g, S3_HOST)
        t.sendall(f"PUT {url.split(S3_HOST, 1)[1]} HTTP/1.1\r\nHost: {S3_HOST}\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
        assert got == [(_presign(monkeypatch, AWS_SECRET, f"https://{S3_HOST}/up.bin", when,
                                 "PUT").split(S3_HOST, 1)[1], body)]
        monkeypatch.setattr(intercept, "SPOOL_MAX", 10000)
        scope = [AWS_ID, "20261126", "eu-west-1", "s3", "aws4_request"]
        heads = [("Host", S3_HOST), ("x-amz-date", "20261126T120000Z")]
        sig = key_sign._sigv4_signature(ph, scope, ["host", "x-amz-date"], "PUT", "/x", heads,
                                        body)
        t = _connect(g, S3_HOST)
        t.sendall(f"PUT /x HTTP/1.1\r\nHost: {S3_HOST}\r\nx-amz-date: 20261126T120000Z\r\n"
                  f"Authorization: AWS4-HMAC-SHA256 Credential={'/'.join(scope)}, "
                  f"SignedHeaders=host;x-amz-date, Signature={sig}\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n".encode())
        f = t.makefile("rb")
        answer = f.readline()
        while (line := f.readline()) not in (b"\r\n", b""):
            answer += line
        answer += f.read(int(re.search(rb"Content-Length: (\d+)", answer).group(1)))
        t.close()
    finally:
        svc.close()
    assert answer.startswith(b"HTTP/1.1 413") and b"at most 5 GiB" in answer
    assert len(got) == 1


# ---- promptfoo's Microsoft accounts: SharePoint's certificate, Azure Storage, an Entra app

# Returns: (promptfoo's pinned Node, its node_modules) where promptfoo is installed, else None.
def _promptfoo_node():
    from harness.entries import install, registry

    e = registry.get("promptfoo")
    inst = install.installed(e) if e is not None else None
    if inst is None or not (inst / "node" / "bin" / "node").is_file() \
            or not (inst / "node_modules" / "@azure" / "msal-node").is_dir():
        return None
    return inst / "node" / "bin" / "node", inst / "node_modules"


_NODE = _promptfoo_node()
_needs_node = pytest.mark.skipif(_NODE is None, reason="promptfoo (its Node and its Azure "
                                                       "libraries) is not installed here")


# Runs Node ``script`` with promptfoo's own libraries, its requests through the gate ``g`` (the
# jail's forwarder: Node's fetch and Azure's pipeline both honour HTTPS_PROXY) trusting the
# run's authority and the stand-in's ``cafile``.
# Returns: What it printed.
def _node_run(tmp_path, g, script: str, cafile, env: dict) -> str:
    import subprocess

    node, mods = _NODE
    (tmp_path / "trust.pem").write_bytes(Path(g.ca).read_bytes() + b"\n"
                                         + Path(cafile).read_bytes())
    (tmp_path / "run.cjs").write_text(script, encoding="utf-8")
    got = subprocess.run(
        [str(node), str(tmp_path / "run.cjs")], cwd=tmp_path, capture_output=True, text=True,
        timeout=120, check=False, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                          "NODE_PATH": str(mods), "NODE_USE_ENV_PROXY": "1",
                          "HTTPS_PROXY": f"http://127.0.0.1:{g.fwd.port}",
                          "NODE_EXTRA_CA_CERTS": str(tmp_path / "trust.pem"), **env})
    assert got.returncode == 0, got.stderr[-3000:]
    return got.stdout


# An HTTPS stand-in for ``hosts`` (the test's own authority) answering every method (HEAD with
# no body) with ``answer(method, path, headers, body) -> (status, headers, body)``.
class _AnyHttps(_Https):

    def __init__(self, tmp: Path, hosts, answer) -> None:
        super().__init__(tmp, hosts, answer)
        handler = self.srv.RequestHandlerClass

        def head(h):
            status, heads, _out = answer("HEAD", h.path, h.headers, b"")
            h.send_response(status)
            for k, v in heads.items():
                h.send_header(k, v)
            h.end_headers()

        handler.do_HEAD = head
        handler.do_DELETE = handler.do_GET


AZ_ACCOUNT = "haskapacct"
AZ_HOST = f"{AZ_ACCOUNT}.blob.core.windows.net"
AZ_CSV = b"question,answer\nWhat is 2+2?,4\n"


# Returns: The stand-in for Azure Blob Storage's account: a blob's properties and its bytes,
#   each request kept in ``seen`` as (method, URL, its fields in lower case).
def _blob_answer(seen: list):
    def answer(method, path, headers, body):
        seen.append((method, f"https://{AZ_HOST}{path}",
                     {k.lower(): v for k, v in headers.items()}))
        heads = {"Content-Length": str(len(AZ_CSV)), "x-ms-blob-type": "BlockBlob",
                 "ETag": '"0x8DC"', "Last-Modified": "Wed, 26 Nov 2026 12:00:00 GMT",
                 "x-ms-version": "2025-11-05", "Accept-Ranges": "bytes"}
        if method == "HEAD":
            return 200, heads, b""
        return 200, {k: v for k, v in heads.items() if k != "Content-Length"}, AZ_CSV
    return answer


_BLOB_DOWNLOAD = """
const { BlobServiceClient } = require("@azure/storage-blob");
(async () => {
  const c = BlobServiceClient.fromConnectionString(process.env.AZURE_STORAGE_CONNECTION_STRING);
  const buf = await c.getContainerClient("tests").getBlobClient("cases.csv").downloadToBuffer();
  process.stdout.write(buf.toString("utf8"));
})().catch((e) => { console.error(e); process.exit(1); });
"""

# Each request's SharedKey signature as @azure/storage-blob's own policy makes it with the real
# key (its clock set to the request's x-ms-date), from the requests on its stdin.
_SHAREDKEY_AGAIN = """
const fs = require("fs");
const path = require("path");
const mods = process.env.NODE_PATH;
const { storageSharedKeyCredentialPolicy } = require(path.join(mods,
  "@azure/storage-common/dist/commonjs/policies/StorageSharedKeyCredentialPolicyV2.js"));
const { createPipelineRequest, createHttpHeaders } = require("@azure/core-rest-pipeline");
(async () => {
  const out = [];
  const RealDate = Date;
  for (const [method, url, heads] of JSON.parse(fs.readFileSync(0, "utf8"))) {
    global.Date = class extends RealDate {
      constructor(...a) { if (a.length) super(...a); else super(heads["x-ms-date"]); } };
    const h = createHttpHeaders();
    for (const [k, v] of Object.entries(heads)) if (k !== "authorization") h.set(k, v);
    const req = createPipelineRequest({ url, method, headers: h });
    const policy = storageSharedKeyCredentialPolicy({ accountName: process.env.ACCOUNT,
      accountKey: Buffer.from(process.env.KEY, "base64") });
    await policy.sendRequest(req, async (r) => r);
    out.push(req.headers.get("authorization"));
  }
  global.Date = RealDate;
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


# Azure Blob Storage on its connection string's account key, through @azure/storage-blob itself
# (promptfoo's fromConnectionString and downloadToBuffer): its jail there holds the same
# connection string with the key a placeholder of its shape; each request reaches Azure with
# the SharedKey signature @azure/storage-blob's own policy makes with the real key.
@_needs_node
def test_azure_storages_shared_key_requests_are_signed_again(tmp_path, make_gate):
    import subprocess

    real = base64.b64encode(os.urandom(64)).decode()
    cs = (f"DefaultEndpointsProtocol=https;AccountName={AZ_ACCOUNT};AccountKey={real};"
          "EndpointSuffix=core.windows.net")
    seen: list = []
    svc = _AnyHttps(tmp_path, [AZ_HOST], _blob_answer(seen))
    try:
        g = make_gate({"azure-storage": {"AZURE_STORAGE_CONNECTION_STRING": cs}}, svc.port,
                      svc.cafile)
        given = g.given["AZURE_STORAGE_CONNECTION_STRING"]
        ph = given.split("AccountKey=")[1].split(";")[0]
        assert given == cs.replace(real, ph) and ph != real and len(ph) == len(real)
        assert len(base64.b64decode(ph)) == 64
        said = _node_run(tmp_path, g, _BLOB_DOWNLOAD, svc.cafile,
                         {"AZURE_STORAGE_CONNECTION_STRING": given})
    finally:
        svc.close()
    assert said == AZ_CSV.decode()
    assert seen and all(h["authorization"].startswith(f"SharedKey {AZ_ACCOUNT}:")
                        for _m, _u, h in seen)
    node, mods = _NODE
    again = subprocess.run([str(node), "-e", _SHAREDKEY_AGAIN], input=json.dumps(seen),
                           capture_output=True, text=True, timeout=60, check=False,
                           env={"PATH": "/usr/bin:/bin", "NODE_PATH": str(mods),
                                "ACCOUNT": AZ_ACCOUNT, "KEY": real})
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout) == [h["authorization"] for _m, _u, h in seen]
    assert _last_record(g.gate, AZ_HOST)["where"] == ["signature"]


# A GitHub Enterprise Server on its own CA, on a machine: the account's CA certificate (a file
# field) is no key: its file is sent there as it is, never stood in for, and the gate trusts it
# for that server's host alone (on its own GH_PORT too) when it speaks to it, the token put in
# there; another account's host whose certificate the same CA signed is not trusted by it.
def test_a_github_enterprise_servers_own_ca_is_trusted_for_its_host_alone(tmp_path,
                                                                           make_gate,
                                                                           monkeypatch):
    ghe, other = "ghe.example.test", "serpapi.com"
    token = "ghp_" + "e" * 36
    got = []
    svc = _Https(tmp_path, [ghe, other], lambda m, p, h, b: (
        got.append((p, h.get("Authorization"))) or (200, {}, b"{}")))
    private_ca = svc.cafile.read_text(encoding="utf-8")
    try:
        g = make_gate({"github-enterprise": {"GH_HOST": ghe, "GH_PORT": "8443",
                                             "GH_ENTERPRISE_TOKEN": token},
                       "serpapi": {"SERPAPI_API_KEY": SERP}}, svc.port, svc.cafile,
                      files={"GH_ENTERPRISE_CA_FILE": private_ca})
        # This computer's authorities do not hold the private CA.
        monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", None)
        assert private_ca not in g.plan.replacing() and private_ca not in g.plan.withheld
        (mine,) = [s for s in g.plan.swaps if s.account == "github-enterprise"]
        assert mine.ca == private_ca and mine.service.ports == ((ghe, 8443),)
        ph = g.given["GH_ENTERPRISE_TOKEN"]
        t = _connect(g, ghe, f"CONNECT {ghe}:8443 HTTP/1.1\r\nHost: {ghe}:8443\r\n\r\n"
                     .encode())
        t.sendall(f"GET /api/v3/user HTTP/1.1\r\nHost: {ghe}:8443\r\n"
                  f"Authorization: token {ph}\r\n\r\n".encode())
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
        assert got == [("/api/v3/user", f"token {token}")]
        # The same CA is not trusted for another account's host: the gate refuses to send on.
        t = _connect(g, other)
        t.sendall(f"GET /search?api_key={g.given['SERPAPI_API_KEY']} HTTP/1.1\r\n"
                  f"Host: {other}\r\n\r\n".encode())
        assert t.makefile("rb").readline() == b""
        t.close()
        assert len(got) == 1
    finally:
        svc.close()


# A connection string naming a custom Blob endpoint (BlobEndpoint=: the account's own domain,
# on 443 or a port of its own): that host is one of the account's hosts on a machine too, its
# requests through @azure/storage-blob itself signed again with the real key there; one on
# plain http is not stood in for (no key over plain text through the gate), and the run here
# reaches the endpoint's host on its own port (run.account_services).
@_needs_node
@pytest.mark.parametrize("port", [443, 8443])
def test_a_custom_blob_endpoint_is_stood_in_for(tmp_path, make_gate, monkeypatch, port):
    import subprocess

    from harness.entries import registry
    from harness.entries import run as entry_run

    host = "blobs.contoso.example"
    endpoint = f"https://{host}" + (f":{port}" if port != 443 else "")
    real = base64.b64encode(os.urandom(64)).decode()
    cs = (f"DefaultEndpointsProtocol=https;AccountName={AZ_ACCOUNT};AccountKey={real};"
          f"BlobEndpoint={endpoint};QueueEndpoint=http://queues.contoso.example")
    seen: list = []
    svc = _AnyHttps(tmp_path, [host], _blob_answer(seen))
    try:
        g = make_gate({"azure-storage": {"AZURE_STORAGE_CONNECTION_STRING": cs}}, svc.port,
                      svc.cafile)
        (swap,) = g.plan.swaps
        assert host in swap.service.hosts and "queues.contoso.example" not in swap.service.hosts
        assert swap.service.ports == (((host, port),) if port != 443 else ())
        given = g.given["AZURE_STORAGE_CONNECTION_STRING"]
        assert real not in given and f"BlobEndpoint={endpoint}" in given
        said = _node_run(tmp_path, g, _BLOB_DOWNLOAD, svc.cafile,
                         {"AZURE_STORAGE_CONNECTION_STRING": given})
    finally:
        svc.close()
    assert said == AZ_CSV.decode()
    node, mods = _NODE
    again = subprocess.run([str(node), "-e", _SHAREDKEY_AGAIN], input=json.dumps(seen),
                           capture_output=True, text=True, timeout=60, check=False,
                           env={"PATH": "/usr/bin:/bin", "NODE_PATH": str(mods),
                                "ACCOUNT": AZ_ACCOUNT, "KEY": real})
    assert again.returncode == 0, again.stderr
    assert seen and json.loads(again.stdout) == [h["authorization"] for _m, _u, h in seen]
    assert _last_record(g.gate, host)["where"] == ["signature"]
    assert any(f"CONNECT {host}:{port} ".encode() in c for c in g.out.connects)
    # Here: the endpoints' hosts on their own ports, for promptfoo (its agent mode too).
    for mid in ("promptfoo",):
        m = registry.get(mid).manifest
        monkeypatch.setattr(accounts, "env_for", lambda m: {
            "AZURE_STORAGE_CONNECTION_STRING": cs})
        assert entry_run.account_services(m) == {host: (port,),
                                                 "queues.contoso.example": (80,)}


# A request the jail did not sign with the placeholder (another key's signature) is sent on as
# it is: the gate signs nothing it was not asked to by the placeholder.
def test_a_shared_key_signature_not_the_placeholders_is_left_alone(tmp_path, make_gate):
    import hashlib
    import hmac as hmac_mod

    from harness.entries import key_sign

    real = base64.b64encode(os.urandom(64)).decode()
    cs = f"AccountName={AZ_ACCOUNT};AccountKey={real};EndpointSuffix=core.windows.net"
    seen: list = []
    svc = _AnyHttps(tmp_path, [AZ_HOST], _blob_answer(seen))
    try:
        g = make_gate({"azure-storage": {"AZURE_STORAGE_CONNECTION_STRING": cs}}, svc.port,
                      svc.cafile)
        heads = [("x-ms-date", "Wed, 26 Nov 2026 12:00:00 GMT"), ("x-ms-version", "2025-11-05")]
        text = key_sign._sharedkey_strings("GET", "/tests/cases.csv", heads, AZ_ACCOUNT)[0]
        other = base64.b64encode(hmac_mod.new(os.urandom(64), text.encode(),
                                              hashlib.sha256).digest()).decode()
        t = _connect(g, AZ_HOST)
        t.sendall(f"GET /tests/cases.csv HTTP/1.1\r\nHost: {AZ_HOST}\r\n".encode()
                  + "".join(f"{k}: {v}\r\n" for k, v in heads).encode()
                  + f"Authorization: SharedKey {AZ_ACCOUNT}:{other}\r\n\r\n".encode())
        assert t.makefile("rb").readline().startswith(b"HTTP/1.1 200")
        t.close()
    finally:
        svc.close()
    assert seen[0][2]["authorization"] == f"SharedKey {AZ_ACCOUNT}:{other}"


# Azure Blob Storage on a connection string's shared access signature: its jail there holds its
# sig as a placeholder (decoded, of its shape, encoded again); each request's query carries the
# real one here.
@_needs_node
def test_azure_storages_shared_access_signature_is_put_in_each_query(tmp_path, make_gate):
    from urllib.parse import parse_qs, quote, urlsplit

    sig = base64.b64encode(os.urandom(32)).decode()
    sas = ("sv=2022-11-02&ss=b&srt=sco&sp=rl&se=2030-01-01T00:00:00Z&spr=https&sig="
           + quote(sig, safe=""))
    cs = f"BlobEndpoint=https://{AZ_HOST}/;SharedAccessSignature={sas}"
    seen: list = []
    svc = _AnyHttps(tmp_path, [AZ_HOST], _blob_answer(seen))
    try:
        g = make_gate({"azure-storage": {"AZURE_STORAGE_CONNECTION_STRING": cs}}, svc.port,
                      svc.cafile)
        given = g.given["AZURE_STORAGE_CONNECTION_STRING"]
        assert quote(sig, safe="") not in given and given.startswith(
            f"BlobEndpoint=https://{AZ_HOST}/;SharedAccessSignature=sv=2022-11-02&ss=b&")
        said = _node_run(tmp_path, g, _BLOB_DOWNLOAD, svc.cafile,
                         {"AZURE_STORAGE_CONNECTION_STRING": given})
    finally:
        svc.close()
    assert said == AZ_CSV.decode()
    assert seen and all(parse_qs(urlsplit(u).query)["sig"] == [sig] for _m, u, _h in seen)
    assert _last_record(g.gate, AZ_HOST)["where"] == ["query"]


# Returns: (a PEM file as an Entra app's certificate is kept: its private key, then its
#   self-signed certificate; that certificate's SHA-256 thumbprint, base64url).
def _entra_cert_pem() -> tuple[str, str]:
    import datetime as dt
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "haskap-test-app")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    pem = (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
           + cert.public_bytes(serialization.Encoding.PEM).decode())
    der = cert.public_bytes(serialization.Encoding.DER)
    return pem, base64.urlsafe_b64encode(hashlib.sha256(der).digest()).rstrip(b"=").decode()


TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "66666666-7777-8888-9999-000000000000"


# Returns: The stand-in for login.microsoftonline.com (instance discovery, the tenant's OpenID
#   configuration, its token endpoint: an access token for any grant), each token request's
#   form kept in ``forms``.
def _login_answer(forms: list):
    from urllib.parse import parse_qs

    base = f"https://login.microsoftonline.com/{TENANT}"

    def answer(method, path, headers, body):
        if "discovery/instance" in path:
            doc = {"tenant_discovery_endpoint":
                   f"{base}/v2.0/.well-known/openid-configuration", "api-version": "1.1",
                   "metadata": [{"preferred_network": "login.microsoftonline.com",
                                 "preferred_cache": "login.windows.net",
                                 "aliases": ["login.microsoftonline.com", "login.windows.net",
                                             "login.microsoft.com", "sts.windows.net"]}]}
        elif "openid-configuration" in path:
            doc = {"token_endpoint": f"{base}/oauth2/v2.0/token",
                   "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                   "end_session_endpoint": f"{base}/oauth2/v2.0/logout",
                   "issuer": f"{base}/v2.0", "jwks_uri": f"{base}/discovery/v2.0/keys",
                   "response_modes_supported": ["query"]}
        else:
            forms.append({k: v[0] for k, v in parse_qs(body.decode()).items()})
            doc = {"token_type": "Bearer", "expires_in": 3599, "ext_expires_in": 3599,
                   "access_token": "eyJ0eXAiOiJKV1QifQ.eyJhdWQiOiJ0ZXN0In0.c2ln"}
        return 200, {"Content-Type": "application/json"}, json.dumps(doc).encode()
    return answer


# promptfoo's SharePoint sign-in (src/microsoftSharepoint.ts), as it makes it: the PEM file's
# private key and its certificate's SHA-256 thumbprint to MSAL's client credentials.
_SHAREPOINT_TOKEN = """
const crypto = require("crypto");
const fs = require("fs");
const { ConfidentialClientApplication } = require("@azure/msal-node");
(async () => {
  const pemContent = fs.readFileSync(process.env.SHAREPOINT_CERT_PATH, "utf8");
  const privateKeyMatch = pemContent.match(/-----BEGIN PRIVATE KEY-----[\\s\\S]+?-----END PRIVATE KEY-----/);
  const privateKey = privateKeyMatch ? privateKeyMatch[0] : pemContent;
  const certMatch = pemContent.match(/-----BEGIN CERTIFICATE-----\\n([\\s\\S]+?)\\n-----END CERTIFICATE-----/);
  const certDer = Buffer.from(certMatch[1].replace(/\\s/g, ""), "base64");
  const thumbprintSha256 = crypto.createHash("sha256").update(certDer).digest("hex").toUpperCase();
  const cca = new ConfidentialClientApplication({ auth: {
    clientId: process.env.SHAREPOINT_CLIENT_ID,
    authority: `https://login.microsoftonline.com/${process.env.SHAREPOINT_TENANT_ID}`,
    clientCertificate: { thumbprintSha256, privateKey } } });
  const got = await cca.acquireTokenByClientCredential({
    scopes: [`${process.env.SHAREPOINT_BASE_URL}/.default`] });
  process.stdout.write(got.accessToken);
})().catch((e) => { console.error(e); process.exit(1); });
"""


# SharePoint as an Entra app with its certificate, through MSAL itself: its jail there holds the
# PEM file with the real certificate (public: its thumbprint is the x5t#S256 Entra matches) and
# a private key made for the run; the client assertion MSAL signs with it (PS256) reaches the
# token endpoint signed with the real key, its header and claims as MSAL made them.
@_needs_node
def test_sharepoints_certificate_assertion_is_signed_again_with_the_real_key(tmp_path,
                                                                            make_gate):
    import jwt
    from cryptography.hazmat.primitives import serialization

    pem, thumb = _entra_cert_pem()
    forms: list = []
    svc = _AnyHttps(tmp_path, ["login.microsoftonline.com"], _login_answer(forms))
    try:
        g = make_gate({"sharepoint": {"SHAREPOINT_BASE_URL": "https://haskap.sharepoint.com",
                                      "SHAREPOINT_TENANT_ID": TENANT,
                                      "SHAREPOINT_CLIENT_ID": CLIENT,
                                      "SHAREPOINT_CERT_PATH": pem}}, svc.port, svc.cafile,
                      files={"SHAREPOINT_CERT_PATH": pem})
        stand_in = g.plan.replacing()[pem]
        key_block = pem.split("-----BEGIN CERTIFICATE-----")[0].strip()
        cert_block = "-----BEGIN CERTIFICATE-----" + pem.split("-----BEGIN CERTIFICATE-----")[1]
        # Its certificate as it is; its private key one made for the run, of the same kind.
        assert cert_block in stand_in and key_block not in stand_in
        assert stand_in.startswith("-----BEGIN PRIVATE KEY-----")
        (tmp_path / "app.pem").write_text(stand_in, encoding="utf-8")
        token = _node_run(tmp_path, g, _SHAREPOINT_TOKEN, svc.cafile, {
            "SHAREPOINT_CERT_PATH": str(tmp_path / "app.pem"), "SHAREPOINT_TENANT_ID": TENANT,
            "SHAREPOINT_CLIENT_ID": CLIENT,
            "SHAREPOINT_BASE_URL": "https://haskap.sharepoint.com"})
    finally:
        svc.close()
    assert token.startswith("eyJ")
    (form,) = forms
    assert form["client_assertion_type"] == \
        "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
    sent = form["client_assertion"]
    head = jwt.get_unverified_header(sent)
    assert head["alg"] == "PS256" and head["x5t#S256"] == thumb
    real_pub = serialization.load_pem_private_key(pem.encode(), None).public_key()
    # (MSAL rounds its clock to the nearest second: a moment's leeway.)
    claims = jwt.decode(sent, real_pub, algorithms=["PS256"], leeway=5,
                        audience=f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token")
    assert claims["iss"] == claims["sub"] == CLIENT
    assert _last_record(g.gate, "login.microsoftonline.com")["accounts"] == ["sharepoint"]


# promptfoo's Azure Blob Storage as an Entra app (azureBlob.ts: DefaultAzureCredential, whose
# EnvironmentCredential reads AZURE_TENANT_ID, AZURE_CLIENT_ID and AZURE_CLIENT_SECRET).
_ENTRA_TOKEN = """
const { DefaultAzureCredential } = require("@azure/identity");
(async () => {
  const got = await new DefaultAzureCredential().getToken("https://storage.azure.com/.default");
  process.stdout.write(got.token);
})().catch((e) => { console.error(e); process.exit(1); });
"""


# An Entra app's client secret, through @azure/identity itself: its jail there holds a
# placeholder; the client credentials grant reaches the token endpoint with the real secret.
@_needs_node
def test_an_entra_apps_client_secret_is_put_in_its_token_request(tmp_path, make_gate):
    secret = "Qx8Q~REALsecret0123456789abcdefABCDEF.-_"
    forms: list = []
    svc = _AnyHttps(tmp_path, ["login.microsoftonline.com"], _login_answer(forms))
    try:
        g = make_gate({"azure-app": {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT,
                                     "AZURE_CLIENT_SECRET": secret}}, svc.port, svc.cafile)
        ph = g.given["AZURE_CLIENT_SECRET"]
        assert ph != secret and g.given["AZURE_TENANT_ID"] == TENANT
        token = _node_run(tmp_path, g, _ENTRA_TOKEN, svc.cafile, {
            "AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT, "AZURE_CLIENT_SECRET": ph})
    finally:
        svc.close()
    assert token.startswith("eyJ")
    assert [f["client_secret"] for f in forms] == [secret]
    assert _last_record(g.gate, "login.microsoftonline.com")["where"] == ["body"]


# ---- HTTP/2 request bodies

# A JSON body that takes the key, over HTTP/2 (a service whose client speaks it): the request is
# read whole, the key put in its documented field, its content-length made again; the h2
# library on both ends.
def test_an_http2_request_body_takes_the_key_in_its_documented_field(tmp_path, make_gate,
                                                                    monkeypatch):
    import h2.config
    import h2.connection
    import h2.events
    from cryptography.hazmat.primitives import serialization

    host = "api.tavily.com"
    monkeypatch.setitem(intercept.SERVICES, "tavily", intercept.Service(
        (host,), body=("api_key",), h2=True))
    ca_key, ca_name, ca = intercept._authority()
    cafile = tmp_path / "h2-ca.pem"
    cafile.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    pem = tmp_path / "h2-leaf.pem"
    pem.write_bytes(intercept._leaf(ca_key, ca_name, host))
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(pem)
    sctx.set_alpn_protocols(["h2"])
    lsock = socket.create_server(("127.0.0.1", 0))
    got = {}

    def serve():
        c, _ = lsock.accept()
        t = sctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False))
        conn.initiate_connection()
        t.sendall(conn.data_to_send())
        body = b""
        while True:
            data = t.recv(65536)
            if not data:
                return
            for e in conn.receive_data(data):
                if isinstance(e, h2.events.RequestReceived):
                    got["headers"] = dict(e.headers)
                elif isinstance(e, h2.events.DataReceived):
                    body += e.data
                    conn.acknowledge_received_data(e.flow_controlled_length, e.stream_id)
                elif isinstance(e, h2.events.StreamEnded):
                    got["body"] = body
                    conn.send_headers(e.stream_id, [(":status", "200"),
                                                    ("content-length", "2")])
                    conn.send_data(e.stream_id, b"ok", end_stream=True)
            t.sendall(conn.data_to_send())

    threading.Thread(target=serve, daemon=True).start()
    try:
        g = make_gate({"tavily": {"TAVILY_API_KEY": TAVILY}}, lsock.getsockname()[1], cafile)
        ph = g.given["TAVILY_API_KEY"]
        s = unix_client.connect(str(g.gate.path))
        s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(1)
        cctx = ssl.create_default_context(cafile=g.ca)
        cctx.set_alpn_protocols(["h2"])
        t = cctx.wrap_socket(winsock_unix.tls_ready(s), server_hostname=host)
        assert t.selected_alpn_protocol() == "h2"
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True))
        conn.initiate_connection()
        body = json.dumps({"api_key": ph, "query": ph}).encode()
        conn.send_headers(1, [(":method", "POST"), (":path", "/search"), (":scheme", "https"),
                              (":authority", host), ("content-type", "application/json"),
                              ("content-length", str(len(body)))])
        conn.send_data(1, body[:10])
        conn.send_data(1, body[10:], end_stream=True)
        t.sendall(conn.data_to_send())
        status, answer = None, b""
        while status is None or not answer:
            data = t.recv(65536)
            if not data:
                break
            for e in conn.receive_data(data):
                if isinstance(e, h2.events.ResponseReceived):
                    status = dict(e.headers)[b":status"]
                elif isinstance(e, h2.events.DataReceived):
                    answer += e.data
            t.sendall(conn.data_to_send())
        t.close()
    finally:
        lsock.close()
    assert status == b"200" and answer == b"ok"
    sent = json.loads(got["body"])
    assert sent == {"api_key": TAVILY, "query": ph}
    assert got["headers"][b"content-length"] == str(len(got["body"])).encode()
    rec = _last_record(g.gate, host)
    assert rec["path"] == "/search" and "body" in rec["where"]


# What an HTTP/2 client says in fields that a proxy before the service could read as others goes no further.
@pytest.mark.parametrize(("fields", "trailers"), [
    ([("Content-Length", "50")], []), ([("content-length ", "50")], []), ([("x", "1\r\nTransfer-Encoding: chunked")], []),
    ([(":path", "/other")], []), ([], [("X Y", "1")]), ([], [(":path", "/other")]), ([], [("x", "1\n")]), ([("x-a", "1")], [("x-b", "2")])])
def test_an_http2_requests_fields_are_read_by_all_alike(fields, trailers):
    import h2.config
    import h2.connection
    import h2.events

    from harness.entries import key_h2

    class Plain:                                   # (As a TLS socket, which relay asks what it holds.)
        def __init__(self, s):
            self.fileno, self.recv, self.sendall, self.pending = s.fileno, s.recv, s.sendall, lambda: 0

    client, cli = socket.socketpair()
    srv, service = socket.socketpair()
    went = threading.Thread(target=lambda: (key_h2.relay(Plain(cli), Plain(srv), [], lambda p, *_: p, lambda _n, v, *_: v, lambda *_: None),
                                            cli.close(), srv.close()), daemon=True)
    went.start()
    conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, validate_outbound_headers=False, normalize_outbound_headers=False))
    conn.initiate_connection()
    conn.send_headers(1, [(":method", "POST"), (":path", "/a"), (":scheme", "https"), (":authority", "a.example"), *fields])
    conn.send_data(1, b"hi", end_stream=not trailers)
    if trailers:
        conn.send_headers(1, trailers, end_stream=True)
    client.sendall(conn.data_to_send())
    at, got = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, validate_inbound_headers=False)), []
    at.initiate_connection()
    service.settimeout(3)
    while data := service.recv(65536):
        got += at.receive_data(data)
        if any(isinstance(e, h2.events.StreamEnded) for e in got):
            break
    client.close()
    service.close()
    went.join(5)
    ordinary = fields == [("x-a", "1")]
    assert any(isinstance(e, h2.events.StreamEnded) for e in got) is ordinary
    assert [n for e in got if isinstance(e, (h2.events.RequestReceived, h2.events.TrailersReceived)) for n, _v in e.headers if n[:1] != b":"] == (
        [b"x-a", b"x-b"] if ordinary else [])


# ---- OMERO: ZeroC Ice's Glacier2 login

OMERO_PW = "omeroREALpassword-0123456789"


# Returns: The Python of Scientific Skills' omero environment (omero-py on ZeroC IcePy 3.6.5),
#   where ./setup.sh installed it; None when it is not here.
def _icepy() -> str | None:
    from tests.support.claude_fixture import toolchains_root

    for py in sorted(Path(toolchains_root()).glob("entries/scientific-skills/*/envs/omero/bin/"
                                                   "python")):
        import subprocess

        if subprocess.run([str(py), "-c", "import Ice, Glacier2"], capture_output=True,
                          check=False).returncode == 0:
            return str(py)
    return None


# A Glacier2 router standing in for an OMERO server (TLS with a certificate of its own, as an
# OMERO server's is self-signed): ValidateConnection first, then each request recorded and
# answered with a null session proxy.
class _Glacier2(_Svc):

    def __init__(self, tmp: Path, host: str) -> None:
        self.requests: list[bytes] = []
        super().__init__(tmp, [host])

    def _one(self, c):
        try:
            t = self.ctx.wrap_socket(winsock_unix.tls_ready(c), server_side=True)
            t.sendall(b"IceP\x01\x00\x01\x00\x03\x00" + struct.pack("<i", 14))
            f = t.makefile("rb")
            while True:
                head = f.read(14)
                if len(head) < 14:
                    return
                body = f.read(struct.unpack("<i", head[10:14])[0] - 14)
                if head[8] == 4:                    # CloseConnection: closed, as Ice does
                    return t.close()
                if head[8] != 0:
                    continue
                self.requests.append(head + body)
                reply = body[:4] + b"\x00" + struct.pack("<i", 8) + b"\x01\x01\x00\x00"
                t.sendall(b"IceP\x01\x00\x01\x00\x02\x00" + struct.pack("<i", 14 + len(reply))
                          + reply)
        except (OSError, ssl.SSLError):
            pass


# A transparent jail's forwarder (harness.platform.linux.netjail_forward) for one connection's
# address: each connection to this listener asks the gate for ``address``:``port`` with the name
# its look-up gave beside it (X-Haskap-Name), then is piped.
class _Transparent:

    def __init__(self, gate_path, address: str, port: int, name: str) -> None:
        self.gate_path, self.ask = str(gate_path), (
            f"CONNECT {address}:{port} HTTP/1.1\r\nHost: {address}:{port}\r\n"
            f"X-Haskap-Name: {name}\r\n\r\n").encode()
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        from harness.entries.intercept import _splice

        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            up = unix_client.connect(self.gate_path)
            up.sendall(self.ask)
            got = b""
            while b"\r\n\r\n" not in got:
                got += up.recv(1)
            threading.Thread(target=_splice, args=(c, up), daemon=True).start()

    def close(self):
        self.srv.close()


# omero-py's own Ice runtime (IcePy 3.6.5, the jail's client there; its jail's network the
# public web's, transparent) signs in to the Glacier2 router with the placeholder through the
# gate; the router here receives createSession with the real password, the message's framing
# made again.
@pytest.mark.parametrize("field", ["OMERO_PASSWORD", "OMERO_SESSION_KEY"])
def test_omeros_glacier2_login_takes_the_password_here(tmp_path, make_gate, field):
    import subprocess

    from harness.entries import key_wire

    py = _icepy()
    if py is None:
        pytest.skip("Scientific Skills' omero environment (IcePy) is not installed here")
    host = "omero.example.org"
    router = _Glacier2(tmp_path, host)
    fwd = None
    try:
        g = make_gate({"omero": {"OMERO_HOST": host, "OMERO_USER": "alice", field: OMERO_PW}},
                      router.port, router.cafile)
        ph = g.given[field]
        assert ph != OMERO_PW
        # (The address the jail's resolver looked the name up as, here: RESOLVE.)
        g.gate._named["203.0.113.7"] = host
        fwd = _Transparent(g.gate.path, "203.0.113.7", 4064, host)
        user = "alice" if field == "OMERO_PASSWORD" else ph
        script = (
            "import sys, Ice, Glacier2\n"
            "d = Ice.InitializationData(); d.properties = Ice.createProperties()\n"
            "for k, v in (('Ice.Plugin.IceSSL', 'IceSSL:createIceSSL'),"
            " ('IceSSL.VerifyPeer', '0'), ('Ice.Default.Timeout', '20000')):\n"
            "    d.properties.setProperty(k, v)\n"
            "ic = Ice.initialize(d)\n"
            f"r = Glacier2.RouterPrx.uncheckedCast(ic.stringToProxy("
            f"'OMERO.Glacier2/router:ssl -p {fwd.port} -h 127.0.0.1'))\n"
            "print(r.createSession(sys.argv[1], sys.argv[2], {'omero.agent': 'OMERO.py'}))\n"
            "ic.destroy()\n")
        done = subprocess.run([py, "-I", "-c", script, user, ph], capture_output=True,
                              text=True, timeout=60, check=False)
    finally:
        if fwd is not None:
            fwd.close()
        router.close()
    assert done.returncode == 0 and done.stdout.strip() == "None", done.stderr[-2000:]
    (msg,) = router.requests
    seen = []
    key_wire.ice_login(msg[:14], msg[14:], lambda text, how: seen.append(text) or text)
    want = ["alice", OMERO_PW] if field == "OMERO_PASSWORD" else [OMERO_PW, OMERO_PW]
    assert seen == want and ph.encode() not in msg
    assert b"omero.agent" in msg and struct.unpack("<i", msg[10:14])[0] == len(msg)
    rec = _last_record(g.gate, host)
    assert rec["method"] == "ICE" and rec["accounts"] == ["omero"]


# An account whose service is spoken to without TLS, at an http:// address or a container registry of the person's own network:
#   a program of the run that names an address of its own choosing as the service's gets no key sent there. The service's own
#   address does, whether the account gives it, or its name leads there (asked for here before or not).
@pytest.mark.parametrize("its", ["chat.local", "10.0.0.5"])
@pytest.mark.parametrize("kind", ["plain", "registry"])
def test_a_key_without_tls_goes_to_no_address_the_run_names_itself(tmp_path, kind, its):
    looked_up, seen, srv = [], [], socket.create_server(("127.0.0.1", 0))

    def serve():
        with contextlib.suppress(OSError):
            while True:
                c, _ = srv.accept()
                got = b""
                while b"\r\n\r\n" not in got and (more := c.recv(65536)):
                    got += more
                seen.append(got)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                c.close()

    def way_out():
        with contextlib.suppress(OSError):
            while True:
                c, _ = out.accept()
                threading.Thread(target=one, args=(c,), daemon=True).start()

    def one(c):
        head = b""
        while b"\r\n\r\n" not in head and (more := c.recv(1)):
            head += more
        if head.startswith(b"RESOLVE "):
            looked_up.append(head.split(b" ")[1])
            c.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n["10.0.0.9"]')
            return c.close()
        up = socket.create_connection(srv.getsockname())
        c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        return intercept._splice(c, up)

    out = winsock_unix.unix_listen(str(tmp_path / "w.sock"), 8)
    for of in (serve, way_out):
        threading.Thread(target=of, daemon=True).start()
    port = 8065 if kind == "plain" else 443
    swap = intercept.Swap("STAND-IN-0000000000", "REAL-KEY-0000000000", "a", ("A",), intercept.Service(
        hosts=(its,), plain=((its, 8065),) if kind == "plain" else (),
        ports=((its, 8065),) if kind == "plain" else (), registry=kind == "registry"))
    gate = intercept.KeyGate(tmp_path / "w.sock", [swap], parent=tmp_path, holder="the run's sandbox")

    def ask(*head: str) -> bytes:
        before, s = len(seen), unix_client.connect(str(gate.path))
        s.settimeout(5)
        s.sendall(("\r\n".join(head) + "\r\n\r\n").encode())
        got = b""
        with contextlib.suppress(OSError):
            while b"\r\n\r\n" not in got and (more := s.recv(65536)):
                got += more
            if not head[0].startswith("RESOLVE"):
                s.sendall(b"GET /x HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer STAND-IN-0000000000\r\n\r\n")
                s.recv(65536)
        s.close()
        return b"".join(seen[before:])

    redirected = f"X-Haskap-Name: {its}"       # (As a jail whose connections are redirected names what its client asked for.)
    try:
        assert b"REAL-KEY" in ask(f"CONNECT {its}:{port} HTTP/1.1")
        for other in ("6.6.6.6", "10.0.0.66", "[2001:db8::1]"):
            assert b"REAL-KEY" not in ask(f"CONNECT {other}:{port} HTTP/1.1", redirected), other
        if its == "chat.local":
            assert b"REAL-KEY" in ask(f"CONNECT 10.0.0.9:{port} HTTP/1.1", redirected) and set(looked_up) == {b"chat.local"}
            looked_up.clear()
            ask("RESOLVE chat.local HTTP/1.1")
            assert b"REAL-KEY" in ask(f"CONNECT 10.0.0.9:{port} HTTP/1.1", redirected) and looked_up == [b"chat.local"]
            assert b"REAL-KEY" not in ask(f"CONNECT 6.6.6.6:{port} HTTP/1.1", redirected)
    finally:
        for x in (gate, out, srv):
            x.close()


# A registry that names, for its tokens, a host of the person's network is given the login there over TLS alone.
def test_a_registrys_token_host_has_no_login_without_tls(tmp_path):
    swap = intercept.Swap("STAND-IN", "REAL", "a", ("A",), intercept.Service(hosts=("registry.local",), registry=True))
    gate = intercept.KeyGate(tmp_path / "w.sock", [swap], parent=tmp_path, holder="the run's sandbox")
    try:
        for realm, its in (("http://auth.local/token", []), ("https://auth.local/token", [swap])):
            gate._realm([swap], f'Bearer realm="{realm}",service="x"')
            assert gate._on("auth.local") == its
    finally:
        gate.close()
    a, b = socket.socketpair()
    way_out, far = socket.socketpair()
    far.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    sent = []
    gate._exchange = lambda *_a: sent.append("login")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(intercept.unix_client, "connect", lambda _at: way_out)
        b.sendall(b"GET /token HTTP/1.1\r\n\r\n")
        gate._stand_in(a, b"CONNECT auth.local:443 HTTP/1.1\r\n\r\n", "auth.local")
    assert sent == []
    for x in (a, b, way_out, far):
        x.close()
