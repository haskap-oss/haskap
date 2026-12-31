#!/usr/bin/env python3
# scripts/live_team.py
# Purpose: Checks once, live, that an agent leads a team in a run (harness.host.lead): the tiny project
#   of scripts/live_routes.py, whose two modules are each unfinished, a workflow of one step whose agent
#   leads two members, and the real `harness host run` process. The agent must have both members work at
#   once, wait for them and bring both changes in. Prints the run's events, what the agent said and the
#   project's tests on its work; exits 0 only when all of that happened and the tests pass.
# Used by: maintainers, on their own connections:
#
#   .venv/bin/python scripts/live_team.py claude-code/claude-haiku-5-5
#   .venv/bin/python scripts/live_team.py chatgpt/gpt-6-luna codex codex
#   .venv/bin/python scripts/live_team.py claude-code/claude-haiku-5-5 --clash
#
# The second argument is the agent that leads (default claude-code; one of
# harness.host.workflow.LEADERS), the third the entry that does the members' steps (default
# mini-swe-agent); both must be installed. With --clash each member also adds a line at the same
# place of one file, which the leader must settle. The project and the run are kept in a temporary
# folder (printed). Use a HASKAP_HOME of its own.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_routes as lr

LEAD = ("Finish this project with your team: slug.py is for Slugs, price.py for Prices. Do not write "
        "either module yourself. Start both members, so that they work at the same time, wait for "
        "them, bring both changes in, run `python3 -m unittest` and stop when it passes.")
# (The leader is told of the lines too: one that nobody asked it for is one it may well take out.)
CLASH = (" Each member also adds a line of its own at the end of NOTES.md: when their changes clash "
         "there, keep both lines.")


# Returns: The workflow: ``leader`` leads two members, each one step of ``entry``.
def workflow(leader: str, entry: str, point: str, clash: bool) -> dict:
    step = lambda n: {"id": n, "type": "entry", "entry": entry, "entry_point": point,
                      "task": lr.task(n, clash)}
    blocked = lambda n: {"from": n, "to": "blocked"}
    return {"format": "haskap-host/1", "name": "A team, live", "start": "lead", "nodes": [
        {"id": "lead", "type": "agent", "agent": leader, "task": LEAD + (CLASH if clash else ""), "team": [
            {"id": "slugs", "title": "Slugs", "start": "slug"},
            {"id": "prices", "title": "Prices", "start": "price"}]},
        step("slug"), step("price"),
        {"id": "blocked", "type": "end", "outcome": "external_blocker", "detail": "a step stopped"}],
        "edges": [{"from": "slug", "to": "join", "when": ["completed"]}, blocked("slug"),
                  {"from": "price", "to": "join", "when": ["completed"]}, blocked("price"),
                  {"from": "lead", "to": "end", "when": ["completed"]}, blocked("lead")]}


# Runs the check. Returns: the exit code.
def main(ref: str, leader: str, entry: str, clash: bool) -> int:
    from harness.entries import registry
    from harness.runtime import run_control
    from harness.runtime.run_env import subprocess_env

    tmp = Path(tempfile.mkdtemp(prefix="haskap-live-team-", dir="/var/tmp"))
    print("kept in:", tmp, flush=True)
    lr.make_project(tmp / "project")
    point = registry.get(entry).manifest.entry_points[0].id
    (tmp / "workflow.json").write_text(json.dumps(workflow(leader, entry, point, clash), indent=1),
                                       encoding="utf-8")
    t0 = time.monotonic()
    with (tmp / "run.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.cli", "host", "run", str(tmp / "workflow.json"),
             "--repo", str(tmp / "project"), "--model", ref, "--max-usd", "1", "--no-search",
             "--run-id", "live-team", "--runs-root", str(tmp / "runs"),
             "--test-command", "python3 -m unittest"],
            cwd=lr.ROOT, env=subprocess_env(), stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
        try:
            code: object = proc.wait(timeout=lr.RUN_SECONDS)
        except subprocess.TimeoutExpired:
            code = f"stopped at {lr.RUN_SECONDS} s"
            run_control.end_tree(run_control.identify(proc.pid), deadline=time.time() + 10, leader=True)
    print((tmp / "run.log").read_text(encoding="utf-8")[-1500:])
    print(f"exit {code} after {time.monotonic() - t0:.0f} s", flush=True)
    run = tmp / "runs" / "live-team"
    if not (run / "audit.jsonl").is_file():
        print("FAIL the run did not start")
        return 1
    rows = [json.loads(ln) for ln in (run / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        if r["event"] in ("adapter_started", "adapter_finished", "host_route", "host_step", "host_ended"):
            print("  ", r["ts"][11:19], r["event"], *(str(r[k])[:300] for k in (
                "state", "route", "node", "status", "detail", "files", "conflicts") if r.get(k)))
    states = sorted((run / "host" / "teams").glob("*/state.json"))
    starts = json.loads(states[-1].read_text(encoding="utf-8"))["starts"] if states else []
    for s in starts:
        print("started:", s["name"], s["status"], "brought in" if s.get("merged") else "left out",
              s.get("conflicts") or "", "-", s["task"][:200].replace("\n", " "))
    together = lr.seconds_beside(rows)
    work = run / "host" / "workspace"
    tested = subprocess.run([sys.executable, "-m", "unittest"], cwd=work, text=True,
                            capture_output=True, check=False, env=subprocess_env())
    print(f"both at work for {together:.0f} s; the project's tests:", *tested.stderr.strip().splitlines()[-1:])
    ok = {"both members were at work at the same time": together > 0,
          "the agent brought both changes in": {s["member"] for s in starts if s.get("merged")}
          == {"slugs", "prices"},
          "its step completed": any(r["event"] == "host_step" and r["node"] == "lead"
                                    and r["status"] == "completed" for r in rows),
          "the project's tests pass on its work": tested.returncode == 0}
    if clash:
        notes = (work / "NOTES.md").read_text(encoding="utf-8")
        print("NOTES.md:", notes)
        ok["Git could not put NOTES.md together by itself"] = any(s.get("conflicts") for s in starts)
        ok["both lines are there, and no mark of Git's"] = "<<<<" not in notes and ">>>>" not in notes and all(
            f"- {n} is finished" in notes for n in ("slug", "price"))
    for what, good in ok.items():
        print("PASS" if good else "FAIL", what, flush=True)
    return 0 if all(ok.values()) else 1


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        args = [a for a in sys.argv[1:] if a != "--clash"]
        if not args or not os.environ.get("HASKAP_HOME"):
            print("Set HASKAP_HOME to a folder of its own, then: live_team.py <route/model> [leader] [entry]; "
                  "--clash to have the members change the same place")
            sys.exit(2)
        sys.exit(main(args[0], *(args[1:3] + ["claude-code", "mini-swe-agent"][len(args[1:3]):]),
                      "--clash" in sys.argv))
