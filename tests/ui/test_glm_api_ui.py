# tests/ui/test_glm_api_ui.py
# Purpose: Checks the GLM API (Z.ai, pay per use) in Settings, Models: its line in Connect
#   another, and its Connect pop-up: what it is, what it costs, the spending cap, no web search,
#   the steps naming where keys are made in each region, the note that a GLM Coding Plan key is
#   a different key, the pinned models, both regions (the China platform's prices said when
#   chosen), and a key field that never shows the key; at desktop and phone widths.
# Used by: pytest (scripts/run_tests.py collects it, one browser file at a time).
# The words come from the server (connections.CONNECT, WARNINGS); nothing is sent to Z.ai.

from __future__ import annotations

import pytest

from harness.providers import connections
from tests.journeys.test_ui_journey import CHROME
from tests.providers.test_provider_keys import _call
from tests.support import settings_models, signin

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# The GLM API has its own line in Connect another, beside the GLM Coding Plan's; its pop-up
# says what it is and what it costs, offers both regions, says the China platform's prices
# when China is chosen, and leads with the key field; nothing is wider than the window.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_glm_api_row_and_connect_pop_up(journey, tmp_path, size):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, journey, "/#settings/models")
        page.js("await until(() => document.getElementById('connect-row-glm'), 30000); return 1")
        row = page.js("""const r = document.getElementById('connect-row-glm');
          return {text: r.innerText, plan: !!document.getElementById('connect-row-glm-coding'),
                  wide: r.getBoundingClientRect().right > innerWidth + 1}""")
        assert settings_models.show(page, "glm") == "connect"
        got = page.js("""const m = document.querySelector('.modal');
          const sel = document.getElementById('key-region-glm');
          const note = document.getElementById('key-region-note-glm');
          const before = note ? note.hidden : null;
          sel.value = 'cn'; sel.dispatchEvent(new Event('change', {bubbles: true}));
          return {title: m.querySelector('h3').innerText, text: m.innerText,
                  facts: (m.querySelector('[data-part=facts]') || {}).innerText || '',
                  regions: [...sel.options].map(o => [o.value, o.innerText]),
                  china_note_before: before, china_note_after: note ? note.hidden : null,
                  notes: [...m.querySelectorAll('.connect-note')].map(p => p.innerText),
                  pwd: (document.getElementById('key-glm') || {}).type,
                  wide: document.documentElement.scrollWidth > innerWidth
                        || [...m.querySelectorAll('*')].some(e => e.getBoundingClientRect().right > innerWidth + 1)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    served = {r["id"]: r for r in _call(journey, "GET", "/api/providers")[1]["providers"]}
    glm = served["glm"]
    assert "GLM API" in row["text"] and "key, pay per use" in row["text"], row
    assert row["plan"] and not row["wide"], row
    assert got["title"] == "Connect GLM API"
    assert glm["connect"]["what"] in got["text"]
    assert "Per token, from your account" in got["facts"]
    assert "Billed per token to your Z.ai balance." in got["facts"]
    assert "Web search" in got["facts"] and "None" in got["facts"], got["facts"]
    assert "z.ai/manage-apikey/apikey-list" in got["text"]
    assert "bigmodel.cn/usercenter/proj-mgmt/apikeys" in got["text"]
    assert got["notes"] == glm["connect"]["notes"], got["notes"]
    assert any("GLM Coding Plan key is a different key" in n for n in got["notes"])
    assert got["regions"] == [["global", "International (z.ai)"], ["cn", "China (bigmodel.cn)"]]
    assert (got["china_note_before"], got["china_note_after"]) == (True, False), got
    assert connections.CHINA_PRICES in got["text"]
    assert got["pwd"] == "password" and not got["wide"], got
    assert "ZAI_API_KEY" not in got["text"], "no variable names shown"
    for triangle in ("▶", "▼", "▸", "▾"):
        assert triangle not in got["text"] and triangle not in row["text"]
