# tests/execution/test_browser_resume.py
# Purpose: Checks that a browser acceptance call stopped by a pause and continued in a resumed
#   run starts its new session with a goto, is told what its earlier session recorded, and
#   carries that session's evidence only when the revision matches and the call was unfinished.
# Used by: pytest (scripts/run_tests.py collects it).
# The resumed call continues its conversation, but its browser session is new: the
# application is started again on the same revision and the page is at about:blank. The
# agent is told to begin with goto and given the assertions (with outcomes) its earlier
# session recorded on this revision. A first action that is not a goto is preceded by
# Haskap opening the application, as a recorded step so a replay does the same. The earlier
# session's assertions and screenshots on the same revision are carried into this call's
# result, marked as the earlier session's and replayed from their own steps (a failure
# there still reproduces and blocks); a different revision, or a call the origin finished,
# carries nothing.
# Sessions are real: the counter application of tests/support/webapp_fixture.py in a
# sandbox with no network and headless Chrome, driven through the browser tool's own
# executor in place of a model. Origin records are simulated (an `app_launch` line naming
# the revision) in a temporary directory; no real run is read.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents.schemas import BrowserAcceptanceOut, BrowserCheckOut
from tests.execution.test_webapp_build import Spec, _own_tmp, _ticket
from tests.planning.test_specialists import _need_browser
from tests.support import webapp_fixture as fx

pytestmark = pytest.mark.browser

REV = "3" * 40
ORIGIN = "run-origin00001"
# The earlier session: it opened the page, took a screenshot, pressed Add one
# and found the seeded bug (2, not 1).
EARLIER = [{"op": "goto", "path": "/"}, {"op": "screenshot", "name": "earlier-home"},
           {"op": "click", "selector": "#inc"},
           {"op": "assert_text", "selector": "#count", "text": "1"}]
# The continued agent's steps: its first action is not a goto.
CONTINUED = [{"op": "click", "selector": "#inc"},
             {"op": "assert_visible", "selector": "#inc"}]


# Skips (or fails, when browser tests are required) without bubblewrap, Chrome and
# Playwright, then provides a private short temporary directory for sessions and the
# processes they start; function scope.
@pytest.fixture
def browser_ok(monkeypatch):
    _need_browser()
    yield from _own_tmp(monkeypatch)


# Runs the browser steps `plan` through a real BrowserExecutor serving `app_dir`, writing
# its artifacts (steps.json, screenshots) into `art`, and closes the session.
def _steps(art: Path, app_dir: Path, plan: list[dict]) -> None:
    from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

    ex = BrowserExecutor(str(app_dir), str(art), fx.launch_of(app_dir), 300, [1280, 800])
    try:
        for step in plan:
            ex(HaskapBrowserAction(**step))
    finally:
        ex.close()


# Builds a simulated origin run under `tmp`/runs that paused in browser acceptance of
# candidate-a in its first build round, after its session ran EARLIER; the audit log names `revision` in an
# app_launch line and, when `finished`, also records the specialist check as finished.
# Returns: the origin run directory.
def _origin(tmp: Path, app_dir: Path, *, revision: str = REV, finished: bool = False) -> Path:
    origin = tmp / "runs" / ORIGIN
    art = origin / "specialists" / "acceptance" / "candidate-a-r1"
    art.mkdir(parents=True)
    _steps(art, app_dir, EARLIER)
    lines = [{"event": "app_launch", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
              "revision": revision, "status": "resolved"},
             {"event": "role_ended", "stage": "acceptance", "role": "browser_acceptance",
              "round": 1, "candidate_id": "candidate-a", "outcome": "paused"}]
    if finished:
        lines.append({"event": "specialist_checked", "round": 1, "candidate_id": "candidate-a",
                      "role": "browser_acceptance", "stage": "acceptance", "outcome": "failed"})
    (origin / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return origin


# Runs runners.browser_acceptance for a resumed run continuing from `origin`, with a
# stand-in agent that records what it was told and then runs CONTINUED.
# Returns: (the specialist result, the resumed run directory, a dict with the agent's
#   continued-session note and message).
def _resume(tmp: Path, app_dir: Path, origin: Path):
    from harness.agents.roles import CONTINUED_NOTE
    from harness.specialists import runners

    told: dict = {}

    # Stand-in for the traced browser agent: captures the CONTINUED_NOTE and message it
    # received, drives the session with CONTINUED and reports criterion 1 as checked by A1.
    async def agent(**kw):
        b = kw["browser"]
        told["note"] = b.get(CONTINUED_NOTE, "")
        told["message"] = kw["message"]
        _steps(Path(b["artifacts"]), Path(b["app_dir"]), CONTINUED)
        return BrowserAcceptanceOut(checks=[BrowserCheckOut(
            criterion="1", assertions=["A1"], outcome="checked")]), None

    run_dir = tmp / "runs" / "run-resumed0001"
    r = asyncio.run(runners.browser_acceptance(
        traced=agent, ticket=_ticket(), candidate_id="candidate-a", revision=REV,
        app_dir=app_dir, run_dir=run_dir, specialist=Spec, app=fx.launch_of(app_dir),
        config=None, config_path=None, round_no=1, origin=origin))
    return r, run_dir, told


# A continued call on the same revision is told about the new session and the earlier
# assertions, starts with a Haskap goto, and carries the earlier failing assertion and
# screenshot, which replay and block.
def test_a_continued_call_starts_with_goto_is_told_what_it_did_and_keeps_its_evidence(
        tmp_path, browser_ok):
    app = fx.write(tmp_path / "adds-two")
    origin = _origin(tmp_path, app)
    r, run_dir, told = _resume(tmp_path, app, origin)
    art = run_dir / r.artifacts

    # (a) Told plainly: a new session on the same revision, at about:blank,
    # goto first; and what the earlier session recorded, with its outcome.
    note = told["note"]
    assert "about:blank" in note and "goto('/')" in note and REV[:12] in note
    assert "- A1 text #count: expected '1', FAILED (found '2')" in note
    assert "do not repeat them" in note
    # Never in the call's message: the conversation it goes on from keeps its key.
    assert "about:blank" not in told["message"]

    # The new session's first step is the goto Haskap made, not the click on about:blank.
    steps = json.loads((art / "steps.json").read_text())
    assert steps[0]["op"] == "goto" and steps[0]["ok"] and "about:blank" not in steps[0]["url"]
    assert steps[1]["op"] == "click" and steps[1]["ok"]

    # (b) The earlier session's assertion and screenshot, carried and marked.
    earlier = [a for a in r.assertions if a.get("session")]
    assert [a["id"] for a in earlier] == [f"earlier:{ORIGIN}:A1"]
    assert earlier[0]["session"] == f"earlier-{ORIGIN}" and not earlier[0]["passed"]
    own = [a for a in r.assertions if not a.get("session")]
    assert [a["id"] for a in own] == ["A1"] and own[0]["passed"]
    shot = next(s for s in r.screenshots if s.get("session"))
    assert shot["name"] == "earlier-home" and (run_dir / shot["path"]).is_file()
    assert str(run_dir) not in shot["path"] and ORIGIN in shot["path"]
    # Still replayable: its own steps, replayed in a session of their own, fail the same way.
    assert r.outcome == "failed" and r.reproduced and r.blocking, r.summary
    assert (art / f"replay-earlier-{ORIGIN}" / "steps.json").exists()
    assert any("earlier browser session" in e for e in r.evidence)
    # The origin's record is only read.
    assert not list((origin / "specialists").rglob(f"earlier-{ORIGIN}"))


# An origin session on a different revision, or a call the origin finished, carries no
# earlier assertions or screenshots into the resumed call.
def test_another_revision_or_a_finished_call_carries_nothing(tmp_path, browser_ok):
    app = fx.write(tmp_path / "fixed", script=fx.FIXED)
    origin = _origin(tmp_path, app, revision="4" * 40)
    r, run_dir, told = _resume(tmp_path, app, origin)
    assert not any(a.get("session") for a in r.assertions)
    assert not any(s.get("session") for s in r.screenshots)
    assert "earlier session recorded no assertion" in told["note"]
    assert not list((run_dir / r.artifacts).glob("earlier-*"))
    assert r.outcome == "passed", r.summary

    fin = tmp_path / "finished"
    origin2 = _origin(fin, app, finished=True)
    r2, run_dir2, _ = _resume(fin, app, origin2)
    assert not any(a.get("session") for a in r2.assertions)
    assert not list((run_dir2 / r2.artifacts).glob("earlier-*"))


# In any browser session, a first action that is not a goto is preceded by Haskap opening
# the application, and the agent is told so in that action's observation.
def test_a_fresh_session_never_acts_on_about_blank(tmp_path, browser_ok):
    from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction

    app = fx.write(tmp_path / "fixed", script=fx.FIXED)
    art = tmp_path / "art"
    ex = BrowserExecutor(str(app), str(art), fx.launch_of(app), 300, [1280, 800])
    try:
        obs = ex(HaskapBrowserAction(op="fill", selector="#nothing", text="x"))
        then = ex(HaskapBrowserAction(op="click", selector="#inc"))
    finally:
        ex.close()
    # Joins the text parts of an observation's model-facing content.
    def text(o) -> str:
        return "\n".join(getattr(c, "text", "") for c in o.to_llm_content)

    assert "about:blank" in text(obs) and "opened / first: ok" in text(obs)
    assert "about:blank" not in text(then)
    steps = json.loads((art / "steps.json").read_text())
    assert [s["op"] for s in steps[:3]] == ["goto", "fill", "click"] and steps[0]["ok"]
