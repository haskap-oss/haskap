# tests/journeys/test_node_journeys.py
# Purpose: Runs the Node web application through the real workflow, and checks the
#   guards of scripts/live_check.py.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The runs use the UI, a sandboxed run, the browser broker, the registry cache,
# the toolchain from ./setup.sh install node, and Chrome; only the models are
# scripted (tests/support/standin.py, the "webapp" scenario on the Node
# repository). The supported path: nobody is asked how the application starts;
# each candidate's launch is the project's own (package.json's start and build
# scripts, its lockfile), recorded with the candidate, started and probed
# before the browser check; round 1's change builds and fails its browser check,
# attributed to the change; the repair is built, checked again and passes. The
# launch-failure path: the change adds a dependency that preparation cannot
# install while the base prepares, a block, and a coordinator that selects it
# anyway is refused; it never reaches the gate and cannot be published. How the
# other kinds of failure are attributed is checked in
# tests/execution/test_webapp_build.py. The live check tests replace the model
# path, so they never reach a provider.

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from tests.planning.test_specialists import _need_browser, _ready_task, _run
from tests.support.claude_fixture import toolchains_root

# A web feature checked in a browser.
WEB = ["prepare", "implement", "browser-validation", "independent-review"]

TASK = "The counter's Add one button adds two"


# Function-scoped fixture: the stand-in UI for the Node web application with the
# stand-in GitHub selected, keeping the toolchains and the suite's npm cache.
# Errors: Skips when Chrome or Node is missing, or fails when HASKAP_NODE_TESTS=required
#   and Node is missing.
# Side effects: Stops the server and its children and removes the switch directory
#   afterwards.
@pytest.fixture
def node_ui(tmp_path, monkeypatch):
    _need_browser()
    from harness.github import auth
    from harness.github import client as gh_client
    from harness.runtime import toolchains
    from tests.support import standin

    if toolchains.node() is None:
        if os.environ.get("HASKAP_NODE_TESTS") == "required":
            pytest.fail("Node is not installed: ./setup.sh install node")
        pytest.skip("Node is not installed (./setup.sh install node)")
    # Keep the toolchains and the suite's npm cache (tests/conftest.py) though
    # the stand-in moves the data directories.
    npm_cache = os.environ["HASKAP_NPM_CACHE"]
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
                 "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                 "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE",
                 "HASKAP_JOURNEY_CHANGE", "HASKAP_JOURNEY_SELECT_ANYWAY", "HASKAP_NPM_CACHE",
                 "HASKAP_TOOLCHAINS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setenv("HASKAP_NPM_CACHE", npm_cache)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("node", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, scenario="webapp", webapp="node")
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    ui["switches"] = switches
    yield ui
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    for child in list(ui["state"].started.values()):
        try:
            child.process.wait(timeout=30)
        except Exception:  # noqa: BLE001 - a child that will not end is killed
            child.process.kill()
    shutil.rmtree(switches, ignore_errors=True)


# Turns on a stand-in switch by writing value to the switch file name.
def _switch(ui, name: str, value: str = "1") -> None:
    ui["switches"].mkdir(parents=True, exist_ok=True)
    (ui["switches"] / name).write_text(value)


# Returns: The events whose event is name.
def _of(events, name):
    return [e for e in events if e["event"] == name]


# Returns: The error run_diff gives for run_dir.
# Errors: AssertionError when run_diff has no error.
def _not_publishable(st, run_dir: Path) -> str:
    got = st.run_diff(run_dir)
    assert got.get("error"), got
    return got["error"]


# ------------------------------------------------------------------ the supported path

# The launch is resolved from the project (npm ci, npm run build, npm run start on the
# pinned Node), round 1 fails its browser check as an application fault, the repair
# passes on a new revision, and the run is approvable.
@pytest.mark.browser
def test_the_node_application_is_prepared_built_checked_repaired_and_rechecked(node_ui):
    st = node_ui["state"]
    assert "app" not in st.setup("", stack=WEB)["parameters"]
    ticket = _ready_task(st, TASK)
    run_dir, events = _run(st, ticket, WEB)
    launch = _of(events, "app_launch")[0]
    assert (launch["status"], launch["resolved_from"]) == ("resolved", "project")
    [svc] = launch["services"]
    assert (svc["runtime"], svc["argv"], svc["prepare"], svc["build"]) == (
        "node", ["npm", "run", "start"], ["npm", "ci"], ["npm", "run", "build"])
    assert launch["environment"]["node"]["pinned"]
    assert [e["ready"] for e in _of(events, "app_readiness")] == [True, True]
    builds = _of(events, "build")
    assert builds[0]["tests_passed"], "the change's own node --test suite passed"
    first, second = _of(events, "specialist_checked")[:2]

    assert first["round"] == 1 and first["outcome"] == "failed" and first["reproduced"]
    assert first["blocking"] and first["classification"] == "application"
    assert first["assertions"][0]["expected"] == "1" and first["assertions"][0]["actual"] == "0"
    art = run_dir / first["artifacts"]
    prep, build, start = json.loads((art / "session.json").read_text())["phases"][:3]
    assert prep["phase"] == "prepare" and prep["exit_code"] == 0
    from harness.runtime import toolchains

    node = toolchains.declared()["node"]                    # the pin is the expectation
    assert prep["toolchain"]["node"] == node["version"] and prep["toolchain"]["npm"] == node["npm"]
    assert prep["lockfile"]["file"] == "package-lock.json" and len(prep["lockfile"]["sha256"]) == 64
    assert prep["network"] == "registry"
    assert build["exit_code"] == 0 and start["ready"]
    assert "esbuild 0.28.2 wrote dist/app.js" in (art / "build-web.log").read_text()
    reg = json.loads((art / "registry.json").read_text())
    assert reg["requests"] >= 2 and not reg["refused"] and not reg["missing"]

    assert second["round"] == 2 and second["outcome"] == "passed" and not second["blocking"]
    assert second["revision"] != first["revision"], "the repair is checked again"
    [gate] = _of(events, "gate")
    [browser] = [f for f in gate["findings"] if f["check"] == "required_check:browser_acceptance"]
    assert browser["passed"]
    assert _of(events, "ticket_outcome")[0]["status"] == "awaiting_approval"
    assert st.run_diff(run_dir).get("error") is None, "the one approvable ending"


# ------------------------------------------------------------------ the failures

# A change whose dependency cannot be installed fails as a launch fault with evidence
# from the base, the coordinator's selections are refused as not eligible, and the run
# escalates without a gate and cannot be published.
@pytest.mark.browser
def test_a_dependency_the_change_adds_and_cannot_install_keeps_it_from_approval(node_ui):
    st = node_ui["state"]
    _switch(node_ui, "change", "unavailable-dependency")
    _switch(node_ui, "select-anyway")
    run_dir, events = _run(st, _ready_task(st, TASK), WEB)
    first = _of(events, "specialist_checked")[0]
    assert first["classification"] == "launch" and first["outcome"] == "failed"
    assert first["blocking"]
    assert any("lockfile does not pin: left-pad@1.3.0" in e for e in first["evidence"])
    assert any("on the base revision the same launch became ready" in e
               for e in first["evidence"])
    statuses = [s for e in _of(events, "candidate_statuses") for s in e["statuses"]]
    assert [s["state"] for s in statuses] == ["failed_check", "failed_check"]
    assert statuses[0]["reasons"][0].startswith("browser acceptance: The application did not "
                                                "become ready")
    assert "left-pad@1.3.0" in statuses[0]["reasons"][0], "the builder is told what it needed"
    assert not any(v["verdict"] == "block" for v in _of(events, "verdict")), "no reviewer block"
    # The coordinator selected it each round; the selection rules refused.
    refused = _of(events, "selection_refused")
    assert len(refused) == 2 and {e["reason"] for e in refused} == {"not_eligible"}
    assert not _of(events, "gate") and not _of(events, "candidate_selected")
    assert _of(events, "ticket_outcome")[0]["status"] == "escalated_round_cap"
    assert "not approvable" in _not_publishable(st, run_dir)


# ------------------------------------------------------------------ the live check's guards

# Loads scripts/live_check.py and runs its main() with argv, the per-provider model call
# replaced by a recorder and the key sources by keys.
# Returns: (exit code, providers called, the attempts log path).
def _live_check(monkeypatch, tmp_path, *argv, keys=None):
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("live_check", Path(__file__).resolve().parents[2]
                                                  / "scripts" / "live_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []

    # Records the provider and returns a zero-cost result instead of calling a model.
    async def no_model(provider, model, per_test, out):
        calls.append(provider)
        return {"provider": provider, "calculated_usd": 0.0, "spent_usd": 0.0,
                "envelope_usd": per_test}
    monkeypatch.setattr(mod, "_one", no_model)
    monkeypatch.setattr(mod, "load_keys", lambda: keys or {"ANTHROPIC_API_KEY": "file",
                                                           "OPENAI_API_KEY": "file"})
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(sys, "argv", ["live_check.py", *argv])
    return mod.main(), calls, tmp_path / "state" / "haskap" / "live-checks" / "attempts.jsonl"


# Without approval the live check prints its plan only, a wrong approved amount is
# refused, and the exact amount runs both providers.
def test_the_live_check_runs_only_with_the_exact_exposure_approved(monkeypatch, tmp_path, capsys):
    code, calls, log = _live_check(monkeypatch, tmp_path)
    assert code == 0 and calls == [] and not log.exists(), "no approval: the plan only"
    assert '"aggregate_usd": 1.0' in capsys.readouterr().out
    code, calls, log = _live_check(monkeypatch, tmp_path, "--approve-usd", "2.00")
    assert code == 2 and calls == [] and not log.exists()
    code, calls, _ = _live_check(monkeypatch, tmp_path, "--usd-per-test", "0.25",
                                 "--approve-usd", "0.50")
    assert code == 0 and calls == ["anthropic", "openai"]


# A live check with a provider key missing exits 2 before any call or attempt record.
def test_a_live_check_without_a_key_is_refused_before_any_call(monkeypatch, tmp_path):
    code, calls, log = _live_check(monkeypatch, tmp_path, "--approve-usd", "1.00",
                                   keys={"ANTHROPIC_API_KEY": "file", "OPENAI_API_KEY": "none"})
    assert code == 2 and calls == [] and not log.exists()


# The first approved live check records its attempt; a second one without --again is
# refused before any call.
def test_a_second_live_check_is_never_started_automatically(monkeypatch, tmp_path):
    code, calls, log = _live_check(monkeypatch, tmp_path, "--approve-usd", "1.00")
    assert code == 0 and calls == ["anthropic", "openai"] and log.exists()
    code, calls, _ = _live_check(monkeypatch, tmp_path, "--approve-usd", "1.00")
    assert code == 2 and calls == [], "the attempt is recorded before any call; a second needs --again"
