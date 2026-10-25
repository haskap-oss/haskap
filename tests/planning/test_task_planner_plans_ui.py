# tests/planning/test_task_planner_plans_ui.py
# Purpose: Checks, through the real page, that a subscription-only installation connects a plan,
#   saves the Task Planner on it in Agent profiles, and runs a first message on that plan.
# Used by: pytest (scripts/run_tests.py collects it); its page helpers are also imported by
#   tests/providers/test_limit_retry_ui.py.
# The real UI server, its sandboxed turn and the pinned Codex runtime are the product; the ChatGPT
# plan's provider is a local stand-in (tests/support/planner_world.py) and no API key exists
# anywhere in the installation. The journeys run at desktop width, with each state also checked to
# fit a phone screen. What they check, as a person meets it: before the Task Planner is saved the
# first message cannot be sent and the composer says which connected plan can run it, with the
# link to its profile (with nothing connected, it says to connect one first); the profile's picker
# offers the plan as available and saves it, and the composer then names the model and says the
# plan is never billed per token; the first message runs on the plan (working with no draft, then
# the question, then the task for review); a usage limit during a turn is a plain stop naming the
# plan, its reset time in the browser's own time, the kept message, Retry this saved message and
# the profile link, and a retry after the reset is answered; a saved Task Planner whose plan is at
# a recorded limit is said before the first message. `HASKAP_TEST_SHOTS` names a directory for
# screenshots of each step.

from __future__ import annotations

import json
import time

import pytest

from harness.runtime import agent_profiles as ap
from harness.runtime import confine, sandbox
from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import ANSWER, OPENING, api, plan_ui_factory
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow, needs_codex(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("task-planner-plans-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
CHATGPT = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}


# Provides plan_ui_for(route, **kw): the real UI server on that plan's stand-in, stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Saves a screenshot of the page as `name` when HASKAP_TEST_SHOTS is set; otherwise does nothing.
# Side effects: creates the screenshot folder and writes the image.
def shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.4)
    page.shot(SHOTS / name)


# Opens a headless Chrome page signed in to `ui` at `path`, at one of the SIZES.
# Returns: the open Page (the caller closes it).
def open_page(ui, tmp_path, size, path="/"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Waits until the page has read the repository, the connections and the planner line, so that a
# message is not sent while the composer is still settling.
def loaded(page) -> None:
    page.js("await until(() => document.getElementById('target-name') && "
            "document.getElementById('target-name').textContent.includes('repo')"
            " && metaLoaded && plannerAt"
            " && document.getElementById('planner-line').dataset.read === String(plannerAt), 30000); return 1")


# Waits for the page to load and its planner line to show.
# Returns: the line's text, whether Send is disabled, whether the profile and Providers links are
#   present, and the document and window widths.
def composer(page) -> dict:
    loaded(page)
    return page.js("""await until(() => document.getElementById('planner-line') && document.getElementById('planner-line').innerText.trim());
        const l = document.getElementById('planner-line');
        return {line: l.innerText.trim(), send: document.getElementById('send').disabled,
                link: !!document.getElementById('planner-profile-link'),
                providers: !!document.getElementById('planner-providers-link'),
                wide: document.documentElement.scrollWidth, win: innerWidth}""")


# Types `text` into the message box as input events and clicks Send.
def send_message(page, text):
    page.js(f"const i = document.getElementById('input'); i.value = {json.dumps(text)};"
            " i.dispatchEvent(new Event('input', {bubbles: true}));"
            " document.getElementById('send').click(); return 1")


# With only the ChatGPT plan connected and no Task Planner saved, Send waits and the composer links
# to the profile; saving the plan there lets the first message run on it, with no API asked.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_person_with_only_a_plan_saves_the_task_planner_on_it_and_sends_a_first_message(
        plan_ui_for, tmp_path, size):
    ui, plan = plan_ui_for("chatgpt", save_planner=False)
    assert ap.get("spec") is None
    page = open_page(ui, tmp_path, size)
    try:
        # 1. Nothing saved: the first message waits, and the composer says what
        # can run it and where to go.
        before = composer(page)
        shot(page, f"planner-plan-1-no-task-planner-{size}.png")
        assert before["send"] is True and before["link"] is True
        # The line is the server's own account (unconfigured; the plan is what can run it).
        po = api(ui, "GET", "/api/planner")[1]
        assert po["selected"] is None and po["why"] and [c["route"] for c in po["connections"] if c["available"]] == ["chatgpt"]
        assert before["line"].startswith(po["why"].split("Agent profiles")[0].strip()), (before, po["why"])
        assert before["wide"] <= before["win"]
        # 2. The link is the profile; the plan is offered there and Available.
        page.click("#planner-profile-link")
        page.js("await until(() => document.getElementById('pick-spec-0'), 30000); return 1")
        page.click("#pick-spec-0")
        page.js("await until(() => document.querySelector('#pick-spec-0-list [role=option]')); return 1")
        groups = page.js("""return [...document.querySelectorAll('#pick-spec-0-list [role=group]')].map(g => ({
            head: g.querySelector('[data-part=group-name]').innerText,
            live: [...g.querySelectorAll('[role=option]')].some(o => o.getAttribute('aria-disabled') !== 'true')}))""")
        shot(page, f"planner-plan-2-picker-{size}.png")
        phone_layout.at_phone(page, "the Task Planner picker", (), restore=SIZES[size])
        assert {g["head"]: g["live"] for g in groups}["ChatGPT plan"] is True
        page.click(f"#pick-spec-0-list [role=option][data-key=\"{CHATGPT['route']}::{CHATGPT['model']}\"]")
        page.click("#aprof-save-spec")
        page.js("await until(() => document.getElementById('agent-profile-spec').dataset.state === 'saved'); return 1")
        shot(page, f"planner-plan-3-saved-{size}.png")
        assert ap.get("spec").primary == CHATGPT
        # 3. Back to a new conversation: the model, and that a plan is not billed per token.
        page.js("document.getElementById('newchat').click(); return 1")
        page.js("await until(() => document.getElementById('planner-line') && "
                "document.getElementById('planner-line').innerText.includes('Haskap runs on'), 30000); return 1")
        after = composer(page)
        shot(page, f"planner-plan-4-composer-{size}.png")
        assert "Haskap runs on GPT-5.6 Terra" in after["line"] and "Uses your ChatGPT plan" in after["line"]
        assert "Nothing is billed per token" in after["line"] and after["send"] is False
        # 4. The first message runs on the plan: working without a draft, then the question.
        send_message(page, OPENING)
        working = page.js("""await until(() => document.querySelector('.working-turn'), 30000);
            const w = document.querySelector('.working-turn');
            return {text: w.innerText, draft: !!(w.querySelector('.draft') && !w.querySelector('.draft').hidden)}""")
        shot(page, f"planner-plan-5-working-{size}.png")
        phone_layout.at_phone(page, "the planner working on a plan", ("#send",), restore=SIZES[size])
        assert "Haskap" in working["text"] and working["draft"] is False, "no live draft on a plan"
        page.js("await until(() => document.body.textContent.includes('return 0 or 1?'), 120000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000); return 1")
        shot(page, f"planner-plan-6-question-{size}.png")
        send_message(page, ANSWER)
        page.js("await until(() => document.getElementById('plan-details'), 120000); return 1")
        shot(page, f"planner-plan-7-task-ready-{size}.png")
        phone_layout.at_phone(page, "the task ready", (), restore=SIZES[size])
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(plan.requests()) == 2
    assert ui["isolation"]["provider_standin"].seen == [], "no API provider was asked"
    from harness.providers import accounts

    rts = accounts.routes()
    assert not any(rts[r].connected for r in ("anthropic", "openai", "kimi", "glm")), "no API connection"


# With nothing connected, Send is disabled and the composer starts with the server's reason and
# links to Providers.
def test_with_nothing_connected_the_composer_says_to_connect_a_model_first(plan_ui_for, tmp_path):
    ui, _ = plan_ui_for("chatgpt", connect=False, save_planner=False)
    page = open_page(ui, tmp_path, "desktop")
    try:
        got = composer(page)
        shot(page, "planner-plan-8-nothing-connected-desktop.png")
    finally:
        page.close()
    assert got["send"] is True and got["providers"] is True
    po = api(ui, "GET", "/api/planner")[1]
    assert po["selected"] is None and po["why"] and not any(c["available"] for c in po["connections"]), po
    assert got["line"].startswith(po["why"].split("Agent profiles")[0].strip()), (got, po["why"])


# A usage limit during the first turn is a plain stop naming the plan and its reset time, keeping
# the message; after the reset, Retry this saved message is answered.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_limit_during_the_first_turn_is_a_plain_stop_and_the_retry_after_the_reset_answers(
        plan_ui_for, tmp_path, size):
    ui, plan = plan_ui_for("chatgpt")
    reset = time.time() + 5400
    plan.limit(reset)
    page = open_page(ui, tmp_path, size)
    try:
        composer(page)
        send_message(page, OPENING)
        stop = page.js("""const box = await until(() => document.querySelector('#failed-turn [data-part=turn-failure]'), 120000);
            return {text: box.innerText, retry: !!document.getElementById('retry-turn'),
                    profile: !!document.getElementById('open-planner-profile'),
                    reset: (document.getElementById('plan-reset') || {}).innerText || '',
                    kept: document.body.textContent.includes(""" + json.dumps(OPENING) + """),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        shot(page, f"planner-plan-9-limit-{size}.png")
        phone_layout.at_phone(page, "a plan limit in the first turn", ("#send",), restore=SIZES[size])
        assert "ChatGPT plan has reached its usage limit" in stop["text"]
        assert "Retry this saved message" in stop["text"] and stop["retry"] and stop["profile"]
        assert stop["reset"].startswith("Resets "), "the reset time, in the browser's own time"
        assert stop["kept"] and stop["wide"] <= stop["win"]
        assert "harness" not in stop["text"].lower() and "chatgpt" not in stop["text"].split("ChatGPT plan")[0].lower()
        # The reset passes, the provider answers: the same saved message is answered.
        plan.clear()
        plan.expire_limit()
        page.click("#retry-turn")
        page.js("await until(() => document.body.textContent.includes('return 0 or 1?'), 120000); return 1")
        shot(page, f"planner-plan-10-retried-{size}.png")
        assert page.js("return !document.getElementById('failed-turn')") is True
    finally:
        page.close()


# A saved Task Planner whose plan is at a recorded limit (from an earlier turn) is said before the
# first message: Send is disabled and the composer mentions the usage limit.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_saved_task_planner_whose_plan_is_at_a_known_limit_is_said_before_the_first_message(
        plan_ui_for, tmp_path, size):
    ui, plan = plan_ui_for("chatgpt")
    plan.limit(time.time() + 5400)
    sid = None
    from tests.support.planner_world import open_conversation, settle

    sid = open_conversation(ui)
    settle(ui, sid)          # the limit is now on record, with the provider's reset time
    page = open_page(ui, tmp_path, size)
    try:
        got = composer(page)
        shot(page, f"planner-plan-11-limit-before-first-message-{size}.png")
        phone_layout.at_phone(page, "a known limit before the first message", ("#send",), restore=SIZES[size])
    finally:
        page.close()
    assert got["send"] is True and got["link"] is True
    po = api(ui, "GET", "/api/planner")[1]
    assert po["selected"] is None and po["why"] and po["chain"], po
    assert got["line"].startswith(po["why"].split(":")[0].strip()) and "usage limit" in got["line"], (got, po["why"])
