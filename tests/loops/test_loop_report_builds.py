# tests/loops/test_loop_report_builds.py
# Purpose: Checks a report loop's builds (Computational research): the builder's
#   answer on its commit and how research code is judged.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/loops/test_loop_final_checks.py and tests/loops/test_loop_live_faults.py
#   import its helpers.
#
# * The builder's structured answer about the code it committed is asked in a
#   separate call on that commit (a real model answers through `finish` and writes
#   no answer file); anything it names that the commit does not hold is a finding.
# * Research code is judged by its preregistered measurements: the build's
#   revert-and-rerun is recorded as not applying (reason report_loop); its own
#   tests, when it has them, are required, and a failure is a blocker.

from __future__ import annotations

import asyncio

from harness.loop import judge as loop_judge
from harness.loop import state
from harness.loop.calls import CallRequest
from tests.loops.test_loop_science import LOOP, QS, ROLES, _prereg
from tests.support import loop_world as lw

INTERPRET = {"hypotheses": [{"id": "H1", "verdict": "supported"}], "limitations": [], "claims": []}


# Scripted stand-in agents whose builds carry a pipeline build result with the
# given suite results and efficacy outcome, as a real build does.
class WithBuild(lw.Standin):
    # Stores the suite results and efficacy outcome to attach to every build.
    def __init__(self, repo, *, suite, efficacy, **kw):
        super().__init__(repo, **kw)
        self.suite, self.efficacy = suite, efficacy

    # Runs the stand-in build, then sets its build record's test_results,
    # efficacy_outcome and base_ref.
    async def build(self, req):
        out = await super().build(req)
        out.build = loop_judge.as_build(out).model_copy(update={
            "test_results": self.suite, "efficacy_outcome": self.efficacy, "base_ref": self.run_base})
        return out


# As the workflow routes it: an open blocker after the experiment is diagnosed,
# never interpreted (here: stops as blocked).
GUARDED = LOOP.replace(
    "experiment: {action: measure, purpose: candidate, iteration: true, next: [{else: replicate}]}",
    "experiment: {action: measure, purpose: candidate, iteration: true, "
    "next: [{if: blocker_open, to: blocked}, {else: replicate}]}")
assert GUARDED != LOOP


# Runs the GUARDED research loop on `agents` with no acceptance criteria.
# Returns: (loop outcome, audit log) from loop_world.run_loop.
def _run(tmp_path, agents):
    return asyncio.run(lw.run_loop(tmp=tmp_path, repo=agents.repo, agents=agents,
                                   phase_=lw.phase(GUARDED, roles=ROLES,
                                                   blueprint="computational-research"),
                                   ticket_=lw.ticket(criteria=())))


# Returns scripted call answers: `answer` for design, an accepting critique and the
# INTERPRET answer.
def _calls(answer):
    return {"design": [answer], "critique": [{"verdict": "accept", "issues": []}],
            "interpret": [INTERPRET]}


# Checks that the design answer is asked as a PreregistrationOut call on the
# build's commit, a file the commit holds is no finding, and the loop's current
# artifact is that commit.
def test_the_design_s_answer_is_asked_on_its_commit_and_checked_against_it(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    agents = lw.Standin(repo, builds={"design": [lw.write({"exp/qs.py": QS})]},
                        calls=_calls(lw.described(_prereg("nearly"), "exp/qs.py")))
    out, log = _run(tmp_path, agents)
    [asked] = [r for r in agents.seen if r.state == "design" and isinstance(r, CallRequest)]
    assert ("build", "design") in agents.made
    assert asked.schema == "PreregistrationOut" and asked.commit and asked.commit != agents.run_base
    assert "exp/qs.py" not in [f["detail"] for f in lw.lines(log, "ledger_finding")]
    assert out.status == "awaiting_review"
    doc = state.latest(log.dir)
    assert doc["artifacts"]["current"]["commit"] == asked.commit


# Checks that a preregistration naming a script the commit lacks gives an
# unsupported_claim finding naming only that file.
def test_an_answer_naming_code_the_commit_lacks_is_a_finding(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    pre = _prereg("nearly")
    pre["protocol"]["conditions"][0]["argv"] = ["python3", "exp/missing_study.py", "nearly"]
    agents = lw.Standin(repo, builds={"design": [lw.write({"exp/qs.py": QS})]},
                        calls=_calls(lambda req: pre))
    _out, log = _run(tmp_path, agents)
    found = [f["detail"] for f in lw.lines(log, "ledger_finding")
             if f["detector"] == "unsupported_claim"]
    [named] = [d for d in found if "not in commit" in d]
    # Only the file: the interpreter and the condition's plain word are not files.
    assert "names exp/missing_study.py, not in commit" in named, named


# Returns SuiteResults that passed under "pytest"; keyword arguments override fields.
def _suite(**kw):
    from harness.models import SuiteResults

    return SuiteResults(**{"passed": True, "command": "pytest", "summary": "", **kw})


# Runs the research loop with WithBuild agents carrying `suite` and `efficacy`.
def _science(tmp_path, suite, efficacy):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    agents = WithBuild(repo, suite=suite, efficacy=efficacy,
                       builds={"design": [lw.write({"exp/qs.py": QS})]},
                       calls=_calls(lw.described(_prereg("nearly"), "exp/qs.py")))
    return _run(tmp_path, agents)


# Checks that research code with no tests is exempted (report_loop, tests not
# required) and the loop reaches report_ready with no own-tests blocker.
def test_research_code_without_tests_is_judged_by_its_measurements(tmp_path):
    out, log = _science(tmp_path, _suite(passed=False, collected_nothing=True), "could_not_run")
    ex = lw.lines(log, "efficacy_exempted")
    assert ex and {e["reason"] for e in ex} == {"report_loop"}, ex
    assert "no tests of its own" in ex[0]["detail"] and ex[0]["tests_not_required"] is True
    assert out.status == "awaiting_review"
    assert not [b for b in state.latest(log.dir).get("blockers") or [] if "own tests" in b["detail"]]


# Checks that failing own tests of research code are a blocker naming the failing
# test, are recorded as required, and keep the loop from report_ready.
def test_research_code_s_own_tests_are_required(tmp_path):
    failing = _suite(passed=False, failing_tests=("test_study.py::test_ratio",))
    out, log = _science(tmp_path, failing, "unverified")
    blockers = state.latest(log.dir).get("blockers") or []
    assert any("own tests fail" in b["detail"] and "test_study.py::test_ratio" in b["detail"]
               for b in blockers), blockers
    ex = lw.lines(log, "efficacy_exempted")
    assert ex and ex[0]["reason"] == "report_loop" and "are required" in ex[0]["detail"]
    assert ex[0]["tests_not_required"] is False
    assert out.status != "report_ready", out.status


# Checks that research code whose own tests pass is recorded as passed and
# required, and the loop reaches report_ready.
def test_research_code_whose_tests_pass_completes(tmp_path):
    out, log = _science(tmp_path, _suite(), "unverified")
    ex = lw.lines(log, "efficacy_exempted")
    assert ex and "passed and are required" in ex[0]["detail"]
    assert out.status == "awaiting_review"
