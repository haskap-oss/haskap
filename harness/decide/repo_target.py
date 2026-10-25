# harness/decide/repo_target.py
# Purpose: Lists every problem with a target repository (not git, not the root, the harness itself, no test runner) before a run.
# Used by: harness.cli (preflight, `harness check-target`), harness.ui.server.
# Checked at preflight, before any model call and before a worktree exists, because each of
# these fails much less legibly later (a git error inside a builder, an efficacy check that
# could not run, a snapshot root inside the repository that breaks blind review). It runs
# git and, when asked, the configured test runner's `--version`: the runner is the target's
# own code, so it runs confined (harness.runtime.untrusted, kind PROBES, the repository
# read-only). Preflight probes it inside the sandbox; the UI, which holds the GitHub token,
# asks a sandboxed `harness check-target` instead.

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from harness.config import harness_root as _harness_root
from harness.runtime import host_git, untrusted


# One problem: a stable `check` id, what is wrong (`detail`) and how to fix it (`fix`).
@dataclass(frozen=True)
class Problem:
    check: str
    detail: str
    fix: str


# Returns: The result of a git command in the repository (harness.runtime.host_git, 60 s timeout).
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return host_git.run(repo, *args, timeout=60)


# Re-exported from harness.config rather than re-derived from this file's
# location: a wrong root here would fail quietly, by no longer recognising the
# harness as a target and so accepting it as a valid default.
harness_root = _harness_root


# Lists every problem with the target, not only the first: the harness's own checkout (unless
#   allow_self), not a git repository or not its root, a snapshot or archive root inside the
#   repository, an unreadable or empty test_command, and (with probe_runner) a runner that
#   cannot be executed or whose `--version` fails. A repository with no commits is accepted.
# Returns: The problems; a path that does not exist or is not a directory is returned alone.
# Errors: Through harness.runtime.untrusted.run (for example ConfinementRefused) when the
#   probe cannot be started confined; OSError from executing the runner is reported as a problem.
def check(*, repo_path: Path, snapshot_root: Path, archive_root: Path,
          test_command: str, allow_self: bool = False,
          probe_runner: bool = True) -> list[Problem]:
    out: list[Problem] = []
    repo = Path(repo_path)

    # `repo_path: "."` in the shipped config plus a command run from this
    # directory means forgetting the flag targets the harness, and succeeds,
    # spending real money and leaving a real branch on the wrong repository.
    # A banner naming it is not enough, because a banner is only read by
    # someone who already suspects.
    #
    # Refused here rather than by removing the default: tests load the shipped
    # config to read gate rules and model wiring, none of which cares what
    # repository is configured. This refuses the specific accident instead,
    # and `--self` turns working on the harness with the harness into a
    # decision rather than an omission.
    if not allow_self and repo.resolve() == harness_root():
        out.append(Problem(
            "target_is_the_harness",
            f"{repo} is this harness's own repository",
            "pass --repo (or REPO=) to name another checkout, or --self if "
            "working on the harness is what you meant"))

    if not repo.exists():
        return [Problem("repo_exists", f"{repo} does not exist",
                        "pass --repo /path/to/a/checkout")]
    if not repo.is_dir():
        return [Problem("repo_is_a_directory", f"{repo} is not a directory",
                        "pass --repo /path/to/a/checkout")]

    inside = _git(repo, "rev-parse", "--show-toplevel")
    if inside.returncode != 0:
        out.append(Problem(
            "repo_is_git", f"{repo} is not a git repository",
            "run `git init` there, or pass --repo pointing at a checkout"))
    else:
        top = Path(inside.stdout.strip())
        if top != repo.resolve():
            out.append(Problem(
                "repo_is_the_root",
                f"{repo} is inside the repository at {top}, not its root",
                f"pass --repo {top}"))
        # A repository with no commits is accepted: its working copy starts
        # from an empty base commit the harness makes there (repo_copy), so
        # a new project needs no initial commit from the person.

    # Containment is also a config validator, but it raises on load with a
    # message about YAML fields. Repeated here so someone who chose the target
    # is told about the target.
    for name, root in (("snapshot_root", snapshot_root),
                       ("archive_root", archive_root)):
        root = Path(root)
        if root == repo.resolve() or repo.resolve() in root.parents:
            out.append(Problem(
                f"{name}_outside_repo",
                f"{name} is {root}, which is inside {repo}",
                f"set {name} to a path outside the repository"))

    # The suite runs as `/bin/sh -c <test_command>`, so leading assignments
    # (`PYTHONPATH=src python -m pytest`, what a src-layout project needs) are
    # the shell's, not the runner: they are skipped to find the program.
    try:
        words = shlex.split(test_command)
    except ValueError as exc:
        # An unclosed quote: reported as a problem with the setting, like the
        # others, not raised.
        out.append(Problem("test_command_set",
                           f"test_command cannot be read as a command ({exc}): {test_command!r}",
                           "close the quote in test_command in the config"))
        return out
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        words.pop(0)
    runner = words[:1]
    if not runner:
        out.append(Problem("test_command_set", "test_command is empty",
                           "set test_command in the config"))
    elif probe_runner:
        fix = (f"install {runner[0]} in that repository's environment, or set "
               "test_command to the runner it uses")
        try:
            # The target's own runner: confined, and the repository itself
            # read-only to it.
            probe = untrusted.run([*runner, "--version"], kind=untrusted.PROBES, cwd=repo,
                                  cwd_writable=False, timeout=120)
        except OSError as exc:
            # Without a shell a missing binary raises here rather than exiting
            # 127. Unhandled, the module whose whole job is to report problems
            # readably would instead raise a traceback about one of them.
            out.append(Problem(
                "test_command_runs",
                f"`{runner[0]}` could not be executed in {repo}: {exc}", fix))
        else:
            if probe.returncode != 0:
                detail = (probe.stderr or probe.stdout or "").strip().splitlines()
                out.append(Problem(
                    "test_command_runs",
                    f"`{runner[0]} --version` failed in {repo}"
                    + (f": {detail[-1][:120]}" if detail else ""), fix))
    return out


# Returns: The problems as indented plain text for the terminal.
def format_problems(problems: list[Problem], *, repo_path: Path) -> str:
    lines = [f"target repository: {repo_path}", ""]
    for p in problems:
        lines.append(f"  {p.check}")
        lines.append(f"    {p.detail}")
        lines.append(f"    fix: {p.fix}")
    return "\n".join(lines)
