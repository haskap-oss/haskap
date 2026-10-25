# tests/ui/test_request_budget_ui.py
# Purpose: Checks how the run page shows and changes a run's request limit when it is
#   resumed, in Chrome.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_request_allowance_ui.py (LINE, READY, STARTED, _arg, _open, served) and
#   tests/ui/test_permission_words.py (SIZES, _open, served).
#
# Before Start, the limit line and "Approve the larger budget" are covered by
# tests/ui/test_request_allowance_ui.py.
# A resume whose remaining work is not known shows what is left of the task's budget the
# same way, never "none".
# A run that paused before sending says what would be repeated or added, why, and how
# many more requests approving gives; "Keep it stopped" ends it there and nothing more
# is offered.
# Simulated connections and stand-in runs (the world fixture of
# tests/ui/test_stack_ui.py, tests/support/resume_chain_world.py); the runs the page
# starts are stand-in children that exit at once. HASKAP_TEST_SHOTS names a directory
# for screenshots (labelled -standin).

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
from tests.ui.test_stack_ui import (
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("request-budget-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Scrolls `selector` to the top of the page's scroller and takes a screenshot named
# `name`, only when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str, selector: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    # Within the page's own scroller (#chat); the action bar is always in view.
    page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
            " if (e && c && !e.closest('#actionbar')) c.scrollTop += e.getBoundingClientRect().top"
            " - c.getBoundingClientRect().top - 8; return 1")
    time.sleep(0.6)
    page.shot(SHOTS / name)


# Returns the value after option `name` in `argv`, or None when the option is absent.
def _arg(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


READY = """await until(() => document.getElementById('start') && document.querySelector('ul.agent-tree')
  && !document.querySelector('ul.agent-tree[aria-busy=true]')
  && document.querySelector('#start-request-limit:not([hidden])'), 90000);
  await new Promise(r => setTimeout(r, 800)); return 1"""
LINE = """const b = document.getElementById('start-request-limit'), w = document.getElementById('start-blocked');
  return {line: b.querySelector('[data-part=request-limit-line]').innerText,
          approve: !b.querySelector('[data-part=request-limit-approve]').hidden,
          basis: b.querySelector('[data-part=request-limit-basis]').innerText,
          blocked: w.hidden ? '' : w.innerText, disabled: document.getElementById('start').disabled,
          W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}"""
# Start pressed: the page leaves the setup, or says why it did not start.
STARTED = """await until(() => !location.hash.includes('setup')
    || document.querySelector('#actionbar .problem, #actionbar .error, #actionbar [role=alert]'), 60000);
    await new Promise(r => setTimeout(r, 300));
    return location.hash.includes('setup') ? document.getElementById('actionbar').innerText : ''"""


# A signed-in UI server over a resume-chain world: an interrupted run, two resumes
# paused for a changed model (one to approve, one to keep stopped) and a run paused at a
# request limit of 3.
# Run starts are recorded in "spawned" and replaced by a child that exits at once; stops
# the server afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server

    w = World(tmp_path / "w", monkeypatch)
    w.run("run-cut", stop_after=2)                      # interrupted: the rest is not known
    w.run("run-pa", stop_after=2)
    w.run("run-paused", "run-pa", models={Role.SYNTHESIZER: "openai/gpt-5.6-luna"})
    w.run("run-pb", stop_after=2)
    w.run("run-kept", "run-pb", models={Role.SYNTHESIZER: "openai/gpt-5.6-luna"})
    w.run("run-limit", limit=3)                          # paused at its request limit
    config = load_config(CONFIG).model_copy(update={"runs_root": w.runs})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    spawned: list[list[str]] = []

    # Stand-in for the server's spawn: records the argv and starts a child that exits
    # with status 2.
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


# Opens run `run` signed in and waits until its `part` element is shown.
def _open(page, served, run: str, part: str) -> None:
    signin.open_signed_in(page, served["base"], f"/#run/{run}", session=served["session"])
    page.js(f"await until(() => document.querySelector('[data-part={part}]'), 30000); return 1")


# An interrupted run's resume shows the rest of the task's request allowance, refuses a
# larger limit until "Approve the larger budget" is ticked, then starts the resume with
# that limit and the approval.
def test_a_resume_with_unknown_remaining_work_shows_what_is_left(served, tmp_path):
    from harness.record import resume_preview

    want = resume_preview.preview(served["runs"] / "run-cut", config_path=CONFIG,
                                  check_ticket=False)["request_limit"]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-cut", "resume-plan")
        line = page.js("return document.querySelector('#resume-request-limit "
                       "[data-part=request-limit-line]').innerText")
        page.js(f"""const b = document.getElementById('resume-request-limit');
          b.querySelector('[data-part=request-limit-change]').click();
          const n = document.getElementById('resume-request-limit-n'); n.value = '{2 * want['limit'] + 10}';
          n.dispatchEvent(new Event('input')); return 1""")
        page.js("document.querySelector('[data-part=resume-run]').click();"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        refused = page.js("return document.body.innerText.includes('Tick Approve the larger budget')")
        n = len(served["spawned"])
        page.js("""document.getElementById('resume-request-limit-larger').click();
          document.querySelector('[data-part=resume-run]').click();
          await until(() => !location.hash.includes('run-cut'), 20000); return 1""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # What is left of the task's allowance, with no workflow to estimate: the
    # fallback less what the interrupted run used.
    from harness.runtime import request_settings

    assert want["kind"] == "rest" and 0 < want["limit"] < request_settings.current().fallback, want
    assert line == f"Request limit: {want['limit']} (what is left of the task; change…)", line
    assert refused and n == 0, "nothing started before the larger budget was approved"
    argv = served["spawned"][-1]
    assert _arg(argv, "--request-limit") == str(2 * want["limit"] + 10)
    assert "--approve-larger-budget" in argv


# A resume paused for a changed scope says what would be repeated, why and how many
# requests approving gives, offering only "Approve the larger resume" and keep stopped;
# approving starts it with --approve-larger, and keeping another stopped ends it with
# nothing more offered.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_scope_pause_says_what_why_how_many_and_can_be_kept_stopped(served, tmp_path, size):
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}-{time.monotonic_ns()}", width=w, height=h)
    try:
        _open(page, served, "run-paused", "resume-scope-what")
        shown = page.js("""return {what: document.querySelector('[data-part=resume-scope-what]').innerText,
            approve: document.querySelector('[data-part=resume-approve-larger]').innerText,
            keep: !!document.querySelector('[data-part=resume-scope-reject]'),
            plain: !!document.querySelector('[data-part=resume-run]'),
            W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}""")
        _shot(page, f"scope-expansion-{size}-standin.png", "[data-part=resume-scope-why]")
        if size == "desktop":
            page.js("document.querySelector('[data-part=resume-approve-larger]').click();"
                    " await until(() => !location.hash.includes('run-paused'), 20000); return 1")
        assert page.errors == [], page.errors
        kept = None
        if size == "desktop":
            _open(page, served, "run-kept", "resume-scope-reject")
            page.js("document.querySelector('[data-part=resume-scope-reject]').click();"
                    " await until(() => document.querySelector('[data-part=resume-scope-ended]'), 20000);"
                    " return 1")
            kept = page.js("""return {approve: !!document.querySelector('[data-part=resume-approve-larger]'),
                resume: !!document.querySelector('[data-part=resume-run]'),
                text: document.querySelector('[data-part=resume-scope-ended]').innerText}""")
            assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Would be repeated" in shown["what"] and "Coordinator" in shown["what"], shown
    assert "The run being resumed finished this call" in shown["what"], shown
    assert "up to 41 model requests" in shown["what"], shown
    assert shown["approve"] == "Approve the larger resume" and shown["keep"], shown
    assert not shown["plain"] and shown["scroll"] <= shown["W"], shown
    if kept is not None:
        assert not kept["approve"] and not kept["resume"], kept
        assert "kept this run stopped" in kept["text"], kept
        argv = next(a for a in served["spawned"] if "run-paused" in a)
        assert "--approve-larger" in argv


# A run paused at its request limit says what is left under the current limit and, apart,
# that approving allows twice the limit more (not "Request limit: 0"); approving starts the
# resume with --approve-larger and no explicit limit.
def test_a_run_paused_at_its_limit_says_what_it_used_and_what_approving_allows(served, tmp_path):
    from harness.record import checkpoints
    from harness.subscription import request_ledger

    content = checkpoints.latest(served["runs"] / "run-limit")["content"]
    assert (content["reason"], content["limit"]) == ("limit", 3), content
    used = request_ledger.consumed(served["runs"] / "run-limit")["requests"]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        _open(page, served, "run-limit", "resume-approve-larger")
        line = page.js("return document.querySelector('#resume-request-limit "
                       "[data-part=request-limit-line]').innerText")
        now = page.js("return document.querySelector('[data-part=resume-scope-now]').innerText")
        _shot(page, "limit-pause-line-desktop-standin.png", "[data-part=resume-scope-why]")
        page.js("document.querySelector('[data-part=resume-approve-larger]').click();"
                " await until(() => !location.hash.includes('run-limit'), 20000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    left = {0: "No requests", 1: "1 request"}.get(3 - used, f"{3 - used} requests")
    assert now == f"{left} remaining under the current limit ({used} of 3 used).", now
    # What approving gives is all more requests (a resume counts its own):
    # said as such, with the task's total apart.
    assert line == (f"The limit increases to allow up to 6 more requests for the resume "
                    f"({used + 6} for this task in all; change…)"), line
    # Approving passes --approve-larger and no --request-limit: the CLI sets the
    # larger limit.
    argv = next(a for a in served["spawned"] if "run-limit" in a)
    assert "--approve-larger" in argv and _arg(argv, "--request-limit") is None, argv
