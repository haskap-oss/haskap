# tests/ui/test_chat_places_settings_ui.py
# Purpose: Settings, System, Conversations on the real page: how many places for agents a new chat
#   starts with (4) and the most Haskap may use in Full auto (8), one row each
#   (page/chat_places.js, harness.haskap_agents.places): a number is saved as it changes, one out
#   of range is said and not saved, and a chat already started keeps its places while a new one
#   starts with the new number. At 1280 and 390 wide, light and dark, with nothing cut off.
#   Screenshots (HASKAP_TEST_SHOTS, chat-places-settings).
# Used by: pytest browser runs; no model or provider is contacted (the world of
#   tests/ui/test_group_chat_ui.py).

from __future__ import annotations

import pytest

from harness.haskap_agents import places
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import CLAUDE, SIZES, _conv, _open, chat  # noqa: F401
from tests.ui.test_model_picker import _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("chat-places-settings")

ROWS = """
location.hash = '#settings/system';
await until(() => document.getElementById('chat-places-start') && document.getElementById('chat-places-most'), 20000);
await new Promise(r => setTimeout(r, 300));
const rows = ['start', 'most'].map(k => document.getElementById('chat-places-' + k + '-row'));
rows[0].scrollIntoView({block: 'center'});
return {group: rows[0].closest('.card, section').querySelector('h3, h2').innerText,
  rows: rows.map(r => { const i = r.querySelector('input'), b = r.getBoundingClientRect();
    return {value: i.value, name: i.getAttribute('aria-label'), words: r.innerText,
      out: [...r.querySelectorAll('*')].filter(x => { const q = x.getBoundingClientRect(); return q.width > 1 && (q.right > b.right + 1 || q.left < b.left - 1); }).map(x => x.outerHTML.slice(0, 80) + Math.round(x.getBoundingClientRect().left) + ',' + Math.round(b.left))}; }),
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""
SET = """const i = document.getElementById('chat-places-KEY'), s = document.getElementById('chat-places-KEY-status');
i.value = 'N'; i.dispatchEvent(new Event('change', {bubbles: true}));
await until(() => !i.disabled && !/Saving/.test(s.innerText), 10000);
return [i.value, s.innerText]"""


# Returns: The page's code that types ``n`` in the row ``key`` and waits for what it says.
def _set(key, n):
    return SET.replace("KEY", key).replace("N", str(n))


# Both rows, saved as they change; a number out of range is said and not saved.
@pytest.mark.parametrize("width,height", SIZES)
def test_the_rows_save_and_leave_started_chats_alone(chat, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        cid = _open(page, chat)
        got = page.js(ROWS)
        assert [r["value"] for r in got["rows"]] == ["4", "8"], got
        assert [r["name"] for r in got["rows"]] == ["Places for agents in new chats", "Most places in Full auto"], got
        assert not any(r["out"] for r in got["rows"]) and not got["side"], got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            if SHOTS.name:
                page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 300)); return 1")
                page.shot(SHOTS / f"rows-{width}-{scheme}.png")
        _media(page, "light")

        assert page.js(_set("start", 0)) == ["0", "1 to 50."]
        assert places.settings()["start"] == 4
        assert page.js(_set("start", 2)) == ["2", ""]
        assert page.js(_set("most", 12)) == ["12", ""]
        now = places.settings()
        assert (now["start"], now["most"]) == (2, 12)

        assert places.of(_conv(cid).doc) == 4
        chat["ctl"].queue.append([("text", "Hello.")])
        new = page.js("return (await post('/api/agents/planner', {request: 'Hello', connection: '" + CLAUDE + "'})).id")
        assert places.of(_conv(new).doc) == 2
        assert not page.errors, page.errors
    finally:
        page.close()
