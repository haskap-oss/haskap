# tests/ui/test_qwen_ui.py
# Purpose: Checks the Qwen API's Connect pop-up in Settings, Models: what it is, what it costs,
#   what it bills past the free quota, both regions to choose from, the steps naming each
#   region's console, and a key field that never shows the key; at desktop and phone widths.
# Used by: pytest (scripts/run_tests.py collects it, one browser file at a time).
# The words come from the server (connections.CONNECT, WARNINGS); nothing is sent to Alibaba.

from __future__ import annotations

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.providers.test_provider_keys import _call
from tests.support import settings_models, signin

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# The pop-up says what the Qwen API is and what it costs, offers both regions, and leads with
# the key field; nothing in it is wider than the window.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_qwen_api_connect_pop_up(journey, tmp_path, size):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, journey, "/#settings/models")
        assert settings_models.show(page, "qwen") == "connect"
        got = page.js("""const m = document.querySelector('.modal');
          const sel = m.querySelector('select');
          return {title: m.querySelector('h3').innerText, text: m.innerText,
                  regions: sel ? [...sel.options].map(o => o.value) : [],
                  pwd: (document.getElementById('key-qwen') || {}).type,
                  wide: document.documentElement.scrollWidth > innerWidth}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    served = {r["id"]: r for r in _call(journey, "GET", "/api/providers")[1]["providers"]}
    assert got["title"] == "Connect Qwen API"
    assert served["qwen"]["connect"]["what"] in got["text"]
    assert "Per token, from your account" in got["text"]
    assert served["qwen"]["warning"] in got["text"] and "free quota" in got["text"]
    assert "modelstudio.console.alibabacloud.com" in got["text"]
    assert "bailian.console.aliyun.com" in got["text"]
    assert got["regions"] == ["global", "cn"], got
    assert got["pwd"] == "password" and not got["wide"], got
    assert "DASHSCOPE_API_KEY" not in got["text"], "no variable names shown"
