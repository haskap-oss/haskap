# adapters/bernstein_adapter/shim/haskap_bernstein_report.py
# Purpose: Reports the task of an agent that cannot itself (Aider, which runs no command its model
#   gives). Bernstein asks each agent to end with `bernstein task complete ID`, and looks for an
#   agent's work in its worktree only then; without it, it looks where unmerged work is not. So
#   once Aider has ended well with a commit in its worktree, this sends that same report to
#   Bernstein's task server; with no commit it says nothing, and Bernstein sees to it as it does
#   to any agent that made nothing. Bernstein checks the work itself afterwards either way.
#   It runs in Bernstein's sandbox, and asks no git of the agent's repository, whose settings the
#   agent can write: where the worktree is, is read from its files.
# Used by: adapters/bernstein_adapter/runner.py (the `aider` its orchestration finds);
#   tests/entries/test_bernstein_orchestrate.py. Standard library only.
#
#   python3 -I haskap_bernstein_report.py PORT PROGRAM [ARGS...]

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# How Bernstein's prompts say it (bernstein/core/agents/spawn_prompt.py).
ASKED = re.compile(r"bernstein task complete ([A-Za-z0-9][A-Za-z0-9_-]*)")


# Returns: The commit the worktree or repository at ``folder`` is on, "" where none can be read.
def head(folder: Path) -> str:
    try:
        git = folder / ".git"
        if git.is_file():
            git = folder / git.read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
        named = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not named.startswith("ref:"):
            return named
        ref = named[4:].strip()
        common = git / "commondir"
        top = git / common.read_text(encoding="utf-8").strip() if common.is_file() else git
        if (top / ref).is_file():
            return (top / ref).read_text(encoding="utf-8").strip()
        packed = (top / "packed-refs").read_text(encoding="utf-8").splitlines()
        return next((x.split()[0] for x in packed if x.endswith(" " + ref)), "")
    except (OSError, IndexError, UnicodeDecodeError):
        return ""


# Says to Bernstein's task server at ``port`` that task ``task`` is done, as its own command does.
def report(port: int, task: str, summary: str) -> None:
    token = os.environ.get("BERNSTEIN_AUTH_TOKEN", "")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/tasks/{task}/complete", method="POST",
        data=json.dumps({"result_summary": summary}).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30):
            print(f"Haskap: reported task {task} as done, for its commit", flush=True)
    except (OSError, urllib.error.URLError) as exc:
        print(f"Haskap: task {task} could not be reported ({exc})", flush=True)


def main(argv: list[str]) -> int:
    port, *program = argv
    before = head(Path.cwd())
    code = subprocess.call(program)
    after = head(Path.cwd())
    if code == 0 and after and after != before:
        for task in dict.fromkeys(ASKED.findall("\n".join(program))):
            report(int(port), task, f"Committed as {after[:12]}")
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
