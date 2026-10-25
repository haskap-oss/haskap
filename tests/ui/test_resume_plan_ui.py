# tests/ui/test_resume_plan_ui.py
# Purpose: Checks the run page's resume: its work plan, estimate and request limit, and
#   the "Approve the larger resume" control of a run that paused before sending.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The page shows what the resume reuses, what it makes again and why, the estimate per
# role (said to be an estimate) and what may change; Resume sends the digest of the plan
# shown and the limit the person set, and the resume the page starts carries both
# (--approved-plan, --request-limit), so the run is held to what was shown. A run that
# paused before sending says why in one sentence and offers "Approve the larger resume"
# instead of a plain Resume; it starts harness resume --approve-larger.
# SYNTHETIC runs from tests/support/resume_chain_world.py (stand-in plan sessions), the
# real UI server and page; the resumes the page starts are stand-in children that exit
# at once. HASKAP_TEST_SHOTS names a directory for screenshots (stand-in).

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

import pytest

from harness.models import Role
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.resume_chain_world import CONFIG, World
from tests.support.shots import shots_folder

SHOTS = shots_folder("resume-plan-ui")
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# A UI server on a free port over synthetic runs: an interrupted resume of an escalated
# run, a run paused before sending, a stopped run already resumed by a later one, and a
# stopped run with no recorded request limit.
# Returns: yields the base URL, the argv list of every resume started, a signed-in owner
# session and the runs folder; shuts the server down afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server

    w = World(tmp_path / "w", monkeypatch)
    # An interrupted resume of a run its gate escalated: its own resume takes
    # every finished call up and runs the rest of the workflow.
    w.run("run-orig", outcome="escalated_gate")
    w.run("run-plan", "run-orig", stop_after=1)
    # A run that paused before sending: a call outside its approved plan.
    w.run("run-pa", stop_after=2)
    w.run("run-paused", "run-pa", models={Role.SYNTHESIZER: "openai/gpt-5.6-luna"})
    # A stopped run a later run already resumed, and that later run.
    w.run("run-r1", stop_after=1)
    w.run("run-r2", "run-r1", stop_after=1)
    # A stopped run that recorded no request limit: nothing is known to be left.
    w.run("run-unbounded", stop_after=1, guard=False)
    config = load_config(CONFIG).model_copy(update={"runs_root": w.runs})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    spawned: list[list[str]] = []

    # Records the resume's argv and starts a stand-in child that exits at once with
    # status 2.
    def spawn(argv, **kw):
        spawned.append(list(argv))
        return subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(2)"], **kw)

    state.spawn = spawn
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "spawned": spawned, "session": signin.owner_session(base),
               "runs": w.runs}
    finally:
        srv.shutdown()
        srv.server_close()


# Returns the argument after name in argv, or None when name is absent.
def _arg(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


# Opens the run's page signed in and waits for the data-part part.
def _open(page, served, run: str, part: str) -> None:
    signin.open_signed_in(page, served["base"], f"/#run/{run}", session=served["session"])
    page.js(f"await until(() => document.querySelector('[data-part={part}]'), 30000); return 1")


# The resume plan shows reused calls, what may be asked again and an estimate without
# dollars; Resume passes the shown plan's digest and the person's request limit, the
# default limit being what is left of the task's budget.
def test_the_page_shows_the_plan_and_resumes_held_to_it(served, tmp_path):
    from harness.record import resume_preview, work_plan

    want = work_plan.compute(served["runs"] / "run-plan", config_path=CONFIG)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-plan", "resume-plan")
        shown = page.js("""const b = document.querySelector('[data-part=resume-plan]');
            const lim = document.getElementById('resume-request-limit-n');
            return {text: b.innerText, limit: lim ? lim.value : null,
                    est: b.querySelector('[data-part=resume-plan-estimate]').innerText}""")
        page.js("document.querySelector('#resume-request-limit [data-part=request-limit-change]').click();"
                " const n = document.getElementById('resume-request-limit-n'); n.value = '30';"
                " n.dispatchEvent(new Event('input')); return 1")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('[data-part=resume-plan]').scrollIntoView({block: 'start'}); return 1")
            page.shot(SHOTS / "resume-plan-standin.png")
        page.js("document.querySelector('[data-part=resume-run]').click(); return 1")
        page.js("await until(() => !location.hash.includes('run-plan'), 20000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "4 finished calls reused" in shown["text"], shown["text"]
    assert "Escalation summary may be asked again" in shown["text"]
    assert "This is an estimate" in shown["est"] and "$" not in shown["text"]
    # An interrupted run: the rest of its workflow runs, so the plan cannot
    # bound it; it has what is left of the task's budget
    # (harness.subscription.request_budget), never none; the person may lower it.
    left = resume_preview.preview(served["runs"] / "run-plan", config_path=CONFIG,
                                  check_ticket=False)["request_limit"]
    assert want["rest_open"]
    assert left["kind"] == "rest" and shown["limit"] == str(left["limit"]) and left["limit"] > 30
    argv = served["spawned"][-1]
    assert _arg(argv, "--approved-plan") == want["sha256"]
    assert _arg(argv, "--request-limit") == "30"
    assert "--approve-larger" not in argv
    assert resume_preview  # the same computation the CLI renders


# A run paused before sending says why, offers only "Approve the larger resume" (not a
# spending approval), and that starts the resume with --approve-larger and who approved
# it.
def test_a_paused_run_offers_to_approve_the_larger_resume(served, tmp_path):
    lv = None
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-paused", "resume-approve-larger")
        shown = page.js("""return {why: document.querySelector('[data-part=resume-scope-why]').innerText,
            plain: !!document.querySelector('[data-part=resume-run]'),
            head: document.body.innerText}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('[data-part=resume-scope-why]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / "scope-guard-pause-standin.png")
        page.js("document.querySelector('[data-part=resume-approve-larger]').click(); return 1")
        page.js("await until(() => !location.hash.includes('run-paused'), 20000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown["why"].startswith("Paused before sending: Coordinator was finished"), shown["why"]
    assert not shown["plain"], "no plain Resume beside the approval"
    assert "End and keep the work" not in shown["head"], "not a spending approval"
    assert "Paused before work outside its approved plan" in shown["head"]
    argv = served["spawned"][-1]
    assert "--approve-larger" in argv and _arg(argv, "--approved-by") == "you, on the run page"
    assert lv is None and json.dumps(argv)


# A run already resumed offers no second Resume, says so once in the headline and links
# to the later run, which still offers its own resume.
def test_a_run_a_later_run_resumed_points_there_and_offers_no_second_resume(served, tmp_path):
    from harness.ui import reader

    assert reader.live_view(served["runs"] / "run-r1")["phase"]["resumed_as"] == "run-r2"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-r1", "run-headline")
        shown = page.js("""return {head: document.querySelector('[data-part=run-headline]').innerText,
            resume: !!document.querySelector('[data-part=resume-run]'),
            box: document.querySelector('[data-part=run-summary]').innerText,
            notes: [...document.querySelectorAll('.run-note')].map(n => n.innerText)}""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert not shown["resume"], "no second resume of a run already resumed"
    assert shown["head"].startswith("Continued in "), shown
    # Said once, by the headline; one line says where the work continues, with its link.
    assert shown["box"].lower().count("continued in") == 1, shown["box"]
    assert [n for n in shown["notes"] if n.startswith("Its work continues in")] == [
        shown["head"].replace("Continued in", "Its work continues in") + ". Open it"], shown["notes"]
    # The later run is still offered its own resume.
    assert reader.live_view(served["runs"] / "run-r2")["phase"]["action"] == "resume"


# A run with no requests left asks for a limit (the editor open and empty, never
# "Request limit: 0"), and Resume without one shows an error and starts nothing.
def test_a_resume_with_no_requests_left_asks_for_a_limit_never_offers_zero(served, tmp_path):
    before = len(served["spawned"])
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-unbounded", "request-limit-line")
        shown = page.js("""const b = document.getElementById('resume-request-limit');
            return {line: b.querySelector('[data-part=request-limit-line]').innerText,
                    open: !b.querySelector('.request-limit-edit').hidden,
                    value: document.getElementById('resume-request-limit-n').value}""")
        page.js("document.querySelector('[data-part=resume-run]').click(); return 1")
        said = page.js("await until(() => document.querySelector('[data-part=error-box]'), 10000);"
                       " return document.querySelector('[data-part=error-box]').innerText")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Request limit: 0" not in shown["line"], shown
    assert shown["line"].startswith("No model requests are left for this task"), shown
    assert shown["open"] and shown["value"] == "", shown
    assert "no model requests left" in said.lower(), said
    assert len(served["spawned"]) == before, "nothing was started"
