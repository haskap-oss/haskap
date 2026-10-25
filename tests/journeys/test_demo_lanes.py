# tests/journeys/test_demo_lanes.py
# Purpose: Checks that the walkthrough's web-feature and paused specialist runs pass
#   their post-run integrity validation.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The runs are prepared exactly as scripts/demo_walkthrough.py prepares them:
# scripted agents, the stand-in GitHub, the application with a build, and real
# sandboxed runs. The checks guard two integrity failures: a builder configured
# but never run (model-slot-never-invoked), and a run paused at its first
# round's admission whose post-run check still expected the build stage's spend
# (stage-ceiling-unused).

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Function-scoped fixture: the walkthrough's stand-in UI on the application with a
# build, started as the demo starts it, with the stand-in GitHub selected.
# Errors: Skips when the browser roles cannot run here (through _need_browser).
# Side effects: Clears the demo's environment switches; stops runs, the server and its
#   children afterwards.
@pytest.fixture
def walkthrough(tmp_path, monkeypatch):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_DELEGATE", "HASKAP_JOURNEY_BLOCK",
                 "HASKAP_JOURNEY_SPEC_HOLD", "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                 "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE",
                 "HASKAP_SCRIPTED_TOKENS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    own = _own_tmp(monkeypatch)
    next(own)
    switches = standin.switches_dir("lanes", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, scenario="walkthrough", webapp="build")
    ui["switches"] = switches
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    yield ui
    standin.stop_runs(ui)
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    for child in list(ui["state"].started.values()):
        try:
            child.process.wait(timeout=30)
        except Exception:  # noqa: BLE001 - a child that will not end is killed
            child.process.kill()
    shutil.rmtree(switches, ignore_errors=True)
    next(own, None)


# The web feature fails browser acceptance on the first fix, passes on the repair with
# every criterion covered, and the run paused at its spending threshold refuses its
# first round; both read passed in integrity.
def test_the_walkthrough_s_web_feature_and_paused_runs_pass_their_integrity(walkthrough):
    from harness.ui import reader

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    state = walkthrough["state"]
    runs = demo_walkthrough._specialist_runs(state, lanes=("web_feature", "paused"))

    # Returns: The audit rows of run_id.
    def audit(run_id):
        return [json.loads(x) for x in (state.runs_root / run_id / "audit.jsonl")
                .read_text().splitlines()]

    # Returns: The integrity state the reader gives run_id.
    def integrity(run_id):
        return reader.integrity_of(state.runs_root / run_id)["state"]

    web = audit(runs["web_feature"])
    [outcome] = [e for e in web if e["event"] == "ticket_outcome"]
    # Web application: browser acceptance fails the first fix and passes the
    # repair; the visual inspector reports on each revision (it has no veto).
    checks = [(e["round"], e["outcome"]) for e in web if e["event"] == "specialist_checked"
              and e["role"] == "browser_acceptance"]
    assert checks == [(1, "failed"), (2, "passed")], checks
    looks = [(e["round"], e["outcome"]) for e in web if e["event"] == "specialist_checked"
             and e["role"] == "visual_inspector"]
    assert looks == [(1, "reported"), (2, "reported")], looks
    assert outcome["status"] == "awaiting_approval" and outcome["rounds_used"] == 2, outcome
    # Every criterion shown met on the repair: AC1 by the browser check that
    # quotes it (the test engineer left it to the browser), AC2 by the suite.
    report = [e for e in web if e["event"] == "completeness"][-1]
    assert {c["id"]: c["status"] for c in report["criteria"]} == {
        "AC1": "covered", "AC2": "covered"}, report["criteria"]
    assert integrity(runs["web_feature"]) == "passed", [
        e for e in web if e["event"] == "postrun_result"]

    paused = audit(runs["paused"])
    [outcome] = [e for e in paused if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "paused_budget", outcome
    # Its one round is admitted on what is left of its working allowance (a single-round
    # run always starts); it pauses later, at the threshold, once its spending reaches it.
    assert [e["admitted"] for e in paused if e["event"] == "round_admission"] == [True]
    assert [e["stage"] for e in paused if e["event"] == "budget_exceeded"] == ["review"]
    assert integrity(runs["paused"]) == "passed", [
        e for e in paused if e["event"] == "postrun_result"]
