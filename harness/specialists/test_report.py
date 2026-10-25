# harness/specialists/test_report.py
# Purpose: Runs the acceptance tests and keeps what pytest printed and why each failing test failed.
# Used by: harness.specialists.engine, harness.specialists.runners.

# A pass/fail word per test id does not tell a product bug from an environment problem (a
# browser library that cannot start in the copy, a module that does not import), so a run
# also keeps: "output" (stdout and stderr, each bounded and redacted, because the candidate's
# code printed them), "runner" (how the runner ended, read by harness.decide.runner_end, with
# one line of cause) and "failures" (per test that did not pass: kind, cause, excerpt of its
# own section of pytest's -rA report, and the files of its traceback).
# The kinds (KIND_WORD) are a classification of the report text only, made without a model;
# this module decides no outcome from them (harness.specialists.test_defects reads them).

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

# Each stream kept whole up to this, else its head and tail.
STREAM_CHARS = 60_000
# One failing test's excerpt.
EXCERPT_CHARS = 1_800

KIND_WORD = {
    "assertion": "assertion failed",
    "exception": "the code under test raised",
    "environment": "environment problem (not the change's behaviour)",
    "setup_error": "error in a fixture's setup or teardown",
    "collection_error": "its file could not be collected",
    "unknown": "no failure section recorded",
}

# What a test cannot do here, by the words its exception uses.
_ENVIRONMENT = re.compile(
    r"ModuleNotFoundError|ImportError|No module named|Executable doesn't exist|"
    r"playwright install|BrowserType\.launch|Failed to launch|chrom(?:e|ium).*(?:not found|missing)|"
    r"error while loading shared libraries|ConnectionRefusedError|Connection refused|"
    r"Name or service not known|Temporary failure in name resolution|Network is unreachable|"
    r"PermissionError|Read-only file system|No space left on device", re.IGNORECASE)
_ASSERTION = re.compile(r"^E\s+(?:AssertionError|assert\b)|^E\s+where\b|^>\s+assert\b", re.MULTILINE)
_HEADER = re.compile(r"^_{3,} (.+?) _{3,}\s*$", re.MULTILINE)
_BANNER = re.compile(r"^={3,} (.+?) ={3,}\s*$", re.MULTILINE)
_SUMMARY_LINE = re.compile(r"^(FAILED|ERROR) (\S+)(?: - (.*))?$", re.MULTILINE)
# A traceback entry's location line in pytest's report: ``path:line: `` (the
# test's own frame), ``path:line: in name`` (a frame it called) or
# ``path:line: ErrorName`` (where it was raised).
_FRAME = re.compile(r"^(\S+?\.py):\d+:(?: in \S+| [A-Za-z_][\w.]*)?\s*$", re.MULTILINE)
_EXC = re.compile(r"^E\s+([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Failed|Timeout)\b[^\n]*)",
                  re.MULTILINE)


# Returns text with known secrets and secret-shaped strings removed (rerun_logs.redact).
def _redact(text: str) -> str:
    from harness.record.rerun_logs import redact

    return redact(text)


# Returns text cut to limit characters, head and tail kept (runner_end.bounded).
def _bounded(text: str, limit: int) -> str:
    from harness.decide.runner_end import bounded

    return bounded(text, limit)[0]


# Returns the name pytest heads a test's report section with: test_x[p] for
# f.py::test_x[p], C.test_x for f.py::C::test_x; the id itself when it has no "::".
def _name(test_id: str) -> str:
    return ".".join(test_id.split("::")[1:]) or test_id


# Splits a pytest report into its "_ heading _" blocks.
# Returns: (banner, heading, body) per block, banner being the text of the "= ... =" line
#   above it (for example FAILURES or ERRORS; "" before the first banner).
def sections(text: str) -> list[tuple[str, str, str]]:
    marks = sorted([(m.start(), m.end(), "banner", m.group(1).strip()) for m in _BANNER.finditer(text)]
                   + [(m.start(), m.end(), "head", m.group(1).strip()) for m in _HEADER.finditer(text)])
    out, banner = [], ""
    for i, (start, end, kind, label) in enumerate(marks):
        if kind == "banner":
            banner = label
            continue
        nxt = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out.append((banner, label, text[end:nxt].strip("\n")))
    return out


# Classifies one failing test from its report section and summary-line text.
# Inputs: error is True for an ERROR outcome or an "ERROR at" section; collecting is True
#   when the id names a file, not a test.
# Returns: (kind, cause). Checked in order: collection_error, environment (_ENVIRONMENT
#   words in section or summary), setup_error, assertion, exception, unknown. cause is the
#   first "E <Name>Error..." line, else the summary text, cut to 300 characters.
def _kind(body: str, summary: str, *, error: bool, collecting: bool) -> tuple[str, str]:
    exc = _EXC.search(body)
    cause = (exc.group(1) if exc else summary or "").strip()[:300]
    said = body + "\n" + summary
    if collecting:
        return "collection_error", cause
    if _ENVIRONMENT.search(said):
        return "environment", cause
    if error:
        return "setup_error", cause
    if _ASSERTION.search(body) or summary.startswith(("AssertionError", "assert ")):
        return "assertion", cause or "AssertionError"
    if exc or summary:
        return "exception", cause
    return "unknown", cause


# Reads why each test that did not pass failed, from pytest's -rA report text.
# Returns: test id -> {kind, cause, excerpt, frames} for each id in results whose outcome
#   is not passed, xfailed or skipped. excerpt is its own report section (else its summary
#   line), bounded to EXCERPT_CHARS; cause and excerpt are redacted; frames are the last 20
#   file paths of its traceback, outermost first.
def failures(text: str, results: Mapping[str, str]) -> dict[str, dict]:
    blocks = sections(text)
    summary = {m.group(2): (m.group(1), (m.group(3) or "").strip()) for m in _SUMMARY_LINE.finditer(text)}
    out: dict[str, dict] = {}
    for tid, outcome in results.items():
        if outcome in ("passed", "xfailed", "skipped"):
            continue
        name = _name(tid)
        word, said = summary.get(tid, ("", ""))
        collecting = "::" not in tid
        mine = [(b, h, body) for b, h, body in blocks
                if h == name or h.endswith((f" of {name}", f" collecting {tid}"))
                or (collecting and h == f"ERROR collecting {tid}")]
        body = "\n\n".join(f"{h}\n{body}" for _b, h, body in mine)
        error = word == "ERROR" or any(h.startswith("ERROR at ") for _b, h, _ in mine)
        kind, cause = _kind(body, said, error=error, collecting=collecting)
        excerpt = body or (f"{word} {tid}" + (f" - {said}" if said else "") if word else "")
        out[tid] = {"kind": kind, "cause": _redact(cause),
                    "excerpt": _redact(_bounded(excerpt.strip(), EXCERPT_CHARS)),
                    # Where it was raised, outermost first: the files of its
                    # traceback, read from the whole section (the excerpt is cut).
                    "frames": [m.group(1) for m in _FRAME.finditer(body)][-20:]}
    return out


# Runs only the given test files with "python -m pytest -q -rA" in cwd, as an untrusted
# check (harness.runtime.untrusted.run, kind TESTS: confined, with that kind's network).
# Returns: (results, report). results maps each test id on a PASSED/FAILED/ERROR summary
#   line to "passed" or "failed" (ERROR counts as failed). report is {"runner": {end, cause,
#   exit_code, words}, "output": {stdout, stderr} (each bounded to STREAM_CHARS and
#   redacted), "failures": failures()}. No files: ({}, {}).
# Errors: none raised. A timeout keeps the partial output and is diagnosed as the runner's
#   end; any other exception from the runner (for example confinement refused) returns
#   ({}, a report whose runner end is "startup_failure").
# Side effects: starts a confined pytest subprocess in cwd.
def run(command_files: Sequence[str], cwd: Path, timeout: int = 600) -> tuple[dict[str, str], dict]:
    from harness.decide import runner_end
    from harness.runtime import untrusted

    if not command_files:
        return {}, {}
    cmd = "python -m pytest -q -rA " + " ".join(shlex.quote(f) for f in command_files)
    timed_out, code, out, err = False, None, "", ""
    try:
        proc = untrusted.run(cmd, kind=untrusted.TESTS, cwd=cwd, timeout=timeout)
        code, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - a runner that cannot start judges nothing
        return {}, {"runner": {"end": "startup_failure", "cause": str(exc)[:300], "exit_code": None,
                               "command": cmd},
                    "output": {"stdout": "", "stderr": ""}, "failures": {}}
    text = out + "\n" + err
    results: dict[str, str] = {}
    for m in re.finditer(r"^(PASSED|FAILED|ERROR) (\S+)", text, re.MULTILINE):
        results[m.group(2)] = "passed" if m.group(1) == "PASSED" else "failed"
    end, cause = runner_end.diagnose(code, text, timed_out=timed_out, timeout=timeout)
    return results, {
        "runner": {"end": end, "cause": _redact(cause), "exit_code": code,
                   "words": runner_end.sentence(end, _redact(cause), code), "command": cmd},
        "output": {"stdout": _redact(_bounded(out, STREAM_CHARS)),
                   "stderr": _redact(_bounded(err, STREAM_CHARS))},
        "failures": failures(text, results)}


# Writes the failing tests and why, for an agent's brief.
# Inputs: runner is named only when it ended otherwise than tests_failed/tests_passed;
#   each bounds one excerpt; limit bounds the total of the test blocks.
# Returns: one block per test (kind words, cause, excerpt), and a closing line counting the
#   tests left out for size; "" when there is nothing to say.
def brief(fails: Mapping[str, Mapping], runner: Mapping | None = None, *,
          limit: int = 4_000, each: int = 700) -> str:
    lines: list[str] = []
    if runner and runner.get("end") not in (None, "", "tests_failed", "tests_passed"):
        lines.append(f"The test run itself: {runner.get('words') or runner.get('end')}")
    used, left = sum(len(x) for x in lines), 0
    for tid, f in fails.items():
        block = (f"- {tid}: {KIND_WORD.get(f.get('kind', ''), f.get('kind', ''))}"
                 + (f" ({f['cause']})" if f.get("cause") else "")
                 + (("\n    " + _bounded(str(f.get("excerpt") or ""), each).replace("\n", "\n    "))
                    if f.get("excerpt") else ""))
        if used + len(block) > limit:
            left += 1
            continue
        lines.append(block)
        used += len(block)
    if left:
        lines.append(f"- and {left} more failing test(s), not shown here for size")
    return "\n".join(lines)


__all__ = ("EXCERPT_CHARS", "KIND_WORD", "STREAM_CHARS", "brief", "failures", "run", "sections")
