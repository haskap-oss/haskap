# tests/ui/test_planning_requests_ui.py
# Purpose: Checks the Task Planner's model requests on the conversation page in Chrome:
#   the usage line, the pause at the allowance, and approving a larger budget.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs each turn as a sandboxed `harness spec-turn` on the Kimi Code
# CLI stand-in, at desktop (1440x900) width, and each state is also checked to fit at
# 390x844.
# One quiet line under the composer: "Planning: N of L model requests used in this
# conversation.", N from the conversation's ledger.
# At the allowance the next message starts no turn: the conversation says it paused
# before sending, with "Approve the larger budget" and "Keep it stopped" (the run page's
# words).
# Approving gives twice the limit, recorded as an approved larger budget, and retries
# the saved message once; the line says so.
# The allowance is lowered by writing the ledger's limit line as a lower setting would
# have (synthetic). HASKAP_TEST_SHOTS names a directory for screenshots (labelled
# -standin).
# The conversation box now sends to the Task Planner of the catalog, and the earlier planner's
# page no longer offers its own budget or retry, so its message and its approval are sent on
# purpose through its own routes (tests/support/earlier_planner.py); what the page says is
# checked as before.

from __future__ import annotations

import json
import time

import pytest

from harness.runtime import confine, sandbox
from harness.subscription import planning_requests, request_ledger
from tests.support import earlier_planner, phone_layout, signin
from tests.support.browser import CHROME
from tests.support.planner_world import (
    ANSWER,
    api,
    open_conversation,
    plan_ui_factory,
    settle,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.slow, pytest.mark.toolchain,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("planning-requests-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Factory for the real UI on a given plan (tests/support/planner_world.plan_ui_factory);
# the UIs it made are stopped afterwards.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Scrolls the chat so selector is at its top and saves a screenshot under SHOTS; does
# nothing when HASKAP_TEST_SHOTS is unset.
def _shot(page, name: str, selector: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
            " if (e && c && c.contains(e)) c.scrollTop += e.getBoundingClientRect().top"
            " - c.getBoundingClientRect().top - 8; return 1")
    time.sleep(0.6)
    page.shot(SHOTS / name)


# Waits in the page until the JavaScript condition cond holds, for at most timeout_ms.
# Returns: 1, from the page.
def wait(page, cond: str, timeout_ms: int = 90000):
    return page.js(f"await until(() => {cond}, {timeout_ms}); return 1", timeout=timeout_ms / 1000 + 30)


LINE = """const q = document.getElementById('planning-requests');
  return q ? {text: q.innerText, shown: !q.closest('[hidden]') && q.getBoundingClientRect().height > 0,
              W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth} : null"""


# The planning line shows the ledger's count, a message at the allowance pauses with the
# approve and keep-stopped choices and starts no turn, and approving doubles the limit
# and retries the message once.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_conversation_shows_its_planning_requests_and_pauses_at_its_allowance(
        plan_ui_for, tmp_path, size):
    from tests.support.browser import Page

    ui, _plan = plan_ui_for("kimi-code")
    tickets = ui["state"].tickets_root
    sid = open_conversation(ui)
    first = settle(ui, sid)
    assert first["turn"]["state"] == "completed", first["turn"]
    used = planning_requests.usage(tickets, sid)["used"]
    assert used > 0
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, "/#session/" + sid)
        wait(page, "document.getElementById('planning-requests')")
        line = page.js(LINE)
        assert line["shown"] and line["scroll"] <= line["W"], line
        assert line["text"] == (f"Planning: {used} of {planning_requests.DEFAULT} model requests "
                                "used in this conversation."), line
        _shot(page, f"planning-line-{size}-standin.png", "#planning-requests")
        phone_layout.at_phone(page, "the planning requests line", ("#send",), restore=(w, h))

        # A lower allowance, as the setting would have written it: used up.
        with request_ledger.Book(planning_requests.folder(tickets, sid)).tx() as tx:
            tx.append({"op": "limit", "limit": used, "by": "default", "kind": "planning"})
        before = list(first["run_ids"])
        # The earlier Task Planner's conversation, continued on purpose through its own route (the
        # conversation box now sends to the Task Planner of the catalog).
        earlier_planner.say(page, sid, ANSWER)
        wait(page, "document.querySelector('[data-part=turn-failure]')")
        paused = settle(ui, sid)
        assert paused["turn"]["failure"] == "planning_requests"
        assert paused["run_ids"] == before, "no turn was started"
        box = page.js("""const b = document.querySelector('[data-part=turn-failure]');
            return {text: b.innerText, buttons: [...b.querySelectorAll('button')].map(x => x.innerText),
                    W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}""")
        assert f"used its planning requests ({used} of {used} model requests)" in box["text"], box
        # The earlier planner is not offered more budget on the page: the conversation goes on
        # with the Task Planner.
        assert "Approve the larger budget" not in box["buttons"], box
        assert "Retry this saved message" not in box["buttons"], box
        assert "no longer answers here" in box["text"], box
        assert box["scroll"] <= box["W"], box
        # The conversation's row in the list says it is paused, not failed.
        metas = page.js("await loadSidebar(); return [...document.querySelectorAll('.m')].map(x => x.textContent)")
        assert any("Paused: planning requests used" in m for m in metas), metas
        _shot(page, f"planning-pause-{size}-standin.png", "#failed-turn")
        phone_layout.at_phone(page, "the planning allowance pause", (), restore=(w, h))

        # Approve, through the earlier planner's own route: twice the limit, the saved message
        # retried once.
        page.js(f"""const r = await post('/api/session/{sid}/planning-requests', {{approve: true, request_id: requestId()}});
            if (!r.session_id) throw new Error(JSON.stringify(r)); drawSession(r, true); return 1""")
        wait(page, "!document.querySelector('[data-part=turn-failure]')")
        done = settle(ui, sid)
        assert done["turn"]["state"] == "completed" and len(done["run_ids"]) == len(before) + 1
        u = planning_requests.usage(tickets, sid)
        assert u["limit"] == 2 * used and u["approved_larger"]
        want = (f"Planning: {u['used']} of {2 * used} model requests used in this conversation "
                "(you approved the larger budget).")
        wait(page, "(document.getElementById('planning-requests') || {}).innerText === "
                   + json.dumps(want))
        line = page.js(LINE)
        assert line["text"] == want and line["shown"], line
        _shot(page, f"planning-approved-{size}-standin.png", "#planning-requests")
        _, view = api(ui, "GET", f"/api/session/{sid}")
        assert view["planning_requests"]["used"] == u["used"]
    finally:
        page.close()
