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


