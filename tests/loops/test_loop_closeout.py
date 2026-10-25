# tests/loops/test_loop_closeout.py
# Purpose: Checks how a loop closes out: what a resumed loop takes up, replication
#   and reproducibility wording, a met target blocked by review, final-only and
#   measure criteria, and stacked specialists in a loop.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A. A resumed loop says what it took up: one resume_take_up per call the run
#    being resumed finished, naming the call, the origin and its loop journal
#    entry, with an Activity line.
# B. The report and the outcome keep independent replication (a preregistered
#    replication condition, or fresh seeds Haskap set and the command took) apart
#    from reproducibility verification (Haskap re-running a command and getting
#    the same output), and never call a repeat a replication.
# C. A met target whose candidates review blocks is not reported as unmet.
# D. A review criterion scoped to final is judged at final, not at a milestone.
# E. A stated measure criterion keeps its kind and one attribution.

from __future__ import annotations

import asyncio
import json

from harness.loop import engine as le
from harness.loop import state
from harness.ui import context_view
from tests.loops.test_loop_live_faults import (
    ACCEPT,
    ANALYSE,
    INTERPRET,
    _prereg_with,
)
from tests.loops.test_loop_workflows_run import _phase
from tests.support import loop_world as lw

# Each batch runs its own seeds and is deterministic; the reduction is far
# below the preregistered 0.20 (a valid negative result).
EXPERIMENT = '''import json, os, sys
out = sys.argv[sys.argv.index("--out") + 1]
batch = sys.argv[sys.argv.index("--batch") + 1]
json.dump({"reduction": 0.0095 if batch == "initial" else 0.0543}, open(out, "w"))
'''
ANALYSIS = '''import json, os
json.dump({"reduction": 0.0095}, open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
CODE = {"study.py": EXPERIMENT, "analysis.py": ANALYSIS}
ARGV = {"initial": ["python", "study.py", "--batch", "initial", "--seeds", "0-19", "--out",
                    "$HASKAP_OUT/metrics.json"],
        "replication": ["python", "study.py", "--batch", "replication", "--seeds", "100-119",
                        "--out", "$HASKAP_OUT/metrics.json"]}


# Returns a preregistration with "initial" and "replication" conditions of
# study.py (script-set seeds), a reduction metric, H1 falsified below 0.20, and
# analysis.py as the analysis.
def _design():
    pre = _prereg_with([{"kind": "generated", "generator": "study.py"}], ARGV["initial"])
    pre["protocol"]["conditions"] = [{"id": k, "argv": v} for k, v in ARGV.items()]
    pre["protocol"]["seed_mode"] = "script"
    pre["primary_metric"] = {"name": "reduction", "direction": "max", "definition": "relative reduction"}
    pre["hypotheses"] = [{"id": "H1", "statement": "median-of-three saves at least 20%",
                          "prediction": "reduction >= 0.20",
                          "falsified_if": {"metric": "reduction", "op": "<", "value": 0.2}}]
    pre["analysis_argv"] = ["python", "analysis.py"]
    return pre


# Runs the computational-research loop on `agents` as `run_id`, optionally resuming
# `resumed_from`.
# Returns: (outcome, audit log).
def _run(tmp_path, agents, run_id, resumed_from=""):
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(ticket=lw.ticket(criteria=()), config=lw.Config(agents.repo),
                             config_path=tmp_path / "c.yaml", stages=None, audit=log,
                             run_id=run_id, resumed_from=resumed_from, agents=agents,
                             phases=[_phase("computational-research")]))
    return out, log


# ------------------------------------------------------------------ A. take-ups on resume

# Checks that after a pause during the design, the resume makes neither design
# step again, and records a take-up per finished call with its journal entry and an
# Activity line.
def test_a_resumed_loop_records_each_call_it_took_up(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    runs = tmp_path / "runs"

    # Stand-in design answer that requests a pause of the origin run first.
    def design_then_pause(req):
        le.request_pause(runs / "run-o1")           # the owner pauses during the design
        return _design()

    critic_briefs = []

    # Stand-in critic that records its brief and accepts.
    def critic(req):
        critic_briefs.append(req.message)
        return ACCEPT

    origin = lw.Standin(repo, builds={"design": [lw.write(CODE)], "analyse": [ANALYSE]},
                        calls={"design": [design_then_pause], "critique": [critic],
                               "interpret": [INTERPRET]})
    out1, _log1 = _run(tmp_path, origin, "run-o1")
    assert out1.status == "paused_by_owner"
    finished = [m for m in origin.made if m[1] == "design"]
    assert finished == [("build", "design"), ("call", "design")], origin.made
    assert not critic_briefs

    resumed = lw.Standin(repo, builds={"design": [lw.write(CODE)], "analyse": [ANALYSE]},
                         calls={"design": [_design()], "critique": [critic], "interpret": [INTERPRET]})
    _out2, log2 = _run(tmp_path, resumed, "run-r1", resumed_from="run-o1")
    # Not made again; each said on the record, with its journal entry.
    assert ("build", "design") not in resumed.made and ("call", "design") not in resumed.made
    takes = lw.lines(log2, "resume_take_up")
    assert len(takes) == len(finished), takes
    assert {t["origin_run_id"] for t in takes} == {"run-o1"}
    assert all(t["kind"] == "answer" and t["earlier"][0].startswith("loop journal ") for t in takes)
    assert {t["stage"] for t in takes} == {"build"} and all("'design' step" in t["detail"] for t in takes)
    # Activity says it plainly.
    from harness.record import events as ev

    words = context_view.activity_words(ev.parse(takes[0]))
    assert words and words.startswith("Taken up from run-o1:") and "no request spent" in words
    assert critic_briefs


# Checks that a take-up with no loop stage gives no Activity loop line.
def test_a_build_workflow_take_up_is_not_an_activity_loop_line():
    from harness.record import events as ev

    e = ev.ResumeTakeUp(kind="answer", origin_run_id="run-x", detail="Taken up.", earlier=["text"])
    assert context_view.activity_words(e) is None


# ------------------------------------------------------------------ B. replication and reproducibility

# Checks that the outcome and report name the preregistered replication as
# independent replication and Haskap's re-runs only as reproducibility
# verification, and the valid negative result stands.
def test_a_preregistered_replication_is_independent_and_a_re_run_is_only_reproducibility(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    agents = lw.Standin(repo, builds={"design": [lw.write(CODE)], "analyse": [ANALYSE]},
                        calls={"design": [_design()], "critique": [ACCEPT],
                               "interpret": [{"hypotheses": [{"id": "H1", "verdict": "not_supported"}],
                                              "limitations": [], "claims": []}]})
    _out, log = _run(tmp_path, agents, "run-b1")
    end = lw.lines(log, "loop_outcome")[-1]
    d = end["detail"]
    assert end["kind"] == "negative_result", end            # the valid negative stands
    assert "Independent replication: the preregistered 'replication' condition (reduction 0.0543)" in d, d
    assert ("Reproducibility verification: Haskap re-ran 'initial': identical output; Haskap re-ran "
            "'replication': identical output") in d, d
    # The re-runs are never labelled replication.
    md = (log.dir / "loop" / "report.md").read_text()
    assert "Independent replication: the preregistered 'replication' condition" in md
    assert "Reproducibility verification: Haskap re-ran 'initial': identical output" in md
    assert "reproducibility re-run" in md and "| replication | initial" not in md
    rep = json.loads((log.dir / "loop" / "report.json").read_text())
    assert rep["independent_replication"] and rep["reproducibility_verification"]


# Checks that without a replication condition the outcome says none was
# preregistered or run, while the re-run is reported as reproducibility.
def test_without_a_replication_nothing_is_called_one(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    pre = _design()
    pre["protocol"]["conditions"] = [{"id": "initial", "argv": ARGV["initial"]}]
    agents = lw.Standin(repo, builds={"design": [lw.write(CODE)], "analyse": [ANALYSE]},
                        calls={"design": [pre], "critique": [ACCEPT], "interpret": [INTERPRET]})
    _out, log = _run(tmp_path, agents, "run-b2")
    d = lw.lines(log, "loop_outcome")[-1]["detail"]
    assert "Independent replication: none was preregistered or run" in d, d
    assert "Reproducibility verification: Haskap re-ran 'initial': identical output" in d, d


# ------------------------------------------------------------------ C. a met target is never "not reached"

# Checks that a target met and re-measured, with every candidate blocked by review
# and repairs spent, ends resources_exhausted (not target_unmet), names the
# measured candidate as not accepted by review, and keeps it as best.
def test_a_target_met_then_blocked_by_review_is_said_as_such_and_its_best_kept(tmp_path):
    from tests.loops.test_loop_live_faults import (
        FAST,
        FIXED,
        NOOP,
        WITNESS,
        _ops_judged,
    )

    blocked = {"gate_passed": False, "gate_failures": ["reviewer_consensus"], "blocking": [WITNESS]}
    out, log, _agents, judged = _ops_judged(
        tmp_path, [blocked], [{0: FAST, 1: NOOP}, {0: FIXED, 1: FIXED}])
    assert len(judged) >= 2, judged                       # repaired and judged again
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] != "target_unmet" and out.status != "target_unmet", end
    assert end["kind"] == "resources_exhausted", end
    d = end["detail"]
    assert "The target was met by verified measurement: " + judged[0] in d, d
    assert "independent review blocked every candidate" in d and "repairs exhausted" in d, d
    assert "measured, not accepted by review" in d and judged[0] in d, d
    doc = state.latest(log.dir)
    assert doc["facts"]["target_reached"]["candidate_id"] == judged[0]
    assert [b["candidate_id"] for b in doc["facts"]["blocked_best"]][:1] == [judged[0]]


# ------------------------------------------------------------------ D. final-only criteria

# Checks that a records:review criterion scoped to final, planned in the last
# milestone, opens no evidence gap at the milestone and is verified at final.
def test_a_review_criterion_is_judged_at_final_not_at_a_milestone(tmp_path, monkeypatch):
    import re as _re

    from harness.loop.judge import judge
    from harness.models import CriterionCheck
    from tests.loops.test_loop_workflows_run import FIX as FX
    from tests.loops.test_loop_workflows_run import _apply, _repo, _ticket

    f = FX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    inc = f / "increments"
    t = _ticket(f / "ticket.md")
    n = len(t.acceptance_criteria) + 1
    review = f"AC{n}"
    t = t.model_copy(update={
        "acceptance_criteria": (*t.acceptance_criteria, "The finished change receives independent review"),
        "criteria_checks": (*t.criteria_checks, CriterionCheck(id=review, verify_by="records:review",
                                                              scope="final"))})
    plan = json.loads((f / "milestones.json").read_text())
    plan["milestones"][-1]["requirement_ids"].append(review)

    # Stand-in build: applies the diff of the milestone named in the brief.
    def by_milestone(wt, req):
        m = _re.search(r"Milestone: M(\d)", req.brief)
        k = int(m.group(1)) if m else 1
        _apply(inc / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[k])(wt, req)

    where = {"state": ""}
    real = le.Engine._a_judge

    # Wraps Engine._a_judge to record which state is judging.
    async def tracked(self, name, st):
        where["state"] = name
        return await real(self, name, st)

    monkeypatch.setattr(le.Engine, "_a_judge", tracked)
    focus_seen = []

    # Runs the real judge and, at final, marks the review criterion covered by the
    # reviewers' records.
    async def judging(**kw):
        v = await judge(**kw)
        focus_seen.append((where["state"], [c["id"] for c in v.completeness.get("criteria") or ()]))
        if where["state"] == "final":
            # The reviews run at final (a stand-in for the reviewers' records).
            for c in v.completeness.get("criteria") or ():
                if c["id"] == review:
                    c.update(status="covered", verified_by="haskap:records",
                             evidence=[{"kind": "review", "ref": "rec:audit.jsonl#consensus"}])
        return v

    agents = lw.Standin(repo, calls={"plan": [plan]}, builds={"increment": [by_milestone]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    asyncio.run(le.run(ticket=t, config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
                       audit=log, run_id="run-t1", agents=agents, phases=[_phase("long-horizon")],
                       judge_fn=judging))
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert ("checkpoint", "final") in path, path
    gaps = [x for x in lw.lines(log, "ledger_finding") if x["detector"] == "evidence_gap"]
    assert not gaps, gaps
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    items = {i["id"]: i for i in state.latest(log.dir)["ledger"]["items"]}
    assert items[review]["status"] == "verified"


# ------------------------------------------------------------------ E. one attribution

# Checks that a criterion stated verify_by measure on a rubric keeps that kind,
# names both haskap:measure and the evaluator, and the ledger credits exactly the
# same verifier.
def test_a_stated_measure_criterion_keeps_its_kind_and_one_attribution(tmp_path):
    from harness.models import CriterionCheck
    from tests.loops.test_loop_live_faults import _evaluation, _readme
    from tests.loops.test_loop_workflows_run import FIX as FX
    from tests.loops.test_loop_workflows_run import _repo, _ticket

    f = FX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    t = _ticket(f / "ticket.md")
    t = t.model_copy(update={"criteria_checks": (CriterionCheck(id="AC1", verify_by="measure"),)})
    agents = lw.Standin(repo, builds={"produce": [_readme("README-v2.md")]},
                        calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v2-confirm")]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-e1")
    agents.run_dir = runs / "run-e1"
    asyncio.run(le.run(ticket=t, config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
                       audit=log, run_id="run-e1", agents=agents, phases=[_phase("quality-refinement")]))
    [ac1] = [c for c in lw.lines(log, "completeness")[-1]["criteria"] if c["id"] == "AC1"]
    assert ac1["verify_by"] == "measure", ac1                         # stated, never re-tagged
    assert ac1["status"] == "covered"
    assert "haskap:measure" in ac1["verified_by"] and "evaluator:" in ac1["verified_by"], ac1
    items = {i["id"]: i for i in state.latest(log.dir)["ledger"]["items"]}
    assert items["AC1"]["verified"]["by"] == ac1["verified_by"]      # one source
    led = [e for e in lw.lines(log, "ledger_verified") if e["requirement_id"] == "AC1"]
    assert led and led[-1]["by"] == ac1["verified_by"]


# ------------------------------------------------------------------ stacked specialists run in a loop

# Checks that a loop stack's test engineer runs before the first build and the
# browser checks run on each judged candidate after it is built.
def test_a_loop_stack_s_specialists_run_before_the_loop_and_on_each_judged_candidate(tmp_path):
    from types import SimpleNamespace

    from harness.models import Role
    from tests.loops.test_loop_live_faults import FAST, NOOP, OPS, OPS_TICKET
    from tests.loops.test_loop_workflows_run import _ticket

    order = []

    # Stand-in specialist hooks that record their order and pass.
    class Specialists:
        tests = None
        results: dict = {}  # noqa: RUF012 - a stand-in, read only

        # Records the test engineer's step.
        async def before_rounds(self, ticket):
            order.append("test engineer")

        # Returns one candidate stage: acceptance by browser acceptance.
        def candidate_stages(self):
            return [("acceptance", Role.BROWSER_ACCEPTANCE)]

        # Records the candidate check and returns no results.
        async def check_candidate(self, ticket, build, round_no):
            order.append(f"browser checks of {build.candidate_id}")
            return []

        # Returns a passing browser_acceptance result.
        def required_results(self, cid):
            return {"browser_acceptance": (True, "passed")}

    repo = lw.make_repo(tmp_path, OPS)
    t = tmp_path / "ticket.md"
    t.write_text(OPS_TICKET.format(target="- target_ratio: 5\n", target_words=""))
    agents = lw.Standin(repo, builds={"propose": [{0: FAST, 1: NOOP}]})
    real_build = agents.build

    # Records a build, then runs the stand-in build.
    async def build(req):
        order.append("build")
        return await real_build(req)

    agents.build = build
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-s1")
    agents.run_dir = runs / "run-s1"
    asyncio.run(le.run(ticket=_ticket(t), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
                       stages=SimpleNamespace(specialists=Specialists()), audit=log, run_id="run-s1",
                       agents=agents, phases=[_phase("measured-optimization")]))
    assert order[0] == "test engineer" and "build" in order
    checks = [o for o in order if o.startswith("browser checks")]
    assert checks and order.index(checks[0]) > order.index("build"), order
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that the named tests failing on the base (expected, even with a missing
# module in the output) is not diagnosed as an environment problem.
def test_the_named_tests_failing_on_the_base_is_never_a_stall_signal(tmp_path):
    from harness.loop import engine as le_

    e = le_.Engine.__new__(le_.Engine)
    e.doc = {"blockers": [], "attempts": [], "ledger": {"findings": [], "items": [], "next_actions": []},
             "facts": {}, "workflow": {"iteration": 1},
             "measurements": [{"command_id": "tests:named-at-base", "exit_code": 1,
                                            "stderr_tail": "ModuleNotFoundError: No module named 'notes'"}]}
    e.phase = lw.phase("start: a\nstates:\n  a: {action: end, outcome: completed}\nsuccess: [verified]\n")
    e.ticket = lw.ticket()
    seen = []
    e._record = seen.append
    e._c_diagnose("diagnose", None)
    assert e.facts["cause"] != "environment", e.facts
