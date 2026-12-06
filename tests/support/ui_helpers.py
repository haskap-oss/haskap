# tests/support/ui_helpers.py
# Purpose: Test seams for the UI server: Start on the setup page.
# Used by: tests/support/journey_world.py.

from __future__ import annotations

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
