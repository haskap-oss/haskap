# harness/runtime/greenfield.py
# Purpose: Creates a new git repository with an initial commit so a run can start a project.
# Used by: harness.cli, harness.agents.sdk_stages.
# Creates a base for a new project. The efficacy check reverts a candidate's source and
# tests to a base commit and reruns the suite, so a run needs a base: this creates a real
# repository with a real initial commit, and the run that follows is an ordinary run.
# The first commit holds no behaviour, so a first round has nothing for revert-and-rerun to
# measure. A root base is not an exemption from the efficacy check: exemptions are decided
# in harness.pipeline.exemption_reason and efficacy_check_result; whether the base is the
# root commit is only recorded (base_is_root).

from __future__ import annotations

import re
import subprocess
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
    "README.md": "# {name}\n\nCreated by the harness. The first commit is "
                 "deliberately empty of behaviour.\n",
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


# Returns whether ref has no parent commit (rev-parse ref^ fails).
# Also True when ref does not resolve or git fails. Used by harness.agents.sdk_stages to
# record base_is_root. Asked of the repository, not of the diff: a candidate controls its
# diff but not whether the commit it was cut from has a parent.
def is_root_commit(repo: Path, ref: str = "HEAD") -> bool:
    return _git(Path(repo), "rev-parse", f"{ref}^").returncode != 0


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
# not resolve writes the missing _SEED files, sets repository-local user.email and user.name
# when unset, and commits everything. Runs git on the host.
# Idempotent: an existing repository with a commit is returned unchanged.
def ensure(*, objective: str, root: Path, name: str | None = None) -> Path:
    root = Path(root).expanduser()
    path = root / (name or slug_for(objective))
    path.mkdir(parents=True, exist_ok=True)

    if not (path / ".git").exists():
        _git(path, "init", "--quiet")
    if has_commits(path):
        return path

    for rel, body in _SEED.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(body.format(name=path.name), encoding="utf-8")

    # Identity is set on the repository so the commit does not depend on the
    # operator having configured a global one; a run that fails at `git commit`
    # because of an unset user.email is a confusing first experience.
    if not _git(path, "config", "user.email").stdout.strip():
        _git(path, "config", "user.email", "harness@localhost")
    if not _git(path, "config", "user.name").stdout.strip():
        _git(path, "config", "user.name", "haskap harness")

    _git(path, "add", "-A")
    _git(path, "commit", "--quiet", "-m",
         "Initial commit\n\nCreated by the harness so there is a base to diff "
         "and revert against.")
    return path
