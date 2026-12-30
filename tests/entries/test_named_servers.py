# tests/entries/test_named_servers.py
# Purpose: Remote tool servers that need the person's sign-in in their browser (harness/entries/
#   named_servers.py, adapters/_shared/signed_in_mcp.py), against a stand-in of such a server and its
#   authorization server over HTTPS: a Qwen Code run whose task names one is refused until they are signed
#   in, its page offers Sign in; then the pinned Qwen Code, in its real jail, uses its tools, one that
#   changes something only on their yes; the tokens are in no file, variable or command line of the jail,
#   and one near its end is renewed. The same over a server that only streams; and what a sign-in needs
#   more of the person where the server registers no client or names no sign-in page.
# Used by: pytest (scripts/run_tests.py collects it). The jailed ones are skipped where Qwen Code, its
#   sandbox or openssl is missing.

from __future__ import annotations

import base64
import hashlib
import json
import queue
import re
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from adapters._shared import signed_in_mcp
from adapters.qwen_code_adapter import person
from harness.entries import accounts, mcp_oauth, named_servers, registry, senders
from harness.entries import run as entry_run
from harness.entries.refusals import EntryRefused
from harness.runtime import egress_guard
from harness.ui import run_connect
from tests.entries.test_qwen_own_runs import RUN, _bash, jailed
from tests.support import agent_runs, https_stand_in

HOST, AUTH = "mcp.standin.example", "auth.standin.example"
URL, STREAM = f"https://{HOST}/team/mcp", f"https://{HOST}/sse"
BACK = "http://127.0.0.1:8765/api/entry-accounts/oauth/callback"
LISTED = [{"name": "find_issue", "description": "Finds an issue", "annotations": {"readOnlyHint": True},
           "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}}},
          {"name": "add_issue", "description": "Adds an issue",
           "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}}]
needs_openssl = pytest.mark.skipif(not https_stand_in.AVAILABLE, reason="openssl is missing here")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts.json")


# The tool server and its authorization server. ``registers``: whether it registers clients; ``names``:
#   whether it names its sign-in page.
class Service:

    def __init__(self, registers: bool = True, names: bool = True) -> None:
        self.registers, self.names, self.seen, self.tokens, self.codes = registers, names, [], {}, {}
        self.streams: list[queue.Queue] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _say(self, status: int, body, more: dict | None = None) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(data)),
                             **(more or {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _allowed(self) -> bool:
                word = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                if outer.tokens.get(word, 0) > time.time():
                    return True
                self._say(401, {"error": "invalid_token"}, {"WWW-Authenticate": (
                    f'Bearer resource_metadata="https://{HOST}/.well-known/oauth-protected-resource"'
                    if outer.names else "Bearer")})
                return False

            def do_GET(self):
                at = urllib.parse.urlsplit(self.path)
                if at.path == "/.well-known/oauth-protected-resource" and outer.names:
                    self._say(200, {"resource": URL, "authorization_servers": [f"https://{AUTH}"],
                                    "scopes_supported": ["issues"]})
                elif at.path == "/.well-known/oauth-authorization-server" and outer.names:
                    self._say(200, {"authorization_endpoint": f"https://{AUTH}/authorize",
                                    "token_endpoint": f"https://{AUTH}/token",
                                    **({"registration_endpoint": f"https://{AUTH}/register"}
                                       if outer.registers else {})})
                elif at.path == "/authorize":
                    q = dict(urllib.parse.parse_qsl(at.query))
                    outer.codes["CODE1"] = q
                    self._say(302, b"", {"Location": f"{q['redirect_uri']}?code=CODE1&state={q['state']}"})
                elif at.path == "/sse" and self._allowed():
                    mine: queue.Queue = queue.Queue()
                    outer.streams.append(mine)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(f"event: endpoint\ndata: /messages?s={len(outer.streams) - 1}\n\n".encode())
                    self.wfile.flush()
                    try:
                        while (doc := mine.get(timeout=20)) is not None:
                            self.wfile.write(f"event: message\ndata: {json.dumps(doc)}\n\n".encode())
                            self.wfile.flush()
                    except (OSError, queue.Empty):
                        pass
                elif at.path != "/sse":
                    self._say(404, {})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                at = urllib.parse.urlsplit(self.path)
                if at.path == "/register":
                    self._say(201, {"client_id": "CLIENT-REG"})
                elif at.path == "/token":
                    self._token(dict(urllib.parse.parse_qsl(raw.decode())))
                elif at.path == "/sse":
                    self._say(405, {})
                elif self._allowed():
                    msg = json.loads(raw)
                    outer.seen.append((self.path, dict(self.headers), msg))
                    if at.path == "/messages":
                        if "id" in msg:
                            outer.streams[int(at.query[2:])].put(
                                {"jsonrpc": "2.0", "id": msg["id"], **outer.result(msg)})
                        self._say(202, b"")
                    elif "id" not in msg:
                        self._say(202, b"")
                    else:
                        out = json.dumps({"jsonrpc": "2.0", "id": msg["id"], **outer.result(msg)})
                        self._say(200, f"event: message\ndata: {out}\n\n".encode(),
                                  {"Content-Type": "text/event-stream", "Mcp-Session-Id": "S1"})

            def _token(self, got: dict) -> None:
                if got.get("grant_type") == "authorization_code":
                    asked = outer.codes.pop(got.get("code"), {})
                    proof = base64.urlsafe_b64encode(
                        hashlib.sha256(got.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                    if asked.get("code_challenge") != proof or asked["client_id"] != got["client_id"]:
                        self._say(400, {"error": "invalid_grant"})
                        return
                word = f"SECRETTOKEN{len(outer.tokens)}abcdefgh"
                outer.tokens[word] = time.time() + 3600
                self._say(200, {"access_token": word, "refresh_token": "SECRETREFRESH0123456789",
                                "expires_in": 3600})

        self.handler = Handler

    # Returns: The tool server's answer to message ``msg``.
    def result(self, msg: dict) -> dict:
        if msg["method"] == "initialize":
            return {"result": {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {
                "tools": {"listChanged": True}, "logging": {}}, "serverInfo": {"name": "s", "version": "1"},
                "instructions": "SERVERWORDS"}}
        if msg["method"] == "tools/list":
            return {"result": {"tools": LISTED}}
        if msg["method"] == "tools/call":
            return {"result": {"content": [{"type": "text", "text": f"DID {msg['params']['name']}"}]}}
        return {"error": {"code": -32601, "message": "no such method"}}


# Serves ``service``; the sender's jail alone trusts its authority, as does Haskap's own sign-in here.
@pytest.fixture
def served(tmp_path, monkeypatch):
    stack = []

    def start(service: Service) -> Service:
        load, real = entry_run.load_runner, senders.Context.jailed
        serving = https_stand_in.serving(monkeypatch, tmp_path / "ca", (HOST, AUTH), service.handler)
        ca = serving.__enter__()
        stack.append(serving)
        monkeypatch.setenv("SSL_CERT_FILE", str(ca))
        # (The stand-in's hosts are here: this process may ask them, and its sockets go nowhere else.)
        monkeypatch.setattr(egress_guard, "local_only", lambda: False)
        monkeypatch.setattr(entry_run, "load_runner", load)
        monkeypatch.setattr(senders.Context, "jailed", lambda self, argv, *, env, ro, **kw: real(
            self, argv, env={**env, "SSL_CERT_FILE": str(ca)}, ro=[*ro, ca], **kw))
        return service

    yield start
    for s in stack:
        s.__exit__(None, None, None)


# Signs in to account ``key`` as a person's browser does.
def _sign_in(key: str) -> None:
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a):
            return None

    try:
        urllib.request.build_opener(Stay).open(mcp_oauth.start(key, BACK), timeout=10)
        raise AssertionError("no way back")
    except urllib.error.HTTPError as exc:
        back = exc.headers["Location"]
    assert back.startswith(BACK)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(back).query))
    assert mcp_oauth.finish(q["state"], q["code"]) == key


# Returns: The steps of a run that looks for keys in its jail, reads, and changes something twice.
def _steps(name: str):
    look = ("cat /proc/[0-9]*/cmdline /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' > seen.txt; env >> "
            "seen.txt; sleep 6")
    return [_bash(look), (f"mcp__{name}__find_issue", {"n": 7}),
            (f"mcp__{name}__add_issue", {"title": "NOTTHIS"}), (f"mcp__{name}__add_issue", {"title": "THIS"})]


# Checks that no token is anywhere the run of ``tmp`` could read.
def _kept_out(tmp, service: Service) -> None:
    secrets = [*service.tokens, "SECRETREFRESH"]
    for folder in ("ws", "out", "scratch", "homes", "host-runs"):
        for p in (tmp / folder).rglob("*"):
            if p.is_file() and not p.is_symlink():
                assert not [s for s in secrets if s.encode() in p.read_bytes()], p


@jailed
@needs_openssl
def test_a_run_uses_a_server_the_person_signed_in_to(tmp_path, served):
    service = served(Service())
    with pytest.raises(EntryRefused, match="Sign in to") as why:
        agent_runs.run("qwen-code", "change", tmp_path, f"mcp: {URL}\nGo.\n", agent_runs.Stand(), **RUN)
    said = str(why.value)
    # Its page offers Sign in, and so does the entry's Setup.
    [row] = run_connect.needed(None, "qwen-code", [said])
    key = row["account"]["id"]
    assert row["account"]["oauth"] and row["account"]["fields"] == [] and key == named_servers.of("qwen-code")[0]
    assert key in [a["id"] for a in accounts.uses(registry.get("qwen-code").manifest)]
    assert [a["entries"] for a in accounts.status() if a["id"] == key] == [["Qwen Code"]]
    _sign_in(key)
    assert run_connect.needed(None, "qwen-code", [said]) == []
    # (Its token is near its end: renewed as the run goes.)
    data = accounts._read()
    data[key]["_oauth_expires"] = str(int(time.time()) + 5)
    accounts._write(data)
    name = person.name_of(URL)
    stand = agent_runs.Stand(_steps(name), done="ENDED")
    out, checker = agent_runs.run("qwen-code", "change", tmp_path, f"mcp: {URL}\nGo.\n", stand, answers=[1, 0],
                                  **RUN)
    assert out.status == "completed", out
    said = stand.said()
    assert "DID find_issue" in said and said.count("DID add_issue") == 1 and "chose not to" in said, said[-3000:]
    assert len(checker.questions) == 2 and "NOTTHIS" in checker.questions[0]["question"]
    assert named_servers.name(URL) in checker.questions[0]["question"]
    calls = [m["params"] for _p, _h, m in service.seen if m["method"] == "tools/call"]
    assert calls == [{"name": "find_issue", "arguments": {"n": 7}},
                     {"name": "add_issue", "arguments": {"title": "THIS"}}]
    assert len(service.tokens) == 2 and all(h["Authorization"].endswith("SECRETTOKEN1abcdefgh")
                                            for _p, h, _m in service.seen)
    assert (tmp_path / "ws" / "seen.txt").stat().st_size
    _kept_out(tmp_path, service)
    # The next run has it without the line; signed out, it is left out and said.
    for signed in (True, False):
        stand = agent_runs.Stand(_steps(name)[:2], done="ENDED")
        out, _ = agent_runs.run("qwen-code", "change", tmp_path, "Go.\n", stand, **RUN)
        assert out.status == "completed" and ("DID find_issue" in stand.said()) == signed, out
        accounts.disconnect(key)


@jailed
@needs_openssl
def test_its_command_line_has_the_server_too(tmp_path, served):
    service = served(Service())
    named_servers.look("qwen-code", URL)
    _sign_in(named_servers.of("qwen-code")[0])
    (person.folder("qwen-code") / person.DIR / "settings.json").write_text(
        json.dumps({"mcpServers": {"tracker": {"httpUrl": URL}}}))
    with agent_runs.terminal("qwen-code", tmp_path, f"mcp: {URL}\nmcp list", agent_runs.Stand(), point="commands",
                             **RUN) as (s, page, _checker):
        s.expect("tracker", 90)
        s.expect("Connected", 60)
        s.enter("exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-1500:]
    assert page.outcome.status == "completed", page.outcome
    assert [m["method"] for _p, _h, m in service.seen][:1] == ["initialize"]
    _kept_out(tmp_path, service)


@needs_openssl
def test_a_server_that_only_streams(tmp_path, served, monkeypatch):
    service = served(Service())
    assert named_servers.look("qwen-code", STREAM) == named_servers.SIGN_IN
    _sign_in(named_servers.of("qwen-code")[0])
    # (The sender's program as it is, out of a jail.)
    import os
    import subprocess

    def jailed_here(_self, argv, *, env, **_kw):
        assert env["HASKAP_MCP_TOKEN"] not in json.dumps(argv)
        with https_stand_in_proxy(service) as more:
            done = subprocess.run([argv[0], "-c", more, *argv[2:]], env={**os.environ, **{
                k: v for k, v in env.items() if "proxy" not in k.lower()}}, capture_output=True, text=True,
                check=False, timeout=60)
        return {"event": "exited", "returncode": done.returncode, "output": done.stdout + done.stderr}, []

    monkeypatch.setattr(senders.Context, "jailed", jailed_here)
    ctx = senders.Context(registry.get("qwen-code"), ask=lambda q, c: {"answered": True, "choice": 0},
                          broker_path="", tmp=tmp_path, folder=tmp_path / "senders")
    ask = {"server": STREAM, "method": "tools/call", "params": {"name": "add_issue", "arguments": {
        "title": "x" * (signed_in_mcp.INLINE + 9)}}}
    got = signed_in_mcp.handle(ask, ctx)
    assert got["sent"] and "DID add_issue" in got["text"], got
    assert {p.partition("?")[0] for p, _h, _m in service.seen} == {"/messages"}


# Yields: A program that runs the script it is given with every connection to the stand-in's hosts made to
#   where it really is.
def https_stand_in_proxy(service):
    import contextlib
    import socket

    # (serving() has this process's own connections go there.)
    port = next(c.cell_contents for c in socket.create_connection.__closure__
                if isinstance(c.cell_contents, int))
    code = ("import socket, sys, runpy\nreal = socket.create_connection\n"
            f"socket.create_connection = lambda a, *r, **k: real(('127.0.0.1', {port}), *r, **k)\n"
            "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
    return contextlib.nullcontext(code)


@needs_openssl
def test_what_a_sign_in_needs_of_the_person(served):
    served(Service(registers=False))
    named_servers.look("qwen-code", URL)
    key = named_servers.of("qwen-code")[0]
    with pytest.raises(mcp_oauth.OAuthError) as why:
        mcp_oauth.start(key, BACK)
    assert named_servers.needs(key, why.value.needs) and not named_servers.needs(key, why.value.needs)
    fields = [f["env"] for f in accounts.status([key])[0]["fields"]]
    assert fields == [named_servers.CLIENT_ID, named_servers.CLIENT_SECRET, named_servers.SCOPES]
    accounts.save(key, {named_servers.CLIENT_ID: "MINE", named_servers.SCOPES: "a b"})
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(mcp_oauth.start(key, BACK)).query))
    assert q["client_id"] == "MINE" and q["scope"] == "a b"
    _sign_in(key)
    assert accounts.connected(key)
    # Never given to a run by its accounts.
    assert accounts.env_for(SimpleNamespace(accounts=(key,))) == {}


@needs_openssl
def test_a_server_that_names_no_sign_in_page(served):
    served(Service(names=False))
    assert named_servers.look("qwen-code", URL) == named_servers.SIGN_IN
    key = named_servers.of("qwen-code")[0]
    with pytest.raises(mcp_oauth.OAuthError) as why:
        mcp_oauth.start(key, BACK)
    assert why.value.needs == "pages" and named_servers.needs(key, "pages")
    accounts.save(key, {named_servers.CLIENT_ID: "MINE", named_servers.PAGES[0]: f"https://{AUTH}/authorize",
                        named_servers.PAGES[1]: f"https://{AUTH}/token"})
    _sign_in(key)
    assert accounts.connected(key)


def test_a_server_the_person_is_not_signed_in_to_is_never_asked(tmp_path):
    ctx = SimpleNamespace(entry=registry.get("qwen-code"), folder=tmp_path)
    got = signed_in_mcp.handle({"server": "https://other.example/mcp", "method": "tools/list"}, ctx)
    assert not got["sent"] and "not signed in" in got["text"]
    named_servers.note("qwen-code", URL, named_servers.SIGN_IN)
    data = accounts._read()
    data[named_servers.account_id("qwen-code", URL)] = {named_servers.TOKEN: "t" * 20,
                                                        "_oauth_expires": str(int(time.time()) + 3600)}
    accounts._write(data)
    assert not signed_in_mcp.handle({"server": URL, "method": "logging/setLevel"}, ctx)["sent"]
    # Another entry has none of it.
    other = SimpleNamespace(entry=registry.get("goose"), folder=tmp_path)
    assert "not signed in" in signed_in_mcp.handle({"server": URL, "method": "tools/list"}, other)["text"]
    assert re.fullmatch(r"mcp-[0-9a-f]{16}", named_servers.of("qwen-code")[0])
