# harness/record/check_provenance.py
# Purpose: Builds and reads the provenance record of a check Haskap executed: the command or operation, where, on which candidate, how it ended and where its log is.
# Used by: harness.record.{checks,taken_up}, harness.runtime.testing, harness.agents.sdk_stages,
#   harness.specialists.engine, harness.decide.{completeness,criterion_checks},
#   harness.github.drafts, harness.ui.story.
# One record per execution, written at the trusted execution boundary (Haskap's own runner),
# on the audit event that already records the check: `check_ended.provenance`,
# `completeness.test_run` and a `criterion_check` row's `provenance`. Its shape:
#   {source, check, command, argv, operation, cwd, candidate {id, commit, tree}, started_at,
#    ended_at, exit_code, state, evidence_path} and, only when known: counts (+ counts_source,
#    counts_from), attempts (more than one run), reused_from {run_id, rule}.
# `source` says who stands behind the result (SOURCES): a command Haskap executed; a result an
# earlier execution recorded and a resume took up under the take-up rule (harness.record
# .taken_up: the same tree only); counts are parsed from the runner's own output or report
# (counts_source "parsed_from_tool_output"). A model's or a reviewer's account that tests ran
# is a claim (model_claim, reviewer_claim) and never a provenance record.
# Nothing here is invented: a field Haskap does not know stays empty ("" / None / absent), and
# a record without provenance (an older run) reads as {} ("not recorded"). Commands, argv
# and logs are redacted (harness.record.redaction through rerun_logs.redact) with the
# user and password of every URL removed.

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

EXECUTED = "executed_by_haskap"
PARSED = "parsed_from_tool_output"
MODEL_CLAIM = "model_claim"
REVIEWER_CLAIM = "reviewer_claim"
EARLIER = "earlier_candidate"
SOURCES = (EXECUTED, PARSED, MODEL_CLAIM, REVIEWER_CLAIM, EARLIER)
STATES = ("passed", "failed", "skipped", "interrupted")
# The run directory's file that keeps each check's fuller output (rerun_logs.append rows).
LOG_FILE = "check_logs.jsonl"
# How much of a runner's output the durable log keeps (head and tail).
LOG_CHARS = 60_000
# The take-up rule a reused result names.
SAME_TREE = "the same candidate tree, taken up by a resume (harness.record.taken_up)"

# A check's recorded outcome word as one state. A word not listed is "failed": a result
# Haskap cannot read as a pass is never said as one.
_STATE = {"passed": "passed", "verified": "passed", "ready": "passed",
          "collected_nothing": "skipped", "not_required": "skipped", "could_not_run": "skipped",
          "new_code": "skipped", "documentation": "skipped", "skipped": "skipped",
          "exempted": "skipped",
          "error": "interrupted", "interrupted": "interrupted", "timeout": "interrupted"}
# The user (and password) part of a URL: removed wherever it appears.
_URL_USER = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
# pytest's closing summary ("1 failed, 9 passed, 2 skipped in 0.42s"), with or without `=` rules.
_SUMMARY = re.compile(r"^[= ]*(\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s\b", re.MULTILINE)
_COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)\b")
_COUNT_KEY = {"passed": "passed", "failed": "failed", "skipped": "skipped", "error": "errors",
              "errors": "errors", "xfailed": "skipped", "xpassed": "passed"}


# Returns: text with known secrets and secret-shaped strings removed (rerun_logs.redact) and
#   the user part of every URL dropped.
def redact(text: str) -> str:
    from harness.record.rerun_logs import redact as _redact

    return _redact(_URL_USER.sub(r"\1", str(text or "")))


# Returns: the argv a command runs as: a string through the shell (harness.runtime.untrusted
#   runs it as /bin/sh -c), a sequence as given; each part redacted.
def argv_of(command: str | Sequence[str]) -> list[str]:
    argv = ["/bin/sh", "-c", command] if isinstance(command, str) else [str(a) for a in command]
    return [redact(a) for a in argv]


# An absolute path to an interpreter or tool (a run environment's python, pytest, node, ...).
_TOOL_PATH = re.compile(r"(?<![\w./~-])/(?:[^\s/'\"]+/)+((?:python|pytest|node|npm|npx|pnpm|uv|bash|sh)"
                        r"[0-9.]*)(?=$|[\s'\"])")


# Returns: text with machine paths made plain, for the command a person reads (and a pull request
#   may quote): an absolute path to an interpreter or tool becomes its name ("python"), and any
#   other path in the home folder starts with "~". The record's argv keeps the exact paths.
def plain_paths(text: str) -> str:
    text = _TOOL_PATH.sub(r"\1", text)
    home = os.path.expanduser("~")
    return text.replace(home + "/", "~/") if home not in ("", "/") else text


# Returns: the command as a person would type it, redacted, with machine paths made plain
#   (plain_paths): the shell text of a /bin/sh -c argv, else the argv joined with shell
#   quoting; "" for none.
def command_text(command: str | Sequence[str]) -> str:
    if isinstance(command, str):
        return plain_paths(redact(command.strip()))
    argv = [str(a) for a in command]
    if len(argv) == 3 and argv[:2] == ["/bin/sh", "-c"]:
        return plain_paths(redact(argv[2].strip()))
    return plain_paths(redact(shlex.join(argv))) if argv else ""


# Returns: the counts pytest's closing summary line reports ({"passed", "failed", "skipped",
#   "errors"}: the keys it names, xfailed counted as skipped, xpassed as passed; passed and
#   failed are 0 when it does not name them, as that line names every outcome that occurred),
#   from the last such line of output; {} when there is none (another runner, no summary).
def counts_from_output(output: str) -> dict:
    found: dict = {}
    for m in _SUMMARY.finditer(output or ""):
        got: dict = {}
        for n, word in _COUNT.findall(m.group(1)):
            got[_COUNT_KEY[word]] = got.get(_COUNT_KEY[word], 0) + int(n)
        found = {"passed": 0, "failed": 0, **got} if got else found
    return found


# Returns: the counts of a JUnit report (harness.decide.junit.Report): {"passed", "failed",
#   "skipped", "errors"}; {} for None.
def counts_from_junit(report) -> dict:
    if report is None:
        return {}
    return {"passed": report.count("passed"), "failed": report.count("failed"),
            "skipped": report.count("skipped"), "errors": report.count("error")}


# Returns: the state a check's recorded outcome word comes to (passed, failed, skipped,
#   interrupted).
def state_of(outcome: str) -> str:
    return _STATE.get(str(outcome or ""), "failed")


# Returns: now in UTC, ISO 8601.
def now() -> str:
    return datetime.now(UTC).isoformat()


# Builds one provenance record.
# Inputs: command is the shell text or argv Haskap ran ("" for none); operation names a
#   structured operation that is not one command; cwd is relative to the candidate's tree
#   ("." its root, "" when it does not apply); candidate {id, commit, tree}; counts only as the
#   runner reported them, with counts_from naming how they were read.
# Returns: the record (SHAPE above); empty optional fields left out.
def build(*, check: str, state: str, started_at: str, ended_at: str, source: str = EXECUTED,
          command: str | Sequence[str] = "", operation: str = "", cwd: str = "",
          candidate: Mapping | None = None, exit_code: int | None = None,
          counts: Mapping | None = None, counts_from: str = "", attempts: int = 1,
          evidence_path: str = "", reused_from: Mapping | None = None) -> dict:
    cand = dict(candidate or {})
    rec: dict = {
        "source": source if source in SOURCES else EXECUTED, "check": str(check),
        "command": command_text(command) if command else "",
        "argv": argv_of(command) if command else [],
        "operation": str(operation or ""), "cwd": str(cwd or ""),
        "candidate": {k: str(cand.get(k) or "") for k in ("id", "commit", "tree")},
        "started_at": str(started_at or ""), "ended_at": str(ended_at or ""),
        "exit_code": exit_code if isinstance(exit_code, int) else None,
        "state": state if state in STATES else "failed",
        "evidence_path": str(evidence_path or ""),
    }
    clean = {k: int(v) for k, v in (counts or {}).items()
             if k in ("passed", "failed", "skipped", "errors") and isinstance(v, int)}
    if clean:
        rec.update(counts=clean, counts_source=PARSED, counts_from=counts_from or "")
    if attempts > 1:
        rec["attempts"] = int(attempts)
    if reused_from:
        rec["reused_from"] = {"run_id": str(reused_from.get("run_id") or ""),
                              "rule": str(reused_from.get("rule") or SAME_TREE)}
    return rec


# Returns: the record a resume writes for a result it takes up: the origin's record with
#   source earlier_candidate and reused_from naming the run that executed it (kept when the
#   origin had itself taken it up) and the take-up rule; {} when the origin recorded none
#   (the command stays not recorded, never guessed).
def taken_up(origin: Mapping | None, *, run_id: str, rule: str = SAME_TREE) -> dict:
    was = of(origin or {})
    if not was:
        return {}
    if was.get("source") == EARLIER and was.get("reused_from"):
        return dict(was)
    return {**was, "source": EARLIER, "reused_from": {"run_id": str(run_id), "rule": rule}}


# Returns: the provenance an audit row carries (check_ended's "provenance", completeness's
#   "test_run", a criterion_check's "provenance"), as a dict; {} when it carries none (an
#   older run: the field is optional) or it is not a mapping.
def of(row: Mapping) -> dict:
    if not isinstance(row, Mapping):
        return {}
    if "state" in row and "check" in row and "source" in row:
        got = row
    else:
        got = row.get("provenance") or row.get("test_run") or {}
    if not (isinstance(got, Mapping) and got.get("state")):
        return {}
    # Read as a person reads it: the command without machine paths (plain_paths), also for a
    # record written before that rule; its argv stays as recorded.
    out = dict(got)
    if out.get("command"):
        out["command"] = plain_paths(str(out["command"]))
    return out


# Returns: what a suite run executed, for its check record (harness.record.checks, box.run):
#   the command and cwd, and from results (harness.models.SuiteResults) the exit status, the
#   counts its runner's summary reported, the number of runs and the output; "interrupted"
#   when the runner never ended on its own (a timeout).
def suite_run(results, *, command: str, cwd: str = ".") -> dict:
    out = {"command": command, "cwd": cwd, "exit_code": results.exit_code,
           "counts": dict(results.counts or {}),
           "counts_from": "pytest_summary" if results.counts else "",
           "attempts": int(results.attempts or 1), "output": results.output}
    if results.runner_error and results.exit_code is None:
        out["state"] = "interrupted"
    return out


# Returns: the provenance records the run's audit holds for executions on the candidate at
#   commit (and tree, when both are known): check_ended's and completeness's, the latest per
#   check (and reviewer), oldest first; an execution on another commit or tree is never
#   counted for this one. Records without provenance (older runs) give nothing. [] when the
#   audit cannot be read.
def of_candidate(run_dir, commit: str, tree: str = "") -> list[dict]:
    from pathlib import Path

    from harness.record.jsonl import read_jsonl

    if not commit:
        return []
    try:
        rows = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return []
    latest: dict[tuple, dict] = {}
    for r in rows:
        if r.get("event") not in ("check_ended", "completeness"):
            continue
        p = of(r)
        cand = p.get("candidate") or {}
        if not p or cand.get("commit") != commit or (
                tree and cand.get("tree") and cand.get("tree") != tree):
            continue
        key = (p.get("check"), str(r.get("reviewer_role") or ""))
        latest.pop(key, None)
        latest[key] = p
    return list(latest.values())


# Writes a check's fuller output as one row of <run_dir>/check_logs.jsonl (rerun_logs.append:
#   redacted, best effort), bounded to LOG_CHARS (head and tail).
# Returns: the evidence path "check_logs.jsonl#<log id>", or "" when nothing was written.
def write_log(run_dir, *, run_id: str, check: str, candidate_id: str, round_no,
              argv: Sequence[str], exit_code: int | None, output: str) -> str:
    from harness.decide.runner_end import bounded
    from harness.record import rerun_logs

    if run_dir is None or not output:
        return ""
    text, _cut = bounded(str(output), LOG_CHARS)
    log_id = rerun_logs.append(run_dir, run_id=run_id, file=LOG_FILE, row={
        "check": check, "candidate_id": candidate_id, "round": round_no,
        "argv": [_URL_USER.sub(r"\1", a) for a in argv], "exit_code": exit_code,
        "output": _URL_USER.sub(r"\1", text)})
    return f"{LOG_FILE}#{log_id}" if log_id else ""


__all__ = ("EARLIER", "EXECUTED", "LOG_FILE", "MODEL_CLAIM", "PARSED", "REVIEWER_CLAIM",
           "SAME_TREE", "SOURCES", "STATES", "argv_of", "build", "command_text",
           "counts_from_junit", "counts_from_output", "of", "of_candidate", "redact",
           "state_of", "suite_run", "taken_up", "write_log")
