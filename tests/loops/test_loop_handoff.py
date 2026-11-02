# tests/loops/test_loop_handoff.py
# Purpose: Checks hand-offs between the workflows of one run.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are imported by
#   tests/loops/test_loop_routes.py, tests/loops/test_round_numbers.py,
#   tests/review_gate/test_candidate_identity.py, tests/review_gate/test_truthful.py
#   and tests/ui/test_loop_handoff_ui.py.
#
# A composed plan of [long-horizon, quality-refinement, independent-review],
# compiled as a definition records it (blueprints.phases), runs on the engine with
# stand-in agents (tests/support/handoff_world.py: the notes-cli fixture and a
# protected README rubric). Every check is Haskap's own, run for real: the
# candidates' acceptance tests on their commits, the rubric's mechanical criterion
# in fresh confined copies.
# * Refine against a rubric starts from Build in milestones's verified candidate: that
#   candidate is adopted as its first version (no rebuild), its revisions are built
#   on that commit, the lineage is recorded, and the hand-off is on the record
#   before the later loop starts.
# * The shared reviews and gate (the final verdict) run once, on the final
#   candidate; every earlier verdict judged its own candidate, and a change made
#   downstream is verified afresh: an upstream verification never counts for it.
# * An upstream that does not complete with a verified artifact stops the chain,
#   with what did not start and why.
# * A run killed or paused at the hand-off resumes from it: nothing upstream is
#   asked or built again.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import state
from tests.support import handoff_world as hw
from tests.support import loop_world as lw

IDS = ["long-horizon", "quality-refinement", "independent-review"]


# Raised to simulate the process dying; a BaseException, so handlers of Exception
# do not catch it.
class _Killed(BaseException):
    pass


# Returns the hand-off world's parsed ticket.
def _ticket():
    t, _ = ticket_doc.parse(hw.TICKET)
    return t


# Returns a judge that records each call's (candidate, commit, final) in `seen` and
# runs the real judge without final; the final verdict is given as passed (no
# reviewer runs here).
def _judge(seen: list):
    from harness.loop.judge import judge as real

    # Records the call and returns the real judge's verdict, gate passed at final.
    async def fn(**kw):
        final = kw["final"]
        seen.append((kw["outcome"].candidate_id, kw["outcome"].commit, final))
        v = await real(**{**kw, "final": False})
        if final:
            v.gate_passed = True
        return v
    return fn


# Returns stand-in agents with the hand-off plan (or `plan`), scores (or `score`),
# a confirmation, milestone builds and the README revision (or `revise`).
def _agents(repo, *, revise=None, plan=None, score=None):
    return lw.Standin(repo, calls={"plan": plan or [hw.milestones()],
                                   "score": score or [hw.evaluation(4), hw.evaluation(8)],
                                   "confirm": [hw.evaluation(8.5)]},
                      builds={"increment": [hw.by_milestone],
                              "revise": revise or [hw.readme(hw.README_V2)]})


# Runs the composed plan `ids` with the recording judge and optional research call.
# Returns: (outcome, audit log).
def _run(tmp: Path, repo: Path, agents, *, run_id="run-c1", resumed_from="", seen=None,
         ids=IDS, ticket=None, research=None):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(
        ticket=ticket or _ticket(), config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id=run_id,
        resumed_from=resumed_from, agents=agents, phases=hw.phases(ids),
        run_limits=hw.run_bounds(ids), judge_fn=_judge(seen if seen is not None else []),
        research=research, research_phase=hw.research_phase(ids)))
    return out, log


# Returns the last state version a loop of `blueprint` wrote in the run, skipping
# origin versions.
# Errors: AssertionError when there is none.
def _doc_of(run_dir: Path, blueprint: str) -> dict:
    for v in reversed(state.versions(run_dir)):
        if v.get("reason") == "origin":
            continue
        doc = state.read(run_dir, v["version"])
        if doc["workflow"]["blueprint"] == blueprint:
            return doc
    raise AssertionError(f"no state of {blueprint}")


# Checks the compiled phases: Build in milestones is composed and not final with
# no task inputs; Refine against a rubric is final, takes the rubric and is handed the
# candidate into "produce"; and the run bounds.
def test_the_compiled_plan_records_the_handoff_the_final_verdict_and_each_loops_inputs():
    phs = hw.phases(IDS)
    lh, qr = phs
    assert (lh.composed, lh.final, lh.handoff, lh.ticket_inputs) == (True, False, {}, ())
    assert qr.final and qr.ticket_inputs == ("rubric",)
    assert qr.handoff["from"] == "long-horizon"
    assert [(a["artifact"], a["type"], a["into"]) for a in qr.handoff["artifacts"]] == [
        ("candidate", "candidate", "produce")]
    assert hw.run_bounds(IDS) == {"iterations": 14, "requests": 1300}


# Checks the full hand-off: recorded between the loops with the verified candidate
# and what is carried; the candidate adopted, not rebuilt, and revised on its
# commit; the final verdict once on the final candidate; requirements carried open
# and verified afresh; the rubric items the refinement's own; bounds and reports
# per loop.
def test_refinement_starts_from_the_long_horizon_candidate_and_only_the_end_is_reviewed(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    run_base = lw.git(repo, "rev-parse", "HEAD")
    agents = _agents(repo)
    seen: list = []
    out, log = _run(tmp_path, repo, agents, seen=seen)
    assert out.status == "awaiting_approval", out
    ends = lw.lines(log, "loop_outcome")
    assert [(e["blueprint"], e["kind"], e["status"]) for e in ends] == [
        ("long-horizon", "completed", "handed_on"), ("quality-refinement", "completed",
                                                     "awaiting_approval")]
    up = _doc_of(log.dir, "long-horizon")
    judged = up["facts"]["judged"]
    # The hand-off, recorded between the two loops, names that verified candidate.
    names = [e["event"] for e in lw.lines(log) if e["event"] in ("loop_started", "loop_outcome",
                                                                  "loop_handoff")]
    assert names == ["loop_started", "loop_outcome", "loop_handoff", "loop_started", "loop_outcome"]
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["from_blueprint"], h["to_blueprint"]) == (
        "handed", "long-horizon", "quality-refinement")
    assert (h["candidate_id"], h["commit"]) == (judged["candidate_id"], judged["commit"])
    assert h["words"] == (f"Handed candidate {judged['candidate_id']} ({judged['commit'][:12]}) "
                          "from Build in milestones to Refine against a rubric")
    assert {r["id"] for r in h["carried"]["requirements"]} == {"AC1", "AC2", "AC3"}
    assert h["carried"]["constraints"] == ["C1", "C2"]
    # Adopted, not rebuilt: no producer build at all; the revision is built on
    # the handed commit, never on the run's base.
    assert ("build", "produce") not in agents.made
    [rev] = [r for r in agents.seen if getattr(r, "state", "") == "revise"]
    assert rev.base_ref == judged["commit"] != run_base
    assert "descends from Build in milestones's verified candidate" in rev.brief
    down = _doc_of(log.dir, "quality-refinement")
    first, final = down["candidates"]
    assert first["candidate_id"] == judged["candidate_id"] and first["commit"] == judged["commit"]
    assert first["adopted_from"]["blueprint"] == "long-horizon"
    lineage = [x["candidate_id"] for x in final["lineage"]]
    assert lineage == [judged["candidate_id"]] and final["candidate_id"] != judged["candidate_id"]
    assert down["artifacts"]["base"]["commit"] == judged["commit"]
    assert down["artifacts"]["base"]["run_base"] == run_base
    # The final verdict (shared reviews and gate) once, on the final candidate;
    # every earlier verdict was the long-horizon loop's own, never final.
    finals = [(c, commit) for c, commit, f in seen if f]
    assert finals == [(final["candidate_id"], final["commit"])], seen
    assert all(c in {x["candidate_id"] for x in up["candidates"]} for c, _, f in seen if not f)
    # Requirements carried with the upstream evidence, open when the later loop
    # starts (that evidence is about the upstream candidate), and verified
    # afresh on the final candidate.
    start = next(state.read(log.dir, v["version"]) for v in state.versions(log.dir)
                 if v.get("reason") == "start"
                 and state.read(log.dir, v["version"])["workflow"]["blueprint"] == "quality-refinement")
    opened = {i["id"]: i for i in start["ledger"]["items"]}
    for rid in ("AC1", "AC2", "AC3"):
        assert opened[rid]["status"] == "open" and opened[rid]["carried"]["status"] == "verified"
        assert opened[rid]["carried"]["verified_on"] in {c["commit"] for c in up["candidates"]}
    items = {i["id"]: i for i in down["ledger"]["items"]}
    for rid in ("AC1", "AC2", "AC3"):
        assert items[rid]["carried"]["candidate_id"] == judged["candidate_id"]
        assert items[rid]["status"] == "verified" and items[rid]["verified"]["commit"] == final["commit"]
    assert not any(i["id"].startswith("R-") for i in up["ledger"]["items"])   # rubric: refinement's
    assert {i["id"] for i in down["ledger"]["items"] if i["id"].startswith("R-")} == {
        "R-commands", "R-clarity"}
    # The bounds: the later loop runs under its own and what the run has left.
    run_b = down["bounds"]["run"]
    assert run_b["limits"] == hw.run_bounds(IDS)
    assert run_b["used_before"]["requests"] == up["bounds"]["used"]["requests"]
    # Each loop's report is its own; neither is written over.
    lh_md = (log.dir / "loop" / "phases" / "0-long-horizon" / "report.md").read_text()
    qr_md = (log.dir / "loop" / "phases" / "1-quality-refinement" / "report.md").read_text()
    assert "Build in milestones" in lh_md and "Refine against a rubric" in qr_md
    assert h["words"] in qr_md
    both = (log.dir / "loop" / "report.md").read_text()
    assert both.index(lh_md) < both.index(qr_md)


# Checks that a revision breaking AC2 (verified upstream) fails it at the final
# verdict and goes back, and the next revision is verified on its own commit.
def test_a_downstream_change_is_verified_afresh_never_by_the_upstream_evidence(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())

    # Stand-in revision: rewrites the README and breaks `notes list` numbering.
    def breaks_list(wt, req):
        hw.readme(hw.README_V2)(wt, req)
        p = wt / "notes" / "cli.py"
        p.write_text(p.read_text().replace('f"{i}. ', 'f"{i}) '))

    # Stand-in revision: rewrites the README and restores the numbering.
    def fixes(wt, req):
        hw.readme(hw.README_V2)(wt, req)
        p = wt / "notes" / "cli.py"
        p.write_text(p.read_text().replace('f"{i}) ', 'f"{i}. '))

    agents = _agents(repo, revise=[breaks_list, fixes],
                     score=[hw.evaluation(4), hw.evaluation(8), hw.evaluation(8)])
    agents.calls["confirm"] = [hw.evaluation(8.5)]
    seen: list = []
    out, log = _run(tmp_path, repo, agents, seen=seen)
    assert out.status == "awaiting_approval", out
    down = _doc_of(log.dir, "quality-refinement")
    up = _doc_of(log.dir, "long-horizon")
    handed = up["facts"]["judged"]["commit"]
    broken, fixed = [c for c in down["candidates"] if c["strategy"] != "adopted"][:2]
    ev = [(e["requirement_id"], e["status"], e["commit"]) for e in lw.lines(log, "ledger_verified")
          if e["requirement_id"] == "AC2"]
    # Verified upstream on a long-horizon candidate; carried with that evidence.
    assert ev[0][1] == "verified" and ev[0][2] in {c["commit"] for c in up["candidates"]}
    carried = next(i for i in down["ledger"]["items"] if i["id"] == "AC2")["carried"]
    assert carried["candidate_id"] == up["facts"]["judged"]["candidate_id"]
    assert handed == down["candidates"][0]["commit"]
    assert ("AC2", "failed", broken["commit"]) in ev         # the change, checked afresh
    assert ev[-1] == ("AC2", "verified", fixed["commit"])
    # The final verdict ran on each judged downstream version, the last one passing.
    assert [c for c, _, f in seen if f] == [broken["candidate_id"], fixed["candidate_id"]], seen


# Checks that an upstream whose plan never covers AC3, or whose builds abstain,
# records a stopped hand-off naming what did not start, the same status
# everywhere, and no work of the later loop.
@pytest.mark.parametrize("how", ["plan_never_covers", "blocked"])
def test_an_upstream_that_does_not_complete_stops_the_chain_honestly(tmp_path, how):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    if how == "plan_never_covers":
        missing = json.loads((hw.NOTES / "milestones-missing-ac3.json").read_text())
        agents = _agents(repo, plan=[missing])
    else:
        agents = _agents(repo)
        agents.builds["increment"] = [lambda wt, req: {"abstain": "the working copy is read-only"}]
    out, log = _run(tmp_path, repo, agents)
    [end] = lw.lines(log, "loop_outcome")
    assert end["blueprint"] == "long-horizon" and end["kind"] != "completed"
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["long-horizon"]
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["upstream_outcome"], h["not_started"]) == (
        "stopped", end["kind"], ["quality-refinement"])
    assert h["reason"].startswith("Refine against a rubric did not start: Build in milestones did "
                                  "not complete")
    [t] = lw.lines(log, "ticket_outcome")
    assert t["status"] == end["status"] == out.status
    assert "Refine against a rubric did not start" in out.escalation
    esc = lw.lines(log, "escalated")
    assert not esc or "Refine against a rubric did not start" in esc[-1]["detail"]
    assert not [m for m in agents.made if m[1] in ("produce", "score", "revise", "confirm")]


# Checks that when the upstream completed but its artifact is not on its record,
# the stopped hand-off is recorded as a Haskap defect before the run ends blocked,
# and the later loop never starts from the run's base instead.
def test_a_handoff_haskap_cannot_carry_is_recorded_and_the_later_loop_never_starts(tmp_path,
                                                                                  monkeypatch):
    from harness.loop import handoff

    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    monkeypatch.setattr(handoff, "missing", lambda handed: ["candidate"])
    out, log = _run(tmp_path, repo, agents)
    assert out.status == "blocked_external", out
    [end] = lw.lines(log, "loop_outcome")
    assert (end["blueprint"], end["kind"], end["status"]) == ("long-horizon", "completed", "handed_on")
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["defect"], h["from_blueprint"], h["to_blueprint"], h["not_started"]) == (
        "stopped", True, "long-horizon", "quality-refinement", ["quality-refinement"])
    assert h["reason"] == out.escalation
    assert h["reason"].startswith("Haskap defect: Refine against a rubric is handed candidate by "
                                  "Build in milestones, which did not record one")
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["long-horizon"]
    order = [e["event"] for e in lw.lines(log)]
    assert order.index("loop_handoff") < order.index("ticket_outcome")
    assert not [m for m in agents.made if m[1] in ("produce", "score", "revise", "confirm")]


# Checks that a run killed before recording the hand-off resumes with nothing of
# the long-horizon loop again, makes the hand-off itself (not taken up), and
# adopts the same candidate.
def test_a_run_killed_at_the_handoff_resumes_from_it_without_repeating_upstream(tmp_path,
                                                                              monkeypatch):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    real = le._handoff_for

    # Stand-in for the engine's hand-off step that raises _Killed.
    def dying(*a, **kw):
        raise _Killed()

    monkeypatch.setattr(le, "_handoff_for", dying)
    with pytest.raises(_Killed):
        _run(tmp_path, repo, agents, run_id="run-k1")
    first = lw.lines(lw.audit_for(tmp_path / "runs", "run-k1"))
    assert [e["kind"] for e in first if e["event"] == "loop_outcome"] == ["completed"]
    assert not [e for e in first if e["event"] == "loop_handoff"]
    before = list(agents.made)
    monkeypatch.setattr(le, "_handoff_for", real)
    out, log = _run(tmp_path, repo, agents, run_id="run-k2", resumed_from="run-k1")
    assert out.status == "awaiting_approval", out
    after = agents.made[len(before):]
    # Nothing of the long-horizon loop again: no plan, no increment, no verdict.
    assert not [m for m in after if m[1] in ("plan", "increment", "repair")], after
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["quality-refinement"]
    # The concluded loop is not entered again: no second outcome of it.
    assert [e["blueprint"] for e in lw.lines(log, "loop_outcome")] == ["quality-refinement"]
    [h] = lw.lines(log, "loop_handoff")
    up = _doc_of(tmp_path / "runs" / "run-k1", "long-horizon")
    # run-k1 was killed before it recorded the hand-off: it is made here, not
    # taken up (taken_up_from is only for a recorded hand-off).
    assert (h["outcome"], h["taken_up_from"]) == ("handed", "")
    assert h["candidate_id"] == up["facts"]["judged"]["candidate_id"]
    down = _doc_of(log.dir, "quality-refinement")
    assert down["candidates"][0]["adopted_from"]["candidate_id"] == h["candidate_id"]


# Checks that a Pause at the boundary records the hand-off and stops in the later
# loop; the resume takes the same hand-off up, adopts the candidate once, and
# names taken-up upstream calls with their role and workflow.
def test_a_pause_at_the_handoff_resumes_the_later_loop_with_its_handoff(tmp_path, monkeypatch):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    real = le._handoff_for

    # Requests a pause at the hand-off, then runs the real hand-off step.
    def pausing(*a, **kw):
        le.request_pause(kw["run_dir"])        # the owner presses Pause at the boundary
        return real(*a, **kw)

    monkeypatch.setattr(le, "_handoff_for", pausing)
    out, log = _run(tmp_path, repo, agents, run_id="run-p1")
    assert out.status == "paused_by_owner"
    [h1] = lw.lines(log, "loop_handoff")
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["long-horizon",
                                                                       "quality-refinement"]
    doc = state.latest(log.dir)
    assert doc["workflow"]["blueprint"] == "quality-refinement" and doc["handoff"]["sha256"] == h1["sha256"]
    assert not agents.made or agents.made[-1][1] not in ("score",)
    before = list(agents.made)
    monkeypatch.setattr(le, "_handoff_for", real)
    out2, log2 = _run(tmp_path, repo, agents, run_id="run-p2", resumed_from="run-p1")
    assert out2.status == "awaiting_approval", out2
    after = agents.made[len(before):]
    assert not [m for m in after if m[1] in ("plan", "increment", "repair")], after
    [h2] = lw.lines(log2, "loop_handoff")
    assert (h2["sha256"], h2["taken_up_from"]) == (h1["sha256"], "run-p1")
    down = _doc_of(log2.dir, "quality-refinement")
    assert down["candidates"][0]["candidate_id"] == h1["candidate_id"]
    assert sum(1 for c in down["candidates"] if c.get("adopted_from")) == 1
    # Build in milestones's calls finished in run-p1 are taken up under the
    # role that made them, named with their workflow (never this loop's
    # evaluator because the later loop has no agent of that name).
    took = [e for e in lw.lines(log2, "resume_take_up") if "loop journal" in str(e.get("earlier"))]
    plan = [e for e in took if "the 'plan' step's" in e["detail"]]
    assert plan and all(e["agent_role"] == "builder" and e["stage"] == "build" for e in plan), plan
    assert "the 'plan' step's builder call of Build in milestones finished there" in plan[0]["detail"]


# Checks that with Plan a change first, the research call runs once,
# its approaches reach the milestone plan's brief, and a run killed after it takes
# the plan up and never asks again.
def test_research_and_preparation_hands_its_plan_to_the_milestone_plan_once(tmp_path, monkeypatch):
    ids = ["prepare", *IDS]
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    asked: list = []
    real = le.Engine.run

    # Stand-in Engine.run that raises _Killed before any loop runs.
    async def dying(self):
        raise _Killed()

    monkeypatch.setattr(le.Engine, "run", dying)
    with pytest.raises(_Killed):
        _run(tmp_path, repo, agents, ids=ids, run_id="run-r1", research=hw.research(asked))
    assert asked == [1]
    first = lw.lines(lw.audit_for(tmp_path / "runs", "run-r1"))
    [h1] = [e for e in first if e["event"] == "loop_handoff"]
    assert (h1["from_blueprint"], h1["to_blueprint"], h1["carried"]["approaches"]) == (
        "prepare", "long-horizon", ["A1", "A2", "A3"])
    monkeypatch.setattr(le.Engine, "run", real)
    out, log = _run(tmp_path, repo, agents, ids=ids, run_id="run-r2", resumed_from="run-r1",
                    research=hw.research(asked))
    assert out.status == "awaiting_approval", out
    assert asked == [1]                                   # taken up, not asked again
    took = [e for e in lw.lines(log, "resume_take_up") if e["stage"] == "compare"]
    assert took and took[0]["origin_run_id"] == "run-r1"
    assert [e["stage"] for e in lw.lines(log, "stage_skipped") if e["stage"] == "compare"] == ["compare"]
    [plan_call] = [r for r in agents.seen if getattr(r, "state", "") == "plan"]
    assert "THE PLAN FROM PLAN A CHANGE" in plan_call.message
    for _i, summary, _t, _r in hw.APPROACHES:
        assert summary in plan_call.message
    hs = lw.lines(log, "loop_handoff")
    assert [(h["from_blueprint"], h["to_blueprint"]) for h in hs] == [
        ("prepare", "long-horizon"), ("long-horizon", "quality-refinement")]
    assert hs[0]["taken_up_from"] == "run-r1" and hs[0]["sha256"] == h1["sha256"]


# Returns (repo, stand-in agents, sources) for Research from sources on the
# research site then Research by computation on quicksort pivoting (the
# fixtures of tests/loops/test_loop_workflows_run.py).
def _research_then_science(tmp_path):
    from tests.loops import test_loop_workflows_run as tr

    f = tr.FIX / "research-site"
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}
    pages = json.loads((f / "expected.json").read_text())["pages"]
    sources = {sid: tr._page_text(f / "pages" / name) for sid, name in pages.items()}
    q = tr.FIX / "quicksort-pivot"
    repo = lw.make_repo(tmp_path, {"README.md": "Lumen readers and a pivot study\n"})

    # Returns the fixture findings for the question in the request.
    def helper(req):
        import re

        return ans["findings"][re.search(r"Question (Q\d+)", req.message).group(1)]

    agents = lw.Standin(repo, calls={
        "decompose": [ans["questions"]], "investigate": [helper], "follow_up": [helper],
        "support": [ans["support"]], "synthesize": [ans["report"]],
        "design": [lw.described(tr._prereg("nearly-sorted"), "experiment.py", "analysis.py")],
        "critique": [json.loads((q / "critique-accept.json").read_text())],
        "interpret": [{"hypotheses": [{"id": "H1", "verdict": "supported"}],
                       "limitations": ["one input size"], "claims": []}]},
        builds={"design": [tr._copy({"experiment.py": q / "experiment.py",
                                     "analysis.py": q / "analysis.py"})],
                "analyse": [lw.write({"ANALYSIS.md": "analysis.py over the recorded results\n"})]})
    return repo, agents, sources


# Checks that the research report's verified claims and sources reach the design's
# brief as prior work, and each loop's report is its own and not written over.
def test_a_sourced_report_is_handed_to_the_experiments_design(tmp_path):
    ids = ["evidence-research", "computational-research"]
    repo, agents, sources = _research_then_science(tmp_path)
    t = lw.ticket(criteria=("The report answers each question from verified sources",))
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-s1")
    agents.run_dir = runs / "run-s1"
    out = asyncio.run(le.run(ticket=t, config=lw.Config(repo), config_path=tmp_path / "c.yaml",
                             stages=None, audit=log, run_id="run-s1", agents=agents,
                             phases=hw.phases(ids), run_limits=hw.run_bounds(ids), sources=sources))
    assert out.status == "awaiting_review", out
    assert [(e["blueprint"], e["kind"], e["status"]) for e in lw.lines(log, "loop_outcome")] == [
        ("evidence-research", "completed", "handed_on"),
        ("computational-research", "completed", "awaiting_review")]
    [h] = lw.lines(log, "loop_handoff")
    up = _doc_of(log.dir, "evidence-research")
    verified = {c for c, v in up["facts"]["claims"].items() if v["verified"]
                and v.get("support") == "supports"}
    assert h["carried"]["claims"] == len(verified) > 0
    assert h["carried"]["report"]["path"] == "loop/phases/0-evidence-research/report.json"
    [design] = [r for r in agents.seen if getattr(r, "state", "") == "design"
                and hasattr(r, "base_ref")]
    assert "PRIOR WORK FROM RESEARCH FROM SOURCES" in design.brief
    for cid in verified:
        assert f"- {cid}: " in design.brief
    # Each loop's report is its own, and neither was written over.
    er = json.loads((log.dir / "loop" / "phases" / "0-evidence-research" / "report.json").read_text())
    cr = json.loads((log.dir / "loop" / "phases" / "1-computational-research" / "report.json").read_text())
    assert er["blueprint"] == "evidence-research" and er["questions"]
    assert cr["blueprint"] == "computational-research" and cr["handoff"]["from"]["blueprint"] == \
        "evidence-research"


# Checks that with a run bound of six requests Refine against a rubric gets only what
# Build in milestones left and stops on the bound (escalated_request_bound).
def test_the_whole_runs_bound_limits_the_later_loop(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-b1")
    agents.run_dir = runs / "run-b1"
    out = asyncio.run(le.run(
        ticket=_ticket(), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id="run-b1", agents=agents,
        phases=hw.phases(IDS), run_limits={"requests": 6, "iterations": 14},
        judge_fn=_judge([])))
    up, down = _doc_of(log.dir, "long-horizon"), _doc_of(log.dir, "quality-refinement")
    used = up["bounds"]["used"]["requests"]
    assert 0 < used < 6
    assert down["bounds"]["limits"]["requests"] == 6 - used
    end = lw.lines(log, "loop_outcome")[-1]
    assert (end["blueprint"], end["kind"]) == ("quality-refinement", "resources_exhausted"), end
    assert out.status == "escalated_request_bound"
