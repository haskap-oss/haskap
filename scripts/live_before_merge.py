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
#   .venv/bin/python scripts/live_before_merge.py claude-code/claude-haiku-5-5 rust-anything you/a-test-repo
#
# The second argument is the entry the workflow's one step uses (default claude-code; it must be
# installed). The runs, their agents, Git and the pull request's branch are real; GitHub itself is the
# tests' local stand-in (tests/support/fake_github.py), so nothing is posted anywhere, unless a third
# argument names a repository of your own: a private, empty one made for this (or one it used before),
# with GITHUB_TOKEN exported. It then opens and merges a pull request there, on that repository's own
# GitHub Actions check. The presses (Approve, Merge) are this script's. The project and the runs are kept in a temporary folder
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
# How long GitHub is given to run its checks.
CHECK_SECONDS = 600
FILES = {
    "slug.py": '''"""Names for web addresses."""


def slug(title):
    """title in lower case, its words joined by single hyphens, without spaces at its ends."""
    raise NotImplementedError
''',
    # What GitHub itself runs (the stand-in reads nothing of it). It takes long enough to be seen running.
    ".github/workflows/ci.yml": '''name: ci
on: pull_request
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5.1.0
      - run: sleep 30 && pip install -q pytest && python -m pytest -q
''',
}
WORK = ("Finish the function in slug.py as its docstring says, with tests of it in test_slug.py (pytest), "
        "and change no other file. Run the tests, then stop.")
TRANSLATE = ("Translate each Python module the pull request changes to Rust, as a library crate in "
             "rust/ whose one dependency is the regex crate (regex = \"1\"), which it uses: one Rust module "
             "for each, with unit tests that give the same results as the Python. Leave out build output. "
             "When the crate cannot be downloaded where you work, write it all the same.")


# Runs git in ``cwd``, with ``env`` added to its environment. Returns: what it printed.
def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    from harness.runtime.run_env import subprocess_env

    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=Haskap", "-c",
                           "user.email=haskap@example.invalid", *args], check=True, text=True,
                          capture_output=True, env={**subprocess_env(), **(env or {})}).stdout.strip()


# The unfinished module, committed in a new Git repository at ``project`` whose origin is ``url``.
def start_project(project: Path, url: str) -> None:
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    for name, text in FILES.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text, encoding="utf-8")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "An unfinished module")
    git(project, "remote", "add", "origin", url)


# The tests' local stand-in for GitHub: its checks pass when this script says so.
class StandIn:
    # Makes it in ``tmp`` with the project in it. ``client`` answers for the account.
    def __init__(self, tmp: Path):
        from harness.github import auth
        from harness.github.client import GitHubClient
        from tests.support.fake_github import FULL, TOKEN, FakeGitHub

        self.full, self.bare, self.project = FULL, tmp / "github" / f"{FULL}.git", tmp / "project"
        self.bare.parent.mkdir(parents=True)
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.git_base = f"file://{tmp / 'github'}"
        start_project(self.project, f"{self.git_base}/{FULL}.git")
        self.git("push", "-q", "origin", "main")
        self.fake = FakeGitHub(self.bare)
        # (The stand-in's token, for this process alone.)
        auth.load_token = lambda: (TOKEN, "file")
        self.client = lambda: GitHubClient(TOKEN, api="https://api.test", transport=self.fake)

    # Runs git in the project's folder. Returns: what it printed.
    def git(self, *args: str) -> str:
        return git(self.project, *args)

    # Returns: what Haskap keeps of run ``rid``'s pull request while the checks on ``head`` run.
    def checks_run(self, state, rid: str, head: str) -> dict:
        from harness.ui import run_finish

        self.fake.check_runs[head] = [{"name": "ci", "status": "in_progress"}]
        return run_finish.poll(state, rid)

    # Returns: the same once they passed.
    def checks_pass(self, state, rid: str, head: str) -> dict:
        from harness.ui import run_finish

        self.fake.check_runs[head] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        return run_finish.poll(state, rid)

    # Returns: every pull request there, as (number, merged, its newest commit).
    def pulls(self) -> list[tuple[int, bool, str]]:
        merged = {m["head"] for m in self.fake.merges}
        return [(p["number"], bool(merged), next(iter(merged), "")) for p in self.fake.pulls]


# GitHub itself, on the private repository ``full`` made for this check, with a GitHub Actions check.
class RealGitHub:
    # Puts the unfinished project on its main branch.  Errors: SystemExit when there is no token, or the
    #   repository is public, cannot be pushed to, or holds anything but this check's own project.
    def __init__(self, tmp: Path, full: str):
        from harness.github.auth import git_auth_env, load_token
        from harness.github.client import GitHubClient
        from harness.github.remote import GITHUB_WEB, git_url

        token, _source = load_token()
        if not token:
            raise SystemExit("FAIL export GITHUB_TOKEN, or connect GitHub in this HASKAP_HOME")
        self.full, self.git_base, self.project = full, GITHUB_WEB, tmp / "project"
        self.env = git_auth_env(token)
        self.client = lambda: GitHubClient(token, live=True)
        repo = self.client().repo(full)
        if not repo.private or not repo.can_push:
            raise SystemExit(f"FAIL {full} must be private, and yours to push to")
        start_project(self.project, git_url(full))
        if not self.client().is_empty(full):
            # A check before this one: its project is started over on top, nothing is forced.
            self.git("fetch", "-q", "origin", "main")
            if "about to be merged by Haskap's live check" not in git(
                    self.project, "log", "--format=%B", "origin/main"):
                raise SystemExit(f"FAIL {full} holds something else: use an empty repository")
            tree = git(self.project, "rev-parse", "HEAD^{tree}")
            git(self.project, "reset", "-q", "--hard", git(
                self.project, "commit-tree", tree, "-p", "origin/main", "-m", "Start over"))
        else:
            git(self.project, "commit", "-q", "--amend", "-m",
                "An unfinished module, about to be merged by Haskap's live check")
        self.git("push", "-q", "origin", "main")
        self.old = {p["number"] for p in self.client().open_pulls(full)}      # an earlier check's
        self.numbers: set[int] = set()

    # Runs git in the project's folder, signed in. Returns: what it printed.
    def git(self, *args: str) -> str:
        return git(self.project, *args, env=self.env)

    # Lets Haskap's own watch of run ``rid`` go on, at its own pace, until ``done(what it keeps)``.
    # Returns: what it keeps then.  Errors: SystemExit after CHECK_SECONDS.
    def _watch(self, state, rid: str, done) -> dict:
        from harness.host import publish
        from harness.ui import host_runs, run_finish

        t0, last = time.monotonic(), None
        while time.monotonic() - t0 < CHECK_SECONDS:
            run_finish.advance(state, rid)
            watch = publish.watched(host_runs.run_dir(state, rid))
            now = {k: watch.get(k) for k in ("phase", "checks", "error")}
            if now != last:
                print(f"   {time.monotonic() - t0:.0f} s, GitHub:", now, flush=True)
                last = now
            if done(watch):
                return watch
            time.sleep(1)
        raise SystemExit(f"FAIL {rid}: nothing more came from GitHub: {last}")

    # Returns: what Haskap keeps of run ``rid``'s pull request the first time it reads it.
    def checks_run(self, state, rid: str, head: str) -> dict:
        return self._watch(state, rid, lambda w: w.get("read_at"))

    # Returns: the same once GitHub's checks passed and Haskap acted on it.
    def checks_pass(self, state, rid: str, head: str) -> dict:
        return self._watch(state, rid, lambda w: w.get("phase") in ("ready", "failed", "conflict", "closed")
                           or (w.get("before") or {}).get("state") not in (None, "next", "passed"))

    # Returns: every pull request this check opened, as (number, merged, its newest commit).
    def pulls(self) -> list[tuple[int, bool, str]]:
        client = self.client()
        self.numbers |= {p["number"] for p in client.open_pulls(self.full)} - self.old
        return [(n, bool(p.get("merged")), str(p["head"]["sha"]))
                for n in sorted(self.numbers) for p in [client.pull(self.full, n)]]


# Returns: Haskap's window over the runs in ``tmp``, for the GitHub of ``hub``.
def window(tmp: Path, hub) -> SimpleNamespace:
    from harness.config import load_config
    from harness.ui import run_finish

    run_finish.AUTO = False                 # the watch is driven here, step by step
    return SimpleNamespace(popen=subprocess.Popen, host_runs_root=tmp / "runs", github_git=hub.git_base,
                           config=load_config(ROOT / "config/pipeline.yaml"),
                           _client=hub.client, target_path=lambda: hub.project)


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
def approve(state, hub, rid: str) -> str:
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
            return hub.client().branch_sha(hub.full, pr["branch"])
        if run_finish._intent(state, rid).get("error"):
            break
        time.sleep(0.5)
    raise SystemExit(f"FAIL no pull request: {run_finish._intent(state, rid)} {publish.journal(folder)}")


# Saves the workflow of one step of ``entry`` and has it run before the project of ``hub`` is merged.
# Returns: its record.
def choose_workflow(entry: str, hub) -> dict:
    from harness.entries import registry
    from harness.haskap_agents import catalog_view, workflow_recipes
    from harness.record import before_merge, saved_workflows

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
    before_merge.choose(hub.full, rec["id"], {}, path=str(hub.project))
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
def check(state, hub, ref: str) -> int:
    from harness.ui import before_merge, host_runs, run_finish

    ok: dict[str, bool] = {}
    rid = start_work(state, hub.project, ref)
    print("the work:", rid, flush=True)
    wait_for_decision(state, rid)
    head = approve(state, hub, rid)
    watch = hub.checks_run(state, rid, head)
    ok["it does not start while the checks run"] = watch["before"]["state"] == "next"
    watch = hub.checks_pass(state, rid, head)
    before = watch["before"]
    print("the checks passed; the workflow is", {k: before.get(k) for k in ("state", "run_id", "why", "confirm")},
          flush=True)
    ok["it starts by itself once the checks pass"] = before["state"] == "running"
    if before["state"] != "running":
        return report(ok)
    code, out = run_finish.merge(state, rid, {"method": "squash"})
    ok["the merge waits for it"] = code == 409 and not any(merged for _n, merged, _h in hub.pulls())
    print("   Merge says:", out.get("error"), flush=True)
    round_id = before["run_id"]
    wait_for_decision(state, round_id)
    said = next((e["notes"] for e in map(json.loads, (host_runs.run_dir(state, round_id) / "audit.jsonl")
                 .read_text(encoding="utf-8").splitlines()) if e.get("event") == "dependency_check"), [])
    print("the package check:", *said, flush=True)
    ok["the package it adds was looked up"] = any("regex 1." in n for n in said)
    new = approve(state, hub, round_id)
    hub.git("fetch", "-q", "origin")
    changed = hub.git( "diff", "--name-status", head, new).splitlines()
    print("it made:", *changed, sep="\n   ")
    ok["what it made is on the same pull request, on top of the work"] = (
        len(hub.pulls()) == 1 and hub.git("rev-parse", f"{new}^") == head)
    ok["it wrote Rust"] = any(c.startswith("A") and c.endswith(".rs") for c in changed)
    ok["it left every file of the project as it was"] = all(c.startswith("A") for c in changed)
    ok["it left out build output"] = not any("/target/" in c for c in changed)
    run_finish.poll(state, rid)
    ok["the work's card follows the round"] = host_runs.view(state, rid)[1]["finish"]["stage"] == "fixing"
    code, _out = run_finish.merge(state, round_id, {"method": "squash"})
    ok["the merge waits for the new commit's checks"] = code == 409 and not any(
        merged for _n, merged, _h in hub.pulls())
    watch = hub.checks_pass(state, round_id, new)
    ok["it does not run again on what it made itself"] = before_merge.card(
        run_finish._pr_rec(host_runs.run_dir(state, round_id)), watch)["state"] == "passed"
    code, out = run_finish.merge(state, round_id, {"method": "squash"})
    print("   Merge says:", out.get("words") or out.get("error"), flush=True)
    ok["then it is merged"] = code == 200 and [(m, h) for _n, m, h in hub.pulls()] == [(True, new)]
    hub.git("pull", "-q", "origin", "main")
    from harness.runtime.run_env import subprocess_env

    tested = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=hub.project, text=True, check=False,
                            capture_output=True, env=subprocess_env())
    ok["the project's tests pass on the merged main"] = tested.returncode == 0
    return report(ok)


# Prints each check of ``ok``. Returns: the exit code.
def report(ok: dict[str, bool]) -> int:
    for what, good in ok.items():
        print("PASS" if good else "FAIL", what, flush=True)
    return 0 if all(ok.values()) else 1


# Sets the check up, runs it, and takes back the workflow it saved. Returns: the exit code.
def main(ref: str, entry: str, full: str) -> int:
    from harness.record import before_merge, saved_workflows

    tmp = Path(tempfile.mkdtemp(prefix="haskap-live-before-merge-", dir="/var/tmp"))
    print("kept in:", tmp, flush=True)
    hub = RealGitHub(tmp, full) if full else StandIn(tmp)
    state = window(tmp, hub)
    rec = choose_workflow(entry, hub)
    try:
        return check(state, hub, ref)
    finally:
        before_merge.clear(hub.full)
        saved_workflows.trash(rec["id"])
        saved_workflows.purge(rec["id"])


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or not os.environ.get("HASKAP_HOME"):
        print("Set HASKAP_HOME to a folder of its own, then: live_before_merge.py <route/model> [entry] [owner/name]")
        sys.exit(2)
    from harness.runtime.credentials import credential_names, harden_environment

    harden_environment(credential_names())  # an exported GITHUB_TOKEN reaches no run
    sys.exit(main(args[0], (args[1:] or ["claude-code"])[0], (args[2:] or [""])[0]))
