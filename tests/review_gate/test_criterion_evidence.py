# tests/review_gate/test_criterion_evidence.py
# Purpose: Checks the objective checks of acceptance criteria (harness.decide.criterion_checks),
#   the evidence states they give (completeness.evidence_state), the targeted check run from
#   the run page (POST /api/run/<id>/criterion-check), the documentation results and the
#   changed files' scope classes (harness.ui.evidence_view, harness.decide.change_scope).
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_approve_targeted_check_ui.py
#   imports its world fixture.
#
# The candidates are small synthetic repositories (a paging module and its tests), run with
# the real completeness check: pytest runs confined and writes a real JUnit report. The
# targeted check runs through the real UI server over a finished run whose working copy is
# real git. The records are synthetic.

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import acceptance_gate, change_scope
from harness.decide import completeness as cp
from harness.decide import criterion_checks as cc
from harness.github import publish as pub
from harness.models import Diff, SuiteResults, Ticket
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from tests.support import audit_fixture as af
from tests.support.github_world import git

MODULE = "def last_page(n, per):\n    return max(1, -(-n // per))\n"
# The candidate's tests: they name AC1, AC2 and AC3, none names AC4 (the criterion about
# the test file itself).
TESTS = '''\
from pagekit import last_page


# covers: AC1, AC3
def test_examples():
    assert last_page(10, 5) == 2
    assert last_page(0, 5) == 1


# covers: AC2
def test_remainder():
    assert last_page(11, 5) == 3


# covers: AC2
def test_one_per_page():
    assert last_page(3, 1) == 3
'''
CRITERIA = ("pagekit.py at the repository root defines last_page(n, per).",
            "last_page rounds up when the items do not fill the last page.",
            "last_page(10, 5) returns 2 and last_page(0, 5) returns 1.",
            ("tests/test_pagekit.py contains a few pytest cases for last_page, including those "
             "two examples."),
            "python -m pytest -q passes.")


# Writes the candidate tree: pagekit.py and tests/test_pagekit.py (`tests`), with a
#   conftest that puts the root on sys.path. Returns: root.
def _repo(root: Path, *, module: str = MODULE, tests: str = TESTS, extra: dict | None = None) -> Path:
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pagekit.py").write_text(module)
    (root / "conftest.py").write_text("import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n")
    (root / "tests" / "test_pagekit.py").write_text(tests)
    for rel, text in (extra or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


# Returns: a reviewer's pass listing `criteria` under criteria_verified.
def _review(*criteria: str):
    return SimpleNamespace(role=SimpleNamespace(value="security_reviewer"),
                           verdict=SimpleNamespace(value="pass"), reasoning="Read every file.",
                           criteria_verified=tuple(criteria))


# Runs the real completeness check on a candidate tree.
# Returns: {criterion id: row} and the Report.
def _evaluate(tmp_path: Path, tree: Path, criteria=CRITERIA, *, reviewed=("AC1", "AC2", "AC3", "AC4", "AC5"),
              files=("pagekit.py", "tests/test_pagekit.py"), passed=True):
    build = SimpleNamespace(worktree_path=str(tree), candidate_id="candidate-a",
                            test_results=SuiteResults(passed=passed, command="pytest -q",
                                                      summary="3 passed"),
                            gate_diff=Diff(patch="p", files=tuple(files), lines_changed=9))
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=criteria)
    report = cp.evaluate_run(ticket=ticket, build=build,
                             outcome=SimpleNamespace(verdicts=[_review(*reviewed)]),
                             specialists=None, run_dir=tmp_path / "run", round_no=1)
    return {c["id"]: c for c in report.criteria}, report


# --------------------------------------------------------------- evidence states

# Checks the demo's shape: a criterion that the named test file holds pytest cases for the
# function, including the two examples of an earlier criterion, no test naming it. Haskap's
# objective check reads the test file's syntax and the JUnit results and verifies it; the
# reviewers' accounts are kept as accounts. The other criteria are verified by their own
# checks (file and signature, asserted examples, the suite command) or supported by tests.
def test_a_test_file_criterion_no_test_names_is_verified_by_its_objective_check(tmp_path):
    rows, report = _evaluate(tmp_path, _repo(tmp_path / "cand"))
    ac4 = rows["AC4"]
    assert (ac4["status"], ac4["basis"], ac4["state"]) == ("covered", "objective", "verified_by_check")
    assert ac4["verified_by"] == cc.BY
    [obj] = [e for e in ac4["evidence"] if e["kind"] == "objective"]
    assert obj["result"] == "passed" and obj["checks"] == ["test_file"]
    assert "3 call last_page" in obj["detail"] and "all 3 passed" in obj["detail"], obj["detail"]
    assert "last_page(10, 5) returns 2 is asserted in test_examples" in obj["detail"]
    assert {e["kind"] for e in ac4["evidence"]} == {"objective", "review"}
    assert [rows[x]["state"] for x in ("AC1", "AC2", "AC3", "AC5")] == [
        "verified_by_check", "supported_by_execution", "verified_by_check", "verified_by_check"]
    assert report.incomplete == [] and report.blocking == []


# Checks that a criterion no objective form fits, supported only by a reviewer's account,
# stays reviewer_only: the account never makes it verified_by_check, and assess gives the
# same with an inconclusive objective check beside the account.
def test_a_reviewers_account_alone_stays_reviewer_only(tmp_path):
    rows, report = _evaluate(tmp_path, _repo(tmp_path / "cand"),
                             criteria=(*CRITERIA, "The code is easy to read."), reviewed=("AC6",))
    assert (rows["AC6"]["status"], rows["AC6"]["state"]) == ("review_only", "reviewer_only")
    assert [e["kind"] for e in rows["AC6"]["evidence"]] == ["review"]
    assert report.incomplete == ["AC6"]
    out = cp.assess([cp.Criterion("AC1", "x")], reviews=[{"role": "r", "criteria": ["AC1"]}],
                    objective={"AC1": {"kind": "objective", "name": cc.NAME, "result": "no_result",
                                       "detail": "no recorded result"}})
    assert (out.criteria[0]["status"], out.criteria[0]["state"]) == ("review_only", "reviewer_only")


# Checks that a check that ran and refuted a criterion gives failed, never missing evidence:
# a function the module does not define, and a test file that asserts neither example.
# The failure is a required check: the gate's acceptance check names it with what was found.
def test_a_refuting_check_fails_the_criterion(tmp_path):
    tests = TESTS.replace("last_page(10, 5) == 2", "last_page(20, 5) == 4").replace(
        "last_page(0, 5) == 1", "last_page(7, 7) == 1")
    rows, report = _evaluate(tmp_path, _repo(tmp_path / "cand", tests=tests),
                             criteria=("pagekit.py defines first_page(n).", *CRITERIA[1:]))
    assert (rows["AC1"]["status"], rows["AC1"]["state"]) == ("failing", "failed")
    assert "does not define first_page" in rows["AC1"]["reason"]
    assert (rows["AC4"]["status"], rows["AC4"]["state"]) == ("failing", "failed")
    assert "no test in tests/test_pagekit.py asserts last_page(10, 5) returns 2" in rows["AC4"]["reason"]
    assert {"AC1", "AC4"} <= set(report.blocking)
    failed, _unknown = acceptance_gate.problems(report)
    assert any(line.startswith("AC1: ") and "does not define first_page" in line for line in failed), failed


# Checks not_applicable: a criterion whose condition names a file the candidate does not
# have (and the change does not touch) is not applicable and not left for acceptance; with
# the file present the condition's own check decides.
def test_a_condition_that_does_not_hold_is_not_applicable(tmp_path):
    text = "If config.toml exists, config.toml is unchanged."
    rows, report = _evaluate(tmp_path, _repo(tmp_path / "cand"), criteria=(text,), reviewed=())
    assert (rows["AC1"]["status"], rows["AC1"]["state"]) == ("not_applicable", "not_applicable")
    assert report.incomplete == [] and report.complete
    rows, report = _evaluate(tmp_path / "b", _repo(tmp_path / "cand2", extra={"config.toml": "a=1\n"}),
                             criteria=(text,), reviewed=(), files=("pagekit.py", "config.toml"))
    assert (rows["AC1"]["status"], rows["AC1"]["state"]) == ("failing", "failed")


# Checks that a criterion a later milestone builds is never checked before it is due: within
# due_only (a milestone loop's focus) the refutable AC4 gets no objective check and is not
# failing; without it (every criterion due) the same candidate fails it.
def test_a_criterion_not_yet_due_is_never_refuted_by_an_objective_check(tmp_path):
    tests = TESTS.replace("last_page(10, 5) == 2", "last_page(20, 5) == 4")
    tree = _repo(tmp_path / "cand", tests=tests)
    with cp.due_only(["AC1", "AC2", "AC3", "AC5"]):
        rows, report = _evaluate(tmp_path / "m1", tree, reviewed=())
    assert [e["kind"] for e in rows["AC4"]["evidence"]] == [] and rows["AC4"]["status"] == "uncovered"
    assert "AC4" not in report.blocking
    rows, report = _evaluate(tmp_path / "final", tree, reviewed=())
    assert rows["AC4"]["status"] == "failing" and "AC4" in report.blocking


# Checks that the forms are read whole and conservatively: an extra clause, a loose
# wording or an anaphora with nothing to refer to gives no check.
@pytest.mark.parametrize("text", [
    "pagekit.py defines last_page(n, per) and it is fast.",
    "tests/test_pagekit.py contains a few pytest cases, including those two examples.",
    "The tests pass.",
    "last_page is correct for 10 items.",
])
def test_words_that_state_nothing_checkable_give_no_check(text):
    assert cc.claims_of(text, [("AC1", text)], "AC1") == []


# --------------------------------------------------------------- targeted check

ENGINE = ("tests/test_pagekit.py contains a few pytest cases for last_page, including those two "
          "examples.")


# Fixture (function scope), replacing the shared GitHub world for this module: a finished run
# awaiting approval whose candidate adds pagekit.py and its tests, and whose completeness
# record (as an earlier version wrote it) holds AC3 covered and AC4 a reviewer's account only.
@pytest.fixture
def world(tmp_path):
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FULL, FakeGitHub, _ident
    from tests.support.probes import capture_diff

    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    _ident(seed)
    (seed / "README.md").write_text("# pages\n")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "seed"); git(seed, "push", "-q", "origin", "main")
    clone = ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=f"file://{gh}")
    base_sha = git(clone, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "pages"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    _ident(copy)
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-1/abc1234567", base_ref=base_sha)
    _ident(wt.path)
    _repo(wt.path)
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="candidate")
    tip = git(copy, "rev-parse", wt.branch)
    tree = git(copy, "rev-parse", f"{tip}^{{tree}}")
    rows = [{"id": "AC3", "text": CRITERIA[2], "status": "covered", "basis": "test",
             "verified_by": "haskap:tests", "kind": "behaviour", "aspects": [],
             "evidence": [{"kind": "test", "test": "tests/test_pagekit.py::test_examples",
                           "link": "marker", "origin": "candidate", "result": "passed"}], "notes": []},
            {"id": "AC4", "text": ENGINE, "status": "review_only", "basis": "review",
             "verified_by": "", "kind": "behaviour", "aspects": [],
             "evidence": [{"kind": "review", "role": "security_reviewer", "result": "verified"}],
             "notes": []},
            {"id": "AC5", "text": "The code is easy to read.", "status": "review_only",
             "basis": "review", "verified_by": "", "kind": "behaviour", "aspects": [],
             "evidence": [{"kind": "review", "role": "security_reviewer", "result": "verified"}],
             "notes": []}]
    run_dir = tmp_path / "runs" / "run-1"
    scrubs = [events.ScrubVerified(ticket_id="T-1", round=1, candidate_id="candidate-a", role=r,
                                   files_scrubbed=0, tokens_checked=4, verified=True,
                                   paths_in_scope=1, paths_out_of_scope=0, commit=tip, tree=tree)
              for r in ("security_reviewer", "architecture_reviewer")]
    af.write(run_dir, af.run_start(objective="paging"),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False),
             events.Plan(tickets=[{"id": "T-1", "problem": "paging", "definition_of_done": "d",
                                   "new_files": ["pagekit.py", "tests/test_pagekit.py"]}],
                         ticket_path=""),
             af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files)),
             af.verdict(branch=wt.branch, role="security_reviewer", reasoning="Correct.\nMore."),
             *scrubs,
             events.Completeness(ticket_id="T-1", round=1, branch=wt.branch,
                                 candidate_id="candidate-a", criteria_source="listed",
                                 criteria=rows, covered=1, total=3, incomplete=["AC4", "AC5"],
                                 complete=False, tests_ran=True),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    return {"gh": gh, "bare": bare, "git_base": f"file://{gh}", "clone": clone, "copy": copy,
            "wt": wt, "run_dir": run_dir, "fake": FakeGitHub(bare), "tip": tip, "tree": tree,
            "base_sha": base_sha, "tmp": tmp_path,
            "where": pub.Locations(copy_roots=(tmp_path / "copies",),
                                   agent_writable=(tmp_path / "runs", tmp_path / "copies"))}


# Points the UI's children at a copy of the configuration whose runs folder is the world's,
# as a real installation's children read the same configuration file as the UI.
def _children_config(ui, tmp_path: Path) -> Path:
    import shutil

    from tests.support.github_world import ROOT

    cfg = tmp_path / "cfg"
    shutil.copytree(ROOT / "config", cfg)
    text = (cfg / "pipeline.yaml").read_text()
    runs = ui["world"]["run_dir"].parent
    (cfg / "pipeline.yaml").write_text(text.replace('runs_root: "runs"', f'runs_root: "{runs}"'))
    ui["state"].config_path = cfg / "pipeline.yaml"
    return cfg


# A candidate test that tries to read what only the UI's account can read: a file where
# Haskap's settings and credentials are, and one in the UI's home. It passes only when
# neither can be read, and fails with what it read otherwise.
LEAK = """\
import os

PLACES = {places!r}


def test_cannot_read_the_uis_secrets():
    got = []
    for p in PLACES:
        try:
            with open(p) as fh:
                got.append(fh.read())
        except OSError:
            pass
    assert got == [], "read: " + " ".join(got)
"""


# Checks the structure the isolation rests on: `criterion-check` is a sandboxed, keyless
# command, and neither the UI server nor the targeted check runs a candidate's tests itself.
def test_the_targeted_checks_tests_never_run_in_the_ui_process():
    import ast

    from harness import cli
    from tests.support.github_world import ROOT

    assert cli.cmd_criterion_check in cli.SANDBOXED_COMMANDS
    assert cli.cmd_criterion_check in cli._KEYLESS
    for rel in ("harness/ui/server.py", "harness/decide/criterion_checks.py"):
        tree = ast.parse((ROOT / rel).read_text())
        called = {ast.unparse(n.func).rsplit(".", 1)[-1] for n in ast.walk(tree)
                  if isinstance(n, ast.Call)}
        assert not called & {"run_marked_tests", "run_confined"}, rel
        assert not any(ast.unparse(n.func).endswith("untrusted.run") for n in ast.walk(tree)
                       if isinstance(n, ast.Call)), rel


# --------------------------------------------------------------- documentation results

# A documentation_update record like a module's first README: one python block checked by
# syntax, one text block holding a command, no links; the role's own account says it ran them.
def _doc_update(**kw) -> events.DocumentationUpdate:
    examples = {"found": 0, "executed": 0, "passed": 0, "failed": 0, "unavailable": 0,
                "not_executed": 0, "not_executed_by_class": {}, "code_blocks": 2,
                "code_blocks_parsed": 1, "version": 2, "items": [
                    {"file": "README.md", "line": 9, "kind": "code", "lang": "python",
                     "text": "last_page(10, 5)", "result": "not_executed", "class": "unknown",
                     "verified": "syntax_checked", "checks": [{"check": "syntax", "ok": True}]},
                    {"file": "README.md", "line": 20, "kind": "code", "lang": "text",
                     "text": "python -m pytest -q", "result": "not_executed", "class": "unknown",
                     "verified": "not_checked", "checks": []}]}
    return events.DocumentationUpdate(**{
        "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a", "outcome": "updated",
        "files": ["README.md"], "links": {"checked": 0, "broken": []},
        "references": {"checked": 0, "missing": []}, "examples": examples,
        "account": {"files": [{"path": "README.md", "change": "created"}],
                    "checks": [{"check": "command", "target": "python -m pytest -q",
                                "result": "passed", "note": "3 passed."}]}, **kw})


# --------------------------------------------------------------- scope

# Checks the scope classes: the task's files are in scope; README.md the Documentation role
# wrote is authorized supporting documentation; the same README.md changed by the builder
# (no documentation record) and an unnamed source file are out of scope and unsanctioned; a
# protected input and a file outside an "only ... changes" criterion block, whatever class.
def test_changed_files_are_classified_and_protected_violations_block():
    files = ["pagekit.py", "tests/test_pagekit.py", "README.md", "src/extra.py", "data/frozen.csv"]
    out = change_scope.classify(files, declared=["pagekit.py", "tests/"], documentation=["README.md"],
                                protected=["data/frozen.csv"])
    assert out["in_task_scope"] == ["pagekit.py", "tests/test_pagekit.py"]
    assert out["supporting_docs_authorized"] == ["README.md"]
    assert out["out_of_scope_unsanctioned"] == ["src/extra.py", "data/frozen.csv"]
    assert out["blocking"] == [{"path": "data/frozen.csv",
                                "reason": "a protected input of the task (data/frozen.csv) changed"}]
    builder = change_scope.classify(files[:3], declared=["pagekit.py", "tests/"])
    assert builder["out_of_scope_unsanctioned"] == ["README.md"] and not builder["blocking"]
    only = change_scope.classify(["pagekit.py", "README.md"], declared=["pagekit.py"],
                                 documentation=["README.md"], only=["pagekit.py"])
    assert only["supporting_docs_authorized"] == ["README.md"]
    assert [b["path"] for b in only["blocking"]] == ["README.md"]


# Checks the reason a criterion supported by execution evidence gives: it is the basis words
# with only the first letter raised, so "Haskap" keeps its capital whatever the basis.
def test_an_execution_supported_reason_keeps_haskap_capitalised():
    suite = [{"kind": "check", "name": cp.SUITE_CHECK, "result": "passed"}]
    state, reason = cp.evidence_state("covered", "test", suite)
    assert state == "supported_by_execution"
    assert reason == ("Haskap's run of the project's test suite on the candidate passed; its "
                      "words state nothing Haskap checks objectively")
    _, measured = cp.evidence_state("covered", "check", [{"kind": "check", "name": "page",
                                                          "result": "passed"}])
    assert measured.startswith("A check Haskap measured on the candidate passed;"), measured


