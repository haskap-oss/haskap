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

