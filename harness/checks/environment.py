# harness/checks/environment.py
# Purpose: Finds the repository's shape, the machine's runtimes and the likely test command for the spec agent's input.
# Used by: harness.host.checks, harness.ui.host_runs, harness.ui.server, harness.agents.spec and
#   harness.agents.dev_tools (the last two by its earlier name, harness.decide.environment).
# What the spec agent is told about the repository and the builders' tools, found by the
# harness rather than asked of the person. Bounded: a file walk capped by count, a few
# shutil.which lookups, a check for Haskap's uv and one git query (through
# harness.runtime.host_git). No model calls, nothing written, nothing run from the repository.

from __future__ import annotations

import os
import shutil
from collections import Counter
from pathlib import Path

from harness.runtime import host_git

# Never the repository's own: version control, environments, dependencies,
# build output, and Haskap's data folder in its own checkout.
_SKIP = {".git", ".venv", "venv", "node_modules", "vendor", "__pycache__", "build", "dist",
         "haskap-data"}
_MANIFESTS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "package.json",
              "go.mod", "Cargo.toml", "Gemfile", "pom.xml", "build.gradle")
_RUNTIMES = ("python3", "node", "npm", "npx", "go", "cargo", "java", "ruby")
_LANG = {".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript",
         ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".rb": "Ruby",
         ".html": "HTML", ".css": "CSS"}
_MAX_FILES = 3000


# Returns: The repository's shape and this machine's runtimes: root, whether HEAD exists,
#   file and test-file counts (at most _MAX_FILES files walked, skipped folders never
#   entered, symlinks not followed, a stable order), up to four main languages, manifests,
#   test_command as given, which runtimes are on PATH, and whether a per-run Python
#   environment can be made (uv is available).
def facts(repo: Path, test_command: str) -> dict:
    repo = Path(repo)
    committed = host_git.run(repo, "rev-parse", "--verify", "HEAD").returncode == 0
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
    return {
        "root": str(repo.resolve()),
        "committed": committed,
        "files": files,
        "languages": [name for name, _ in langs.most_common(4)],
        "manifests": [m for m in _MANIFESTS if (repo / m).exists()],
        "test_files": tests,
        "test_command": test_command,
        "runtimes": {r: bool(shutil.which(r)) for r in _RUNTIMES},
        # Whether a run here gets its own Python environment
        # (harness.runtime.run_python): uv is what makes it.
        "run_python": _has_uv(),
    }


# Returns: True when Haskap's uv is available (harness.runtime.toolchains.uv).
def _has_uv() -> bool:
    from harness.runtime import toolchains

    return toolchains.uv() is not None


# Returns: The facts as the ENVIRONMENT section of the spec agent's input.
def describe(f: dict) -> str:
    have = [r for r, ok in f["runtimes"].items() if ok]
    lacking = [r for r, ok in f["runtimes"].items() if not ok]
    lines = [
        "ENVIRONMENT (found by the harness, not said by the person):",
        *([(f"- REPOSITORY: {f['root']} -- the root your file tools read, read only. Give "
            "them paths relative to it ('.' is the root); any other working directory your "
            "environment names is not the repository.")] if f.get("root") else []),
        (f"- Repository: {f['files']} file(s)" if f["committed"] else
         "- Repository: no commits yet (an empty repository; the harness makes an "
         "empty base commit before building)")
        + (f", mainly {', '.join(f['languages'])}" if f["languages"] else "") + ".",
        f"- Dependency manifests: {', '.join(f['manifests']) or 'none'}.",
        f"- Test files: {f['test_files']}. Configured test command: {f['test_command']}.",
        f"- On this machine: {', '.join(have) or 'none of the usual runtimes'}"
        + (f"; not found: {', '.join(lacking)}" if lacking else "") + ".",
    ]
    if f.get("run_python"):
        lines.append("- Python packages: each run has its own Python environment; its agents "
                     "install what the work needs (`uv pip install`), Haskap installs what the "
                     "repository declares, and the final checks run in it.")
    return "\n".join(lines)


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
        return p.read_text(errors="replace")[:cap]
    except OSError:
        return ""


# Finds the test command this repository's contents support, checking pytest evidence first,
#   then the JavaScript package manager the lockfile shows (npm without one; a real
#   scripts.test), go.mod and Cargo.toml.
# Returns: {"command", "runner", "source", "evidence", "runtime"}; source "detected" with the
#   evidence; "default" (command `default`) for a Python or empty repository with nothing to
#   detect; "none" with command "" otherwise.
def detect_test_command(repo: Path, default: str) -> dict:
    import json

    repo = Path(repo)
    f = facts(repo, default)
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
    if f["test_files"] and "Python" in f["languages"]:
        n = f["test_files"]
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
    if not f["languages"] or f["languages"] == ["Python"] or "Python" in f["languages"][:1]:
        # Nothing to detect, in a Python or empty repository: the default runs
        # the tests the task will create. Said as a default.
        return {"command": default, "runner": "pytest", "source": "default",
                "evidence": [], "runtime": "python3"}
    return {"command": "", "runner": "", "source": "none", "evidence": [], "runtime": ""}


# How the application under test starts is not found here: it is resolved
# from each candidate when it is checked (harness.specialists.launch).
