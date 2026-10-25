# tests/execution/test_no_suite_at_base.py
# Purpose: Checks the efficacy exemption for a base commit with no test suite: detecting an empty
#   collection, the gate's verdict and reasons, the record and run list, and the preflight warning.
# Used by: pytest (scripts/run_tests.py collects it).
# Revert-and-rerun asks "does this test fail without this fix?". Against a base with no
# suite there is no prior suite it could have been failing in, so the question has no
# subject. Like the greenfield exemption, the efficacy check is waived, here keyed on the
# base commit having no suite.

from __future__ import annotations

import sys

import pytest

from harness.decide.exit_codes import collected_nothing
from harness.models import BuildResult, Diff, SuiteResults
from harness.pipeline import automated_checks, efficacy_check_result


# Builds a passing BuildResult on fixed defaults, with `kw` overriding fields.
def _build(**kw) -> BuildResult:
    return BuildResult(**{
        "builder_id": "b", "approach_id": "A1", "branch": "harness/run/x",
        "model": "m", "family": "f", "worktree_path": "/tmp/x",
        "diff": Diff(patch="p", files=("src/a.py",), lines_changed=2),
        "test_results": SuiteResults(passed=True, command="pytest -q",
                                     summary="3 passed"),
        **kw})


# ------------------------------------------------------- detecting an empty run

# Each runner's "ran nothing" output is recognised as an empty collection, whatever its exit
# code: unittest, go and cargo exit 0, and jest's "No tests found" exits 1.
@pytest.mark.parametrize("code,output", [
    (5, "no tests ran in 0.01s"),                 # pytest
    (0, "Ran 0 tests in 0.000s\n\nOK"),           # unittest
    (0, "?   example/pkg  [no test files]"),      # go test
    (0, "running 0 tests\n\ntest result: ok."),   # cargo test
    (1, "No tests found, exiting with code 1"),   # jest
    (0, "0 examples, 0 failures"),                # rspec
])
def test_a_runner_saying_it_ran_nothing_is_recognised(code, output):
    assert collected_nothing(code, output) is True


# Output of a suite that ran, or of a command that was not found, is never read as empty, since
# the answer feeds an exemption that weakens the run.
@pytest.mark.parametrize("code,output", [
    (0, "3 passed in 0.01s"),
    (1, "1 failed, 2 passed in 0.02s"),
    (0, "ok  example/pkg  0.004s"),
    (127, "pytest: command not found"),
    (0, "Ran 12 tests in 0.100s"),
])
def test_a_suite_that_ran_is_never_read_as_empty(code, output):
    assert collected_nothing(code, output) is False


# ------------------------------------------------------------- the exemption

# could_not_run on a base with no suite passes the efficacy check, and the reason says so.
def test_a_base_with_no_suite_exempts_the_efficacy_check(config):
    ok, why = efficacy_check_result(
        _build(efficacy_outcome="could_not_run", base_has_no_suite=True),
        config.gate)
    assert ok is True
    assert "no test suite" in why


# could_not_run on a base that has a suite is a harness fault and fails the efficacy check.
def test_a_base_with_a_suite_is_not_exempt(config):
    ok, why = efficacy_check_result(
        _build(efficacy_outcome="could_not_run", base_has_no_suite=False),
        config.gate)
    assert ok is False
    assert "could not" in why


# The exemption does not cover `unverified`, which is a statement about the candidate.
def test_the_exemption_does_not_excuse_an_unverified_candidate(config):
    ok, _ = efficacy_check_result(
        _build(efficacy_outcome="unverified", base_has_no_suite=True),
        config.gate)
    assert ok is False


# A verified candidate passes on its own evidence, with a reason other than the exemption's.
def test_a_verified_candidate_needs_no_exemption(config):
    ok, why = efficacy_check_result(
        _build(efficacy_outcome="verified", base_has_no_suite=True), config.gate)
    assert ok is True
    # Passed on its own evidence, not on the no-suite exemption's.
    _, exempt_why = efficacy_check_result(
        _build(efficacy_outcome="could_not_run", base_has_no_suite=True), config.gate)
    assert why != exempt_why


# ------------------------------------------- what the gate and the row say

# The gate's required_check:efficacy finding carries the efficacy reason, not just
# "efficacy: failed".
def test_the_gate_finding_says_why_a_check_failed(config):
    from harness.decide.gate import evaluate
    from harness.models import ConsensusOutcome

    gate = config.gate.model_copy(update={
        "required_checks": ("tests", "secrets_scan", "efficacy")})
    build = _build(efficacy_outcome="could_not_run")
    checks = automated_checks(build, gate)
    result = evaluate(
        diff=build.diff, outcome=ConsensusOutcome(
            branch=build.branch, verdicts=(), approved=True, blocking_roles=()),
        check_results={k: v for k, v in checks.items() if not k.startswith("_")},
        check_details=checks["_details"], human_approved=True, config=gate)
    [efficacy] = [f for f in result.findings if f.check == "required_check:efficacy"]
    assert not efficacy.passed
    assert efficacy_check_result(build, gate)[1] in efficacy.detail, efficacy.detail
    assert efficacy.detail != "efficacy: failed", "the finding gives no reason"


# A suite that collected nothing gets a different tests detail than a failing suite.
def test_an_empty_collection_is_not_reported_as_a_failing_suite(config):
    build = _build(test_results=SuiteResults(
        passed=False, command="pytest -q", summary="no tests ran",
        collected_nothing=True))
    detail = automated_checks(build, config.gate)["_details"]["tests"]
    failed = automated_checks(_build(test_results=SuiteResults(
        passed=False, command="pytest -q", summary="1 failed")), config.gate)["_details"]["tests"]
    assert detail != failed, detail


# An EfficacyExempted record shows in the run's view and in its run-list summary row.
def test_the_run_and_its_row_say_the_run_was_exempt(tmp_path):
    from harness.record import events
    from harness.ui import reader
    from tests.support import audit_fixture as af

    run = af.finished(tmp_path / "run-1", "awaiting_approval", events.EfficacyExempted(
        ticket_id="T-1", round=1, branch="harness/run/x", reason="no_suite_at_base",
        detail="the base has no test suite", already_failing=[], base_ref="0" * 40))
    view = reader.build_view(run)
    assert view.efficacy_exempt == "no_suite_at_base"
    assert reader.summary_of(view)["efficacy_exempt"] == "no_suite_at_base"


# The preflight suite probe warns about a repository with no tests, naming the command it ran
# and what the missing suite weakens (efficacy, reviewers).
def test_preflight_warns_before_a_run_is_paid_for(tmp_path, config):
    from harness.cli import _suite_probe

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    warning = _suite_probe(config.model_copy(update={
        "repo_path": tmp_path, "test_command": f"{sys.executable} -m pytest -q"}))
    assert warning is not None
    assert repr(f"{sys.executable} -m pytest -q") in warning, "names the command it ran"
    assert "efficacy" in warning and "reviewers" in warning


# The preflight suite probe says nothing about a repository that has a test.
def test_preflight_is_quiet_about_a_repository_that_has_one(tmp_path, config):
    (tmp_path / "test_x.py").write_text("def test_x():\n    assert True\n")
    assert _probe(tmp_path, config) is None


# Runs the preflight suite probe on `tmp_path` with `python -m pytest -q`.
# Returns: the warning text, or None.
def _probe(tmp_path, config):
    from harness.cli import _suite_probe

    return _suite_probe(config.model_copy(update={
        "repo_path": tmp_path, "test_command": f"{sys.executable} -m pytest -q"}))


# ------------------------------------------------- the fact reaches the gate

# Runs git in `cwd`, raising CalledProcessError on failure.
def _git(cwd, *args):
    import subprocess

    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Creates and commits a git repository with src/app.py, plus a passing test when `with_tests`.
# Returns: the repository path.
def _repo(tmp_path, with_tests: bool):
    import subprocess

    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "app.py").write_text("def total(items):\n    return 0\n")
    if with_tests:
        (r / "test_app.py").write_text(
            "from src.app import total\n\n"
            "def test_total():\n    assert total([]) == 0\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Runs one real build of `repo` in a real worktree through make_stages, with only the builder
# model call replaced by a stand-in that fixes `total` and adds a test.
# Returns: the BuildResult.
def _build_in(tmp_path, config, repo):
    import asyncio

    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.models import Approach, Ticket
    from harness.record.audit import AuditLog

    cfg = config.model_copy(update={
        "repo_path": repo, "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots", "runs_root": tmp_path / "runs",
        "test_command": f"{sys.executable} -m pytest -q"})

    # Stand-in agent with no condenser.
    class _Agent:
        condenser = None

    # Stand-in conversation holding the stand-in agent.
    class _Conversation:
        agent = _Agent()

    # Stand-in for run_traced_role: writes the fix and its test into the workspace.
    async def fake(**kwargs):
        ws = kwargs["workspace"]
        (ws / "src" / "app.py").write_text(
            "def total(items):\n    return sum(items)\n")
        (ws / "test_total.py").write_text(
            "from src.app import total\n\n"
            "def test_total():\n    assert total([1, 2]) == 3\n")
        return BuilderOut(implemented=True, what_changed="fixed"), _Conversation()

    original = sdk_stages.run_traced_role
    sdk_stages.run_traced_role = fake
    try:
        stages = sdk_stages.make_stages(
            config=cfg, config_path=tmp_path / "c.yaml", run_id="r",
            audit=AuditLog(tmp_path / "runs", "r"),
            approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
            ticket_id="T-1")
        return asyncio.run(stages.build(
            Ticket(id="T-1", problem="p", expected_files=("src/app.py",),
                   definition_of_done="d"),
            Approach(id="A0", summary="s", tradeoffs="t"), 1, ""))
    finally:
        sdk_stages.run_traced_role = original


# A real build on a base with no suite runs its baseline, collects nothing and records
# base_has_no_suite, so the efficacy check is exempt.
def test_a_build_on_a_base_with_no_suite_carries_the_fact(tmp_path, config):
    build = _build_in(tmp_path, config, _repo(tmp_path, with_tests=False))
    assert build.efficacy_outcome == "could_not_run"
    assert build.base_has_no_suite is True
    ok, _ = efficacy_check_result(build, config.gate)
    assert ok is True


# The same build on a base with one test is not exempt and is judged verified or unverified.
def test_a_build_on_a_base_with_a_suite_does_not(tmp_path, config):
    build = _build_in(tmp_path, config, _repo(tmp_path, with_tests=True))
    assert build.base_has_no_suite is False
    assert build.efficacy_outcome in ("verified", "unverified")


# cmd_preflight in harness/cli.py calls _suite_probe (checked on the source's AST).
def test_preflight_runs_the_probe():
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "harness/cli.py").read_text()
    tree = ast.parse(src)
    [preflight] = [n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "cmd_preflight"]
    called = {getattr(c.func, "id", "") for c in ast.walk(preflight)
              if isinstance(c, ast.Call)}
    assert "_suite_probe" in called, "preflight never asks whether there is a suite"


# ------------------------------- an error is not an empty collection

# An error exit (or a signal death) is not an empty collection even when the output contains
# a "no tests" phrase.
@pytest.mark.parametrize("code,output", [
    (4, "no tests ran in 0.01s\nERROR: file or directory not found: tests/"),
    (2, "no tests ran\nKeyboardInterrupt"),
    (3, "INTERNALERROR> no tests ran"),
    (127, "pytest: command not found\nno tests ran"),
    (126, "permission denied\nno tests ran"),
    # subprocess reports a signal death as a negative code; -9 (137 in a shell) is
    # what the OOM killer leaves.
    (-9, "no tests ran"),
    (-11, "collected 0 items"),
])
def test_an_explicit_error_exit_outranks_the_phrase(code, output):
    assert collected_nothing(code, output) is False


# Output with neither a known exit code nor a known phrase is read as having run, so
# efficacy still applies.
def test_an_unrecognised_runner_is_read_as_having_run():
    assert collected_nothing(0, "42 examples, 0 failures, done in 3s") is False
    assert collected_nothing(7, "something nobody has characterised") is False


# Preflight reports a test command that errors differently from a repository with no tests,
# and names the command.
def test_preflight_says_a_broken_command_is_not_a_missing_suite(tmp_path, config):
    from harness.cli import _suite_probe

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    warning = _suite_probe(config.model_copy(update={
        "repo_path": tmp_path,
        "test_command": f"{sys.executable} -m pytest -q no_such_directory/"}))
    assert warning is not None
    assert "no_such_directory/" in warning, "names the command that did not run"
    no_suite = _suite_probe(config.model_copy(update={
        "repo_path": tmp_path, "test_command": f"{sys.executable} -m pytest -q"}))
    assert no_suite is not None
    assert warning.splitlines()[0] != no_suite.splitlines()[0], (
        "a configuration error was reported as a property of the repository")
