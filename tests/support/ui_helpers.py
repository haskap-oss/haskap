# tests/support/ui_helpers.py
# Purpose: Test seams for the UI server: waiting for a turn, Start on the setup page.
# Used by: tests/ui/test_ui.py, tests/journeys/test_ui_journey.py, tests/journeys/test_workflows_page_journey.py,
#   tests/planning/test_planning_requests.py, tests/support/journey_world.py and 2 other test modules.

from __future__ import annotations


# POSTs to a conversation endpoint and, when that started an agent turn, waits for it the way the
# page does (reading the conversation until the turn is no longer running, and here also until its
# record is finished) and returns what the page would then show. An answer that started nothing
# (an error, a duplicate) is returned as it came.
# Errors: AssertionError when the turn does not settle within `timeout`.
def settle(post_json, get_json, url: str, body: dict, *, timeout: float = 60.0) -> dict:
    import time

    out = post_json(url, body)
    sid = out.get("session_id")
    deadline = time.monotonic() + timeout
    # Until the turn's process has finished its record too: a test reads the
    # run's whole log, which the page does not need to wait for.
    while sid and (out.get("in_flight") or (out.get("turn") or {}).get("finishing")):
        if time.monotonic() > deadline:
            raise AssertionError(f"the turn on {sid} did not settle in {timeout}s")
        time.sleep(0.05)
        out = get_json(url.split("/api/")[0] + f"/api/session/{sid}")
    return out


# The run's API spending limit, as a person sets it on a setup page whose team
# includes a paid API route (the amount is the approval: there is no box to
# tick); a team on subscriptions alone shows no such field. Used in a page.js
# body, before more JS.
SET_LIMIT = ("{ const lim = document.getElementById('wf-allowance');"
             " if (lim && !lim.value) { lim.value = '5'; lim.dispatchEvent(new Event('input'));"
             " lim.dispatchEvent(new Event('change'));"
             " await until(() => !document.getElementById('start-blocked').innerText.includes('Set the API spending limit')"
             " && document.querySelector('[data-part=team-list]:not([aria-busy=true])')); } }")
# Start, as a person does it: the limit first when the page asks for one.
START = (SET_LIMIT + " await until(() => !document.getElementById('start').disabled);"
         " document.getElementById('start').click();")
