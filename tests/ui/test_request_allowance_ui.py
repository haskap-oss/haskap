# tests/ui/test_request_allowance_ui.py
# Purpose: Checks in Chrome how the page shows and sets a run's initial request
#   allowance, at Start, in Settings and on a paused run's resume panel.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Before Start, one line says what the run is allowed and the expected use it comes
# from: "Request limit: N (about E expected + 50%; change…)", without "about" on a phone
# so the start bar keeps to one line.
# Under "change…" the worst case is said as what happens then (the run pauses at its
# limit and more can be approved), with the most a run can be given.
# Up to the approval threshold (by default twice the allowance) the number is the
# person's own choice: no approval box, and Start carries --request-limit N alone.
# Above it "Approve the larger budget" must be ticked; above the most (Settings →
# Execution) Start says so and waits.
# Settings → Execution, "Model requests per run", holds the most, the margin, the
# fallback and how far above the allowance needs approval.
# Connections are simulated (tests/ui/test_stack_ui.py's world); the runs the page
# starts are stand-in children that exit at once.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_request_budget_ui import (  # noqa: F401 - served: fixture used by name
    LINE,
    READY,
    STARTED,
    _arg,
    served,
)
from tests.ui.test_stack_ui import (
    _page,
    _task,
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("request-allowance-ui")


# Scrolls the element at `selector` into the chat view (unless it is in the action bar)
# and saves screenshot `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str, selector: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"const e = document.querySelector({selector!r}), c = document.getElementById('chat');"
            " if (e && c && !e.closest('#actionbar')) c.scrollTop += e.getBoundingClientRect().top"
            " - c.getBoundingClientRect().top - 8; return 1")
    time.sleep(0.6)
    page.shot(SHOTS / name)


# Opens the start bar's request-limit editor if needed and types `value` into it.
# Returns: the start line's state as read by LINE (line, basis, approve, blocked,
# disabled and widths).
def _type(page, value: int) -> dict:
    page.js(f"""const b = document.getElementById('start-request-limit'), e = b.querySelector('.request-limit-edit');
      if (e.hidden) b.querySelector('[data-part=request-limit-change]').click();
      const n = document.getElementById('start-request-limit-n'); n.value = '{value}';
      n.dispatchEvent(new Event('input')); await new Promise(r => setTimeout(r, 300)); return 1""")
    return page.js(LINE)


# The start line shows the server's allowance and expected use; up to the threshold no
# approval is asked, above it the approval box is required and sent with
# --approve-larger-budget, and above 500 Start is blocked with no box.
# In Chrome, desktop and phone; run spawning is stubbed and the server's workflow check
# is wrapped to record the allowance it gave.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_start_line_says_the_allowance_and_asks_only_for_substantially_more(
        world, tmp_path, size):  # noqa: F811
    spawned: list[list[str]] = []

    # Records the start arguments and returns a child process that exits at once.
    def spawn_run(argv):
        spawned.append(list(argv))
        return subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(0)"]), None

    world["state"].spawn_run = spawn_run
    world["state"].target_chosen = lambda: True
    world["state"].target_path = lambda: Path(world["tmp"])
    world["state"].refresh_base = lambda repo: {"checked": True, "sha": "0" * 40, "branch": "main"}
    # The allowance the server gave the team the page shows (its last check).
    checked, real_check = [], world["state"].workflow_check

    # Calls the real workflow check and records each request limit it returns.
    def workflow_check(*a, **kw):
        out = real_check(*a, **kw)
        if isinstance(out, dict) and out.get("request_limit"):
            checked.append(out["request_limit"])
        return out

    world["state"].workflow_check = workflow_check
    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js(READY, timeout=150)
        page.js("document.querySelector('#stack-browser-validation button[data-act=remove]').click(); return 1")
        page.js("""await until(() => !document.querySelector('li.agent-node[data-agent=browser-acceptance]')
            && !document.querySelector('ul.agent-tree[aria-busy=true]') && !document.getElementById('start').disabled, 60000);
            await new Promise(r => setTimeout(r, 500)); return 1""", timeout=90)
        first = page.js(LINE)
        _shot(page, f"allowance-line-{size}-standin.png", "#start-request-limit")
        server = dict(checked[-1])
        about = "about " if size == "desktop" else ""         # one line on a phone
        m = re.fullmatch(rf"Request limit: (\d+) \({about}(\d+) expected \+ 50%; change…\)",
                         first["line"])
        assert m, first
        allowed, expected = int(m[1]), int(m[2])
        w = re.search(r"If every loop ran to its bound, this workflow could need up to (\d+) "
                      rf"requests\. The limit pauses it before sending past {allowed}, and you can "
                      r"approve more then\.", first["basis"])
        assert w and expected < allowed < int(w[1]), first
        assert f"about {expected} expected for this workflow, plus 50%" in first["basis"], first
        ask = server["approve_above"]                 # what needs no approval
        free = _type(page, ask)
        _shot(page, f"allowance-within-{size}-standin.png", "#start-request-limit")
        over = _type(page, ask + 10)
        _shot(page, f"allowance-approval-{size}-standin.png", "#start-request-limit")
        top = _type(page, 501)
        _shot(page, f"allowance-above-most-{size}-standin.png", "#start-request-limit")
        # Started within twice the allowance: no approval asked or sent.
        _type(page, ask)
        page.js("document.getElementById('start').click(); return 1")
        said = page.js(STARTED, timeout=90)
        assert said == "", said
        within = spawned[-1]
        # Started above it, with "Approve the larger budget" ticked: the
        # approval goes with the limit.
        page.js(f"location.hash = '#setup/{sid}'; return 1")
        page.js(READY, timeout=150)
        page.js("document.querySelector('#stack-browser-validation button[data-act=remove]').click(); return 1")
        page.js("""await until(() => !document.querySelector('li.agent-node[data-agent=browser-acceptance]')
            && !document.querySelector('ul.agent-tree[aria-busy=true]') && !document.getElementById('start').disabled, 60000);
            await new Promise(r => setTimeout(r, 500)); return 1""", timeout=90)
        _type(page, ask + 10)
        page.js("""document.getElementById('start-request-limit-larger').click();
          await new Promise(r => setTimeout(r, 300)); return 1""")
        approved = page.js(LINE)
        page.js("document.getElementById('start').click(); return 1")
        said = page.js(STARTED, timeout=90)
        assert said == "", said
        assert page.errors == [], page.errors
    finally:
        page.close()
    # The allowance and the expected use the server gave this team, far
    # below the most a run can be given (500).
    assert (allowed, expected) == (server["limit"], server["expected"]) and allowed < 250, (first, server)
    assert not first["approve"] and not first["disabled"] and first["scroll"] <= first["W"], first
    assert f"Up to {ask} needs no approval" in first["basis"], first
    assert "The most a run can be given is 500 (Settings → Execution)" in first["basis"], first
    # Where a route the run may use keeps the limit best effort, the line
    # says so (harness.subscription.request_enforcement).
    assert "the limit is kept best effort" in first["basis"] and "more in reserve" in \
        first["basis"], first
    assert free["line"] == f"Request limit: {ask} (you set it, default {allowed}; change…)", free
    assert not free["approve"] and free["blocked"] == "" and not free["disabled"], free
    assert over["approve"] and over["disabled"], over
    assert over["blocked"] == f"Tick Approve the larger budget to run with more than {ask} model requests.", over
    assert top["disabled"] and top["blocked"].startswith("At most 500 model requests per run"), top
    assert not top["approve"], "no approval box where no approval can help"
    assert top["scroll"] <= top["W"], top
    assert _arg(within, "--request-limit") == str(ask) and "--approve-larger-budget" not in within
    assert approved["approve"] and approved["blocked"] == "" and not approved["disabled"], approved
    argv = spawned[-1]
    assert _arg(argv, "--request-limit") == str(ask + 10) and "--approve-larger-budget" in argv


# Settings → Execution shows the defaults 500, 50, 100 and 100, saves a new margin with
# a "Saved" line, and refuses a fallback of 5 naming the field, the rule and the kept
# value.
# Removes the saved request settings file afterwards.
@pytest.mark.parametrize("size", ["desktop"])
def test_settings_execution_holds_the_most_the_margin_the_fallback_and_the_threshold(
        world, tmp_path, size):  # noqa: F811
    from harness.runtime import request_settings as rs

    page = _page(world, tmp_path, size, "/#settings/execution")
    try:
        page.js("await until(() => document.getElementById('request-margin'), 30000); return 1", timeout=60)
        shown = page.js("""const v = id => document.getElementById(id).value;
          return {ceiling: v('request-ceiling'), margin: v('request-margin'), fallback: v('request-fallback'),
                  ask: v('request-ask-above'), text: document.querySelector('[data-part=request-ceiling]').innerText,
                  W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}""")
        page.js("""const n = document.getElementById('request-margin'); n.value = '25'; n.dispatchEvent(new Event('change'));
          await until(() => /Saved/.test(document.querySelector('[data-part=request-ceiling] [role=status]').innerText), 10000);
          return 1""", timeout=30)
        saved = page.js("return document.querySelector('[data-part=request-ceiling] [role=status]').innerText")
        page.js("""const n = document.getElementById('request-fallback'); n.value = '5'; n.dispatchEvent(new Event('change'));
          await new Promise(r => setTimeout(r, 300)); return 1""")
        refused = page.js("return {said: document.querySelector('[data-part=request-ceiling] [role=status]').innerText,"
                          " value: document.getElementById('request-fallback').value}")
        page.js("document.querySelector('[data-part=request-ceiling]').scrollIntoView(); return 1")
        time.sleep(0.4)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"settings-requests-{size}-standin.png")
        assert page.errors == [], page.errors
        after = rs.current()
    finally:
        page.close()
        try:
            rs._path().unlink()
        except FileNotFoundError:
            pass
    assert (shown["ceiling"], shown["margin"], shown["fallback"], shown["ask"]) == (
        "500", "50", "100", "100"), shown
    assert "Most a run can be given" in shown["text"] and "at least 30" in shown["text"], shown
    assert shown["scroll"] <= shown["W"], shown
    assert saved == "Saved: a new run is allowed its expected use plus 25%.", saved
    assert after.margin_pct == 25 and after.fallback == 100 and after.ceiling == 500
    # The refusal names the field, what was tried, the rule and what is kept.
    assert refused == {"said": ("Allowance when there is no reliable estimate: 5 not saved. It must be "
                                "a whole number from 10 to 10,000. The saved 100 is kept."),
                       "value": "100"}, refused


_PANEL = """const l = document.getElementById('resume-request-limit'), p = l.parentElement;
  return {line: l.querySelector('[data-part=request-limit-line]').innerText,
          extra: document.querySelector('[data-part=resume-scope-extra]').innerText,
          wide: l.getBoundingClientRect().width / p.getBoundingClientRect().width}"""


# On a paused run's resume panel, "More requests" and the request limit line below it
# give the same number that harness resume --approve-larger gives
# (harness.cli._request_limit_setup), and the line is a row of its own.
def test_a_scope_pauses_figures_agree_with_its_line_and_with_what_the_run_gets(
        served, tmp_path):  # noqa: F811
    from harness.cli import _request_limit_setup
    from harness.config import load_config
    from harness.subscription import request_limit
    from tests.support.browser import Page
    from tests.support.resume_chain_world import CONFIG
    from tests.ui.test_request_budget_ui import _open

    got = {}
    for run in ("run-paused", "run-limit"):
        page = Page(tmp_path / f"chrome-{run}", width=1280, height=1000)
        try:
            _open(page, served, run, "resume-approve-larger")
            got[run] = page.js(_PANEL)
            assert page.errors == [], page.errors
        finally:
            page.close()
    cfg = load_config(CONFIG).model_copy(update={"runs_root": served["runs"]})

    # Runs the CLI's request-limit setup with --approve-larger for `run` and returns the
    # limit it sets.
    def approved(run: str) -> int:
        args = SimpleNamespace(config=str(CONFIG), request_limit=0, approved_plan="",
                               approve_larger=True, approved_by="", approve_larger_budget=False)
        request_limit.reset()
        try:
            assert _request_limit_setup(args, cfg, None, None, run) == ""
        finally:
            request_limit.reset()
        return args.request_limit_set["limit"]

    outside = got["run-paused"]
    m = re.search(r"a request limit of (\d+) for the resume", outside["extra"])
    assert m, outside
    n = int(m[1])
    assert outside["line"].startswith(f"Approving the larger resume gives it a request limit of {n} ("), outside
    assert n == approved("run-paused"), (n, outside)
    limit = got["run-limit"]
    m = re.search(r"allow up to (\d+) more requests for the resume", limit["line"])
    assert m and limit["extra"] == limit["line"], limit
    assert int(m[1]) == approved("run-limit")
    assert outside["wide"] > 0.9 and limit["wide"] > 0.9, got
