# harness/checks/environment.py
# Purpose: Finds the likely test command of a repository from what is in it, and says which
#   languages a test command runs the tests of.
# Used by: harness.host.checks, harness.checks.beside, harness.ui.host_runs.
# Found by the harness rather than asked of the person. Bounded: a file walk capped by
# count and a few small files read. No model calls, nothing written, nothing run from the
# repository.

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

# Never the repository's own: version control, environments, dependencies,
# build output, and Haskap's data folder in its own checkout.
_SKIP = {".git", ".venv", "venv", "node_modules", "vendor", "__pycache__", "build", "dist",
         "haskap-data"}
_LANG = {".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript",
         ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".rb": "Ruby",
         ".html": "HTML", ".css": "CSS"}
_MAX_FILES = 3000


# Returns: (the number of test files, up to four main languages, most files first) of the
#   repository: at most _MAX_FILES files walked, skipped folders never entered, symlinks not
#   followed, a stable order.
def _shape(repo: Path) -> tuple[int, list[str]]:
    langs: Counter[str] = Counter()
    files = tests = 0
    # Skipped folders are never entered (a virtualenv or node_modules can hold
    # tens of thousands of files that the cap, which counts only the files
    # read, would not bound), symbolic links are not followed, and the order
    # is the same every time.
    for here, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP)
        for n in sorted(names):
            if not os.path.isfile(os.path.join(here, n)):
                continue
            files += 1
            langs[_LANG.get(os.path.splitext(n)[1].lower(), "")] += 1
            name = n.lower()
            if name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js",
                                                         ".test.ts", ".test.mjs",
                                                         ".test.cjs")):
                tests += 1
            if files >= _MAX_FILES:
                break
        if files >= _MAX_FILES:
            break
    langs.pop("", None)
    return tests, [name for name, _ in langs.most_common(4)]


# ---------------------------------------------------------------------------
# How a repository's tests run, from what is in it.

_PYTEST_FILES = ("pytest.ini", "conftest.py", "tests/conftest.py", "tox.ini")
_NPM_PLACEHOLDER = 'echo "Error: no test specified" && exit 1'
# The package manager a lockfile shows: (lockfile, runner, command); npm when none is there.
_JS_MANAGERS = (("pnpm-lock.yaml", "pnpm", "pnpm test"), ("yarn.lock", "yarn", "yarn test"),
                ("bun.lockb", "bun", "bun test"), ("bun.lock", "bun", "bun test"))


# Returns: A file's text (invalid bytes replaced), at most `cap` characters; "" when unreadable.
def _read(p: Path, cap: int = 200_000) -> str:
    try:
        return p.read_text(errors="replace", encoding="utf-8")[:cap]
    except OSError:
        return ""


# The languages each test runner runs the tests of.
_RUNS = {"pytest": {"Python"}, "unittest": {"Python"}, "go": {"Go"}, "cargo": {"Rust"},
         **{x: {"JavaScript", "TypeScript"}
            for x in ("npm", "pnpm", "yarn", "bun", "node", "vitest", "jest")}}


# Returns: The programming language of file ``path`` by its name, "" for any other file.
def language_of(path: str) -> str:
    said = _LANG.get(os.path.splitext(path)[1].lower(), "")
    return "" if said in ("HTML", "CSS") else said


# Returns: The languages test command ``command`` runs the tests of; an empty set when it does not
#   say (a script, make, several commands in one).
def languages_run(command: str) -> set[str]:
    if any(x in command for x in ("&", ";", "|", "$", "`", "\n")):
        return set()
    found = [_RUNS[w] for w in (os.path.basename(x) for x in command.split()) if w in _RUNS]
    return set(found[0]) if len(found) == 1 else set()


# Finds the test command this repository's contents support, checking pytest evidence first,
#   then the JavaScript package manager the lockfile shows (npm without one; a real
#   scripts.test), go.mod and Cargo.toml.
# Returns: {"command", "runner", "source", "evidence", "runtime"}; source "detected" with the
#   evidence; "default" (command `default`) for a Python or empty repository with nothing to
#   detect; "none" with command "" otherwise.
def detect_test_command(repo: Path, default: str) -> dict:
    import json

    repo = Path(repo)
    test_files, languages = _shape(repo)
    evidence: list[str] = []
    for name in _PYTEST_FILES:
        if (repo / name).exists():
            evidence.append(name)
    pyproject = _read(repo / "pyproject.toml")
    if "[tool.pytest" in pyproject:
        evidence.append("pyproject.toml [tool.pytest]")
    if "[tool:pytest]" in _read(repo / "setup.cfg"):
        evidence.append("setup.cfg [tool:pytest]")
    # Configured for pytest (its own files or sections), as against only Python test files or
    # pytest named in a requirements file, which a JavaScript project may also carry.
    configured = bool(evidence)
    for req in sorted(repo.glob("requirements*.txt"))[:5]:
        if "pytest" in _read(req).lower():
            evidence.append(f"pytest in {req.name}")
    if test_files and "Python" in languages:
        n = test_files
        evidence.append(f"{n} test file{'' if n == 1 else 's'} named test_*.py or *_test.py")
    js = None
    pkg = _read(repo / "package.json")
    if pkg:
        try:
            script = str((json.loads(pkg).get("scripts") or {}).get("test") or "")
        except ValueError:
            script = ""
        if script and script.strip() != _NPM_PLACEHOLDER:
            _, runner, command = next(
                (m for m in _JS_MANAGERS if (repo / m[0]).exists()), (None, "npm", "npm test"))
            js = {"command": command, "runner": runner, "source": "detected",
                  "evidence": [f"package.json scripts.test: {script[:80]}"], "runtime": runner}
    # A project's own test script wins over Python files that are not set up for pytest.
    if js is not None and not configured:
        return js
    if evidence:
        return {"command": default, "runner": "pytest", "source": "detected",
                "evidence": evidence, "runtime": "python3"}
    if js is not None:
        return js
    if (repo / "go.mod").exists():
        return {"command": "go test ./...", "runner": "go", "source": "detected",
                "evidence": ["go.mod"], "runtime": "go"}
    if (repo / "Cargo.toml").exists():
        return {"command": "cargo test", "runner": "cargo", "source": "detected",
                "evidence": ["Cargo.toml"], "runtime": "cargo"}
    if not languages or languages == ["Python"] or "Python" in languages[:1]:
        # Nothing to detect, in a Python or empty repository: the default runs
        # the tests the task will create. Said as a default.
        return {"command": default, "runner": "pytest", "source": "default",
                "evidence": [], "runtime": "python3"}
    return {"command": "", "runner": "", "source": "none", "evidence": [], "runtime": ""}
