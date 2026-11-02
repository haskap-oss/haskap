# tests/review_gate/test_mechanical_checks_enforce.py
# Purpose: Checks that the mechanical checks refuse what they exist to refuse, each
#   beside a passing control: approval (no person's approval, reviews of another diff,
#   an approval of another commit, a run changed after its integrity validation, a
#   requirement change approved for another ticket version), scope (protected inputs,
#   C-quoted denylisted paths, undeclared files shown not refused) and evidence (a
#   suite that ran nothing, a runner that never ran, a missing required result, a test
#   that does not catch the bug), and that post-run validation requires the protected
#   check when a ticket protects inputs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No model is asked anything. Where something could leave the machine (publishing),
# the tests also assert that nothing was pushed.

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from harness.decide.gate import (
    evaluate,
    outside_declared,
    protected_hits,
    resolve_consensus,
)
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    RequirementChange,
    ReviewVerdict,
    Role,
    SuiteResults,
    SynthesisDecision,
    Ticket,
    Verdict,
)
from tests.support.reviews import GATE_PASSED


# Returns a consensus of two passing reviews of the diff with sha `sha`.
def _verdicts(sha: str):
    return resolve_consensus(branch="b", verdicts=[
        ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="r", model="m", family="f",
                      diff_sha256=sha)
        for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER)])


OK = {"tests": True, "secrets_scan": True, "dependency_scan": True, "efficacy": True}


# Runs the gate on `diff` with all checks passing, human approval and fresh reviews by
# default; `kw` overrides them. Returns: the gate result.
def _gate(config, diff, **kw):
    kw.setdefault("check_results", OK)
    kw.setdefault("human_approved", True)
    kw.setdefault("outcome", _verdicts(diff.sha256))
    return evaluate(diff=diff, config=config.gate, **kw)


# Returns the names of the gate result's failed checks.
def _failed(result) -> set[str]:
    return {f.check for f in result.failures}


# Runs `git -C cwd args...`. Returns: stdout. Errors: CalledProcessError on failure.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout


# --------------------------------------------------------------------------
# Approval
# --------------------------------------------------------------------------

# Checks that the gate passes with approval and fails only human_approval without it.
def test_the_gate_refuses_without_a_persons_approval(config, diff):
    assert _gate(config, diff).passed
    assert _failed(_gate(config, diff, human_approved=False)) == {"human_approval"}


# Checks that passes recorded for another diff's sha fail verdict_freshness.
def test_the_gate_refuses_reviews_of_another_diff(config, diff):
    assert "verdict_freshness" in _failed(_gate(config, diff, outcome=_verdicts("0" * 64)))


# Checks that publishing (an open_pr authorization through the Git stages) with a tip other
# than the candidate's is refused as candidate_changed, with no approval recorded and no
# branch pushed.
def test_publishing_refuses_an_approval_of_another_commit(world):
    from harness.github import publish as pub
    from harness.github.record import read_publication
    from tests.support.github_world import _publish

    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world, tip="0" * 40)
    assert exc.value.kind == "candidate_changed"
    assert not any(e.get("event") == "approved" for e in read_publication("run-1"))
    assert _git(world["bare"], "branch", "--list", "haskap/*").strip() == ""


# Checks that publishing a run whose audit log was edited after validation is refused
# with an integrity_ kind, with no approval recorded and no branch pushed.
def test_publishing_refuses_a_run_changed_after_its_integrity_validation(world):
    from harness.github import publish as pub
    from harness.github.record import read_publication
    from tests.support.github_world import _publish

    # The record the validation was bound to, edited afterwards: the
    # validation no longer covers what would be approved.
    log = world["run_dir"] / "audit.jsonl"
    text = log.read_text()
    assert '"fix total"' in text
    log.write_text(text.replace('"fix total"', '"fix totals"', 1))
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind.startswith("integrity_")
    assert not any(e.get("event") == "approved" for e in read_publication("run-1"))
    assert _git(world["bare"], "branch", "--list", "haskap/*").strip() == ""


# Checks that a requirement-change approval made against another ticket text is
# refused and the ticket kept unchanged, and accepted for the same text.
def test_a_requirement_change_approved_for_another_version_of_the_ticket_is_refused():
    from harness.decide import requirement_changes as rc

    t = Ticket(id="T-1", problem="p", definition_of_done="d",
               requirement_changes=(RequirementChange(test_id="tests/test_a.py::test_x",
                                                      old="o", new="n"),))
    approved_text, edited = b"the ticket as read", b"the ticket as edited later"
    kept, why = rc.approve(t, data=edited, approved_ids=["tests/test_a.py::test_x"],
                           approved_sha256=rc.ticket_sha256(approved_text))
    assert why and kept is t
    kept, why = rc.approve(t, data=approved_text, approved_ids=["tests/test_a.py::test_x"],
                           approved_sha256=rc.ticket_sha256(approved_text))
    assert not why and len(kept.requirement_changes) == 1


# --------------------------------------------------------------------------
# Scope
# --------------------------------------------------------------------------

# Checks, per changed path, that a change, move or differently spelled path of a
# protected file or folder fails protected_files, while siblings, longer folder names
# and glob-like non-matches do not; names are literal, not globs.
@pytest.mark.parametrize("files, hit", [
    (("data/a.zip",), True),                     # changed
    (("data/a.zip", "data/b.zip"), True),        # moved (--no-renames: old path deleted)
    (("inputs/raw/x.step",), True),              # under a protected folder
    (("./data/a.zip",), True),                   # spelled differently
    (("data/a.zip.bak",), False),                # a sibling, not the file
    (("inputs/rawer/x.step",), False),           # a folder with a longer name
    (("data/a[1].zip",), True),                  # literal, not a glob
    (("data/a1.zip",), False),
])
def test_a_protected_input_is_refused_whenever_it_changes(config, files, hit):
    protected = ("data/a.zip", "inputs/raw", "data/a[1].zip")
    d = Diff(patch="p", files=files, lines_changed=1)
    r = _gate(config, d, protected_files=protected)
    assert ("protected_files" in _failed(r)) is hit, r.findings
    assert bool(protected_hits(files, protected)) is hit


# Checks that the gate adds no protected_files finding when no inputs are protected.
def test_no_protected_finding_without_protected_inputs(config, diff):
    assert not any(f.check == "protected_files" for f in _gate(config, diff).findings)


# Checks through real git that a moved, a deleted and a non-ASCII (C-quoted) protected
# file all fail protected_files, and a non-ASCII file under a denylisted directory
# fails denylist_paths.
def test_real_renames_deletions_and_quoted_names_reach_the_checks(tmp_path, config):
    from harness.runtime.git_ops import create_worktree
    from tests.support.probes import capture_diff

    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    for name in ("a.zip", "gone.zip", "données.zip"):
        (repo / "data" / name).write_bytes(b"PK\x03\x04" + name.encode())
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "seed")
    wt = create_worktree(repo=repo, root=tmp_path / "wt", branch="b1")
    (wt.path / "data" / "a.zip").rename(wt.path / "data" / "moved.zip")
    (wt.path / "data" / "gone.zip").unlink()
    (wt.path / "data" / "données.zip").write_bytes(b"changed")
    (wt.path / ".github" / "workflows").mkdir(parents=True)
    (wt.path / ".github" / "workflows" / "déploy.yml").write_text("on: push\n")
    d = capture_diff(worktree=wt)
    assert any(f.startswith('"') for f in d.files), "git no longer quotes: the case is moot"

    r = _gate(config, d, protected_files=("data/a.zip", "data/gone.zip", "data/données.zip"))
    detail = next(f.detail for f in r.failures if f.check == "protected_files")
    assert all(p in detail for p in ("data/a.zip", "data/gone.zip", "data/données.zip")), detail
    assert "denylist_paths" in _failed(r), "an accented name passed the denylist"


# Checks that files outside the ticket's declared files give a ticket_scope finding
# without failing the gate, and outside_declared lists them.
def test_files_outside_the_tickets_lists_are_shown_not_refused(config, diff):
    d = Diff(patch="p", files=("src/paginate.py", "tests/test_paginate.py"), lines_changed=4)
    r = _gate(config, d, declared_files=("src/paginate.py",))
    scope = [f for f in r.findings if f.check == "ticket_scope"]
    assert r.passed and len(scope) == 1 and "tests/test_paginate.py" in scope[0].detail
    assert not [f for f in _gate(config, d, declared_files=d.files).findings
                if f.check == "ticket_scope"]
    assert outside_declared(("src/x/y.py", "a.py"), ("src/x",)) == ("a.py",)


# Provides a committed project with a buggy src/paginate.py and a data/input.zip.
@pytest.fixture
def project(tmp_path) -> Path:
    r = tmp_path / "project"
    (r / "src").mkdir(parents=True)
    (r / "data").mkdir()
    (r / "src" / "paginate.py").write_text("def last_page(n, per):\n    return (n // per) - 1\n")
    (r / "data" / "input.zip").write_bytes(b"PK\x03\x04original")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    _git(r, "config", "user.email", "t@t"); _git(r, "config", "user.name", "t")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "init")
    return r


# Checks through run_ticket over real worktrees that a candidate that edits, deletes
# or renames the ticket's protected input fails protected_files at the gate, and an
# untouched one passes.
@pytest.mark.parametrize("touch", ["edit", "delete", "rename", "none"])
def test_a_run_whose_candidate_changes_a_protected_input_is_refused(project, tmp_path, config, touch):
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog
    from harness.runtime.git_ops import create_worktree, opaque_branch_name
    from tests.support.probes import capture_diff
    from tests.support.reviews import substantive

    cfg = config.model_copy(update={"repo_path": project, "worktree_root": tmp_path / "wt"})
    ticket = Ticket(id="T-1", problem="Fix the off-by-one in the paginator.",
                    expected_files=("src/paginate.py",), protected_files=("data/input.zip",),
                    definition_of_done="last_page returns the final page index.")

    # Stand-in build: fixes the paginator in a real worktree and edits, deletes,
    # renames or leaves the protected input.
    async def build(t, approach, round_no, instructions, chain=None):
        branch = opaque_branch_name(f"run-p-r{round_no}", approach.id)
        wt = create_worktree(repo=project, root=tmp_path / "wt", branch=branch)
        (wt.path / "src" / "paginate.py").write_text(
            "def last_page(n, per):\n    return -(-n // per) - 1\n")
        z = wt.path / "data" / "input.zip"
        if touch == "edit":
            z.write_bytes(b"PK\x03\x04rewritten")
        elif touch == "delete":
            z.unlink()
        elif touch == "rename":
            z.rename(wt.path / "data" / "input-old.zip")
        return BuildResult(builder_id=f"builder-{approach.id}", approach_id=approach.id,
                           branch=branch, model=cfg.builders[0].llm.model, family="openai",
                           diff=capture_diff(worktree=wt),
                           test_results=SuiteResults(passed=True, command="pytest", summary="ok"),
                           worktree_path=str(wt.path))

    # Stand-in review: a substantive pass on the presented diff.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet),
                             model=spec.model, family="x", presented_sha256=packet.diff.sha256)

    # Stand-in synthesizer selecting the first build.
    async def synthesize(t, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(builds[0].branch,),
                                 rationale="best")

    # Stand-in escalation returning a text naming the reason.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A0", summary="s", tradeoffs="t")], config=cfg,
        stages=Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                      snapshot_for=lambda c, slot, *_: tmp_path / f"snap-{c}-{slot}"),
        audit=AuditLog(tmp_path / "runs", "run-p"), human_approved=True))
    if touch == "none":
        # The gate passed; the criteria are the stub reviewers' accounts only.
        assert outcome.status == GATE_PASSED and outcome.gate.passed, outcome.gate
    else:
        assert outcome.status not in ("ready_for_pr", GATE_PASSED)
        assert outcome.gate is not None and "protected_files" in _failed(outcome.gate)


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------

# Returns a BuildResult for `diff` whose suite results are `suite`.
def _build(diff, **suite) -> BuildResult:
    return BuildResult(builder_id="builder-a", approach_id="A1", branch="b", model="m",
                       family="f", diff=diff, worktree_path="/nowhere",
                       test_results=SuiteResults(command="pytest", summary="", **suite))


# Checks that the tests check passes only for a suite that ran and passed (not one
# that collected nothing, could not start, or failed), and the gate follows it.
@pytest.mark.parametrize("suite, ok", [
    ({"passed": True}, True),
    ({"passed": True, "collected_nothing": True}, False),   # exit 0, ran nothing
    ({"passed": False, "collected_nothing": True}, False),  # pytest's exit 5
    ({"passed": False, "runner_error": "command not found"}, False),
    ({"passed": False, "failing_tests": ("t::x",)}, False),
])
def test_the_tests_check_needs_a_suite_that_ran_and_passed(config, diff, suite, ok):
    from harness.pipeline import automated_checks

    checks = automated_checks(_build(diff, **suite), config.gate)
    assert checks["tests"] is ok
    r = _gate(config, diff, check_results={**OK, "tests": checks["tests"]})
    assert ("required_check:tests" in _failed(r)) is (not ok)


# The suite a real CAD Builder's test gave in Haskap's tests: pytest stopped collecting because
# the test imports the CAD library (it runs only in Haskap's CAD runtime). Synthetic, of the
# same shape.
CAD_IMPORT_STOP = (
    "==================================== ERRORS ====================================\n"
    "_ ERROR collecting cad/test_model.py _\n"
    "ImportError while importing test module '/w/cad/test_model.py'.\n"
    "cad/model.py:4: in <module>\n    from build123d import Box\n"
    "E   ModuleNotFoundError: No module named 'build123d'\n"
    "=========================== short test summary info ============================\n"
    "ERROR cad/test_model.py\n"
    "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n")


# A CAD candidate whose tests can only fail importing the CAD library does not fail the tests
# check when no criterion is shown by tests (Haskap's CAD check refuses such tests and measures
# the model): not applicable, said why. When a criterion is shown by tests, the builder is told
# to add tests that do not import it. Any other failure of the same suite stands.
def test_tests_that_cannot_import_the_cad_library_do_not_block_a_cad_candidate(config, diff):
    from harness.models import CriterionCheck, Ticket
    from harness.pipeline import automated_checks

    ticket = Ticket(id="T-1", problem="A bracket.", definition_of_done="As the criteria say.",
                    acceptance_criteria=("The bracket has 2 holes of diameter 4.5 mm.",
                                         "The bracket forms a Z."),
                    criteria_checks=(CriterionCheck(id="AC1", verify_by="cad_check"),
                                     CriterionCheck(id="AC2", verify_by="records:cad_review")))
    stopped = {"passed": False, "runner_error": "the suite was interrupted", "exit_code": 2,
               "output": CAD_IMPORT_STOP, "failing_tests": ("cad/test_model.py",)}
    checks = automated_checks(_build(diff, **stopped), config.gate, ticket=ticket)
    assert checks["tests"] is True
    said = checks["_details"]["tests"]
    assert said.startswith("not applicable: the candidate's tests") and "CAD library" in said
    by_tests = ticket.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC1", verify_by="tests"),
        CriterionCheck(id="AC2", verify_by="records:cad_review"))})
    checks = automated_checks(_build(diff, **stopped), config.gate, ticket=by_tests)
    assert checks["tests"] is False and "AC1 is to be shown by tests" in checks["_details"]["tests"]
    other = {**stopped, "output": CAD_IMPORT_STOP.replace("build123d", "requests")}
    assert automated_checks(_build(diff, **other), config.gate, ticket=ticket)["tests"] is False


# Checks that a required check missing from the results fails the gate.
def test_a_required_check_with_no_result_is_refused(config, diff):
    r = _gate(config, diff, check_results={k: v for k, v in OK.items() if k != "tests"},
              also_required=("tests",))
    assert "required_check:tests" in _failed(r)


# Checks that an unverified efficacy outcome fails the efficacy check with a reason
# and a verified one passes.
def test_a_test_that_does_not_catch_the_bug_fails_efficacy(config, diff):
    from harness.pipeline import efficacy_check_result

    b = _build(diff, passed=True).model_copy(update={"efficacy_outcome": "unverified"})
    ok, why = efficacy_check_result(b, config.gate)
    assert ok is False and why
    v = _build(diff, passed=True).model_copy(update={"efficacy_outcome": "verified"})
    assert efficacy_check_result(v, config.gate)[0] is True


# Checks that post-run validation reports gate-rule-not-evaluated when a ticket
# protects inputs and the gate recorded no protected_files finding, and not otherwise.
def test_postrun_requires_the_protected_check_when_the_ticket_declared_protected_inputs(config, diff):
    from harness.decide.postrun import check_limits_evaluated

    findings = [f.model_dump() for f in _gate(config, diff).findings]
    plan = {"event": "plan", "tickets": [{"id": "T-1", "protected_files": ["data/a.zip"]}]}
    missing = check_limits_evaluated(config, [plan, {"event": "gate", "findings": findings}])
    assert [v.invariant for v in missing] == ["gate-rule-not-evaluated"]
    assert "protected_files" in missing[0].detail
    with_check = [f.model_dump() for f in _gate(config, diff, protected_files=("data/a.zip",)).findings]
    assert check_limits_evaluated(config, [plan, {"event": "gate", "findings": with_check}]) == []
    unprotected = {"event": "plan", "tickets": [{"id": "T-1"}]}
    assert check_limits_evaluated(config, [unprotected, {"event": "gate", "findings": findings}]) == []
