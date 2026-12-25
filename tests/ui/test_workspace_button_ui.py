# tests/ui/test_workspace_button_ui.py
# Purpose: Checks the Workspace button in the page's top bar in a real Chrome (page/workspace_panel.js
#   wsHeader, wsSay): there from the moment a conversation with Haskap opens, the empty one too, and
#   however far it is scrolled; one element whose words change in place (no count, working, N files
#   with the count tinted briefly when it goes up), never made anew by a refresh and keeping the
#   keyboard focus across them; it follows the conversation when the person switches and goes away on
#   every other page; pressed while its panel is open beside the chat, Escape and Close giving the
#   focus back; at phone width an icon with the count, a whole accessible name and a 44px target, the
#   header never wider than the page; light, dark and a theme of the person's own.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py); nothing reaches a
# provider. HASKAP_TEST_SHOTS names a directory for screenshots (its "workspace-button" folder).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import LONG, OWN, media, pw  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("workspace-button")
BUTTON = """const b = document.querySelector('[data-part=ws-open]'); if (!b) return null;
  const r = b.getBoundingClientRect(), count = b.querySelector('[data-part=ws-count]'), hdr = document.querySelector('.main > .hdr').getBoundingClientRect();
  return {text: b.innerText.replace(/\\s+/g, ' ').trim(), name: b.getAttribute('aria-label'), pressed: b.getAttribute('aria-pressed'), live: !!b.querySelector('[data-part=ws-working] [data-part=working-arcs]'),
    up: count.dataset.up || '', count: count.hidden ? '' : count.innerText.trim(), home: b.parentNode.id, n: document.querySelectorAll('[data-part=ws-open]').length,
    same: !window.__ws || window.__ws === b, focus: document.activeElement === b, w: r.width, h: r.height, hdrH: hdr.height, hdrW: hdr.width,
    hit: b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)), sw: document.documentElement.scrollWidth, iw: innerWidth}"""


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Says text in conversation cid.
def say(page, cid: str, text: str) -> None:
    page.js(f"const r = await post('/api/agents/c/{cid}/say', {{text: '{text}'}});"
            " if (!r.accepted) throw new Error(JSON.stringify(r)); npRefresh(); return 1")


# From an empty conversation, through working and files, scrolled, refreshed, on another conversation
# and on another page.
def test_the_button_is_in_the_top_bar_from_the_start_and_changes_in_place(pw, tmp_path):  # noqa: F811
    from harness.haskap_agents import planner

    cid = planner.create_for_call(planner_standin.CONNECTION).id
    other = planner.start("Another one", planner_standin.CONNECTION)["id"]
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        signin.open_signed_in(page, pw, f"/#planner/{cid}")
        page.js("await until(() => document.querySelector('[data-part=ws-open]') && agentViews.get(view.id), 30000); return 1")
        empty = page.js(BUTTON)
        shot(page, "empty-desktop-light.png")
        # An empty panel says there is nothing yet, on each tab (no run: no Workflow).
        page.click("[data-part=ws-open]")
        page.js("await until(() => document.querySelector('[data-part=ws-side] .ws-facts'), 5000); await new Promise(r => setTimeout(r, 400)); return 1")
        opened = page.js(BUTTON)
        said = page.js("""const out = {}; for (const t of ['activity', 'deliverables', 'changes']) {
            document.querySelector(`[data-part=ws-tab][data-tab=${t}]`).click();
            await until(() => (document.querySelector(`[data-part=ws-${t}] .ws-facts`) || {}).innerText, 5000);
            out[t] = document.querySelector(`[data-part=ws-${t}] .ws-facts`).innerText; } return out""")
        shot(page, "panel-empty-desktop-light.png")
        page.press("Escape")
        page.js("document.querySelector('[data-part=ws-close]') && document.querySelector('[data-part=ws-close]').focus(); return 1")
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=ws-side]'), 5000); return 1")
        closed = page.js("window.__ws = document.querySelector('[data-part=ws-open]');" + BUTTON)
        # Haskap works: the same element, the focus kept, the words changed in place.
        pw["standin"].queue.append([("wait", "go"),
                                    ("call", "workspace_write", {"path": "notes.md", "text": "hello"}),
                                    ("wait", "more"),
                                    ("call", "workspace_write", {"path": "two.md", "text": "hello"}),
                                    ("text", "Done.\n\n" + LONG * 4)])
        say(page, cid, "Make me some notes")
        page.js("await until(() => document.querySelector('[data-part=ws-working]'), 10000); return 1")
        working = page.js("window.__spin = document.querySelector('[data-part=ws-working]').firstChild;" + BUTTON)
        shot(page, "working-desktop-light.png")
        pw["standin"].gate("go").set()
        page.js("await until(() => document.querySelector('[data-part=ws-count]').innerText.trim() === '1 file', 20000); return 1")
        one = page.js(BUTTON)
        shot(page, "count-up-desktop-light.png")
        spun = page.js("return window.__spin.isConnected && window.__spin === document.querySelector('[data-part=ws-working]').firstChild")
        page.js("await until(() => !document.querySelector('[data-part=ws-count]').dataset.up, 5000); return 1")
        pw["standin"].gate("more").set()
        page.js("await until(() => document.querySelector('[data-part=ws-count]').innerText.trim() === '2 files' && !document.querySelector('[data-part=ws-working]'), 20000);"
                " await until(() => !document.querySelector('[data-part=ws-count]').dataset.up, 5000); return 1")
        done = page.js(BUTTON)
        # However far it is scrolled.
        page.js("const c = document.getElementById('chat'); c.scrollTop = c.scrollHeight; return 1")
        scrolled = page.js(BUTTON)
        far = page.js("return document.getElementById('chat').scrollTop")
        shot(page, "scrolled-desktop-light.png")
        page.click("[data-part=ws-open]")
        page.js("await until(() => document.querySelector('[data-part=ws-side]'), 5000); return 1")
        beside = page.js(BUTTON)
        shot(page, "panel-desktop-light.png")
        # Pressed again: it closes.
        page.click("[data-part=ws-open]")
        shut = page.js(BUTTON)
        # Another conversation: the button is that one's, its panel too.
        page.js(f"location.hash = '#planner/{other}'; await until(() => view.id === '{other}' && document.querySelector('[data-part=np-messages]'), 10000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        followed = page.js(BUTTON)
        page.js("document.querySelector('[data-part=ws-open]').click(); return 1")
        whose = page.js("return wsPanel && wsNow.cid")
        page.js(f"location.hash = '#planner/{cid}'; await until(() => view.id === '{cid}' && document.querySelector('[data-part=ws-count]').innerText.trim() === '2 files', 10000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        back = page.js("return [!!document.querySelector('[data-part=ws-side]')]")
        again = page.js(BUTTON)
        gone = page.js("""const out = []; for (const h of ['#settings', '#catalog', '#library', '#help', '']) { location.hash = h;
            await new Promise(r => setTimeout(r, 500)); out.push(document.querySelectorAll('[data-part=ws-open]').length); } return out""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert empty["text"] == empty["name"] == "Workspace" and empty["home"] == "hdrright" and empty["n"] == 1, empty
    assert empty["pressed"] == "false" and empty["hit"] and not empty["live"], empty
    assert opened["pressed"] == "true" and opened["hit"], opened
    assert all("Nothing" in x or "No command yet" in x for x in said.values()), said
    assert closed["pressed"] == "false" and closed["focus"], closed
    assert working["text"] == "Workspace working" and working["name"] == "Workspace, working" and working["live"], working
    assert one["text"] == "Workspace working 1 file" and one["up"] == "true" and spun, (one, spun)
    assert done["text"] == "Workspace 2 files" and done["name"] == "Workspace, 2 files" and not done["live"] and not done["up"], done
    for got in (working, one, done):
        assert got["same"] and got["focus"] and got["n"] == 1, got
    assert far > 100 and scrolled["hit"] and scrolled["same"], (far, scrolled)
    assert beside["pressed"] == "true" and beside["hit"] and beside["same"], beside
    assert shut["pressed"] == "false" and shut["focus"], shut
    assert followed["text"] == "Workspace" and followed["same"] and whose == other, (followed, whose)
    assert back == [False] and again["text"] == "Workspace 2 files" and again["same"] and not again["up"], (back, again)
    assert gone == [0, 0, 0, 0, 0], gone


# At phone width, light, dark and in a theme of the person's own.
def test_at_phone_width_it_is_an_icon_with_the_count(pw, tmp_path):  # noqa: F811
    from harness.haskap_agents import planner

    pw["standin"].queue.append([*(("call", "workspace_write", {"path": f"f{k}.md", "text": "x"}) for k in range(12)),
                                ("text", f"Here.\n\n{LONG}")])
    cid = planner.start("Make twelve files", planner_standin.CONNECTION)["id"]
    page = Page(tmp_path / "chrome", width=390, height=844)
    got = {}
    try:
        media(page)
        signin.open_signed_in(page, pw, f"/#planner/{cid}")
        page.js("await until(() => (document.querySelector('[data-part=ws-count]') || {}).innerText, 30000); return 1")
        for scheme in ("light", "dark", "own"):
            media(page, "dark" if scheme == "dark" else "light")
            if scheme == "own":
                page.js(OWN)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            got[scheme] = page.js(BUTTON)
            shot(page, f"phone-{scheme}.png")
        pw["standin"].queue.append([("wait", "go"), ("text", "Done.")])
        say(page, cid, "And more")
        page.js("await until(() => document.querySelector('[data-part=ws-working]'), 10000); return 1")
        live = page.js(BUTTON)
        media(page)
        shot(page, "phone-working.png")
        pw["standin"].gate("go").set()
        page.click("[data-part=ws-open]")
        sheet = page.js("const s = await until(() => document.querySelector('[data-part=ws-side]'), 5000), r = s.getBoundingClientRect(); return [r.left, r.width, innerWidth]")
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=ws-side]'), 5000); return 1")
        focus = page.js(BUTTON)
        page.size(1280, 860)
        media(page, "dark")
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        page.js("await until(() => !document.querySelector('[data-part=ws-working]'), 10000); return 1")
        wide = page.js(BUTTON)
        shot(page, "desktop-dark.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for scheme, g in [*got.items(), ("working", live)]:
        assert g["count"] == "12" and g["h"] >= 44 and g["w"] >= 44 and g["hit"], (scheme, g)
        assert "Workspace" not in g["text"] and g["sw"] <= g["iw"] + 1 and g["hdrW"] <= g["iw"], (scheme, g)
    assert got["light"]["name"] == "Workspace, 12 files" and live["name"] == "Workspace, working, 12 files" and live["live"], live
    assert sheet[0] == 0 and sheet[1] == sheet[2] and focus["focus"], (sheet, focus)
    assert wide["text"] == "Workspace 12 files", wide
