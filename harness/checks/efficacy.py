# harness/checks/efficacy.py
# Purpose: The revert-and-rerun check: does the candidate's own test fail when its source change is reverted.
# Used by: harness.checks.candidate, harness.checks.beside, harness.haskap_agents.planner,
#   harness.host.checks, harness.runtime.rust_tests.
# Revert the source change, keep the candidate's tests, run the suite, and compare with a
# baseline rather than with "did the suite fail": a test already failing at the base (a red
# regression test for the very bug) would otherwise make every candidate look verified. So
# the suite runs twice: with source and tests at the base commit (which tests were already
# failing), and with base source but the candidate's tests and new source files. Verified
# when a test id fails in the second run that did not fail in the first, or (test-first)
# when the second run cannot collect the tests only because they import names the change
# adds and the same suite passes on the restored candidate. A documentation task
# (documentation_task: by the agent that makes the change, the files the task names or a
# criterion limiting the change to documentation) whose candidate changes only
# documentation, and tests, has no source change for a test to catch: outcome
# "documentation", run nothing. A suite that is not the project's own command (a Rust crate's
# tests beside a Python project: harness.checks.beside) is checked by the same steps, run and
# read by a Suite of its own. No model
# calls (held to the deterministic modules' import rule,
# tests/review_gate/test_gate_is_deterministic.py). It runs the candidate's test command
# confined (harness.runtime.untrusted, kind TESTS) and rewrites files in the candidate's
# worktree through harness.runtime.anchored (never following links), restoring them before
# it returns.

from __future__ import annotations

import ast
import contextlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harness.checks.exit_codes import (
    CANNOT_RUN_CODES,
    GENUINE_FAILURE_CODES,
    collected_nothing,
    runner_error,
)
from harness.checks.failed_tests import failed
from harness.runtime import anchored, host_git, untrusted

# Exit codes that mean the suite ran and genuinely failed, rather than failing
# to run at all (harness.checks.exit_codes). This distinction is the whole
# check: reading any non-zero exit as "the test caught the reverted bug" would
# verify a candidate whose test never executed.
_GENUINE_FAILURE_CODES = GENUINE_FAILURE_CODES

# Which tests failed is compared, not merely whether any did: pytest's and unittest's own ids
# (harness.checks.failed_tests), and node --test's.
# node --test's spec reporter, after "failing tests:": "test at <file>:<line>:<col>"
# then "✖ <name> (<duration>)"; its TAP reporter: "not ok <n> - <name>".
_NODE_FAILED = re.compile(r"^test at (\S+?):\d+:\d+\n\u2716 (.+?)(?: \([\d.]+m?s\))?$",
                          re.MULTILINE)
_TAP_FAILED = re.compile(r"^\s*not ok \d+ - (.+?)(?: # .*)?$", re.MULTILINE)
_CANNOT_RUN_CODES = CANNOT_RUN_CODES

# A file is a test if any of these match. Deliberately broad: misclassifying a
# test as source only makes the check stricter, which is the safe direction.
_TEST_PATTERNS = (
    re.compile(r"(^|/)tests?/"),
    re.compile(r"(^|/)test_[^/]+$"),
    re.compile(r"_test\.[a-z]+$"),
    re.compile(r"(^|/)conftest\.py$"),
    re.compile(r"\.spec\.[cm]?[jt]sx?$"),
    re.compile(r"\.test\.[cm]?[jt]sx?$"),
)


# Returns: True when a path looks like a test (tests/ folder, test_*, *_test.*, conftest.py,
#   *.spec.* or *.test.* for JS/TS, .mjs/.cjs/.mts/.cts included). Deliberately broad: misclassifying a test as source only
#   makes the check stricter.
def is_test_file(path: str) -> bool:
    p = path.replace("\\", "/")
    return any(rx.search(p) for rx in _TEST_PATTERNS)


# Prose no test imports or runs. Reverting it cannot make a test fail, so it
# is not what a regression check measures: a new feature that also documents
# itself would otherwise be asked to prove it fixed an old defect in README.md.
# Requirements files and other `.txt` files are not here; they can change what
# runs. A test command that collects doctests from documents is a different
# case, handled in `check`.
_DOC_SUFFIXES = (".md", ".markdown", ".rst", ".adoc")
_DOC_NAMES = re.compile(r"^(LICEN[CS]E|COPYING|AUTHORS|CHANGELOG|CHANGES|NOTICE|CONTRIBUTORS)"
                        r"(\.(md|txt|rst))?$", re.IGNORECASE)


# Returns: True for prose no test imports or runs (.md, .markdown, .rst, .adoc, LICENSE,
#   CHANGELOG and similar names).
def is_doc_file(path: str) -> bool:
    p = path.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    return p.lower().endswith(_DOC_SUFFIXES) or bool(_DOC_NAMES.match(name))


# Returns: (source, tests) of a diff's files; documentation is in neither unless docs_run
#   (the test command runs documents as doctests).
def partition(files: tuple[str, ...] | list[str],
              *, docs_run: bool = False) -> tuple[list[str], list[str]]:
    tests = [f for f in files if is_test_file(f)]
    source = [f for f in files if not is_test_file(f) and (docs_run or not is_doc_file(f))]
    return source, tests


# Folders whose files are documentation, for a criterion that limits the change to a folder.
_DOC_DIRS = frozenset({"doc", "docs", "documentation"})


# Returns: True for a path a documentation task may change: documentation (is_doc_file), a
#   test, or a documentation folder ("docs/").
def _doc_or_test(path: str) -> bool:
    p = path.replace("\\", "/").strip()
    return is_doc_file(p) or is_test_file(p) or p.strip("/").rsplit("/", 1)[-1] in _DOC_DIRS


# Returns: Why a task is documentation-only, or "" when it is not: the agent making the change
#   works as the Documentation role (docs_agent, its words); the files the task names to change
#   (expected_files and new_files) are documentation and tests, at least one documentation; or
#   a criterion stated as shown by the change's scope (records:scope) limits it to such files.
#   Read from the task and the workflow, never from the candidate.
def documentation_task(ticket, *, docs_agent: str = "") -> str:
    if docs_agent:
        return f"the change is made by {docs_agent}, which writes documentation"
    named = [*getattr(ticket, "expected_files", ()), *getattr(ticket, "new_files", ())]
    if named and all(_doc_or_test(f) for f in named) and any(is_doc_file(f) for f in named):
        return "the task names only documentation to change (" + ", ".join(named[:6]) + ")"
    for chk in getattr(ticket, "criteria_checks", ()) or ():
        paths = list(getattr(chk, "paths", ()) or ())
        if getattr(chk, "verify_by", "") == "records:scope" and paths \
                and all(_doc_or_test(q) for q in paths) and not all(is_test_file(q) for q in paths):
            return (f"{chk.id} limits the change to documentation (" + ", ".join(paths[:6])
                    + ")")
    return ""


# Returns: True when the base commit contains a test-shaped file (is_test_file over
#   `git ls-tree -r`), so a scoped command that collected nothing is not read as "no suite".
#   Fails closed: True when the tree cannot be listed. is_test says what a test of the suite is.
def base_has_tests(worktree: Path, base_ref: str, *, git_dir: Path | None = None,
                   is_test=is_test_file) -> bool:
    proc = _git(git_dir or worktree, "ls-tree", "-r", "--name-only", base_ref)
    if proc.returncode != 0:
        return True
    return any(is_test(line.strip())
               for line in proc.stdout.splitlines() if line.strip())


# Three outcomes, not two. "unverified" is a statement about the candidate:
# its own test does not catch the bug it claims to fix. "could_not_run" is a
# statement about the harness: the suite never executed, so the candidate was
# never assessed. Both stop a PR, so collapsing them costs nothing on any single
# run; what it costs is the ability to tell a working gate from a flaky harness
# in the run-over-run numbers, which is the only way to know whether the block
# rate means anything.
# "new_code": every source file the candidate touches is new, so there is no
# earlier version to revert to and the question does not apply. Not a pass by
# itself; the gate says what it is worth.
# "documentation": a documentation task whose candidate changed only
# documentation (and tests): no source change for a test to catch.
EfficacyOutcome = Literal["verified", "unverified", "could_not_run", "new_code", "documentation"]


# One check's answer: outcome (verified, unverified, could_not_run, new_code, documentation), a reason
# sentence, the reverted source files, the last 25 lines of the reverted run's output, the
# already-failing and newly failing test ids as data, and base_has_no_suite (a fact the gate
# weighs, not an outcome).
@dataclass(frozen=True)
class EfficacyResult:
    outcome: EfficacyOutcome
    reason: str
    reverted_files: tuple[str, ...] = ()
    output: str = ""
    # Test ids, kept as data rather than only prose. The gate's exemption list
    # matches against these; parsing them back out of `reason` would make a
    # deterministic check depend on the wording of a sentence.
    already_failing: tuple[str, ...] = ()
    new_failures: tuple[str, ...] = ()
    # The baseline ran at the base commit and collected no tests: this
    # repository had no suite before the candidate. Carried as a fact, not as
    # an outcome: the check still could not run; whether that is excusable is
    # the gate's decision, exactly as `base_is_root` is.
    base_has_no_suite: bool = False

    # True when the outcome is "verified".
    @property
    def verified(self) -> bool:
        return self.outcome == "verified"


# Returns: The result of a git command run with harness.runtime.host_git (the builder's
#   worktree cannot choose its own git or hooks).
def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    # The builder's worktree: its .venv/bin/git or fsmonitor must not decide
    # what "the base version" of a file is.
    return host_git.run(cwd, *args)


# Writes saved file contents back (None removes the file) through harness.runtime.anchored,
#   so a directory the suite replaced with a link is not followed.
# Errors: anchored.UnsafePath or OSError through the anchored writes.
def _restore(worktree: Path, saved: dict[str, bytes | None]) -> None:
    for rel, content in saved.items():
        if content is None:
            anchored.unlink(worktree, rel)
        else:
            anchored.write_bytes(worktree, rel, content)


# Returns: Test ids reported as failing by pytest or unittest (failed: a failing subtest counts
#   for its test) or node --test's spec reporter (else TAP "not ok" lines); empty when the
#   output names none.
def _failing_ids(output: str) -> frozenset[str]:
    ids = set(failed(output))
    ids |= {f"{m.group(1)}::{m.group(2).strip()}" for m in _NODE_FAILED.finditer(output)}
    if not ids:
        ids |= {m.group(1).strip() for m in _TAP_FAILED.finditer(output)}
    return frozenset(ids)


# Returns: Why an exit code means the command could not run: the program named for exit 127
#   ("npm is not installed on this computer, or not on the run's PATH"), else the
#   CANNOT_RUN_CODES reason, else `other`.
def _cannot_run(code: int, command: str, other: str) -> str:
    return (runner_error(code, command) if code == 127 else None) or _CANNOT_RUN_CODES.get(code, other)


# Runs the test command confined (untrusted, kind TESTS) in `cwd`.
# Returns: (exit code, stdout plus stderr); (-1, "timed out after Ns") on timeout.
# Errors: Through harness.runtime.untrusted.run (for example ConfinementRefused).
def _run_suite(command: str, cwd: Path, timeout: int) -> tuple[int, str]:
    try:
        # The candidate's code, confined to its worktree.
        proc = untrusted.run(command, kind=untrusted.TESTS, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {timeout}s"
    output = proc.stdout + proc.stderr
    return proc.returncode, output


# pytest's report of a test file that could not be imported: one section per
# file under "ERRORS", headed "____ ERROR collecting <path> ____", and the
# summary line "Interrupted: <n> error(s) during collection" (exit 2).
_COLLECT_HEADER = re.compile(r"^_+ ERROR collecting (\S+) _+$", re.MULTILINE)
_SECTION_END = re.compile(r"^(?:_{3,} |={3,})", re.MULTILINE)
_COLLECT_INTERRUPTED = re.compile(r"Interrupted: (\d+) errors? during collection")
# The exception lines of a section ("E   ImportError: ..."). A section whose
# exception lines are not all of the two shapes below does not qualify.
_E_EXCEPTION = re.compile(r"^E\s+([A-Za-z_][\w.]*): (.*)$", re.MULTILINE)
# "cannot import name 'x' from 'pkg' (/abs/pkg/__init__.py)". The circular
# import variant ("from partially initialized module") does not match.
_CANNOT_IMPORT = re.compile(
    r"^cannot import name '([A-Za-z_]\w*)' from '([A-Za-z_][\w.]*)'(?: \((.+)\))?$")
# "module 'pkg' has no attribute 'x'" ("partially initialized module" does not match).
_NO_ATTRIBUTE = re.compile(r"^module '([A-Za-z_][\w.]*)' has no attribute '([A-Za-z_]\w*)'$")


# Returns: The dotted module a .py path defines (pkg/__init__.py is pkg).
def _module_of(rel: str) -> str:
    return rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


# Returns: The names a module binds at top level (definitions, assignments, imports, inside
#   top-level if/try/with), or None when it does not parse or has a star import or a module
#   __getattr__.
def _top_level_names(source: bytes) -> frozenset[str] | None:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    names: set[str] = set()

    # Collects names from a block. Returns: False when a star import makes the names unknowable.
    def visit(body: list[ast.stmt]) -> bool:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name == "*":
                        return False
                    names.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                handlers = [h.body for h in getattr(node, "handlers", ())]
                for block in (node.body, getattr(node, "orelse", []),
                              getattr(node, "finalbody", []), *handlers):
                    if not visit(block):
                        return False
        return True

    if not visit(tree.body) or "__getattr__" in names:
        return None
    return frozenset(names)


# Recognizes the test-first shape: the reverted run could not collect the candidate's tests
#   only because they import names the change adds. It qualifies only when pytest exited 2
#   with "Interrupted: N errors during collection" and exactly N "ERROR collecting" sections;
#   each section is for a test file the candidate changed and every exception line is
#   ImportError "cannot import name 'x' from 'm'" or AttributeError "module 'm' has no
#   attribute 'x'"; and m is one of the reverted files whose candidate version binds x at top
#   level while the base version (read from git) does not. ModuleNotFoundError, syntax errors
#   and missing packages never qualify.
# Returns: [(test file, sentence)] for each such import, or None.
def _collection_errors_on_added_names(
    *, code: int, output: str, worktree: Path, base_ref: str, git_dir: Path | None,
    tests: list[str], reverted: list[str], saved: dict[str, bytes | None],
) -> list[tuple[str, str]] | None:
    if code != 2:
        return None
    interrupted = _COLLECT_INTERRUPTED.search(output)
    headers = list(_COLLECT_HEADER.finditer(output))
    if interrupted is None or not headers or int(interrupted.group(1)) != len(headers):
        return None
    by_module: dict[str, list[str]] = {}
    for rel in reverted:
        if rel.endswith(".py"):
            by_module.setdefault(_module_of(rel), []).append(rel)
    names_cache: dict[tuple[str, str], frozenset[str] | None] = {}

    # Returns: The top-level names of a file on the candidate side (saved content) or the base
    #   side (git show), cached; None when unreadable.
    def names(rel: str, side: str) -> frozenset[str] | None:
        key = (rel, side)
        if key not in names_cache:
            if side == "candidate":
                content = saved.get(rel)
            else:
                blob = host_git.run(git_dir or worktree, "show", f"{base_ref}:{rel}",
                                    binary=True)
                content = blob.stdout if blob.returncode == 0 else None
            names_cache[key] = None if content is None else _top_level_names(content)
        return names_cache[key]

    # Returns: The reverted file that defines `module` (preferring the error's path hint), or None
    #   when none or several match.
    def defining_file(module: str, path_hint: str) -> str | None:
        found = [rel for mod, rels in by_module.items()
                 if mod == module or mod.endswith("." + module) for rel in rels]
        if path_hint:
            with contextlib.suppress(ValueError, OSError):
                hinted = Path(path_hint).resolve().relative_to(worktree.resolve()).as_posix()
                if hinted in found:
                    return hinted
        return found[0] if len(found) == 1 else None

    found: list[tuple[str, str]] = []
    for header in headers:
        test_file = header.group(1)
        if test_file not in tests:
            return None
        end = _SECTION_END.search(output, header.end())
        section = output[header.end(): end.start() if end else len(output)]
        exceptions = list(_E_EXCEPTION.finditer(section))
        if not exceptions:
            return None
        for exc in exceptions:
            kind, message = exc.group(1), exc.group(2).strip()
            if kind == "ImportError" and (m := _CANNOT_IMPORT.match(message)):
                name, module, hint = m.group(1), m.group(2), m.group(3) or ""
            elif kind == "AttributeError" and (m := _NO_ATTRIBUTE.match(message)):
                module, name, hint = m.group(1), m.group(2), ""
            else:
                return None
            rel = defining_file(module, hint)
            if rel is None:
                return None
            after, before = names(rel, "candidate"), names(rel, "base")
            if after is None or before is None or name not in after or name in before:
                return None
            found.append((test_file, (f"{test_file} cannot import {name} from {module}, "
                                      f"which this change adds to {rel} (absent at the "
                                      "base commit)")))
    return found


# Replaces each path with its bytes at base_ref (removing paths absent there), through
#   harness.runtime.anchored.
def _write_base(worktree: Path, paths: list[str], base_ref: str,
                git_dir: Path | None = None) -> None:
    for rel in paths:
        blob = host_git.run(git_dir or worktree, "show", f"{base_ref}:{rel}", binary=True)
        if blob.returncode != 0:
            anchored.unlink(worktree, rel)
        else:
            anchored.write_bytes(worktree, rel, blob.stdout)


# A suite as check runs and reads it: here the project's test command. Another kind of suite
# (harness.runtime.rust_tests.Tests) answers the same questions in its own way, with the
# exit codes of this module's rules: 0 passed, 1 a test failed, 5 no test ran, below 0 out of
# time, anything else did not run.
class Suite:

    def __init__(self, command: str) -> None:
        self.command = command

    # Runs it in ``worktree``. Returns: (its exit code, its output).
    def run(self, worktree: Path, timeout: int) -> tuple[int, str]:
        return _run_suite(self.command, worktree, timeout)

    # Returns: Whether the run that ended with ``code`` and ``output`` ran no test at all.
    def nothing(self, code: int, output: str) -> bool:
        return collected_nothing(code, output)

    # Returns: The ids of the tests that ``output`` says failed.
    def failing(self, output: str) -> frozenset[str]:
        return _failing_ids(output)

    # Returns: Why ``code`` means it could not run, else ``other``.
    def cannot_run(self, code: int, other: str) -> str:
        return _cannot_run(code, self.command, other)

    # Returns: Whether file ``path`` of the project is one of its tests.
    def is_test(self, path: str) -> bool:
        return is_test_file(path)

    # Returns: [(test file, sentence)] when the reverted run could not build or collect the tests
    #   only because they use names the change adds, else None
    #   (_collection_errors_on_added_names, whose arguments it takes).
    def added_names(self, **ran) -> list[tuple[str, str]] | None:
        return _collection_errors_on_added_names(**ran)


# The version of the rule check decides by. Raise it whenever check can decide differently for
# the same candidate and inputs (a documentation task's outcome was added at 2; ES module
# tests, *.test.mjs, were counted as tests at 3; failing subtests and unittest's own report
# were read at 4), so that a
# resumed run does not take up a result another rule decided (current).
RULE_VERSION = 4


# Returns: True when rule (a "v<n>:..." key) was made by the current RULE_VERSION.
def current(rule: str) -> bool:
    return str(rule or "").startswith(f"v{RULE_VERSION}:")


# Returns: What check decides from the changed files alone, before anything runs: documentation
#   for a documentation task whose candidate changes documentation and no source; unverified
#   when the candidate adds no test or changes no source. None when the suite must run.
def without_running(files: tuple[str, ...] | list[str], *, test_command: str,
                    documentation: str = "") -> EfficacyResult | None:
    # `--doctest-glob`, `--doctest-modules` and friends can run a README.
    source, tests = partition(files, docs_run="doctest" in test_command)
    docs = [f for f in files if f not in source and f not in tests]

    if documentation and docs and not source:
        # What the task asks for is documentation, and that is all the change
        # is: there is no source for a regression test to fail without.
        return EfficacyResult(
            outcome="documentation",
            reason=(f"a documentation task ({documentation}), and the candidate changed only "
                    "documentation (" + ", ".join(docs[:8]) + ")"
                    + (" and tests" if tests else "")
                    + ", so there is no source change for a regression test to catch"),
        )
    if not tests:
        return EfficacyResult(
            outcome="unverified",
            reason="the candidate added no test, so nothing exercises the change",
        )
    if not source:
        return EfficacyResult(
            outcome="unverified",
            reason=("the candidate changed no source file, only tests"
                    + (" and documentation" if docs else "")),
        )
    return None


# Runs the revert-and-rerun check in `worktree` and restores the tree before returning.
# Inputs: files are the candidate's changed files; test_command runs (baseline, then
#   reverted source, and once more on the candidate in the collection-error case) under
#   harness.runtime.untrusted with `timeout` seconds each; git_dir is where the base commit is
#   read from when the worktree is an export without .git; suite runs and reads the tests (the
#   project's test_command unless given).
#   documentation, when set, is why the task is documentation-only (documentation_task).
# Returns: documentation without running anything when the task is documentation-only and the
#   candidate changes documentation and no source; unverified without running anything when
#   the candidate adds no test or changes no source; new_code when every changed source file
#   is new; could_not_run when the baseline
#   or the reverted run times out, cannot run, or collects nothing (base_has_no_suite only
#   when the base also has no test-shaped file); unverified when the reverted suite passes,
#   fails only on already-failing ids (or names no failing ids), or a link or special file
#   sits where the check writes; verified when a new test id fails with the source reverted,
#   or the reverted run failed only on imports of names the change adds and the same suite
#   collects and passes on the restored candidate. Never verified for an ambiguous outcome.
# Side effects: Rewrites and restores files in the worktree; runs the candidate's tests.
def check(
    *,
    worktree: Path,
    base_ref: str,
    files: tuple[str, ...] | list[str],
    test_command: str,
    timeout: int = 1800,
    git_dir: Path | None = None,
    documentation: str = "",
    suite: Suite | None = None,
) -> EfficacyResult:
    suite = suite or Suite(test_command)
    decided = without_running(files, test_command=test_command, documentation=documentation)
    if decided is not None:
        return decided
    source, tests = partition(files, docs_run="doctest" in test_command)
    docs = [f for f in files if f not in source and f not in tests]

    # Deliberately NOT `git checkout <base> -- <paths>`: that writes the base
    # content into the *index* as well as the working tree, so restoring
    # afterwards with `git checkout -- <paths>` would restore the reverted
    # version and silently destroy the candidate's work. Read the base blobs
    # and write files directly instead, leaving the index untouched.
    saved: dict[str, bytes | None] = {}
    try:
        for rel in (*source, *tests):
            saved[rel] = anchored.read_bytes(worktree, rel)
    except anchored.UnsafePath as exc:
        return EfficacyResult(outcome="unverified", reason=(
            f"the candidate's tree has a link or special file where the check must "
            f"write ({exc}); the check refuses to follow it"))

    # A source file absent at base is new: reverting it removes it, and a test
    # of it then fails to import, which says nothing about a fix. New files
    # stay while the modified ones are reverted; with none modified, the
    # check has no subject.
    new_source = [f for f in source
                  if host_git.run(git_dir or worktree, "cat-file", "-e",
                                  f"{base_ref}:{f}").returncode != 0]
    if len(new_source) == len(source):
        return EfficacyResult(
            outcome="new_code",
            reason=("every source file this change touches is new (" + ", ".join(new_source)
                    + "), so there is no earlier version for its tests to fail against"
                    + (" (documentation changed too: " + ", ".join(docs) + ")" if docs else "")),
        )

    try:
        # 1. Baseline: everything at base. Which tests were already red?
        _write_base(worktree, [*source, *tests], base_ref, git_dir)
        base_code, base_output = suite.run(worktree, timeout)
        if base_code < 0:
            return EfficacyResult(
                outcome="could_not_run",
                reason=f"could not establish a baseline: {base_output}",
                reverted_files=tuple(f for f in source if f not in new_source),
            )
        if suite.nothing(base_code, base_output):
            if base_has_tests(worktree, base_ref, git_dir=git_dir, is_test=suite.is_test):
                # The command selected nothing, but the base commit has a
                # suite. That is a scoping problem (a command pointed at a
                # subdirectory the tests are not in, or are not in yet), and
                # it is not grounds for waiving anything. Refused, and named,
                # because the operator can fix it and nobody can fix it from
                # the gate's output alone.
                return EfficacyResult(
                    outcome="could_not_run",
                    reason=("the test command collected nothing at the base "
                            "commit, but the base commit does contain tests: "
                            "the command selects none of them, so it cannot "
                            "establish a baseline"),
                    reverted_files=tuple(f for f in source if f not in new_source),
                )
            # The base commit has no suite. Revert-and-rerun asks "does this
            # test fail without this fix?", and there is no prior suite for it
            # to have been failing in: the question has no subject. Recorded as
            # the fact it is; `efficacy_check_result` decides what it is worth.
            return EfficacyResult(
                outcome="could_not_run",
                reason=("the base commit has no runnable suite, so there is no "
                        "baseline to revert to"),
                reverted_files=tuple(f for f in source if f not in new_source),
                base_has_no_suite=True,
            )
        if base_code != 0 and base_code not in _GENUINE_FAILURE_CODES:
            detail = suite.cannot_run(base_code, f"exited {base_code}")
            return EfficacyResult(
                outcome="could_not_run",
                reason=f"could not establish a baseline: {detail}",
                reverted_files=tuple(f for f in source if f not in new_source),
            )
        baseline_failures = suite.failing(base_output)

        # 2. Base source, candidate tests, and the candidate's new files.
        # What newly fails?
        _restore(worktree, {t: saved[t] for t in (*tests, *new_source)})
        code, output = suite.run(worktree, timeout)
    except anchored.UnsafePath as exc:
        # Candidate code replaced a directory on a path the check writes with a
        # link or special file. Refused, and the candidate's doing.
        return EfficacyResult(outcome="unverified", reason=(
            f"the candidate's tree has a link or special file where the check must "
            f"write ({exc}); the check refuses to follow it"))
    except OSError as exc:
        return EfficacyResult(outcome="could_not_run", reason=f"could not revert: {exc}")
    finally:
        # Put the candidate's work back, whatever happened above. The tree is
        # the harness's disposable export; a restore it refuses is not worth
        # failing the check over.
        with contextlib.suppress(OSError):
            _restore(worktree, saved)

    tail = "\n".join(output.strip().splitlines()[-25:])

    if code < 0:
        return EfficacyResult(
            outcome="could_not_run",
            reason=f"suite timed out after {timeout}s with the fix reverted",
            reverted_files=tuple(f for f in source if f not in new_source), output=tail,
        )
    if code == 0:
        return EfficacyResult(
            outcome="unverified",
            reason=(
                "the suite still passes with the source change reverted, so the "
                "added test does not exercise the fix"
            ),
            reverted_files=tuple(f for f in source if f not in new_source), output=tail,
        )
    reverted = [f for f in source if f not in new_source]
    added_names = suite.added_names(
        code=code, output=output, worktree=worktree, base_ref=base_ref, git_dir=git_dir,
        tests=tests, reverted=reverted, saved=saved)
    if added_names is not None:
        # The same suite must collect and pass on the candidate itself, with
        # its tree verified to be back as the candidate left it: otherwise
        # the import error could be the tests' own fault.
        try:
            intact = all(anchored.read_bytes(worktree, rel) == content
                         for rel, content in saved.items() if content is not None)
        except (anchored.UnsafePath, OSError):
            intact = False
        cand_code, cand_output = (suite.run(worktree, timeout) if intact
                                  else (-1, "the candidate's tree could not be restored"))
        if cand_code == 0 and not suite.nothing(cand_code, cand_output):
            return EfficacyResult(
                outcome="verified",
                reason=("with the source reverted, the candidate's tests cannot be "
                        "collected only because they import names this change adds: "
                        + "; ".join(s for _f, s in added_names)
                        + ". The same tests collect and pass with the change, so they "
                          "fail without it"),
                reverted_files=tuple(reverted), output=tail,
                new_failures=tuple(sorted({f for f, _s in added_names})),
            )
        return EfficacyResult(
            outcome="could_not_run",
            reason=("could not verify: with the source reverted the tests could not be "
                    "collected (they import names this change adds), and the same suite "
                    "did not pass on the candidate ("
                    + ("its tests failed" if cand_code in _GENUINE_FAILURE_CODES
                       else cand_output if cand_code < 0
                       else suite.cannot_run(cand_code, f"exited {cand_code}")) + ")"),
            reverted_files=tuple(reverted), output=tail,
        )
    if code not in _GENUINE_FAILURE_CODES:
        detail = suite.cannot_run(code, f"the test command exited {code}")
        return EfficacyResult(
            outcome="could_not_run", reason=f"could not verify: {detail}",
            reverted_files=tuple(f for f in source if f not in new_source), output=tail,
        )

    new_failures = suite.failing(output) - baseline_failures
    if not new_failures:
        return EfficacyResult(
            outcome="unverified",
            reason=(
                "with the source reverted the suite fails, but only on tests "
                "that were already failing before this change "
                f"({', '.join(sorted(baseline_failures)) or 'none identified'}); "
                "the candidate's own test did not catch the reverted bug"
            ),
            reverted_files=tuple(f for f in source if f not in new_source), output=tail,
            already_failing=tuple(sorted(baseline_failures)),
        )

    return EfficacyResult(
        outcome="verified",
        reason=(
            "with the source reverted, the candidate's own test fails: "
            + ", ".join(sorted(new_failures))
        ),
        reverted_files=tuple(f for f in source if f not in new_source), output=tail,
        new_failures=tuple(sorted(new_failures)),
    )
