# adapters/qwen_code_adapter/github.py
# Purpose: GitHub for Qwen Code's own runs on Linux: reviewing a pull request by its number (`/review 12`,
#   `qwen review`), `qwen autofix-pr`, and gh and git in its commands. Writes the `gh` and the `git` a run
#   finds first: GitHub's own gh, pinned, and the run's confined git, whose requests to GitHub Haskap sends
#   on this computer with the person's token (shim/haskap_github.py, sender.py). What that git commits is
#   by the person (harness.github.person), as what it pushes is their commits: in its environment, unless
#   the run's own names somebody (an "env" of the person's or the project's Qwen Code settings).
# Used by: adapters/qwen_code_adapter/runner.py; tests/entries/test_qwen_github.py.

from __future__ import annotations

import json
import shlex
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_github.py"
GH = "gh/bin/gh"
# The names the certificate of the run's own way to GitHub is for: its hosts, and those it sends a reader
# on to (a run's logs, a release's files).
NAMES = ("github.com", "*.github.com", "*.githubusercontent.com", "*.actions.githubusercontent.com",
         "*.blob.core.windows.net", "*.s3.amazonaws.com")


# Writes, beside the run's own programs in ``folder`` (to be sealed), `gh` and a `git` that goes on to the
#   run's git (the line of ``folder``'s, written before) for everything but a command that reaches a remote;
#   ``helper`` starts a program confined and without the run's grants. ``spool``: a folder of the run's.
#   ``manifest`` names the accounts, of whose keys nothing is written.
# Returns: The names written.
def write(folder: Path, manifest, install: Path, helper: list[str], spool: Path) -> tuple[str, ...]:
    from adapters._shared import host_agents
    from harness.entries import accounts, intercept
    from harness.github import person as whose

    values = accounts.env_for(manifest)
    own, port = str(values.get("GH_HOST") or "").strip().lower(), str(values.get("GH_PORT") or "").strip()
    own = own if port in ("", "443") or not own else f"{own}:{port}"
    ca, leaf = intercept.stand_in((*NAMES, *([own.split(":")[0]] if own else [])))
    (folder / "github-ca.pem").write_bytes(ca)
    (folder / "github.pem").write_bytes(leaf)
    settings = folder / "github.json"
    settings.write_text(json.dumps({
        "gh": str(install / GH), "git": ["/usr/bin/git"], "git_hosts": ["github.com", *([own] if own else [])],
        "host": own if own and not values.get("GH_TOKEN") else "",
        "certificate": str(folder / "github.pem"), "authority": str(folder / "github-ca.pem"),
        "spool": str(spool)}), encoding="utf-8")
    front = [*helper, "/usr/bin/python3", "-I", str(SHIM), str(settings)]
    # (One word of a git command that may reach a remote sends it through the way to GitHub, which looks
    # closer; every other goes straight to git.)
    person = whose.variables()
    signed = [f'[ -n "${{{k}-}}" ] || {k}={shlex.quote(v)}' for k, v in person.items()]
    signed.append(f"export {' '.join(person)}")
    words = "fetch|pull|push|clone|ls-remote|archive|fetch-pack|send-pack|remote|submodule"
    for name, lines in {
        "gh": [*signed, f'exec {shlex.join([*front, "gh"])} "$@"'],
        "git": [*signed, "for word; do", '  case "$word" in', f'  {words}) exec {shlex.join([*front, "git"])} "$@" ;;',
                "  esac", "done", f'exec {shlex.join([*helper, "/usr/bin/git"])} "$@"'],
    }.items():
        host_agents.safe_write_program(folder / name, "\n".join(
            ["#!/bin/sh", "# Written by Haskap (adapters/qwen_code_adapter/github.py).", *lines]) + "\n")
    return "gh", "git"
