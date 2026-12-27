# harness/runtime/greenfield.py
# Purpose: Creates a new git repository with an initial commit so a run can start a project.
# Used by: harness.cli, harness.ui.plan_runs.
# Creates a base for a new project. The efficacy check reverts a candidate's source and
# tests to a base commit and reruns the suite, so a run needs a base: this creates a real
# repository with a real initial commit, and the run that follows is an ordinary run.
# The first commit holds no behaviour, so a first round has nothing for revert-and-rerun to
# measure. Whether the base is the root commit is only recorded (base_is_root).

from __future__ import annotations

import re
import subprocess
import time
import unicodedata
from pathlib import Path

from harness.runtime import host_git

_SLUG = re.compile(r"[\W_]+")
_STOP = {"a", "an", "the", "to", "for", "of", "and", "in", "on", "with",
         "that", "this", "build", "create", "make", "write", "add"}

# The initial commit. Enough for the configured runner to find a suite and
# report "no tests" rather than "no such directory", and nothing else: the
# harness does not get an opinion about the project's design, only about there
# being a commit to diff against.
_SEED = {
    "README.md": "# {name}\n",
    ".gitignore": "__pycache__/\n*.pyc\n.venv/\n.pytest_cache/\n",
    "tests/.gitkeep": "",
}


# Makes a short, readable directory name from the objective text.
# Returns: Up to four lowercase words (letters and digits of any language) joined by "-", the rest
# removed and
# common filler words and verbs (_STOP) dropped; fallback when nothing is left.
# Not unique on purpose: the same objective maps to the same directory, so spec and run
# against one objective reuse it.
def slug_for(objective: str, *, fallback: str = "project") -> str:
    # (Letters of every language stay: a folder may be named "数据-分析"; accents stay too.)
    words = [w for w in _SLUG.sub(" ", unicodedata.normalize("NFKC", objective).casefold()).split()
             if w and w not in _STOP]
    slug = "-".join(words[:4])
    return slug or fallback


# Runs git in cwd through host_git.run and returns the CompletedProcess (never raises on a non-zero exit).
def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return host_git.run(cwd, *args)


# Returns whether HEAD resolves in repo (False also when git fails or repo is not a repository).
def has_commits(repo: Path) -> bool:
    out = _git(Path(repo), "rev-parse", "--verify", "HEAD")
    return out.returncode == 0


# Returns a new, git-initialised project in root named from objective: slug_for(objective), or
# the first of slug-2, slug-3, ... that is not taken, so it is never an existing project.
# Side effects and errors: as ensure.
def fresh(*, objective: str, root: Path) -> Path:
    root = Path(root).expanduser()
    base = slug_for(objective)
    name, n = base, 1
    while (root / name).exists():
        n += 1
        name = f"{base}-{n}"
    return ensure(objective=objective, root=root, name=name)


# Returns a git repository with at least one commit, creating it when needed.
# Inputs: root is the projects folder (~ expanded); name overrides slug_for(objective).
# Returns: The repository path, root / (name or slug_for(objective)).
# Errors: OSError from creating folders or seed files; subprocess errors through host_git.run
# (for example a timeout). A failing git command is not detected: the path is returned anyway.
# Side effects: Creates the folder, runs git init when there is no .git, and when HEAD does
# not resolve writes the missing _SEED files and commits everything, by the person
# (harness.github.person), whose identity is given to that one command. Runs git on the host.
# Idempotent: an existing repository with a commit is returned unchanged, but for the name Haskap
# once wrote to its configuration (person.drop_old).
def ensure(*, objective: str, root: Path, name: str | None = None) -> Path:
    from harness.github import identity, person

    root = Path(root).expanduser()
    path = root / (name or slug_for(objective))
    path.mkdir(parents=True, exist_ok=True)

    if not (path / ".git").exists():
        _git(path, "init", "--quiet")
    person.drop_old(path)
    if has_commits(path):
        return path

    for rel, body in _SEED.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(body.format(name=path.name), encoding="utf-8")

    _git(path, "add", "-A")
    # (Given to this one command: with none configured, git would refuse to commit.)
    host_git.run(path, "commit", "--quiet", "-m", "Initial commit",
                 extra_env=identity.commit_env(person.of(path), f"@{int(time.time())} +0000"))
    return path
