# tests/ui/test_run_graph.py
# Purpose: Checks the run's graph (harness/ui/run_graph.py, GET /api/run/<id>/graph) as
#   built from a run's records.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_process_graph.py (_links_resolve).
#
# The runs are simulated records written by the harness's own writers
# (tests/support/graph_world.py), shaped as real runs write them:
# a failed run: research on the Kimi Platform API, the test engineer refused on Kimi
# Code and handed to the GLM Coding Plan by its chain, then stopped at its request
# bound, the run recorded as paused (this version) or failed (a harness fault);
# a resumed run in its second round: a lead builder working with three helpers at once
# (one with a queued helper of its own), two reviewers who reviewed round one (one
# blocked), and the coordinator's revision loop;
# a completed run waiting for approval, and a run whose call moved between connections.
# Every assertion is about what the records say: a state, a model and connection, a link
# to the Activity entry, and that nothing is shown that the run's team did not have or
# that did not happen.

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.ui import reader, run_graph
from tests.support import graph_world as gw
from tests.support import probes, signin


# Returns a SHA-256 over every file's relative path and bytes under `path`, in sorted
# order.
def _tree_digest(path: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(path)).encode() + f.read_bytes())
    return h.hexdigest()


# Returns the graph's nodes keyed by id.
def _by_id(g: dict) -> dict:
    return {n["id"]: n for n in g["nodes"]}


# Returns the graph's edges of `kind`, keyed by (from, to).
def _edges(g: dict, kind: str) -> dict:
    return {(e["from"], e["to"]): e for e in g["edges"] if e["kind"] == kind}


# Returns every (kind, id) link of the graph that names no entry of the run's Activity
# timeline or delegation list; empty when all resolve.
def _links_resolve(run_dir: Path, g: dict) -> list:
    lv = reader.live_view(run_dir)
    ops = {o["id"] for o in lv["timeline"]}
    helpers = {n["id"] for n in lv["delegation"]}
    return [(k, i) for k, i in probes.link_ids(g) if i not in (ops if k == "op" else helpers)]


# A runs folder with the paused and the faulted failed run, the origin run and the busy
# run that resumes it.
# Returns: the runs folder.
@pytest.fixture
def runs(tmp_path):
    root = tmp_path / "runs"
    gw.failed_run(root, "run-graph-paused", paused=True)
    gw.failed_run(root, "run-graph-fault", paused=False)
    gw.origin_run(root)
    gw.busy_run(root)
    return root


# ------------------------------------------------------------- the failed run

# The paused run draws research completed on Kimi, the test engineer paused on the GLM
# Coding Plan with its counts, the failed Kimi Code attempt joined by a retry edge with
# its cause, the outcome beside it, and the handoffs done and planned; every link
# resolves.
def test_the_failed_runs_handoff_and_stop_are_drawn_from_its_records(runs):
    g = run_graph.build(runs / "run-graph-paused")
    n = _by_id(g)
    assert g["run"]["phase"] == "paused" and not g["run"]["running"]
    research = n["agent:research"]
    assert research["state"] == "completed" and research["model"]["ref"] == "kimi/kimi-k3"
    assert research["connection"]["id"] == "kimi" and research["connection"]["kind"] == "api"
    assert research["progress"]["requests"] == 4
    te = n["agent:test-engineer"]
    # Where it stopped: the GLM Coding Plan, at its request bound, with its own counts.
    assert te["state"] == "paused" and te["model"]["ref"] == "glm-coding/glm-5.3-flash"
    assert te["connection"]["id"] == "glm-coding" and te["model_recorded"]
    assert te["progress"] == {"requests": 40, "tool_calls": 43}
    # The entry it left: an attempt card on Kimi Code, joined by a retry edge with the cause.
    (att,) = [x for x in g["nodes"] if x["kind"] == "attempt"]
    assert att["attached_to"] == "agent:test-engineer" and att["state"] == "failed"
    assert att["model"]["ref"] == "kimi-code/kimi-for-coding-highspeed" and att["connection"]["id"] == "kimi-code"
    assert att["progress"]["requests"] == 2
    retry = _edges(g, "retry")[(att["id"], "agent:test-engineer")]
    assert retry["state"] == "failed" and retry["label"] == "model not available here"
    (move,) = te["history"]
    assert (move["from_model"]["ref"], move["from_connection"]["id"]) == (
        "kimi-code/kimi-for-coding-highspeed", "kimi-code")
    assert (move["to_model"]["ref"], move["to_connection"]["id"]) == ("glm-coding/glm-5.3-flash", "glm-coding")
    assert not move["paid"]
    # The run ends beside the agent it stopped on.
    assert n["outcome"]["state"] == "paused" and n["outcome"]["row"] == te["row"]
    assert _edges(g, "failure")[("agent:test-engineer", "outcome")]["state"] == "failed"
    # The handoff that happened, and the ones that did not.
    assert _edges(g, "handoff")[("agent:research", "agent:test-engineer")]["state"] == "done"
    assert _edges(g, "handoff")[("agent:test-engineer", "agent:builder-a")]["state"] == "planned"
    assert _links_resolve(runs / "run-graph-paused", g) == []


# Every pause with its work saved is drawn paused on the graph, as the run header draws it,
# and is paused in the run's execution model: a run paused before sending at its request limit
# (paused_scope) too, never failed or ended.
@pytest.mark.parametrize("status", ["paused_scope", "paused_by_owner", "escalated_request_bound"])
def test_a_pause_before_sending_is_drawn_paused(tmp_path, status):
    from tests.support import audit_fixture as F

    run = F.write(tmp_path / "runs" / "run-paused-before", F.run_start(), F.round_start(),
                  F.outcome(status), F.run_end())
    assert run_graph.build(run)["run"]["phase"] == "paused"
    assert reader.live_view(run)["execution"]["run"]["state"] == "paused"


# The faulted run reads as failed, with the fault marked exactly on the test engineer it
# stopped and no separate outcome node or failure edge.
def test_the_live_runs_harness_fault_reads_as_a_failure(runs):
    g = run_graph.build(runs / "run-graph-fault")
    n = _by_id(g)
    assert g["run"]["phase"] == "failed"
    assert n["agent:test-engineer"]["state"] == "failed"
    # The fault is marked on the work it stopped (the test engineer failed with the
    # very error the run stopped on), not drawn as a stage of its own.
    assert "outcome" not in n and not _edges(g, "failure")
    fault = n["agent:test-engineer"]["fault"]
    assert fault["exact"] is True and "Recorded" in fault["basis"]
    assert g["run"]["fault"]["placed"] and g["run"]["state"] == "failed"
    assert [x["id"] for x in g["nodes"] if x.get("fault")] == ["agent:test-engineer"]


# Only the run's own team is drawn; agents that never started are planned and not
# reached, with no links, runs or model; nothing is skipped without a recorded skip;
# helpers of a lead that never started are listed apart with why.
def test_agents_that_never_started_are_planned_and_never_drawn_as_having_run(runs):
    g = run_graph.build(runs / "run-graph-paused")
    n = _by_id(g)
    team = set(gw.team()["parameters"]["agents"])
    top = {x["agent"] for x in g["nodes"] if x["kind"] == "agent"}
    # Exactly the run's team: no catalogue role it did not have.
    assert top == {a for a, v in gw.team()["parameters"]["agents"].items() if not v["parent"]}
    assert {x["agent"] for x in g["nodes"] if x["kind"] == "helper"} <= team
    roles = {x["role"] for x in g["nodes"] if x["role"]}
    assert not roles & {"browser_acceptance", "visual_inspector", "simulated_user", "planner"}
    for aid in ("builder-a", "security-reviewer", "design-reviewer", "coordinator"):
        x = n[f"agent:{aid}"]
        assert x["planned"] and x["state"] == "not_reached", (aid, x["state"])
        assert x["links"] == [] and x["runs"] == [] and x["progress"]["requests"] is None
        assert not x["model"] and x["planned_model"]          # what it would have run, said as planned
    # A conditional agent with no record of a skip was not reached: "skipped"
    # is said only where the run recorded the skip.
    assert n["agent:dependency-check"]["state"] == "not_reached"
    assert not [x["id"] for x in g["nodes"] if x["state"] == "skipped"]
    # Helpers under a lead that never started are not drawn as work: they are
    # listed apart, with why they did not run.
    assert "agent:builder-a--builder-helper" not in n and not _edges(g, "delegation")
    avail = {a["id"]: a for a in g["available"]}
    assert set(avail) == {a for a, v in gw.team()["parameters"]["agents"].items() if v["parent"]}
    assert avail["builder-a--builder-helper"]["lead"] == "agent:builder-a"
    assert "did not run" in avail["builder-a--builder-helper"]["why"]


# --------------------------------------------------------------- the busy run

# In the busy run, three helpers work at once under the lead builder with their own
# models, connections and tool calls; the nested helper hangs from the helper that asked
# and is queued; links resolve.
def test_nested_helpers_work_at_once_under_their_lead(runs):
    g = run_graph.build(runs / "run-graph-busy")
    n = _by_id(g)
    assert g["run"]["running"] and g["run"]["phase"] == "running"
    lead = n["agent:builder-a"]
    assert lead["state"] == "working" and lead["round"] == 2 and lead["rounds"] == 2
    assert lead["model"]["ref"] == "anthropic/claude-opus-5-5" and lead["connection"]["id"] == "claude-code"
    helpers = {i: n[f"helper:{i}"] for i in ("d1", "d2", "d3")}
    assert {h["state"] for h in helpers.values()} == {"working"}
    assert {h["parent"] for h in helpers.values()} == {"agent:builder-a"}
    assert {i: (h["model"]["ref"], h["connection"]["id"]) for i, h in helpers.items()} == {
        "d1": ("glm-coding/glm-5.3-flash", "glm-coding"), "d2": ("kimi-code/k3", "kimi-code"),
        "d3": ("openai/gpt-6.1-sol", "openai")}
    # Each helper's own tool calls, from its own spans.
    assert {i: h["progress"]["tool_calls"] for i, h in helpers.items()} == {"d1": 4, "d2": 7, "d3": 10}
    # The nested helper hangs from the helper that asked, and waits its turn.
    nested = n["helper:d4"]
    assert nested["parent"] == "helper:d1" and nested["state"] == "queued"
    deleg = _edges(g, "delegation")
    assert {deleg[("agent:builder-a", f"helper:{i}")]["state"] for i in helpers} == {"active"}
    assert deleg[("helper:d1", "helper:d4")]["state"] == "done"
    # A configured helper that was asked for is drawn as its requests, not also as planned.
    assert "agent:builder-a--builder-helper" not in n and "agent:builder-a--research-helper" not in n
    assert helpers["d1"]["links"] == [{"kind": "helper", "id": "d1",
                                       "label": "Its entry under the agent that asked"}]
    assert _links_resolve(runs / "run-graph-busy", g) == []


# The reviewers keep their round 1 verdicts and stand planned for round 2, side by side
# after the checks; the coordinator's revision edge is active; the resume names its
# origin and research is reused with no model call recorded.
def test_reviews_the_revision_loop_and_the_resume_are_from_the_records(runs):
    g = run_graph.build(runs / "run-graph-busy")
    n = _by_id(g)
    sec, design = n["agent:security-reviewer"], n["agent:design-reviewer"]
    # Round 1's verdicts are theirs; in round 2 they stand planned for the new change.
    assert [r["result"] for r in sec["runs"]] == ["Blocked candidate A (round 1)"]
    assert [r["result"] for r in design["runs"]] == ["Passed candidate A (round 1)"]
    # Each round on its own: round 1's verdicts never stand for round 2's change.
    assert sec["rounds_view"]["1"]["state"] == "blocked" and design["rounds_view"]["1"]["state"] == "completed"
    assert sec["rounds_view"]["2"]["state"] == "planned" and not sec["rounds_view"]["2"]["result"]
    assert sec["state"] == design["state"] == "planned" and "round 2" in sec["detail"]
    assert sec["model"]["ref"] == "glm-coding/glm-5.3" and sec["connection"]["id"] == "glm-coding"
    rev = _edges(g, "revision")[("agent:coordinator", "agent:builder-a")]
    assert rev["state"] == "active" and "2" in rev["label"]
    assert [r["result"] for r in n["agent:coordinator"]["runs"]] == ["Asked for another round"]
    # Two reviewers side by side in one stage, after the checks.
    assert sec["row"] == design["row"]
    handoff = _edges(g, "handoff")
    assert ("step:checks", sec["id"]) in handoff and ("step:checks", design["id"]) in handoff
    # The resume: what it continues, and research reused from it.
    assert g["run"]["resumed_from"] == "run-graph-origin"
    assert g["run"]["lineage"] == [{"run_id": "run-graph-origin", "found": True}]
    research = n["agent:research"]
    assert research["state"] == "completed" and "Reused" in research["detail"]
    assert research["model_recorded"] is False         # no model call was made in this run


# Building the graph twice gives the same version and writes nothing; a new record
# changes the version and the state while every node id stays.
def test_the_version_changes_only_with_the_records_and_reading_writes_nothing(runs):
    run_dir = runs / "run-graph-busy"
    before = _tree_digest(run_dir)
    a, b = run_graph.build(run_dir), run_graph.build(run_dir)
    assert a["version"] == b["version"]
    assert _tree_digest(run_dir) == before
    gw.finish_helper(run_dir, "d2")
    c = run_graph.build(run_dir)
    assert c["version"] != a["version"]
    assert _by_id(c)["helper:d2"]["state"] == "completed"
    # The rest of the graph keeps its ids: the page can keep its layout.
    assert {x["id"] for x in c["nodes"]} == {x["id"] for x in a["nodes"]}


# A completed run reads as waiting for approval with every agent completed and no
# outcome node; with no publishing destination it reads as completed and approval is
# skipped.
def test_a_completed_run_reads_as_done_and_waits_for_you(tmp_path):
    root = tmp_path / "runs"
    run_dir = gw.completed_run(root)
    g = run_graph.build(run_dir)
    n = _by_id(g)
    assert g["run"]["phase"] == "waiting" and not g["run"]["running"]
    for aid in ("research", "test-engineer", "builder-a", "security-reviewer", "design-reviewer",
                "coordinator"):
        assert n[f"agent:{aid}"]["state"] == "completed", aid
    assert n["step:gate"]["state"] == "completed" and n["step:approve"]["state"] == "waiting"
    assert not [x for x in g["nodes"] if x["state"] in ("working", "queued")]
    assert "outcome" not in n
    assert _links_resolve(run_dir, g) == []
    # With nowhere to publish, it still waits for your approval (nothing is published): said as
    # the run page says it.
    nowhere = run_graph.build(run_dir, destination=None)
    assert nowhere["run"]["phase"] == "waiting" and "No publishing destination" in nowhere["run"]["label"]
    assert _by_id(nowhere)["step:approve"]["state"] == "waiting"


# --------------------------------------------------------------- the endpoint

# Starts the UI server on a free port over `root`, on a daemon thread.
# Returns: (server, base address); the caller shuts it down.
def _serve(root: Path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=root.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# Sends a GET with `headers`.
# Returns: (status, response headers, body), for error statuses too.
def _get(url: str, headers: dict) -> tuple[int, dict, bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


# The graph endpoint refuses a signed-out request, answers a signed-in one with an ETag
# of the version and no-store, answers 304 until a record changes, refuses POST, and
# answers 404 for an unknown run.
def test_the_endpoint_answers_the_owner_only_with_a_version_and_not_modified(runs):
    srv, base = _serve(runs)
    try:
        url = f"{base}/api/run/run-graph-busy/graph"
        status, _h, body = _get(url, {})
        assert status in (401, 403) and b"helper" not in body          # signed out: nothing
        signed = signin.headers(signin.owner_session(base))
        status, headers, body = _get(url, signed)
        g = json.loads(body)
        assert status == 200 and headers["ETag"] == f'"{g["version"]}"'
        assert headers["Cache-Control"] == "no-store" and headers["X-Content-Type-Options"] == "nosniff"
        status, _h, body = _get(url, {**signed, "If-None-Match": headers["ETag"]})
        assert status == 304 and body == b""
        gw.finish_helper(runs / "run-graph-busy", "d1")
        status, headers2, body = _get(url, {**signed, "If-None-Match": headers["ETag"]})
        assert status == 200 and headers2["ETag"] != headers["ETag"]
        # Read-only: nothing is accepted to change a run through it.
        req = urllib.request.Request(url, data=b"{}", method="POST",
                                     headers={**signed, "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=20)
        assert err.value.code in (403, 404, 405)
        status, _h, _b = _get(f"{base}/api/run/run-nope/graph", signed)
        assert status == 404
    finally:
        srv.shutdown()
        srv.server_close()


# When a call moves to another connection, each attempt keeps the tool calls made in its
# own time span.
def test_each_attempts_tool_calls_are_its_own(tmp_path):
    from datetime import UTC, datetime

    from harness.record import events
    from tests.support import audit_fixture as af

    c = gw.Clock(datetime(2026, 10, 11, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(tmp_path / "runs", "run-graph-retry", gw.team(), c)
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                               round=None, ts=c(10)))
    log.record(af.role_ended(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                             round=None, outcome="error", detail="usage limit (simulated)", ts=c(100)))
    log.record(events.ChainTransition(
        agent_id="test-engineer", profile="test-engineer", role="test_engineer", stage="test_design",
        from_index=0, from_route="kimi-code", from_model=gw.KIMI_FAST["model"], to_index=1,
        to_route="glm-coding", to_model=gw.GLM_FLASH["model"], outcome="switched",
        cause={"class": "limit", "kind": "rate_limit", "label": "usage limit reached"}, constraints={},
        ts=c(101)))
    log.record(af.role_started(stage="test_design", role="test_engineer", ticket_id=None, builder_id=None,
                               round=None, ts=c(102)))
    row = {"stage": "test_design", "role": "test_engineer", "tool_name": "terminal"}
    gw._spans(run_dir, [{**row, "ts": c(20 + i).isoformat()} for i in range(2)]
              + [{**row, "ts": c(110 + i).isoformat()} for i in range(5)])
    gw.beat(run_dir)
    g = run_graph.build(run_dir)
    n = _by_id(g)
    (att,) = [x for x in g["nodes"] if x["kind"] == "attempt"]
    assert att["progress"]["tool_calls"] == 2 and att["state"] == "failed"
    te = n["agent:test-engineer"]
    assert te["progress"]["tool_calls"] == 5 and te["state"] == "working"
    assert te["model"]["ref"] == gw.GLM_FLASH["model"]


# While a run can still end without a change, the escalation summary's branch from the
# final checks is drawn planned; once the run finished without it, the branch is drawn
# untaken.
def test_a_still_possible_escalation_is_drawn_as_a_planned_branch(runs, tmp_path):
    busy = run_graph.build(runs / "run-graph-busy")
    edge = _edges(busy, "handoff").get(("step:gate", "agent:escalation"))
    assert edge is not None and edge["state"] == "planned" and edge["label"]
    assert _by_id(busy)["agent:escalation"]["conditional"]
    done_dir = gw.completed_run(tmp_path / "done-runs")
    done = run_graph.build(done_dir)
    assert _by_id(done)["agent:escalation"]["state"] != "planned"
    # Joined by its branch, drawn not taken (never as still possible).
    assert _edges(done, "handoff")[("step:gate", "agent:escalation")]["state"] == "untaken"
