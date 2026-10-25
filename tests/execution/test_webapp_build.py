# tests/execution/test_webapp_build.py
# Purpose: Checks browser acceptance on an application that must be prepared, built and
#   started, and how each kind of failure is attributed (application, change, environment).
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_browser_resume.py
#   imports Spec, _own_tmp and _ticket; 12 other test modules (tests/execution, planning,
#   journeys, review_gate) import _own_tmp.
# Real sessions: the candidate is copied into a bubblewrap sandbox with no network but its
# own loopback, its dependencies are installed there from the wheel it carries
# (tests/support/webapp_fixture.py), it is built and started, and headless Chrome checks it.
# The model is replaced by an acceptance agent's steps sent through the browser tool's own
# executor, so session, assertions, replay and attribution are the production ones. The
# launch is the one its builder states (webapp_fixture.LAUNCH), and the sandbox has no network:
# a dependency not in the repository cannot be installed, and a page asking for another site
# is refused, with the refusal recorded. A launch that fails, and how the base revision's
# start decides whose failure it is, is tests/execution/test_launch_contract.py's.

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from harness.agents.schemas import BrowserAcceptanceOut, BrowserCheckOut
from tests.planning.test_specialists import _need_browser
from tests.support import webapp_fixture as fx

pytestmark = pytest.mark.browser

PLAN = [{"op": "goto", "path": "/"}, {"op": "screenshot", "name": "home"},
        {"op": "click", "selector": "#inc"},
        {"op": "assert_text", "selector": "#count", "text": "1"}]


# Stand-in specialist spec for runners.browser_acceptance: the browser-acceptance@1 profile
# with blocking authority, no model, and a 300 second timeout.
class Spec:
    # The profile's reference and authority, as the runner reads them.
    class profile:
        ref = "browser-acceptance@1"

        # The profile's authority kind.
        class authority:
            kind = "blocking"
    model = None
    timeout_seconds = 300


# A ticket whose definition of done is that pressing Add one once shows 1.
def _ticket():
    from types import SimpleNamespace

    return SimpleNamespace(id="T-1", problem="Add one should add one.",
                           definition_of_done="1. Pressing Add one once shows 1.")


# Stand-in acceptance agent: runs PLAN through the browser tool's BrowserExecutor, built from
# the browser settings the runner passes, then closes the executor.
# Returns: (a BrowserAcceptanceOut with criterion 1 checked by assertion A1, None).
async def _agent(**kw):
    from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

    b = kw["browser"]
    ex = BrowserExecutor(b["app_dir"], b["artifacts"], b["app"], b["seconds"], b["viewport"])
    try:
        for step in PLAN:
            ex(HaskapBrowserAction(**step))
    finally:
        ex.close()
    return BrowserAcceptanceOut(checks=[BrowserCheckOut(
        criterion="1", assertions=["A1"], outcome="checked")]), None


# Runs browser acceptance of `app_dir` as candidate-a with the stand-in agent.
# Inputs: `base` is the base revision, copied afresh for each control check; `app`
#   overrides the fixture's launch (webapp_fixture.launch_of).
# Returns: (the runner's result, the run directory).
def _check(tmp: Path, app_dir: Path, *, base: Path | None = None, app=None):
    from harness.specialists import runners

    run_dir = tmp / "run"
    control = None
    if base is not None:
        # Copies `base` to a new control-N directory under `tmp` for each call.
        def control():
            # A fresh copy each time, as the engine makes one; removed after.
            dest = tmp / f"control-{len(list(tmp.glob('control-*')))}"
            shutil.copytree(base, dest, symlinks=True)
            return dest
    return asyncio.run(runners.browser_acceptance(
        traced=_agent, ticket=_ticket(), candidate_id="candidate-a", revision="1" * 40,
        app_dir=app_dir, run_dir=run_dir, specialist=Spec, app=app or fx.launch_of(app_dir),
        config=None, config_path=None, round_no=1, control=control)), run_dir


# Lists processes a session started that are still running: the application's server, the
# browser worker, or a sandbox around a copy. Only this test's sessions count, found by
# their copies under `own` (_own_tmp), since other test processes may run sessions too.
# Returns: "pid: argv" lines, empty when nothing is left.
def _leftovers(own: Path) -> list[str]:
    from tests.support import procs

    out = []
    for pid, argv in procs.started_here(holding=own).items():
        if not argv:
            continue
        server = Path(argv[0]).name.startswith("python") and argv[1:2] == ["serve.py"]
        worker = any(a.endswith("browser_worker.py") for a in argv)
        sandbox = Path(argv[0]).name == "bwrap" and any("haskap-app-" in a for a in argv)
        if server or worker or sandbox:
            out.append(f"{pid}: {' '.join(argv)[:120]}")
    return out


# Generator for a fixture: a temporary directory set as $TMPDIR for this test's sessions and
# the processes it starts, removed afterwards. Kept short because sockets are made in it.
# Yields: the directory.
def _own_tmp(monkeypatch):
    import shutil
    import tempfile

    own = Path(tempfile.mkdtemp(prefix="hx-"))
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setattr(tempfile, "tempdir", None)
    yield own
    shutil.rmtree(own, ignore_errors=True)


# Skips unless Chrome and Playwright are here; provides the test's own temporary directory.
@pytest.fixture
def browser_ok(monkeypatch):
    _need_browser()
    yield from _own_tmp(monkeypatch)


# A good application is prepared, built, started and checked: the assertion passes, each
# phase is logged, the page was captured, nothing was refused, and nothing is left running.
def test_a_built_application_is_prepared_built_started_and_checked(tmp_path, browser_ok):
    app = fx.write(tmp_path / "good", script=fx.FIXED)
    r, run_dir = _check(tmp_path, app)
    art = run_dir / r.artifacts
    assert r.outcome == "passed" and not r.blocking, r.summary
    [a] = r.assertions
    assert a["passed"] and a["expected"] == "1" and a["actual"] == "1"
    # Each step is on the record, with its own log.
    import json

    phases = json.loads((art / "session.json").read_text())["phases"]
    assert [p["phase"] for p in phases] == ["prepare", "build", "start"]
    assert phases[0]["exit_code"] == 0 and phases[1]["exit_code"] == 0 and phases[2]["ready"]
    # Prepared: the build imports counterfmt (and exits otherwise), and it built the page.
    assert "import counterfmt" in fx.BUILD
    assert "wrote dist/index.html" in (art / "build-web.log").read_text()
    port = phases[2]["port"]
    assert f"serve: ready on {port}" in (art / "app-web.log").read_text()
    # The browser reached the candidate: the page answered and was captured.
    steps = json.loads((art / "steps.json").read_text())
    assert steps[0]["ok"] and steps[0]["url"].startswith(f"http://127.0.0.1:{port}/")
    assert any(p.suffix == ".png" for p in (art / "screenshots").iterdir())
    assert r.blocked == [], "it asked for nothing outside the sandbox"
    # Nothing it started is left running, and its copy is gone.
    assert _leftovers(browser_ok) == []
    assert not list(browser_ok.glob("haskap-app-*"))


# A defect that reproduces with the environment complete blocks, classified application,
# with the expected and actual values, the replay, and nothing asked outside the sandbox.
def test_a_reproducible_defect_with_the_environment_complete_blocks(tmp_path, browser_ok):
    app = fx.write(tmp_path / "adds-two")
    r, run_dir = _check(tmp_path, app)
    assert r.outcome == "failed" and r.reproduced and r.blocking
    assert r.classification == "application"
    assert any("assertion A1" in e and "'1'" in e and "'2'" in e for e in r.evidence)
    assert any("failed the same way" in e for e in r.evidence)
    assert any("asked for nothing outside it" in e for e in r.evidence)
    assert (run_dir / r.artifacts / "replay" / "steps.json").exists()
    assert _leftovers(browser_ok) == []


# A change loading its script from another site: the sandbox refuses it, the count never
# changes, and the replay fails the same way. The base asked for nothing outside, so this
# is change_dependency, incomplete and not blocking: needing a resource the sandbox cannot
# give is not shown to be a defect in the code.
def test_a_reproducible_failure_from_a_refused_resource_does_not_block(tmp_path, browser_ok):
    base = fx.write(tmp_path / "base", script=fx.FIXED)
    app = fx.write(tmp_path / "cdn", script=fx.FIXED, page=fx.PAGE.replace(
        '<script src="app.js">', '<script src="https://cdn.example.net/counter/app.js">'))
    r, _run_dir = _check(tmp_path, app, base=base)
    assert r.outcome == "incomplete" and r.reproduced, r.summary
    assert r.classification == "change_dependency" and not r.blocking
    assert r.blocked and "cdn.example.net" in r.blocked[0]
    assert any("assertion A1" in e for e in r.evidence)
    assert any("refused by the sandbox" in e and "cdn.example.net" in e for e in r.evidence)
    assert any("on the base revision the page asked for none of these" in e for e in r.evidence)
    assert "does not block" in r.summary
    assert _leftovers(browser_ok) == []


# A refused resource is still the change's when the base also fails the steps: the base
# usually has the bug the task fixes, and what counts is that its page never asked for the
# resource.
def test_a_refused_resource_the_base_also_fails_without_is_still_the_change_s(tmp_path,
                                                                            browser_ok):
    base = fx.write(tmp_path / "base")                    # adds two
    app = fx.write(tmp_path / "cdn", script=fx.FIXED, page=fx.PAGE.replace(
        '<script src="app.js">', '<script src="https://cdn.example.net/counter/app.js">'))
    r, _ = _check(tmp_path, app, base=base)
    assert r.classification == "change_dependency" and r.outcome == "incomplete"
    assert any("asked for none of these" in e and "fails the same steps" in e for e in r.evidence)


# A resource both revisions ask for and cannot have is the environment's: incomplete and
# not blocking.
def test_a_resource_both_revisions_need_and_cannot_have_is_the_environment(tmp_path, browser_ok):
    page = fx.PAGE.replace('<script src="app.js">',
                           '<script src="https://cdn.example.net/counter/app.js">')
    base = fx.write(tmp_path / "base", page=page)
    app = fx.write(tmp_path / "cand", script=fx.FIXED, page=page)
    r, _ = _check(tmp_path, app, base=base)
    assert r.classification == "environment" and r.outcome == "incomplete" and not r.blocking
    assert any("asked for the same resources" in e for e in r.evidence)


# The same supported path as a whole run through the page (prepare, build,
# check, repair, recheck) is tests/journeys/test_node_journeys.py's, on the
# real Node toolchain; a launch the builder states is
# tests/execution/test_launch_contract.py's.
