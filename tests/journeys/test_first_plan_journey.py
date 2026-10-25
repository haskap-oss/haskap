# tests/journeys/test_first_plan_journey.py
# Purpose: Journey A, a first task with a built-in workflow through the real UI: choose the
#   repository, describe the task, answer the Task Planner, read the Proposed plan in the
#   conversation, set the one spending limit it asks for there, and start the run from the card.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The UI server is the real one with real children (`harness spec-turn`, `harness run`
# sandboxed); the model is scripted by role and GitHub is a bare repository on disk
# (tests/conftest.py journey). Nothing reaches a provider or GitHub.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, sandbox
from tests.journeys.test_ui_journey import CONNECT_GITHUB, _repo_row
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import FULL, TOKEN

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.slow,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Describe -> Proposed plan -> Start: the card says the goal, the steps the plan runs, its
# workflow and resources, asks for the API spending limit in view (the scripted team uses a paid
# API) and nothing else; set there, Start run on the card starts the run whose saved definition
# is the one reviewed, with that limit approved; the conversation then offers the run, not the
# card.
def test_a_first_task_goes_from_description_to_a_started_run_through_the_proposed_plan(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => document.querySelector('#thread [data-part=greeting]')); return 1")
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" await until(() => document.querySelector({_repo_row(FULL)!r})); return 1")
        page.js(f"document.querySelector({_repo_row(FULL)!r}).click();"
                " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
                " return 1")
        page.js("const i = document.getElementById('input');"
                " i.value = 'Pagination drops the last partial page in total_pages.';"
                " document.getElementById('send').click();"
                " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000); return 1")
        page.js("await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
                " const i = document.getElementById('input'); i.value = 'No pages; raise ValueError.';"
                " document.getElementById('send').click();"
                " await until(() => document.getElementById('plan-start') && document.querySelector('#plan-card [data-part=plan-steps] ol')"
                " && document.getElementById('wf-allowance'), 120000); return 1", timeout=180)
        card = page.js("""const c = document.getElementById('plan-card'), i = document.getElementById('wf-allowance');
            return {text: c.innerText, start: document.getElementById('plan-start').disabled,
                    limit: i.checkVisibility() && !!i.closest('#plan-card') && !i.closest('details:not([open])'),
                    blocked: document.getElementById('plan-blocked').innerText}""")
        page.screenshot(tmp_path / "1-plan.png")
        page.js("const i = document.getElementById('wf-allowance'); i.value = '5'; i.dispatchEvent(new Event('change'));"
                " await until(() => !document.getElementById('plan-start').disabled, 60000);"
                " document.getElementById('plan-start').click();"
                " await until(() => location.hash.startsWith('#run/'), 60000); return 1", timeout=120)
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('[data-part=run-summary]'), 60000); return 1")
        sid = page.js("return (await api('/api/sessions')).sessions.find(s => s.status === 'ready').session_id")
        # The run is listed (the two-second poll at most): the conversation offers it, not the card.
        page.js(f"location.hash = '#session/{sid}'; await until(() => document.getElementById('next-action')"
                " && !document.getElementById('plan-card'), 60000); return 1")
        after = page.js("return {card: !!document.getElementById('plan-card'), next: document.getElementById('next-action').textContent}")
        assert not page.errors, page.errors
    finally:
        page.close()
    for k in ("Goal", "Steps", "Workflow", "Resources", "Haskap adds:", "model requests"):
        assert k in card["text"], (k, card["text"])
    assert card["limit"] and card["start"] and "Set the API spending limit to start." in card["blocked"], card
    from harness.workflow import definition as wf

    run_dir = journey["tmp"] / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    [start] = [e for e in audit if e["event"] == "run_start"]
    saved = wf.load_saved(run_dir)
    assert start["workflow_sha256"] == wf.sha256(saved)
    assert saved["parameters"]["allowance_approved"] is True and saved["parameters"]["run_usd"] == 5
    assert not after["card"] and after["next"], after
