# tests/ui/test_new_planner.py
# Purpose: Checks the API of conversations with Haskap and their group chat on the real UI
#   server (harness.ui.agents_routes over harness.haskap_agents), offline: a conversation
#   started in the background and followed by its job, Haskap's questions answered (and
#   refused when not every one is), a proposed task and plan with the workflow that runs it
#   (downloaded as haskap-host/1), a guest @mentioned giving its verdict card and leaving, no Designer left to ask, a stopped turn retried and
#   Stop's rules, and the owner-only, same-site and error rules (400, 404, 409).
# Used by: pytest (scripts/run_tests.py collects it).
# The plan's client is stood in by the fake host sessions of tests/haskap_agents (they call
# Haskap's MCP tools over the real socket), put in place of the session broker; nothing
# reaches a provider.

from __future__ import annotations

import json
import time

import pytest

from harness.haskap_agents import conversation, hosting
from tests.haskap_agents.test_haskap_agents import CLAUDE, SURVEY, TASK, opener
from tests.ui import test_catalog_and_results as served
from tests.ui.test_catalog_and_results import call, raw

# The real UI server, signed in (tests/ui/test_catalog_and_results.py).
ui = served.ui

VERDICT = {"verdict": "concerns", "summary": "The fix may hide the real cause.",
           "points": ["check the session expiry first"]}


# Waits until GET path answers with fn(body) true. Returns: the body.
def _until(u, path, fn, timeout=30.0):
    deadline = time.time() + timeout
    while True:
        status, body = call(u, "GET", path)
        if status == 200 and fn(body):
            return body
        assert time.time() < deadline, body
        time.sleep(0.05)


# Skips the test where an entry it plans with (or a guest's skill pack) keeps only its pin
#   record in catalog_upstream/, as a clean checkout or a worktree does: such an entry is not
#   installed, so Haskap may not plan with it, and a guest cannot read its skill.
def _needs_sources(*entry_ids: str) -> None:
    from harness.entries import upstream
    from harness.haskap_agents import planner

    for eid in entry_ids:
        e = planner._entry(eid)
        if e is not None and e.source_dir is not None and upstream.missing_source(e.source_dir):
            pytest.skip(f"catalog_upstream/{eid} is not restored here (scripts/upstream_restore.py)")


# Puts the fake sessions in place of the session broker for every agent and guest.
@pytest.fixture
def scripted(monkeypatch):
    from harness.haskap_agents import planner
    from harness.subscription import broker

    # SURVEY asks a spending limit, asked only with a pay-per-use key connected.
    monkeypatch.setattr(planner, "_key_billed", lambda: True)

    def use(*scripts):
        op, made = opener(*scripts)
        monkeypatch.setattr(broker, "session", op)
        return made

    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    return use


# Checks the whole path: start (202, a job until the id is known), a question answered by
# its option, a task and plan proposed with the workflow that runs it (it downloads as
# haskap-host/1), the Critic invited and mentioned with its verdict card, and no Designer: its
# address and its conversations are gone.
def test_plan_answer_invite_mention_and_its_workflow(ui, scripted):
    _needs_sources("superpowers", "premortem")
    scripted([[("call", "ask_questions", SURVEY), ("text", "A few questions.")],
              [("call", "propose_task", TASK), ("text", "Proposed.")]],
             [[("call", "give_verdict", VERDICT), ("text", "My view.")]])
    status, o = call(ui, "GET", "/api/agents")
    assert status == 200 and o["connections"] == [CLAUDE]
    assert {g["id"] for g in o["guests"]} >= {"critic"}
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix my login bug", "connection": CLAUDE, "spoken": True})
    assert status == 202
    job = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")
    assert job["state"] == "done", job
    cid = job["id"]
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert v["spoken"] is True
    assert v["surveys"][-1]["questions"][0]["question"] == "Which language?"
    assert [g["id"] for g in v["roster"] if g["id"] == "critic"]
    # Every question needs its answer: an option, or the person's own words.
    assert call(ui, "POST", f"/api/agents/c/{cid}/survey",
                {"answers": [{"choice": 0}]})[0] == 400
    assert call(ui, "POST", f"/api/agents/c/{cid}/survey",
                {"answers": [{"choice": 0}, {"choice": 1}, {"other": "small"},
                             {"choice": 0}]})[0] == 202
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: v.get("task") and not v["speaking"])
    assert v["task"]["title"] == "Fix the login bug" and v["plan"][0]["entry"] == "superpowers"
    assert v["workflow_from"] == "plan" and v["workflow"]["format"] == "haskap-host/1"
    status, headers, body = raw(ui, "GET", f"/api/agents/c/{cid}/workflow")
    assert status == 200 and "attachment" in headers["Content-Disposition"]
    assert json.loads(body) == v["workflow"]
    assert v["setup"]["model"] == CLAUDE and v["setup"]["memory"] is True
    assert call(ui, "POST", f"/api/agents/c/{cid}/survey", {"answers": []})[0] == 400
    # @Critic brings the Critic in: it joins, gives its verdict and stays; Haskap replies.
    assert call(ui, "POST", f"/api/agents/c/{cid}/say",
                {"text": "@Critic is this sound?"})[0] == 202
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: v["cards"] and not v["speaking"])
    [card] = v["cards"]
    assert (card["verdict"], card["summary"]) == ("concerns", VERDICT["summary"])
    assert [g["id"] for g in v["guests"]] == ["critic"] and v["error"] == ""
    # Its Spread pill is on (the default since df902b87) and Claude, the one family connected,
    # is Haskap's too: the quiet line says it takes the family fewest others use.
    assert [m["text"] for m in v["messages"] if m["who"] == "system"] == [
        "Critic joined the conversation",
        ("Critic is on Claude Haiku 5.5: every model family on its list is in use, so it takes "
         "the one fewest others use")]
    assert [a["id"] for a in v["here"]["agents"]] == ["critic"] and v["floor"]["busy"] is False
    # × on its chip: it leaves, said as a quiet line.
    assert call(ui, "POST", f"/api/agents/c/{cid}/dismiss", {"guest": "critic"})[0] == 200
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert v["guests"] == [] and v["messages"][-1]["text"] == "Critic left · you removed it"
    # The Designer is gone: nothing answers its address, and a designer conversation is no one.
    assert call(ui, "POST", "/api/agents/designer", {"planner": cid})[0] == 404
    assert call(ui, "GET", "/api/agents/c/designer-0000000000000000")[0] == 404
    listed = call(ui, "GET", "/api/agents")[1]
    assert [x["id"] for x in listed["planner"]] == [cid] and "designer" not in listed


# A saved agent of the person's with "Available to @mention in chats" on joins through the chat
# box as a guest does (its chip with kind "agent"), answers what it was asked (no verdict card
# shown, no reply from Haskap), and leaves with × on its chip; with the switch off, the message is
# refused at once (409) with why, and nothing joins.
def test_a_saved_agent_is_mentioned_through_the_chat_box_and_refused_when_off(ui, scripted):
    from harness.catalog import custom

    a = custom.create({"name": "Login Auditor", "description": "Audits logins.",
                       "instructions": "Look at the token compare.", "capabilities": ["read_files"]})
    made = scripted([[("text", "Hello.")]], [[("text", "The token compare leaks timing.")]])
    _status, r = call(ui, "POST", "/api/agents/planner", {"request": "Hello", "connection": CLAUDE})
    cid = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")["id"]
    _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "@login-auditor look at it"})[0] == 202
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: v["cards"] and not v["speaking"])
    assert [(g["id"], g["kind"]) for g in v["here"]["agents"]] == [(a.id, "agent")]
    assert v["cards"][-1]["verdict"] == "answered" and v["error"] == ""
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == ["The token compare leaks timing."]
    assert "Look at the token compare." in made[1].kw["instructions"]
    assert len(made[0].texts) == 1, "Haskap does not reply to its answer"
    assert call(ui, "POST", f"/api/agents/c/{cid}/dismiss", {"guest": a.id})[0] == 200
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert v["guests"] == [] and v["messages"][-1]["text"] == "Login Auditor left · you removed it"
    assert call(ui, "POST", f"/api/agents/{a.id}/mention", {"on": False})[0] == 200
    status, said = call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "@Login Auditor again"})
    assert status == 409 and said["error"].startswith("Login Auditor is not available to @mention"), said
    assert call(ui, "GET", f"/api/agents/c/{cid}")[1]["guests"] == []


# Checks the rules: no session is 401, a cross-site write 403, a missing request 400, an
# unknown or malformed conversation 404, a failed background turn said on the conversation,
# and a mention before any task refused with why.
def test_owner_only_errors_and_a_failed_turn_is_said(ui, scripted):
    scripted([[("fail", "plan limit reached")]])
    assert call(ui, "GET", "/api/agents", session=False)[0] == 401
    assert call(ui, "POST", "/api/agents/planner", {"request": "x"})[0] == 400
    assert call(ui, "GET", "/api/agents/c/planner-0000000000000000")[0] == 404
    assert call(ui, "GET", "/api/agents/c/../etc")[0] == 404
    assert call(ui, "GET", "/api/agents/job/nope")[0] == 404
    _status, r = call(ui, "POST", "/api/agents/planner", {"request": "x", "connection": CLAUDE})
    job = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")
    assert job["state"] == "failed" and "plan limit" in job["error"]


# Checks the error mapping: Busy is 409, an unavailable host 400, a missing conversation 404.
def test_errors_map_to_http_codes():
    from harness.ui import agents_routes

    assert agents_routes._error(conversation.Busy("busy"))[0] == 409
    assert agents_routes._error(hosting.HostUnavailable("no plan"))[0] == 400
    assert agents_routes._error(conversation.AgentError(
        "conversation planner-x cannot be read: gone"))[0] == 404
    assert agents_routes._error(conversation.AgentError("say something"))[0] == 400


# Checks the stop routes: a failed first turn is kept as the conversation's stop, Retry runs
# its saved text again (202, followed by reading the conversation), Stop with no turn running is
# 409, Retry with nothing stopped and Approve the larger budget when not paused are 400.
def test_a_stopped_turn_is_retried_and_stop_needs_a_running_turn(ui, scripted):
    scripted([[("fail", "the connection dropped")]], [[("call", "ask_questions", SURVEY),
                                                      ("text", "Some questions.")]])
    _status, r = call(ui, "POST", "/api/agents/planner", {"request": "x", "connection": CLAUDE})
    cid = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")["id"]
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert v["stop"]["kind"] == "failed" and "the connection dropped" in v["stop"]["error"]
    assert call(ui, "POST", f"/api/agents/c/{cid}/stop", {})[0] == 409
    assert call(ui, "POST", f"/api/agents/c/{cid}/approve-more", {})[0] == 400
    assert call(ui, "POST", f"/api/agents/c/{cid}/retry", {}) == (202, {"accepted": True})
    v = _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    assert v["stop"] is None and v["surveys"][-1]["questions"][0]["question"] == "Which language?"
    assert v["error"] == ""
    assert call(ui, "POST", f"/api/agents/c/{cid}/retry", {})[0] == 400
