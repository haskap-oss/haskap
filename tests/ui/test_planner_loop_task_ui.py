# tests/ui/test_planner_loop_task_ui.py
# Purpose: Checks that a loop task's fixed inputs are shown read only on the real setup
#   page and that "Change task" corrects them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# At desktop width, the Task Planner on the pinned Claude Code route (stand-in
# Anthropic) writes a measured optimisation with its evaluator and a constraint. "Review
# task and team" and the full task show them in plain words, read only, and Start says
# nothing about a missing evaluator; "Change task" corrects them through the planner's
# conversation. Each view is also checked at phone size.
# Needs Chrome, a sandbox and Landlock ABI 6. HASKAP_TEST_SHOTS names a directory for
# screenshots of each step.

from __future__ import annotations

import json
import time

import pytest

from harness.runtime import confine, sandbox
from tests.planning.test_planner_loop_tasks import BENCH, PAGING, _commit
from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.claude_standin import answer_schema, needs_claude_code
from tests.support.plan_standin import fill
from tests.support.planner_world import (
    human_part,
    open_conversation,
    plan_ui_factory,
    settle,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow, needs_claude_code(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("planner-loop-task-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
OPENING = "total_pages is slow; make it faster on bench/evaluate.py, no new dependencies."
CORRECTION = "The target is 0.01 seconds, and it must keep working on Python 3.11."
SETUP = {"stack": ["measured-optimization", "independent-review"], "builders": 1,
         "verification": ["the fixed evaluator"]}
REVISED = {**PAGING, "constraints": ["No third-party dependencies.", "Keeps working on Python 3.11."],
           "evaluator": {**PAGING["evaluator"], "target": 0.01}}


# Stand-in planner reply: the PAGING task at once; after "Change task" (CHANGE REQUESTED
# in the human part), the REVISED one.
# Returns: the structured answer, filled to the request's answer schema.
def answer(body: dict, n: int):
    said = human_part(body)
    ticket = REVISED if "CHANGE REQUESTED" in said else PAGING
    return {"structured": fill({"ready": True, "reply": "Ticket ready.", "ticket": ticket,
                                "setup": SETUP, "notes": "", "refusal": ""}, answer_schema(body))}


# Provides plan_ui_for(route): the real UI on that planner route; stops every UI it made
# afterwards.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Takes a screenshot named `name` after a half-second pause, only when HASKAP_TEST_SHOTS
# is set.
def shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.5)
    page.shot(SHOTS / name)


# Waits in the page until the JS condition `cond` holds, up to `timeout_ms`.
def wait(page, cond: str, timeout_ms: int = 60000):
    return page.js(f"await until(() => {cond}, {timeout_ms}); return 1", timeout=timeout_ms / 1000 + 30)


HELD = """const h = document.querySelector('[data-part=task-held]');
    h.scrollIntoView({block: 'center'});
    const part = n => { const x = h.querySelector('[data-part=' + n + ']'); return x ? x.innerText : null; };
    return {held: h.innerText, constraints: part('task-constraints'), evaluator: part('task-evaluator'),
            rubric: part('task-rubric'), inputs: h.querySelectorAll('input,textarea,select,[contenteditable=true]').length,
            ids: [...h.querySelectorAll('li[data-c]')].map(li => li.dataset.c),
            protected: document.querySelector('[data-part=task-protected]').innerText,
            page: document.querySelector('.page.setup').innerText,
            wide: document.documentElement.scrollWidth, win: innerWidth}"""


# Presses the next action until the review of task and team (the held-fixed inputs and
# the on-exhaustion choice) is open, up to six presses.
def open_review(page):
    page.js("""const opened = () => document.querySelector('[data-part=task-held]')
            && document.getElementById('on-exhaustion');
        for (let i = 0; i < 6 && !opened(); i++) {
          const b = document.getElementById('plan-details'); if (b) b.click();
          try { await until(opened, 10000); } catch (e) {}
        }
        return 1""", timeout=120)
    wait(page, "document.querySelector('[data-part=task-held]') && document.getElementById('on-exhaustion')")


# The review and the full task show the constraint and the evaluator in words with
# nothing to edit and no missing-evaluator warning; a correction sent through "Change
# task" makes task version 2 with the new constraint and target.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_task_view_shows_what_the_loop_holds_fixed_and_change_task_corrects_it(
        plan_ui_for, tmp_path, size):
    from tests.support.browser import Page

    ui, plan = plan_ui_for("claude-code")
    _commit(ui["repo"], BENCH)
    plan.world.reply = answer
    sid = open_conversation(ui, OPENING)
    ready = settle(ui, sid)
    assert ready["status"] == "ready", ready.get("turn")

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, "/#session/" + sid)
        wait(page, "document.getElementById('plan-details')")
        # 1. Plan details: the constraint, the evaluator in words, read only.
        open_review(page)
        got = page.js(HELD)
        assert got["ids"] == ["C1"] and "No third-party dependencies." in got["constraints"]
        ev = got["evaluator"]
        assert "python bench/evaluate.py" in ev and "seconds, lower is better" in ev
        assert "target 0.05" in ev and "measured 3 times" in ev
        assert "bench/pages.json" in ev and "first pass test_paginate.py" in ev
        assert got["rubric"] is None and got["inputs"] == 0, "read only: nothing to edit here"
        assert "Held fixed for the whole run" in got["held"] and "Change task" in got["held"]
        assert "bench/evaluate.py" in got["protected"]
        assert "needs a fixed evaluator" not in got["page"]
        assert got["wide"] <= got["win"] + 1
        shot(page, f"loop-task-review-{size}-standin.png")
        phone_layout.at_phone(page, "the loop task under review", (), restore=(w, h))
        # 2. The full task says the same.
        page.js("""[...document.querySelectorAll('button')].find(b => b.textContent === 'Read the full task').click();
            return 1""")
        wait(page, "document.querySelector('[role=dialog] [data-part=task-loop-inputs]')")
        full = page.js("""const d = document.querySelector('[role=dialog] [data-part=task-loop-inputs]');
            d.scrollIntoView({block: 'center'});
            return {text: d.innerText, wide: document.documentElement.scrollWidth, win: innerWidth}""")
        assert "C1" in full["text"] and "python bench/evaluate.py" in full["text"]
        assert full["wide"] <= full["win"] + 1
        shot(page, f"loop-task-full-{size}-standin.png")
        phone_layout.at_phone(page, "the full loop task", (), restore=(w, h))
        page.js("""const b = [...document.querySelectorAll('[role=dialog] button')].find(x => x.textContent === 'Close');
            b.click(); return 1""")

        # 3. Change task: the correction goes through the planner's conversation.
        # (Its composer now continues with the Task Planner of the catalog, so the correction is
        # sent on purpose through the earlier planner's own change route, with the plan as shown.)
        page.click("#setup-change-task")
        wait(page, "location.hash.startsWith('#session/') && !document.getElementById('box').hidden")
        page.js(f"""const plan = planNow.has({json.dumps(sid)}) ? {{plan: planNow.get({json.dumps(sid)})()}} : {{}};
            const r = await post('/api/session/' + {json.dumps(sid)} + '/change-task',
              {{text: {json.dumps(CORRECTION)}, request_id: requestId(), ...plan}});
            if (!r.session_id) throw new Error(JSON.stringify(r)); drawSession(r, true); return 1""")
        wait(page, "document.querySelector('[data-part=change-marker]')")
        revised = settle(ui, sid)
        assert revised["status"] == "ready" and revised["task_version"] == 2, revised.get("turn")
        wait(page, f"(sessionData.get({json.dumps(sid)}) || {{}}).task_version === 2"
                   " && document.getElementById('plan-details')")
        page.js("""const opened = () => document.querySelector('[data-part=task-version]')
                && document.querySelector('[data-part=task-held]');
            for (let i = 0; i < 6 && !opened(); i++) {
              const b = document.getElementById('plan-details'); if (b) b.click();
              try { await until(opened, 10000); } catch (e) {}
            }
            return 1""", timeout=120)
        wait(page, "document.querySelector('[data-part=task-version]') && document.querySelector('[data-part=task-held]')")
        v2 = page.js(HELD)
        assert v2["ids"] == ["C1", "C2"] and "Keeps working on Python 3.11." in v2["constraints"]
        assert "target 0.01" in v2["evaluator"] and "target 0.05" not in v2["evaluator"]
        assert v2["wide"] <= v2["win"] + 1
        shot(page, f"loop-task-changed-{size}-standin.png")
    finally:
        page.close()
