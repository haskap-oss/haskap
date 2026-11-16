# tests/installation/test_setup_api.py
# Purpose: Checks the setup endpoints: the Task Planner a conversation will use
#   before its first turn, and the team built from the saved agent profiles with
#   every agent's chain and availability.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs through the real UI server (the `ui` fixture of
# tests/support/github_world.py) with isolated configuration, where the saved
# profiles live, and connections stood in for by tests.support.team_world.routes.
# Definitions are workflow version 4. No model is ever chosen, recommended or
# filled in by anything but the person's own saved profile.

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.github_world import get
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE2,
    GPT,
    OPENAI_API,
    sel,
)


# POSTs JSON to the UI with the signed-in session.
# Returns: (status, decoded body), also for HTTP errors.
def _post(ui, path, body):
    req = urllib.request.Request(ui["base"] + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          **signin.headers(ui["session"])})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Provides, per test, every route connected and the session's turn start replaced
# by a recorder.
# Returns: {"rts": the stand-in routes, "started": session ids whose turn started}.
@pytest.fixture
def connected(monkeypatch, ui):
    rts = tw.routes(monkeypatch)
    started = []
    monkeypatch.setattr(ui["state"], "_start_turn", lambda sid: started.append(sid))
    return {"rts": rts, "started": started}


# Saves a ready Task Planner session with the given recommendation.
# Returns: its session id.
def _ready_session(ui, **recommendation) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals",
                             status="ready", ticket_path="", recommendation=recommendation)
    spec_session.save(s, tickets)
    return s.session_id


# ------------------------------------------------------------------ the Task Planner

# Checks that with no saved Task Planner profile /api/planner says why and links
# to it, and opening a conversation answers 409 no_planner, starting and saving
# nothing.
def test_with_no_task_planner_profile_there_is_no_conversation_and_the_page_says_why(ui, connected):
    planner = get(ui, "/api/planner")
    assert planner["configured"] is False and planner["selected"] is None
    assert planner["selected"] is None and planner["chain"] == []
    assert "Agent profiles" in planner["why"] and planner["anchor"] == "#agent-profiles/spec"
    status, body = _post(ui, "/api/session", {"objective": "fix total", "request_id": "req-0000001"})
    assert status == 409 and body["kind"] == "no_planner"
    assert body["anchor"] == "#agent-profiles/spec"
    assert connected["started"] == [] and ap.saved() == {}, "nothing started, nothing filled in"


# Checks that the conversation runs on the saved profile's chain, ignores a model
# sent by the page, and records the chain and allowance.
def test_the_conversation_runs_on_the_saved_profile_and_records_its_chain(ui, connected):
    ap.save("spec", sel(ANTHROPIC_API, CLAUDE2), [sel(OPENAI_API, GPT)], rts=connected["rts"])
    planner = get(ui, "/api/planner")
    assert planner["configured"] and planner["selected"]["model"] == CLAUDE2
    assert [c["slot"] for c in planner["chain"]] == ["primary", "backup 1"]
    assert all(c["state"] == "Available" for c in planner["chain"])
    assert planner["allowance_usd"] is not None
    # What a page sends as a pick is not read: the model is the saved one.
    status, body = _post(ui, "/api/session", {"objective": "fix total", "request_id": "req-0000002",
                                              "planner": {"model": GPT}})
    assert status == 202, body
    s = spec_session.load(ui["state"].tickets_root, body["session_id"])
    assert s.planner["model"] == CLAUDE2 and s.planner["profile"] == "spec"
    assert s.planner["chain"] == [sel(ANTHROPIC_API, CLAUDE2), sel(OPENAI_API, GPT)]
    assert s.planner["allowance_usd"] == planner["allowance_usd"]
    assert connected["started"] == [body["session_id"]]


# Checks that an unavailable primary starts the conversation on the first backup,
# keeps the saved choice, records what was unavailable, and that with nothing
# available the open is refused with the reason and no other model is tried.
def test_an_unavailable_primary_starts_on_the_first_backup_and_the_record_says_so(ui, connected,
                                                                                  monkeypatch):
    ap.save("spec", sel(ANTHROPIC_API, CLAUDE2), [sel(OPENAI_API, GPT)], rts=connected["rts"])
    tw.routes(monkeypatch, connected=("openai",))                      # Anthropic is gone
    planner = get(ui, "/api/planner")
    assert [c["available"] for c in planner["chain"]] == [False, True]
    assert planner["chain"][0]["reason"] and planner["selected"]["model"] == GPT
    assert ap.get("spec").primary == sel(ANTHROPIC_API, CLAUDE2), "the saved choice is kept"
    status, body = _post(ui, "/api/session", {"objective": "x", "request_id": "req-0000003"})
    assert status == 202
    s = spec_session.load(ui["state"].tickets_root, body["session_id"])
    assert s.planner["chain"] == [sel(OPENAI_API, GPT)]
    assert [u["model"] for u in s.planner["unavailable_at_open"]] == [CLAUDE2]
    # Nothing can run: refused with the reason of the primary, and no unlisted model is tried.
    tw.routes(monkeypatch, connected=())
    status, body = _post(ui, "/api/session", {"objective": "x", "request_id": "req-0000004"})
    assert status == 409 and body["kind"] == "no_planner" and body["error"]


# ------------------------------------------------------------------ the team


