#!/usr/bin/env python3
# scripts/live_routes.py
# Purpose: Checks once, live, that a run's routes work at the same time (harness.host.routes): a tiny
#   project whose two modules are each unfinished, a workflow of two routes that each finish one, and
#   the real `harness host run` process, its steps done by an installed catalog entry on a connected
#   model. Prints the run's events, what each route changed and the project's tests on the joined
#   work; exits 0 only when both routes were at work at once, both were merged, and the tests pass.
# Used by: maintainers, on their own connections:
#
#   .venv/bin/python scripts/live_routes.py claude-code/claude-haiku-5-5
#   .venv/bin/python scripts/live_routes.py chatgpt/gpt-6-luna codex
#   .venv/bin/python scripts/live_routes.py --local qwen3.5-4b
#   .venv/bin/python scripts/live_routes.py claude-code/claude-haiku-5-5 --clash
#   .venv/bin/python scripts/live_routes.py claude-code/claude-haiku-5-5 --machine pc-linux-vm
#
# With --clash each route also adds a line at the same place of one file, which Git cannot put
# together: the agent Haskap gives such a clash to (the connection's own coding agent, which must
# be installed) must leave both lines there and no mark of Git's.
# With --machine the second route runs on that machine (Settings, Machines; its id, as
# `harness machines list` gives it), the first on this computer.
# The second argument is the entry that does the steps (default mini-swe-agent; it must be
# installed). --local installs the pinned llama.cpp and that pinned model where they are missing,
# picks them for the Local model connection, and runs on them: no account, nothing billed. The
# project and the run are kept in a temporary folder (printed). Use a HASKAP_HOME of its own.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

RUN_SECONDS = 900
FILES = {
    "slug.py": '''"""Names for web addresses."""


def slug(title):
    """title in lower case, its words joined by single hyphens, without spaces at its ends."""
    raise NotImplementedError
''',
    "price.py": '''"""Prices as people read them."""


def price(cents):
    """cents as dollars with two decimals after a dollar sign: 1250 is "$12.50"."""
    raise NotImplementedError
''',
    "NOTES.md": "# What is finished\n\n",
    "test_slug.py": '''import unittest

from slug import slug


class SlugTest(unittest.TestCase):
    def test_words_are_joined(self):
        self.assertEqual(slug("  Fresh   Haskap Jam "), "fresh-haskap-jam")


if __name__ == "__main__":
    unittest.main()
''',
    "test_price.py": '''import unittest

from price import price


class PriceTest(unittest.TestCase):
    def test_dollars_and_cents(self):
        self.assertEqual(price(1250), "$12.50")
        self.assertEqual(price(5), "$0.05")


if __name__ == "__main__":
    unittest.main()
''',
}


# Returns: The task of the route that finishes ``name``.py; with ``clash`` it adds its line to NOTES.md.
def task(name: str, clash: bool) -> str:
    also = (f"Also add this line, exactly, at the end of NOTES.md: - {name} is finished\n"
            if clash else "")
    return (f"Finish the function in {name}.py as its docstring says. {also}Change no other file. Run "
            f"`python3 -m unittest test_{name}` to see it pass, then stop.")


# Returns: The workflow: two routes at the same time, each one step of ``entry``, the second on
#   ``machine`` ("": on this computer too).
def workflow(entry: str, point: str, clash: bool, machine: str) -> dict:
    step = lambda n: {"id": n, "type": "entry", "entry": entry, "entry_point": point, "task": task(n, clash)}
    return {"format": "haskap-host/1", "name": "Two routes, live", "start": "both", "nodes": [
        {"id": "both", "type": "routes", "routes": [
            {"id": "a", "title": "Slugs", "start": "slug"},
            {"id": "b", "title": "Prices", "start": "price", **({"machine": machine} if machine else {})}]},
        step("slug"), step("price"),
        {"id": "blocked", "type": "end", "outcome": "external_blocker", "detail": "a route stopped"}],
        "edges": [{"from": "slug", "to": "join", "when": ["completed"]}, {"from": "slug", "to": "blocked"},
                  {"from": "price", "to": "join", "when": ["completed"]}, {"from": "price", "to": "blocked"},
                  {"from": "both", "to": "end", "when": ["completed"]}, {"from": "both", "to": "blocked"}]}


# Writes the project in ``at``, a Git repository with one commit.
def make_project(at: Path) -> None:
    from harness.runtime.run_env import subprocess_env

    at.mkdir()
    for name, text in FILES.items():
        (at / name).write_text(text, encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "."],
                 ["-c", "user.name=Haskap", "-c", "user.email=haskap@example.invalid",
                  "commit", "-q", "-m", "Two unfinished modules"]):
        subprocess.run(["git", *args], cwd=at, check=True, env=subprocess_env())


# Installs the pinned llama.cpp and model ``mid`` where they are missing and picks them.
# Returns: The model's route/model.
def pick_local(mid: str) -> str:
    from harness.local_llm import catalogue, install, settings

    r = catalogue.runtime("llama_cpp")
    m = r.model(mid) if r else None
    if m is None:
        raise SystemExit(f"no pinned llama.cpp model {mid}: {[x.id for x in r.models] if r else []}")
    if not catalogue.runtime_installed(r):
        install.install_runtime(r)
    if not catalogue.model_installed(m):
        print(f"downloading {m.label}, {m.size / 1e9:.1f} GB", flush=True)
        install.install_model(r, m)
    settings.save(way="haskap", runtime=r.id, model=m.id)
    return f"local/{m.served}"


# Returns: The seconds from the first moment both routes' steps were at work to the first one's end,
#   from the run's record ``rows``; below 0 when one started after the other ended. The step that
#   settles a clash is no route's, so it is not counted.
def seconds_beside(rows: list[dict]) -> float:
    from datetime import datetime

    at = lambda event: [datetime.fromisoformat(r["ts"]).timestamp() for r in rows
                        if r["event"] == event and r["state"] in ("slug", "price")]
    started, ended = at("adapter_started"), at("adapter_finished")
    return min(ended) - max(started) if len(started) == len(ended) == 2 else -1.0


# Runs the check. Returns: the exit code.
def main(ref: str, entry: str, clash: bool, machine: str) -> int:
    from harness.entries import registry
    from harness.runtime import run_control
    from harness.runtime.run_env import subprocess_env

    tmp = Path(tempfile.mkdtemp(prefix="haskap-live-routes-", dir="/var/tmp"))
    print("kept in:", tmp, flush=True)
    make_project(tmp / "project")
    point = registry.get(entry).manifest.entry_points[0].id
    (tmp / "workflow.json").write_text(json.dumps(workflow(entry, point, clash, machine), indent=1), encoding="utf-8")
    t0 = time.monotonic()
    with (tmp / "run.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.cli", "host", "run", str(tmp / "workflow.json"),
             "--repo", str(tmp / "project"), "--model", ref, "--max-usd", "1", "--no-search",
             "--run-id", "live-routes", "--runs-root", str(tmp / "runs"),
             "--test-command", "python3 -m unittest"],
            cwd=ROOT, env=subprocess_env(), stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code: object = proc.wait(timeout=RUN_SECONDS)
        except subprocess.TimeoutExpired:
            code = f"stopped at {RUN_SECONDS} s"
            run_control.end_tree(run_control.identify(proc.pid), deadline=time.time() + 10, leader=True)
    print((tmp / "run.log").read_text(encoding="utf-8")[-1500:])
    print(f"exit {code} after {time.monotonic() - t0:.0f} s", flush=True)
    run = tmp / "runs" / "live-routes"
    if not (run / "audit.jsonl").is_file():
        print("FAIL the run did not start")
        return 1
    rows = [json.loads(ln) for ln in (run / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        if r["event"] in ("adapter_started", "adapter_finished", "host_route", "host_step", "host_ended"):
            print("  ", r["ts"][11:19], r["event"], *(str(r[k])[:300] for k in (
                "state", "route", "node", "status", "detail", "files", "conflicts") if r.get(k)))
    together = seconds_beside(rows)
    tested = subprocess.run([sys.executable, "-m", "unittest"], cwd=run / "host" / "workspace", text=True,
                            capture_output=True, check=False, env=subprocess_env())
    # A route Git could not put together is recorded as a conflict, never as merged; the step that
    # joins the routes completes only once it is settled.
    joined = {r["route"]: r["status"] for r in rows
              if r["event"] == "host_route" and r["status"] in ("merged", "conflict")}
    settled = any(r["event"] == "host_step" and r["node"] == "both" and r["status"] == "completed"
                  for r in rows)
    print(f"both at work for {together:.0f} s; the project's tests:", *tested.stderr.strip().splitlines()[-1:])
    ok = {"both routes were at work at the same time": together > 0,
          "both routes' work was brought together": settled and sorted(joined) == ["a", "b"]
          and sorted(joined.values()) == (["conflict", "merged"] if clash else ["merged", "merged"]),
          "the project's tests pass on it": tested.returncode == 0}
    if machine:
        ran = {r["title"]: r["machine"] for r in rows if r["event"] == "host_route" and r["status"] == "started"}
        ok[f"Prices ran on {machine}, Slugs on this computer"] = ran == {"Slugs": "", "Prices": machine}
    if clash:
        notes = (run / "host" / "workspace" / "NOTES.md").read_text(encoding="utf-8")
        print("NOTES.md:", notes)
        ok["Git could not put NOTES.md together by itself"] = any(
            r["event"] == "host_route" and r.get("conflicts") for r in rows)
        ok["both lines are there, and no mark of Git's"] = "<<<<" not in notes and ">>>>" not in notes and all(
            f"- {n} is finished" in notes for n in ("slug", "price"))
    for what, good in ok.items():
        print("PASS" if good else "FAIL", what, flush=True)
    return 0 if all(ok.values()) else 1


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        args = [a for a in sys.argv[1:] if a != "--clash"]
        elsewhere = ""
        if "--machine" in args:
            k = args.index("--machine")
            elsewhere = "".join(args[k + 1:k + 2])
            del args[k:k + 2]
        if not args or not os.environ.get("HASKAP_HOME"):
            print("Set HASKAP_HOME to a folder of its own, then: live_routes.py <route/model> [entry], "
                  "or live_routes.py --local <model> [entry]; --clash to have them change the same place; "
                  "--machine <id> to have the second route run there")
            sys.exit(2)
        model = pick_local(args.pop(1)) if args[0] == "--local" else args[0]
        sys.exit(main(model, (args[1:] or ["mini-swe-agent"])[0], "--clash" in sys.argv, elsewhere))
