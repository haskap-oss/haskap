# tests/ui/test_loading_look_ui.py
# Purpose: Checks in a real Chrome that Haskap shows its own animation wherever it waits: a slow page, a slow
#   pop-up, a slow panel, a line that says it is working, a button that was pressed; that a quick answer shows
#   none of it, that nothing changes size or stays behind when the wait ends, and that reduced motion stills it.
#   That no other place in the source shows bare words is tests/ui/test_loading_look.py's.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The server is the test's own; "slow" is the page's own fetch held back. HASKAP_TEST_SHOTS names a directory for
# screenshots (its "loading" folder).
"""The shared loading look, seen in a real browser."""

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import CHROME, media, pw, start, world  # noqa: F401 - the fixtures

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("loading")

# Holds back every answer of the server for window.__ms from now on.
SLOW = """if (!window.__real) { window.__real = window.fetch; window.fetch = async (u, o) => {
    if (String(u).includes('/api/') && window.__ms) await new Promise(r => setTimeout(r, window.__ms));
    return window.__real(u, o); }; } window.__ms = 0; return 1"""
# The loaders inside element SEL that can be seen now: how many, and their words.
SEEN = """const box = document.querySelector('%s'); if (!box) return null;
  const seen = e => { let o = 1; for (let x = e; x; x = x.parentElement) o *= Number(getComputedStyle(x).opacity); return o > .05 && e.getBoundingClientRect().height > 0; };
  return [...box.querySelectorAll('.ui-logo-loader,.ui-working')].filter(seen).map(e => e.innerText.replace(/\\s+/g, ' ').trim())"""


# A signed-in page on Help, which waits for nothing.
@pytest.fixture
def slow(pw, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        signin.open_signed_in(page, pw, "/#help")
        page.js("await until(() => document.querySelector('#thread').childElementCount, 30000); return 1", timeout=60)
        page.js(SLOW)
        yield page
    finally:
        page.close()


# Does ``go`` with the server held back ``ms``, and looks at ``box`` ``at`` ms later. Returns: the loaders seen.
def waiting(page, go: str, box: str, *, ms: int = 1500, at: int = 700):
    page.js(f"window.__ms = {ms}; {go}; await new Promise(r => setTimeout(r, {at})); return 1")
    return page.js(SEEN % box)


# Waits until ``done`` (JavaScript) holds and says which loaders are still in ``box``.
def after(page, done: str, box: str):
    page.js(f"window.__ms = 0; await until(() => {done}, 30000); await new Promise(r => setTimeout(r, 200)); return 1", timeout=60)
    return page.js(SEEN % box)


# Pages that read before they draw: the loader until then, nothing of it after.
def test_slow_pages_show_the_loader(pw, slow):  # noqa: F811
    cid = start(pw)
    for go, done in (("open('catalog')", "document.querySelector('.cat-card')"),
                     ("open('planner')", "document.querySelector('[data-part=new-planner-form]')"),
                     (f"open('planner', '{cid}')", "document.querySelector('#plan-card')"),
                     ("open('settings', 'system', 'trash')", "document.querySelector('[data-part=trash]')")):
        assert waiting(slow, go, "#thread") == ["Loading..."], go
        assert after(slow, done, "#thread") == [], go


# A pop-up opens at once with the loader in it; the help chat and the Workspace panel do as well.
def test_slow_popups_and_panels_show_the_loader(pw, slow):  # noqa: F811
    cid = start(pw)
    assert waiting(slow, "openGithub()", ".modal.github") == ["Loading..."]
    if SHOTS.name:
        for scheme in ("light", "dark"):
            media(slow, scheme)
            slow.shot(SHOTS / f"popup-{scheme}.png")
        media(slow)
    # Pressed again meanwhile: still one.
    assert slow.js("openGithub(); return document.querySelectorAll('.modal.github').length") == 1
    slow.js("await until(() => document.querySelector('.modal.github [data-part=github-account]'), 30000);"
            " document.querySelector('.modal.github').remove(); return 1", timeout=60)
    assert waiting(slow, "helpChatToggle(true)", "#help-chat") == ["Loading..."]
    assert after(slow, "document.querySelector('.help-chat-try')", "#help-chat") == []
    slow.js(f"helpChatToggle(false); open('planner', '{cid}'); await until(() => document.querySelector('#plan-card'), 30000); return 1", timeout=60)
    assert waiting(slow, "wsOpen('deliverables')", "[data-part=ws-own]") == ["Loading..."]
    assert after(slow, "document.querySelector('[data-part=ws-facts]').textContent", "[data-part=ws-own]") == []


# What comes quickly flashes no loader.
def test_a_quick_answer_shows_no_loader(slow):
    assert waiting(slow, "open('catalog')", "#thread", ms=1, at=100) in ([], None)


# A line says its wait with the arcs before words whose dots step, turns on while its words change, is as high
# as plain words, and the next plain words take its place.
def test_a_status_line(slow):
    got = slow.js("""const p = document.createElement('p'); p.id = 'line'; p.style.margin = 0; document.querySelector('#thread').prepend(p);
      p.textContent = 'Saved.'; const plain = p.offsetHeight, out = {plain};
      uiSay(p, T('Saving…')); out.said = p.innerText.trim(); out.arcs = p.querySelectorAll('.ui-arc').length; out.high = p.offsetHeight;
      const arcs = p.querySelector('.ui-twin-mini'); uiSay(p, T('Checking…')); out.same = p.querySelector('.ui-twin-mini') === arcs; out.next = p.innerText.trim();
      p.textContent = 'Saved.'; out.left = p.querySelectorAll('.ui-arc').length; uiSay(p, 'Not saved.'); out.end = p.innerHTML; p.remove(); return out""")
    assert got["said"] == "Saving..." and got["next"] == "Checking..." and got["arcs"] == 2 and got["same"], got
    assert got["high"] == got["plain"] and got["left"] == 0 and got["end"] == "Not saved.", got


# A pressed button that waits for the server turns the arcs where its words are, keeps its size and its name,
# and has its words back; a quick answer, or a line beside it that says the wait, leaves it alone.
def test_a_pressed_button(slow):
    got = slow.js("""const row = document.createElement('div'), b = document.createElement('button'), out = {};
      const size = () => [b.offsetWidth, b.offsetHeight].join('x'), wait = ms => new Promise(r => setTimeout(r, ms));
      b.textContent = 'Keep it'; b.className = 'primary'; row.id = 'press'; row.append(b); document.querySelector('#thread').prepend(row);
      b.onclick = async () => { b.disabled = true; await post('/api/agents/seen', {}).catch(() => {}); b.disabled = false; };
      out.was = size(); window.__ms = 900; b.click(); await wait(80); out.early = b.querySelectorAll('.ui-arc').length;
      await wait(420); out.arcs = b.querySelectorAll('.ui-arc').length; out.during = size(); out.name = b.querySelector('.sr-only').textContent;
      return out""")
    if SHOTS.name:
        slow.shot(SHOTS / "button-light.png")
    got |= slow.js("""const b = document.querySelector('#press button'), out = {}; await until(() => !b.disabled, 20000); out.html = b.innerHTML;
      window.__ms = 0; b.click(); await until(() => !b.disabled, 20000); out.quick = b.innerHTML;
      const line = document.createElement('span'); uiSay(line, T('Saving…')); b.parentElement.append(line); window.__ms = 700; b.click();
      await new Promise(r => setTimeout(r, 400)); out.beside = b.innerHTML; return out""")
    assert got["early"] == 0 and got["arcs"] == 2 and got["during"] == got["was"] and got["name"] == "Keep it", got
    assert got["html"] == got["quick"] == got["beside"] == "Keep it", got


# Reduced motion: the arcs and the dots stand still, all of them in sight.
def test_reduced_motion_stills_it(slow):
    media(slow, still=True)
    got = slow.js("""const box = document.createElement('div'); document.querySelector('#thread').prepend(box); const line = document.createElement('p'), b = document.createElement('button');
      b.textContent = 'Go'; box.append(uiLogoLoader(), line, b); uiSay(line, T('Saving…')); uiButtonWait(b, 'Go');
      const out = [...box.querySelectorAll('.ui-arc,.ui-dot')].map(e => [getComputedStyle(e).animationName, e.className.includes('dot') ? getComputedStyle(e).opacity : '1']);
      box.remove(); return out""")
    assert len(got) == 12 and all(name == "none" and seen == "1" for name, seen in got), got
