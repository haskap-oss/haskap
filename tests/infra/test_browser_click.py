# tests/infra/test_browser_click.py
# Purpose: Checks the page tests' click (tests/support/browser.py Page.click): it presses only an
#   element a person could press (attached, visible, enabled, not moving, not covered), aims again
#   when the page moves under the pointer, confirms that the element received the press, and says
#   which condition failed when it cannot click.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Small local pages (file URLs) in headless Chrome; no Haskap server.

from __future__ import annotations

import pytest

from tests.support.browser import CHROME, Page

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

# Two buttons, one above the other. The first pointer movement over the page puts a 32 px banner
# above them (as a late notice does): the point measured for #go then holds #above.
SHIFT = """<!doctype html><body style="margin:0">
<div id="top"></div>
<button id="above" style="display:block;height:32px;width:200px">Above</button>
<button id="go" style="display:block;height:32px;width:200px">Go</button>
<script>
window.got = [];
for (const id of ['above', 'go']) document.getElementById(id).onclick = () => got.push(id);
addEventListener('mousemove', () => {
  if (document.getElementById('banner')) return;
  const b = document.createElement('div'); b.id = 'banner'; b.style.height = '32px'; b.textContent = 'Demo';
  document.getElementById('top').append(b);
}, true);
</script>"""

# One element for each condition that keeps a click from being made, and a label for a checkbox.
STATES = """<!doctype html><body style="margin:0">
<button id="off" disabled>Off</button>
<button id="hidden" style="visibility:hidden">Hidden</button>
<div style="position:relative"><button id="under">Under</button>
  <div id="cover" style="position:absolute;inset:0;background:#fff8"></div></div>
<label for="cb" id="lab">Agree</label><input type="checkbox" id="cb">
<script>
window.got = [];
for (const id of ['off', 'hidden', 'under']) document.getElementById(id).onclick = () => got.push(id);
</script>"""


# Opens a Page on html saved under tmp_path.
# Returns: the Page.
def _page(tmp_path, html):
    f = tmp_path / "page.html"
    f.write_text(html, encoding="utf-8")
    page = Page(tmp_path / "chrome", 800, 600)
    page.goto(f.as_uri())
    page.js("await until(() => window.got); return 1")
    return page


# The page moves between aiming and pressing: the press that would land on another element is not
# delivered to it, and the click is made again where the element now is.
def test_a_click_follows_an_element_that_moved_after_aiming(tmp_path):
    page = _page(tmp_path, SHIFT)
    try:
        page.click("#go")
        assert page.js("return got") == ["go"]
        assert page.js("return !!document.getElementById('banner')"), "the page moved under the pointer"
    finally:
        page.close()


# A disabled, invisible or covered element is not clicked: the error names the condition (and the
# element in the way); nothing on the page received a click. A label's click still reaches its
# checkbox.
def test_a_click_that_cannot_be_made_says_why(tmp_path):
    page = _page(tmp_path, STATES)
    try:
        for sel, why in (("#off", "it is disabled"), ("#hidden", "it is not visible"),
                         ("#under", "div#cover would receive the click"),
                         ("#missing", "it is not on the page")):
            with pytest.raises(AssertionError) as err:
                page.click(sel, timeout=1)
            assert why in str(err.value) and sel in str(err.value), (sel, str(err.value))
        assert page.js("return got") == []
        page.click("#lab")
        assert page.js("return document.getElementById('cb').checked")
    finally:
        page.close()
