#!/usr/bin/env python3
# scripts/live_before_merge.py
# Purpose: Checks once, live, the saved workflow a project's changes go through before they are merged
#   (harness.ui.before_merge): a run finishes a tiny Python module and its pull request is opened; once
#   its checks pass, a saved workflow that translates what changed to Rust starts by itself, the merge
#   waits for it, the package it adds is looked up, what it makes goes to the same pull request once approved, and that is merged. Prints
#   where it stands as it goes; exits 0 only when every check passed.
# Used by: maintainers, on their own connections:
#
#   .venv/bin/python scripts/live_before_merge.py claude-code/claude-haiku-5-5
#   .venv/bin/python scripts/live_before_merge.py claude-code/claude-haiku-5-5 rust-anything
#
# The second argument is the entry the workflow's one step uses (default claude-code; it must be
# installed). The runs, their agents, Git and the pull request's branch are real; GitHub itself is the
# tests' local stand-in (tests/support/fake_github.py), so nothing is posted anywhere, and the presses
# (Approve, Merge) are this script's. The project and the runs are kept in a temporary folder
# (printed); the saved workflow it makes is removed at the end. Use a HASKAP_HOME of its own.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

RUN_SECONDS = 900
GREEN = [{"name": "ci", "status": "completed", "conclusion": "success"}]
FILES = {
    "slug.py": '''"""Names for web addresses."""


def slug(title):
    """title in lower case, its words joined by single hyphens, without spaces at its ends."""
    raise NotImplementedError
''',
}
WORK = ("Finish the function in slug.py as its docstring says, with tests of it in test_slug.py (pytest), "
        "and change no other file. Run the tests, then stop.")
TRANSLATE = ("Translate each Python module the pull request changes to Rust, as a library crate in "
             "rust/ whose one dependency is the regex crate (regex = \"1\"), which it uses: one Rust module "
             "for each, with unit tests that give the same results as the Python. Leave out build output. "
             "When the crate cannot be downloaded where you work, write it all the same.")


# Runs git in ``cwd``. Returns: what it printed.
def git(cwd: Path, *args: str) -> str:
    from harness.runtime.run_env import subprocess_env

    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=Haskap", "-c",
                           "user.email=haskap@example.invalid", *args], check=True, text=True,
                          capture_output=True, env=subprocess_env()).stdout.strip()


# Makes the stand-in GitHub with the project in it, and Haskap's window over the runs, in ``tmp``.
# Returns: (the window's state, the stand-in, its bare repository, the project's folder).
def make_world(tmp: Path):
    from harness.config import load_config
    from harness.github import auth
    from harness.github.client import GitHubClient
    from harness.ui import run_finish
    from tests.support.fake_github import FULL, TOKEN, FakeGitHub

    bare, project = tmp / "github" / f"{FULL}.git", tmp / "project"
    bare.parent.mkdir(parents=True)
    project.mkdir()
    git(tmp, "init", "-q", "--bare", "-b", "main", str(bare))
    git(project, "init", "-q", "-b", "main")
    for name, text in FILES.items():
        (project / name).write_text(text, encoding="utf-8")
    base = f"file://{tmp / 'github'}"
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "An unfinished module")
    git(project, "remote", "add", "origin", f"{base}/{FULL}.git")
    git(project, "push", "-q", "origin", "main")
    fake = FakeGitHub(bare)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    # (The stand-in's token, for this process alone; the watch is driven here, step by step.)
    auth.load_token = lambda: (TOKEN, "file")
    run_finish.AUTO = False
    state = SimpleNamespace(popen=subprocess.Popen, host_runs_root=tmp / "runs", github_git=base,
                            config=load_config(ROOT / "config/pipeline.yaml"),
                            _client=lambda: client, target_path=lambda: project)
    return state, fake, bare, project


# Waits until run ``rid`` waits for the person's decision.  Errors: SystemExit when it ends or takes
#   longer than RUN_SECONDS (it is then stopped).
def wait_for_decision(state, rid: str) -> dict:
    from harness.ui import host_runs

    t0 = time.monotonic()
    while time.monotonic() - t0 < RUN_SECONDS:
        code, v = host_runs.view(state, rid)
        if code == 200 and v["can"]["decide"]:
            print(f"   {rid} waits for the decision after {time.monotonic() - t0:.0f} s", flush=True)
            return v
        if code == 200 and v["state"] not in ("starting", "running", "waiting"):
            raise SystemExit(f"FAIL {rid} did not reach the decision: {v['state']} {v['status']}\n"
                             + str(v.get("output") or "")[-1500:])
        time.sleep(1)
    host_runs.stop(state, rid)
    raise SystemExit(f"FAIL {rid} took longer than {RUN_SECONDS} s")


# Approves run ``rid`` and waits until its change is on the pull request.
# Returns: the pull request's newest commit.
def approve(state, bare: Path, rid: str) -> str:
    from harness.host import publish
    from harness.ui import host_runs, run_finish

    code, out = run_finish.approve(state, rid)
    if code != 202:
        raise SystemExit(f"FAIL {rid} could not be approved: {out}")
    folder = host_runs.run_dir(state, rid)
    for _ in range(120):
        run_finish.advance(state, rid)
        pr = run_finish._pr_rec(folder)
        if pr is not None:
            return git(bare, "rev-parse", f"refs/heads/{pr['branch']}")
        if run_finish._intent(state, rid).get("error"):
            break
        time.sleep(0.5)
    raise SystemExit(f"FAIL no pull request: {run_finish._intent(state, rid)} {publish.journal(folder)}")


# Saves the workflow of one step of ``entry`` and has it run before the stand-in's project is merged.
# Returns: its record.
def choose_workflow(entry: str, project: Path) -> dict:
    from harness.entries import registry
    from harness.haskap_agents import catalog_view, workflow_recipes
    from harness.record import before_merge, saved_workflows
    from tests.support.fake_github import FULL

    steps, problems = catalog_view.check_plan([{
        "entry": entry, "entry_point": registry.get(entry).manifest.entry_points[0].id,
        "does": TRANSLATE, "uses": []}])
    if problems:
        raise SystemExit("FAIL the workflow's step: " + "; ".join(problems))
    rec = saved_workflows.save(
        workflow_recipes.workflow_of_steps("Rust beside Python", "Translates what changed.", steps),
        name="Rust beside Python", description="Translates what changed.",
        steps=workflow_recipes.plan_steps(steps), checks=["the Rust does not do what the Python does"],
        delivers=["The Rust beside the Python, with its tests"])
    before_merge.choose(FULL, rec["id"], {}, path=str(project))
    return rec


# Starts the run that finishes the module, as a plan's start does. Returns: its id.
def start_work(state, project: Path, ref: str) -> str:
    from harness.haskap_agents import planner
    from harness.ui import host_runs

    wf, _sha, problems = planner.checked(planner.plan_to_workflow(
        {"title": "Finish slug", "goal": WORK, "done_when": ["The tests in test_slug.py pass"],
         "kill_criteria": []},
        [{"n": 1, "entry": "claude-code", "entry_point": "change", "does": WORK, "uses": []}], code=True))
    if wf is None:
        raise SystemExit("FAIL the work's workflow: " + "; ".join(problems))
    rid = host_runs.new_run_id()
    host_runs._write(host_runs._ui_dir(state, rid) / "workflow.json", wf)
    tests = host_runs.project_test_command(state, str(project))
    code, out = host_runs.launch(
        state, rid, {"run_id": rid, "entry": "claude-code", "works_on": "project", "model": ref,
                     "compute": "local", "max_usd": 1, "test_command": tests},
        model=ref, usd=1, goal="Finish slug", repo=str(project), search=False, test_command=tests)
    if code != 202:
        raise SystemExit(f"FAIL the work did not start: {out}")
    return rid


# Runs the check. Returns: the exit code.
def check(state, fake, bare: Path, project: Path, ref: str) -> int:
    from harness.ui import before_merge, host_runs, run_finish

    ok: dict[str, bool] = {}
    rid = start_work(state, project, ref)
    print("the work:", rid, flush=True)
    wait_for_decision(state, rid)
    head = approve(state, bare, rid)
    fake.check_runs[head] = [{"name": "ci", "status": "in_progress"}]
    watch = run_finish.poll(state, rid)
    ok["it does not start while the checks run"] = watch["before"]["state"] == "next"
    fake.check_runs[head] = GREEN
    watch = run_finish.poll(state, rid)
    before = watch["before"]
    print("the checks passed; the workflow is", {k: before.get(k) for k in ("state", "run_id", "why", "confirm")},
          flush=True)
    ok["it starts by itself once the checks pass"] = before["state"] == "running"
    if before["state"] != "running":
        return report(ok)
    code, out = run_finish.merge(state, rid, {"method": "squash"})
    ok["the merge waits for it"] = code == 409 and not fake.merges
    print("   Merge says:", out.get("error"), flush=True)
    round_id = before["run_id"]
    wait_for_decision(state, round_id)
    said = next((e["notes"] for e in map(json.loads, (host_runs.run_dir(state, round_id) / "audit.jsonl")
                 .read_text(encoding="utf-8").splitlines()) if e.get("event") == "dependency_check"), [])
    print("the package check:", *said, flush=True)
    ok["the package it adds was looked up"] = any("regex 1." in n for n in said)
    new = approve(state, bare, round_id)
    changed = git(bare, "diff", "--name-status", head, new).splitlines()
    print("it made:", *changed, sep="\n   ")
    ok["what it made is on the same pull request, on top of the work"] = (
        len(fake.pulls) == 1 and git(bare, "rev-parse", f"{new}^") == head)
    ok["it wrote Rust"] = any(c.startswith("A") and c.endswith(".rs") for c in changed)
    ok["it left every file of the project as it was"] = all(c.startswith("A") for c in changed)
    ok["it left out build output"] = not any("/target/" in c for c in changed)
    run_finish.poll(state, rid)
    ok["the work's card follows the round"] = host_runs.view(state, rid)[1]["finish"]["stage"] == "fixing"
    code, _out = run_finish.merge(state, round_id, {"method": "squash"})
    ok["the merge waits for the new commit's checks"] = code == 409 and not fake.merges
    fake.check_runs[new] = GREEN
    watch = run_finish.poll(state, round_id)
    ok["it does not run again on what it made itself"] = before_merge.card(
        run_finish._pr_rec(host_runs.run_dir(state, round_id)), watch)["state"] == "passed"
    code, out = run_finish.merge(state, round_id, {"method": "squash"})
    ok["then it is merged"] = code == 200 and [m["head"] for m in fake.merges] == [new]
    git(project, "pull", "-q", "origin", "main")
    from harness.runtime.run_env import subprocess_env

    tested = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=project, text=True, check=False,
                            capture_output=True, env=subprocess_env())
    ok["the project's tests pass on the merged main"] = tested.returncode == 0
    return report(ok)


# Prints each check of ``ok``. Returns: the exit code.
def report(ok: dict[str, bool]) -> int:
    for what, good in ok.items():
        print("PASS" if good else "FAIL", what, flush=True)
    return 0 if all(ok.values()) else 1


# Sets the check up, runs it, and takes back the workflow it saved. Returns: the exit code.
def main(ref: str, entry: str) -> int:
    from harness.record import before_merge, saved_workflows
    from tests.support.fake_github import FULL

    tmp = Path(tempfile.mkdtemp(prefix="haskap-live-before-merge-", dir="/var/tmp"))
    print("kept in:", tmp, flush=True)
    state, fake, bare, project = make_world(tmp)
    rec = choose_workflow(entry, project)
    try:
        return check(state, fake, bare, project, ref)
    finally:
        before_merge.clear(FULL)
        saved_workflows.trash(rec["id"])
        saved_workflows.purge(rec["id"])


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or not os.environ.get("HASKAP_HOME"):
        print("Set HASKAP_HOME to a folder of its own, then: live_before_merge.py <route/model> [entry]")
        sys.exit(2)
    sys.exit(main(args[0], (args[1:] or ["claude-code"])[0]))
