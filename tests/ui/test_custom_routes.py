# tests/ui/test_custom_routes.py
# Purpose: Checks the custom agent and custom workflow routes on the real UI server: agents' create and edit, duplicate, disable, rename, delete, preview, export and import; no agent text draft.
# Used by: pytest (scripts/run_tests.py collects it).
# The server is harness.ui.server on a loopback port with the owner's session
# (tests/support/signin.py); the stores are the test's own XDG_CONFIG_HOME; connections come
# from tests/support/team_world.py; nothing reaches a provider.
# Haskap makes the workflow that runs each plan (tests/haskap_agents): the workflow editor's
# routes (create, edit, validate, draft) no longer exist.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from harness.catalog import custom
from harness.workflow import custom_workflows as cw
from tests.support import signin
from tests.support import team_world as tw

PLAIN = {"name": "Plain change", "stages": [{"workflow": "prepare"}, {"workflow": "implement"},
                                            {"workflow": "independent-review"}]}


# The real UI server on a loopback port, signed in as the owner; children it would spawn
# are refused unless a test stands one in. Stopped after the test.
@pytest.fixture
def ui(tmp_path, monkeypatch):
    from harness.ui import server

    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    config = tw.config().model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    (tmp_path / "runs").mkdir()
    srv = server.serve(config=config, config_path=tw.CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    spawned: list[list[str]] = []

    # No child may start unless a test stands one in.
    def refuse(argv, **_kw):
        spawned.append(argv)
        raise AssertionError(f"a child was started: {argv}")

    state.spawn = refuse
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    out = {"base": base, "session": signin.owner_session(base), "state": state,
           "spawned": spawned, "rts": rts, "config": config}
    yield out
    srv.shutdown()
    srv.server_close()


# Sends a request as the signed-in page does. Returns: (status, decoded JSON body).
def call(ui: dict, method: str, path: str, body=None, *, session: bool = True):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ui["base"] + path, data=data, method=method)
    if session:
        req.add_header(signin.HEADER, ui["session"])
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# A custom agent's life on the page: created from its capabilities, listed with the workflows
# using it and where it can work, refused deletion while one does (with their names), copied
# from a built-in (which is unchanged), disabled and deleted once free.
def test_agent_routes(ui):
    status, got = call(ui, "POST", "/api/custom/agents",
                       {"name": "Comparative Evaluator", "capabilities": ["project_context"]})
    assert status == 200 and got["ok"]
    cid = got["agent"]["id"]
    ok = {e["protocol"] for e in got["agent"]["eligible_for"] if e["ok"]}
    assert "coordinator" in ok and "writer" not in ok
    status, got = call(ui, "POST", "/api/custom/agents",
                       {"name": "Shell only", "capabilities": ["run_commands"]})
    assert status == 422 and got["problems"] == [{"field": "capabilities", "message": (
        "Run commands needs Read files. Turn it on too.")}]
    wf = {**PLAIN, "stages": [*PLAIN["stages"][:2],
                              {"workflow": "independent-review",
                               "agents": {"coordinator": cid}}]}
    made = {"workflow": {"id": cw.create(wf, config=ui["config"], config_path=tw.CONFIG).id}}
    status, got = call(ui, "GET", "/api/custom/agents")
    row = next(a for a in got["agents"] if a["id"] == cid)
    assert row["used_by"] == ["Plain change"] and got["artifacts"]
    assert {c["id"] for c in got["capabilities"]} >= {"read_files", "run_commands"}
    assert "builder" in {t["id"] for t in got["templates"]} and got["protocols"]
    status, got = call(ui, "DELETE", f"/api/custom/agents/{cid}")
    assert status == 409 and got["used_by"] == ["Plain change"]
    assert got["error"] == "Used by Plain change. Remove it there first, or disable it."
    assert custom.get(cid) is not None

    # A built-in agent's Duplicate went with its editor: its route is not found.
    assert call(ui, "POST", "/api/agent-profiles/builder/duplicate", {})[0] == 404
    status, got = call(ui, "POST", f"/api/custom/agents/{cid}/disable", {})
    assert status == 200 and got["agent"]["enabled"] is False
    # The workflow that uses it is one the earlier Workflows page saved; with that page gone it
    # is removed through its own module, and the agent is then free to delete.
    cw.delete(made["workflow"]["id"])
    assert call(ui, "DELETE", f"/api/custom/agents/{cid}")[0] == 200


# Export then import of an agent through the routes: the agent file holds no id, its import
# makes a new agent with a free name; a workflow is neither exported nor imported any more (the
# earlier Workflows page is gone), and nothing is written for one; a file over the size limit is
# refused before it is read.
def test_export_and_import_routes(ui):
    cid = custom.create({"name": "Planner", "template": "research"}).id
    rec = cw.create({**PLAIN, "stages": [{"workflow": "prepare", "agents": {"research": cid}},
                                         *PLAIN["stages"][1:]]},
                    config=ui["config"], config_path=tw.CONFIG)
    status, got = call(ui, "POST", "/api/custom/export", {"workflow": rec.id})
    assert status == 400 and not got["ok"]
    file = cw.export_workflow(rec.id)
    status, got = call(ui, "POST", "/api/custom/import", {"file": file, "confirm": True})
    assert status == 422 and "holds a workflow" in got["problems"][0]
    assert len(cw.listing()["workflows"]) == 1

    status, got = call(ui, "POST", "/api/custom/export", {"agent": cid})
    assert status == 200 and got["file"]["format"] == "haskap-agent"
    assert cid not in json.dumps(got["file"])
    status, got = call(ui, "POST", "/api/custom/import", {"file": got["file"], "confirm": True})
    assert status == 200 and got["agent"]["name"] == "Planner 2"

    big = {"format": "haskap-workflow", "version": 1, "pad": "x" * (400 * 1024)}
    status, got = call(ui, "POST", "/api/custom/import", {"file": big})
    assert status == 413 and got["problems"] == ["The file is larger than 256 KB."]


# There is no Draft with Designer: its route answers nothing and starts no child (agents are
# made through Haskap, in a conversation: tests/haskap_agents).
def test_there_is_no_agent_draft_route(ui):
    status, _got = call(ui, "POST", "/api/custom/agents/draft", {"notes": "Reviews migrations."})
    assert status == 404 and ui["spawned"] == [] and custom.listing()["agents"] == {}


# Every custom route needs the owner's session.
def test_routes_need_the_session(ui):
    for method, path in (("GET", "/api/custom/agents"),
                         ("POST", "/api/custom/agents/draft"), ("DELETE", "/api/custom/agents/x"),
                         ("POST", "/api/custom/import")):
        status, _ = call(ui, method, path, {} if method == "POST" else None, session=False)
        assert status in (401, 403), (method, path, status)



# A write body over the 64 KiB limit is refused with 413 and a plain message, not read as an
# empty request that answers a misleading 400.
def test_a_message_over_the_body_limit_gets_a_plain_413(ui):
    status, got = call(ui, "POST", "/api/agents/planner",
                       {"goal": "x" * 70_000, "connection": "c"})
    assert status == 413
    assert "too large" in got["error"]
