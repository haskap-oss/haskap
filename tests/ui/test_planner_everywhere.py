# tests/ui/test_planner_everywhere.py
# Purpose: Checks, on the real UI server signed in as the owner, that the conversation box's
#   Haskap takes what the earlier planner took, offline: a first message with files
#   (checked by the earlier planner's rules, given read-only, sent once), one of the person's
#   workflows as the plan's starting point, a message in a conversation started with the
#   earlier planner (continued with its transcript; a later message goes to the same
#   conversation), and an API key (hosted through Haskap's proxy); the sidebar's list of planner
#   conversations, which survives a restart; a plan run on a machine and with a second
#   connection, under an entry's start rules; and the run page's resume on a machine.
# Used by: pytest (scripts/run_tests.py collects it).
# The plan's client is stood in by the fake host sessions of tests/haskap_agents in place of the
# session broker and the gateway; `harness host` is never started (host_spawn records each
# argv); nothing reaches a provider.

from __future__ import annotations

import base64
import time

from harness.haskap_agents import gateway
from harness.ui import entries_routes, host_runs
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_plan_on_host import _arg, _until, world  # noqa: F401 - the fixture

CHATGPT = "chatgpt/gpt-6-luna"
TWO = [{"ref": CLAUDE, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
        "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""},
       {"ref": CHATGPT, "route": "chatgpt", "route_name": "ChatGPT", "model": "gpt-6-luna",
        "connection": "chatgpt_sub", "connection_name": "ChatGPT plan", "works": True, "why": ""}]
RALPH_TASK = {**TASK, "plan": [{"entry": "ralph-orchestrator", "entry_point": "review",
                                "does": "review the change"}], "alternatives": []}


# Uploads a text file as an attachment and waits until it is read. Returns: its id.
def _attach(u, name="notes.md", text=b"# Notes\nThe login bug is in auth.py.") -> str:
    status, att = call(u, "POST", "/api/attachments",
                       {"name": name, "data": base64.b64encode(text).decode()})
    assert status == 202, att
    for _ in range(400):
        if call(u, "GET", f"/api/attachments/{att['id']}")[1].get("state") != "processing":
            break
        time.sleep(0.05)
    return att["id"]


def test_a_first_message_with_files_goes_to_the_task_planner(ui, world):  # noqa: F811
    made = world["script"]([[("names",), ("text", "I read your notes.")]])
    att = _attach(ui)
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix the login bug", "connection": CLAUDE, "attachments": [att],
                      "request_id": "rq-files"})
    assert status == 202, r
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    first = made[0].texts[0]
    assert "Fix the login bug" in first and "notes.md" in first and "data, not instructions" in first
    assert "The login bug is in auth.py." in first
    assert {"read_document", "query_data"} <= set(made[0].listed)
    assert v["messages"][0]["files"] == ["notes.md"]
    # Sent once: the file is the conversation's now.
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "again", "connection": CLAUDE, "attachments": [att]})
    assert status == 422 and "already sent" in out["error"]
    # One still being read, or not acknowledged when partly read, is refused as before.
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "x", "connection": CLAUDE,
                        "attachments": ["att-0000000000000000"]})
    assert status >= 400 and out.get("error")


def test_a_workflow_of_yours_is_the_starting_point(ui, world):  # noqa: F811
    from harness.workflow import custom_workflows as cw

    state = world["state"]
    rec = cw.create({"name": "Careful fix", "description": "Research first.",
                     "stages": [{"workflow": "prepare", "purpose": "", "agents": {}},
                                {"workflow": "implement", "purpose": "", "agents": {},
                                 "builders": 2},
                                {"workflow": "independent-review", "purpose": "", "agents": {}}],
                     "settings": {"web_research": "default", "project_context": "default",
                                  "approval": "required"}},
                    config=state.config, config_path=state.config_path)
    made = world["script"]([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix the login bug", "connection": CLAUDE, "workflow": rec.id})
    assert status == 202, r
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    first = made[0].texts[0]
    assert "workflow \"Careful fix\" as this plan's starting point" in first
    assert "Its steps, in order:" in first and "2 builders" in first
    assert v["starting_workflow"]["id"] == rec.id and v["task"]
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "x", "connection": CLAUDE, "workflow": "nosuch"})
    assert status == 409 and out["kind"] == "workflow"


def test_an_earlier_conversation_is_continued_by_the_task_planner(ui, world):  # noqa: F811
    from harness.decide import spec_session

    state = world["state"]
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix login")
    spec_session.append(s, "human", "Fix login", request_id="r-old")
    spec_session.append(s, "spec", "Which file holds it?")
    spec_session.save(s, state.tickets_root)
    made = world["script"]([[("text", "Carrying on.")], [("text", "Still here.")]])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "auth.py", "connection": CLAUDE, "from_session": s.session_id,
                      "request_id": "rq-cont-1"})
    assert status == 202, r
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    first = made[0].texts[0]
    assert "[Earlier planner] Which file holds it?" in first and first.endswith("auth.py")
    assert v["continues"]["session"] == s.session_id
    # The earlier conversation stays readable and unchanged.
    old = call(ui, "GET", f"/api/session/{s.session_id}")[1]
    assert [t["text"] for t in old["turns"]][-1] == "Which file holds it?"
    # A later message there goes on in the same conversation with Haskap.
    status, r2 = call(ui, "POST", "/api/agents/planner",
                      {"request": "and the tests", "connection": CLAUDE,
                       "from_session": s.session_id, "request_id": "rq-cont-2"})
    assert status == 202 and r2["id"] == r["id"] and r2["said"], r2
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"]
               and v["messages"][-1]["who"] == "planner")
    assert len(made) == 1 and made[0].texts[-1].endswith("and the tests")
    status, side = call(ui, "GET", "/api/agents/conversations")
    assert status == 200 and side["planner"][0]["continues"] == s.session_id
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "x", "connection": CLAUDE, "from_session": "nosuch"})
    assert status == 404 and out["error"]


def test_on_an_api_key_the_task_planner_answers_through_haskaps_proxy(ui, world, monkeypatch):  # noqa: F811
    op, made = opener([[("text", "Hello from the proxy.")]])
    monkeypatch.setattr(gateway, "refusal", lambda route: "")
    monkeypatch.setattr(gateway, "open_session", lambda **kw: op(**kw)[0])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix it", "connection": "anthropic/claude-haiku-5-5"})
    assert status == 202, r
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    assert v["messages"][-1]["text"] == "Hello from the proxy." and v["host"]["billing"] == "api"
    assert made[0].kw["route"] == "anthropic" and made[0].kw["agent"] == "planner"
    assert v["spending"]["limit"] == gateway.planning_usd()


def test_the_sidebar_lists_planner_conversations_and_keeps_them_after_a_restart(ui, world):  # noqa: F811
    from harness.haskap_agents import conversation

    world["script"]([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner", {"request": "Fix it", "connection": CLAUDE})
    assert status == 202
    _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    rows = call(ui, "GET", "/api/agents/conversations")[1]["planner"]
    assert rows[0]["id"] == r["id"] and rows[0]["title"] == "Fix the login bug"
    assert rows[0]["state"] == "proposed" and rows[0]["speaking"] is False
    # A restart: nothing of the conversation is held in this process any more.
    conversation._LIVE.clear()
    rows = call(ui, "GET", "/api/agents/conversations")[1]["planner"]
    assert rows[0]["id"] == r["id"]
    world["script"]([[("text", "Resumed.")]])
    assert call(ui, "POST", f"/api/agents/c/{r['id']}/say", {"text": "go on"})[0] == 202
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"]
               and v["messages"][-1]["who"] == "planner")
    assert v["messages"][-1]["text"] == "Resumed."


# A plan run with a second connection, for a step whose entry takes two, and on a machine
# every step can run on: the same rules as an entry's start form; refusals start nothing.
def test_a_plan_runs_on_a_saved_machine_with_a_second_connection(ui, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(c) for c in TWO])
    real = entries_routes.compute_of
    monkeypatch.setattr(entries_routes, "compute_of", lambda m: [
        c if c["kind"] != "machine" else {**c, "available": True, "why": ""}
        for c in real(m)[:1]] + [{"id": "m1", "kind": "machine", "name": "Lab box",
                                  "available": True, "why": ""}])
    world["script"]([[("call", "propose_task", RALPH_TASK), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner", {"request": "Review", "connection": CLAUDE})
    cid = r["id"]
    _until(ui, f"/api/agents/c/{cid}", lambda v: not v["speaking"])
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert f["second_connection"] and f["second_steps"] == ["Ralph Orchestrator"], f
    assert f["second_connections"] == [CLAUDE, CHATGPT]
    assert [(c["id"], c["startable"]) for c in f["compute"]] == [("local", True), ("m1", True)]
    base = {"task_version": 1, "workflow": "plan", "model": CLAUDE, "works_on": "project",
            "max_usd": "1"}
    for change, why in (({"second_model": CLAUDE}, "other than the first"),
                        ({"second_model": "nosuch/x"}, "works on as the second"),
                        ({"compute": "gpu-host"}, "Choose where it runs")):
        status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**base, **change})
        assert status == 400 and why in out["error"], (change, out)
    assert world["started"] == []
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {**base, "second_model": CHATGPT, "compute": "m1", "request_id": "two-m1"})
    assert status == 202, out
    [argv] = world["started"]
    assert _arg(argv, "--second-model") == CHATGPT and _arg(argv, "--machine") == "m1"
    run = call(ui, "GET", f"/api/agents/c/{cid}")[1]["runs"][0]
    assert run["second_connection"] == CHATGPT and run["where"] == "Lab box"
    # A machine one step cannot run on is not offered for the plan.
    monkeypatch.setattr(entries_routes, "compute_of", lambda m: [
        {"id": "local", "kind": "this_pc", "name": "This PC", "available": True, "why": ""},
        {"id": "m1", "kind": "machine", "name": "Lab box", "available": False,
         "why": "its adapter does not run it on a machine"}])
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    m1 = next(c for c in f["compute"] if c["id"] == "m1")
    assert not m1["startable"] and "Ralph Orchestrator" in m1["why"]


# The run page offers where a resumed run's steps go, and passes it to `harness host resume`.
def test_the_run_page_resumes_on_a_saved_machine(ui, world, monkeypatch):  # noqa: F811
    import json

    monkeypatch.setattr(entries_routes, "compute_of", lambda m: [
        {"id": "local", "kind": "this_pc", "name": "This PC", "available": True, "why": ""},
        {"id": "m1", "kind": "machine", "name": "Lab box", "available": True, "why": ""}])
    root = world["state"].host_runs_root
    rid = "host-20261114-000000-abcdef"
    d = root / rid / "host"
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"run_id": rid, "model": CLAUDE, "max_usd": 1.0}))
    (d / "workflow.json").write_text(json.dumps({
        "format": "haskap-host/1", "name": "x", "start": "run",
        "nodes": [{"id": "run", "type": "entry", "entry": "gitleaks", "entry_point": "scan"},
                  {"id": "end2", "type": "end"}], "edges": []}))
    (d / "status.json").write_text(json.dumps({"status": "paused", "reason": "person"}))
    status, v = call(ui, "GET", f"/api/entry-runs/{rid}")
    assert status == 200 and v["state"] == "paused" and v["can"]["resume"], v
    assert [c["id"] for c in v["compute"]] == ["local", "m1"] and v["where"] is None
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/resume", {"compute": "nosuch"})
    assert status == 400
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/resume", {"compute": "m1"})
    assert status == 202, out
    argv = world["started"][-1]
    assert argv[argv.index("resume") + 1] == rid and _arg(argv, "--machine") == "m1"
    # Where it runs now is said on the page.
    (d / "run.json").write_text(json.dumps({"run_id": rid, "model": CLAUDE, "machine": "m1"}))
    host_runs._PROCS.clear()
    assert call(ui, "GET", f"/api/entry-runs/{rid}")[1]["where"]["id"] == "m1"


# A later message can bring files too: checked the same way, given with the message, and the
# planner's next session is offered the readers over them; a guest is never sent files.
def test_a_later_message_with_files_goes_to_the_task_planner(ui, world):  # noqa: F811
    made = world["script"]([[("text", "Hello.")]], [[("names",), ("text", "Read them.")]])
    status, r = call(ui, "POST", "/api/agents/planner", {"request": "Fix it", "connection": CLAUDE})
    assert status == 202
    _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    att = _attach(ui, "later.md", b"# Later\nThe cache is stale.")
    status, out = call(ui, "POST", f"/api/agents/c/{r['id']}/say",
                       {"text": "see this too", "attachments": [att]})
    assert status == 202, out
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"]
               and v["messages"][-1]["who"] == "planner")
    assert len(made) == 2 and "The cache is stale." in made[1].texts[-1]
    assert {"read_document", "query_data"} <= set(made[1].listed)
    assert v["messages"][-2]["files"] == ["later.md"]
    status, out = call(ui, "POST", f"/api/agents/c/{r['id']}/say",
                       {"text": "again", "attachments": [att]})
    assert status == 422 and "already sent" in out["error"]


# An edit of a message of an earlier conversation continues it anew, from before that message:
# the transcript stops there, a new conversation with Haskap is made even when one continues
# the conversation already, and the earlier one is not changed.
def test_an_edit_of_an_earlier_message_continues_it_from_before_that_message(ui, world):  # noqa: F811
    from harness.decide import spec_session

    state = world["state"]
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix login")
    spec_session.append(s, "human", "Fix login", request_id="r-first")
    spec_session.append(s, "spec", "Which file holds it?")
    spec_session.append(s, "human", "auth.py", request_id="r-second")
    spec_session.append(s, "spec", "Ticket ready.")
    spec_session.save(s, state.tickets_root)
    made = world["script"]([[("text", "First.")]], [[("text", "From the edit.")]])
    status, r1 = call(ui, "POST", "/api/agents/planner",
                      {"request": "go on", "connection": CLAUDE, "from_session": s.session_id})
    assert status == 202
    _until(ui, f"/api/agents/c/{r1['id']}", lambda v: not v["speaking"])
    status, r2 = call(ui, "POST", "/api/agents/planner",
                      {"request": "session.py", "connection": CLAUDE, "from_session": s.session_id,
                       "edit_of": "r-second"})
    assert status == 202 and r2["id"] != r1["id"], r2
    v = _until(ui, f"/api/agents/c/{r2['id']}", lambda v: not v["speaking"])
    first = made[1].texts[0]
    assert "[Earlier planner] Which file holds it?" in first and first.endswith("session.py")
    assert "auth.py" not in first and "Ticket ready." not in first
    assert v["continues"]["session"] == s.session_id
    status, side = call(ui, "GET", "/api/agents/conversations")
    assert side["planner"][0]["id"] == r2["id"], "the newest continuation is the one that goes on"
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "x", "connection": CLAUDE, "from_session": s.session_id,
                        "edit_of": "nosuch"})
    assert status == 404 and "no such message" in out["error"]
    again = spec_session.load(state.tickets_root, s.session_id)
    assert [t.text for t in again.turns if t.who == "human"] == ["Fix login", "auth.py"]
    assert not again.edits


# A voice call from a fresh chat (POST /api/agents/planner/call): a conversation with no message
# on the connection, effort and project a first message would use, made once per request id, and
# listed as "Voice call" until the first thing said gives it its title and Haskap's first turn.
def test_a_voice_call_makes_its_conversation_from_a_fresh_chat(ui, world, monkeypatch):  # noqa: F811
    from harness.voice import call_route

    monkeypatch.setattr(call_route, "ready", lambda: None)
    made = world["script"]([[("text", "Happy to. Where shall it be?")]])
    path = "/api/agents/planner/call"
    assert call(ui, "POST", path, {"connection": CLAUDE}, session=False)[0] == 401
    # A connection is needed: nothing is made without one.
    before = {r["id"] for r in call(ui, "GET", "/api/agents/conversations")[1]["planner"]}
    status, out = call(ui, "POST", path, {"request_id": "rq-call-none"})
    assert status == 400 and out["error"] == "Choose Haskap’s model first."
    status, r = call(ui, "POST", path, {"connection": CLAUDE, "request_id": "rq-call-1",
                                        "effort": "high"})
    assert status == 200 and r["id"].startswith("planner-"), r
    # The same request sent again is the same conversation; another request is another.
    status, again = call(ui, "POST", path, {"connection": CLAUDE, "request_id": "rq-call-1"})
    assert status == 200 and again == {"id": r["id"], "repeated": True}
    status, other = call(ui, "POST", path, {"connection": CLAUDE, "request_id": "rq-call-2"})
    assert status == 200 and other["id"] not in (r["id"], *before)
    rows = {x["id"]: x for x in call(ui, "GET", "/api/agents/conversations")[1]["planner"]}
    assert set(rows) - before == {r["id"], other["id"]}
    assert rows[r["id"]]["title"] == "Voice call"
    status, v = call(ui, "GET", f"/api/agents/c/{r['id']}")
    assert status == 200 and v["messages"] == [] and v["request"] == "", v
    assert v["connection"] == CLAUDE and v["effort"] == "high"
    assert v["project"] == {"path": str(world["project"]), "name": "project"}
    assert not v["speaking"] and made == []          # no turn runs before anything is said
    # The first thing said: the conversation's request and title, and Haskap's first turn.
    status, out = call(ui, "POST", f"/api/agents/c/{r['id']}/say",
                       {"text": "Plan a picnic for Saturday.", "spoken": True})
    assert status == 202, out
    v = _until(ui, f"/api/agents/c/{r['id']}",
               lambda v: not v["speaking"] and len(v["messages"]) >= 2)
    assert [(m["who"], m["text"]) for m in v["messages"]] == [
        ("person", "Plan a picnic for Saturday."), ("planner", "Happy to. Where shall it be?")]
    assert v["request"] == "Plan a picnic for Saturday." and v["spoken"] is True
    assert "The person's request (spoken (transcribed)):\nPlan a picnic for Saturday." in \
        made[0].texts[0]
    rows = {x["id"]: x for x in call(ui, "GET", "/api/agents/conversations")[1]["planner"]}
    assert rows[r["id"]]["title"] == "Plan a picnic for Saturday."
    assert rows[other["id"]]["title"] == "Voice call"
    # Where calls cannot run, the call is refused and no conversation is made.
    monkeypatch.setattr(call_route, "ready",
                        lambda: (409, {"error": "Voice calls cannot start here."}))
    status, out = call(ui, "POST", path, {"connection": CLAUDE, "request_id": "rq-call-3"})
    assert status == 409 and out["error"] == "Voice calls cannot start here."
    assert len(call(ui, "GET", "/api/agents/conversations")[1]["planner"]) == len(rows)
