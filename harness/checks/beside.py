# harness/checks/beside.py
# Purpose: The part of a change that is code in another language than the project's own test
#   command runs (Rust kept beside a Python project): which files it is, which suite runs its
#   tests, and one answer out of the suites' answers. Each part's tests have to pass, and each
#   part's source is held to revert-and-rerun with the suite that covers it.
# Used by: harness.host.checks, tests/host/test_rust_beside.py.
#
# A language is one row of LANGUAGES: how its files and packages are told, what in a project's
# test command or build files means that command runs it already, and the module with its suite
# (Tests, a harness.checks.efficacy.Suite with results()). Only packages the change itself
# touches are built, so a repository's other code in that language decides nothing. No model or
# network imports.

from __future__ import annotations

import importlib
import posixpath
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from harness.checks.candidate import tests_detail
from harness.checks.efficacy import EfficacyResult, is_test_file, partition
from harness.checks.environment import language_of, languages_run
from harness.models import SuiteResults


# One language beside a project: its name, its files' endings, the files that name a package
# (the first is the one every package has), what says that a command builds or tests it, and
# the module with its suite.
@dataclass(frozen=True)
class Language:
    name: str
    endings: tuple[str, ...]
    manifests: tuple[str, ...]
    built_by: re.Pattern
    suite: str


LANGUAGES = (
    Language("Rust", (".rs",), ("Cargo.toml", "Cargo.lock"),
             re.compile(r"\b(cargo|maturin|setuptools[-_]rust|napi|wasm-pack|tauri)\b", re.IGNORECASE),
             "harness.runtime.rust_tests"),
)
# The files that say what a test runner does, beside those its command names.
_RUNNER_FILES = {"pytest": ("conftest.py", "tests/conftest.py"),
                 "make": ("GNUmakefile", "makefile", "Makefile"), "just": ("justfile", "Justfile"),
                 "tox": ("tox.ini", "pyproject.toml", "setup.cfg"), "nox": ("noxfile.py",),
                 **{x: ("package.json",) for x in ("npm", "pnpm", "yarn", "bun")}}
# Files that change nothing any code does.
_INERT = (".gitignore", ".gitattributes")
# The language that stands for the project's own test command in the answers below.
PROJECT = ""


# The part of a change one language's suite covers: its files, and the folders of its packages
# ("" for the project's own folder).
@dataclass(frozen=True)
class Part:
    language: Language
    files: tuple[str, ...]
    packages: tuple[str, ...]


# Whether test command ``command`` runs the tests of ``language`` itself; ``read(path)`` gives a
#   file of the project before the change ("" for none), so the change cannot answer this.
# Returns: True; False when it does not; None when it may: a file it runs by names the
#   language's tools.
def runs(command: str, language: Language, read: Callable[[str], str]) -> bool | None:
    if language.name in languages_run(command) or language.built_by.search(command):
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    named = [f for w in words for f in _RUNNER_FILES.get(posixpath.basename(w), ())]
    named += [posixpath.normpath(w) for w in words if re.fullmatch(r"[\w./-]+", w)
              and not w.startswith(("/", "-", ".."))]
    return None if any(language.built_by.search(read(f)) for f in dict.fromkeys(named)) else False


# Returns: The folder of the package of ``language`` that file ``path`` is in: the nearest one
#   above it with a manifest, but for one kept among tests (a fixture); None for none.
def _package(path: str, tree: Path, language: Language) -> str | None:
    folder = posixpath.dirname(path)
    while True:
        manifest = posixpath.join(folder, language.manifests[0])
        at = tree / manifest
        if at.is_file() and not at.is_symlink() and not is_test_file(manifest):
            return folder
        if not folder:
            return None
        folder = posixpath.dirname(folder)


# Splits the changed ``files`` of the project at ``tree`` (before anything ran in it) into the
#   project's own and what ``language``'s suite covers: the code and manifests of its packages;
#   whatever else is in such a package's folder; and files that are no code in the top folder
#   that holds it (its log, its rules) or that change nothing (.gitignore). Code in another
#   language in a package's folder (its Python wrapper) stays the project's when the change
#   touches more of the project than that, whose tests are then to show it.
# Returns: (the project's files, the Part or None when the change touches no such package).
def split(files: tuple[str, ...] | list[str], tree: Path,
          language: Language) -> tuple[list[str], Part | None]:
    at = {f: _package(f, tree, language) for f in files
          if f.endswith(language.endings) or posixpath.basename(f) in language.manifests}
    own = [f for f, folder in at.items() if folder is not None]
    if not own:
        return list(files), None
    packages = sorted({at[f] for f in own})
    inside = tuple(f"{p}/" for p in packages if p)
    near = tuple(f"{p.split('/', 1)[0]}/" for p in packages if p)
    project, wrappers = [], []
    for f in (f for f in files if f not in own):
        if language_of(f):
            (wrappers if f.startswith(inside) else project).append(f)
        elif f.startswith(near) or posixpath.basename(f) in _INERT:
            own.append(f)
        else:
            project.append(f)
    (project if any(partition(project)) else own).extend(wrappers)
    return project, Part(language, tuple(own), tuple(packages))


# Returns: The suite of ``part`` (a Tests of its language's module) for the change exported at
#   ``tree``, keeping what it builds and fetches in ``work``.
def suite_of(part: Part, tree: Path, work: Path):
    return importlib.import_module(part.language.suite).Tests(
        packages=part.packages, files=part.files, tree=tree, work=work)


# ------------------------------------------------------------------ one answer of several

# Returns: What the suite of ``language`` (PROJECT, or a Language's name) is called.
def named(language: str) -> str:
    return f"the {language} tests" if language else "the project's tests"


# Returns: What came of the suite of ``language``, in one line.
def _said(language: str, r: SuiteResults) -> str:
    said = "passed" if r.passed and not r.collected_nothing else tests_detail(r)
    if r.failing_tests and not r.passed:
        said += ": " + ", ".join(r.failing_tests[:10])
    return f"{named(language)} ({r.command}): {said}"


# Returns: The results of a change's suites ``ran`` ([(language, results)], the project's first) as
#   one: passed when every one passed and ran a test; its command is the project's, its summary
#   names each, those that did not pass last.
def together(ran: list[tuple[str, SuiteResults]]) -> SuiteResults:
    good = [r.passed and not r.collected_nothing for _n, r in ran]
    counts: dict[str, int] = {}
    for _n, r in ran:
        for k, v in r.counts.items():
            counts[k] = counts.get(k, 0) + v
    bad = next((r for (_n, r), ok in zip(ran, good, strict=True) if not ok), ran[0][1])
    order = sorted(range(len(ran)), key=lambda k: not good[k])
    return SuiteResults(
        passed=all(good), command=ran[0][1].command,
        summary="\n\n".join(f"{_said(*ran[k])}\n{ran[k][1].summary}" for k in order),
        reran_after_failure=any(r.reran_after_failure for _n, r in ran),
        flaky_suspected=any(r.flaky_suspected for _n, r in ran),
        failing_tests=tuple(dict.fromkeys(t for _n, r in ran for t in r.failing_tests)),
        collected_nothing=any(r.collected_nothing for _n, r in ran),
        runner_error=next((r.runner_error for _n, r in ran if r.runner_error), ""),
        exit_code=bad.exit_code, counts=counts, attempts=max(r.attempts for _n, r in ran),
        output="\n\n".join(f"{named(n)}:\n{r.output}" for n, r in ran))


# Returns: The tests check's answer for the suites ``ran``: (whether each passed, why, those that
#   did not first).
def tests_check(ran: list[tuple[str, SuiteResults]]) -> tuple[bool, str]:
    return (all(r.passed and not r.collected_nothing for _n, r in ran),
            "; ".join(_said(n, r) for n, r in sorted(
                ran, key=lambda x: x[1].passed and not x[1].collected_nothing)))


# Returns: The revert-and-rerun answers of a change's parts as one (``shown``: [(language,
#   its answer)]): the one that counts most against the change, so nothing one part was shown
#   to do covers another. An answer the gate may excuse (tests that failed before the change)
#   comes after one it never does.
def efficacy(shown: list[tuple[str, EfficacyResult]]) -> EfficacyResult:

    # Returns: Where answer ``e`` stands, the worst first.
    def rank(e: EfficacyResult) -> int:
        if e.outcome == "unverified":
            return 2 if e.already_failing else 0
        if e.outcome == "could_not_run":
            return 3 if e.base_has_no_suite else 1
        return 4 if e.outcome == "new_code" else 5

    name, worst = min(shown, key=lambda x: rank(x[1]))
    if len(shown) == 1:
        return worst
    same = [e for _n, e in shown if rank(e) == rank(worst)]
    return replace(worst, reason=f"{named(name)}: {worst.reason}" if rank(worst) < 3 else "; ".join(
        f"{named(n)}: {e.reason}" for n, e in shown),
        already_failing=tuple(sorted({t for e in same for t in e.already_failing})))


__all__ = ("LANGUAGES", "PROJECT", "Language", "Part", "efficacy", "named", "runs", "split", "suite_of",
           "tests_check", "together")
