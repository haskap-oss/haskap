# tests/review_gate/test_evidence_exit_codes.py
# Purpose: Checks what a re-run's exit code may say about a witness
#   (harness.decide.evidence): 0 and 1 are complete runs whose JUnit report is read;
#   every other code, a timeout, an exec failure or a refusal is inconclusive whatever
#   the report holds.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real subprocesses produce the codes the system can be made to produce (0, 1, 4, 5,
# a timeout). Codes a pytest call cannot be asked for (2, 3, 137, 139 and others) go
# through classify_rerun with a report that shows a failing witness, so the exit code
# is shown to outrank the report.

from __future__ import annotations

import sys

import pytest

from harness.decide.evidence import Evidence, classify_rerun, rerun

FAILING = "def test_claim():\n    assert 1 == 2\n"
PASSING = "def test_claim():\n    assert 1 == 1\n"
NO_TESTS = "x = 1\n"
PYTEST = f"{sys.executable} -m pytest -q"


# Provides a clean snapshot directory with src/stats.py, as verify_evidence builds
# one for a re-run.
@pytest.fixture
def snapshot(tmp_path):
    d = tmp_path / "candidate-a-rerun-security_reviewer"
    (d / "src").mkdir(parents=True)
    (d / "src" / "stats.py").write_text("def median(v):\n    return sorted(v)[len(v)//2]\n")
    return d


# Returns Evidence running `command` on a witness at `path` with `source`.
def _evidence(command: str, source: str = FAILING, path: str = "review_test.py"):
    return Evidence(
        claim="the candidate is broken",
        test_path=path,
        command=command,
        observed="1 failed",
        test_source=source,
    )


# Writes a JUnit report whose only case, the witness, failed. Returns: its path.
def _report_with_failing_witness(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="1" failures="1"><testcase '
        'classname="review_test" name="test_claim" file="review_test.py">'
        '<failure message="assert 1 == 2"/></testcase></testsuite></testsuites>'
    )
    return path


# ------------------------------------------------- the suite ran and failed

# Checks that a real failing witness (exit 1) reproduces and the report names it.
def test_a_failing_test_reproduces(snapshot):
    result = rerun(
        evidence=_evidence(f"{PYTEST} review_test.py", FAILING),
        clean_snapshot=snapshot, timeout=120,
    )
    assert result.outcome == "reproduced"
    assert result.exit_code == 1
    assert result.witness_ran and result.witness_failed == 1
    assert "fail against this candidate" in result.reason


# --------------------------------------------- the suite ran and passed

# Checks that a real passing witness (exit 0) is recorded as witness_passed with a
# reason.
def test_a_passing_test_is_witness_passed(snapshot):
    result = rerun(
        evidence=_evidence(f"{PYTEST} review_test.py", PASSING),
        clean_snapshot=snapshot, timeout=120,
    )
    assert result.outcome == "witness_passed"
    assert result.exit_code == 0
    assert result.witness_ran and result.witness_passed == 1
    assert result.reason


# ------------------------------------------------- the runner did not complete

# Checks that real usage-error (4) and no-tests (5) runs are inconclusive, the witness
# not run, and the reason says the run did not complete and why.
@pytest.mark.parametrize(
    ("command", "source", "expected_code", "expected_phrase"),
    [
        (f"{PYTEST} --bogus-flag review_test.py", FAILING, 4, "malformed"),
        (f"{PYTEST} review_test.py", NO_TESTS, 5, "collected no tests"),
    ],
)
def test_a_run_that_did_not_complete_is_inconclusive(
    snapshot, command, source, expected_code, expected_phrase
):
    result = rerun(
        evidence=_evidence(command, source), clean_snapshot=snapshot, timeout=120
    )
    assert result.exit_code == expected_code, (
        f"expected the OS to produce {expected_code}, got {result.exit_code}"
    )
    assert result.outcome == "inconclusive"
    assert not result.witness_ran
    assert "did not complete" in result.reason
    assert expected_phrase in result.reason


# Checks that any exit code other than 0 or 1 (interrupted, internal error, signals
# such as 137 SIGKILL and 139 segfault) makes the result inconclusive even when the
# report shows the witness failing.
@pytest.mark.parametrize("code", [2, 3, 6, 42, 99, 126, 127, 137, 139, -9, -11])
def test_an_incomplete_exit_outranks_a_report_that_shows_a_failing_witness(tmp_path, code):
    result = classify_rerun(
        exit_code=code, output="", report_path=_report_with_failing_witness(tmp_path),
        witness="review_test.py",
    )
    assert result.outcome == "inconclusive", (
        f"exit {code} must not admit a block; the report cannot be trusted "
        "after an incomplete run")
    assert result.exit_code == code
    assert not result.witness_ran


# Checks that a reproduced failure (exit 1) and an incomplete run (exit 2) get
# different outcomes and reasons; only the latter says it did not complete.
def test_ran_and_failed_is_distinguishable_from_never_ran(snapshot, tmp_path):
    failed = rerun(
        evidence=_evidence(f"{PYTEST} review_test.py", FAILING),
        clean_snapshot=snapshot, timeout=120,
    )
    never_ran = classify_rerun(
        exit_code=2, output="", report_path=_report_with_failing_witness(tmp_path),
        witness="review_test.py",
    )
    assert failed.exit_code == 1 and never_ran.exit_code == 2
    assert failed.outcome == "reproduced" and never_ran.outcome == "inconclusive"
    assert failed.reason != never_ran.reason
    assert "did not complete" in never_ran.reason
    assert "did not complete" not in failed.reason


# Checks that a witness stopped by the timeout is inconclusive with no exit code.
def test_a_timeout_is_inconclusive(snapshot):
    result = rerun(
        evidence=_evidence(f"{PYTEST} review_test.py",
                           "import time\n\ndef test_claim():\n    time.sleep(30)\n"),
        clean_snapshot=snapshot, timeout=2,
    )
    assert result.outcome == "inconclusive"
    assert "timed out" in result.reason
    assert result.exit_code is None


# Checks that the witness source is placed in the snapshot for the run (it ran and
# failed) and removed afterwards.
def test_the_evidence_is_actually_written_into_the_snapshot(snapshot):
    result = rerun(
        evidence=_evidence(f"{PYTEST} review_test.py", FAILING),
        clean_snapshot=snapshot, timeout=120,
    )
    assert result.ran and result.witness_failed >= 1, result.reason
    # And taken out again: the snapshot is the candidate's for the next re-run.
    assert not (snapshot / "review_test.py").exists()


# ----------------------------------------------------- the shared definition

# Checks that the efficacy check uses the same exit-code sets as
# harness.decide.exit_codes, not copies.
def test_both_deterministic_checks_share_one_definition():
    from harness.decide import (
        efficacy,
        evidence,  # noqa: F401
    )
    from harness.decide.exit_codes import CANNOT_RUN_CODES, GENUINE_FAILURE_CODES

    assert efficacy._GENUINE_FAILURE_CODES is GENUINE_FAILURE_CODES
    assert efficacy._CANNOT_RUN_CODES is CANNOT_RUN_CODES


# Checks that only exit code 1 counts as a genuine test failure.
def test_the_allowlist_is_an_allowlist_not_a_denylist():
    from harness.decide.exit_codes import GENUINE_FAILURE_CODES

    assert GENUINE_FAILURE_CODES == frozenset({1})
    # Codes nobody has characterised, 137 (SIGKILL) and 139 (segfault) among
    # them, are never read as a test failure.
    assert not {0, 2, 5, 6, 99, 126, 137, 139, 255} & GENUINE_FAILURE_CODES


# ---------------------------------------------------- refusals and exec failure

# Checks that a runner that cannot be executed (FileNotFoundError) is recorded as
# inconclusive with no exit code instead of raising.
def test_a_missing_runner_is_inconclusive_with_no_exit_code(snapshot, monkeypatch):
    from harness.runtime import untrusted

    # Stand-in for untrusted.run that fails to execute the runner.
    def boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "pytest")

    monkeypatch.setattr(untrusted, "run", boom)
    result = rerun(
        evidence=_evidence("pytest review_test.py"),
        clean_snapshot=snapshot, timeout=30,
    )
    assert result.outcome == "inconclusive"
    assert result.exit_code is None, "an exec failure must not carry an exit code"
    assert result.reason and not result.witness_ran


# Checks that a refused command is inconclusive with no exit code and says refused.
def test_a_refused_command_never_reads_as_a_passing_suite(snapshot):
    result = rerun(evidence=_evidence("cat review_test.py"),
                   clean_snapshot=snapshot, timeout=30)
    assert result.outcome == "inconclusive"
    assert result.exit_code is None
    assert "refused" in result.reason
