# tests/entries/test_copilot_github.py
# Purpose: GitHub's own MCP server in Copilot CLI's own runs (adapters/copilot_cli_adapter:
#   sender.py, shim/haskap_github_mcp.py), against a stand-in of that server: Copilot CLI, the pinned
#   program in its real jail, reads with it, and its call of a tool that changes something is asked
#   of the person first and sent only on their yes; the person's token is in no file, variable or
#   command line of the jail. And the sender alone: what it asks, which address and tools it uses.
# Used by: pytest (scripts/run_tests.py collects it). The jailed one is skipped where Copilot CLI,
#   its sandbox or openssl is missing.

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from adapters.copilot_cli_adapter import own_runs, sender
from harness.entries import accounts, registry, senders
from harness.entries import run as entry_run
from tests.entries.test_copilot_own_runs import RUN, _bash, jailed
from tests.support import agent_runs, https_stand_in

TOKEN = "github_pat_standin0123456789"
LISTED = [{"name": "issue_read", "description": "Reads an issue", "inputSchema": {"type": "object"},
           "annotations": {"readOnlyHint": True}},
          {"name": "create_issue", "description": "Makes an issue",
           "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}},
          {"name": "get_me", "inputSchema": {"type": "object"},
           "annotations": {"readOnlyHint": True}}]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts.json")


# Returns: What the server answers ``method`` with ``params`` at ``path``.
def _result(path: str, method: str, params: dict) -> dict:
    if method == "initialize":
        return {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {}}
    if method == "tools/list":
        return {"tools": [t for t in LISTED if "annotations" in t or "readonly" not in path]}
    return {"content": [{"type": "text", "text": f"DID {params['name']}"}]}


# Returns: (a handler that stands in for the server, what it was asked: (path, headers, message)).
def _server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), msg))
            if "id" not in msg:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            out = json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                              "result": _result(self.path, msg["method"], msg["params"])})
            data = f"event: message\ndata: {out}\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", "s1")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler, seen


@jailed
@pytest.mark.skipif(not https_stand_in.AVAILABLE, reason="openssl is missing here")
def test_it_reads_and_asks_before_it_changes_anything(tmp_path, monkeypatch):
    accounts.save("github", {"GH_TOKEN": TOKEN})
    handler, seen = _server()
    # (Its tools are listed while the first command runs.)
    look = ("sleep 6; cat /proc/[0-9]*/cmdline /proc/[0-9]*/environ 2>/dev/null "
            "| tr '\\0' '\\n' > seen.txt; env >> seen.txt")
    stand = agent_runs.Stand([_bash(look), ("github-issue_read", {"n": 7}),
                              ("github-create_issue", {"title": "NOTTHIS"}),
                              ("github-create_issue", {"title": "BROKEN"})], done="ENDED")
    load, real = entry_run.load_runner, senders.Context.jailed
    with https_stand_in.serving(monkeypatch, tmp_path / "ca", (sender.HOST,), handler) as ca:
        # (Only the sender's jail trusts the stand-in's authority.)
        monkeypatch.setattr(entry_run, "load_runner", load)
        monkeypatch.setattr(senders.Context, "jailed", lambda self, argv, *, env, ro, **kw: real(
            self, argv, env={**env, "SSL_CERT_FILE": str(ca)}, ro=[*ro, ca], **kw))
        out, checker = agent_runs.run(
            "copilot-cli", "change", tmp_path, "copilot: --add-github-mcp-tool create_issue\nGo.\n",
            stand, answers=[1, 0], **RUN)
    assert out.status == "completed", out
    said = stand.said()
    assert "DID issue_read" in said and said.count("DID create_issue") == 1, [
        str(m.get("content"))[:500] for m in stand.seen[-1]["messages"] if m["role"] == "tool"]
    assert "chose not to" in said and "get_me" not in said
    asked = [q["question"] for q in checker.questions]
    assert len(asked) == 2 and "create_issue" in asked[0] and "NOTTHIS" in asked[0], asked
    calls = [(p, m["params"]) for p, _h, m in seen if m["method"] == "tools/call"]
    assert [(p, c["name"], c["arguments"]) for p, c in calls] == [
        (sender.READS, "issue_read", {"n": 7}), (sender.ANY, "create_issue", {"title": "BROKEN"})]
    assert all(h["Authorization"] == f"Bearer {TOKEN}" for _p, h, _m in seen)
    for folder in ("ws", "out", "scratch", "homes"):
        for p in (tmp_path / folder).rglob("*"):
            if p.is_file() and not p.is_symlink():
                assert TOKEN.encode() not in p.read_bytes(), p


# A sender's context that answers ``choices`` in order, keeping what was asked.
def _ctx(tmp_path, choices=()):
    asked, left = [], list(choices)

    def ask(question, options):
        asked.append((question, options))
        return {"answered": True, "choice": left.pop(0)}

    return SimpleNamespace(entry=registry.get("copilot-cli"), folder=tmp_path / "f", ask=ask), asked


def test_what_the_sender_sends_and_asks(tmp_path, monkeypatch):
    posts = []

    def post(_ctx, token, path, headers, method, params):
        assert token == TOKEN
        posts.append((path, headers, method, params))
        return _result(path, method, params)

    monkeypatch.setattr(sender, "post", post)
    ctx, asked = _ctx(tmp_path, [2, 1, 0])
    assert "not connected" in sender.github({"method": "tools/list"}, ctx)["text"]
    accounts.save("github", {"GH_TOKEN": TOKEN})
    got = json.loads(sender.github({"method": "tools/list"}, ctx)["text"])
    # Unasked it has Copilot CLI's own reading tools, from the read-only address.
    assert [t["name"] for t in got["tools"]] == ["issue_read"] and posts[-1][0] == sender.READS
    call = {"method": "tools/call", "params": {"name": "create_issue", "arguments": {
        "title": "t", "body": "b" * 3400}}}
    assert "chose not to" in sender.github(call, ctx)["text"]
    assert len(asked) == 2 and "part 1 of 2" in asked[0][0] and "part 2 of 2" in asked[1][0]
    assert all(len(q) <= 4000 for q, _ in asked) and posts[-1][2] == "tools/list"
    assert sender.github({**call, "toolsets": "all"}, ctx)["sent"]
    assert posts[-1][0] == sender.ANY and posts[-1][1]["X-MCP-Toolsets"] == "all"
    # Its words are never a header's or an address's.
    assert not sender.github({"method": "tools/list", "tools": "a\r\nX: y"}, ctx)["sent"]
    before = len(posts)
    assert not sender.github({"method": "initialize"}, ctx)["sent"] and len(posts) == before


def test_it_is_given_only_with_github_connected():
    ctx = SimpleNamespace(entry=registry.get("copilot-cli"), asks=True)
    none, _ = own_runs.read("Go.\n", False)
    more, _ = own_runs.read("copilot: --add-github-mcp-toolset gists --add-github-mcp-tool get_me\n",
                            False)
    assert own_runs.github(ctx, none) == {}
    with pytest.raises(ValueError, match="connect GitHub"):
        own_runs.github(ctx, more)
    accounts.save("github", {"GH_TOKEN": TOKEN})
    assert own_runs.github(ctx, none)["github"]["args"][-1] == str(own_runs.SHIM)
    server = own_runs.github(ctx, more)["github"]
    assert server["args"][-4:] == ["--tools", "get_me", "--toolsets", "gists"]
    assert TOKEN not in json.dumps(server)
