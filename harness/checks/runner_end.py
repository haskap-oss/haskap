# harness/checks/runner_end.py
# Purpose: Classifies how a test runner's process ended (failed, collection error, signal, timeout, ...) from its exit status and output.
# Used by: harness.decide.evidence, harness.specialists.{test_defects,test_report}.
#   Also harness.runtime.testing, harness.record.check_provenance.
#   Moved from harness.decide.runner_end, kept there as a re-export of this module for the old
#   system until it is deleted.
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
import signal as _signal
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


# Returns: The signal's name (SIGKILL, ...), or "signal <n>" for an unknown number.
def _signal_name(n: int) -> str:
    try:
        return _signal.Signals(n).name
    except ValueError:
        return f"signal {n}"


# Returns: The first exception line in `text` (searching from the first line `after` matches,
#   when given), preferring pytest's "E " lines, cut to 300 characters; "" when none.
def _first_exception(text: str, after: re.Pattern | None = None) -> str:
    lines = text.splitlines()
    start = 0
    if after is not None:
        for i, ln in enumerate(lines):
            if after.search(ln):
                start = i
                break
    # pytest's own "E   SomeError: ..." lines first: they are the exception
    # raised, where a bare line may be a heading that merely names one.
    for want_e in (True, False):
        for ln in lines[start:]:
            if want_e and not ln.startswith("E "):
                continue
            m = _EXC_LINE.match(ln.strip())
            if m:
                return m.group(1).strip()[:_MAX_CAUSE]
    for ln in lines[start:]:
        if ln.startswith("E "):
            return ln[1:].strip()[:_MAX_CAUSE]
    return ""


# Returns: The first stripped line containing any of `needles`, cut to 300 characters, or "".
def _line_with(text: str, *needles: str) -> str:
    for ln in text.splitlines():
        s = ln.strip()
        if any(n in s for n in needles):
            return s[:_MAX_CAUSE]
    return ""


# Classifies how a test runner ended.
# Inputs: exit_code None with timed_out False means it was never launched; timeout is the
#   limit in seconds, named in the cause.
# Returns: (RunnerEnd, one line of cause; "" when there is nothing to add).
def diagnose(exit_code: int | None, output: str, *, timed_out: bool = False,
             timeout: float | None = None) -> tuple[RunnerEnd, str]:
    text = output or ""
    if timed_out:
        return "timeout", (f"stopped after {timeout:g}s" if timeout else "")
    if exit_code is None:
        return "refused", ""
    if exit_code < 0:
        return "signal", _signal_name(-exit_code)
    # A runner that started prints pytest's own summary ("1 failed in 0.4s");
    # one that never started does not, whatever its tests might print.
    started = _SUMMARY.search(text) is not None
    if exit_code in (126, 127) or (
            exit_code != 0 and not started and any(p.search(text) for p in _STARTUP)):
        return "startup_failure", (
            _line_with(text, "No module named pytest", "confine: could not run",
                       "Fatal Python error", "error while loading shared libraries",
                       "can't open file", "bad interpreter", "cannot execute")
            or f"exit {exit_code}")
    if 128 < exit_code < 160 and exit_code - 128 in {s.value for s in _signal.Signals}:
        return "signal", f"{_signal_name(exit_code - 128)} (exit {exit_code})"
    if any(p.search(text) for p in _COLLECTION):
        anchor = next((p for p in _COLLECTION if p.search(text) and p.pattern.startswith("^")),
                      None)
        return "collection_error", _first_exception(text, anchor)
    if exit_code == 0:
        return "tests_passed", ""
    if exit_code == 1:
        return "tests_failed", ""
    if exit_code == 2:
        if "KeyboardInterrupt" in text:
            return "interrupted", "KeyboardInterrupt"
        return "interrupted", _line_with(text, "Interrupted", "Exit:", "!!!!")
    if exit_code == 3:
        return "internal_error", _first_exception(
            "\n".join(ln.removeprefix("INTERNALERROR>").strip()
                      for ln in text.splitlines() if ln.startswith("INTERNALERROR>")))
    if exit_code == 4:
        # "ERROR: usage: ..." is the synopsis; the next line says what was wrong.
        return "usage_error", (_line_with(text, ": error: ", "ERROR: file or directory not found",
                                          "ERROR: not found", "ERROR: Wrong expression")
                               or _line_with(text, "ERROR: ", "error: "))
    if exit_code == 5:
        return "no_tests", ""
    return "interrupted", f"exit {exit_code}"


# Returns: The detail line: what happened, the exit status (when known and not negative) and the cause.
def sentence(kind: str, cause: str, exit_code: int | None) -> str:
    head = SAYS.get(kind, kind)
    status = (f" (exit {exit_code})" if exit_code is not None and exit_code >= 0
              else "")
    return head + status + (f": {cause}" if cause else "")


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
