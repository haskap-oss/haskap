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
import time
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
