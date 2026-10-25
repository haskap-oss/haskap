# tests/ui/test_execution_limits_ui.py
# Purpose: Checks the limits on Settings > Execution in Chrome: the task token usage
#   limit, how each connection holds limits, and refused values named by their field.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The token card has the task token usage limit alone (no per-request context or output
# number), shows its default, and saves or refuses a value in place beside the request
# settings, which a save keeps.
# It shows how each connection holds the request and token limits (hard or best effort)
# and how usage is known.
# Every refused value is named by its field and the value tried, on the request card
# too.
# The connections are simulated (the world fixture of tests/ui/test_stack_ui.py).
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import time

import pytest

from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_stack_ui import (
    _page,
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("execution-limits-ui")
CARD = "[data-part=token-limits]"


# Scrolls the card into view and takes a screenshot when HASKAP_TEST_SHOTS is set.
# Returns: the number of field errors shown on the card.
def _shot_card(page, card: str, name: str) -> int:
    page.js(f"document.querySelector('{card}').scrollIntoView(); return 1")
    time.sleep(0.3)
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / f"{name}-standin.png")
    return page.js(f"return document.querySelectorAll('{card} .field-error').length")
REQ = "[data-part=request-ceiling]"


# Sets `value` in `field` as a person does (input when typed, then change) and waits for
# the card's status line to change.
# Returns: {said, value, beside, errors}: the status line, the field's value, the error
# beside the field, and the card's error count.
def _enter(page, card: str, field: str, value: str, typed: bool = False) -> dict:
    page.js(f"""const n = document.getElementById('{field}');
      const before = document.querySelector('{card} [role=status]').innerText;
      n.value = '{value}'; {"n.dispatchEvent(new Event('input'));" if typed else ""}
      n.dispatchEvent(new Event('change'));
      await until(() => document.querySelector('{card} [role=status]').innerText !== before, 10000);
      return 1""", timeout=30)
    return page.js(f"return {{said: document.querySelector('{card} [role=status]').innerText,"
                   f" value: document.getElementById('{field}').value,"
                   f" beside: (document.getElementById('{field}-error') || {{}}).innerText || '',"
                   f" errors: [...document.querySelectorAll('{card} .field-error')].length}}")


# The task token limit shows its default, saves a valid value, refuses an invalid one by
# field and value while keeping the saved one, and the request card does the same; the
# connection table says how each holds its limits.
# Desktop and phone sizes; the request settings file is removed afterwards.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_settings_execution_holds_the_task_limit_and_says_how_each_connection_keeps_it(
        world, tmp_path, size):  # noqa: F811
    from harness.runtime import request_settings as rs
    from harness.runtime import token_settings as ts

    assert rs.save({"ceiling": 700})["ok"]
    page = _page(world, tmp_path, size, "/#settings/execution")
    try:
        page.js("await until(() => document.getElementById('token-task-limit'), 30000); return 1",
                timeout=60)
        shown = page.js(f"""const rows = [...document.querySelectorAll('{CARD} [data-part=token-routes] tr')]
            .map(r => [...r.children].map(c => c.innerText));
          return {{value: document.getElementById('token-task-limit').value,
                  inputs: [...document.querySelectorAll('{CARD} input')].map(i => i.id),
                  range: document.getElementById('token-task-limit-range').innerText,
                  rows, text: document.querySelector('{CARD}').innerText,
                  W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}}""")
        # A valid value saves, typed with separators or without, and is
        # shown with them; no error anywhere on the card.
        valid = _enter(page, CARD, "token-task-limit", "9,000,000", typed=True)
        clean = _shot_card(page, CARD, f"settings-task-limit-saved-{size}")
        # An invalid one: refused, named by its field and the value tried, the
        # saved one kept (and said so), and gone once the field changes again.
        refused = _enter(page, CARD, "token-task-limit", "50", typed=True)
        _shot_card(page, CARD, f"settings-task-limit-refused-{size}")
        page.js("document.getElementById('token-task-limit').dispatchEvent(new Event('input')); return 1")
        cleared = page.js(f"return document.querySelectorAll('{CARD} .field-error').length")
        again = _enter(page, CARD, "token-task-limit", "10000000", typed=True)
        req_valid = _enter(page, REQ, "request-ceiling", "800", typed=True)
        req_refused = _enter(page, REQ, "request-ceiling", "5", typed=True)
        _shot_card(page, REQ, f"settings-requests-refused-{size}")
        page.js("document.getElementById('request-ceiling').dispatchEvent(new Event('input')); return 1")
        req_cleared = page.js(f"return document.querySelectorAll('{REQ} .field-error').length")
        assert page.errors == [], page.errors
        after, requests = ts.current(), rs.current()
    finally:
        page.close()
        rs._path().unlink(missing_ok=True)
    assert shown["value"] == f"{ts.TASK_DEFAULT:,}" and shown["inputs"] == ["token-task-limit"], shown
    assert shown["scroll"] <= shown["W"], shown
    assert shown["range"] == "Input tokens, from 500,000 to 200,000,000."
    head, *rows = shown["rows"]
    assert head == ["Connection", "Requests", "Task tokens", "Usage"]
    by = {r[0]: r[1:] for r in rows}
    assert by["API keys"] == ["Hard limit", "Hard limit", "reported, estimated, unknown"], by
    assert by["ChatGPT (Codex)"] == ["Best effort", "Best effort", "reported, unknown"], by
    assert by["Claude Code"] == ["Hard limit", "Best effort", "reported, unknown"], by
    assert "never limits a model’s context" in shown["text"]
    assert shown["text"].startswith("Token usage\nTask token usage limit\n")
    assert "counts as unknown, never as 0" in shown["text"]
    assert valid == {"said": "Saved: a task’s requests (a run and its resumes) may carry "
                             "9,000,000 input tokens together.", "value": "9,000,000",
                     "beside": "", "errors": 0}, valid
    assert clean == 0, "no error shown beside a valid saved value"
    assert after.task_limit == 10_000_000 and requests.ceiling == 800
    assert refused == {"said": "Task token usage limit: 50 not saved. It must be a whole number "
                               "from 500,000 to 200,000,000. The saved 9,000,000 is kept.",
                       "value": "9,000,000",
                       "beside": "50 was not saved: it must be a whole number from 500,000 to "
                                 "200,000,000. 9,000,000 is kept.",
                       "errors": 1}, refused
    assert cleared == 0, "the error goes once the field is changed again"
    assert again["errors"] == 0 and again["said"].startswith("Saved:"), again
    assert again["value"] == f"{after.task_limit:,}", again
    assert req_valid["errors"] == 0 and req_valid["said"] == (
        "Saved: no run can be given more than 800 model requests."), req_valid
    assert req_refused == {"said": "Most a run can be given: 5 not saved. It must be a whole "
                                   "number from 10 to 10,000. The saved 800 is kept.",
                           "value": "800",
                           "beside": "5 was not saved: it must be a whole number from 10 to "
                                     "10,000. 800 is kept.",
                           "errors": 1}, req_refused
    assert req_cleared == 0, "the request card's error goes once the field changes too"
