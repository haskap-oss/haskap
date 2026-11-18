# tests/providers/test_limit_retry_ui.py
# Purpose: Checks a usage limit with no reset time, and Try again, through the
#   real page at desktop and phone widths.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server and the Kimi Code CLI's stand-in are the product; only the providers are
# stand-ins. What a person meets: a failed turn offers Try again in its own box; each refusal
# is counted; after three the box says when Try again returns and offers no button.
# (The card, picker and composer following a limit through an earlier Task Planner turn went
# with those turns, M13 S5.)
# HASKAP_TEST_SHOTS names a directory for screenshots of each state. Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import time

import pytest

from harness.providers import accounts
from harness.runtime import confine, sandbox
from tests.planning.test_task_planner_plans_ui import (
    composer,
    open_page,
    send_message,
)
from tests.support.browser import CHROME
from tests.support.limit_world import asked, kimi_key_plan
from tests.support.planner_world import (
    OPENING,
    plan_ui_factory,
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
# Provides plan_ui_factory's Task Planner UI worlds with one more: Kimi Code
# reached with its membership key ("kimi-code:key"). Function scope.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support import planner_world

    # Kimi Code reached with its membership key is one more world of the Task Planner's turns.
    monkeypatch.setitem(planner_world.PLANS, "kimi-code:key", kimi_key_plan())
    yield from plan_ui_factory(tmp_path, monkeypatch)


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


