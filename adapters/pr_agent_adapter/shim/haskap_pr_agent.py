# adapters/pr_agent_adapter/shim/haskap_pr_agent.py
# Purpose: Runs pr-agent's review, description, code suggestions or answer to a question on
#   the run's change, unmodified, in its documented plain-diff mode (python -m pr_agent.cli
#   --diff-file ... --output ... --json-output ... review|describe|improve|ask "<question>"), which reads a diff, calls its model and writes its
#   result to files and stdout: no code host, no token, nothing published. The change is the
#   diff given, else the working copy's uncommitted changes (untracked files included), else
#   its last commit, read with git under settings that run nothing of the reviewed
#   repository's own (its filter drivers, external diff and text conversion commands, file
#   system monitor are off). pr-agent runs in the working copy (read-only), so it reads each
#   changed file whole, as its plain-diff mode does.
# Used by: adapters/pr_agent_adapter/runner.py (run inside the entry's jail with its own
#   Python: python -I haskap_pr_agent.py TOOL WORKSPACE OUT SCRATCH [--diff D] [--task T]).
#
# Exit codes: pr-agent's own; 3 when there is no change to review; 4 when `ask` is given no
#   question (the task is the question).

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
# Its output files, by tool.
OUTPUTS = {"review": ("review.md", "review.json"),
           "describe": ("description.md", "description.json"),
           "improve": ("improvements.md", "improvements.json"),
           # Its plain-diff mode writes no JSON for ask.
           "ask": ("answer.md", "")}
# Where each tool takes extra instructions from the task (ask takes the task as its question).
EXTRA = {"review": "pr_reviewer", "describe": "pr_description", "improve": "pr_code_suggestions"}


def _git(repo: Path, safe: list[str], *args: str) -> tuple[str, int]:
    out = subprocess.run(["git", "-C", str(repo), *safe, *args], capture_output=True,
                         text=True, errors="replace", env={**os.environ, **GIT_ENV},
                         stdin=subprocess.DEVNULL, check=False)
    return out.stdout, out.returncode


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


def given_change(diff: Path) -> str:
    if diff.is_file():
        return diff.read_text(encoding="utf-8", errors="replace")
    files = sorted(p for p in diff.rglob("*") if p.is_file() and p.suffix in (".diff", ".patch"))
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tool", choices=sorted(OUTPUTS))
    ap.add_argument("workspace", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("scratch", type=Path)
    ap.add_argument("--diff", type=Path)
    ap.add_argument("--task", type=Path)
    a = ap.parse_args(argv)
    change = given_change(a.diff) if a.diff else workspace_change(a.workspace)
    if not change.strip():
        print("There is no change to review: give a diff, or a working copy with one.",
              file=sys.stderr)
        return 3
    diff = a.scratch / "change.diff"
    diff.write_text(change[:MAX_DIFF], encoding="utf-8")
    md, js = OUTPUTS[a.tool]
    cmd = [sys.executable, "-m", "pr_agent.cli", "--diff-file", str(diff),
           "--output", str(a.out / md), *(("--json-output", str(a.out / js)) if js else ()),
           a.tool]
    text = a.task.read_text(encoding="utf-8").strip() if a.task is not None else ""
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
