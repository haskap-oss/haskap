# tests/ui/test_execution_model.py
# Purpose: Checks that the shared execution model (harness/ui/execution.py) and its
#   readers agree on a run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The readers are Graph (run_graph), Activity and Review (story, through
# reader.live_view), troubleshooting and the run header's phase.
# SIMULATED records (tests/support/exec_world.py, graph_world.py) written by the
# harness's own writers; the engine test runs the real check_candidate with only the
# copy step's failure staged. Nothing here starts a run, resumes one or calls a
# provider.

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.record import events
from harness.ui import execution, reader, run_graph
from tests.support import exec_world as xw
from tests.support import graph_world as gw


# A runs folder with fault runs (fault place recorded, inferred, unknown), a delegation
# run, a conditional run and paused, origin and busy graph runs.
@pytest.fixture
def runs(tmp_path):
    root = tmp_path / "runs"
    xw.fault_run(root, "run-rec", where="recorded")
    xw.fault_run(root, "run-inf", where="inferred")
    xw.fault_run(root, "run-unk", where="unknown")
    xw.delegation_run(root)
    xw.conditional_run(root)
    gw.failed_run(root, "run-graph-paused", paused=True)
    gw.origin_run(root)
    gw.busy_run(root, "run-graph-busy")
    return root


# Returns the graph's nodes keyed by id.
def _nodes(g):
    return {n["id"]: n for n in g["nodes"]}


# Returns a SHA-256 over every file's relative path and bytes under d.
def _digest(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(d)).encode() + p.read_bytes())
    return h.hexdigest()


# ------------------------------------------------- round 1 blocked, round 2 interrupted

# Each round keeps its own verdicts, the fault sits on round 2's acceptance tests on a
# copy (exact only when recorded), and everything after it is not reached.
@pytest.mark.parametrize("where", ["run-rec", "run-inf"])
def test_rounds_and_candidates_stay_apart_and_the_fault_is_on_the_operation_it_stopped(runs, where):
    g = run_graph.build(runs / where)
    n = _nodes(g)
    # Round 1's verdicts are round 1's: blocked there, not reached in round 2.
    for rid in ("agent:security-reviewer", "agent:design-reviewer"):
        assert n[rid]["rounds_view"]["1"]["state"] == "blocked"
        assert n[rid]["rounds_view"]["2"]["state"] == "not_reached"
        assert n[rid]["state"] == "not_reached"            # the round shown: the latest, 2
        assert "Blocked candidate A (round 1)" in [r["result"] for r in n[rid]["runs"]]
    assert n["agent:coordinator"]["rounds_view"] == {
        "1": n["agent:coordinator"]["rounds_view"]["1"], "2": n["agent:coordinator"]["rounds_view"]["2"]}
    assert n["agent:coordinator"]["rounds_view"]["1"]["state"] == "completed"
    assert n["agent:coordinator"]["rounds_view"]["2"]["state"] == "not_reached"
    assert n["agent:builder-a"]["rounds_view"]["2"]["state"] == "completed"
    # The fault: on the acceptance tests on a copy, in round 2; no failure card.
    acc = n["step:acceptance_tests"]
    assert acc["rounds_view"]["2"]["state"] == "interrupted" and acc["fault"]["round"] == 2
    assert acc["rounds_view"]["1"]["state"] == "skipped"
    assert "outcome" not in n and not [e for e in g["edges"] if e["kind"] == "failure"]
    assert [x["id"] for x in g["nodes"] if x.get("fault")] == ["step:acceptance_tests"]
    # Downstream of it, nothing ran: not reached (never "not needed" or skipped).
    for nid in ("agent:browser-acceptance", "agent:dependency-check", "step:gate",
                "agent:escalation", "step:approve"):
        assert n[nid]["state"] == "not_reached", (nid, n[nid]["state"])
    assert g["run"]["state"] == "failed" and g["run"]["fault"]["placed"]
    exact = where == "run-rec"
    assert g["run"]["fault"]["exact"] is exact
    assert ("Inferred" in acc["fault"]["basis"]) is not exact
    # The exception stays behind the details: the annotation itself is short.
    assert "Errno" not in acc["fault"]["summary"] and "Errno" in acc["fault"]["detail"]


# A fault no record places is attached to no node and is said to be unplaced in the
# graph, Activity and the execution model.
def test_a_fault_nothing_places_is_said_so_and_attached_nowhere(runs):
    g = run_graph.build(runs / "run-unk")
    assert not [x for x in g["nodes"] if x.get("fault")] and "outcome" not in _nodes(g)
    f = g["run"]["fault"]
    assert f["placed"] is False and f["where"] == "" and "do not show which step" in f["basis"]
    lv = reader.live_view(runs / "run-unk")
    failed = [o for o in lv["timeline"] if o.get("event") == "run_failed"]
    assert failed and failed[0]["where"] == "" and failed[0]["exact"] is False
    assert lv["execution"]["fault"]["established"] is False


# Graph, Activity, Review and the execution model give one account of a fault run:
# state, stop reason, candidate states, the interrupted operation, tool counts, undone
# work and stages.
def test_graph_activity_review_and_header_agree_on_a_fault_run(runs):
    run_dir = runs / "run-inf"
    lv = reader.live_view(run_dir)
    g = run_graph.build(run_dir)
    ex = lv["execution"]
    # Terminal state and why it stopped, one account.
    assert ex["run"]["state"] == g["run"]["state"] == "failed" and not lv["running"]
    assert ex["run"]["stopped_because"] == g["run"]["stopped_because"]
    # Candidate states: round 2 interrupted, never "being checked" once the run is over.
    states = {c["key"]: c["state"] for c in lv["candidates"]}
    assert states == {"r1:candidate-a": "failed_check", "r2:candidate-a": "interrupted"}
    assert {c["key"]: c["state"] for c in ex["candidates"]} == states
    r2 = next(c for c in lv["candidates"] if c["key"] == "r2:candidate-a")
    assert r2["reviews"] == [] and {m["label"] for m in r2["missing"]} >= {
        "Acceptance tests on a copy", "Browser acceptance", "Reviews"}
    r1 = next(c for c in lv["candidates"] if c["key"] == "r1:candidate-a")
    assert {v["verdict"] for v in r1["reviews"]} == {"block"}
    # The same operation in Activity: an entry, interrupted, in round 2.
    xid = ex["fault"]["execution"]
    op = next(o for o in lv["timeline"] if o["id"] == xid)
    assert op["state"] == "interrupted" and op["round"] == 2 and op["candidate_id"] == "candidate-a"
    assert op["inferred"] is True
    acc = _nodes(g)["step:acceptance_tests"]
    assert any(lk["id"] == xid for lk in acc["links"]) or acc["fault"]
    # Every tool call counted once and in full (more than the 12 Activity keeps listed).
    b2 = next(o for o in lv["timeline"] if o["id"] == "agent:builder:builder-anthropic:candidate-a:2:0")
    assert b2["tool_uses"] == 14 == _nodes(g)["agent:builder-a"]["progress"]["tool_calls"]
    # What the stop left undone: the same list everywhere.
    left = next(o for o in lv["timeline"] if o.get("event") == "not_reached")
    assert [s["label"] for s in left["steps"]] == [x["label"] for x in ex["incomplete"]]
    assert {x["label"] for x in g["run"]["incomplete"]} == {x["label"] for x in ex["incomplete"]}
    # Which stages ran: the graph's states are the model's stages.
    stages = ex["stages"]
    assert stages["2:review"]["state"] == "not_reached" and stages["1:review"]["state"] == "blocked"
    assert stages["1:acceptance"]["state"] == "skipped"


# The troubleshooting report states the same state, stop reason, fault place, undone
# work and candidate states as the live view, and keeps the technical error text.
def test_troubleshooting_says_the_same_stop_place_and_undone_work(runs):
    from harness.ui import run_troubleshooting as troubleshooting

    rep = troubleshooting.build_run(runs / "run-inf", source="live")
    ex = rep["summary"]["execution"]
    lv = reader.live_view(runs / "run-inf")
    assert ex["state"] == lv["execution"]["run"]["state"] == "failed"
    assert ex["stopped_because"] == lv["execution"]["run"]["stopped_because"]
    assert ex["fault"]["where"] == lv["execution"]["fault"]["where"] and ex["fault"]["established"] is False
    assert "Errno 16" in ex["fault"]["detail"]                      # the technical text is kept here
    assert [x["label"] for x in ex["incomplete"]] == [x["label"] for x in lv["execution"]["incomplete"]]
    assert {c["key"]: c["state"] for r in ex["rounds"] for c in r["candidates"]} == {
        c["key"]: c["state"] for c in lv["candidates"]}


# Building the graph, the live view and the execution model of past runs (old records
# included) changes no file in the run folder.
def test_rendering_history_writes_nothing_and_old_records_render(runs):
    for rid in ("run-inf", "run-graph-paused", "run-graph-busy", "run-graph-origin"):
        before = _digest(runs / rid)
        run_graph.build(runs / rid)
        reader.live_view(runs / rid)
        execution.model(runs / rid)
        assert _digest(runs / rid) == before, rid


# ------------------------------------------------------------------ delegation

# Helpers at every depth are joined to the agent that asked, with their return, model
# and own tool calls counted once in the graph, Activity and the execution model.
def test_delegation_at_every_depth_is_drawn_and_listed_with_its_lead(runs):
    run_dir = runs / "run-exec-delegation"
    g = run_graph.build(run_dir)
    n = _nodes(g)
    deleg = {(e["from"], e["to"]): e for e in g["edges"] if e["kind"] == "delegation"}
    # The lead builder asked two at once; one of them asked its own; a lead
    # reviewer asked one: each joined to the agent that asked.
    assert n["helper:d1"]["parent"] == n["helper:d2"]["parent"] == "agent:builder-a"
    assert n["helper:d3"]["parent"] == "helper:d1" and n["helper:d3"]["depth"] == 2
    assert n["helper:r1"]["parent"] == "agent:security-reviewer"
    assert n["helper:q1"]["parent"] == "agent:research"            # the lead researcher's
    assert set(deleg) == {("agent:builder-a", "helper:d1"), ("agent:builder-a", "helper:d2"),
                          ("helper:d1", "helper:d3"), ("agent:security-reviewer", "helper:r1"),
                          ("agent:research", "helper:q1")}
    # The result returned to the lead, said on the relationship.
    assert deleg[("agent:builder-a", "helper:d1")]["label"] == "Returned · merged"
    assert deleg[("agent:builder-a", "helper:d2")]["label"] == "Returned its result"
    # Each helper's model, its moves and its own tools (never counted twice).
    assert n["helper:d2"]["model"]["ref"] == gw.SOL["model"] and n["helper:d2"]["history"]
    tools = {k: n[k]["progress"]["tool_calls"] for k in ("helper:d1", "helper:d2", "helper:d3", "helper:r1",
                                                         "helper:q1")}
    assert tools == {"helper:d1": 4, "helper:d2": 6, "helper:d3": 2, "helper:r1": 3, "helper:q1": 2}
    assert n["agent:builder-a"]["progress"]["tool_calls"] == 5           # its own, not its helpers'
    # Activity: the same helpers, their parent agent and its tools.
    lv = reader.live_view(run_dir)
    by = {h["id"]: h for h in lv["delegation"]}
    assert by["d3"]["parent"] == f"{gw.BUILDER_ID}.d1" and [r["model"] for r in by["d2"]["routes"]] == [
        gw.KIMI_CODE["model"], gw.SOL["model"]]
    lead = next(o for o in lv["timeline"] if o["id"].startswith("agent:builder:"))
    helper_ops = [o for o in lv["timeline"] if o.get("role") == "helper"]
    assert lead["tool_uses"] == 5 and sorted(o["tool_uses"] for o in helper_ops) == [2, 2, 3, 4, 6]
    # Totals: every tool call once (lead + helpers = the spans).
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    assert lead["tool_uses"] + sum(o["tool_uses"] for o in helper_ops) == len(spans)
    ex = lv["execution"]
    hx = {x["id"]: x for x in ex["executions"] if x["kind"] == "helper"}
    assert hx["helper:d1"]["parent"].startswith("agent:builder:") and hx["helper:d3"]["parent"] == "helper:d1"
    assert hx["helper:r1"]["parent"].startswith("agent:security_reviewer:")
    assert hx["helper:q1"]["parent"].startswith("agent:rnd_compare:")
    assert all(x["returned"] for x in hx.values())


# A run without delegation draws no helper and lists the configured helper apart as
# available, with why it was not used.
def test_no_delegation_draws_no_helper_and_lists_the_configured_ones_apart(runs):
    g = run_graph.build(runs / "run-inf")
    assert not [x for x in g["nodes"] if x["kind"] == "helper"]
    assert not [e for e in g["edges"] if e["kind"] == "delegation"]
    avail = g["available"]
    assert [a["id"] for a in avail] == ["builder-a--builder-helper"]
    assert avail[0]["lead"] == "agent:builder-a" and "no delegation is recorded" in avail[0]["why"]
    assert _nodes(g)["agent:builder-a"]["available"] == avail
    assert reader.live_view(runs / "run-inf")["delegation"] == []


# ------------------------------------------------------------------ conditions

# Conditional steps show their rule on the branch they govern and whether they occurred
# in each round; no generic "if needed" words appear.
def test_conditional_work_says_its_rule_and_whether_it_occurred(runs):
    g = run_graph.build(runs / "run-exec-conditional")
    n = _nodes(g)
    ba = n["agent:browser-acceptance"]
    # The plan's own rule, its short form on the branch; required stays required.
    assert ba["condition"]["rule"].startswith("When the candidate's tests passed")
    assert ba["condition"]["required"] is True
    assert ba["rounds_view"]["1"]["state"] == "skipped" and "no candidate's own tests passed" in \
        ba["rounds_view"]["1"]["detail"]
    assert ba["rounds_view"]["2"]["state"] == "completed"
    assert ba["condition"]["rounds"]["1"]["occurred"] is False
    assert ba["condition"]["rounds"]["2"]["occurred"] is True
    co = n["agent:coordinator"]
    assert co["rounds_view"]["1"]["state"] == "completed" and co["rounds_view"]["2"]["state"] == "skipped"
    assert "exactly one candidate is eligible" in co["rounds_view"]["2"]["detail"]
    assert n["agent:dependency-check"]["state"] == "skipped"
    assert "no dependency manifest changed" in n["agent:dependency-check"]["detail"]
    assert n["agent:escalation"]["state"] == "skipped"
    # Each rule on the branch it governs: browser acceptance's on the branch into it.
    ruled = {e["to"]: e["label"] for e in g["edges"] if e.get("conditional") and e["label"]}
    assert ruled["agent:browser-acceptance"] == "If its tests passed" and "step:acceptance_tests" not in ruled
    labels = {e["label"] for e in g["edges"] if e.get("conditional") and e["label"]}
    assert "If its tests passed" in labels and "If a dependency manifest changed" in labels
    # No generic words anywhere: every label is a rule, a revision or a delegation's state.
    text = json.dumps(g).lower()
    assert "if needed" not in text and "not needed" not in text and "only when needed" not in text


# The test engineer's result states behaviour coverage of the criteria (or that it was
# not recorded), never a test count.
def test_the_test_engineer_is_said_by_criteria_covered_never_by_test_count(tmp_path):
    root = tmp_path / "runs"
    old = xw.conditional_run(root, "run-old")                 # no coverage recorded (an older record)
    te = _nodes(run_graph.build(old))["agent:test-engineer"]
    assert "coverage was not recorded" in te["result"] and "3" not in te["result"]
    c = gw.Clock(gw.datetime(2026, 10, 11, tzinfo=gw.UTC))
    log, run_dir = gw._start(root, "run-new", xw.team(), c)
    log.record(gw.af.role_started(stage="test_design", role="test_engineer", builder_id=None, round=None,
                                  ts=c(1)))
    log.record(gw.af.role_ended(stage="test_design", role="test_engineer", builder_id=None, round=None,
                                ts=c(2)))
    log.record(events.AcceptanceTests(
        ticket_id="T-1", commit="0" * 40, files=["tests/t.py"], tests=[{"test_id": f"t{i}"} for i in range(9)],
        untestable=[], base_results={}, ts=c(3),
        coverage=[{"id": "AC1", "status": "behaviour"}, {"id": "AC2", "status": "existence_only"}],
        problems=["AC2 is only checked for existence"]))
    te = _nodes(run_graph.build(run_dir))["agent:test-engineer"]
    assert te["result"] == "Behaviour tested for 1 of 2 criteria; not tested by behaviour: AC2"
    assert te["result_tone"] == "warn" and "9" not in te["result"]


# The execution model marks a stage skipped only where a StageSkipped event was recorded
# for it.
def test_skipped_is_only_said_where_the_run_recorded_the_skip(runs):
    for rid in ("run-inf", "run-unk", "run-graph-paused", "run-exec-conditional", "run-exec-delegation"):
        audit = reader.read_audit(runs / rid)
        stage = lambda e: str(getattr(e.stage, "value", e.stage))
        recorded = {(int(e.round or 0), execution.SKIP_STEP.get(stage(e), stage(e)))
                    for e in audit if isinstance(e, events.StageSkipped)}
        ex = execution.model(runs / rid)
        for key, st in ex["stages"].items():
            if st["state"] == "skipped":
                assert any(s == st["step"] for _r, s in recorded), (rid, key)


# ------------------------------------------------------------------ the header

# The header offers Resume for a fault run with its conversations, and only the report
# once they are gone.
def test_a_resumable_fault_offers_resume_and_one_that_is_not_does_not(runs):
    lv = reader.live_view(runs / "run-inf")
    assert lv["phase"]["action"] == "resume" and lv["phase"]["also"] == "report"
    # Without its conversations `harness resume` refuses it: no offer.
    import shutil

    shutil.rmtree(runs / "run-inf" / "conversations")
    assert reader.live_view(runs / "run-inf")["phase"]["action"] == "report"


# ------------------------------------------------------------------ the engine

# check_candidate records the start and end of the acceptance tests on a copy, so a
# failure there is placed exactly; a passing run records its results; the copy uses the
# prefix the execution model reads.
def test_the_acceptance_tests_on_a_copy_record_their_start_so_a_fault_there_is_placed(tmp_path,
                                                                                      monkeypatch):
    from harness.cli import _record_run_failure
    from harness.models import Diff
    from harness.specialists import engine, runners

    root = tmp_path / "runs"
    log, run_dir = gw._start(root, "run-engine", xw.team(), gw.Clock(gw.datetime(2026, 10, 11,
                                                                                   tzinfo=gw.UTC)))
    log.record(events.TicketValidated(ticket_id="T-1"))
    log.record(gw.af.round_start(2))
    h = engine.Hooks.__new__(engine.Hooks)
    h.audit, h.run_dir, h.by_diff, h.results, h.test_runs = log, run_dir, {}, {}, {}
    h.config = SimpleNamespace(gate=SimpleNamespace(denylist_paths=[]))
    h.team = SimpleNamespace(get=lambda role: None, app=None)        # no browser checks in this team
    h.tests = runners.AcceptanceTests(files={"tests/test_a.py": "def test_a():\n    pass\n"}, tests=[],
                                      untestable=[], base_results={}, commit="c")
    build = SimpleNamespace(candidate_id="candidate-a", builder_id=gw.BUILDER_ID, commit_sha="c",
                            worktree_path=str(tmp_path / "wt"),
                            diff=Diff(patch="p", files=("a.py",), lines_changed=1))

    original = engine._overlay_and_run

    # Stand-in for engine._overlay_and_run that fails as a busy device would.
    def busy(candidate, files, art):
        raise OSError(16, "Device or resource busy", "/tmp/haskap-acceptance-sim/tree")
    monkeypatch.setattr(engine, "_overlay_and_run", busy)
    with pytest.raises(OSError) as raised:
        asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), build, 2))
    _record_run_failure(log, raised.value)
    log.record(gw.af.run_end())
    raw = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    seq = [(r["event"], r.get("check"), r.get("outcome")) for r in raw
           if r["event"] in ("check_started", "check_ended", "run_failed")]
    assert seq == [("check_started", "acceptance_tests", None), ("check_ended", "acceptance_tests", "error"),
                   ("run_failed", None, "error")]
    ex = execution.model(run_dir)
    f = ex["fault"]
    assert f["established"] is True and f["execution"] == "check:acceptance_tests:2:candidate-a:"
    assert f["round"] == 2 and f["candidate_id"] == "candidate-a" and f["step"] == "acceptance"
    # A run that passes them records that too, with each test's result.
    monkeypatch.setattr(engine, "_overlay_and_run", lambda c, f, a: {"tests/test_a.py::test_a": "passed"})
    asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), build, 3))
    ended = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()][-2]
    assert ended["event"] == "check_ended" and ended["outcome"] == "passed" and ended["round"] == 3
    # The temporary copy the engine makes is the one the model reads faults by.
    seen = []

    # Stand-in for protected_fs.temporary_tree: records the prefix it is given and fails
    # on entry.
    class Tree:
        # Records the copy's name prefix.
        def __init__(self, prefix):
            seen.append(prefix)

        # Raises OSError to stop the run before any copy is made.
        def __enter__(self):
            raise OSError("stop")

        # Returns False: exceptions propagate.
        def __exit__(self, *a):
            return False
    from harness.runtime import protected_fs

    monkeypatch.setattr(protected_fs, "temporary_tree", Tree)
    with pytest.raises(OSError):
        original(tmp_path, {}, tmp_path / "art")
    assert seen == [execution.ACCEPTANCE_COPY_PREFIX]
