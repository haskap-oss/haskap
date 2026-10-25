# tests/execution/test_test_first_journey.py
# Purpose: Checks a new application built test-first through the real UI, sandboxed run and
#   test runs: the interface is fixed before code exists, shallow or broken acceptance tests
#   are sent back and flagged, and only behaviour tests deliver criteria.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/execution/test_required_acceptance_journey.py imports the module and uses world,
#   _one and _run_task.
# Scripted models (tests/support/testfirst_world.py) and an empty repository on the stand-in
# GitHub. The test engineer defines the interface, records the decision the task left open
# and writes tests that fail on the empty base; the builder implements that contract and the
# same tests pass on the candidate. A test engineer that only checks for files and calls the
# command untestable is sent back once; what it still leaves is recorded, flagged to the
# builder and never counts as delivering a criterion.

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from tests.support import testfirst_world

pytestmark = [pytest.mark.slow]

# Environment variables the journey's processes read; the fixture sets each to its current
# value through monkeypatch so any change is undone afterwards.
ENV = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
       "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
       "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_DELEGATE", "HASKAP_JOURNEY_BLOCK",
       "HASKAP_JOURNEY_SPEC_HOLD", "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
       "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE",
       "HASKAP_JOURNEY_GOOD_KEY", "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS",
       "HASKAP_JOURNEY_CHANGE",
       "HASKAP_JOURNEY_SELECT_ANYWAY")


# Provides the stand-in UI (its state, switches directory and scripted world) on an empty
# stand-in GitHub repository, signed in and selected.
# Side effects: on teardown stops the server, runs and sign-in, waits for or kills child
#   processes, and removes the switches directory.
@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    for name in ENV:
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("testfirst", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, empty_repo=True)
    testfirst_world.install(ui["script"])
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    yield ui
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.stop_runs(ui)
    standin.stop_signin(ui)
    for child in list(ui["state"].started.values()):
        try:
            child.process.wait(timeout=60)
        except Exception:  # noqa: BLE001 - kill what will not end
            child.process.kill()
    shutil.rmtree(switches, ignore_errors=True)


# Polls pred every 0.25 s until it holds.
# Errors: AssertionError naming what after timeout seconds.
def _wait(pred, what, timeout=900.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out: " + what)
        time.sleep(0.25)


# Takes the task through the Task Planner, then starts a test-backed trial-mode run of it
# (prepare, test-design, implement, independent-review) and waits for its end.
# Returns: the run directory and its audit events.
def _run_task(st) -> tuple[Path, list[dict]]:
    from harness.decide import spec_session
    from harness.ui import reader

    _, s = st.open_conversation(testfirst_world.TASK, "trial", f"req-tf-{time.time_ns()}")
    sid = s["session_id"]

    # Returns the current view of the spec session.
    def view():
        return st.session_view(spec_session.load(st.tickets_root, sid))
    _wait(lambda: not view()["in_flight"] and view()["turn"] and view()["turn"]["state"] != "running",
          "the spec turn")
    assert view()["status"] == "ready", (view()["turn"], view()["turns"])
    params = st.setup("", stack=["prepare", "test-design", "implement", "independent-review"])["parameters"]
    # The team from the saved profiles, every role on an API key: the
    # allowance approved, as the setup page asks before Start.
    params["allowance_approved"] = True
    # The run starts in the trial mode: its allowance and rounds that mode's.
    from harness.config import load_config

    trial = load_config(st.config_path, mode="trial")
    params["run_usd"], params["max_rounds"] = trial.budget.run_usd, trial.max_rounds
    checked = st.workflow_check(parameters=params, mode="trial", version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked["problems"]]
    run = st.start_run(ticket_path=Path(view()["ticket_path"]).name, mode="trial",
                       workflow=checked["definition"], request_id=f"req-tf-run-{time.time_ns()}")
    run_dir = st.runs_root / run["run_id"]
    _wait(lambda: (run_dir / "audit.jsonl").exists() and not reader.live_view(run_dir)["running"],
          "the run")
    return run_dir, [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]


# Returns the single event named name.
# Errors: AssertionError when there is not exactly one.
def _one(events, name):
    found = [e for e in events if e["event"] == name]
    assert len(found) == 1, (name, [e["event"] for e in events])
    return found[0]


# The test engineer's contract and decision are recorded before any build, its tests fail on
# the empty base, pass on the candidate built to the contract, and deliver every criterion.
def test_the_interface_is_fixed_first_the_tests_fail_until_built_and_then_deliver_the_criteria(world):
    _run_dir, events = _run_task(world["state"])
    kinds = [e["event"] for e in events]
    tests = _one(events, "acceptance_tests")
    assert tests["rejected"] == "" and tests["revised"] is False and tests["problems"] == []
    assert tests["files"] == ["tests/test_acceptance_wordcount.py"]
    # The interface and the decision, recorded before any builder started.
    assert [c["name"] for c in tests["contract"]] == ["wordcount.core.tally", "python -m wordcount FILE"]
    assert tests["decisions"][0]["criterion"] == "AC2" and "alphabetically" in tests["decisions"][0]["decision"]
    assert {c["id"]: c["status"] for c in tests["coverage"]} == {
        "AC1": "behaviour", "AC2": "behaviour", "AC3": "behaviour"}
    assert kinds.index("acceptance_tests") < kinds.index("build")
    # On the empty base nothing is implemented: every test fails, as a test written first does.
    assert set(tests["base_results"].values()) == {"failed"} and len(tests["base_results"]) == 3
    # The builder implemented the contract's names (it was told them; left to guess it
    # would have written count_words), and the same tests pass on its candidate.
    build = _one(events, "build")
    # Beside the builder's files, only the Markdown Documentation updated in the change.
    docs = {f for e in events if e["event"] == "documentation_update" for f in e["files"]}
    assert set(build["files"]) == {"wordcount/__init__.py", "wordcount/core.py", "wordcount/__main__.py",
                                   "tests/test_core.py"} | docs and build["tests_passed"]
    ran = _one(events, "acceptance_tests_run")
    assert ran["results"] and set(ran["results"].values()) == {"passed"}, ran["results"]
    # Those tests, run on the candidate by the harness, are what deliver each criterion.
    done = [e for e in events if e["event"] == "completeness"][-1]
    assert {c["id"]: (c["status"], c["basis"]) for c in done["criteria"]} == {
        "AC1": ("covered", "test"), "AC2": ("covered", "test"), "AC3": ("covered", "test")}
    assert all(ev["origin"] == "acceptance" for c in done["criteria"] for ev in c["evidence"]
               if ev["kind"] == "test")
    # One test engineer call: nothing was sent back.
    assert sum(1 for e in events if e["event"] == "role_started" and e["role"] == "test_engineer") == 1


# A test engineer that only writes existence checks and calls a criterion untestable is sent
# back once; the problems are recorded, the criteria stay uncovered and the ticket does not
# reach ready_for_pr.
def test_existence_checks_and_not_implemented_yet_are_sent_back_flagged_and_never_coverage(world):
    (world["switches"] / "shallow").write_text("1")
    _run_dir, events = _run_task(world["state"])
    # Sent back once, with what is wrong; it answered the same.
    assert sum(1 for e in events if e["event"] == "role_started" and e["role"] == "test_engineer") == 2
    tests = _one(events, "acceptance_tests")
    assert tests["revised"] is True and tests["rejected"] == "" and tests["contract"] == []
    assert {c["id"]: c["status"] for c in tests["coverage"]} == {
        "AC1": "existence_only", "AC2": "not_implemented_yet", "AC3": "existence_only"}
    assert "no interface contract was given" in tests["problems"][0]
    assert any(p.startswith("AC2 was listed as untestable because the code does not exist yet")
               for p in tests["problems"])
    # The existence checks pass on the base and on the candidate; they deliver nothing.
    ran = _one(events, "acceptance_tests_run")
    assert set(ran["results"].values()) == {"passed"}
    done = [e for e in events if e["event"] == "completeness"][-1]
    by = {c["id"]: c for c in done["criteria"]}
    assert {i: c["status"] for i, c in by.items()} == {"AC1": "uncovered", "AC2": "uncovered",
                                                      "AC3": "uncovered"}
    assert all(ev.get("static") for i in ("AC1", "AC3") for ev in by[i]["evidence"])
    assert any("do not show its behaviour" in n for n in by["AC1"]["notes"])
    assert any(n.startswith("Listed as untestable, not accepted: not implemented yet")
               for n in by["AC2"]["notes"])
    assert not done["complete"]
    outcome = _one(events, "ticket_outcome")
    assert outcome["status"] != "ready_for_pr", outcome


# An AC2 test that raises in its own code (a relative URL) is recorded as a suspected test
# defect, not the candidate's failure; the test engineer corrects it once before the second
# round's build, and the second round passes with every criterion covered.
def test_a_test_broken_in_its_own_code_is_flagged_kept_from_the_candidate_and_corrected(world):
    (world["switches"] / "defective").write_text("1")
    _run_dir, events = _run_task(world["state"])
    tid = "tests/test_acceptance_wordcount.py::test_the_command_prints_the_most_frequent_first"
    runs = [e for e in events if e["event"] == "acceptance_tests_run"]
    assert [r["round"] for r in runs] == [1, 2], [e["event"] for e in events]
    assert set(runs[0]["suspected"]) == {tid}, runs[0]
    assert "unknown url type" in runs[0]["suspected"][tid]["cause"]
    assert runs[0]["results"][tid] == "failed"
    # The other tests passed in the first round: only the broken one was suspected.
    assert {k: v for k, v in runs[0]["results"].items() if k != tid} and all(
        v == "passed" for k, v in runs[0]["results"].items() if k != tid)
    [fixed] = [e for e in events if e["event"] == "acceptance_tests_repaired"]
    assert fixed["round"] == 2 and fixed["fixed"] == [tid] and fixed["rejected"] == ""
    order = [e["event"] for e in events]
    assert order.index("acceptance_tests_repaired") < max(
        i for i, e in enumerate(events) if e["event"] == "build")
    assert sum(1 for e in events if e["event"] == "role_started" and e["role"] == "test_engineer") == 2
    # Round 2: the corrected test passes, nothing is suspected, every criterion is delivered.
    assert set(runs[1]["results"].values()) == {"passed"} and not runs[1].get("suspected")
    done = [e for e in events if e["event"] == "completeness"][-1]
    assert {c["id"]: c["status"] for c in done["criteria"]} == {
        "AC1": "covered", "AC2": "covered", "AC3": "covered"}
