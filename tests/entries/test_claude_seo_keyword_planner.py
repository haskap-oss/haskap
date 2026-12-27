# tests/entries/test_claude_seo_keyword_planner.py
# Purpose: Checks Google Ads' Keyword Planner in the claude-seo entry: the person's Google account
#   is never given to a run (Account.outside: harness.entries.accounts.env_for), only to the
#   entry's sender (adapters/claude_seo_adapter/sender.py), which makes the script's two requests
#   with it and nothing else, and keeps none of its values in its record; its command is on the
#   host's PATH; and, where claude-seo is installed, its own unmodified keyword_planner.py, on the
#   pinned google-ads library, prints Google's ideas, volumes and errors through the command
#   (shim/keyword_planner.py) with no sign-in anywhere near it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import accounts, install, mcp_oauth, registry
from harness.runtime import egress_guard

ACCOUNT = "google-ads-keyword-planner"
TOKEN, DEVELOPER = "ya29.the-persons-real-token", "dev-token-of-the-person"
IDEAS = {"results": [
    {"text": "haskap jam", "keywordIdeaMetrics": {
        "avgMonthlySearches": "390", "competition": "LOW", "competitionIndex": "12",
        "lowTopOfPageBidMicros": "250000", "highTopOfPageBidMicros": "1500000",
        "monthlySearchVolumes": [{"year": "2026", "month": "MAY", "monthlySearches": "480"}],
        "somethingNew": 1}},
    {"text": "haskap berries", "keywordIdeaMetrics": {"avgMonthlySearches": "5400"}}]}
VOLUMES = {"results": [{"text": "haskap", "keywordMetrics": {
    "avgMonthlySearches": "8100", "competition": "MEDIUM"}}]}
REFUSED = {"error": {"code": 403, "message": "The caller does not have permission", "details": [{
    "@type": "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
    "requestId": "r1", "errors": [{"errorCode": {"authorizationError": "DEVELOPER_TOKEN_NOT_APPROVED"},
                                   "message": f"The token {DEVELOPER} is only approved for tests."}]}]}}


# Google Ads standing in: each request is kept; ``answer`` is what the next ones are told.
class Google(BaseHTTPRequestHandler):
    did: list = []  # noqa: RUF012 - emptied by each test
    answer: tuple = (200, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Google.did.append((self.path, body, {k.lower(): v for k, v in self.headers.items()}))
        status, doc = Google.answer
        said = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *a):
        pass


# The sender's module, as harness.entries.senders loads it.
def _sender():
    spec = importlib.util.spec_from_file_location(
        "haskap_test_seo_sender", registry.get("claude-seo").adapter_dir / "sender.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The sender's ask_google, its requests to Google sent to the stand-in, and a way to connect.
@pytest.fixture
def google(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    Google.did, Google.answer = [], (200, IDEAS)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Google)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    was = egress_guard.urlopen

    def urlopen(req, *a, **k):
        assert req.full_url.startswith("https://googleads.googleapis.com/")
        req.full_url = req.full_url.replace("https://googleads.googleapis.com",
                                            f"http://127.0.0.1:{srv.server_address[1]}")
        return was(req, *a, **k)

    monkeypatch.setattr(egress_guard, "urlopen", urlopen)

    def connect(customer="123-456-7890", manager=""):
        accounts.save(ACCOUNT, {"GOOGLE_ADS_PLANNER_CLIENT_ID": "id.apps",
                                "GOOGLE_ADS_PLANNER_CLIENT_SECRET": "client-secret",
                                "GOOGLE_ADS_PLANNER_DEVELOPER_TOKEN": DEVELOPER,
                                "GOOGLE_ADS_PLANNER_CUSTOMER_ID": customer,
                                **({"GOOGLE_ADS_PLANNER_LOGIN_CUSTOMER_ID": manager}
                                   if manager else {})})
        mcp_oauth._keep(ACCOUNT, {"access_token": TOKEN, "refresh_token": "1//refresh",
                                  "expires_in": 3600},
                        {"client_id": "id.apps", "client_secret": "client-secret",
                         "token_endpoint": "https://oauth2.googleapis.com/token", "resource": ""})

    ctx = types.SimpleNamespace(folder=tmp_path / "scratch" / "senders",
                                entry=registry.get("claude-seo"))
    ask = _sender().ask_google
    yield types.SimpleNamespace(connect=connect, ctx=ctx, ask=lambda req: ask(req, ctx),
                                record=ctx.folder / "keyword_planner.jsonl")
    srv.shutdown()


def test_the_account_is_never_given_to_a_run(google):
    google.connect()
    m = registry.get("claude-seo").manifest
    assert ACCOUNT in m.accounts and accounts.connected(ACCOUNT)
    given = accounts.env_for(m)
    assert not [k for k in given if k.startswith("GOOGLE_ADS_PLANNER")]
    assert TOKEN not in given.values() and DEVELOPER not in given.values()
    held = accounts.held(ACCOUNT)
    assert held["GOOGLE_ADS_PLANNER_TOKEN"] == TOKEN
    # On a machine it is not given either, as a placeholder or at all.
    from harness.entries import intercept

    assert not intercept.plan(m).given.get("claude-seo")
    accounts.disconnect(ACCOUNT)
    assert accounts.held(ACCOUNT) == {}


def test_the_sender_makes_the_two_requests_with_the_account_and_no_other(google):
    ideas = {"method": "generateKeywordIdeas", "body": {"keywordSeed": {"keywords": ["haskap"]}}}
    got = google.ask(ideas)
    assert not got["sent"] and "claude-seo's Setup" in got["text"]
    google.connect(customer="12345")
    assert not google.ask(ideas)["sent"] and Google.did == []
    google.connect(manager="999-888-7777")
    got = google.ask(ideas)
    assert got["sent"] and json.loads(got["text"]) == {"status": 200, "body": json.dumps(IDEAS)}
    ((path, body, heads),) = Google.did
    assert path == "/v26/customers/1234567890:generateKeywordIdeas" and body == ideas["body"]
    assert heads["authorization"] == f"Bearer {TOKEN}" and heads["developer-token"] == DEVELOPER
    assert heads["login-customer-id"] == "9998887777"
    for method in ("campaigns:mutate", "generateKeywordIdeas/../x", "googleAds:search", ""):
        assert not google.ask({"method": method, "body": {}})["sent"], method
    assert not google.ask({"method": "generateKeywordIdeas", "body": "x"})["sent"]
    assert len(Google.did) == 1
    # What Google says back never holds the account's values, nor does the record.
    Google.answer = (403, REFUSED)
    got = google.ask(ideas)
    assert json.loads(got["text"])["status"] == 403 and DEVELOPER not in got["text"]
    kept = google.record.read_text(encoding="utf-8")
    assert not [v for v in (TOKEN, DEVELOPER, "client-secret", "1//refresh") if v in kept]
    assert "keywordSeed" in kept


def test_its_command_is_on_the_hosts_path():
    m = registry.get("claude-seo").manifest
    assert m.pack.adapter_tools == {"keyword-planner": "shim/keyword_planner.py"}
    assert m.pack.env["SEO_SCRIPTS_DIR"] == "{source}/scripts"
    shim = registry.get("claude-seo").adapter_dir / "shim" / "keyword_planner.py"
    assert sys.platform == "win32" or os.access(shim, os.X_OK)


# claude-seo's own script on the pinned library, asking Google (a stand-in) through Haskap.
@pytest.mark.skipif(sys.platform == "win32", reason="its ask socket is a Unix one here")
def test_claude_seos_own_script_reads_the_keyword_planner(google, tmp_path):
    entry = registry.get("claude-seo")
    inst = install.installed(entry)
    if inst is None:
        pytest.skip("claude-seo is not installed here")
    google.connect()
    short = Path(tempfile.mkdtemp(prefix="hk-", dir="/tmp"))
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(short / "a.sock"))
    srv.listen(4)

    # Answers each request as the run's ask service does: with the sender.
    def answer() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile("rb").readline())
                assert (req["op"], req["sender"]) == ("send", "claude-seo-keyword-planner")
                conn.sendall(json.dumps(google.ask(req)).encode() + b"\n")

    threading.Thread(target=answer, daemon=True).start()

    # Runs the command with ``args``. Returns: its result.
    def run(*args):
        return subprocess.run(
            [str(inst / "venv" / "bin" / "python"), "-B",
             str(entry.adapter_dir / "shim" / "keyword_planner.py"), *args],
            cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False,
            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
                 "SEO_SCRIPTS_DIR": str(entry.source_dir / "scripts"),
                 "HASKAP_ASK_SOCKET": str(short / "a.sock")})

    try:
        got = run("ideas", "haskap, berries", "--location", "2124", "--json")
        assert got.returncode == 0, got.stderr
        doc = json.loads(got.stdout)
        assert doc["error"] is None and [i["keyword"] for i in doc["ideas"]] == [
            "haskap berries", "haskap jam"]
        assert doc["ideas"][1]["competition"] == "LOW"
        assert doc["ideas"][1]["low_top_of_page_bid"] == 0.25
        assert doc["ideas"][1]["monthly_volumes"][0]["volume"] == 480
        path, body, _heads = Google.did[-1]
        assert path.endswith("/customers/1234567890:generateKeywordIdeas")
        assert body == {"language": "languageConstants/1000", "keywordPlanNetwork": "GOOGLE_SEARCH",
                        "geoTargetConstants": ["geoTargetConstants/2124"],
                        "keywordSeed": {"keywords": ["haskap", "berries"]}}
        Google.answer = (200, VOLUMES)
        got = run("volume", "haskap")
        assert got.returncode == 0 and "8100" in got.stdout and "MEDIUM" in got.stdout, got.stderr
        assert Google.did[-1][0].endswith(":generateKeywordHistoricalMetrics")
        assert Google.did[-1][1]["keywords"] == ["haskap"]
        Google.answer = (403, REFUSED)
        got = run("volume", "haskap")
        assert got.returncode == 1 and "is only approved for tests" in got.stderr
        accounts.disconnect(ACCOUNT)
        got = run("volume", "haskap")
        assert got.returncode == 1 and "claude-seo's Setup" in got.stderr
    finally:
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
