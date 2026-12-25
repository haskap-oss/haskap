# tests/planning/test_task_planner_plans_ui.py
# Purpose: Checks, through the real page, that a subscription-only installation connects a plan,
#   saves Haskap on it in Agent profiles, and runs a first message on that plan.
# Used by: pytest (scripts/run_tests.py collects it); its page helpers are also imported by
#   tests/providers/test_limit_retry_ui.py.
# The real UI server, Haskap's session (harness.haskap_agents, opened through the plan
# session broker) and the pinned Codex runtime are the product; the ChatGPT plan's provider is a
# local stand-in (tests/support/planner_world.py) and no API key exists anywhere in the
# installation. On a plan the conversation box plans with Haskap, so a
# first message opens its conversation (#planner/<id>). The journeys run at desktop width, with
# each state also checked to fit a phone screen. What they check, as a person meets it: before
# Haskap is saved the first message cannot be sent and the composer says which
# connected plan can run it, with the link to its profile (with nothing connected, it says to
# connect one first); the profile's picker offers the plan as available and saves it, and the
# composer then names the model and says the plan is never billed per token; the first message
# runs on the plan (working, with Stop, then the multiple-choice question, then the Proposed plan
# of catalog entries); a usage limit during a turn is a plain stop naming the plan, its reset time
# in the browser's own time, the kept message, Retry this saved message and the profile link, a
# retry while the limit stands sends nothing, and a retry after the reset is answered; Stop on a
# running turn keeps the message and its retry is answered; a saved Haskap whose plan is at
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
from tests.support.planner_world import OPENING, PLANNER_QUESTION, api, plan_ui_factory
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
                mode: document.getElementById('send').dataset.mode,
                link: !!document.getElementById('planner-profile-link'),
                providers: !!document.getElementById('planner-providers-link'),
                wide: document.documentElement.scrollWidth, win: innerWidth}""")


# Types `text` into the message box as input events and clicks Send.
def send_message(page, text):
    page.js(f"const i = document.getElementById('input'); i.value = {json.dumps(text)};"
            " i.dispatchEvent(new Event('input', {bubbles: true}));"
            " document.getElementById('send').click(); return 1")


# Waits until the page shows Haskap's conversation that the first message opened.
# Returns: its id.
def planner_opened(page) -> str:
    return page.js("await until(() => location.hash.startsWith('#planner/planner-')"
                   " && document.querySelector('[data-part=agent-conversation]'), 60000);"
                   " return location.hash.split('/')[1]")


# Waits until Haskap's questions are shown above the chat box (#np-survey), answerable.
# Returns: the first question and its options' labels (the recommended one first).
def question_shown(page) -> dict:
    return page.js("""await until(() => document.querySelector('#np-survey .np-survey-opt:not([disabled])'), 120000);
        const s = document.getElementById('np-survey');
        return {title: s.querySelector('.np-survey-head b').innerText,
                options: [...s.querySelectorAll('.np-survey-opt')].map(b => b.querySelector('.np-survey-num + span > span').innerText)}""")


# Reads the turn's stop where the reply would have been.
# Returns: its text, whether Retry and the profile link are there, the reset line, whether the
#   message is kept, and the document and window widths.
def stop_shown(page, kind: str) -> dict:
    return page.js("""const box = await until(() => document.querySelector('#failed-turn[data-state=""" + kind
                   + """] [data-part=turn-failure]'), 120000);
        return {text: box.innerText, retry: !!document.getElementById('retry-turn'),
                profile: !!document.getElementById('open-planner-profile'),
                reset: (document.getElementById('plan-reset') || {}).innerText || '',
                kept: document.querySelector('[data-part=np-messages]').textContent.includes(""" + json.dumps(OPENING) + """),
                wide: document.documentElement.scrollWidth, win: innerWidth}""")


# With only the ChatGPT plan connected and no Haskap saved, Send waits and the composer links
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
        assert (before["send"] is True or before["mode"] == "voice") and before["link"] is True
        # The line is the server's own account (unconfigured; the plan is what can run it).
        po = api(ui, "GET", "/api/planner")[1]
        assert po["selected"] is None and po["why"] and [c["route"] for c in po["connections"] if c["available"]] == ["chatgpt"]
        assert before["line"].startswith(po["why"].split("Agents & workflows")[0].strip()), (before, po["why"])
        assert before["wide"] <= before["win"]
        # 2. The link (in the composer's model pop-up) opens Haskap's View agent with its model
        # menu (the composer's picker); the plan is offered there and can be chosen.
        page.click("#box [data-part=composer-model]")
        page.click("#planner-profile-link")
        row = (f"[data-part=agent-model-menu] [data-part=composer-model-row][data-route=\"{CHATGPT['route']}\"]"
               f"[data-model=\"{CHATGPT['model']}\"]")
        live = page.js(f"""const o = await until(() => document.querySelector({json.dumps(row)}), 30000);
            return o.getAttribute('aria-disabled') !== 'true'""")
        shot(page, f"planner-plan-2-picker-{size}.png")
        phone_layout.at_phone(page, "Haskap picker", (), restore=SIZES[size])
        assert live is True
        page.click(row)
        page.js("await until(() => !document.querySelector('[data-part=agent-model-menu]'), 30000); return 1")
        shot(page, f"planner-plan-3-saved-{size}.png")
        assert ap.get("spec").primary == CHATGPT
        page.js("document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1")
        # 3. Back to a new conversation: the model, and that a plan is not billed per token.
        page.js("document.getElementById('newchat').click(); return 1")
        page.js("await until(() => document.getElementById('planner-line') && "
                "document.getElementById('planner-line').innerText.includes('Uses your ChatGPT plan'), 30000); return 1")
        after = composer(page)
        shot(page, f"planner-plan-4-composer-{size}.png")
        # The model is named only in the composer's picker; the line says what it is billed to.
        assert "Haskap runs on" not in after["line"] and "Uses your ChatGPT plan" in after["line"]
        assert "Nothing is billed per token" in after["line"] and after["send"] is False
        # 4. The first message runs on the plan, in Haskap's conversation: working
        # (with Stop), then its multiple-choice question, the recommended option first.
        plan.hold()
        send_message(page, OPENING)
        cid = planner_opened(page)
        # The model chip reads the conversation's model once it has an id; it is waited for too.
        working = page.js("""await until(() => document.querySelector('[data-part=agent-conversation]').innerText.includes('Working')
              && /GPT-5\\.6[- ]Terra/.test((document.querySelector('#box [data-part=composer-model]') || {}).innerText || ''), 30000);
            return {text: document.querySelector('[data-part=agent-conversation]').innerText,
                    stop: document.getElementById('send').dataset.mode === 'stop',
                    model: (document.querySelector('#box [data-part=composer-model]') || {}).innerText || '',
                    name: document.getElementById('send').getAttribute('aria-label')}""")
        shot(page, f"planner-plan-5-working-{size}.png")
        phone_layout.at_phone(page, "the planner working on a plan", ("#send",), restore=SIZES[size])
        assert "Working" in working["text"] and OPENING in working["text"], working
        # The composer is its chat box: Stop while it works, and nothing else is sent meanwhile.
        assert working["stop"] and working["name"] == "Stop generating", working
        # Where it runs: no line in the conversation says it (the mockup removed it); the
        # composer's model picker names the model, and the server's view its connection (below).
        # (In the client's own words: Codex names it "GPT-5.6-Terra".)
        assert "GPT-5.6-Terra" in working["model"] or "GPT-5.6 Terra" in working["model"], working
        plan.hold(False)
        q = question_shown(page)
        shot(page, f"planner-plan-6-question-{size}.png")
        assert "return 0 or 1?" in q["title"], q
        assert q["options"][0] == PLANNER_QUESTION["options"][0]["label"], q
        # 5. The recommended answer: the Proposed plan, made of catalog entries with their credit.
        page.click("#np-survey .np-survey-opt[data-n='1']")
        card = page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-workflow]'), 120000); wfChoose('text');
            return {steps: document.querySelector('#plan-card [data-part=plan-steps]').innerText,
                    goal: document.querySelector('#plan-card [data-part=plan-goal]').innerText,
                    start: !!document.getElementById('plan-start')}""")
        shot(page, f"planner-plan-7-task-ready-{size}.png")
        phone_layout.at_phone(page, "the task ready", (), restore=SIZES[size])
        assert "Fix total_pages for partial pages" in card["goal"], card
        assert "mini-swe-agent" in card["steps"] and card["start"], card
        assert not page.errors, page.errors
    finally:
        page.close()
    v = api(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert v["task"]["questions"][0]["answer"]["label"] == PLANNER_QUESTION["options"][0]["label"]
    assert v["connection"] == "chatgpt/gpt-5.6-terra" and v["stop"] is None, v
    # Every request reached the plan as the new planner's: Haskap's tools, no answer schema.
    reqs = plan.requests()
    assert reqs and all("ask_questions" in r["tools"] and not r["schema"] for r in reqs), reqs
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
    assert (got["send"] is True or got["mode"] == "voice") and got["providers"] is True
    po = api(ui, "GET", "/api/planner")[1]
    assert po["selected"] is None and po["why"] and not any(c["available"] for c in po["connections"]), po
    assert got["line"].startswith(po["why"].split("Agents & workflows")[0].strip()), (got, po["why"])


# A usage limit during the first turn is a plain stop naming the plan and its reset time, keeping
# the message; a retry while the limit stands sends nothing and says so again; after the reset,
# Retry this saved message is answered with the planner's question.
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
        cid = planner_opened(page)
        stop = stop_shown(page, "plan_limit")
        shot(page, f"planner-plan-9-limit-{size}.png")
        phone_layout.at_phone(page, "a plan limit in the first turn", ("#retry-turn",), restore=SIZES[size])
        assert "ChatGPT plan has reached its usage limit" in stop["text"]
        assert "Retry this saved message" in stop["text"] and stop["retry"] and stop["profile"]
        assert stop["reset"].startswith("Resets "), "the reset time, in the browser's own time"
        assert stop["kept"] and stop["wide"] <= stop["win"]
        assert "harness" not in stop["text"].lower() and "chatgpt" not in stop["text"].split("ChatGPT plan")[0].lower()
        assert plan.recorded_limit()["reset_at"] == int(reset), "the provider's reset time is kept"
        # Retried while the limit stands: nothing reaches the plan, and the stop says so.
        seen = len(plan.requests())
        page.click("#retry-turn")
        page.js("await until(() => document.getElementById('failed-turn')"
                " && document.getElementById('failed-turn').innerText.includes('Nothing was sent'), 60000); return 1")
        assert len(plan.requests()) == seen, "nothing is sent to a plan at its limit"
        # The reset passes, the provider answers: the same saved message is answered.
        plan.clear()
        plan.expire_limit()
        page.click("#retry-turn")
        q = question_shown(page)
        shot(page, f"planner-plan-10-retried-{size}.png")
        assert "return 0 or 1?" in q["title"]
        assert page.js("return !document.getElementById('failed-turn')") is True
        assert not page.errors, page.errors
    finally:
        page.close()
    v = api(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert [m["text"] for m in v["messages"] if m["who"] == "person"] == [OPENING], "kept, not sent twice"
    assert v["stop"] is None and plan.recorded_limit() is None, "the answered turn ends the limit"


# Stop on a running turn: the runtime is interrupted, the stop says so and keeps the message, and
# Retry this saved message is answered.
def test_stop_on_a_running_turn_keeps_the_message_and_the_retry_answers(plan_ui_for, tmp_path):
    ui, plan = plan_ui_for("chatgpt")
    plan.hold()
    page = open_page(ui, tmp_path, "desktop")
    try:
        composer(page)
        send_message(page, OPENING)
        cid = planner_opened(page)
        page.js("(await until(() => document.getElementById('send').dataset.mode === 'stop'"
                " && document.getElementById('send'), 30000)).click(); return 1")
        stop = stop_shown(page, "stopped")
        shot(page, "planner-plan-12-stopped-desktop.png")
        plan.hold(False)
        assert "You stopped Haskap" in stop["text"] and stop["retry"] and stop["kept"], stop
        # No longer Stop: the box is empty, so its round button is Voice (page/composer.js).
        assert page.js("return document.getElementById('send').dataset.mode") == "voice"
        page.click("#retry-turn")
        q = question_shown(page)
        assert "return 0 or 1?" in q["title"]
        assert not page.errors, page.errors
    finally:
        plan.hold(False)
        page.close()
    v = api(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert v["stop"] is None and [m["who"] for m in v["messages"]] == ["person", "haskap", "planner"], v["messages"]


# A saved Haskap whose plan is at a recorded limit (from an earlier turn) is said before the
# first message: Send is disabled and the composer mentions the usage limit.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_saved_task_planner_whose_plan_is_at_a_known_limit_is_said_before_the_first_message(
        plan_ui_for, tmp_path, size):
    ui, plan = plan_ui_for("chatgpt")
    plan.limit(time.time() + 5400)
    # An earlier conversation's first turn met the limit: it is on record, with the provider's
    # reset time.
    po = api(ui, "GET", "/api/planner")[1]
    status, out = api(ui, "POST", "/api/agents/planner",
                      {"request": OPENING, "connection": po["catalog"]["connection"]})
    assert status == 202, out
    deadline = time.monotonic() + 120
    while api(ui, "GET", f"/api/agents/c/{out['id']}")[1].get("speaking"):
        assert time.monotonic() < deadline, "the turn did not end"
        time.sleep(0.3)
    assert plan.recorded_limit(), "the limit is on record"
    page = open_page(ui, tmp_path, size)
    try:
        got = composer(page)
        shot(page, f"planner-plan-11-limit-before-first-message-{size}.png")
        phone_layout.at_phone(page, "a known limit before the first message", ("#send",), restore=SIZES[size])
    finally:
        page.close()
    # Send is disabled; with the box empty the round button may be Voice instead once voice has
    # loaded (page/composer.js), which only fills the box and sends nothing.
    assert (got["send"] is True or got["mode"] == "voice") and got["link"] is True, got
    po = api(ui, "GET", "/api/planner")[1]
    assert po["selected"] is None and po["why"] and po["chain"], po
    assert got["line"].startswith(po["why"].split(":")[0].strip()) and "usage limit" in got["line"], (got, po["why"])
