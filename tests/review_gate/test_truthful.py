# tests/review_gate/test_truthful.py
# Purpose: Checks that every claim the run page, its graph and its header make is
#   backed by the run's records (harness.record.truthful): over many stand-in runs
#   made by Haskap's own code, for each kind of claim when the words outrun the
#   records, and for approval, which is said only when an approval is recorded.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stand-in runs cover normal, loop, composed (hand-off), resumed, failed, stopped
# and paused runs, built by the loop engine with stand-in agents and the shared record
# worlds under tests/support.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.record import truthful
from harness.ui import reader, run_graph
from tests.support import demo_records as dr
from tests.support import exec_world as ew
from tests.support import graph_world as gw
from tests.support import loop_world as lw
from tests.support import trouble_world as tw

LOOP = """
start: produce
states:
  produce: {action: build, agent: producer, next: [{else: score}]}
  score: {action: evaluate, agent: evaluator, schema: EvaluationOut, iteration: true, next: [{if: thresholds_met, to: done}, {if: bounds_left, to: score}, {else: unmet}]}
  done: {action: end, outcome: completed}
  unmet: {action: end, outcome: target_unmet}
success: [thresholds_met]
"""
ROLES = [{"key": "producer", "profile": "builder", "role": "builder", "slots": ["builder-a"]},
         {"key": "evaluator", "profile": "evaluator", "role": "evaluator", "slots": ["evaluator"]}]
RUBRIC = """artifact: document
criteria:
  - {id: look, description: "The heading names the notes.", check: judged, threshold: 7, weight: 1}
"""


# Raised by a stand-in agent to kill a loop run mid-way; a BaseException so the engine
# does not handle it.
class _Killed(BaseException):
    pass


# Runs LOOP on the real engine with an evaluator scoring each iteration from `scores`
# (an exception in the list is raised instead). Returns: the run directory.
def _loop(tmp: Path, repo: Path, scores, *, run_id: str, resumed_from: str = "", bounds=None):
    # Returns a stand-in evaluator answer giving criterion `look` the `score`.
    def answer(score):
        return lambda req: {"criteria": [{"id": "look", "score": score}], "generic_flags": []}

    agents = lw.Standin(repo, calls={"score": [x if isinstance(x, BaseException) else answer(x)
                                               for x in scores]},
                        builds={"produce": [lw.write({"index.html": "<h1>Notes</h1>\n"})]})
    t = lw.ticket(criteria=("index.html meets every criterion of rubric.yaml",),
                  protected=("rubric.yaml",), rubric="rubric.yaml")
    asyncio.run(lw.run_loop(tmp=tmp, repo=repo, agents=agents,
                            phase_=lw.phase(LOOP, roles=ROLES, bounds=bounds or {}), ticket_=t,
                            run_id=run_id, resumed_from=resumed_from))
    return tmp / "runs" / run_id


# Makes loop runs on the real engine: completed, killed, resumed from the killed one,
# and one that ran out of iterations below its target. Returns: their directories.
def _loop_runs(root: Path) -> list[Path]:
    out = []
    repo = lw.make_repo(root / "l1", {"rubric.yaml": RUBRIC, "index.html": "<h1>draft</h1>\n"})
    out.append(_loop(root / "l1", repo, [8], run_id="run-loop-done"))
    repo = lw.make_repo(root / "l2", {"rubric.yaml": RUBRIC, "index.html": "<h1>draft</h1>\n"})
    with pytest.raises(_Killed):
        _loop(root / "l2", repo, [5, _Killed()], run_id="run-loop-killed")
    out.append(root / "l2" / "runs" / "run-loop-killed")
    out.append(_loop(root / "l2", repo, [8], run_id="run-loop-resumed",
                     resumed_from="run-loop-killed"))
    repo = lw.make_repo(root / "l3", {"rubric.yaml": RUBRIC, "index.html": "<h1>draft</h1>\n"})
    out.append(_loop(root / "l3", repo, [3], run_id="run-loop-unmet",
                     bounds={"iterations": 2}))
    return out


# Makes a composed plan (Long-horizon then Refine against a rubric) handed on and awaiting
# approval, and one whose upstream did not complete. Returns: their directories.
def _composed_runs(root: Path) -> list[Path]:
    from tests.loops import test_loop_handoff as h21
    from tests.support import handoff_world as hw

    repo = lw.make_repo(root / "c1", hw.repo_files())
    _out, log = h21._run(root / "c1", repo, h21._agents(repo), run_id="run-composed")
    repo = lw.make_repo(root / "c2", hw.repo_files())
    _out2, log2 = h21._run(root / "c2", repo, h21._agents(repo, plan=[{"milestones": []}]),
                           run_id="run-composed-stopped")
    return [log.dir, log2.dir]


# Makes the shared record worlds: Haskap-fault, delegated, conditional, failed,
# completed, paused, fallback, nested, helper, vision, interrupted and restarted runs.
# Returns: their directories.
def _record_runs(root: Path) -> list[Path]:
    out = [ew.fault_run(root, f"run-fault-{w}", where=w) for w in ("recorded", "inferred",
                                                                   "unknown")]
    out += [ew.delegation_run(root), ew.conditional_run(root), gw.failed_run(root),
            gw.completed_run(root)]
    for fn in (tw.mixed_team_completed, tw.plan_limit_pause, tw.chain_fallback,
               tw.chain_exhausted, tw.nested_delegation, tw.review_helpers, tw.vision_run):
        out.append(Path(fn(root)))
    out.append(Path(tw.restarted(root)))
    out += [root / dr.interrupted(root), root / dr.restarted(root)]
    return out


# Provides, for the module, every stand-in run directory.
@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> list[Path]:
    root = tmp_path_factory.mktemp("truthful")
    return [*_record_runs(root / "records"), *_loop_runs(root / "loops"),
            *_composed_runs(root / "composed")]


# Checks that no stand-in run has an unbacked claim, with and without a publishing
# destination, and that the runs cover the expected outcomes (at least 20 runs).
def test_every_claim_of_every_stand_in_run_is_backed_by_its_records(runs):
    kinds = set()
    for d in runs:
        rows = [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines() if x.strip()]
        outcome = [r["status"] for r in rows if r["event"] == "ticket_outcome"][-1:]
        kinds.add(outcome[0] if outcome else "none")
        kinds.update(f"loop:{r['kind']}" for r in rows if r["event"] == "loop_outcome")
        for dest in (None, "acme/widgets"):
            assert truthful.unbacked(d, destination=dest) == [], (d.name, dest)
    # The sweep covers what it says it covers.
    assert {"awaiting_approval", "interrupted", "escalated_gate", "paused_limit", "none",
            "loop:completed", "loop:target_unmet", "loop:resources_exhausted"} <= kinds, kinds
    assert len(runs) >= 20


# Returns the conditional run rewritten to end ready_for_pr with a passed gate whose
# human-approval finding says `detail`, revalidated.
def _readied(root: Path, detail: str) -> Path:
    from tests.support import audit_fixture as af

    d = ew.conditional_run(root, run_id=f"run-ready-{len(detail)}")
    rows = [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "gate":
            r.update(passed=True, failures=[], findings=[
                {"check": "tests", "passed": True, "detail": "suite passed"},
                {"check": "human_approval", "passed": True, "detail": detail}])
        if r["event"] == "ticket_outcome":
            r["status"] = "ready_for_pr"
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    # What a real run records of its candidate, so the integrity validation binds it
    # (harness.record.taken_up_candidate.not_bound needs base, commit and tree): the
    # working copy's base and the reviewer's snapshot of the candidate's commit and tree.
    from harness.record import events

    gate = next(r for r in rows if r["event"] == "gate")
    (root / "copy").mkdir(exist_ok=True)
    af.write(d, events.WorkingCopy(path=str(root / "copy"), origin=str(root / "origin"),
                                   base_sha="1" * 40, reused=False),
             events.ScrubVerified(ticket_id="T-1", round=gate["round"],
                                  candidate_id="candidate-a", role="security_reviewer",
                                  files_scrubbed=1, tokens_checked=0, verified=True,
                                  paths_in_scope=1, paths_out_of_scope=0, commit="2" * 40,
                                  tree="3" * 40))
    af.validated(d)
    return d


# Checks that a run whose configuration did not ask for approval is shown waiting,
# not approved, on the page, graph and header, while a recorded approval is shown
# approved; neither has unbacked claims.
def test_a_run_nobody_approved_is_never_shown_approved(tmp_path):
    for detail, approved in ((truthful.APPROVAL_NOT_REQUIRED, False),
                             (truthful.APPROVAL_RECORDED, True)):
        d = _readied(tmp_path, detail)
        lv = reader.live_view(d, destination="acme/widgets")
        graph = run_graph.build(d, destination="acme/widgets")
        assert truthful.unbacked(d, view=lv, graph=graph) == []
        ms = {m["id"]: m for m in lv["milestones"]}
        [approve] = [n for n in graph["nodes"] if n["id"] == "step:approve"]
        if approved:
            assert ms["approval"]["state"] == "passed" and approve["result"] == "Approved"
            assert lv["phase"]["next"].startswith("Approved before it ran")
        else:
            assert ms["approval"]["state"] == "waiting", ms["approval"]
            assert approve.get("result") != "Approved" and approve["state"] == "waiting"
            assert lv["phase"]["next"] == reader.READY_NOT_APPROVED
            assert lv["eligibility"]["next"] == reader.READY_NOT_APPROVED
            assert "Approved" not in lv["phase"]["next"]


# Provides (run dir, live view, graph) of the validated conditional run awaiting
# approval, after asserting it has no unbacked claims.
@pytest.fixture
def awaiting(tmp_path):
    from tests.support import audit_fixture as af

    d = ew.conditional_run(tmp_path)
    af.validated(d)
    lv = reader.live_view(d, destination="acme/widgets")
    graph = run_graph.build(d, destination="acme/widgets")
    assert truthful.unbacked(d, view=lv, graph=graph) == []
    return d, lv, graph


# Returns the unbacked claims after `edit(view, graph)` on deep copies.
def _said(d, lv, graph, edit) -> list[str]:
    lv, graph = json.loads(json.dumps(lv)), json.loads(json.dumps(graph))
    edit(lv, graph)
    return truthful.unbacked(d, view=lv, graph=graph)


# Returns an edit setting milestone `mid` to `state`.
def _milestone(mid, state):
    # Sets the milestone's state on the view.
    def edit(lv, _g):
        next(m for m in lv["milestones"] if m["id"] == mid)["state"] = state
    return edit


# Returns an edit updating graph node `nid` with `kw`.
def _node(nid, **kw):
    # Updates the node on the graph.
    def edit(_lv, g):
        next(n for n in g["nodes"] if n["id"] == nid).update(kw)
    return edit


# Returns an edit updating the first execution of `kind` matching the plain keys of
# `kw` with its `_`-prefixed keys (prefix removed).
def _first(kind, **kw):
    # Updates the matching execution on the view.
    def edit(lv, _g):
        next(x for x in lv["execution"]["executions"] if x["kind"] == kind
             and all(x.get(k) == v for k, v in kw.items() if not k.startswith("_"))).update(
            {k[1:]: v for k, v in kw.items() if k.startswith("_")})
    return edit


# Checks, per edit, that the changed claim (approval, publication, planned or running
# on a finished run, skipped without reason, completed without a run, blocked review,
# run status, taken-up answer) is reported; a completeness claim with no record is not.
@pytest.mark.parametrize("edit, words", [
    # approved vs awaiting, published vs accepted
    (_milestone("approval", "passed"), "'Your approval' is shown passed"),
    (_milestone("publish", "passed"), "'Draft pull request' is shown passed"),
    (_node("step:approve", state="completed", result="Approved"), "shown 'Approved'"),
    (_node("step:approve", state="completed", result="Published"), "shown 'Published'"),
    (lambda lv, g: g["run"].update(label="Published as a draft pull request"), "labelled"),
    (lambda lv, g: lv["phase"].update(next="The draft PR is open on GitHub."), "draft PR is open"),
    (lambda lv, g: lv["phase"].update(next="Approved before it ran and every check passed; open "
                                           "the draft PR."), "approved before it ran"),
    # completed vs planned
    (_node("agent:security-reviewer", state="planned"), "shown planned on a finished run"),
    (_first("agent", role="builder", _state="running"), "shown running on a finished run"),
    (lambda lv, g: next(iter(lv["execution"]["stages"].values())).update(state="planned"),
     "shown planned on a finished run"),
    # executed vs skipped
    (_node("agent:coordinator", detail="", line=""), "shown skipped with no reason"),
    (lambda lv, g: lv["execution"]["stages"].update(
        {"9:acceptance": {"step": "acceptance", "round": 9, "state": "skipped", "reason": "",
                          "executions": []}}), "shown skipped with no recorded reason"),
    (lambda lv, g: lv["execution"]["stages"].update(
        {"9:build": {"step": "build", "round": 9, "state": "completed", "reason": "",
                     "executions": []}}), "nothing it ran is recorded"),
    (_first("agent", role="builder", _round=9), "no successful end is recorded"),
    # passed vs partially checked
    (lambda lv, g: lv.update(completeness={"complete": True}), None),
    (_first("agent", role="security_reviewer", round=2, _outcome="blocked"),
     "review shown blocked"),
    # succeeded vs failed
    (lambda lv, g: lv["execution"]["run"].update(status="ready_for_pr"), "the run is shown as"),
    (lambda lv, g: lv["execution"]["run"].update(stopped_because="Ready for PR"),
     "is said to have ended"),
    # made vs taken up
    (lambda lv, g: lv["activity"].append({"ts": "t", "kind": "event", "event": "role_ended",
                                          "what": "reused its answer from the run it resumed",
                                          "round": 1}), "says an answer was reused"),
])
def test_each_kind_of_claim_is_caught_when_the_records_do_not_back_it(awaiting, edit, words):
    d, lv, graph = awaiting
    got = _said(d, lv, graph, edit)
    if words is None:
        # The conditional run records no completeness: shown complete is not
        # contradicted by a record (nothing is left open on one).
        assert got == []
        return
    assert any(words in x for x in got), got


# Checks that a completed dependency check placed by its answer record is backed by
# its role_ended record (which names no round or candidate), and caught without one.
@pytest.mark.parametrize("ended, flagged", [(True, False), (False, True)])
def test_a_dependency_check_placed_by_its_answer_is_backed_by_its_unrounded_end(
        awaiting, ended, flagged):
    d, lv, graph = awaiting
    if ended:
        with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2026-10-15T00:00:00Z", "run_id": d.name,
                                 "event": "role_ended", "role": "dependency_check",
                                 "outcome": "ok"}) + "\n")

    # Adds a completed dependency check execution to the view.
    def edit(lv, _g):
        lv["execution"]["executions"].append(
            {"id": "x-dep", "kind": "agent", "role": "dependency_check", "builder_id": "",
             "candidate_id": "candidate-a", "round": 2, "state": "completed"})
    got = [x for x in _said(d, lv, graph, edit) if "x-dep" in x]
    assert bool(got) is flagged, got


# Checks that a gate that failed on tests leaves the run not offered for approval with
# the reason, and that showing the final checks or the gate step as passed is caught.
def test_a_final_checks_pass_needs_a_gate_that_failed_on_nothing_but_approval(tmp_path):
    from tests.support import audit_fixture as af

    d = ew.conditional_run(tmp_path)
    rows = [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "gate":
            r.update(failures=["human_approval", "tests"], passed=False)
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    af.validated(d)
    lv = reader.live_view(d)
    graph = run_graph.build(d)
    # Approval is not offered over a gate that failed on more than approval:
    # the page says why, and nothing on it is unbacked.
    assert lv["eligibility"]["state"] == "gate_failed", lv["eligibility"]
    assert "(tests)" in lv["eligibility"]["next"]
    assert truthful.unbacked(d, view=lv, graph=graph) == []
    got = _said(d, lv, graph, _milestone("checks", "passed"))
    assert any("'Final checks' is shown passed; the recorded gate failed on tests" in x
               for x in got), got
    got = _said(d, lv, graph, _node("step:gate", result="Passed"))
    assert any("step:gate: shown 'Passed'" in x for x in got), got


# Checks that a take-up saying the correction turn was given in this run, with no call
# recorded, is reported.
def test_a_correction_turn_claim_with_no_call_is_caught(tmp_path):
    from harness.record import events
    from tests.support import audit_fixture as af

    d = ew.conditional_run(tmp_path)
    af.write(d, events.ResumeTakeUp(
        kind="check", origin_run_id="run-o", ticket_id="T-1", stage="acceptance",
        agent_role="browser_acceptance", round=1, candidate_id="candidate-a", revision="c",
        check="browser_acceptance", outcome="passed",
        detail="Browser acceptance: A6 were given to their author in this run (one call)"))
    got = truthful.unbacked(d)
    assert any(x.startswith("correction turn:") for x in got), got


# Checks that `harness run`'s result says accepted locally with the copy's path, says
# not published for ready_for_pr, and never says published.
@pytest.mark.parametrize("status", ["ready_for_pr", "no_change_needed"])
def test_the_command_line_says_accepted_locally_apart_from_published(status, monkeypatch, capsys):
    from types import SimpleNamespace

    from harness import cli

    monkeypatch.setattr(cli.repo_copy, "present_result", lambda path, branch: (True, branch))
    cli._show_result(SimpleNamespace(path=Path("/copy")),
                     SimpleNamespace(selected_branches=("harness/run-1-r1/abc",), status=status),
                     "run-1")
    out = capsys.readouterr().out
    assert "accepted locally: the work is checked out in /copy" in out
    assert ("not published: nothing was pushed" in out) == (status == "ready_for_pr")
    assert "published" not in out.replace("not published", "")


# Checks that showing complete while the completeness record leaves AC2 open is
# reported.
def test_complete_is_said_only_when_the_completeness_record_leaves_nothing_open(tmp_path):
    from harness.record import events
    from tests.support import audit_fixture as af

    d = ew.conditional_run(tmp_path)
    af.write(d, events.Completeness(ticket_id="T-1", round=2, branch="b2",
                                    candidate_id="candidate-a", criteria_source="ticket",
                                    criteria=[], covered=1, total=2, incomplete=["AC2"],
                                    complete=False, tests_ran=True))
    lv = reader.live_view(d)
    graph = run_graph.build(d)
    assert truthful.unbacked(d, view=lv, graph=graph) == []
    got = _said(d, lv, graph, lambda v, g: v.update(completeness={"complete": True}))
    assert any("completeness: shown complete" in x and "AC2" in x for x in got), got


# Checks that only the exact recorded and not-required approval texts are read as
# such, any other pass text is undetermined (never an approval), and a refused
# approval is required.
@pytest.mark.parametrize("detail,said", [
    (truthful.APPROVAL_RECORDED, "recorded"),
    (truthful.APPROVAL_NOT_REQUIRED, "not_required"),
    # A pass in other words (an earlier build's): neither, never an approval.
    ("approved by the owner", "undetermined"), ("", "undetermined")])
def test_an_approval_is_on_the_record_only_in_its_own_words(detail, said):
    gate = {"event": "gate", "failures": [],
            "findings": [{"check": "human_approval", "passed": True, "detail": detail}]}
    assert truthful.approval_before_run([gate]) == said
    assert truthful.approved([gate]) is (said == "recorded")
    refused = {**gate, "findings": [{"check": "human_approval", "passed": False,
                                     "detail": detail}]}
    assert truthful.approval_before_run([refused]) == "required"
    assert truthful.approved([refused]) is False
