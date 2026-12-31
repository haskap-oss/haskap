# adapters/pr_agent_adapter/shim/haskap_pr_agent.py
# Purpose: Runs pr-agent's review, description, code suggestions or answer to a question on
#   the run's change, unmodified, in its documented plain-diff mode (python -m pr_agent.cli
#   --diff-file ... --output ... --json-output ... review|describe|improve|ask "<question>"), which reads a diff, calls its model and writes its
#   result to files and stdout: no code host, no token, nothing published. The change is the
#   diff given, else the working copy's uncommitted changes (untracked files included), else
#   its last commit, read with git under settings that run nothing of the reviewed
#   repository's own (its filter drivers, external diff and text conversion commands, file
#   system monitor are off). pr-agent runs in the working copy (read-only), so it reads each
#   changed file whole, as its plain-diff mode does. Its command line is started through
#   haskap_pr_agent_steps.py, which says on its output as each of its steps begins.
# Used by: adapters/pr_agent_adapter/runner.py (run inside the entry's jail with its own
#   Python: python -I haskap_pr_agent.py TOOL WORKSPACE OUT SCRATCH [--diff D] [--task T]).
#
# Exit codes: pr-agent's own; 3 when there is no change to review; 4 when `ask` is given no
#   question (the task is the question); 5 when its local git provider's tools cannot compare
#   the working copy's branch with its base (uncommitted changes, no such base).

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

# Git with nothing of the user's or the system's configuration, never waiting for a person,
# taking no lock in the (read-only) repository.
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat"}
MAX_DIFF = 2_000_000
# The git it runs: by name, or on Windows (where the jail's PATH holds none) the one its runner
# names (HASKAP_GIT).
GIT = os.environ.get("HASKAP_GIT") or "git"
# Its command line, saying as each of its steps begins.
CLI = (sys.executable, str(Path(__file__).resolve().parent / "haskap_pr_agent_steps.py"))
# Its output files, by tool.
OUTPUTS = {"review": ("review.md", "review.json"),
           "describe": ("description.md", "description.json"),
           "improve": ("improvements.md", "improvements.json"),
           # Its plain-diff mode writes no JSON for ask.
           "ask": ("answer.md", "")}
# Where each tool takes extra instructions from the task (ask takes the task as its question).
EXTRA = {"review": "pr_reviewer", "describe": "pr_description", "improve": "pr_code_suggestions"}
# Its tools that its plain-diff mode does not run, which need its local git provider (the
# working copy's branch against its base, as LocalGitProvider compares them), by entry point:
# (its command, its output file, the provider's setting naming the file it writes it to, the
# settings section its extra instructions are in).
LOCAL_TOOLS = {"changelog": ("update_changelog", "changelog.md", "review_path",
                             "pr_update_changelog"),
               "docs": ("add_docs", "docs.md", "improve_path", "pr_add_docs"),
               "labels": ("generate_labels", "labels.md", "review_path", "pr_description")}
# The base its branch is compared with when the task names none: the first of these the
# working copy has.
DEFAULT_BASES = ("main", "master")


def _git(repo: Path, safe: list[str], *args: str) -> tuple[str, int]:
    # (Read as bytes: as text, a lone carriage return in a file would become a line of the patch without a mark.)
    out = subprocess.run([GIT, "-C", str(repo), *safe, *args], capture_output=True,
                         env={**os.environ, **GIT_ENV}, stdin=subprocess.DEVNULL, check=False)
    return out.stdout.decode("utf-8", "replace"), out.returncode


# Returns: The -c settings that keep git from running any program the repository at REPO
#   configures while it diffs.
def safe_settings(repo: Path) -> list[str]:
    safe = ["-c", "core.fsmonitor=false", "-c", "safe.directory=*",
            "-c", "core.attributesFile=/dev/null"]
    listed, _ = _git(repo, safe, "config", "-z", "--get-regexp", r"^filter\.")
    for row in listed.split("\0"):
        key = row.split("\n", 1)[0]
        m = re.fullmatch(r"filter\.(.+)\.(clean|smudge|process|required)", key)
        if m:
            name = m.group(1)
            safe += ["-c", f"filter.{name}.clean=", "-c", f"filter.{name}.smudge=",
                     "-c", f"filter.{name}.process=", "-c", f"filter.{name}.required=false"]
    return safe


# Returns: The working copy's change: its uncommitted changes against HEAD with every
#   untracked file as added, else its last commit; "" when there is none.
def workspace_change(workspace: Path) -> str:
    if not (workspace / ".git").exists():
        return ""
    safe = safe_settings(workspace)
    flags = ["--no-ext-diff", "--no-textconv", "--no-color"]
    head, code = _git(workspace, safe, "rev-parse", "--verify", "-q", "HEAD")
    if code != 0 or not head.strip():
        return ""
    parts = [_git(workspace, safe, "diff", *flags, "HEAD", "--")[0]]
    untracked, _ = _git(workspace, safe, "ls-files", "-z", "--others", "--exclude-standard")
    for name in filter(None, untracked.split("\0")):
        parts.append(_git(workspace, safe, "diff", *flags, "--no-index", "--",
                          "/dev/null", name)[0])
    text = "".join(parts)
    if text.strip():
        return text
    shown, _ = _git(workspace, safe, "show", *flags, "--format=", "HEAD")
    return shown


# Returns: The working copy's branch against ``base`` (git diff base...HEAD, its own
#   changes since it left that branch); "" when there are none or there is no such branch.
def branch_change(workspace: Path, base: str) -> str:
    if not (workspace / ".git").exists() or not base or base.startswith("-"):
        return ""
    safe = safe_settings(workspace)
    flags = ["--no-ext-diff", "--no-textconv", "--no-color"]
    shown, code = _git(workspace, safe, "diff", *flags, f"{base}...HEAD", "--")
    return shown if code == 0 else ""


# Returns: (a clone of the working copy in ``scratch`` holding its branch, checked out, and
#   ``base`` as a local branch, as LocalGitProvider reads them; "") or (None, why not). The
#   clone shares the working copy's objects (git clone --shared, read-only) and has no
#   configuration, hooks or attributes file of the working copy's own, so nothing of the
#   repository runs while pr-agent's GitPython reads it. Like LocalGitProvider, a working copy
#   with uncommitted changes to its tracked files is refused, and a base it does not have.
def local_clone(workspace: Path, scratch: Path, base: str) -> tuple[Path | None, str]:
    if not (workspace / ".git").exists():
        return None, "pr-agent's local git provider needs a git repository as the working copy"
    safe = safe_settings(workspace)
    status, _ = _git(workspace, safe, "status", "--porcelain", "--untracked-files=no")
    if status.strip():
        return None, ("The repository is not in a clean state. Please commit or stash pending "
                      "changes.")
    if not base:
        base = next((b for b in DEFAULT_BASES if _git(
            workspace, safe, "rev-parse", "--verify", "-q", f"refs/heads/{b}")[1] == 0), "")
        if not base:
            return None, "Name the branch to compare with in the task (base: <branch>)."
    head, code = _git(workspace, safe, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if code != 0:
        return None, "The working copy has no commit."
    target, code = _git(workspace, safe, "rev-parse", "--verify", "-q", f"{base}^{{commit}}")
    if code != 0:
        return None, f"Branch: {base} does not exist"
    branch, code = _git(workspace, safe, "symbolic-ref", "-q", "--short", "HEAD")
    branch = branch.strip() if code == 0 else ""
    repo = scratch / "repo"
    source = str(workspace)
    if sys.platform == "win32":
        # Git for Windows lists a local repository's refs through git-upload-pack, which it
        # starts with its own MSYS sh, and MSYS does not run in Windows' sandbox: its commits
        # are carried in a bundle instead, which git writes and reads itself.
        source = str(scratch / "repo.bundle")
        if _git(workspace, safe, "bundle", "create", source, "--all")[1] != 0:
            return None, "The working copy could not be read."
    out = subprocess.run([GIT, "-c", "safe.directory=*", "clone", "--quiet",
                          *(() if sys.platform == "win32" else ("--shared",)), "--no-checkout",
                          "--template=", "--", source, str(repo)],
                         capture_output=True, text=True, errors="replace",
                         env={**os.environ, **GIT_ENV}, stdin=subprocess.DEVNULL, check=False)
    if sys.platform == "win32":
        Path(source).unlink(missing_ok=True)
    if out.returncode != 0:
        return None, f"The working copy could not be read: {out.stderr.strip()[-300:]}"
    plain = ["-c", "core.fsmonitor=false", "-c", "core.attributesFile=/dev/null"]
    checkout = ["checkout", "-q", "-B", branch, head.strip()] if branch else [
        "checkout", "-q", "--detach", head.strip()]
    if _git(repo, plain, *checkout)[1] != 0:
        return None, "The working copy's branch could not be checked out."
    if base != branch and _git(repo, plain, "branch", "-f", "--", base, target.strip())[1] != 0:
        return None, f"Branch: {base} could not be read."
    return repo, base


# Runs its tool ``tool`` (LOCAL_TOOLS) on its local git provider: the working copy's branch
# against ``base`` (a clone of it, local_clone), its output written to the outputs folder in
# place of the repository (its local.*_path settings), nothing pushed or published (the local
# provider has no code host; it commits nothing).
# Returns: pr-agent's exit status, or 5 when the working copy cannot be compared (why on
#   stderr).
def run_local(tool: str, a, text: str) -> int:
    command, name, path_key, section = LOCAL_TOOLS[tool]
    repo, base = local_clone(a.workspace, a.scratch, a.base)
    if repo is None:
        print(base, file=sys.stderr)
        return 5
    env = {**os.environ, **GIT_ENV, "CONFIG__GIT_PROVIDER": "local",
           f"LOCAL__{path_key.upper()}": str(a.out / name),
           # A tool's failure ends the run with an error rather than an empty file.
           "CONFIG__PROPAGATE_TOOL_ERRORS": "true"}
    cmd = [*CLI, f"--pr_url={base}", command, *a.setting]
    if text:
        cmd.append(f"--{section}.extra_instructions={text[:4000]}")
    return subprocess.run(cmd, cwd=repo, env=env, check=False).returncode


def given_change(diff: Path) -> str:
    if diff.is_file():
        return diff.read_text(encoding="utf-8", errors="replace")
    files = sorted(p for p in diff.rglob("*") if p.is_file() and p.suffix in (".diff", ".patch"))
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in files)


# Returns: The task's words (its base: and pr-agent: lines are its options, not its words); ""
#   without a task.
def task_words(task: Path | None) -> str:
    text = task.read_text(encoding="utf-8").strip() if task is not None else ""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().lower().startswith(("base:", "pr-agent:"))).strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tool", choices=sorted([*OUTPUTS, *LOCAL_TOOLS]))
    ap.add_argument("workspace", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("scratch", type=Path)
    ap.add_argument("--diff", type=Path)
    ap.add_argument("--task", type=Path)
    # The branch its change is against (the task's "base:" line), and its own settings
    # (--section.key=value, from the task's "pr-agent:" lines).
    ap.add_argument("--base", default="")
    ap.add_argument("--setting", action="append", default=[])
    a = ap.parse_args(argv)
    print("Taking your change", flush=True)
    if a.tool in LOCAL_TOOLS:
        return run_local(a.tool, a, task_words(a.task))
    change = given_change(a.diff) if a.diff else (
        branch_change(a.workspace, a.base) if a.base else workspace_change(a.workspace))
    if not change.strip():
        print("There is no change to review: give a diff, or a working copy with one.",
              file=sys.stderr)
        return 3
    diff = a.scratch / "change.diff"
    diff.write_text(change[:MAX_DIFF], encoding="utf-8", newline="")
    md, js = OUTPUTS[a.tool]
    cmd = [*CLI, "--diff-file", str(diff),
           "--output", str(a.out / md), *(("--json-output", str(a.out / js)) if js else ()),
           a.tool, *a.setting]
    text = task_words(a.task)
    if a.tool == "ask":
        if not text:
            print("There is no question: the task is the question to ask about the change.",
                  file=sys.stderr)
            return 4
        cmd.append(text[:4000])
    elif text:
        cmd.append(f"--{EXTRA[a.tool]}.extra_instructions={text[:4000]}")
    return subprocess.run(cmd, cwd=a.workspace, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
