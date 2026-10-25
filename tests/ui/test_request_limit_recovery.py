# tests/ui/test_request_limit_recovery.py
# Purpose: Checks request-limit recovery on the run page and through the server's resume
#   endpoint.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The recovery is the page's own ("Continue with N more requests"): no file to edit, no
# variable to set, no command to type.
# The page says what the extra requests apply to (every agent call in the resumed run)
# and what the paused agent gets (the limit it stopped at plus the number chosen).
# "Resume at the same limit" is offered only where it is not the same stop again: after
# a resume that stopped at the same limit for the same agent it is neither offered nor
# accepted by the server, while Continue with more requests still is.
# The runs are written by the harness's own writers in the live run's shapes
# (tests/execution/test_request_bound.py); no provider is contacted.
# Screenshots go to HASKAP_TEST_SHOTS (simulated runs).

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from harness.subscription import plan_role
from tests.execution.test_request_bound import (
    Run,
    _bound_stop,
    _hooks,
    _paused_run,
    _ticket,
)
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
SHOTS = shots_folder("request-limit-recovery")
CONFIG_WORDS = ("pipeline.yaml", "max_iterations_per_agent", "HASKAP_", "harness resume")


# Stand-in for a spawned resume process: a fixed pid that never exits.
class _Proc:
    pid = 4242

    # Reports the process as still running.
    def poll(self):
        return None


# Writes the run that resumed `origin` (at the same limit of 40, or with 20 more
# requests when `raised`) and whose test engineer stopped at its limit again, recorded
# by the same writers as the first stop.
# Returns: the ended Run "run-resumed-again".
def _stopped_again(origin: Run, tmp_path, monkeypatch, *, raised: bool = False) -> Run:
    from harness.pipeline import record_request_bound
    from harness.record import checkpoints, events
    from tests.execution.test_request_bound import _repo

    again = Run(origin.root, "run-resumed-again", resumed_from=origin.run_id)
    if raised:
        again.audit.record(events.RequestBoundRaised(origin_run_id=origin.run_id, previous=40,
                                                     extra=20, bound=60, by="the run page"))
    repo = _repo(tmp_path / "copy-again")
    bound = 60 if raised else 40
    stop = _bound_stop(requests=bound, bound=bound)

    # Stand-in model call that raises the request-bound stop at once.
    async def traced(**kw):
        raise stop

    hooks = _hooks(tmp_path, again, repo, traced)
    with pytest.raises(plan_role.RequestBoundReached):
        asyncio.run(hooks.before_rounds(_ticket()))
    again.bound_call(stop, conversation_id="5c0ffee0")
    tok = checkpoints.RUN_DIR.set(again.dir)
    try:
        record_request_bound(again.audit, "T-1", stop, round_no=0, stage=stop.stage, rounds_used=0)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    again.end()
    return again


# The first stop offers resuming at the same limit, scoped to every call of the run; a
# resume that stopped there again is a repeat whose same-limit resume is refused with a
# reason.
def test_the_view_offers_the_same_limit_only_where_it_is_not_the_same_stop_again(
        tmp_path, monkeypatch):
    from harness.ui import reader

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    first = reader.request_bound_view(run.dir, "escalated_request_bound")
    assert first["same_limit_ok"] is True and first["repeat"] is False
    assert (first["applies_to"], first["per"]) == ("run", "call")
    assert reader.same_limit_refusal(run.dir) == ""

    again = _stopped_again(run, tmp_path, monkeypatch)
    second = reader.request_bound_view(again.dir, "escalated_request_bound")
    assert second["repeat"] is True and second["same_limit_ok"] is False
    assert second["same_limit_why"]
    assert reader.same_limit_refusal(again.dir)


# A stop after a resume with more requests (bound 60) is not a repeat, so the same limit
# is offered again.
def test_after_more_requests_a_second_stop_is_not_a_repeat(tmp_path, monkeypatch):
    from harness.ui import reader

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    again = _stopped_again(run, tmp_path, monkeypatch, raised=True)
    v = reader.request_bound_view(again.dir, "escalated_request_bound")
    assert v["repeat"] is False and v["same_limit_ok"] is True and v["bound"] == 60


# The server refuses a plain resume of a repeated stop without spawning anything, starts
# one with --more-requests 20, and still resumes the first stop at its limit.
def test_the_server_refuses_a_plain_resume_that_would_stop_again_and_accepts_more_requests(
        ui, tmp_path, monkeypatch):
    from harness.ui import working_copy

    state = ui["state"]
    run, _, _ = _paused_run(tmp_path, monkeypatch, root=Path(state.runs_root))
    again = _stopped_again(run, tmp_path, monkeypatch)
    spawned: list[list[str]] = []
    monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: None)
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(list(argv)) or _Proc())
    plain = state.resume_run(again.run_id, "req-plain-0001")
    assert plain["started"] is False and plain["kind"] == "input", plain
    assert spawned == [], "nothing was started"
    more = state.resume_run(again.run_id, "req-more-00001", more_requests=20)
    assert more["started"] is True, more
    [argv] = spawned
    assert argv[argv.index("--more-requests") + 1] == "20"
    # The first stop may still be resumed at its limit: its session continues.
    spawned.clear()
    assert state.resume_run(run.run_id, "req-plain-0002")["started"] is True
    assert "--more-requests" not in spawned[0]


# Scrolls the more-requests button into view and saves a screenshot `name` when
# HASKAP_TEST_SHOTS is set.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("""const e = document.querySelector('[data-part=resume-more]');
        if (e) e.scrollIntoView({block: 'center'}); return 1""")
    time.sleep(0.4)
    page.shot(SHOTS / name)


# In Chrome at desktop size: the first stop offers both resumes, names the scope (up to
# 65 requests for 25 more) and no configuration step; after a repeat the same-limit
# resume is hidden with its reason, and Continue starts a resume with --more-requests
# 20.
# Resume spawning is stubbed; the page must not scroll sideways.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_the_scope_offers_no_config_step_and_hides_a_resume_that_would_stop_again(
        ui, tmp_path, monkeypatch, size):
    from harness.ui import working_copy
    from tests.support.browser import Page

    state = ui["state"]
    run, _, _ = _paused_run(tmp_path, monkeypatch, root=Path(state.runs_root))
    monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: None)
    spawned: list[list[str]] = []
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(list(argv)) or _Proc())
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        # 1. The first stop: both ways on, the scope said, no configuration step.
        signin.open_signed_in(page, ui, f"/#run/{run.run_id}")
        first = page.js("""await until(() => document.querySelector('[data-part=resume-more]'));
            const n = document.getElementById('resume-requests'); n.value = '25';
            n.dispatchEvent(new Event('input'));
            return {text: document.body.innerText,
                    same: !!document.querySelector('[data-part=resume-same]'),
                    scope: document.querySelector('[data-part=resume-more-scope]').innerText,
                    more: document.querySelector('[data-part=resume-more]').textContent,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert first["same"], "its session continues: resuming at the same limit is offered"
        assert first["more"] == "Continue with 25 more requests"
        assert "up to 65 requests" in first["scope"] and "every agent call in the resumed run" in first["scope"]
        assert not any(w_ in first["text"] for w_ in CONFIG_WORDS), first["text"]
        assert first["wide"] <= first["win"] + 1
        _shot(page, f"request-limit-first-{size}-simulated.png")

        # 2. The same agent stopped at the same limit again after a plain resume.
        # (Made only now: a run a later run resumed offers no second resume.)
        again = _stopped_again(run, tmp_path, monkeypatch)
        page.js(f"location.hash = '#run/{again.run_id}'; return 1")
        second = page.js("""await until(() => location.hash.includes('run-resumed-again')
                && document.querySelector('[data-part=resume-more]')
                && document.querySelector('[data-part=resume-same-why]'));
            return {text: document.body.innerText,
                    same: !!document.querySelector('[data-part=resume-same]'),
                    why: document.querySelector('[data-part=resume-same-why]').innerText,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert not second["same"], "a resume that would stop at the same limit is not offered"
        assert "not offered" in second["why"]
        assert not any(w_ in second["text"] for w_ in CONFIG_WORDS), second["text"]
        assert second["wide"] <= second["win"] + 1
        _shot(page, f"request-limit-repeat-{size}-simulated.png")
        page.js("document.querySelector('[data-part=resume-more]').click(); return 1")
        deadline = time.monotonic() + 15
        while not spawned and time.monotonic() < deadline:
            time.sleep(0.05)
        [argv] = spawned
        assert argv[argv.index("--more-requests") + 1] == "20" and argv[-1] == again.run_id
        assert page.errors == [], page.errors
    finally:
        page.close()
