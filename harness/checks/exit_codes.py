# harness/checks/exit_codes.py
# Purpose: Defines what a test command's exit code (and its own "ran nothing" output) means: failed, cannot run, or collected nothing.
# Used by: harness.decide.efficacy, harness.record.taken_up, harness.runtime.testing.
#   Also harness.checks.efficacy.
#   Moved from harness.decide.exit_codes, kept there as a re-export of this module for the old
#   system until it is deleted.
# The revert-and-rerun efficacy check asks whether the suite ran and failed or never ran;
# harness.runtime.testing and harness.record.taken_up ask the narrower questions answered by
# runner_error and collected_nothing. All take the answer from here, so it cannot drift.
# The direction matters: a process killed by the OOM killer (137) or a segfault (139) must
# not read as "the tests fail as claimed". Only codes in GENUINE_FAILURE_CODES count as a
# genuine failure; every other non-zero code is ambiguous and never treated as one.
# A separate module so the consumers do not depend on each other. Standard library only,
# no I/O; held to the harness.decide import rule.

from __future__ import annotations

from typing import Literal

# Exit codes that mean the suite ran and genuinely failed.
#
# An allowlist, not a denylist. An unrecognised code is ambiguous, and an
# ambiguous outcome must not admit a block or verify a candidate: that is the
# fail-closed direction.
#
# pytest returns 1 for test failures, as do unittest, jest, rspec and `go test`.
# Add a code here only with the runner that needs it named:
#   - (none yet beyond 1; `cargo test` returns 101, so a Rust repository under
#     maintenance would need 101 added and this comment extended.)
GENUINE_FAILURE_CODES: frozenset[int] = frozenset({1})

# Non-zero exits that mean the command never ran, with what each one indicates.
# pytest: 2 interrupted, 3 internal error, 4 usage error, 5 nothing collected.
# Shells use 126 for not-executable and 127 for not-found.
CANNOT_RUN_CODES: dict[int, str] = {
    2: "the suite was interrupted",
    3: "the test runner hit an internal error",
    4: "the test command is malformed (usage error)",
    5: "the suite collected no tests",
    126: "the command is not executable",
    127: "the command was not found",
}

Outcome = Literal["passed", "failed", "cannot_run"]


# Runners that say, in their own words, that they ran nothing. Exit codes do
# not settle this: pytest exits 5, but unittest, `go test` and `cargo test` all
# exit 0 having run no test at all, which is indistinguishable from a green
# suite by code alone.
#
# What this detects, by runner:
#   pytest      exit 5, and "no tests ran" / "collected 0 items"
#   unittest    "Ran 0 tests"
#   go test     "no test files" / "no tests to run"
#   cargo test  "running 0 tests"
#   jest        "No tests found"
#   rspec       "0 examples"
#
# What it does not detect: a runner that exits 0 and prints nothing
# recognisable, and any runner absent from this list. Both are read as a suite
# that ran, which is the conservative direction: the exemption this feeds
# makes a run weaker, so an unrecognised runner must not be granted it.
_RAN_NOTHING = (
    "no tests ran",
    "collected 0 items",
    "ran 0 tests",
    "no test files",
    "no tests to run",
    "running 0 tests",
    "no tests found",
    "0 examples",
    "\u2139 tests 0\n",     # node --test's summary: "ℹ tests 0"
)
# pytest's own code for it. Kept beside the text patterns rather than inside
# CANNOT_RUN_CODES' meaning, because "collected nothing" is a fact about the
# repository and the others are facts about the run.
NOTHING_COLLECTED_CODE = 5

# Codes that say the runner never got as far as collecting. An explicit error
# exit outranks anything in the text, because these runners print "no tests
# ran" *while* reporting the error: `pytest -q tests/` on a path that does not
# exist exits 4 and says "no tests ran in 0.00s" and "ERROR: file or directory
# not found". Matching the phrase alone would read that as an empty repository
# and exempt efficacy for every candidate of the run.
#
# Deliberately excludes 1: jest reports "No tests found" with exit 1, so
# treating 1 as an error would stop detecting the case this exists for. Also
# excludes 5, which is pytest saying precisely that it collected nothing.
RUNNER_ERROR_CODES: frozenset[int] = frozenset({2, 3, 4, 126, 127})


# Says why an exit code means the runner failed rather than ran: did the command get far
#   enough for its output to describe a repository at all.
# Inputs: code is the exit status; a negative code is a signal.
# Returns: The reason for a signal or a RUNNER_ERROR_CODES code, else None. With `command`,
#   exit 127 names the program ("npm is not installed on this computer, or not on the run's
#   PATH"): the first word of the command after any VAR=value.
def runner_error(code: int, command: str = "") -> str | None:
    if code < 0:
        return f"the command was killed by signal {-code}"
    if code == 127 and command:
        import shlex

        try:
            words = [w for w in shlex.split(command) if "=" not in w.split("/")[0]]
        except ValueError:
            words = []
        if words:
            return (f"{words[0].rsplit('/', 1)[-1]} is not installed on this computer, "
                    "or not on the run's PATH")
    if code in RUNNER_ERROR_CODES:
        return CANNOT_RUN_CODES[code]
    return None


# Decides whether a test run collected no tests at all (what the efficacy exemption turns
#   on: a repository with no suite has nothing for revert-and-rerun to measure). Rules in
#   order: an explicit runner error is never an empty collection (a wrong path is a
#   configuration error the operator must see); pytest's exit 5 is believed; otherwise the
#   runner's own words (_RAN_NOTHING: unittest, go test, cargo test, jest, rspec,
#   node --test). Anything else counts as having run, because the exemption weakens a run
#   and "could not tell" must keep efficacy applied.
# Returns: True when no tests were collected.
def collected_nothing(code: int, output: str) -> bool:
    if runner_error(code) is not None:
        return False
    if code == NOTHING_COLLECTED_CODE:
        return True
    haystack = output.lower()
    return any(phrase in haystack for phrase in _RAN_NOTHING)
