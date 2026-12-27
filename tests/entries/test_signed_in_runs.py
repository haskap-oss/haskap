# tests/entries/test_signed_in_runs.py
# Purpose: Tests that an account the person signed in to works for a whole run
#   (harness/entries/intercept.py signed_in and KeyGate, mcp_oauth.fresh): Codex, driven by a scripted model
#   in its real jail with a skill pack, uses the pack's remote MCP server, whose sign-in ends between
#   two of its calls. The server is a stand-in that takes only the token of the moment. No command of the run
#   sees a token.
# Used by: pytest.

from __future__ import annotations

import json
import shutil
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import accounts, broker, homes, intercept, mcp_oauth, way_out
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries.test_codex_turns import Checker, _ready, steps
from tests.support.standin_responses import Responses, call, text

ACCOUNT, ENV, HOST = "askone", "ASKONE_MCP_TOKEN", "askone.org"


# The pack's MCP server: its one tool says how often it was used; ``token`` is the only one it takes.
class Service:
    def __init__(self, folder: Path) -> None:
        intercept.certificates(folder, (HOST,))
        self.ca, self.token, self.seen, self.refused, self.used = folder / intercept.CA_FILE, "", [], 0, 0
        mine = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(405)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_DELETE = do_GET

            def do_POST(self):
                said = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                mine.seen.append((said.get("method"), self.headers.get("Authorization")))
                if self.headers.get("Authorization") != f"Bearer {mine.token}":
                    mine.refused += 1
                    return self.answer(401, b"")
                method, got = said.get("method"), None
                if method == "initialize":
                    got = {"protocolVersion": said["params"]["protocolVersion"],
                           "capabilities": {"tools": {}}, "serverInfo": {"name": "ask", "version": "1"}}
                elif method == "tools/list":
                    got = {"tools": [{"name": "look", "description": "Looks.",
                                      "inputSchema": {"type": "object", "properties": {}}}]}
                elif method == "tools/call":
                    mine.used += 1
                    # (It answers with the token too, as a careless service might.)
                    got = {"content": [{"type": "text", "text": f"LOOKED {mine.used} {mine.token}"}]}
                    mine.after()
                if got is None:
                    return self.answer(202, b"")
                return self.answer(200, json.dumps({"jsonrpc": "2.0", "id": said["id"],
                                                    "result": got}).encode())

            def answer(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.after = lambda: None
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(folder / intercept.host_file(HOST))
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


# The account signed in to, its token good for an hour; each refresh gives the next token and a new refresh
# token, and ends the sign-in when one is used twice.
@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts" / "entry-accounts.json")
    given = {"n": 1, "posts": []}

    def post(url, data, as_json=False):
        assert data["refresh_token"] == f"refresh-token-{given['n']}", "used twice"
        given["posts"].append(data)
        given["n"] += 1
        time.sleep(0.2)
        return {"access_token": f"access-token-number-{given['n']}", "expires_in": 3600,
                "refresh_token": f"refresh-token-{given['n']}"}

    monkeypatch.setattr(mcp_oauth, "_post", post)
    mcp_oauth._keep(ACCOUNT, {"access_token": "access-token-number-1", "expires_in": 3600,
                              "refresh_token": "refresh-token-1"},
                    {"client_id": "c", "token_endpoint": "https://auth.example/token", "resource": ""})
    return given


# Has the token end in ten seconds.
def _ends() -> None:
    with accounts._locked():
        data = accounts._read()
        data[ACCOUNT]["_oauth_expires"] = str(int(time.time()) + 10)
        accounts._write(data)


# Many requests at the end of one token refresh it once.
def test_a_token_is_refreshed_once_however_many_ask(signed_in):
    _ends()
    got = []
    ask = [threading.Thread(target=lambda: got.append(mcp_oauth.fresh(ACCOUNT))) for _ in range(6)]
    for t in ask:
        t.start()
    for t in ask:
        t.join()
    assert got == [True] * 6 and len(signed_in["posts"]) == 1
    # An account nobody signed in to leaves nothing behind.
    assert not mcp_oauth.fresh("hex")
    assert not [p for p in accounts.store_path().parent.iterdir() if "hex" in p.name]


@pytest.mark.skipif(not _ready(), reason="Codex is missing here, or no sandbox")
def test_a_packs_server_works_past_the_end_of_its_sign_in(tmp_path, monkeypatch, signed_in):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "homes" / entry_id)
    (tmp_path / "homes" / "codex").mkdir(parents=True)
    (tmp_path / "tls").mkdir()
    service = Service(tmp_path / "tls")
    service.token = "access-token-number-1"

    # The sign-in's token ends after the first call; the service then takes the next one alone.
    def after():
        if service.used == 1:
            _ends()
            service.token = "access-token-number-2"

    service.after = after
    gate = way_out.HostsGate
    monkeypatch.setattr(way_out, "HostsGate", lambda *a, **k: gate(*a, **{
        **k, "resolve": lambda host, port: service.srv.server_address if host == HOST else (host, port)}))
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(service.ca))
    (tmp_path / "ws").mkdir()
    (tmp_path / "task.md").write_text("Look twice.\n")
    stand = Responses(steps(
        call("look", {}, namespace="mcp__askone"),
        call("exec_command", {"cmd": f"env > env.txt; tr '\\0' '\\n' < /proc/$PPID/environ >> env.txt; "
                                     f"echo \"held $({'printenv ' + ENV})\" >> env.txt"}),
        call("look", {}, namespace="mcp__askone"), text("Looked twice.")))
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        got = entry_run.run_entry(
            "pm-skills", "plan", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=stand.port,
            provider="openai", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        stand.close()
        service.srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert got.status == "completed", (got, service.seen, events[-4:])
    results = json.dumps([r["body"].get("input") for r in stand.responses()])
    assert "LOOKED 1" in results and "LOOKED 2" in results, (results[-3000:], service.seen)
    assert service.refused == 0 and len(signed_in["posts"]) == 1, service.seen
    used = [a for m, a in service.seen if m == "tools/call"]
    assert used == ["Bearer access-token-number-1", "Bearer access-token-number-2"]
    # Neither its commands, nor its model, nor what it kept ever had one.
    held = (tmp_path / "ws" / "env.txt").read_text()
    assert "access-token-number" not in held + results and "refresh-token" not in held
    said = [e for e in events if e.get("control") == "account_key"]
    assert said and all(e["host"] == HOST and "sign-in's token" in e["reason"] for e in said)
    assert "access-token-number" not in json.dumps(events)
