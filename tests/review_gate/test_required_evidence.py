# tests/review_gate/test_required_evidence.py
# Purpose: Checks the completion evidence rules (harness.decide.completeness,
#   acceptance_gate, execution_evidence, criterion_kind): the test engineer's
#   acceptance tests are required checks; coverage by a test that did not pass shows
#   nothing; a reviewer's account alone never shows a criterion met; process and
#   protected-input criteria are shown only by the run's records; a test sent for
#   correction is never weakened; and a hollow browser pass counts for nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A failed required acceptance test goes back to the builders while rounds remain; one
# with no result never does but still blocks a successful ending. A delegation
# requirement links to the run's records only by an explicit rule (the plan requires
# delegation and the criterion states it), on the selected candidate's own lineage.
# Simulated records throughout.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import acceptance_gate, execution_evidence
from harness.decide import completeness as cp
from harness.models import Diff, Ticket
from harness.specialists import test_defects
from harness.specialists.runners import AcceptanceTests, SpecialistResult

C = (cp.Criterion("AC1", "the list shows every note"),
     cp.Criterion("AC2", "archiving hides a note"),
     cp.Criterion("AC3", "Build is delegated through a lead builder that assigns the "
                         "page to a nested lead builder"))


# Returns a completeness report's criteria by id.
def _by(report):
    return {c["id"]: c for c in report.criteria}


# --------------------------------------------------------------- required acceptance tests

# Checks that a failed acceptance test makes its criterion failing and blocking
# despite a passing check and reviews, and fails the acceptance gate check.
def test_a_failing_acceptance_test_blocks_whatever_else_supports_the_criterion():
    out = cp.assess(C[:2], markers={"t.py::a": {"AC1"}, "t.py::b": {"AC2"}},
                    origins={"t.py::a": "acceptance", "t.py::b": "acceptance"},
                    results={"t.py::a": "failed", "t.py::b": "passed"},
                    checks=[{"name": "Browser acceptance", "criteria": ["AC1"], "passed": True}],
                    reviews=[{"role": "security_reviewer", "criteria": ["AC1", "AC2"]}])
    by = _by(out)
    assert by["AC1"]["status"] == "failing" and by["AC2"]["status"] == "covered"
    assert out.blocking == ["AC1"] and out.required_failed
    assert out.acceptance == {"total": 2, "passed": 1, "failed": ["t.py::a"], "unknown": []}
    assert acceptance_gate.gate_check(out, "abc")[0] is False


# Checks that an acceptance test that did not run, was skipped or is a suspected
# defect leaves its criterion unverified and blocking, even beside a passing check.
def test_an_acceptance_test_with_no_result_is_unverified_and_never_covered_by_a_check():
    for result in ("not_run", "skipped", "suspect_test"):
        out = cp.assess(C[:1], markers={"t.py::a": {"AC1"}}, origins={"t.py::a": "acceptance"},
                        results={"t.py::a": result},
                        checks=[{"name": "Browser acceptance", "criteria": ["AC1"],
                                 "passed": True}])
        c = _by(out)["AC1"]
        assert c["status"] == "unverified" and not c["verified_by"], (result, c)
        assert out.blocking == ["AC1"]
        ok, why = acceptance_gate.gate_check(out)
        assert ok is None and "has no result" in why, (result, why)


# Checks that the candidate's own test that did not run shows nothing, while a passing
# browser check still covers the criterion.
def test_coverage_by_a_test_that_did_not_pass_is_not_evidence_and_a_check_still_counts():
    # The candidate's own test exists but did not run: it shows nothing.
    out = cp.assess(C[:1], markers={"t.py::own": {"AC1"}}, origins={"t.py::own": "candidate"},
                    results={"t.py::own": "not_run"})
    assert _by(out)["AC1"]["status"] == "uncovered" and not out.blocking
    out = cp.assess(C[:1], markers={"t.py::own": {"AC1"}}, origins={"t.py::own": "candidate"},
                    results={"t.py::own": "not_run"},
                    checks=[{"name": "Browser acceptance", "criteria": ["AC1"], "passed": True}])
    c = _by(out)["AC1"]
    assert (c["status"], c["basis"], c["verified_by"]) == ("covered", "check", "haskap:measure")


# Checks that reviewers' accounts alone leave criteria review_only, incomplete and not
# blocking, with no required failure.
def test_a_reviewer_s_account_alone_never_shows_a_criterion_met():
    out = cp.assess(C[:2], reviews=[{"role": "architecture_reviewer", "criteria": ["AC1", "AC2"]}])
    assert {c["status"] for c in out.criteria} == {"review_only"}
    assert not out.complete and out.incomplete == ["AC1", "AC2"] and not out.blocking
    assert not any(c["verified_by"] for c in out.criteria)
    assert acceptance_gate.gate_check(out) is None       # nothing required failed


# Checks that a failing acceptance test naming no criterion still fails the acceptance
# gate check.
def test_an_acceptance_test_that_names_no_criterion_is_still_required():
    out = cp.assess(C[:1], markers={"t.py::a": {"AC1"}},
                    origins={"t.py::a": "acceptance", "t.py::loose": "acceptance"},
                    results={"t.py::a": "passed", "t.py::loose": "failed"})
    assert out.complete and not out.blocking and out.required_failed
    ok, why = acceptance_gate.gate_check(out)
    assert ok is False and "t.py::loose failed (it names no criterion)" in why


# Checks that the pipeline sends a failed acceptance test back to the builders with
# its findings, but not one with no result, and not in the last round.
def test_the_send_back_takes_a_failed_test_and_never_one_with_no_result():
    from harness.decide.gate import GateFinding
    from harness.pipeline import _sent_back

    gate = SimpleNamespace(failures=[GateFinding(check=acceptance_gate.FINDING, passed=False,
                                                 detail="x"),
                                     GateFinding(check="human_approval", passed=False, detail="")])
    build = SimpleNamespace(candidate_id="candidate-a", commit_sha="c" * 40)
    kw = {"round_no": 1, "max_rounds": 2, "harness_fault": False}
    got = _sent_back(gate, None, build, [], acceptance=(False, "failed"),
                     acceptance_findings=["AC1: t.py::a failed"], **kw)
    assert got is not None and got[0] == acceptance_gate.INSTRUCTIONS
    assert "AC1: t.py::a failed" in got[1]
    assert _sent_back(gate, None, build, [], acceptance=(None, "no result"), **kw) is None
    assert _sent_back(gate, None, build, [], acceptance=(False, "failed"),
                      **{**kw, "round_no": 2}) is None                     # the last round


# Checks that the gate findings quote the criterion unchanged and the recorded cause
# of each failed case.
def test_the_gate_findings_name_the_criterion_unchanged_and_the_recorded_cause():
    out = cp.assess(C[:1], markers={"t.py::a": {"AC1"}}, origins={"t.py::a": "acceptance"},
                    results={"t.py::a": "failed"})
    said = acceptance_gate.findings(out, {"t.py::a[x]": {"kind": "assertion",
                                                         "cause": "assert 1 == 2"}})
    assert said[0] == "AC1: t.py::a failed (criterion, unchanged: the list shows every note)"
    assert said[1] == "  t.py::a[x]: assertion: assert 1 == 2"


# --------------------------------------------------------------- execution records

# Writes a run whose plan does (or does not) require nested delegation and whose
# records hold the delegation conditions (`met`) of builder-a's lineage and another
# candidate's lead. Returns: the run directory.
def _run_dir(tmp_path: Path, *, required: bool = True, met=(True, True)) -> Path:
    run = tmp_path / "run"
    run.mkdir()
    plan = ({"delegation_required": {"builder": {"blueprint": "implement-delegated", "min": 1,
                                                 "nested": True, "stage": "build"}}}
            if required else {})
    (run / "workflow.json").write_text(json.dumps({"stack": {"plan": plan}}))
    rows = [
        {"event": "blueprint_condition", "ticket_id": "T-1", "round": 1, "met": met[0],
         "builder_id": "builder-a.d1", "detail": "1 integrated helper change",
         "helpers": [{"node": "d2", "profile": "builder-helper", "integrated": True,
                      "task": "style the page"}]},
        {"event": "blueprint_condition", "ticket_id": "T-1", "round": 1, "met": met[1],
         "builder_id": "builder-a", "detail": "1 integrated helper change",
         "helpers": [{"node": "d1", "agent": "builder-a--lead-builder", "profile": "lead-builder",
                      "integrated": True, "task": "build the page"}]},
        # Another candidate's lead, not met: not this candidate's work.
        {"event": "blueprint_condition", "ticket_id": "T-1", "round": 1, "met": False,
         "builder_id": "builder-b", "detail": "0 integrated helper changes", "helpers": []},
        {"event": "build", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
         "builder_id": "builder-a", "parent_ref": "base"},
        {"event": "repair_baseline", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
         "commit": "r1commit"},
        {"event": "build", "ticket_id": "T-1", "round": 2, "candidate_id": "candidate-a",
         "builder_id": "builder-a", "parent_ref": "r1commit"},
    ]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


ROUND2 = SimpleNamespace(candidate_id="candidate-a", builder_id="builder-a", parent_ref="r1commit")


# Checks that the delegation criterion is shown by the run's records for the selected
# candidate's lineage (naming the nested lead and helper) and nothing else is linked.
def test_a_delegation_criterion_is_shown_by_the_records_of_the_candidate_s_own_lineage(tmp_path):
    rows = execution_evidence.evaluate(C, run_dir=_run_dir(tmp_path), ticket_id="T-1",
                                       build=ROUND2, round_no=2)
    [row] = rows
    assert row["criteria"] == ["AC3"] and row["passed"] is True
    assert "nested lead(s): builder-a--lead-builder" in row["detail"]
    assert any("gave d2 (builder-helper, integrated): style the page" in f for f in row["facts"])
    out = cp.assess(C, execution=rows)
    c = _by(out)["AC3"]
    assert (c["status"], c["basis"], c["verified_by"]) == ("covered", "execution", "haskap:records")
    assert _by(out)["AC1"]["evidence"] == []          # nothing else is linked to the records


# Checks that without the plan's delegation requirement nothing is linked, and a fresh
# round not built on round 1 carries no round-1 delegation.
def test_records_link_only_by_the_rule_never_by_words_alone(tmp_path):
    # The plan does not require delegation: a criterion that says "delegated" gets nothing.
    assert execution_evidence.evaluate(C, run_dir=_run_dir(tmp_path, required=False),
                                       ticket_id="T-1", build=ROUND2, round_no=2) == []
    # A fresh round (not built on round 1) carries no delegation of round 1.
    fresh = SimpleNamespace(candidate_id="candidate-a", builder_id="builder-a", parent_ref="base")
    (tmp_path / "b").mkdir()
    [row] = execution_evidence.evaluate(C, run_dir=_run_dir(tmp_path / "b"), ticket_id="T-1",
                                        build=fresh, round_no=2)
    assert row["passed"] is None and _by(cp.assess(C, execution=[row]))["AC3"]["status"] \
        == "uncovered"


# Checks that an unmet delegation condition in the lineage fails the criterion.
def test_a_delegation_condition_not_met_fails_the_criterion(tmp_path):
    [row] = execution_evidence.evaluate(C, run_dir=_run_dir(tmp_path, met=(False, True)),
                                        ticket_id="T-1", build=ROUND2, round_no=2)
    assert row["passed"] is False
    out = cp.assess(C, execution=[row])
    assert _by(out)["AC3"]["status"] == "failing" and out.blocking == ["AC3"]


# --------------------------------------------------------------- corrections

BEFORE = {"tests/test_a.py": (
    "def test_page():\n    # covers: AC1\n    from app import page\n"
    "    html = page()\n    assert 'Show archived' in html\n    assert '/api/stats' in html\n\n\n"
    "def test_count():\n    # covers: AC2\n    from app import count\n    assert count() == 1\n")}


# Returns the parsed tests of BEFORE by test id.
def _before():
    return {tid: v for rel, src in BEFORE.items() for tid, v in cp.parse_tests(rel, src).items()}


# Checks that _weakened accepts dropping one of a test's two assertions but refuses
# deleting or renaming a test, dropping a criterion it names, or replacing its checks
# with a file check.
def test_a_correction_may_change_how_a_test_checks_never_delete_or_empty_it():
    from harness.specialists.engine import _weakened

    fixed = {"tests/test_a.py": BEFORE["tests/test_a.py"].replace(
        "    assert '/api/stats' in html\n", "")}
    assert _weakened(_before(), fixed, BEFORE) == ""
    gone = {"tests/test_a.py": BEFORE["tests/test_a.py"].split("\n\n\ndef test_count")[0] + "\n"}
    assert _weakened(_before(), gone, BEFORE).startswith("it deletes or renames tests: "
                                                         "tests/test_a.py::test_count")
    unnamed = {"tests/test_a.py": BEFORE["tests/test_a.py"].replace("    # covers: AC2\n", "")}
    assert _weakened(_before(), unnamed, BEFORE).startswith("it drops a criterion a test named")
    hollow = {"tests/test_a.py": BEFORE["tests/test_a.py"].replace(
        "    from app import page\n    html = page()\n    assert 'Show archived' in html\n"
        "    assert '/api/stats' in html\n",
        "    from pathlib import Path\n    assert Path('app.py').is_file()\n")}
    assert _weakened(_before(), hollow, BEFORE).startswith("it leaves tests that only look at files")


# Checks that the correction record quotes the criteria, shows the diff, gives the
# persistent failure as the reason, and keeps the base result.
def test_the_correction_record_quotes_the_criteria_unchanged_and_shows_the_change():
    from harness.specialists.engine import _corrections

    fixed = {"tests/test_a.py": BEFORE["tests/test_a.py"].replace(
        "    assert '/api/stats' in html\n", "")}
    [c] = _corrections({"tests/test_a.py::test_page": {"kind": "persistent", "where":
                                                       "tests/test_a.py:6", "rounds": [1, 2]}},
                       _before(), fixed, {"AC1": "the list shows every note", "AC2": "x"},
                       {"tests/test_a.py::test_page": "failed"})
    assert c["criteria"] == ["AC1"] and c["criteria_text"] == {"AC1": "the list shows every note"}
    assert c["changed"] and "-    assert '/api/stats' in html" in c["diff"]
    assert c["why"] == ("failed at the same assertion (tests/test_a.py:6) on the candidates of "
                        "rounds 1, 2") and c["base_before"] == "failed"


# Returns an assertion failure record whose excerpt points at `line` and `at`.
def _failure(line: str, at: str) -> dict:
    return {"kind": "assertion", "cause": "asser...",
            "excerpt": f"def test_page():\n>       {line}\nE       AssertionError\n\n{at}: AssertionError"}


# Checks that a test failing at the same assertion in two rounds is persistent, and not
# after one round, at another assertion, when it passes on the base, or when skipped.
def test_a_test_failing_at_the_same_assertion_round_after_round_is_persistent():
    tid = "tests/test_a.py::test_page"
    same = _failure("assert '/api/stats' in html", "tests/test_a.py:6")
    runs = [(1, {tid: "failed"}, {tid: same}), (2, {tid: "failed"}, {tid: same})]
    got = test_defects.persistent(runs, {tid: "failed"})
    assert set(got) == {tid} and got[tid]["rounds"] == [1, 2]
    assert got[tid]["where"] == "tests/test_a.py:6"
    # One round, a different assertion, a pass on the base, or already suspected: not.
    assert test_defects.persistent(runs[:1], {}) == {}
    other = _failure("assert 'Show archived' in html", "tests/test_a.py:5")
    assert test_defects.persistent([runs[0], (2, {tid: "failed"}, {tid: other})], {}) == {}
    assert test_defects.persistent(runs, {tid: "passed"}) == {}
    assert test_defects.persistent(runs, {}, skip={tid}) == {}


# --------------------------------------------------------------- browser evidence

# Checks that a browser assertion marked not_evidence counts for nothing: it adds a
# "not counted" note and covers no criterion alone.
def test_a_hollow_browser_pass_is_no_evidence_for_its_criterion(tmp_path):
    from tests.review_gate.test_completeness import _repo

    cand = _repo(tmp_path / "cand", tests="def test_nothing():\n    pass\n")
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("src/paginate.py",), lines_changed=1))
    browser = SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="browser-acceptance",
        candidate_id="candidate-a", revision="r", outcome="passed", authority="advisory",
        summary="", label="Browser acceptance",
        assertions=[{"id": "a1", "passed": True},
                    {"id": "a2", "passed": True, "not_evidence": True}],
        answer={"checks": [{"criterion": "AC1", "assertions": ["a1", "a2"], "outcome": "checked"},
                           {"criterion": "AC2", "assertions": ["a2"], "outcome": "checked"}]})
    specialists = SimpleNamespace(tests=AcceptanceTests(files={}, tests=[], untestable=[],
                                                        base_results={}, commit="c"),
                                  results={"candidate-a": [browser]})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    acceptance_criteria=tuple(c.text for c in C[:2]))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    by = _by(out)
    assert by["AC1"]["status"] == "covered"
    assert "1 more not counted" in by["AC1"]["evidence"][0]["detail"]
    assert by["AC2"]["status"] == "uncovered" and by["AC2"]["evidence"] == []


# --------------------------------------------------------------- the run page

# Writes a run whose completeness record holds `criteria`, ending with `status`.
# Returns: the run directory.
def _record(tmp_path: Path, criteria: list[dict], status: str = "escalated_gate") -> Path:
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "completeness", "candidate_id": "candidate-a", "round": 2, "branch": "b2",
             "criteria": criteria, "criteria_source": "listed", "tests_ran": True},
            {"event": "gate", "branch": "b2", "round": 2},
            {"event": "ticket_outcome", "status": status}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# --------------------------------------------------------------- the turn between rounds


# Checks that a candidate test file at an acceptance test's path is run under another
# name beside it, both count, the collision is recorded, and the tree is untouched.
def test_a_candidate_test_file_at_an_acceptance_path_runs_beside_it_and_both_count(tmp_path):
    from tests.review_gate.test_completeness import _repo

    cand = _repo(tmp_path / "cand", tests="def test_nothing():\n    pass\n")
    own = ("from src.paginate import last_page\n\n\n"
           "def test_page():\n    # covers: AC1\n    assert last_page(4, 2) == 2\n\n\n"
           "def test_own_only():\n    # covers: AC2\n    assert last_page(5, 2) == 3\n")
    (cand / "tests" / "test_x.py").write_text(own)
    acceptance = {"tests/test_x.py": "def test_page():\n    # covers: AC1\n    assert True\n"}
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("tests/test_x.py",), lines_changed=1))
    specialists = SimpleNamespace(tests=AcceptanceTests(files=acceptance, tests=[], untestable=[],
                                                        base_results={}, commit="c"), results={})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    acceptance_criteria=tuple(c.text for c in C[:2]))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    assert out.collisions == [{"path": "tests/test_x.py", "own_as": "tests/test_x__own.py"}]
    ev = {(e["test"], e["origin"]): e for c in out.criteria for e in c["evidence"]}
    assert ev[("tests/test_x.py::test_page", "acceptance")]["result"] == "passed"
    mine = ev[("tests/test_x__own.py::test_page", "candidate")]
    assert mine["result"] == "passed" and mine["file"] == "tests/test_x.py"
    assert ev[("tests/test_x__own.py::test_own_only", "candidate")]["result"] == "passed"
    assert _by(out)["AC2"]["status"] == "covered" and out.record()["collisions"]
    assert out.acceptance == {"total": 1, "passed": 1, "failed": [], "unknown": []}
    # The candidate's own tree is untouched; a name already taken there is not reused.
    assert (cand / "tests" / "test_x.py").read_text() == own
    (cand / "tests" / "test_x__own.py").write_text("")
    assert cp.own_name("tests/test_x.py", set(), cand) == "tests/test_x__own2.py"


# --------------------------------------------------------------- kinds of criteria (live run-b4da7f9803e6)

# Checks that criteria are classified by fixed words as protected, process (with
# aspects) or behaviour, and whether they have an evidence path.
def test_criteria_are_classified_by_fixed_words_and_the_classification_is_recorded():
    from harness.decide.criterion_kind import classify

    prot = ["tests/test_acceptance.py", "pyproject.toml"]
    assert classify("tests/test_acceptance.py remains unchanged throughout the project.", prot)[
        "kind"] == "protected"
    assert classify("tests/test_acceptance.py is not modified", prot)["kind"] == "protected"
    # Naming a protected path without saying it stays unchanged is behaviour.
    assert classify("pyproject.toml's dependencies stay empty", prot)["kind"] == "behaviour"
    # Saying "unchanged" about a path the task does not protect is behaviour too.
    assert classify("src/app.py remains unchanged", prot)["kind"] == "behaviour"
    k = classify("Milestones are completed in order, with independent review of each "
                 "cumulative increment", prot)
    assert (k["kind"], k["aspects"], k["each"], k["evidence_path"]) == (
        "process", ["review"], True, True)
    assert classify("The API returns the reviewers of a pull request")["kind"] == "behaviour"
    assert classify("Results are replicated with three seeds")["evidence_path"] is True
    assert classify("A checkpoint is saved after each milestone")["evidence_path"] is False


# The criteria are in the person's language (the planner writes them in it): the same fixed
# words are read in the other languages of Haskap's page, and a behaviour criterion in them stays
# behaviour (a bug "reproduced" is not replication).
@pytest.mark.parametrize("text, kind, aspects, scope, each", [
    ("tests/test_acceptance.py bleibt unverändert.", "protected", ["protected"], [], False),
    ("tests/test_acceptance.py 保持不变", "protected", ["protected"], [], False),
    ("tests/test_acceptance.py は変更しない", "protected", ["protected"], [], False),
    ("tests/test_acceptance.py permanece sin cambios", "protected", ["protected"], [], False),
    ("src/app.py bleibt unverändert", "behaviour", [], [], False),
    ("Es werden keine neuen Abhängigkeiten hinzugefügt", "process", ["dependencies"], [], False),
    ("不引入新的依赖", "process", ["dependencies"], [], False),
    ("새 의존성을 추가하지 않습니다", "process", ["dependencies"], [], False),
    ("Aucune nouvelle dépendance", "process", ["dependencies"], [], False),
    ("कोई नई निर्भरता नहीं", "process", ["dependencies"], [], False),
    ("Nur README.md wird geändert", "process", ["scope"], ["README.md"], False),
    ("只修改 README.md", "process", ["scope"], ["README.md"], False),
    ("README.md のみ変更する", "process", ["scope"], ["README.md"], False),
    ("Seuls README.md et docs/ sont modifiés", "process", ["scope"], ["README.md", "docs"], False),
    ("Apenas README.md é alterado", "process", ["scope"], ["README.md"], False),
    ("Jeder Meilenstein wird unabhängig geprüft", "process", ["review"], [], True),
    ("每个里程碑都经过独立审查", "process", ["review"], [], True),
    ("Die Ergebnisse werden mit drei Seeds repliziert", "process", ["replication"], [], False),
    ("La tarea se delega a un ayudante", "process", ["delegation"], [], False),
    ("バグを再現するテストがある", "behaviour", [], [], False),
    ("La API devuelve los revisores de una solicitud", "behaviour", [], [], False),
    ("The API returns the replica set's members", "behaviour", [], [], False),
])
def test_criteria_in_other_languages_are_classified_by_the_same_words(text, kind, aspects, scope,
                                                                       each):
    from harness.decide.criterion_kind import classify

    k = classify(text, ["tests/test_acceptance.py"])
    assert (k["kind"], k["aspects"], k["scope_paths"], k["each"]) == (kind, aspects, scope, each)


# Writes a run with consensus records ((candidate, round, approved)) and ledger
# verifications of milestones. Returns: the run directory.
def _review_audit(tmp_path: Path, consensus: list[tuple[str, int, bool]], milestones=()) -> Path:
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "consensus", "ticket_id": "T-1", "round": r, "candidate_id": cid,
             "approved": ok, "expected": 2, "missing": []} for cid, r, ok in consensus]
    rows += [{"event": "ledger_verified", "ticket_id": "T-1", "requirement_id": m,
              "status": "verified", "evidence": [f"rec:completeness/{cid}-r{r}"]}
             for m, cid, r in milestones]
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    return run


REVIEWED = cp.Criterion("AC1", "Each milestone is checked, with independent review of each "
                               "cumulative increment before the next")


# Checks that a review-process criterion is shown by the recorded reviews of every
# milestone's candidate (a test does not count), uncovered when one was never
# reviewed, failing when one did not approve, and needs only the selected review
# without "each".
def test_a_review_criterion_is_shown_by_the_recorded_reviews_never_by_a_test(tmp_path):
    from harness.decide.criterion_kind import classify

    kinds = {"AC1": classify(REVIEWED.text)}
    build = SimpleNamespace(candidate_id="candidate-a", builder_id="b", parent_ref="")
    ms = [("M1", "candidate-a", 1), ("M2", "candidate-a", 2)]
    run = _review_audit(tmp_path / "all", [("candidate-a", 1, True), ("candidate-a", 2, True),
                                           ("candidate-a", 3, True)], ms)
    rows = execution_evidence.evaluate([REVIEWED], run_dir=run, ticket_id="T-1", build=build,
                                       round_no=3, kinds=kinds)
    test = {"t.py::t": {"AC1"}}
    out = cp.assess([REVIEWED], markers=test, origins={"t.py::t": "candidate"},
                    results={"t.py::t": "passed"}, execution=rows, kinds=kinds)
    c = _by(out)["AC1"]
    assert (c["status"], c["basis"], c["verified_by"], c["kind"]) == (
        "covered", "execution", "haskap:records", "process")
    assert next(e for e in c["evidence"] if e["kind"] == "test")["not_counted"]
    # A milestone's candidate was never reviewed: no record, not met, whatever the test says.
    run = _review_audit(tmp_path / "gap", [("candidate-a", 2, True), ("candidate-a", 3, True)], ms)
    rows = execution_evidence.evaluate([REVIEWED], run_dir=run, ticket_id="T-1", build=build,
                                       round_no=3, kinds=kinds)
    assert rows[0]["passed"] is None and "M1 (candidate-a, round 1): no review recorded" in \
        rows[0]["facts"]
    c = _by(cp.assess([REVIEWED], markers=test, origins={"t.py::t": "candidate"},
                      results={"t.py::t": "passed"}, execution=rows, kinds=kinds))["AC1"]
    assert c["status"] == "uncovered" and not c["verified_by"]
    # One that did not approve: failing.
    run = _review_audit(tmp_path / "no", [("candidate-a", 1, True), ("candidate-a", 2, False),
                                          ("candidate-a", 3, True)], ms)
    rows = execution_evidence.evaluate([REVIEWED], run_dir=run, ticket_id="T-1", build=build,
                                       round_no=3, kinds=kinds)
    assert rows[0]["passed"] is False
    # Without "each", only the selected candidate's reviews are asked for.
    once = cp.Criterion("AC1", "The change is independently reviewed")
    rows = execution_evidence.evaluate([once], run_dir=run, ticket_id="T-1", build=build,
                                       round_no=3, kinds={"AC1": classify(once.text)})
    assert rows[0]["passed"] is True and len(rows[0]["facts"]) == 1


# Checks that a process criterion no record rule can show is uncovered with no
# evidence path and a note.
def test_a_process_aspect_with_no_record_rule_has_no_evidence_path():
    from harness.decide.criterion_kind import classify

    rep = cp.Criterion("AC1", "A checkpoint is saved after each step")
    out = cp.assess([rep], markers={"t.py::t": {"AC1"}}, origins={"t.py::t": "candidate"},
                    results={"t.py::t": "passed"}, kinds={"AC1": classify(rep.text)})
    c = _by(out)["AC1"]
    assert c["status"] == "uncovered" and c["evidence_path"] is False
    assert any("no evidence path" in n for n in c["notes"])


# Checks that ledger items the run cannot show are not repairable, flagged as an
# evidence gap, and diagnosed as a tool defect rather than model output.
def test_a_required_item_no_worker_can_show_is_haskap_s_gap_not_a_repair():
    from harness.loop import detectors, ledger

    rec = {"criteria": [
        {"id": "AC1", "text": "x", "status": "covered", "verified_by": "haskap:tests",
         "evidence": [{"kind": "test", "test": "t.py::a", "result": "passed"}], "notes": []},
        {"id": "AC2", "text": "independently reviewed", "status": "uncovered", "kind": "process",
         "aspects": ["review"], "evidence_path": True, "evidence": [], "notes": []},
        {"id": "AC3", "text": "replicated", "status": "uncovered", "kind": "process",
         "aspects": ["replication"], "evidence_path": False, "evidence": [], "notes": []},
        {"id": "AC4", "text": "y", "status": "uncovered", "kind": "behaviour",
         "evidence_path": True, "evidence": [], "notes": []}]}
    lg = ledger.seed([ledger.item(f"AC{i}", "t", "criterion", source="task") for i in range(1, 5)],
                     [])
    res = ledger.from_completeness(lg, rec, version=1, commit="c", ref="rec:x")
    assert res["not_repairable"] == ["AC2", "AC3"]
    prem = detectors.premature_completion(lg, claims_done=["AC1"], not_repairable=res["not_repairable"])
    assert prem is not None and prem.requirement_ids == ("AC4",)
    gap = detectors.evidence_gap(res["not_repairable"], rec["criteria"])
    assert gap.detector == "evidence_gap" and gap.requirement_ids == ("AC2", "AC3")
    sig = detectors.Signals(repeated_after_repair=["premature_completion"],
                            evidence_gaps=["AC2"])
    cause, why = detectors.diagnose(sig)
    assert cause == "tool_defect" and why == ["Haskap has no evidence path for AC2"]
    assert detectors.diagnose(detectors.Signals(repeated_after_repair=["premature_completion"]))[0] \
        == "model_output"


# --------------------------------------------------------------- the criterion's label

# Checks that an "ACn:" label written into a criterion by the planner is dropped when
# the ticket is made, rendered, parsed and read from an older record.
def test_a_planner_s_label_in_the_criterion_is_dropped_at_the_source_and_on_read(tmp_path):
    from harness.agents import spec as spec_mod
    from harness.agents.schemas import SpecOut, TicketOut
    from harness.decide import ticket_doc

    out = SpecOut(ready=True, reply="ok", ticket=TicketOut(
        id="T-1", problem="p", expected_files=["a.py"], definition_of_done="d",
        acceptance_criteria=["AC1: adds a note", "AC2:  lists notes", "searches notes"]))
    t = spec_mod._to_ticket(out)
    assert t.acceptance_criteria == ("adds a note", "lists notes", "searches notes")
    text = ticket_doc.render(t)
    assert "- AC1: adds a note" in text and "AC1: AC1:" not in text
    # A ticket written before the fix reads without the doubled label.
    old = text.replace("- AC1: adds a note", "- AC1: AC1: adds a note")
    assert ticket_doc.parse(old)[0].acceptance_criteria[0] == "adds a note"
    # A run record from before keeps its text; the report and the page drop the label.
    legacy = SimpleNamespace(acceptance_criteria=("AC5: AC5: stays unchanged",),
                             definition_of_done="")
    assert cp.criteria_of(legacy)[0][0].text == "stays unchanged"


# Checks that a protected-input criterion is judged by the file's content at the run's
# base commit against the candidate's commit, not by the diff.
def test_a_protected_input_is_judged_on_its_content_at_the_base_and_the_candidate(tmp_path):
    import subprocess

    from harness.decide.criterion_kind import classify

    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "tests" / "test_acceptance.py").write_text("def test_a():\n    assert True\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)

    # Returns the repository's HEAD sha.
    def head():
        return subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    base = head()
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "same"], check=True)
    same = head()
    (repo / "tests" / "test_acceptance.py").write_text("def test_a():\n    assert 1\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "changed"], check=True)
    changed = head()
    run = tmp_path / "run"
    run.mkdir()
    (run / "audit.jsonl").write_text(json.dumps({"event": "working_copy", "base_sha": base}) + "\n")
    crit = [cp.Criterion("AC1", "tests/test_acceptance.py stays unchanged")]
    kinds = {"AC1": classify(crit[0].text, ["tests/test_acceptance.py"])}
    for commit, want in ((same, True), (changed, False)):
        # The diff the gate would read is left empty: the content is what decides.
        build = SimpleNamespace(candidate_id="c", builder_id="b", parent_ref="", worktree_path=str(repo),
                                commit_sha=commit, gate_diff=Diff(patch="", files=(), lines_changed=0))
        [row] = execution_evidence.evaluate(crit, run_dir=run, ticket_id="T-1", build=build,
                                            round_no=1, kinds=kinds,
                                            protected=["tests/test_acceptance.py"])
        assert row["passed"] is want, row
        status = _by(cp.assess(crit, execution=[row], kinds=kinds))["AC1"]["status"]
        assert status == ("covered" if want else "failing")
