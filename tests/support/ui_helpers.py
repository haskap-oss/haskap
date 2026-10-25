# tests/support/ui_helpers.py
# Purpose: Test seams for the UI server: in-process Task Planner turns, waiting for a turn, Start on the setup page.
# Used by: tests/ui/test_ui.py, tests/journeys/test_ui_journey.py, tests/journeys/test_workflows_page_journey.py,
#   tests/planning/test_planning_requests.py, tests/support/journey_world.py and 2 other test modules.

from __future__ import annotations

import argparse
import contextlib
import io


# Makes the UI take spec turns in this process, through the same cmd_spec_turn the sandboxed child
# runs, so a test's monkeypatches reach the agent loop. The child spawn itself is covered by
# tests/security/test_boundaries.py.
# Returns: state, with run_spec_turn replaced.
def spec_turns_in_process(state):
    from harness import cli
    from harness.ui import server

    # Runs one spec turn for session `sid` in this process.
    # Returns: (exit code, what it wrote to stderr).
    def run(sid: str, **_recorded) -> tuple[int, str]:
        ns = argparse.Namespace(
            session_id=sid, max_turns=server.planner_max_calls(),
            tickets_root=str(state.tickets_root), config=str(state.config_path),
            _config=state.config)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.cmd_spec_turn(ns)
        return code, err.getvalue()

    state.run_spec_turn = run
    return state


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
