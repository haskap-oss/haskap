# tests/ui/test_token_pause_words.py
# Purpose: Checks that a run paused at a token limit is shown as a token-limit pause,
#   not as used-up requests.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_token_pause_endings.py (_token_paused_run),
#   tests/ui/test_usage_display_ui.py (_token_paused_run).
#
# The run's header and the run list name the limit (harness.ui.token_pause), never "an
# agent used all its requests", and the pause panel offers no "more requests".
# The runs are written by the harness's own writers in the live run's shapes
# (tests/execution/test_request_bound.py) and stopped by
# harness.subscription.token_enforcement.stop; no provider is contacted.
# HASKAP_TEST_SHOTS names a directory for a screenshot (labelled -standin).

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from harness.subscription import plan_role, token_enforcement
from harness.ui import token_pause
from tests.execution.test_request_bound import GLM_FLASH, Run, _hooks, _repo, _ticket
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("token-pause-words")
WHY = {token_enforcement.CONTEXT_CODE: token_enforcement.over_context(
           {"last_input_tokens": 250_000, "compactions": [{"trigger": "auto"}]}, 200_000),
       token_enforcement.RUN_INPUT_CODE: token_enforcement.run_input_words(8_000_000, 8_000_000)}


# Writes a finished run whose test_design stage was stopped by the token stop `code`.
# Inputs: root is the runs folder; code is CONTEXT_CODE or RUN_INPUT_CODE (a key of
# WHY).
# Returns: the Run, ended, with the request-bound record written.
# Side effects: creates a repository copy under tmp_path and the run's records under
# root.
def _token_paused_run(tmp_path, root: Path, code: str, run_id: str = "run-tokens") -> Run:
    from harness.pipeline import record_request_bound
    from harness.record import checkpoints

    run = Run(root, run_id)
    repo = _repo(tmp_path / f"copy-{run_id}")
    stop = token_enforcement.stop(code, WHY[code], role="test_engineer", model_ref=GLM_FLASH,
                                  provider="glm-coding", thread_id="thread-1",
                                  stage="test_design", requests=12)

    # Stand-in model call that raises the token stop at once.
    async def traced(**kw):
        raise stop

    hooks = _hooks(tmp_path, run, repo, traced)
    with pytest.raises(plan_role.RequestBoundReached):
        asyncio.run(hooks.before_rounds(_ticket()))
    run.bound_call(stop)
    tok = checkpoints.RUN_DIR.set(run.dir)
    try:
        record_request_bound(run.audit, "T-1", stop, round_no=0, stage=stop.stage, rounds_used=0)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    run.end()
    return run


# The live view and the run-list row label a token-limit pause with its limit; no
# request bound is offered.
@pytest.mark.parametrize("code", [token_enforcement.CONTEXT_CODE,
                                  token_enforcement.RUN_INPUT_CODE])
def test_the_header_and_the_list_name_the_token_limit_not_the_requests(tmp_path, code):
    from harness.ui import reader

    run = _token_paused_run(tmp_path, tmp_path / "runs", code)
    view = reader.live_view(run.dir)
    ph = view["phase"]
    assert (ph["label"], ph["token_limit"], ph["paused"]) == (token_pause.LABEL[code], code, True)
    assert "requests" not in ph["label"] and "requests" not in ph["next"]
    # Nothing "more requests" would help: the pause panel offers a plain Resume.
    assert view["request_bound"] is None
    # The run list's row says the same (harness.ui.server, through phase()).
    row = token_pause.phase(run.dir, "escalated_request_bound",
                            reader.phase_of("escalated_request_bound", running=False))
    assert row["label"] == token_pause.LABEL[code]


# In Chrome: the run header, the run list and Activity name the context limit; no "more
# requests" offer appears.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_page_says_which_token_limit_paused_the_run(ui, tmp_path):
    from tests.support.browser import Page

    state = ui["state"]
    run = _token_paused_run(tmp_path, Path(state.runs_root), token_enforcement.CONTEXT_CODE)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.run_id}")
        got = page.js("""await until(() => document.body.innerText.includes("too large for its model")
              && document.querySelector('#list a.conv[data-id="run-tokens"]')
              && document.querySelector('[data-part=run-headline]')
              && document.querySelector('.tl-what'), 30000);
            const row = document.querySelector('#list a.conv[data-id="run-tokens"]').textContent;
            return {text: document.body.innerText, row,
                    head: document.querySelector('[data-part=run-headline]').innerText,
                    more: !!document.querySelector('[data-part=resume-more]')}""", timeout=60)
        time.sleep(0.4)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / "token-pause-desktop-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    label = token_pause.LABEL[token_enforcement.CONTEXT_CODE]
    assert got["head"] == label, ("the header", got["head"])
    assert label in got["row"], ("the run list", got["row"])
    assert "The run paused with its work saved: a request is too large for its model" in \
        got["text"], "the Activity line"
    assert "an agent used all its requests" not in got["text"].lower()
    assert "requests it gets" not in got["text"]
    assert not got["more"], "no 'Continue with N more requests'"
