# tests/ui/test_planner_activity.py
# Purpose: Checks that the Task Planner's activity summary sits above its reply and that
#   its label counts what it shows.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page at desktop width: the Task Planner on the pinned Claude Code
# (stand-in Anthropic), the real UI server and sandboxed turns. While the turn runs,
# what the agent is doing is above the reply's place; once it has replied, the collapsed
# activity is above the reply, and its label names what it counts: "N tool calls (K
# refused)" equal to the tool calls listed, the task check named apart, "Replied" not
# counted; reopened from history (a reload), the same.
# The planner's first call reads a path outside the repository (refused by the path
# guard), then lists the repository, then asks; its second turn has the task check send
# back the first proposal and passes the corrected one. HASKAP_TEST_SHOTS names a
# directory for screenshots.

from __future__ import annotations

import re
import threading
import time

import pytest

from harness.runtime import confine, sandbox
from tests.support import correction_world as cw
from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.claude_standin import answer_schema, needs_claude_code
from tests.support.plan_standin import fill
from tests.support.planner_world import (
    api,
    human_part,
    open_conversation,
    plan_ui_factory,
    settle,
    spec_fields,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow, needs_claude_code(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("planner-activity")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
OUTSIDE = "/nonexistent-outside-the-repository"


# Yields a factory: plan_ui_for(route) starts the real UI with the Task Planner on that
# route; every UI it started is stopped afterwards.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Builds the stand-in Task Planner's reply function.
# Inputs: gate holds the request after the listing until it is set, so the page can be
# seen while the turn runs.
# Returns: a function (body, n) giving the next stand-in answer: first turn a refused
# read outside the repository, a listing, then the structured question; second turn the
# correction journey's answers.
def _answer(gate: threading.Event):
    # Returns the next stand-in answer for the request body.
    def answer(body, n):
        if "one-shotted" in human_part(body):
            return cw.journey_answer(body, n)
        done = len(cw.tool_results(body))
        calls = [{"command": "view", "path": OUTSIDE}, {"command": "view", "path": "."}]
        if done == len(calls):
            gate.wait(60)
        if done < len(calls):
            return {"tool": "mcp__haskap__file_editor", "input": calls[done]}
        return {"structured": fill(spec_fields(human_part(body)), answer_schema(body))}
    return answer


# Waits in the page until the JS condition cond holds, up to timeout_ms.
# Returns: 1, from page.js.
def wait(page, cond: str, timeout_ms: int = 90000):
    return page.js(f"await until(() => {cond}, {timeout_ms}); return 1", timeout=timeout_ms / 1000 + 30)


# For each agent message: whether its activity (live list or summary) comes
# before its reply text, the summary's label and the items it lists.
READ = """return [...document.querySelectorAll('#thread [data-part=message][data-who=agent]')].map(m => {
  const body = m.querySelector('.body');
  const act = body.querySelector(':scope > [data-part=turn-activity], :scope > ol[data-part=turn-steps]');
  const txt = body.querySelector(':scope > .txt');
  const sum = act && act.tagName === 'DETAILS' ? act.querySelector('summary').innerText : '';
  return {state: m.dataset.state,
          above: !!(act && txt && (act.compareDocumentPosition(txt) & Node.DOCUMENT_POSITION_FOLLOWING)),
          hasAct: !!act, hasText: !!txt, label: sum,
          items: act ? [...act.querySelectorAll(":scope > li, :scope > ol > li")].map(li => (li.querySelector("summary") || li).textContent.trim()) : []}; })"""


# Returns the (tool calls, refused) counts named in an activity label, or (0, 0) when it
# names none.
def _counts(label: str):
    m = re.search(r"(\d+) tool calls?(?: \((\d+) refused\))?", label)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


# Asserts that a message's activity label counts exactly the tool calls and refusals it
# lists and that the activity is above the reply.
def _check(msg):
    calls = [i for i in msg["items"] if re.match(r"(Refused|Listed|Read|Wrote|Edited|Undid)\b", i)]
    refused = [i for i in calls if i.startswith("Refused")]
    assert _counts(msg["label"]) == (len(calls), len(refused)), msg
    assert msg["above"], ("the activity is above the reply", msg)


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.4)
    page.shot(SHOTS / name)


# While working, after replying and after a reload, each Task Planner turn's activity is
# above its reply and its label counts the listed tool calls, refusals and task-check
# revisions; check codes stay behind Details; the page fits a phone.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_activity_is_above_the_reply_and_its_label_counts_what_it_lists(plan_ui_for, tmp_path, size):
    from tests.support.browser import Page

    ui, plan = plan_ui_for("claude-code")
    cw.add_inputs(ui["repo"])
    gate = threading.Event()
    plan.world.reply = _answer(gate)
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        sid = open_conversation(ui, cw.OPENING)
        signin.open_signed_in(page, ui, "/#session/" + sid)
        # 1. While the turn runs: the steps so far, above where the reply goes.
        wait(page, "[...document.querySelectorAll('#thread [data-part=message][data-state=working] [data-part=turn-steps] li')]"
                   ".some(li => /^Listed/.test(li.innerText))")
        live = page.js("""const m = document.querySelector('#thread [data-part=message][data-state=working] .body');
            const steps = m.querySelector(':scope > ol[data-part=turn-steps]'), draft = m.querySelector(':scope > .txt.draft');
            return {above: !!(steps && draft && (steps.compareDocumentPosition(draft) & Node.DOCUMENT_POSITION_FOLLOWING)),
                    items: [...steps.querySelectorAll('li')].map(li => li.innerText)}""")
        assert live["above"], live
        assert any(i.startswith("Refused") for i in live["items"]), live
        _shot(page, f"planner-activity-streaming-{size}.png")
        phone_layout.at_phone(page, "the planner working", ("#send",), restore=(w, h))
        gate.set()
        settle(ui, sid)

        # 2. Replied: the summary above the reply, its label equal to what it lists.
        wait(page, "document.querySelector('#thread [data-part=message][data-who=agent][data-state=done] [data-part=turn-activity]')")
        [first] = page.js(READ)
        assert first["state"] == "done" and first["hasText"], first
        _check(first)
        assert _counts(first["label"]) == (2, 1), first
        assert first["items"][-1] == "Replied" and "Replied" not in first["label"]
        page.js("const d = document.querySelector('[data-part=turn-activity]'); d.open = true;"
                " d.scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"planner-activity-done-{size}.png")
        phone_layout.at_phone(page, "its reply under the activity", ("#send",), restore=(w, h))

        # 3. A second turn with a task check that sent a proposal back, then passed.
        status, _ = api(ui, "POST", f"/api/session/{sid}/turn", {"text": cw.ANSWER, "request_id": "req-planner-answer"})
        assert status == 202
        ready = settle(ui, sid)
        assert ready["status"] == "ready", ready.get("status")

        # 4. Reopened from history: the same order and labels.
        page.js("location.reload(); return 1")
        wait(page, "document.querySelectorAll('#thread [data-part=message][data-who=agent] [data-part=turn-activity]').length >= 2")
        msgs = page.js(READ)
        assert len(msgs) >= 2, msgs
        for m in msgs:
            if m["hasAct"]:
                _check(m)
        last = msgs[-1]
        assert "task check asked for 1 revision, then passed" in last["label"], last
        assert "Task check passed" in last["items"] and last["items"][-1] == "Replied", last
        page.js("const ds = document.querySelectorAll('[data-part=turn-activity]'); const d = ds[ds.length - 1];"
                " d.open = true; for (const c of d.querySelectorAll('details.act-check')) c.open = true;"
                " d.scrollIntoView({block: 'start'}); return 1")
        plain = page.js("""const d = [...document.querySelectorAll('[data-part=turn-activity]')].pop();
            return {text: d.innerText, codes: [...d.querySelectorAll('[data-check]')].map(li => li.dataset.check)}""")
        # The check's problem in plain words; its own report stays behind Details.
        assert "unchanged_but_changed" in plain["codes"], plain
        assert "unchanged_but_changed" not in plain["text"] and "protected_files" not in plain["text"], plain
        _shot(page, f"planner-activity-history-{size}.png")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        assert wide[0] <= wide[1] + 1
        assert page.errors == [], page.errors
    finally:
        gate.set()
        page.close()
