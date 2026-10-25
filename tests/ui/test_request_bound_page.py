# tests/ui/test_request_bound_page.py
# Purpose: Checks the run page of a run an agent paused at its request bound, and the
#   resume it offers.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In Chrome at desktop width the page says who used how many requests on what, never
# "harness fault", and offers Resume and, only as the person's explicit choice,
# "Continue with N more requests" with the number they enter. The run's records are
# written by the harness's own writers in the live run's shapes
# (tests/execution/test_request_bound.py); no provider is contacted. Screenshots go to
# HASKAP_TEST_SHOTS when it is set (simulated run).

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.execution.test_request_bound import _paused_run
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.journey_world import shot

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Stand-in for the resumed process that UIState.spawn returns: a fixed pid that never
# exits.
class _Proc:
    pid = 4242

    # Returns None: the process is still running.
    def poll(self):
        return None


# The page names the agent's used requests, says the pause once, and a chosen 25 more
# requests is the only extra passed to the resume command.
# The resume is captured by a stand-in spawn; no process starts.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_paused_run_offers_resume_and_more_requests_only_by_choice(ui, tmp_path, monkeypatch, size):
    from harness.ui import working_copy
    from tests.support.browser import Page

    state = ui["state"]
    run, _, _ = _paused_run(tmp_path, monkeypatch, root=Path(state.runs_root))
    spawned: list[list[str]] = []
    monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: None)
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(list(argv)) or _Proc())
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.run_id}")
        text = page.js("""await until(() => document.querySelector('[data-part=resume-more]'));
            return document.body.innerText""")
        assert "Paused: an agent used all its requests" in text
        assert "Test engineer used all 40 requests" in text
        assert "harness fault" not in text.lower() and "haskap fault" not in text.lower() and "The harness failed" not in text
        assert "Resume at 40 requests per call" in text and "Continue with 20 more requests" in text
        assert "Test engineer used 40 of 40 requests allowed per agent call" in text
        # The activity says what happened: the agent paused, not "finished", and
        # the pause is said once, in the pause's glyph, never as a second, done row
        # (such as a green "The run paused for you to resume it" above it).
        assert "Test engineer finished" not in text and "The run escalated to you" not in text
        rows = page.js("""return [...document.querySelectorAll('[data-part=timeline] li.tl')]
            .map(li => [li.dataset.st || '', li.querySelector('.tl-what').textContent])
            .filter(([, t]) => /paus|resume/i.test(t))""")
        assert [st for st, t in rows if "The run paused" in t] == ["paused"], rows
        assert all(st in ("paused", "not_reached") for st, _ in rows), rows
        shot(page, f"request-bound-{size}.png")
        shot(page, f"request-bound-{size}-actions.png", target="[data-part=resume-more]")
        # The person chooses 25 more: that, and only that, is asked of the resume.
        page.js("""const n = document.getElementById('resume-requests'); n.value = '25';
            n.dispatchEvent(new Event('input')); return 1""")
        assert page.js("return document.querySelector('[data-part=resume-more]').textContent") \
            == "Continue with 25 more requests"
        page.js("document.querySelector('[data-part=resume-more]').click(); return 1")
        deadline = time.monotonic() + 15
        while not spawned and time.monotonic() < deadline:
            time.sleep(0.05)
        [argv] = spawned
        i = argv.index("--more-requests")
        assert argv[i + 1] == "25" and argv[argv.index("--more-requests-by") + 1] == "the run page"
        assert argv[-1] == run.run_id
    finally:
        page.close()


# A plain resume passes no --more-requests, and an out-of-range number of more requests
# is refused as an input error.
def test_a_plain_resume_adds_no_requests(ui, tmp_path, monkeypatch):
    from harness.ui import working_copy

    state = ui["state"]
    run, _, _ = _paused_run(tmp_path, monkeypatch, root=Path(state.runs_root))
    spawned: list[list[str]] = []
    monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: None)
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(list(argv)) or _Proc())
    assert state.resume_run(run.run_id, "req-plain-0001")["started"] is True
    assert "--more-requests" not in spawned[0]
    bad = state.resume_run(run.run_id, "req-bad-00000001", more_requests=100000)
    assert bad["started"] is False and bad["kind"] == "input"
