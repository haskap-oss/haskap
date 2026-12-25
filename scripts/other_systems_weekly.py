#!/usr/bin/env python3
# scripts/other_systems_weekly.py
# Purpose: Says on one page how the weekly Mac and Windows check went: each system with what passed
#   and what did not, a failure by its step and a link to it, the failures first.
# Used by: .github/workflows/other-systems-weekly.yml (its last job),
#   tests/infra/test_other_systems_weekly.py.
#
#   python3 -I scripts/other_systems_weekly.py JOBS.json
#
# JOBS.json holds the pages of GitHub's answer for the run's jobs (gh api --paginate --slurp
# .../jobs), and $NEEDS the results of the jobs it waited for (toJSON(needs)), which say that a
# called workflow failed even when GitHub names none of its jobs. The page is written to
# $GITHUB_STEP_SUMMARY (or printed), and each failure printed as an error GitHub shows at the top
# of the run. Exit code 0 only when every job passed. Only the standard library is used.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# The systems by the label of the runner a job ran on, in the order the page names them. An
# unknown runner is named by its label.
SYSTEMS = (("windows-11-arm", "Windows on Arm"), ("windows", "Windows (x64)"),
           ("macos-15-intel", "Mac (Intel)"), ("macos", "Mac (Apple silicon)"),
           ("ubuntu", "Linux"))
GOOD = ("success", "skipped", "neutral")
# What a job that did not pass did, by its conclusion.
SAID = {"failure": "failed", "cancelled": "was stopped", "timed_out": "ran out of time",
        "startup_failure": "could not start"}


# Returns: The system job ``job`` ran on, by its runner's label.
def system(job: dict) -> str:
    label = next(iter(job.get("labels") or ()), "")
    return next((name for start, name in SYSTEMS if label.startswith(start)), label or "Any system")


# Returns: What ``job`` did in a few words: "passed", or how it ended and at which step.
def ended(job: dict) -> str:
    how = job.get("conclusion")
    if how in GOOD:
        return "passed" if how == "success" else "was skipped"
    at = [s["name"] for s in job.get("steps") or () if s.get("conclusion") not in (*GOOD, None)]
    return (SAID.get(how) or f"ended as {how or 'unfinished'}") + (
        f" at “{at[0]}”" if at else "")


# Returns: (the page in Markdown, [(system, what, how)] of everything that did not pass) for
#   ``jobs`` (GitHub's, this script's own left out) and ``needs`` ({job: {"result"}}).
def page(jobs: list[dict], needs: dict) -> tuple[str, list[tuple[str, str, str]]]:
    # (A called workflow's jobs are named "<the job that called it> / <its own>".)
    ran = [j for j in jobs if " / " in str(j.get("name"))]
    bad = [(system(j), j["name"], ended(j)) for j in ran if j.get("conclusion") not in GOOD]
    if not bad:
        bad = [("Any system", k, f"ended as {v.get('result')}, and GitHub names no job of it")
               for k, v in needs.items() if v.get("result") != "success"]
    if not ran and not bad:
        bad = [("Any system", "the weekly check", "gave no list of its jobs")]
    order = {name: n for n, (_start, name) in enumerate(SYSTEMS)}
    lines = ["## Mac and Windows this week", ""]
    if bad:
        broken = sorted({s for s, _w, _h in bad}, key=lambda s: order.get(s, 99))
        lines += [f"**Something does not work: {', '.join(broken)}.**", ""]
    else:
        lines += ["**Everything passed.**", ""]
    lines += ["| System | What | How it went |", "| --- | --- | --- |"]
    if not all(any(w == j["name"] for j in ran) for _s, w, _h in bad):
        lines += [f"| {s} | {w} | **{h}** |" for s, w, h in bad]
    for j in sorted(ran, key=lambda j: (j.get("conclusion") in GOOD, order.get(system(j), 99),
                                        j["name"])):
        how = ended(j) if j.get("conclusion") in GOOD else f"**{ended(j)}**"
        link = f" ([log]({j['html_url']}))" if j.get("html_url") else ""
        lines.append(f"| {system(j)} | {j['name']} | {how}{link} |")
    return "\n".join(lines) + "\n", bad


# Writes the page and says each failure. Returns: The exit code.
def main(argv: list[str]) -> int:
    pages = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    jobs = [j for p in pages for j in p.get("jobs") or ()]
    text, bad = page(jobs, json.loads(os.environ.get("NEEDS") or "{}"))
    where = os.environ.get("GITHUB_STEP_SUMMARY")
    if where:
        with open(where, "a", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)
    for on, what, how in bad:
        print(f"::error title={on}::{what} {how}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
