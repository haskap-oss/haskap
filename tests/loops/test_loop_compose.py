# tests/loops/test_loop_compose.py
# Purpose: Checks compositions of workflows in one plan, on stand-in agents with
#   Haskap's own checks run for real.
# Used by: pytest (scripts/run_tests.py collects it).
#
# * Measured optimization then Quality refinement: the refinement adopts the
#   optimised candidate and keeps the fixed evaluator as a required check of its
#   own. Haskap re-measures each version it judges with the pristine evaluator and
#   its correctness tests; a refined version that loses the speed Measured
#   optimization reached is not verified and goes back with what Haskap measured;
#   the version offered meets the target again.
# * Delegated research and preparation then Long-horizon project: the plan is
#   handed on only when the Lead Researcher's plan rests on a helper's finding (the
#   blueprint_condition the research call records); otherwise nothing after it
#   starts.
# * Research and preparation before a loop that takes no plan stays refused before
#   Start, with that loop's own reason.
# The world is tests/loops/test_loop_engine.py's unique() speed task (the evaluator
# times unique() on fixed data) with a README rubric for the refinement: one
# mechanical criterion (the README names unique) and one judged one (clarity,
# scored by the stand-in Evaluator).

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from harness.loop import engine as le
from harness.loop import handoff, state
from harness.models import EvaluatorSpec
from harness.workflow import blueprints
from tests.loops.test_loop_engine import EVALUATE, FAST, SLOW, TESTS
from tests.support import handoff_world as hw
from tests.support import loop_world as lw

MO_QR = ["measured-optimization", "quality-refinement", "independent-review"]

RUBRIC = """# The protected rubric for README.md (synthetic).
artifact: document
criteria:
  - id: names
    description: "README.md names the unique function."
    check: mechanical
    command: "python rubric/names.py"
    threshold: 10
    weight: 1
  - id: clarity
    description: "A reader can tell what unique keeps and in which order."
    check: judged
    threshold: 7
    weight: 2
"""
NAMES = '''import json, os
from pathlib import Path
readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps({"names": 10 if "unique(" in readme else 0}))
'''
README_V1 = "# unique\n\nA function.\n"
README_V2 = ("# unique\n\n`unique(xs)` returns the items of xs without repeats, each kept where it "
             "was first seen.\n")
REPO = {"unique.py": SLOW, "bench/evaluate.py": EVALUATE, "tests/test_unique.py": TESTS,
        "README.md": README_V1, "rubric/rubric.yaml": RUBRIC, "rubric/names.py": NAMES}


# Returns the composed task's ticket: the order and speed criteria, the protected
# evaluator, tests and rubric, the evaluator spec and the rubric.
def _ticket():
    return lw.ticket(criteria=(("AC1: unique keeps the first-seen order "
                                "(tests/test_unique.py::test_order_kept)"),
                               "AC2: the fixed evaluator's seconds meets the target"),
                     files=("unique.py", "README.md"),
                     protected=("bench/evaluate.py", "tests/test_unique.py", "rubric/rubric.yaml",
                                "rubric/names.py"),
                     evaluator=EvaluatorSpec(command="python3 bench/evaluate.py", metric="seconds",
                                             direction="min", target=0.01, repeats=3,
                                             files=("bench/evaluate.py",),
                                             tests=("tests/test_unique.py",)),
                     rubric="rubric/rubric.yaml")


# Returns a judge that records each (candidate, commit, final) and runs the real
# judge without final, passing the gate at final.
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


# Returns a stand-in Evaluator answer with the given clarity score.
def _evaluation(clarity: float) -> dict:
    return hw.evaluation(clarity, ref="README.md:1")


# Returns a stand-in build writing the keyword files (path to text).
def write(**files):
    return lw.write(files)


# Returns stand-in agents with scripted scores and confirmations, two proposals
# (fast and slow) and the given revisions.
def _agents(repo, *, revise, score=None, confirm=None):
    return lw.Standin(repo, calls={"score": score or [_evaluation(4), _evaluation(8)],
                                   "confirm": confirm or [_evaluation(8.5)]},
                      builds={"propose": [{0: write(**{"unique.py": FAST}),
                                           1: write(**{"unique.py": SLOW + "\n# tidier\n"})}],
                              "revise": revise})


# Runs the composed plan `ids` (Measured optimization, Quality refinement,
# Independent review by default) with the recording judge.
# Returns: (outcome, audit log).
def _run(tmp, repo, agents, *, run_id="run-mq1", resumed_from="", seen=None, ids=MO_QR):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(
        ticket=_ticket(), config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id=run_id,
        resumed_from=resumed_from, agents=agents, phases=hw.phases(ids),
        run_limits=hw.run_bounds(ids), judge_fn=_judge(seen if seen is not None else [])))
    return out, log


# Returns the latest loop state of `blueprint` in the run, skipping origin
# versions.
# Errors: AssertionError when there is none.
def _doc_of(run_dir, blueprint: str) -> dict:
    for v in reversed(state.versions(run_dir)):
        if v.get("reason") == "origin":
            continue
        doc = state.read(run_dir, v["version"])
        if doc["workflow"]["blueprint"] == blueprint:
            return doc
    raise AssertionError(f"no state of {blueprint}")


# ------------------------------------------------------------------ compiled

# Checks the compiled phases: Measured optimization takes the evaluator and is not
# final, Quality refinement is final, takes the rubric and keeps the evaluator, and
# the composition has no issues.
def test_the_plan_records_that_refinement_keeps_the_fixed_evaluator():
    mo, qr = hw.phases(MO_QR)
    assert (mo.final, mo.ticket_inputs, mo.handoff) == (False, ("evaluator",), {})
    assert qr.final and qr.ticket_inputs == ("rubric",)
    assert qr.handoff["from"] == "measured-optimization"
    assert qr.handoff["keeps"] == ["evaluator"]
    assert [(a["artifact"], a["into"]) for a in qr.handoff["artifacts"]] == [("candidate", "produce")]
    assert blueprints.COMPILER >= 12
    assert not blueprints.compose(MO_QR).issues


# Checks that delegated research hands its plan to Long-horizon project, and that
# both research workflows before a loop that takes no plan are refused with that
# loop's reason.
def test_delegated_research_hands_its_plan_to_long_horizon_and_others_stay_refused():
    ok = blueprints.compose(["prepare-delegated", "long-horizon", "independent-review"])
    assert not ok.issues
    raw = blueprints.phases(["prepare-delegated", "long-horizon", "independent-review"], {},
                            hw.SLOTS)
    assert next(p for p in raw if p["blueprint"] == "prepare-delegated")["hands"] == ["plan"]
    lh = next(p for p in raw if p["blueprint"] == "long-horizon")
    assert lh["handoff"]["from"] == "prepare-delegated"
    # A loop that takes no plan: refused before Start, with that loop's reason.
    for loop, words in (("measured-optimization", "the fixed evaluator alone decides"),
                        ("quality-refinement", "no planning step"),
                        ("diagnose-repair", "reproducing the failure")):
        for research in ("prepare", "prepare-delegated"):
            c = blueprints.compose([research, loop, "independent-review"])
            [issue] = c.issues
            assert issue.component == research and words in issue.message, issue.message
            assert issue.message.startswith("Its plan has no use here:")


# ------------------------------------------------------------------ run

# Checks the composed run: the hand-off carries the evaluator's whole account; the
# refinement adopts the candidate and is told the evaluator applies; a slower
# version is re-measured, blocked and sent back with what was measured; the fast
# version passes; criteria come over open and verify afresh on it.
def test_refinement_after_optimisation_keeps_the_evaluator_and_sends_back_a_slower_version(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    briefs: list[str] = []

    # Stand-in revision: rewrites the README and reverts unique() to the slow version.
    def slower(wt, req):
        briefs.append(req.brief)
        (wt / "README.md").write_text(README_V2)
        (wt / "unique.py").write_text(SLOW)

    # Stand-in revision: rewrites the README and restores the fast unique().
    def restores(wt, req):
        briefs.append(req.brief)
        (wt / "README.md").write_text(README_V2)
        (wt / "unique.py").write_text(FAST)

    agents = _agents(repo, revise=[slower, restores],
                     score=[_evaluation(4), _evaluation(8), _evaluation(8)],
                     confirm=[_evaluation(8.5)])
    seen: list = []
    out, log = _run(tmp_path, repo, agents, seen=seen)
    assert out.status == "awaiting_approval", out
    ends = lw.lines(log, "loop_outcome")
    assert [(e["blueprint"], e["kind"], e["status"]) for e in ends] == [
        ("measured-optimization", "completed", "handed_on"),
        ("quality-refinement", "completed", "awaiting_approval")]
    up = _doc_of(log.dir, "measured-optimization")
    best = up["artifacts"]["best"]
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["candidate_id"], h["commit"]) == ("handed", best["candidate_id"],
                                                             best["commit"])
    assert h["carried"]["keeps"]["evaluator"]["target"] == 0.01
    # The evaluator's whole account is carried: metric, direction, the
    # baseline MO measured and its best's re-measured median.
    kept = h["carried"]["keeps"]["evaluator"]
    assert (kept["metric"], kept["direction"]) == ("seconds", "min")
    assert kept["baseline"] == up["facts"]["baseline"]["median"] is not None
    assert kept["best"] == {"candidate_id": best["candidate_id"],
                            "median": best["reverified"]["median"]}
    assert h["words"].endswith("(it keeps the fixed evaluator as a required check)")
    down = _doc_of(log.dir, "quality-refinement")
    adopted, slow, fast = down["candidates"][:3]
    assert adopted["adopted_from"]["blueprint"] == "measured-optimization"
    assert ("build", "produce") not in agents.made
    # The producer is told up front that the evaluator still applies.
    assert "THE FIXED EVALUATOR STILL APPLIES" in briefs[0]
    kept = down["facts"]["kept_evaluator"]
    assert kept[slow["candidate_id"]]["met"] is False
    assert kept[fast["candidate_id"]]["met"] is True
    # Real re-measurements of each judged version, with the evaluator's own
    # repeats and its correctness tests, on that version's commit.
    ms = [m for m in lw.lines(log, "measurement") if m["purpose"] == "verification"
          and m["candidate_id"] == slow["candidate_id"]]
    assert sorted(m["command_id"] for m in ms) == ["evaluator"] * 3 + ["tests"]
    assert {m["commit"] for m in ms} == {slow["commit"]}
    # The slower version: a finding that blocks it, sent back with the words.
    f = [x for x in lw.lines(log, "ledger_finding") if x["detail"].startswith("The fixed evaluator kept")]
    assert f and f[0]["blocking"] and "misses the target 0.01" in f[0]["detail"]
    assert "misses the target 0.01" in briefs[1]
    # The final verdict ran on both judged versions; only the fast one passed.
    # Every verdict of Measured optimization was its own, never the final one.
    finals = [c for c, _, fin in seen if fin]
    assert finals == [slow["candidate_id"], fast["candidate_id"]]
    assert {c for c, _, fin in seen if not fin} <= {c["candidate_id"] for c in up["candidates"]}
    # The criteria come over open (their evidence is about the optimised
    # candidate) and are verified afresh on the version offered.
    start = next(state.read(log.dir, v["version"]) for v in state.versions(log.dir)
                 if v.get("reason") == "start"
                 and state.read(log.dir, v["version"])["workflow"]["blueprint"] == "quality-refinement")
    opened = {i["id"]: i for i in start["ledger"]["items"]}
    for rid in ("AC1", "AC2"):
        assert opened[rid]["status"] == "open" and opened[rid]["carried"]["status"] == "verified"
    assert opened["P-evaluator-kept"]["status"] == "open"
    assert opened["P-final-checks"]["status"] == "open"
    items = {i["id"]: i for i in down["ledger"]["items"]}
    assert items["P-evaluator-kept"]["status"] == "verified"
    assert items["AC2"]["status"] == "verified" and items["AC2"]["verified"]["commit"] == fast["commit"]
    assert items["AC2"]["carried"]["candidate_id"] == best["candidate_id"]


# Checks that a refinement keeping the speed passes on its first final verdict
# and none of the upstream measurements is repeated.
def test_a_refinement_that_keeps_the_speed_is_verified_on_its_first_judgement(tmp_path):
    repo = lw.make_repo(tmp_path, REPO)
    agents = _agents(repo, revise=[write(**{"README.md": README_V2})])
    seen: list = []
    out, log = _run(tmp_path, repo, agents, seen=seen)
    assert out.status == "awaiting_approval", out
    down = _doc_of(log.dir, "quality-refinement")
    final = down["candidates"][-1]
    assert [c for c, _, f in seen if f] == [final["candidate_id"]]
    assert down["facts"]["kept_evaluator"][final["candidate_id"]]["met"] is True
    # Measured once per judged version: nothing of the upstream measured again.
    up_ids = {m["measurement_id"] for m in _doc_of(log.dir, "measured-optimization")["measurements"]}
    down_ver = [m for m in down["measurements"] if m["purpose"] == "verification"]
    assert down_ver and not {m["measurement_id"] for m in down_ver} & up_ids


# Checks that a run killed after the kept evaluator measured the judged version
# resumes by taking those measurements up and not measuring that version again.
def test_a_kill_after_the_kept_measurements_resumes_without_measuring_them_again(tmp_path,
                                                                                monkeypatch):
    # Raised to simulate the process dying; a BaseException, so handlers of Exception
    # do not catch it.
    class _Killed(BaseException):
        pass

    repo = lw.make_repo(tmp_path, REPO)
    agents = _agents(repo, revise=[write(**{"README.md": README_V2})])
    real = le.Engine._a_judge
    calls = {"n": 0}

    # Wraps Engine._a_judge: in the refinement's first judgement, runs the kept
    # evaluator, then raises _Killed.
    async def dying(self, name, st):
        if self.phase.blueprint == "quality-refinement" and not calls["n"]:
            calls["n"] = 1
            await self._kept_evaluator(name, self.doc["candidates"][-1]["candidate_id"],
                                       self.doc["candidates"][-1]["commit"])
            raise _Killed()
        return await real(self, name, st)

    monkeypatch.setattr(le.Engine, "_a_judge", dying)
    with pytest.raises(_Killed):
        _run(tmp_path, repo, agents, run_id="run-mk1")
    first = [m["measurement_id"] for m in lw.lines(lw.audit_for(tmp_path / "runs", "run-mk1"),
                                                   "measurement") if m["purpose"] == "verification"]
    monkeypatch.setattr(le.Engine, "_a_judge", real)
    out, log = _run(tmp_path, repo, agents, run_id="run-mk2", resumed_from="run-mk1")
    assert out.status == "awaiting_approval", out
    again = [m for m in lw.lines(log, "measurement") if m["purpose"] == "verification"
             and m["command_id"] in ("evaluator", "tests")]
    # The kept evaluator's measurements of the judged version were finished
    # in run-mk1: taken up from its journal, none made again.
    down = _doc_of(log.dir, "quality-refinement")
    final = down["candidates"][-1]["candidate_id"]
    assert down["facts"]["kept_evaluator"][final]["met"] is True
    assert set(down["facts"]["kept_evaluator"][final]["measurements"]) <= set(first) | {
        m["measurement_id"] for m in again}
    assert not [m for m in again if m["candidate_id"] == final and m["measurement_id"] not in first]


# Checks that a hand-off that lost the evaluator to keep stops as a Haskap defect
# and the refinement never starts.
def test_a_handoff_that_cannot_keep_the_evaluator_is_a_defect_not_a_free_refinement(tmp_path,
                                                                                   monkeypatch):
    repo = lw.make_repo(tmp_path, REPO)
    agents = _agents(repo, revise=[write(**{"README.md": README_V2})])
    real = handoff.payload

    # Wraps handoff.payload to drop "keeps".
    def losing(**kw):
        out = real(**kw)
        out.pop("keeps", None)
        return out

    monkeypatch.setattr(handoff, "payload", losing)
    out, log = _run(tmp_path, repo, agents)
    assert out.status == "blocked_external", out
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["defect"]) == ("stopped", True)
    assert "keeps Measured optimization's evaluator as a required check" in h["reason"]
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["measured-optimization"]


# ------------------------------------------------------------------ delegated research

LH_IDS = ["prepare-delegated", "long-horizon", "independent-review"]


# Returns a factory of the delegated research call: given the audit log, the call
# records the Lead Researcher's blueprint_condition (met or not) and returns the
# hand-off world's approaches; `calls` counts the calls.
def _delegated(calls: list, *, met: bool):
    from harness.models import Approach, Role
    from harness.record import events

    # Returns the research call bound to `audit`.
    def make(audit):
        # Counts the call, records the condition and returns the approaches.
        async def fn():
            calls.append(1)
            audit.record(events.BlueprintCondition(
                ticket_id="T-NOTES", blueprint="prepare-delegated", role=Role.RND_COMPARE,
                stage="compare", required=1, met=met, corrected=not met,
                helpers=[{"node": "rnd_compare.1", "agent": "research-helper", "model": "standin",
                          "route": "standin"}] if met else [],
                detail=("1 helper finding (required: 1)" if met else
                        "0 helper findings (required: 1); this work does not meet the delegated "
                        "workflow it was approved as after one correction turn")))
            return [Approach(id=i, summary=s, tradeoffs=t, risks=r)
                    for i, s, t, r in hw.APPROACHES]
        return fn
    return make


# Runs delegated research then Long-horizon project, with the condition met or not.
# Returns: (outcome, audit log, agents, research call count list).
def _run_lh(tmp, *, met: bool, run_id="run-dr1"):
    from harness.decide import ticket_doc

    repo = lw.make_repo(tmp, hw.repo_files())
    agents = lw.Standin(repo, calls={"plan": [hw.milestones()]},
                        builds={"increment": [hw.by_milestone]})
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id)
    agents.run_dir = runs / run_id
    calls: list = []
    t, _ = ticket_doc.parse(hw.TICKET)
    out = asyncio.run(le.run(
        ticket=t, config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id=run_id, agents=agents,
        phases=hw.phases(LH_IDS), run_limits=hw.run_bounds(LH_IDS), judge_fn=_judge([]),
        research=_delegated(calls, met=met)(log), research_phase=hw.research_phase(LH_IDS)))
    return out, log, agents, calls


# Checks that a plan resting on a helper's finding is handed to Long-horizon
# project with the approaches and delegation facts, and its plan request holds
# that plan.
def test_a_delegated_plan_with_its_helpers_findings_is_handed_to_long_horizon(tmp_path):
    _out, log, agents, calls = _run_lh(tmp_path, met=True)
    assert calls == [1]
    [h] = [x for x in lw.lines(log, "loop_handoff") if x["to_blueprint"] == "long-horizon"]
    assert (h["outcome"], h["from_blueprint"]) == ("handed", "prepare-delegated")
    assert h["carried"]["approaches"] == ["A1", "A2", "A3"]
    assert h["carried"]["delegation"]["met"] is True
    assert h["carried"]["delegation"]["helpers"][0]["agent"] == "research-helper"
    [plan] = [r for r in agents.seen if getattr(r, "state", "") == "plan"]
    assert "THE PLAN FROM RESEARCH AND PREPARATION WITH HELPERS" in plan.message
    assert [e["blueprint"] for e in lw.lines(log, "loop_started")] == ["long-horizon"]


# Checks that a plan without a helper's finding stops the hand-off as
# condition_unmet (not a defect), so Long-horizon project never starts.
def test_a_delegated_plan_made_without_a_helper_is_not_handed_on(tmp_path):
    out, log, agents, calls = _run_lh(tmp_path, met=False)
    assert calls == [1]
    assert out.status == "escalated_gate", out
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["defect"], h["upstream_outcome"], h["not_started"]) == (
        "stopped", False, "condition_unmet", ["long-horizon"])
    assert h["reason"].startswith("Long-horizon project did not start: the plan from Research and "
                                  "preparation with helpers does not meet the delegated workflow")
    assert not lw.lines(log, "loop_started") and not agents.made


# Checks that a run killed at the hand-off after delegated research resumes by
# taking the research up, without asking again, and hands on the plan with its
# condition.
def test_a_kill_after_delegated_research_resumes_with_its_plan_and_condition(tmp_path,
                                                                            monkeypatch):
    # Raised to simulate the process dying; a BaseException, so handlers of Exception
    # do not catch it.
    class _Killed(BaseException):
        pass

    real = le._handoff_for
    monkeypatch.setattr(le, "_handoff_for", lambda *a, **kw: (_ for _ in ()).throw(_Killed()))
    with pytest.raises(_Killed):
        _run_lh(tmp_path, met=True, run_id="run-dk1")
    monkeypatch.setattr(le, "_handoff_for", real)
    from harness.decide import ticket_doc

    repo = tmp_path / "repo"
    agents = lw.Standin(repo, calls={"plan": [hw.milestones()]},
                        builds={"increment": [hw.by_milestone]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-dk2", resumed_from="run-dk1")
    agents.run_dir = runs / "run-dk2"
    calls: list = []
    t, _ = ticket_doc.parse(hw.TICKET)
    asyncio.run(le.run(
        ticket=t, config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id="run-dk2",
        resumed_from="run-dk1", agents=agents, phases=hw.phases(LH_IDS),
        run_limits=hw.run_bounds(LH_IDS), judge_fn=_judge([]),
        research=_delegated(calls, met=True)(log), research_phase=hw.research_phase(LH_IDS)))
    # The research finished in run-dk1: taken up, never asked again, its
    # delegation condition with it.
    assert calls == []
    assert [e["kind"] for e in lw.lines(log, "resume_take_up")][:1] == ["answer"]
    [h] = [x for x in lw.lines(log, "loop_handoff") if x["to_blueprint"] == "long-horizon"]
    assert h["outcome"] == "handed" and h["carried"]["delegation"]["met"] is True
