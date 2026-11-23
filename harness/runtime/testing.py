# harness/runtime/testing.py
# Purpose: Runs the target project's test suite in a worktree, confined, with one rerun of a red result.
# Used by: harness.agents.sdk_stages, harness.cli.
# Runs the project's test suite against a worktree, confined as untrusted.TESTS.
# Flaky-test policy: a red result is rerun once; a green rerun is recorded as
# flaky_suspected and reran_after_failure, because "it passed the second time" is a claim
# about the tests, not the diff. A green result is not rerun (rerunning greens only turns a
# flaky green into a random red; review of the added tests is the defence against a green
# that proves nothing). A runner error (including a timeout) and an empty collection are not
# rerun either.

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from harness.checks.exit_codes import collected_nothing, runner_error
from harness.models import SuiteResults
from harness.runtime import run_python, untrusted

# The lines pytest's short summary prints for each failing or erroring test,
# with or without the trailing " - <reason>". `-q` still prints them; `-rN`
# would suppress them, and a target configured that way records no ids.
_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+?)(?:\s+-\s.*)?$", re.MULTILINE)

# How much of the runner's output the summary keeps. Parsing happens on the
# whole output first, so a suite with more failures than this loses nothing.
SUMMARY_LINES = 25


# Returns the test ids that FAILED/ERROR summary lines in the output name, in first-seen order, each once.
def failing_test_ids(output: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for m in _FAILED_LINE.finditer(output):
        seen.setdefault(m.group(1), None)
    return tuple(seen)


# One run of the command: what _run_once returns.
@dataclass(frozen=True)
class _Ran:
    passed: bool
    summary: str
    failing: tuple[str, ...]
    empty: bool
    error: str
    exit_code: int | None = None
    output: str = ""

    # Returns: the counts the runner's own closing summary reported (check_provenance).
    @property
    def counts(self) -> dict:
        from harness.record.check_provenance import counts_from_output

        return counts_from_output(self.output)


# Runs the command once, confined as untrusted.TESTS in cwd.
# Returns: a _Ran: passed, last SUMMARY_LINES lines of stdout+stderr, failing test ids from the
# whole output, collected nothing, runner error reason or "", the exit status and the whole
# output bounded (check_provenance.LOG_CHARS). A timeout returns a failed run whose runner
# error is the timeout reason and whose exit status is None, not an exception.
# Errors: ValueError, ConfinementRefused and ProtectionUnavailable through untrusted.run.
# Side effects: Starts the target's test command (and everything it starts) as a confined process.
def _run_once(command: str, cwd: Path, timeout: int) -> _Ran:
    from harness.checks.runner_end import bounded
    from harness.record.check_provenance import LOG_CHARS

    try:
        # The target's (and the candidate's) code: confined, writing only the worktree
        # and a scratch folder. A red suite is data, not an error.
        proc = untrusted.run(run_python.for_test_command(command), kind=untrusted.TESTS,
                             cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        said = "".join(x if isinstance(x, str) else (x or b"").decode("utf-8", "replace")
                       for x in (exc.stdout, exc.stderr))
        return _Ran(False, f"test command timed out after {timeout}s", (), False,
                    f"the suite did not finish within {timeout}s",
                    output=bounded(said, LOG_CHARS)[0])
    full = proc.stdout + proc.stderr
    tail = full.strip().splitlines()[-SUMMARY_LINES:]
    return _Ran(proc.returncode == 0, "\n".join(tail), failing_test_ids(full),
                collected_nothing(proc.returncode, full), runner_error(proc.returncode, command) or "",
                exit_code=proc.returncode, output=bounded(full, LOG_CHARS)[0])


# Runs the suite in cwd and applies the flaky-test policy of this module.
# Returns: SuiteResults, with the deciding run's exit status, counts and output and the
# number of runs (attempts). Green first time: passed, not rerun. Runner error or timeout:
# failed with runner_error, not rerun. Empty collection: failed with collected_nothing, not
# rerun. Red: rerun once; a green rerun is passed with flaky_suspected, reran_after_failure,
# both outputs in the summary and the first run's failing ids; a red rerun is failed with the
# rerun's output and failing ids.
# Errors: Through untrusted.run (ValueError, ConfinementRefused, ProtectionUnavailable).
# Side effects: Runs the confined test command once or twice.
def run_tests(
    *, command: str, cwd: Path, timeout: int = 1800
) -> SuiteResults:
    first = _run_once(command, cwd, timeout)
    ran = {"exit_code": first.exit_code, "counts": first.counts, "output": first.output}
    if first.passed:
        return SuiteResults(passed=True, command=command, summary=first.summary,
                            collected_nothing=first.empty, **ran)
    if first.error:
        # The runner never ran. Not a failing suite and not an empty one.
        return SuiteResults(passed=False, command=command, summary=first.summary,
                            runner_error=first.error, **ran)
    if first.empty:
        # Nothing ran, so nothing failed. Rerunning an empty collection twice
        # to "absorb a flake" is two runs of nothing.
        return SuiteResults(passed=False, command=command, summary=first.summary,
                            collected_nothing=True, **ran)

    again = _run_once(command, cwd, timeout)
    ran = {"exit_code": again.exit_code, "counts": again.counts, "attempts": 2,
           "output": f"{first.output}\n---\nRerun:\n{again.output}"}
    if again.passed:
        return SuiteResults(
            passed=True,
            command=command,
            summary=(
                "FLAKY: failed then passed on rerun. First failure:\n"
                f"{first.summary}\n---\nRerun:\n{again.summary}"
            ),
            reran_after_failure=True,
            flaky_suspected=True,
            # What failed the first time: the rerun passed, so it names nothing.
            failing_tests=first.failing,
            **ran,
        )
    return SuiteResults(
        passed=False, command=command, summary=again.summary,
        reran_after_failure=True, failing_tests=again.failing,
        collected_nothing=again.empty, **ran,
    )
