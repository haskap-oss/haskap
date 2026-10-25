# tests/ui/test_leftover_run_defaults.py
# Purpose: Checks that a run-defaults.json an unsupported development version left in the
#   settings folder is ignored by the setup page and the real UI server: not read, not
#   converted, not deleted.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_spending_limit_setup_ui.py (API_TEAM, put_leftover, snapshot).
#
# The server is the shared ui fixture (tests/support/github_world.py) with connections
# from tests.support.team_world.routes and isolated configuration; nothing is sent
# anywhere. The setup page's spending limit starts at the configuration's run ceiling
# (budget.run_usd) and is never approved; what happens when every route is used up is
# the task's choice, else pause.

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.paths import _xdg
from harness.runtime import agent_profiles as ap
from harness.runtime import private_json
from tests.support import signin
from tests.support import team_world as tw

SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
OPUS = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
SONNET46 = {"route": "anthropic", "model": "anthropic/claude-sonnet-4-6"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
SOL = {"route": "openai", "model": "openai/gpt-5.6-sol"}
# The default stack's team on API connections only, one primary per agent.
API_TEAM = {"research": TERRA, "builder": SONNET, "reviewer-security": TERRA,
            "reviewer-architecture": SOL, "coordinator": OPUS, "dependency-check": SONNET46,
            "escalation": SONNET46, "documentation": SONNET}
NAME = "run-defaults.json"


# Returns Haskap's configuration folder under XDG_CONFIG_HOME.
def cfgdir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "haskap"


# Writes run-defaults.json as an unsupported development version left it (an amount, an
# exhaustion choice and the source it carried them over from).
# Returns: the file's path.
def put_leftover(source: str = "earlier-version") -> Path:
    path = cfgdir() / NAME
    private_json.write_json(path, {"version": 1, "allowance_usd": 15.0,
                                   "on_chain_exhausted": "save_and_resume", "source": source,
                                   "saved_at": time.time()})
    return path


# Returns a file's bytes and modification time, to show it was not rewritten.
def snapshot(p: Path):
    return p.read_bytes(), p.stat().st_mtime_ns


# Sends a JSON request to the UI server, signed in.
# Returns: (HTTP status, decoded JSON body, or {} for a body that is not JSON), for error
#   statuses too.
def call(ui, method, path, body=None):
    req = urllib.request.Request(ui["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header(signin.HEADER, ui["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {}


# The real UI server (a repository chosen) for a person with Anthropic and OpenAI API
# connections and no saved profile.
@pytest.fixture
def world(ui, monkeypatch):
    assert ap.saved() == {}
    tw.routes(monkeypatch, connected=("anthropic", "openai"))
    return ui


# Saves each agent profile's primary from API_TEAM with no backups.
def save_team():
    for pid, primary in API_TEAM.items():
        ap.save(pid, primary, [])


# Returns GET /api/setup's answer for `query`, asserting it succeeded.
def setup(world, query="stack=prepare,implement,independent-review"):
    status, out = call(world, "GET", "/api/setup?" + query)
    assert status == 200 and out["ok"], out
    return out


# A leftover run-defaults.json (whatever source it names) fills in nothing: the limit is
# the configuration's ceiling, unapproved, and used-up routes pause. There is no
# run-defaults route any more, and the file stays byte for byte, beside nothing new.
@pytest.mark.parametrize("source", ["earlier-version", "saved"])
def test_a_leftover_run_defaults_file_is_ignored_not_converted_not_deleted(world, source):
    path = put_leftover(source)
    before = snapshot(path)
    save_team()
    out = setup(world)
    params = out["parameters"]
    assert params["run_usd"] == out["bounds"]["run_usd"] != 15.0
    assert params["on_chain_exhausted"] == "pause" and "run_defaults" not in out
    assert params["allowance_approved"] is False and out["team"]["allowance"]["required"] is True
    assert setup(world, "stack=prepare,implement,independent-review&continuation=wait")[
        "parameters"]["on_chain_exhausted"] == "save_and_resume"
    assert call(world, "GET", "/api/run-defaults")[0] == 404
    assert call(world, "POST", "/api/run-defaults", {"allowance_usd": 10})[0] == 404
    assert snapshot(path) == before, "not read into anything, not rewritten"
    assert sorted(p.name for p in cfgdir().glob(NAME + "*")) == [NAME], "nothing set aside"


# Without a leftover file the setup page writes none.
def test_the_setup_page_writes_no_run_defaults_file(world):
    save_team()
    out = setup(world)
    assert out["parameters"]["on_chain_exhausted"] == "pause"
    assert not list(cfgdir().glob(NAME + "*"))
