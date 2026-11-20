# tests/support/settings_models.py
# Purpose: Reaching one connection in Settings, Models as a person does: a connected one is a
#   row in Connected, opened with its chevron; one not connected is a line in Connect another,
#   whose Connect opens its pop-up. Either way its section (id route-<id>) is then on the page,
#   shown.
# Used by: tests/providers (test_provider_cards_ui and the tests that import it,
#   test_connection_switch_ui, test_availability_words, test_no_acknowledgement),
#   tests/subscriptions (*_signin_ui), tests/ui (test_glm_ui, test_search_strict_ui,
#   test_compact_pages_ui), tests/troubleshooting/test_troubleshooting_explain.py.

from __future__ import annotations

import json

# The page script (one string, run in page.js) that shows connection `route`: opens its row, or
# its Connect pop-up, and waits until its section is shown. Returns: "connected" or "connect".
SHOW = """const want = {route};
  const id = 'route-' + want;
  await until(() => document.getElementById(id) || document.getElementById('connect-' + want), 30000);
  const row = document.getElementById('connect-' + want);
  if (row && !document.querySelector('.modal #' + CSS.escape(id))) {{
    row.click(); await until(() => document.querySelector('.modal #' + CSS.escape(id)), 15000);
    return 'connect';
  }}
  const t = document.querySelector('#' + CSS.escape(id) + ' .set-fold-toggle');
  if (t && t.getAttribute('aria-expanded') === 'false') t.click();
  return document.querySelector('.modal #' + CSS.escape(id)) ? 'connect' : 'connected';"""


# Shows connection `route` (see SHOW) and returns where it is: "connected" or "connect".
def show(page, route: str) -> str:
    return page.js(SHOW.format(route=json.dumps(route)), timeout=60)


# Opens every connected row (their details shown), and returns their ids.
def open_all(page) -> list:
    return page.js("""const ts = [...document.querySelectorAll('#provider-cards .set-fold-toggle')];
      for (const t of ts) if (t.getAttribute('aria-expanded') === 'false') t.click();
      return ts.map(t => t.closest('[data-part=provider-route]').id)""")


# Closes the open pop-up (Escape), if any.
def close_pop(page) -> None:
    page.js("""const m = document.querySelector('.modal'); if (!m) return 1;
      m.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
      await until(() => !document.querySelector('.modal'), 5000); return 1""")
