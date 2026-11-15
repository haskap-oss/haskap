# tests/providers/test_limit_retry_ui.py
# Purpose: Checks a usage limit with no reset time, and Try again, through the
#   real page at desktop and phone widths.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server, its sandboxed conversation turn and the Kimi Code CLI's
# stand-in (and, for the pause panel, a run paused at the GLM Coding Plan's
# limit) are the product; only the providers are stand-ins. What a person
# meets:
# - the Kimi Code card at its limit says so in one sentence, every model
#   Unavailable, with Try again; the saved Task Planner choice in Agent
#   profiles says the same with Try again; the new-conversation composer says
#   the same with Try again and cannot send;
# - Try again sends nothing to the provider, and the composer, the card and the
#   picker then say Available (with one attempt allowed) without the page
#   being reloaded; the first message is that attempt, and once it is answered
#   the limit is gone everywhere;
# - a failed turn offers Try again in its own box; each refusal is counted;
#   after three the box says when Try again returns and offers no button;
# - a paused run's panel offers Try again for a connection at a limit with no
#   reset time.
# HASKAP_TEST_SHOTS names a directory for screenshots of each state. Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import time

import pytest

from harness.providers import accounts
from harness.runtime import confine, sandbox
from tests.execution.test_pause_panel_ui import (  # noqa: F401 - fixtures
    PANEL,
    open_run,
    scenarios,
    served,
)
from tests.planning.test_task_planner_plans_ui import (
    composer,
    loaded,
    open_page,
    send_message,
)
from tests.support.browser import CHROME
from tests.support.limit_world import asked, kimi_key_plan
from tests.support.planner_world import (
    OPENING,
    open_conversation,
    plan_ui_factory,
    retry,
    settle,
)

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("limit-retry-ui")
SIZES = ["desktop", "phone"]
LIMIT_SENTENCE = "Kimi Code is at its usage limit; no reset time was given; retry when you are ready."


# Provides plan_ui_factory's Task Planner UI worlds with one more: Kimi Code
# reached with its membership key ("kimi-code:key"). Function scope.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support import planner_world

    # Kimi Code reached with its membership key is one more world of the Task Planner's turns.
    monkeypatch.setitem(planner_world.PLANS, "kimi-code:key", kimi_key_plan())
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Kimi Code through its sign-in, and through its membership key: the same card, the same sentences.
# Both are the same page at both sizes (the server side: tests/providers/test_limit_availability.py
# per connection, test_limit_retry_world.py end to end): each test takes each size and each
# connection once, and the two tests together take all four pairs.
PAIRS = [("desktop", "kimi-code"), ("phone", "kimi-code:key")]
CROSSED = [("desktop", "kimi-code:key"), ("phone", "kimi-code")]


# Saves a screenshot, scrolled to `selector` when given, when SHOTS names a
# folder; otherwise does nothing.
def shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"document.querySelector({selector!r})?.scrollIntoView({{block: 'start'}}); return 1")
    time.sleep(0.5)
    page.shot(SHOTS / name)


# Moves inside the page to `hash_` (no reload) and waits for `ready` to appear.
def go(page, hash_: str, ready: str) -> None:
    page.js(f"location.hash = {hash_!r}; await until(() => document.querySelector({ready!r}), 30000); return 1")


# Asserts the page is no wider than the viewport.
def fits(page) -> None:
    got = page.js("return {doc: document.documentElement.scrollWidth, win: innerWidth}")
    assert got["doc"] <= got["win"], got


# After a real refused turn the composer, the Kimi Code card and the saved Task
# Planner choice each say the limit sentence with Try again; Try again from the
# composer sends nothing and all three say Available without a reload; the
# next message is answered, which ends the limit everywhere while the open page
# follows by itself.
@pytest.mark.parametrize("size,mode", PAIRS)
def test_the_card_the_picker_and_the_composer_follow_a_limit_and_its_try_again_without_a_reload(
        plan_ui_for, tmp_path, size, mode):
    ui, plan = plan_ui_for(mode)
    plan.limit(None)
    sid = open_conversation(ui)
    settle(ui, sid)                         # a real refused turn: the limit is on record, with no time
    state = accounts.limit_of("kimi-code")
    assert state["unknown_reset"] and state["can_retry"] and state["attempts"] == 1
    page = open_page(ui, tmp_path, size)
    try:
        # 1. The new-conversation composer: unavailable, the sentence, Try again, and it cannot send.
        got = composer(page)
        page.js("window.__same_page = 'yes'; return 1")
        assert f"The Task Planner cannot run now: {LIMIT_SENTENCE}" in got["line"]
        assert got["send"] is True and got["wide"] <= got["win"]
        assert page.js("return !!document.getElementById('planner-try-again-btn-kimi-code')") is True
        shot(page, f"limit-composer-unavailable-{mode}-{size}.png")
        # 2. The Model providers card: at its limit, every model Unavailable, Try again.
        go(page, "#settings/providers", "#route-kimi-code")
        card = page.js("""await until(() => document.getElementById('warn-kimi-code'));
            const c = document.getElementById('route-kimi-code');
            return {chip: document.getElementById('state-kimi-code').innerText, warn: document.getElementById('warn-kimi-code').innerText,
                    models: [...document.querySelectorAll('#models-kimi-code li')].map(li => li.innerText),
                    common: (document.getElementById('models-why-kimi-code') || {}).innerText || '',
                    why: (document.getElementById('state-why-kimi-code') || {}).innerText || '',
                    button: !!document.getElementById('card-try-again-btn-kimi-code'),
                    note: (document.getElementById('card-try-again-kimi-code') || {}).innerText || ''}""")
        shot(page, f"limit-kimi-card-{mode}-{size}.png", "#route-kimi-code")
        assert card["chip"] == "Unavailable" and LIMIT_SENTENCE.rstrip(".") in card["warn"]
        # Per model: every model is Unavailable, the one this account lists says why (the limit),
        # the others that the account does not list them.
        assert card["models"] and all("Unavailable" in m for m in card["models"]), card["models"]
        # (the models that all say the same thing say it once: beside the card's status, or at the head of the list)
        limited = [m for m in card["models"] if LIMIT_SENTENCE in m]
        assert limited or LIMIT_SENTENCE in card["common"] or LIMIT_SENTENCE in card["why"]
        assert all("does not list this model" in m for m in card["models"] if m not in limited and not (card["common"] or LIMIT_SENTENCE in card["why"]))
        assert card["button"] and "nothing is sent now" in card["note"].lower()
        fits(page)
        # 3. Agent profiles: the saved Task Planner choice says the same, with Try again.
        go(page, "#agent-profiles/spec", "#agent-profile-spec [data-part=slot-state]")
        slot = page.js("""const s = document.querySelector('#agent-profile-spec [data-part=slot-state]');
            return {text: s.innerText, button: !!document.getElementById('pick-spec-0-try-again-btn-kimi-code')}""")
        shot(page, f"limit-picker-unavailable-{mode}-{size}.png", "#agent-profile-spec")
        assert slot["text"].startswith("Unavailable, skipped at runtime: " + LIMIT_SENTENCE.rstrip(".")) and slot["button"]
        fits(page)
        # 4. Try again, from the composer: nothing is sent, and the page says Available without a reload.
        page.js("document.getElementById('newchat').click(); return 1")
        loaded(page)
        page.js("await until(() => document.getElementById('planner-try-again-btn-kimi-code'), 30000); return 1")
        seen = asked(plan)
        page.click("#planner-try-again-btn-kimi-code")
        after = page.js("""await until(() => document.getElementById('planner-line').innerText.includes('Haskap runs on'), 30000);
            return {line: document.getElementById('planner-line').innerText, send: document.getElementById('send').disabled,
                    allowed: (document.querySelector('#planner-line #planner-try-again-kimi-code') || {dataset: {}}).dataset.state,
                    same: window.__same_page}""")
        shot(page, f"limit-composer-after-try-again-{mode}-{size}.png")
        assert after["same"] == "yes", "the page was not reloaded"
        assert after["allowed"] == "allowed" and after["send"] is False, after
        assert asked(plan) == seen, "Try again sent nothing to the provider"
        # 5. The card and the picker follow, from the same records.
        go(page, "#settings/providers", "#route-kimi-code")
        if size == "phone":   # a phone folds a card's models, web search and usage under one button
            page.click("#details-toggle-kimi-code")
        card = page.js("""const c = document.getElementById('route-kimi-code');
            return {chip: document.getElementById('state-kimi-code').innerText, warn: !!document.getElementById('warn-kimi-code'),
                    models: [...document.querySelectorAll('#models-kimi-code li')].map(li => li.innerText),
                    note: (document.getElementById('card-try-again-kimi-code') || {dataset: {}}).dataset.state || ''}""")
        shot(page, f"limit-kimi-card-after-try-again-{mode}-{size}.png", "#route-kimi-code")
        assert card["chip"] == "Available" and card["warn"] is False
        assert card["models"] and not [m for m in card["models"] if "usage limit" in m]
        assert [m for m in card["models"] if m.endswith("\nAvailable")], "the model that was at the limit is Available"
        assert card["note"] == "allowed", card
        go(page, "#agent-profiles/spec", "#agent-profile-spec [data-part=slot-state]")
        slot = page.js("""return {state: document.querySelector('#agent-profile-spec [data-part=slot-state]').dataset.state,
            allowed: !!document.querySelector('#agent-profile-spec #pick-spec-0-try-again-kimi-code[data-state=allowed]')}""")
        assert slot == {"state": "available", "allowed": True}, slot
        # 6. The real use: the provider answers this time. The Model providers page, left open, follows by
        # itself (no reload, no click): the note is gone and the card says nothing of a limit.
        go(page, "#settings/providers", "#route-kimi-code")
        plan.clear()
        done = retry(ui, sid, "req-the-attempt")
        assert done["turn"]["state"] == "completed"
        assert accounts.limit_of("kimi-code")["unknown_reset"] is False and plan.recorded_limit() in (None, {})
        card = page.js("""await until(() => !document.getElementById('card-try-again-kimi-code'), 30000);
            return {warn: !!document.getElementById('warn-kimi-code'), same: window.__same_page,
                    chip: document.getElementById('state-kimi-code').innerText}""")
        shot(page, f"limit-kimi-card-recovered-{mode}-{size}.png", "#route-kimi-code")
        assert card["warn"] is False and card["same"] == "yes", "the page followed without a reload"
        # ... and the picker and the composer, from the same records.
        go(page, "#agent-profiles/spec", "#agent-profile-spec [data-part=slot-state]")
        slot = page.js("return document.querySelector('#agent-profile-spec [data-part=slot-state]').innerText")
        assert slot == "Available", slot
        page.js("document.getElementById('newchat').click(); return 1")
        line = composer(page)["line"]
        assert "Haskap runs on" in line and "usage limit" not in line
        assert page.js("return !document.querySelector('#planner-line [id^=planner-try-again]')"), \
            "no attempt is held open any more: the composer offers and says nothing of Try again"
        assert not page.errors, page.errors
    finally:
        page.close()


# A failed turn's box offers Try again; each allowed attempt reaches the
# provider and is counted; after three refusals the box says when Try again
# returns and offers no button. The turn is the Task Planner's (the conversation box sends to
# it), which runs on Kimi Code's sign-in only: Kimi Code by its membership key was the earlier
# planner's, whose page no longer offers Try again, so both sizes run on the sign-in.
@pytest.mark.parametrize("size,mode", [("desktop", "kimi-code"), ("phone", "kimi-code")])
def test_a_failed_turn_offers_try_again_counts_each_refusal_and_then_says_when_it_returns(
        plan_ui_for, tmp_path, size, mode):
    ui, plan = plan_ui_for(mode)
    plan.limit(None)
    page = open_page(ui, tmp_path, size)
    try:
        composer(page)
        send_message(page, OPENING)
        box = page.js("""const b = await until(() => document.querySelector('#failed-turn [data-part=turn-failure]'), 120000);
            return {text: b.innerText, again: !!document.getElementById('turn-try-again-btn-kimi-code'),
                    retry: !!document.getElementById('retry-turn')}""")
        shot(page, f"limit-failed-turn-try-again-{mode}-{size}.png", "#failed-turn")
        assert "did not say when it resets" in box["text"] and box["again"] and box["retry"]
        assert accounts.limit_of("kimi-code")["attempts"] == 1
        for n in (2, 3):
            seen = asked(plan)
            page.click("#turn-try-again-btn-kimi-code")
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and accounts.limit_of("kimi-code")["attempts"] < n:
                time.sleep(0.3)
            assert accounts.limit_of("kimi-code")["attempts"] == n
            assert asked(plan) > seen, "the allowed attempt reached the provider"
            page.js("await until(() => document.querySelector('#failed-turn [data-part=turn-failure]') "
                    "&& !document.querySelector('.working-turn'), 120000); return 1")
        # Three refused tries in a row: no Try again, and when it returns.
        end = page.js("""await until(() => document.querySelector('#failed-turn [data-state=cooling]'), 60000);
            const b = document.querySelector('#failed-turn [data-part=turn-failure]');
            return {text: b.innerText, again: !!document.getElementById('turn-try-again-btn-kimi-code'),
                    note: document.querySelector('#failed-turn [data-state=cooling]').innerText}""")
        shot(page, f"limit-cooldown-{mode}-{size}.png", "#failed-turn")
        assert end["again"] is False
        assert "3 tries in a row were refused" in end["note"] and "Try again returns at" in end["note"]
        assert not page.errors, page.errors
    finally:
        page.close()
    state = accounts.limit_of("kimi-code")
    assert state["attempts"] == accounts.MAX_REFUSALS and state["cooldown_until"] is not None
    assert plan.recorded_limit()["attempts"] == 3


# A run paused at the GLM Coding Plan's limit with no reset time offers Try
# again (Wait disabled, nothing to wait for); after three refused tries the
# panel says when Try again returns and offers none.
@pytest.mark.parametrize("size", SIZES)
def test_a_paused_run_panel_offers_try_again_for_a_limit_with_no_reset_time(served, tmp_path, size):  # noqa: F811
    from tests.support import recovery_world as rw

    run = served["runs"]["chain-exhausted"]
    rw.connections("glm-coding", rw.API_ROUTE)
    rw.limited("glm-coding", None)
    page = open_run(served, tmp_path, run.name, size, "limit-none")
    try:
        got = page.js(PANEL)
        got["tryAgain"] = page.js("""const b = document.getElementById('cont-try-again');
            return b ? {disabled: b.disabled, text: b.innerText,
                        hint: document.getElementById('cont-try-again-why').innerText} : null""")
        shot(page, f"limit-pause-panel-try-again-{size}.png", "#continuation")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["routes"][0].startswith(
        "GLM Coding Plan: Unavailable, usage limit, and Z.ai did not say when it resets")
    assert got["tryAgain"] and got["tryAgain"]["disabled"] is False and got["tryAgain"]["text"] == "Try again"
    assert "nothing is sent now" in got["tryAgain"]["hint"] and "three refused tries" in got["tryAgain"]["hint"]
    assert got["wait"]["disabled"] is True, "nothing to wait for: the provider gave no time"
    assert got["sideways"] <= 0 and got["doc"] <= 0
    # Three refused tries: the panel says when Try again returns, and offers none.
    rec = accounts.limit_of("glm-coding")
    assert rec["can_retry"] is True
    from harness.subscription import glm_coding

    old = glm_coding.account()["limit"]
    glm_coding.update_account(limit={**old, "attempts": 3, "last_refused_at": time.time() - 30})
    page = open_run(served, tmp_path, run.name, size, "limit-cooling")
    try:
        text = page.js("return document.getElementById('continuation').innerText")
        shot(page, f"limit-pause-panel-cooldown-{size}.png", "#continuation")
        gone = page.js("return !document.getElementById('cont-try-again') || document.getElementById('cont-try-again').disabled")
    finally:
        page.close()
    assert "3 tries in a row were refused" in text and "Try again returns at" in text and gone is True
