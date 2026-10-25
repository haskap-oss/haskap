# harness/decide/evidence.py
# Purpose: Re-runs a reviewer's block witness (a pytest test) in a clean snapshot and classifies the result.
# Used by: harness.agents.sdk_stages, scripts.negative_control.run.
# A `block` carries a witness (a test the reviewer wrote); the orchestrator re-runs it in a
# fresh snapshot the reviewer never touched and records one of three outcomes: reproduced
# (it ran against the candidate and failed, as claimed); witness_passed (it ran and passed:
# a fact about the reviewer's test, not a refutation); inconclusive (no result can be
# attributed: it never ran, errored, was skipped, the runner did not complete, the command
# was refused, the witness copies a file already in the candidate, or the evidence was
# incomplete). The outcome decides nothing about approval: under harness.decide.gate every
# cast block holds whatever the outcome; it is recorded on the verdict and the
# evidence_rerun event and shown to the synthesizer.
# Attribution is by report, not exit code: pytest exits 1 when any test fails, so the
# re-run asks pytest for a JUnit report at a path the harness owns, pins --rootdir to the
# snapshot, and reads the witness's own cases (harness.decide.junit). Only pytest
# invocations are run, never through a shell.
# Trust boundary: the report is written by pytest running the candidate's conftest,
# fixtures and the witness, and its path is on the command line, so code in the candidate
# could forge it. A fresh harness-owned report path only prevents reading a stale report.
# The run is confined (harness.runtime.untrusted, kind TESTS: writes limited to the snapshot,
# the report directory and its scratch, registry-only network), which limits what that code
# can reach but does not make its report trustworthy. No model calls.

from __future__ import annotations

import contextlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from harness.decide import runner_end
from harness.decide.junit import MalformedReport, attribute, parse_report
from harness.models import EvidenceOutcome
from harness.runtime import untrusted


# Moves every absolute path argument onto the clean snapshot: a path inside the reviewer's
#   snapshot becomes the same location in the clean one, a path already inside the clean
#   snapshot is kept. Only arguments starting with "/" are examined (including "path::test");
#   option values such as --junitxml=/x are passed through (they name outputs, not code).
# Returns: The new argv.
# Errors: CommandRefused for any other absolute path.
def confine_paths(argv: list[str], *, clean: Path, reviewer: Path | None) -> list[str]:
    clean_root = clean.resolve()
    roots = [r for r in (reviewer,) if r is not None]

    # Returns: The path rewritten onto the clean snapshot.
    # Errors: CommandRefused when it is outside both snapshots.
    def move(path: str) -> str:
        p = Path(path)
        for root in roots:
            try:
                return str(clean_root / p.resolve().relative_to(Path(root).resolve()))
            except ValueError:
                continue
        if p.resolve().is_relative_to(clean_root):
            return str(p)
        raise CommandRefused(f"{path!r} is outside the snapshot the witness is re-run in")

    out = [argv[0]]
    for arg in argv[1:]:
        path, colons, node = arg.partition("::")
        out.append(move(path) + colons + node if path.startswith("/") else arg)
    return out


# What a block must carry to be re-run: claim, test_path, command, observed output and
# the witness's source.
@dataclass(frozen=True)
class Evidence:
    claim: str
    test_path: str
    command: str
    observed: str
    test_source: str = ""

    # Returns: (True, "complete") when every field is non-blank, else (False, the first missing field).
    def is_complete(self) -> tuple[bool, str]:
        if not self.claim.strip():
            return False, "no claim"
        if not self.test_path.strip():
            return False, "no test_path"
        if not self.command.strip():
            return False, "no command"
        if not self.observed.strip():
            return False, "no observed output"
        if not self.test_source.strip():
            return False, "no test source to re-run"
        return True, "complete"


# --------------------------------------------------------------------------
# What a reviewer is allowed to run
# --------------------------------------------------------------------------
# The command arrives as a string a model wrote, and this is the
# deterministic layer, whose premise is that agents cannot influence it. The
# pathguard sees agent tool calls, not orchestrator subprocesses, so the
# command is never given to a shell: it is split into argv, only a pytest
# invocation is accepted, and it runs confined (harness.runtime.untrusted,
# kind TESTS: writes limited to the snapshot and the report directory,
# registry-only network). Dropping the shell removes metacharacters,
# redirection and globbing outright. The snapshot's conftest.py is the
# candidate's own code, which `run_tests` already executes on purpose, so
# what remains is a class of execution the harness performs deliberately.

# pytest, however spelled. `python -m pytest` is accepted and rewritten to the
# running interpreter; `python script.py` is not a test invocation and is
# refused, because a script writes no report and its exit code attributes
# nothing to the witness.
_PYTEST = ("pytest", "py.test")
_PYTHON = ("python", "python3")

# `VAR=value` prefixes, as a shell would read them.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# How many lines of the runner's output a result keeps (``output``). Only
# for the record: the report decides the outcome, never this tail.
_TAIL_LINES = 40


# The reviewer's command is not a single pytest invocation this will run, or names a path
# outside the snapshot.
class CommandRefused(ValueError):
    pass


# Parses a reviewer's command into the argv to run, without a shell (so metacharacters,
#   redirection and globbing are inert arguments). Drops a leading `cd <dir> &&` and
#   `VAR=value` prefixes (they would point the re-run at the reviewer's own snapshot), accepts
#   `pytest`/`py.test` or `python -m pytest` (rewritten to `interpreter`, else the running
#   one), and refuses a standalone &&, ; or | (chaining).
# Returns: The argv.
# Errors: CommandRefused for an unparseable or empty command, a script or any other program,
#   or chained commands.
def runner_argv(command: str, *, interpreter: str | None = None) -> list[str]:
    try:
        argv = shlex.split(command, comments=False, posix=True)
    except ValueError as exc:
        raise CommandRefused(f"could not be parsed as a command: {exc}") from exc
    if not argv:
        raise CommandRefused("empty command")

    # `cd <dir> && rest`
    if argv[0] == "cd":
        try:
            argv = argv[argv.index("&&") + 1:]
        except ValueError:
            raise CommandRefused("`cd` with no command after it") from None
    while argv and _ASSIGNMENT.match(argv[0]):
        argv = argv[1:]
    # A second `cd` after the assignments, as in `VAR=x cd y && ...`.
    if argv and argv[0] == "cd" and "&&" in argv:
        argv = argv[argv.index("&&") + 1:]
    if not argv:
        raise CommandRefused("nothing left to run after the prefixes")

    head = Path(argv[0]).name
    if head in _PYTHON or re.fullmatch(r"python3\.\d+", head):
        if argv[1:3] != ["-m", "pytest"]:
            raise CommandRefused(
                f"{command!r} runs a script, not pytest. Only a pytest "
                "invocation can be attributed to the witness: a script writes "
                "no test report, so its exit code says nothing about which "
                "test failed. Run the witness with `pytest <path>`."
            )
        argv = [interpreter or sys.executable, *argv[1:]]
    elif head in _PYTEST:
        pass
    else:
        raise CommandRefused(
            f"{argv[0]!r} is not a test runner this will execute. The evidence "
            "command must invoke pytest (`pytest ...` or `python -m pytest "
            "...`); anything else is not a re-run of the reviewer's test."
        )
    if "&&" in argv or ";" in argv or "|" in argv:
        raise CommandRefused(
            "chained commands are not run; give the single invocation that "
            "reproduces the claim"
        )
    return argv


# One re-run's outcome and what the report said: case counts for the witness and other tests,
# whether the runner was launched (`ran`) and how it ended (`runner_end`, `cause`), and the
# argv, interpreter and bounded streams for the run's log (not yet redacted).
@dataclass(frozen=True)
class RerunResult:
    outcome: EvidenceOutcome
    reason: str
    exit_code: int | None = None
    output: str = ""
    # The witness ran to a result: at least one of its cases passed or
    # failed. False for a report the witness is absent from, and for every
    # inconclusive outcome except the two where the report and the exit code
    # disagree.
    witness_ran: bool = False
    witness_cases: int = 0
    witness_passed: int = 0
    witness_failed: int = 0
    witness_errored: int = 0
    witness_skipped: int = 0
    other_failed: int = 0
    other_errored: int = 0
    # Witness cases attributed by exact classname/name because the report
    # carried no `file` attribute. Zero when pytest wrote the xunit1 report it
    # was asked for; non-zero is on the record because the attribution then
    # rests on the weaker rule (see harness.decide.junit.belongs_to).
    attributed_without_file: int = 0
    # Whether the runner was launched at all. False for every refusal that
    # happens before a subprocess exists (incomplete evidence, a copied
    # witness, a path outside the snapshot, a refused command, an exec
    # failure). True once the runner started, including a timeout.
    ran: bool = False
    # How the runner's process ended (harness.decide.runner_end.RunnerEnd) and
    # one line of why: a collection error's exception, the signal, the usage
    # error. Says nothing about the outcome, which the report decides.
    runner_end: str = ""
    cause: str = ""
    # The interpreter `python -m pytest` ran under ("" for a `pytest` command,
    # which PATH resolves), and the fuller output for the run's log artifact
    # (`evidence_reruns.jsonl`), bounded (LOG_CHARS each), not yet redacted.
    interpreter: str = ""
    argv: tuple[str, ...] = ()
    stdout: str = ""
    stderr: str = ""

    # True when the outcome is "reproduced".
    @property
    def reproduced(self) -> bool:
        return self.outcome == "reproduced"


# How much of each stream a re-run keeps for its log (head and tail).
LOG_CHARS = 64_000


# Returns: An inconclusive RerunResult (runner_end "refused" when the runner was not launched).
def _inconclusive(reason: str, *, exit_code: int | None = None,
                  output: str = "", ran: bool = False) -> RerunResult:
    return RerunResult("inconclusive", reason, exit_code=exit_code, output=output,
                       ran=ran, runner_end="" if ran else "refused")


# Returns: The result with the argv, interpreter and each stream bounded to LOG_CHARS (head and tail).
def _with_streams(result: RerunResult, *, argv: list[str], interpreter: str,
                  stdout: str, stderr: str) -> RerunResult:
    import dataclasses

    return dataclasses.replace(
        result, argv=tuple(argv), interpreter=interpreter,
        stdout=runner_end.bounded(stdout or "", LOG_CHARS)[0],
        stderr=runner_end.bounded(stderr or "", LOG_CHARS)[0])


# Returns: The interpreter a re-run's `python -m pytest` runs under: the run's own environment
#   (harness.runtime.run_python.current), where the agents installed what the candidate
#   imports, else Haskap's own.
def checks_interpreter() -> str:
    from harness.runtime import run_python

    rp = run_python.current()
    return str(rp.python) if rp is not None else sys.executable


# Maps a reviewer's test_path onto the re-run snapshot. Accepted: a relative path (taken from
#   the clean snapshot) or an absolute path inside the reviewer's own snapshot (rewritten
#   onto the clean one). Reviewer-supplied input, treated as untrusted: only spellings of an
#   in-snapshot path are widened, never the locations reachable.
# Returns: The destination path, or None for an empty path, an absolute path elsewhere,
#   traversal or a symlink leading out of the clean snapshot.
def resolve_test_path(
    test_path: str, *, clean_snapshot: Path, reviewer_snapshot: Path | None
) -> Path | None:
    raw = (test_path or "").strip()
    if not raw:
        return None

    candidate = Path(raw)
    if candidate.is_absolute():
        if reviewer_snapshot is None:
            return None
        try:
            relative = candidate.resolve().relative_to(reviewer_snapshot.resolve())
        except (ValueError, OSError):
            return None
    else:
        relative = Path(raw)

    target = clean_snapshot / relative
    try:
        target.resolve().relative_to(clean_snapshot.resolve())
    except (ValueError, OSError):
        return None
    return target


# Returns: Text with outer whitespace and trailing spaces removed, for the copied-witness
#   comparison only (execution always writes the raw source).
def _normalise(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


# Returns: The relative path of a regular file under `root` (symlinks skipped) whose
#   normalized contents equal `source`, or None; `exclude` is the witness's own destination.
def _matches_a_file_in(source: str, root: Path, *, exclude: Path | None = None) -> str | None:
    target = _normalise(source)
    if not target:
        return None
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if exclude is not None and path.resolve() == exclude.resolve():
            continue
        try:
            if _normalise(path.read_text(encoding="utf-8")) == target:
                return str(path.relative_to(root))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
    return None


# Returns: The last _TAIL_LINES lines of the text.
def _tail(text: str) -> str:
    return "\n".join(text.strip().splitlines()[-_TAIL_LINES:])


# Returns: A process stream as text (bytes decoded with replacement; None as "").
def _text(value) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


# Applies bounded, deterministic repairs to a block's evidence before it is re-run, each only
#   when the field is empty or refused: test_source read from the reviewer's own snapshot at
#   test_path; a refused or empty command replaced by `<interpreter or python> -m pytest -q
#   <path>` for a .py test_path; an empty claim taken from the first line of the reasoning
#   (240 characters); an empty observed set to "(not reported)". Nothing invents a witness.
# Returns: (repaired copy, the repairs made, each named). The original is not modified.
# Side effects: Reads only inside the reviewer's snapshot.
def repair_evidence(
    evidence: Evidence, *, reviewer_snapshot: Path | None, reasoning: str = "",
    interpreter: str | None = None,
) -> tuple[Evidence, tuple[str, ...]]:
    repairs: list[str] = []
    claim, test_path, command, observed, source = (
        evidence.claim, evidence.test_path.strip(), evidence.command,
        evidence.observed, evidence.test_source,
    )
    if not source.strip() and test_path and reviewer_snapshot is not None:
        candidate = Path(test_path)
        located = (candidate if candidate.is_absolute() else reviewer_snapshot / candidate)
        try:
            resolved = located.resolve()
            resolved.relative_to(reviewer_snapshot.resolve())
            if resolved.is_file():
                source = resolved.read_text(encoding="utf-8")
                repairs.append(f"test_source: read from the reviewer's snapshot at {test_path}")
        except (ValueError, OSError, UnicodeDecodeError):
            pass
    if test_path and test_path.endswith(".py"):
        refused: str | None = None
        if not command.strip():
            refused = "empty"
        else:
            try:
                runner_argv(command, interpreter=interpreter)
            except CommandRefused as exc:
                refused = str(exc)[:120]
        if refused is not None:
            rel = test_path
            if Path(test_path).is_absolute() and reviewer_snapshot is not None:
                try:
                    rel = str(Path(test_path).resolve().relative_to(reviewer_snapshot.resolve()))
                except (ValueError, OSError):
                    rel = test_path
            # The literal `python` when no interpreter is given: `runner_argv`
            # rewrites it to the running interpreter, so the command does not
            # depend on that interpreter's file name or on its path being
            # shell-safe.
            command = f"{interpreter or 'python'} -m pytest -q {shlex.quote(rel)}"
            repairs.append(
                f"command: constructed pytest invocation for {rel} "
                f"(reviewer's command was {refused if refused == 'empty' else 'refused: ' + refused})"
            )
    if not claim.strip():
        first = next((ln.strip() for ln in reasoning.splitlines() if ln.strip()), "")
        if first:
            claim = first[:240]
            repairs.append("claim: taken from the first line of the reviewer's reasoning")
    if not observed.strip() and (source.strip() or test_path):
        observed = "(not reported)"
        repairs.append("observed: not reported by the reviewer")
    repaired = Evidence(claim=claim, test_path=test_path, command=command,
                        observed=observed, test_source=source)
    return repaired, tuple(repairs)


# Turns a finished run into an outcome and says how the runner ended (runner_end, cause).
#   Reads only the report. Precedence: the runner did not complete (a signal, an exit other
#   than 0 or 1, or a startup failure): inconclusive; no usable report: inconclusive; no case
#   belongs to the witness: inconclusive; any witness case errored: inconclusive; any witness
#   case failed and exit 1: reproduced (exit 0 with a failure is a contradiction:
#   inconclusive); every witness case skipped: inconclusive; otherwise witness_passed (exit 1
#   with no failure anywhere in the report is a contradiction: inconclusive). Unrelated tests
#   never change the witness's outcome; their failures are counted. witness_cases counts
#   <testcase> elements (a teardown error adds a second, errored one).
# Returns: The RerunResult.
def classify_rerun(
    *, exit_code: int, output: str, report_path: Path, witness: str
) -> RerunResult:
    import dataclasses

    result = _classify_rerun(exit_code=exit_code, output=output,
                             report_path=report_path, witness=witness)
    kind, cause = runner_end.diagnose(exit_code, output)
    return dataclasses.replace(result, runner_end=kind, cause=cause)


# Returns: classify_rerun's result before runner_end and cause are attached.
def _classify_rerun(
    *, exit_code: int, output: str, report_path: Path, witness: str
) -> RerunResult:
    tail = _tail(output)
    if exit_code < 0:
        return _inconclusive(
            f"the runner was killed by signal {-exit_code} "
            f"({runner_end.diagnose(exit_code, output)[1]})",
            exit_code=exit_code, output=tail, ran=True,
        )
    kind, cause = runner_end.diagnose(exit_code, output)
    if exit_code not in (0, 1):
        # Named from the runner's own output, not from the code alone: pytest
        # exits 2 both for a Ctrl-C and for a witness that failed to import.
        return _inconclusive(
            f"the runner did not complete: {runner_end.sentence(kind, cause, exit_code)}",
            exit_code=exit_code, output=tail, ran=True,
        )
    if kind == "startup_failure":
        # `python -m pytest` under an interpreter without pytest exits 1 and
        # writes no report: not a test failure, and not "no usable report".
        return _inconclusive(
            f"the runner did not complete: {runner_end.sentence(kind, cause, exit_code)}",
            exit_code=exit_code, output=tail, ran=True,
        )
    try:
        report = parse_report(report_path)
    except MalformedReport as exc:
        return _inconclusive(
            f"no usable test report: {exc}", exit_code=exit_code, output=tail,
            ran=True,
        )
    a = attribute(report, witness)
    counts = {
        "witness_cases": a.witness_cases, "witness_passed": a.witness_passed,
        "witness_failed": a.witness_failed, "witness_errored": a.witness_errored,
        "witness_skipped": a.witness_skipped, "other_failed": a.other_failed,
        "other_errored": a.other_errored,
        "attributed_without_file": a.attributed_without_file,
        "ran": True,
    }
    if a.witness_cases == 0:
        return RerunResult(
            "inconclusive",
            f"the witness at {witness!r} did not run: no test case in the "
            f"report belongs to it ({len(report.cases)} case(s) ran, none from "
            "that file). The command may not name it, or the file failed to "
            "collect.",
            exit_code=exit_code, output=tail, **counts,
        )
    if a.witness_errored:
        return RerunResult(
            "inconclusive",
            f"{a.witness_errored} of {a.witness_cases} witness case(s) errored "
            "in setup, teardown or collection, so the witness did not run as "
            "written",
            exit_code=exit_code, output=tail, **counts,
        )
    if a.witness_failed:
        if exit_code != 1:
            return RerunResult(
                "inconclusive",
                "the report shows a failing witness case but the runner exited "
                f"{exit_code}; the two disagree",
                exit_code=exit_code, output=tail, witness_ran=True, **counts,
            )
        skipped = (f"; {a.witness_skipped} skipped" if a.witness_skipped else "")
        return RerunResult(
            "reproduced",
            f"{a.witness_failed} of {a.witness_cases} witness case(s) fail "
            f"against this candidate, as claimed{skipped}",
            exit_code=exit_code, output=tail, witness_ran=True, **counts,
        )
    if a.witness_skipped == a.witness_cases:
        return RerunResult(
            "inconclusive",
            f"every witness case ({a.witness_cases}) was skipped; nothing "
            "executed",
            exit_code=exit_code, output=tail, **counts,
        )
    if exit_code == 1 and not (a.other_failed or a.other_errored):
        return RerunResult(
            "inconclusive",
            "the runner exited 1 but the report shows no failure or error; "
            "the two disagree",
            exit_code=exit_code, output=tail, witness_ran=True, **counts,
        )
    others = ""
    if a.other_failed or a.other_errored:
        others = (
            f" (unrelated to the witness: {a.other_failed} other case(s) "
            f"failed, {a.other_errored} errored)"
        )
    skipped = f", {a.witness_skipped} skipped" if a.witness_skipped else ""
    return RerunResult(
        "witness_passed",
        f"the witness passes against this candidate: {a.witness_passed} of "
        f"{a.witness_cases} case(s) passed{skipped}{others}",
        exit_code=exit_code, output=tail, witness_ran=True, **counts,
    )


# Re-runs one witness in a fresh snapshot the reviewer never touched.
# Returns: The RerunResult; every ambiguous outcome is inconclusive (incomplete evidence, a
#   copy of a file in the candidate, a path outside the snapshot, a file that cannot be
#   placed). Nothing here decides whether the block counts.
# Errors: harness.runtime.confine_check.ConfinementRefused through untrusted.run when the
#   re-run cannot be started confined.
# Side effects: Writes the witness's source into the clean snapshot at its resolved path and
#   afterwards restores what was there (or removes it), so the snapshot is the candidate
#   again; runs the command (_run_witness), killed after `timeout` seconds.
def rerun(
    *,
    evidence: Evidence,
    clean_snapshot: Path,
    timeout: int = 900,
    reviewer_snapshot: Path | None = None,
) -> RerunResult:
    complete, detail = evidence.is_complete()
    if not complete:
        return _inconclusive(f"evidence is incomplete: {detail}")

    # A witness that is a copy of a file already under review demonstrates
    # nothing: it is the thing being complained about, not evidence about it.
    destination = resolve_test_path(
        evidence.test_path, clean_snapshot=clean_snapshot,
        reviewer_snapshot=reviewer_snapshot,
    )
    # The destination is excluded only when the candidate has no file there:
    # a witness written over an existing test file with that file's own
    # content is the same copy, submitted at its own path.
    duplicate = _matches_a_file_in(
        evidence.test_source, clean_snapshot,
        exclude=destination if destination is not None and not destination.exists() else None,
    )
    if duplicate is not None:
        return _inconclusive(
            f"the test source is a copy of {duplicate}, which is already in the "
            "candidate; a witness has to be something you wrote that fails "
            "because of the defect"
        )

    # The test must land inside the re-run snapshot. A path escaping it is
    # refused rather than normalised into something that happens to work; an
    # absolute path inside the reviewer's own snapshot is rewritten onto this
    # one, because that is the same location under a different name.
    if destination is None:
        return _inconclusive(
            f"test_path {evidence.test_path!r} points outside the snapshot"
        )

    # Put back afterwards whatever was there, so the snapshot is the
    # candidate again for the next re-run in it.
    original = destination.read_bytes() if destination.is_file() else None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(evidence.test_source, encoding="utf-8")
    except OSError as exc:
        return _inconclusive(f"could not place the reviewer's test: {exc}")
    try:
        return _run_witness(evidence, clean_snapshot, reviewer_snapshot, destination, timeout)
    finally:
        with contextlib.suppress(OSError):
            if original is None:
                destination.unlink(missing_ok=True)
            else:
                destination.write_bytes(original)


# Runs the placed witness: builds the argv (runner_argv, confine_paths), appends --rootdir,
#   the xunit1 family and a JUnit report in a fresh temporary directory (last, so it overrides
#   a reviewer's own --junitxml), runs it with harness.runtime.untrusted (kind TESTS, cwd the
#   snapshot, the report directory writable), and classifies the result.
# Returns: The RerunResult with bounded streams; a refused command, a timeout or an exec
#   failure is inconclusive (an OSError is caught so one block cannot end the round).
# Side effects: Starts the confined test process; removes the report directory.
def _run_witness(evidence: Evidence, clean_snapshot: Path, reviewer_snapshot: Path | None,
                 destination: Path, timeout: int) -> RerunResult:
    # `python -m pytest` under the run's own environment, as every other
    # check of the candidate runs (checks_interpreter).
    interpreter = checks_interpreter()
    try:
        argv = confine_paths(runner_argv(evidence.command, interpreter=interpreter),
                             clean=clean_snapshot, reviewer=reviewer_snapshot)
    except CommandRefused as exc:
        # Not "the suite ran". No exit code is recorded, which is what keeps
        # this distinguishable from a clean run.
        return _inconclusive(f"the evidence command was refused: {exc}")
    used = interpreter if argv and argv[0] == interpreter else ""

    # Where the witness is, as the report will name it: relative to the
    # rootdir the run pins below.
    root = clean_snapshot.resolve()
    witness = destination.resolve().relative_to(root).as_posix()

    # A report destination the harness owns, fresh per re-run and outside the
    # snapshot. A stale report cannot be read because there is no previous
    # report at this path; a reviewer's own `--junitxml` earlier in the
    # command is overridden because this one comes last.
    report_dir = Path(tempfile.mkdtemp(prefix="haskap-witness-"))
    report = report_dir / "witness.xml"
    argv = [
        *argv,
        "--rootdir", str(root),
        "-o", "junit_family=xunit1",
        f"--junitxml={report}",
    ]
    try:
        try:
            # A model's witness run against the candidate: confined to this
            # snapshot and the report directory.
            proc = untrusted.run(argv, kind=untrusted.TESTS, cwd=root,
                                 writable=[report_dir], timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            out, err = _text(exc.stdout), _text(exc.stderr)
            return _with_streams(RerunResult(
                "inconclusive",
                f"the evidence command timed out after {timeout}s", ran=True,
                output=_tail(out + err), runner_end="timeout",
                cause=runner_end.diagnose(None, "", timed_out=True, timeout=timeout)[1],
            ), argv=argv, interpreter=used, stdout=out, stderr=err)
        except OSError as exc:
            # Without a shell the exec fails in this process, and an unhandled
            # OSError here would take the whole round down rather than
            # recording one block as inconclusive.
            import dataclasses

            return dataclasses.replace(
                _inconclusive(f"could not run {argv[0]!r}: {exc}"),
                runner_end="startup_failure", cause=str(exc)[:300])
        return _with_streams(classify_rerun(
            exit_code=proc.returncode, output=proc.stdout + proc.stderr,
            report_path=report, witness=witness,
        ), argv=argv, interpreter=used, stdout=proc.stdout, stderr=proc.stderr)
    finally:
        shutil.rmtree(report_dir, ignore_errors=True)
