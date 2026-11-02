# tests/ui/test_custom_routes.py
# Purpose: Checks the custom agent and custom workflow routes on the real UI server: agents' create and edit, duplicate, disable, rename, delete, preview, Designer's agent text draft, export and import.
# Used by: pytest (scripts/run_tests.py collects it).
# The server is harness.ui.server on a loopback port with the owner's session
# (tests/support/signin.py); the stores are the test's own XDG_CONFIG_HOME; connections come
# from tests/support/team_world.py. The drafting child is stood in at UIState.spawn (its
# sandboxed run is tests/planning/test_designer_drafting.py's); nothing reaches a provider.
# Workflows are made in a conversation with Designer (tests/planning/test_designer.py): the
# workflow editor's routes (create, edit, validate, draft) no longer exist.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from harness.catalog import custom
from harness.runtime import agent_profiles as ap
from harness.workflow import custom_workflows as cw
from harness.workflow import drafting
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


# A saved workflow's life on My workflows: listed and read, renamed (version 2), disabled,
# duplicated, its parameters, deleted. The workflow editor's routes are gone: creating,
# editing, validating or drafting a workflow through them answers 404 and writes nothing.
def test_workflow_routes(ui):
    status, got = call(ui, "GET", "/api/custom/workflows")
    assert status == 200 and got["workflows"] == [] and "stage_options" not in got
    for method, path in (("POST", "/api/custom/workflows"), ("POST", "/api/custom/workflows/validate"),
                         ("POST", "/api/custom/workflows/draft")):
        assert call(ui, method, path, {"record": PLAIN, "description": "Build it."})[0] == 404
    assert cw.listing()["workflows"] == {} and ui["spawned"] == []

    edited = {**PLAIN, "stages": [PLAIN["stages"][0], {"workflow": "implement", "builders": 2},
                                  PLAIN["stages"][2]]}
    wid = cw.create(edited, config=ui["config"], config_path=tw.CONFIG).id
    status, got = call(ui, "GET", f"/api/custom/workflows/{wid}")
    assert status == 200 and got["workflow"]["version"] == 1
    assert got["workflow"]["line"] == "Plan a change → Build (2 builders) → Review independently"
    assert call(ui, "PUT", f"/api/custom/workflows/{wid}", PLAIN)[0] == 404
    assert cw.get(wid).version == 1
    status, got = call(ui, "POST", f"/api/custom/workflows/{wid}/rename", {"name": "Two builders"})
    assert got["workflow"]["version"] == 2
    assert status == 200 and got["workflow"]["name"] == "Two builders"
    status, got = call(ui, "POST", f"/api/custom/workflows/{wid}/disable", {})
    assert got["workflow"]["state"] == "disabled"
    status, got = call(ui, "POST", f"/api/custom/workflows/{wid}/duplicate", {})
    assert status == 200 and got["workflow"]["id"] != wid
    assert got["workflow"]["name"] == "Two builders copy"
    status, got = call(ui, "POST", f"/api/custom/workflows/{wid}/parameters", {})
    assert status == 200 and got["parameters"]["builders"] == 2
    assert got["parameters"]["custom_workflow"]["id"] == wid
    assert call(ui, "DELETE", f"/api/custom/workflows/{wid}")[0] == 200
    assert call(ui, "GET", f"/api/custom/workflows/{wid}")[0] == 404
    assert call(ui, "GET", "/api/custom/workflows/cw-zz")[0] == 404


# The graph preview draws a valid record through the existing renderer and refuses an
# invalid one; it saves nothing.
def test_preview(ui):
    backwards = {**PLAIN, "stages": list(reversed(PLAIN["stages"]))}
    status, graph = call(ui, "POST", "/api/plan/graph", {"custom_workflow": PLAIN})
    assert status == 200 and graph["title"] == "Plain change", graph
    assert graph.get("nodes")
    status, got = call(ui, "POST", "/api/plan/graph", {"custom_workflow": backwards})
    assert status == 422 and "Review independently runs after Build" in got["error"]
    assert cw.listing()["workflows"] == {}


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

    before = ap.get("builder").chain()
    status, got = call(ui, "POST", "/api/agent-profiles/builder/duplicate", {})
    assert status == 200 and got["agent"]["template"] == "builder"
    assert "edit_files" in got["agent"]["capabilities"]
    assert ap.get("builder").chain() == before
    status, got = call(ui, "POST", f"/api/custom/agents/{cid}/disable", {})
    assert status == 200 and got["agent"]["enabled"] is False
    assert call(ui, "DELETE", f"/api/custom/workflows/{made['workflow']['id']}")[0] == 200
    assert call(ui, "DELETE", f"/api/custom/agents/{cid}")[0] == 200


# Export then import through the routes: the preview writes nothing; the confirmed import
# makes a new workflow and new agents; a file over the size limit is refused before it is
# read.
def test_export_and_import_routes(ui):
    cid = custom.create({"name": "Planner", "template": "research"}).id
    rec = cw.create({**PLAIN, "stages": [{"workflow": "prepare", "agents": {"research": cid}},
                                         *PLAIN["stages"][1:]]},
                    config=ui["config"], config_path=tw.CONFIG)
    status, got = call(ui, "POST", "/api/custom/export", {"workflow": rec.id})
    assert status == 200 and got["name"] == "plain-change.haskap-workflow.json"
    file = got["file"]
    assert rec.id not in json.dumps(file) and cid not in json.dumps(file)

    status, got = call(ui, "POST", "/api/custom/import", {"file": file})
    assert status == 200 and got["preview"]["agents"][0]["name"] == "Planner 2"
    assert len(cw.listing()["workflows"]) == 1
    status, got = call(ui, "POST", "/api/custom/import", {"file": file, "confirm": True})
    assert status == 200 and got["workflow"]["id"] != rec.id and len(got["agents"]) == 1
    assert len(cw.listing()["workflows"]) == 2

    status, got = call(ui, "POST", "/api/custom/export", {"agent": cid})
    assert status == 200 and got["file"]["format"] == "haskap-agent"
    status, got = call(ui, "POST", "/api/custom/import", {"file": got["file"], "confirm": True})
    assert status == 200 and got["agent"]["name"] == "Planner 3"

    big = {"format": "haskap-workflow", "version": 1, "pad": "x" * (400 * 1024)}
    status, got = call(ui, "POST", "/api/custom/import", {"file": big})
    assert status == 413 and got["problems"] == ["The file is larger than 256 KB."]


# Draft with Designer with no eligible model answers "no model" at once and starts no child;
# with one, the window's drafting child (stood in here) answers, the text comes back with the
# requests it used, nothing is saved, and the child was one this window can stop.
def test_agent_draft_route(ui, monkeypatch):
    # The window may have filled Designer from a connected plan at its start; a person who
    # cleared it has no drafting model.
    ap.clear(drafting.PROFILE)
    status, got = call(ui, "POST", "/api/custom/agents/draft", {"notes": "Reviews migrations."})
    assert status == 200 and got == {"ok": False, "kind": "no_model",
                                     "message": drafting.NO_MODEL, "requests": 0, "tried": []}
    assert ui["spawned"] == []
    status, got = call(ui, "POST", "/api/custom/agents/draft", {"notes": "  "})
    assert status == 422 and got["kind"] == "input"

    ap.save(drafting.PROFILE, tw.sel(tw.CHATGPT, tw.GPT), [], rts=ui["rts"])
    monkeypatch.setattr(drafting, "_routes_now", lambda: ui["rts"])
    state = ui["state"]
    seen: dict = {}

    # The designer-draft child: answers with the agent's text, as run_drafting would.
    class Child:
        returncode = 0
        pid = 0

        # Records the drafting id it was given and that the window holds it.
        def __init__(self, argv, **_kw):
            self.own = argv[argv.index("--drafting-id") + 1]
            seen["argv"] = argv

        # Writes the draft into the child's run directory.
        def communicate(self, timeout=None):
            seen["held"] = self.own in state._draft_procs
            out = {"description": "Reviews migrations.", "purpose": "Checks each migration.",
                   "instructions": "Read it first."}
            drafting.write_answer(ui["config"].runs_root / self.own, {
                "ok": True, "out": out, "model": tw.GPT, "route": tw.CHATGPT, "requests": 1})
            return "", ""

    state.spawn = Child
    status, got = call(ui, "POST", "/api/custom/agents/draft",
                       {"notes": "Reviews SQL migrations.", "capabilities": ["read_files"]})
    assert status == 200 and got["ok"], got
    assert got["draft"]["purpose"] == "Checks each migration." and got["requests"] == 1
    assert got["model"]["route"] == tw.CHATGPT
    assert "designer-draft" in seen["argv"] and seen["held"]
    assert state._draft_procs == {} and custom.listing()["agents"] == {}
    assert not [p for p in ui["config"].runs_root.iterdir() if p.name.startswith("designer-")]

    state.stop_drafts()
    status, got = call(ui, "POST", "/api/custom/agents/draft", {"notes": "Again."})
    assert got["kind"] == "stopping"


# Every custom route needs the owner's session.
def test_routes_need_the_session(ui):
    for method, path in (("GET", "/api/custom/workflows"), ("GET", "/api/custom/agents"),
                         ("POST", "/api/custom/agents/draft"), ("DELETE", "/api/custom/agents/x"),
                         ("POST", "/api/custom/import")):
        status, _ = call(ui, method, path, {} if method == "POST" else None, session=False)
        assert status in (401, 403), (method, path, status)


# Custom arrangement lives only in its sidecar: new and duplicated workflows are Uncategorized,
# category order and collapsed state persist, unsupported rows stay separate, deleting a category
# keeps its workflows, and deleting a workflow prunes it. No arrangement changes export or history.
def test_workflow_arrangement_routes(ui):
    from harness.workflow import workflow_arrangement as arrangement

    a = cw.create({**PLAIN, "name": "First"}, config=ui["config"], config_path=tw.CONFIG)
    b = cw.create({**PLAIN, "name": "Second"}, config=ui["config"], config_path=tw.CONFIG)
    original = cw.get(a.id).dump()
    exported = cw.export_workflow(a.id)
    status, got = call(ui, "GET", "/api/custom/workflows")
    assert status == 200 and got["uncategorized"] == [a.id, b.id]
    assert got["categories"] == [] and got["category_problem"] == ""

    status, got = call(ui, "POST", "/api/custom/workflow-categories",
                       {"name": "  Research\n   notes "})
    assert status == 200 and got["category"]["name"] == "Research notes"
    cid = got["category"]["id"]
    assert arrangement.CATEGORY_ID_RE.fullmatch(cid)
    assert call(ui, "POST", "/api/custom/workflow-categories", {"name": " research NOTES "})[0] == 422
    assert call(ui, "POST", "/api/custom/workflow-categories", {"name": " "})[0] == 422
    for wid in (a.id, b.id):
        assert call(ui, "POST", f"/api/custom/workflows/{wid}/move", {"category_id": cid})[0] == 200
    assert call(ui, "POST", f"/api/custom/workflows/{a.id}/move", {})[0] == 422
    assert call(ui, "POST", f"/api/custom/workflows/{a.id}/reorder", {"before": None})[0] == 200
    assert call(ui, "POST", f"/api/custom/workflow-category/{cid}/collapse", {"collapsed": 1})[0] == 422
    assert call(ui, "POST", f"/api/custom/workflow-category/{cid}/collapse",
                {"collapsed": True})[0] == 200
    status, got = call(ui, "POST", f"/api/custom/workflows/{a.id}/duplicate", {})
    assert status == 200
    duplicate = got["workflow"]["id"]

    unsupported = "cw-abcdefabcd"
    (cw._dir() / f"{unsupported}.json").write_text(json.dumps({
        "schema": 2, "id": unsupported, "name": "Future"}), encoding="utf-8")
    status, got = call(ui, "GET", "/api/custom/workflows")
    assert status == 200 and got["categories"] == [{
        "id": cid, "name": "Research notes", "collapsed": True, "workflows": [b.id, a.id]}]
    assert got["uncategorized"] == [duplicate]
    grouped = set(got["uncategorized"]) | {wid for c in got["categories"]
                                           for wid in c["workflows"]}
    assert unsupported not in grouped
    assert any(row["id"] == unsupported and row["state"] == "unsupported"
               for row in got["workflows"])
    assert cw.export_workflow(a.id) == exported and cw.get(a.id).dump() == original

    assert call(ui, "POST", f"/api/custom/workflow-category/{cid}/rename",
                {"name": " Renamed   group "})[0] == 200
    assert call(ui, "POST", "/api/custom/workflow-category/cwc-0000000000/rename",
                {"name": "Missing"})[0] == 404
    assert call(ui, "POST", f"/api/custom/workflows/{a.id}/reorder",
                {"before": duplicate})[0] == 422
    assert call(ui, "POST", f"/api/custom/workflows/{a.id}/reorder",
                {"before": "cw-0000000000"})[0] == 404
    status, got = call(ui, "POST", f"/api/custom/workflow-category/{cid}/delete", {})
    assert status == 200 and got["moved"] == [b.id, a.id]
    status, got = call(ui, "GET", "/api/custom/workflows")
    assert got["categories"] == [] and got["uncategorized"] == [b.id, a.id, duplicate]

    assert call(ui, "DELETE", f"/api/custom/workflows/{a.id}")[0] == 200
    status, got = call(ui, "GET", "/api/custom/workflows")
    assert got["uncategorized"] == [b.id, duplicate]
    saved = json.loads(arrangement.store_path().read_text(encoding="utf-8"))
    assert a.id not in json.dumps(saved)
