# harness/checks/runner_end.py
# Purpose: Classifies how a test runner's process ended (failed, collection error, signal, timeout, ...) from its exit status and output.
# Used by: harness.runtime.testing.
# pytest's exit 2 alone cannot tell a module that failed to import from a Ctrl-C, and other
# exit codes are as ambiguous. `diagnose` names the way the runner ended (a RunnerEnd) with
# one line saying why: tests_failed / tests_passed (exit 1 / 0); collection_error (the
# output says "error(s) during collection", "ERROR collecting" or "ImportError while loading
# conftest"; checked before the exit code); interrupted (exit 2 for any other reason, or an
# exit code not listed); internal_error (3); usage_error (4); no_tests (5); timeout (the
# harness stopped it); signal (a negative status, or 128+N for a known signal);
# startup_failure (126/127, or a non-zero exit without pytest's summary line and with a
# startup error in the output); refused (never launched). Classification only: the evidence
# outcome is decided by harness.decide.evidence.classify_rerun from the report, and nothing
# here can make a run reproduce. Standard library only, no I/O.

from __future__ import annotations

import re
from typing import Literal

RunnerEnd = Literal[
    "tests_failed", "tests_passed", "collection_error", "interrupted", "timeout",
    "signal", "startup_failure", "usage_error", "internal_error", "no_tests", "refused",
]

# What the reason line says for each, before the cause.
SAYS: dict[str, str] = {
    "tests_failed": "the tests ran and at least one failed",
    "tests_passed": "the tests ran and passed",
    "collection_error": "the witness could not be collected",
    "interrupted": "the run was interrupted",
    "timeout": "the run timed out",
    "signal": "the runner was killed by a signal",
    "startup_failure": "the test runner could not start",
    "usage_error": "the test command is malformed (usage error)",
    "internal_error": "pytest hit an internal error",
    "no_tests": "the suite collected no tests",
    "refused": "the command was not run",
}

_STARTUP = (
    re.compile(r"No module named pytest\b"),
    re.compile(r"^confine: could not run ", re.MULTILINE),
    re.compile(r"Fatal Python error"),
    re.compile(r"error while loading shared libraries"),
    re.compile(r"can't open file .*No such file or directory"),
    re.compile(r"(?:^|: )(?:/\S+: )?(?:bad interpreter|cannot execute)", re.MULTILINE),
)
_COLLECTION = (
    re.compile(r"errors? during collection"),
    re.compile(r"^_+ ERROR collecting ", re.MULTILINE),
    re.compile(r"ImportError while loading conftest"),
)
_SUMMARY = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|deselected)\b.* in [\d.]+s"
                      r"|\bno tests ran in [\d.]+s")
_EXC_LINE = re.compile(r"^(?:E\s+)?([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt)\b.*)$")
_MAX_CAUSE = 300


# Returns: (text cut to about `limit` characters keeping the first quarter and the last
#   three quarters with a "[... N characters cut ...]" line between, the number cut); the
#   text unchanged and 0 when it fits.
def bounded(text: str, limit: int) -> tuple[str, int]:
    if len(text) <= limit:
        return text, 0
    head = limit // 4
    tail = limit - head
    cut = len(text) - head - tail
    return (text[:head] + f"\n[... {cut} characters cut ...]\n" + text[-tail:]), cut
