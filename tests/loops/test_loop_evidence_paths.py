# tests/loops/test_loop_evidence_paths.py
# Purpose: Checks how a loop shows criteria that only Haskap's records can show:
#   protected inputs, process (review) criteria, dependency criteria and
#   two-part criteria.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs the released loop machines with stand-in agents; every check and test is run
# by Haskap for real on the fixtures in tests/fixtures/loops.
# * A protected-input criterion is shown by Haskap's own record (the file's
#   content hash at the task base and on the candidate; the gate's
#   protected_files rule): verified by haskap:records, never repaired.
# * A review criterion is about how the work was done: a builder's test naming it
#   counts for nothing, and with no review recorded it is Haskap's evidence gap:
#   no repair is sent, and the stall is diagnosed as a tool defect, not model
#   output.
# * A criterion with two parts is covered only when every part is shown.

from __future__ import annotations

import json

from tests.loops.test_loop_workflows_run import FIX, _apply, _repo, _run, _ticket
from tests.support import loop_world as lw

PROTECTED = "tests/test_acceptance.py remains unchanged throughout the project."
REVIEW = ("The three milestones are completed in order, with verification and independent "
          "review of each cumulative increment before proceeding.")
# A builder's own tests that name the extra criteria: one reads the protected
# file, one runs the command line (a behaviour test).
OWN = '''"""The builder's own tests."""
import json
import subprocess
import sys
from pathlib import Path


def test_acceptance_file_unchanged():
    # covers: AC4
    assert Path("tests/test_acceptance.py").is_file()


def test_cumulative_add_list_search(tmp_path):
    # covers: AC5
    env = {"NOTES_FILE": str(tmp_path / "n.jsonl"), "PYTHONPATH": ".", "PATH": "/usr/bin:/bin"}
    for args in (["add", "x"], ["list"]):
        assert subprocess.run([sys.executable, "-m", "notes.cli", *args], env=env,
                              capture_output=True, text=True).returncode == 0
    assert json.loads((tmp_path / "n.jsonl").read_text().splitlines()[0])["text"] == "x"
'''


# Prepares the notes-cli long-horizon world with `extra` criteria (AC4, AC5, ...)
# added to the ticket and the last milestone; the milestone 3 build also writes
# the builder's own tests (OWN).
# Returns: (repo, agents, ticket).
def _world(tmp_path, extra: list[str]):
    f = FIX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    inc = f / "increments"
    plan = json.loads((f / "milestones.json").read_text())
    plan["milestones"][-1]["requirement_ids"] += [f"AC{4 + i}" for i in range(len(extra))]

    # Stand-in build: applies the milestone's recorded diff, and at milestone 3 writes
    # tests/test_own.py.
    def by_milestone(wt, req):
        import re

        m = re.search(r"Milestone: M(\d)", req.brief)
        n = int(m.group(1)) if m else 1
        _apply(inc / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[n])(wt, req)
        if n == 3:
            (wt / "tests" / "test_own.py").write_text(OWN)

    agents = lw.Standin(repo, calls={"plan": [plan]},
                        builds={"increment": [by_milestone], "repair": [by_milestone]})
    t = _ticket(f / "ticket.md")
    # A planner may write the label into the criterion text: it is read without it.
    ticket = t.model_copy(update={"acceptance_criteria": (
        *t.acceptance_criteria, *(f"AC{4 + i}: {x}" for i, x in enumerate(extra)))})
    return repo, agents, ticket


# Checks that the protected-input criterion is covered by haskap:records with the
# unchanged-hash fact, that the builder's test naming it is not counted, and that
# no repair or premature-completion finding names it.
def test_a_protected_input_criterion_is_verified_from_haskap_s_records(tmp_path):
    repo, agents, ticket = _world(tmp_path, [PROTECTED])
    _out, log = _run(tmp_path, repo, agents, "long-horizon", ticket)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    done = lw.lines(log, "completeness")[-1]
    ac4 = next(c for c in done["criteria"] if c["id"] == "AC4")
    assert ac4["text"] == PROTECTED                             # no doubled "AC4: AC4:"
    assert (ac4["kind"], ac4["status"], ac4["verified_by"]) == ("protected", "covered",
                                                                "haskap:records")
    row = next(e for e in ac4["evidence"] if e["kind"] == "execution")
    import hashlib

    sha = hashlib.sha256((FIX / "notes-cli" / "repo" / "tests" / "test_acceptance.py")
                         .read_bytes()).hexdigest()
    assert row["result"] == "passed" and row["facts"][0].startswith(
        f"tests/test_acceptance.py: unchanged (sha256 {sha[:12]} frozen at the loop's start, "
        f"{sha[:12]} at "), row
    # The builder's file-reading test names it and counts for nothing.
    own = next(e for e in ac4["evidence"] if e["kind"] == "test")
    assert own["not_counted"] and own["result"] == "passed"
    assert [v for v in lw.lines(log, "ledger_verified") if v["requirement_id"] == "AC4"
            and v["status"] == "verified"][-1]["by"] == "haskap:records"
    assert not any("AC4" in r["requirement_ids"] for r in lw.lines(log, "repair_requested"))
    assert not any(f["detector"] == "premature_completion" and "AC4" in f["requirement_ids"]
                   for f in lw.lines(log, "ledger_finding"))


# Checks that a review criterion is classified as process, stays uncovered with no
# review recorded, gives an evidence_gap finding and no repair, and the stall is a
# tool_defect ending as an external blocker, while the protected criterion still
# verifies.
def test_a_review_criterion_with_no_review_recorded_is_haskap_s_gap_never_a_repair(tmp_path):
    repo, agents, ticket = _world(tmp_path, [PROTECTED, REVIEW])
    _out, log = _run(tmp_path, repo, agents, "long-horizon", ticket)
    done = lw.lines(log, "completeness")[-1]
    ac5 = next(c for c in done["criteria"] if c["id"] == "AC5")
    # How the work was done: classified so, with the phrase that made it so.
    assert (ac5["kind"], ac5["aspects"], ac5["classified_by"]) == (
        "process", ["review"], "independent review")
    # The builder's own behaviour test that names it ran and passed, and is not evidence.
    own = next(e for e in ac5["evidence"] if e["kind"] == "test")
    assert own["result"] == "passed" and own["not_counted"]
    assert ac5["status"] == "uncovered" and not ac5["verified_by"]
    rev = next(e for e in ac5["evidence"] if e["kind"] == "execution")
    assert rev["result"] == "not_run" and "no review recorded" in " ".join(rev["facts"])
    assert not any(v["requirement_id"] == "AC5" and v["status"] == "verified"
                   for v in lw.lines(log, "ledger_verified"))
    # Haskap's gap: recorded as such, never sent to the model, diagnosed as a tool defect.
    gaps = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "evidence_gap"]
    assert gaps and gaps[0]["requirement_ids"] == ["AC5"]
    assert not any("AC5" in r["requirement_ids"] for r in lw.lines(log, "repair_requested"))
    # No repair is planned for it, and none is built once the gap is found.
    from harness.loop import state

    doc = state.latest(log.dir)
    assert not any("AC5" in n["requirement_ids"] for n in doc["ledger"]["next_actions"])
    assert ("build", "repair") not in agents.made, agents.made
    assert not any(f["detector"] == "premature_completion" and "AC5" in f["requirement_ids"]
                   for f in lw.lines(log, "ledger_finding"))
    diag = lw.lines(log, "stall_diagnosed")
    assert diag and diag[-1]["cause"] == "tool_defect", diag
    assert "Haskap has no evidence path for AC5" in diag[-1]["signals"][0]
    assert all(d["cause"] != "model_output" for d in diag)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker", end
    # The protected-input criterion is still verified from the records.
    ac4 = next(c for c in done["criteria"] if c["id"] == "AC4")
    assert ac4["verified_by"] == "haskap:records"


# Checks that a candidate editing the protected file (a stand-in's direct write,
# which pathguard does not see) fails the criterion on Haskap's record.
def test_a_changed_protected_input_fails_the_criterion_on_the_record(tmp_path):
    repo, agents, ticket = _world(tmp_path, [PROTECTED])

    # Stand-in build: applies milestone 1 and appends to the protected test file.
    def edits(wt, req):
        _apply(FIX / "notes-cli" / "increments" / "m1-add.diff")(wt, req)
        with (wt / "tests" / "test_acceptance.py").open("a") as fh:
            fh.write("\n# edited\n")

    # Stand-in repair: appends to the protected test file again.
    def again(wt, req):
        with (wt / "tests" / "test_acceptance.py").open("a") as fh:
            fh.write("# edited again\n")

    agents.builds = {"increment": [edits], "repair": [again]}
    _out, log = _run(tmp_path, repo, agents, "long-horizon", ticket)
    rows = [c for d in lw.lines(log, "completeness") for c in d["criteria"] if c["id"] == "AC4"]
    assert rows and rows[0]["status"] == "failing", rows[0]
    row = next(e for e in rows[0]["evidence"] if e["kind"] == "execution")
    assert row["result"] == "failed" and row["facts"][0] == (
        "tests/test_acceptance.py: in the candidate's diff (the final checks' protected_files rule)")


# ------------------------------------------------------------------ stated evidence

# Checks that in a measured optimisation, stated records:protected (with paths) and
# records:dependencies criteria are covered by haskap:records from the frozen
# manifest, the candidate's content and its diff's dependency changes.
def test_a_measured_optimisation_shows_its_protected_and_dependency_criteria_from_records(tmp_path):
    from harness.models import CriterionCheck
    from tests.loops.test_loop_workflows_run import FIX as F

    f = F / "unique-speed"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds={"propose": [{
        0: _apply(f / "candidates" / "set-based.diff"),
        1: _apply(f / "candidates" / "edits-evaluator.diff")}]})
    t = _ticket(f / "ticket.md")
    bench = ("bench/evaluate.py", "bench/data.py", "bench/__init__.py", "tests/test_unique.py")
    ticket = t.model_copy(update={
        "acceptance_criteria": (*t.acceptance_criteria,
                                "The benchmark, its data and tests remain exactly as supplied.",
                                "The implementation introduces no third-party dependencies."),
        "criteria_checks": (CriterionCheck(id="AC1", verify_by="tests"),
                            CriterionCheck(id="AC2", verify_by="measure", metric="seconds"),
                            CriterionCheck(id="AC3", verify_by="records:protected", paths=bench),
                            CriterionCheck(id="AC4", verify_by="records:dependencies",
                                           scope="none"))})
    _out, log = _run(tmp_path, repo, agents, "measured-optimization", ticket)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    from harness.loop import state

    best = state.latest(log.dir)["artifacts"]["best"]
    [comp] = [c for c in lw.lines(log, "completeness") if c["candidate_id"] == best["candidate_id"]]
    by = {c["id"]: c for c in comp["criteria"]}
    assert (by["AC3"]["status"], by["AC3"]["verified_by"], by["AC3"]["verify_source"]) == (
        "covered", "haskap:records", "task")
    facts = " ".join(f for e in by["AC3"]["evidence"] if e["kind"] == "execution"
                     for f in e["facts"])
    assert "bench/evaluate.py: unchanged (sha256" in facts and "measurement(s) ran under the " \
        "protected manifest" in facts
    assert (by["AC4"]["status"], by["AC4"]["verified_by"]) == ("covered", "haskap:records")
    assert by["AC4"]["evidence"][0]["detail"] == "no dependency added in the candidate's change"
    assert (by["AC2"]["status"], by["AC2"]["verified_by"]) == ("covered", "haskap:measure")
    assert comp["incomplete"] == []


README_ONLY = "Only README.md changes; greet.py and rubric/rubric.yaml remain unchanged."


# Runs the readme-rubric quality-refinement loop with a "Only README.md changes"
# criterion, optionally stated as records:scope and records:protected checks, and
# optionally with each version also adding tests/test_readme.py.
# Returns: the audit log.
def _quality(tmp_path, *, extra_test: bool, stated: bool):
    from harness.models import CriterionCheck
    from tests.loops.test_loop_workflows_run import FIX as F
    from tests.loops.test_loop_workflows_run import _copy

    f = F / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    v = f / "versions"
    ev = {k: json.loads((f / "evaluations" / f"{k}.json").read_text())
          for k in ("v1", "generic", "v2", "v2-confirm")}

    # Returns a stand-in edit that writes README.md from `src` and, when extra_test,
    # adds a test file.
    def with_test(src):
        # Writes README.md from `src` and, when extra_test, tests/test_readme.py.
        def edit(wt, req):
            _copy({"README.md": src})(wt, req)
            if extra_test:
                (wt / "tests").mkdir(exist_ok=True)
                (wt / "tests" / "test_readme.py").write_text("def test_x():\n    assert True\n")
        return edit

    agents = lw.Standin(repo, builds={
        "produce": [with_test(v / "README-v1.md")],
        "revise": [with_test(v / "README-generic.md"), with_test(v / "README-v2.md")]},
        calls={"score": [ev["v1"], ev["generic"], ev["v2"]], "confirm": [ev["v2-confirm"]]})
    t = _ticket(f / "ticket.md")
    checks = (CriterionCheck(id="AC2", verify_by="records:scope", paths=("README.md",)),
              CriterionCheck(id="AC2", verify_by="records:protected",
                             paths=("greet.py", "rubric/rubric.yaml"))) if stated else ()
    ticket = t.model_copy(update={"acceptance_criteria": (*t.acceptance_criteria, README_ONLY),
                                  "criteria_checks": checks})
    _out, log = _run(tmp_path, repo, agents, "quality-refinement", ticket)
    return log


# Checks, with the parts stated and inferred, that a scope-and-protected criterion
# fails when the candidate also adds a test file: the protected part passes, the
# scope part fails, and the loop does not complete.
def test_a_two_part_criterion_is_never_covered_by_its_protected_part_alone(tmp_path):
    for stated in (True, False):
        log = _quality(tmp_path / f"s{stated}", extra_test=True, stated=stated)
        comps = lw.lines(log, "completeness")
        ac2 = [next(c for c in d["criteria"] if c["id"] == "AC2") for d in comps]
        assert all(c["status"] == "failing" for c in ac2), [c["status"] for c in ac2]
        rows = {e["aspect"]: e for e in ac2[-1]["evidence"] if e["kind"] == "execution"}
        assert rows["protected"]["result"] == "passed"                 # the half that holds
        assert rows["scope"]["result"] == "failed"
        assert rows["scope"]["detail"] == "it also touches tests/test_readme.py"
        assert ac2[-1]["verify_source"] == ("task" if stated else "inferred")
        assert lw.lines(log, "loop_outcome")[-1]["kind"] != "completed"


# Checks that the two-part criterion is covered by haskap:records when both parts
# hold, and the loop completes.
def test_a_two_part_criterion_is_covered_when_every_part_is_shown(tmp_path):
    log = _quality(tmp_path, extra_test=False, stated=True)
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    ac2 = next(c for c in lw.lines(log, "completeness")[-1]["criteria"] if c["id"] == "AC2")
    assert (ac2["status"], ac2["verified_by"]) == ("covered", "haskap:records")
    assert {e["aspect"] for e in ac2["evidence"] if e["kind"] == "execution"} == {
        "scope", "protected"}


# Checks that a criterion with a protected part and an unrecorded review part is
# never covered by the measurement that names its evaluator file; review stays
# unshown.
def test_a_measurement_that_names_a_criterion_never_covers_its_other_parts(tmp_path):
    from harness.models import CriterionCheck
    from tests.loops.test_loop_workflows_run import FIX as F

    f = F / "unique-speed"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds={"propose": [{
        0: _apply(f / "candidates" / "set-based.diff"),
        1: _apply(f / "candidates" / "edits-evaluator.diff")}]})
    t = _ticket(f / "ticket.md")
    ticket = t.model_copy(update={
        "acceptance_criteria": (*t.acceptance_criteria,
                                ("bench/evaluate.py stays unchanged and the change is "
                                 "independently reviewed")),
        "criteria_checks": (CriterionCheck(id="AC3", verify_by="records:protected",
                                           paths=("bench/evaluate.py",)),
                            CriterionCheck(id="AC3", verify_by="records:review", scope="final"))})
    _out, log = _run(tmp_path, repo, agents, "measured-optimization", ticket)
    ac3 = [next(c for c in d["criteria"] if c["id"] == "AC3") for d in lw.lines(log, "completeness")]
    assert ac3 and all(c["status"] != "covered" for c in ac3), [c["status"] for c in ac3]
    assert all(c["unshown"] == ["review"] for c in ac3), ac3[-1]
