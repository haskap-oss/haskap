# tests/entries/test_claude_bughunter_tools.py
# Purpose: Claude-BugHunter's own programs: cbh (its recon opening the confirmed target alone, its
#   scope import kept between runs) and its HackerOne MCP server, jailed on Codex against stand-ins
#   for its hosts; and the person's HackerOne token, which stays out of the jail and is put in for
#   reads alone.
# Used by: pytest. The jailed tests are skipped where the pack, Codex or the sandbox is missing.

from __future__ import annotations

import base64
import json
from http.server import BaseHTTPRequestHandler

import pytest

from harness.entries import accounts, intercept, packs, registry
from tests.support import https_stand_in, pack_run

ID = "claude-bughunter"
USER, TOKEN = "hunter-1", "h1-real-token-value-0123456789abcdef"
SEARCH, OWN = "search_disclosed_reports", "list_my_programs"


# Connects the HackerOne account in a home of the test's own.
@pytest.fixture
def connected(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    accounts.save("hackerone", {"HACKERONE_API_USERNAME": USER, "HACKERONE_API_TOKEN": TOKEN})


def test_its_account_only_reads_and_its_token_is_a_placeholder_here(connected):
    svc = intercept.SERVICES["hackerone"]
    assert svc.kept_out and svc.methods == ("GET",) and svc.hosts == ("api.hackerone.com",)
    m = registry.get(ID).manifest
    keys = intercept.plan(m, here=True)
    given = keys.given[ID]
    assert given["HACKERONE_API_USERNAME"] == USER
    assert given["HACKERONE_API_TOKEN"] not in ("", TOKEN)
    assert TOKEN not in json.dumps(keys.said) and "sandbox" in keys.said[0]["reason"]
    # An account that is not kept out is not in a plan for this computer.
    assert all(s.account == "hackerone" for s in keys.swaps)


def test_its_logged_in_tools_come_with_the_account(connected, tmp_path):
    e = registry.get(ID)
    server = e.manifest.pack.mcp["hackerone"]
    assert SEARCH in server.tools and OWN in server.by_account["hackerone"].tools
    assert OWN not in server.tools
    text = (e.source_dir / "mcp/hackerone/server.py").read_text("utf-8")
    every = {*server.tools, *server.by_account["hackerone"].tools}
    assert all(f'"name": "{t}"' in text for t in every) and text.count('({"name": "') == len(every)
    assert packs.problems(e) == []


# Answers as HackerOne, crt.sh, GitHub's raw files and the target do; ``seen`` keeps each request.
def _hosts(seen: list):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _say(self, status: int, doc, kind="application/json"):
            data = doc.encode() if isinstance(doc, str) else json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            host = self.headers.get("Host", "")
            seen.append(("GET", host, self.path, self.headers.get("Authorization", "")))
            if host == "crt.sh":
                return self._say(200, [{"name_value": "app.example.com\nadmin.app.example.com"}])
            if host == "raw.githubusercontent.com":
                return self._say(200, [{
                    "handle": "acme", "name": "Acme", "url": "https://hackerone.com/acme",
                    "submission_state": "open", "targets": {
                        "in_scope": [{"asset_type": "URL", "asset_identifier": "shop.acme.test",
                                      "eligible_for_bounty": True, "eligible_for_submission": True,
                                      "max_severity": "critical", "instruction": ""}],
                        "out_of_scope": []}}])
            if host == "api.hackerone.com":
                good = "Basic " + base64.b64encode(f"{USER}:{TOKEN}".encode()).decode()
                if self.headers.get("Authorization") != good:
                    return self._say(401, {})
                return self._say(200, {"data": [{"attributes": {"handle": "private-co"}}],
                                       "links": {}})
            return self._say(200, "<title>Mine</title>", "text/html")

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            host = self.headers.get("Host", "")
            seen.append(("POST", host, self.path, self.headers.get("Authorization", "")))
            if host == "hackerone.com":
                assert b"CompleteHacktivityReportIndex" in body
                return self._say(200, {"data": {"search": {"total_count": 1, "nodes": [
                    {"severity_rating": "high", "team": {"handle": "acme"},
                     "report": {"title": "SSRF in the importer", "url": "https://hackerone.com/reports/1"}}]}}})
            return self._say(200 if TOKEN in _basic(self.headers) else 401, {})

        def log_message(self, *a):
            pass

    return Handler


# Returns: What a request's Basic credentials say, or "".
def _basic(headers) -> str:
    kind, _, value = (headers.get("Authorization") or "").partition(" ")
    return base64.b64decode(value).decode() if kind == "Basic" else ""


ready = pytest.mark.skipif(not pack_run.ready(ID) or not https_stand_in.AVAILABLE,
                           reason="the pack, Codex, openssl or bubblewrap is missing")


# A call of tool ``name`` of its server as Codex starts it, through a client in the jail's shell.
def _ask(name: str, args: dict) -> str:
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": name, "arguments": args}}]
    said = "\n".join(json.dumps(x) for x in lines)
    return f"python3 $CBH_SOURCE/mcp/hackerone/server.py <<'E'\n{said}\nE"


@ready
def test_jailed_its_programs_work_and_the_token_never_enters(connected, tmp_path, monkeypatch):
    seen: list = []
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(tmp_path / "hosts" / "ca.pem"))
    hosts = ("app.example.com", "crt.sh", "raw.githubusercontent.com", "hackerone.com",
             "api.hackerone.com")
    target = tmp_path / "target.md"
    target.write_text("https://app.example.com\n")
    events: list = []
    post = ("python3 - <<'E'\nimport os, requests\n"
            "r = requests.post('https://api.hackerone.com/v1/hackers/reports', json={}, "
            "auth=(os.environ['HACKERONE_API_USERNAME'], os.environ['HACKERONE_API_TOKEN']))\n"
            "print('sent', r.status_code)\nE")
    with https_stand_in.serving(monkeypatch, tmp_path / "hosts", hosts, _hosts(seen)):
        said, _ws, outcome, _ = pack_run.commands(
            tmp_path, monkeypatch, ID, "hunt",
            ["cbh recon app.example.com; cat recon/app.example.com/RECON_SUMMARY.md",
             "cbh surface app.example.com",
             "cbh scope import h1:acme -o scope.md && cat scope.md && ls $CBH_CACHE_DIR/bounty-targets",
             "python3 $CBH_SOURCE/engine/scope.py shop.acme.test evil.test --md scope.md",
             _ask(SEARCH, {"query": "ssrf"}), _ask(OWN, {}), post,
             "env; cat /proc/*/environ 2>/dev/null | tr '\\0' '\\n'",
             "cbh classify 'https://app.example.com/api/users/42?next=x'"],
            inputs={"task": target, "target": target}, on_event=events.append)
    assert "HTTP-live: **1**" in said[0] and "1 more names were found and not opened" in said[0], (
        outcome, said[0])
    assert {h for _m, h, *_ in seen} == set(hosts)
    assert "app.example.com" in said[1] and "1 live" in said[1]
    assert "shop\\.acme\\.test" in said[2] and "hackerone_data.json" in said[2], said[2]
    assert "shop.acme.test" in said[3] and "evil.test" in said[3]
    assert "SSRF in the importer" in said[4], said[4]
    assert "private-co" in said[5], said[5]
    # A request that would change something there goes on without the token.
    assert "sent 401" in said[6], said[6]
    # And the token itself is nowhere in the jail.
    assert "HACKERONE_API_TOKEN=" in said[7] and TOKEN not in json.dumps(said)
    assert "hunt-idor" in said[8], said[8]
    used = [e for e in events if e.get("control") == "account_key"]
    assert [e["method"] for e in used] == ["GET"] and TOKEN not in json.dumps(events)
