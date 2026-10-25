# tests/journeys/test_demo_revision.py
# Purpose: Checks that a person can try the revision loop by hand on the walkthrough demo
#   (scripts/demo_walkthrough.py): Request changes on its prepared run awaiting approval is
#   planned, built and reviewed on demand by the walkthrough's scripted agents, the revised
#   candidate waits for approval in its own run with Approve and Request changes, and nothing
#   reaches the demo's stand-in GitHub.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The world is the demo's own: tests/support/standin.py started as the demo starts it
# (scenario "walkthrough", the counter page application beside the paginate code), the stand-in
# GitHub selected, and only the demo's "ready" lane prepared (two builders over two rounds). The
# feedback goes through the run page's route (POST /api/run/<id>/git/request-changes); the
# Task Planner turn and the revision run are the real sandboxed commands the
# UI starts, with the models scripted (WALK_REVISION in tests/support/standin.py).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
FEEDBACK = "Please cover one more case with a test before this goes in."
# The test the walkthrough's revision builder adds for revision 2 (WALK_REVISION).
ADDED = "test_an_exact_multiple_adds_no_page"


# Returns: the audit rows of run_dir whose event is name.
def _of(run_dir: Path, name: str) -> list[dict]:
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]
    return [e for e in rows if e.get("event") == name]


# Runs git in repo and returns its stripped output.
def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


# Waits until pred() is truthy and returns it, or fails after timeout seconds naming what.
def _wait(pred, what: str, timeout: float = 600.0):
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.5)


# Returns: what the stand-in GitHub holds and was asked: the bare repository's refs, its pull
#   requests and the in-process stand-in's mutating calls.
def _github(ui) -> dict:
    from harness.github import client as gh_client

    fake = gh_client.urllib_transport
    return {"refs": _git(ui["bare"], "for-each-ref", "--format=%(refname) %(objectname)"),
            "pulls": json.dumps(fake.pulls, default=str, sort_keys=True),
            "mutations": [c for c in fake.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE")]}


# Function-scoped fixture: the walkthrough's stand-in UI, started as the demo starts it, with the
# stand-in GitHub selected and the demo's "ready" lane prepared. Yields the UI dict with
# "ready" (the run awaiting approval) and "demo" (the scripts/demo_walkthrough module).
# Side effects: Clears the demo's environment switches; stops runs, the server and its children
#   afterwards.
@pytest.fixture
def demo_world(tmp_path, monkeypatch):
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_DELEGATE", "HASKAP_JOURNEY_BLOCK",
                 "HASKAP_JOURNEY_SPEC_HOLD", "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                 "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE",
                 "HASKAP_JOURNEY_REVISION_HOLD", "HASKAP_JOURNEY_REVISION_PLAN_HOLD",
                 "HASKAP_SCRIPTED_TOKENS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import demo_walkthrough

    switches = standin.switches_dir("demo-revision", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, demo=demo_walkthrough.BANNER,
                          scenario="walkthrough", webapp="build")
    ui["switches"], ui["demo"] = switches, demo_walkthrough
    try:
        auth.save_token(standin.TOKEN)
        assert ui["state"].github_select(standin.FULL)["ok"]
        ui["ready"] = demo_walkthrough.prepare(ui["state"], ui, lanes=["ready"])["ready"]
        yield ui
    finally:
        standin.stop_runs(ui)
        ui["httpd"].shutdown()
        ui["httpd"].server_close()
        standin.stop_signin(ui)
        for child in list(ui["state"].started.values()):
            try:
                child.process.wait(timeout=30)
            except Exception:  # noqa: BLE001 - a child that will not end is killed
                child.process.kill()
        shutil.rmtree(switches, ignore_errors=True)


# The demo's startup help names the prepared run on which to try Request changes, offers no
# Reject and stop (the Approve tab has only Approve and Request changes), and says nothing about
# it when that run was not prepared (--only-new).
def test_the_demo_help_says_where_to_try_request_changes():
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    line = demo_walkthrough.revision_help({"ready": "run-ready-1", "small": "run-small-2"})
    assert "run-ready-1" in line and "Request changes" in line and "Submit changes" in line
    assert "reject" not in line.lower() and "run-small-2" not in line
    assert "\n" not in line
    assert demo_walkthrough.revision_help({"glm": "run-x"}) == ""


# Request changes on the demo's run awaiting approval, by hand through the page's route: the
# scripted Task Planner plans revision 2 from the feedback, a new run in the same lineage builds
# on the reviewed candidate's exact commit (adding one test and a docstring note), independent
# reviewers pass it, and it waits for a fresh approval with the comparison against revision 1:
# Approve or Request changes again. The stand-in GitHub is never touched.
def test_request_changes_on_the_demo_revises_the_candidate_by_hand(demo_world):
    from harness.github.record import read_publication
    from harness.record import lineage, taken_up_candidate
    from harness.record import revision as rev
    from harness.ui import reader
    from tests.support.github_world import get, post

    ui, state = demo_world, demo_world["state"]
    parent = ui["ready"]
    pdir = state.runs_root / parent
    before = _github(ui)
    assert before["mutations"] == []

    # What the page shows and sends: the candidate on the Approve tab, and its decision sequence.
    st = get(ui, f"/api/run/{parent}/git/status?live=0")
    assert st["approval"]["state"] == "awaiting_approval" and st["approval"]["can"]["request_changes"]
    old = taken_up_candidate.judged([json.loads(x) for x in
                                     (pdir / "audit.jsonl").read_text().splitlines() if x.strip()])
    status, answer = post(ui, f"/api/run/{parent}/git/request-changes", {
        "candidate_id": old["candidate_id"], "candidate_commit": old["commit"],
        "candidate_tree": old["tree"], "feedback": FEEDBACK, "request_id": "demo-rc-1",
        "seen_seq": st["approval"]["seq"]})
    assert status == 200 and answer["ok"] and answer["revision_start"]["started"], answer

    view = _wait(lambda: (v := state.revision_view(parent)) and v.get("phase") in (
        "ready", "failed", "stopped", "needs_budget", "closed") and v, "the revision", 900)
    assert view["phase"] == "ready", view
    assert view["plan"]["must_change"][0] == "As asked: " + FEEDBACK
    assert f"test_paginate.py: add {ADDED}" in view["plan"]["must_change"]
    child = view["child_run_id"]
    cdir = state.runs_root / child
    _wait(lambda: not reader.live_view(cdir)["running"], "the revision run's end")
    integrity = _wait(lambda: (i := reader.integrity_of(cdir))["state"] != "pending" and i,
                      "the revision run's validation", 300)
    assert integrity["state"] == "passed", integrity

    # The lineage: the revision is a new run continuing the one revised, revision 2 of it, built
    # on the reviewed candidate's exact commit and tree.
    assert _of(cdir, "run_start")[0]["resumed_from"] == parent
    assert [d.name for d in lineage.dirs(cdir)] == [child, parent]
    of = rev.of_run(cdir)
    assert of["parent_run_id"] == parent and of["revision"] == 2 and of["feedback"] == FEEDBACK
    [base] = _of(cdir, "revision_baseline")
    assert base["verified"] is True and (base["commit"], base["tree"]) == (old["commit"], old["tree"])
    new = taken_up_candidate.judged([json.loads(x) for x in
                                     (cdir / "audit.jsonl").read_text().splitlines() if x.strip()])
    copy = Path(_of(cdir, "working_copy")[0]["path"])
    subprocess.run(["git", "-C", str(copy), "merge-base", "--is-ancestor", old["commit"],
                    new["commit"]], check=True)
    assert sorted(_git(copy, "diff", "--name-only", old["commit"], new["commit"]).split()) == [
        "src/paginate.py", "test_paginate.py"]
    assert f"def {ADDED}(" in _git(copy, "show", f"{new['commit']}:test_paginate.py")
    code = _git(copy, "show", f"{new['commit']}:src/paginate.py")
    assert "An empty list has 0 pages" in code and "-(-len(items) // per_page)" in code

    # The parent's accepted acceptance tests are taken up, not designed again: no test_design
    # call is sent, the tests are byte for byte the parent's, and they run on the revised
    # candidate.
    sent = [e for e in _of(cdir, "call_dispatched") if e.get("stage") == "test_design"]
    assert sent == [], sent
    [mine], [theirs] = _of(cdir, "acceptance_tests"), _of(pdir, "acceptance_tests")
    assert mine["files"] == theirs["files"] and mine["files"]
    for f in mine["files"]:
        assert _git(copy, "rev-parse", f"{mine['commit']}:{f}") == \
            _git(copy, "rev-parse", f"{theirs['commit']}:{f}")
    ran = [e for e in _of(cdir, "acceptance_tests_run") if e["candidate_id"] == new["candidate_id"]]
    assert ran and set(ran[-1]["results"].values()) == {"passed"}, ran

    # Reviewed again, on the revised change: every verdict is about this run's builds (none is
    # carried over from the candidate revised) and passes.
    builds = {b["diff_sha256"] for b in _of(cdir, "build")}
    verdicts = _of(cdir, "verdict")
    assert verdicts and all(v["verdict"] == "pass" for v in verdicts), verdicts
    assert {v["diff_sha256"] for v in verdicts} <= builds
    assert not builds & {v["diff_sha256"] for v in _of(pdir, "verdict")}
    assert _of(cdir, "ticket_outcome")[-1]["status"] == "awaiting_approval"

    # The Review tab's comparison with revision 1, and a fresh approval of its own; the run it
    # revises offers nothing to publish.
    diff = get(ui, f"/api/run/{child}/revision-diff")
    assert diff["from"]["revision"] == 1 and diff["to"]["revision"] == 2, diff
    assert diff["from"]["commit"] == old["commit"] and diff["to"]["commit"] == new["commit"]
    assert ADDED in diff["patch"]
    cst = get(ui, f"/api/run/{child}/git/status?live=0")
    assert cst["approval"]["state"] == "awaiting_approval" and cst["approval"]["can"]["approve"]
    assert cst["approval"]["can"]["request_changes"]
    pst = get(ui, f"/api/run/{parent}/git/status?live=0")
    assert pst["approval"]["state"] == "changes_requested" and not pst["approval"]["can"]["approve"]

    # Nothing reached the stand-in GitHub: no ref, pull request or mutating call, no publisher
    # started, and neither run's publication journal holds an authorization or a push.
    assert _github(ui) == before
    assert not getattr(state, "publishing", {})
    for run_id in (parent, child):
        events = {r.get("event") for r in read_publication(run_id)}
        assert not events & {"authorized", "pushed", "pr_opened", "committed"}, (run_id, events)
