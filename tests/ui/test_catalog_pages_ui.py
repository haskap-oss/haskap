# tests/ui/test_catalog_pages_ui.py
# Purpose: Checks in a real Chrome the pages built around catalog entries: the home's shelf
#   buttons, the Catalog page with its shelves as tabs, its View workflow and View graph pop-ups
#   over it (light and dark, wide and on a phone), a non-free entry's word on its card and in
#   its View workflow (harness.entries.areas), what View workflow says under its Risk row and of
#   skills that run on some platforms only, Settings (no copy of the approval
#   mode; its old Approval address opens Models & usage), the run page's Results tab with each viewer (report, image,
#   findings table, a web build in a sandboxed frame, a changed file refused), and the
#   conversation box taking voice. Nothing scrolls sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_catalog_and_results import results_run, without_graph
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: whether the page scrolls sideways at the current size.
def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


SHOTS = shots_folder("catalog-pages")
POP = "document.querySelector('.modal.cat-pop')"
# Waits for the graph pop-up's graph (godogen's builder card drawn).
DRAWN = ("await until(() => document.querySelector('[data-part=entry-graph-sheet] .g-host.g-fill"
         " [data-node=\"own:builder\"]'), 15000);")
# Waits for the workflow pop-up's details (its rows).
DETAILS = ("await until(() => document.querySelector('[data-part=entry-workflow-sheet]"
           " [data-part=catalog-credit] dd'), 15000);")
# A tier's code (R0 to R3) where a person would read it.
TIER_CODE = re.compile(r"\bR[0-3]\b")


# Returns: the Catalog's tab bar as drawn: each tab's id, words, title (its hover text) and
#   whether chosen; the shelves shown; and whether each row of tabs fills the bar to its end
#   (its last tab's right edge at the bar's inner right edge) inside the page's width.
def _tabs(page) -> dict:
    return page.js("""const bar = document.querySelector('[data-part=catalog-tabs]');
        const tabs = [...bar.querySelectorAll('[role=tab]')], r = bar.getBoundingClientRect();
        const pad = parseFloat(getComputedStyle(bar).paddingRight) + parseFloat(getComputedStyle(bar).borderRightWidth);
        const rows = {};
        for (const t of tabs) { const b = t.getBoundingClientRect(); const k = Math.round(b.top);
          rows[k] = Math.max(rows[k] || 0, b.right); }
        const page = document.querySelector('[data-part=catalog]').getBoundingClientRect();
        return {role: bar.getAttribute('role'), cls: bar.className,
          tabs: tabs.map(t => [t.dataset.tab, t.textContent, t.title, t.getAttribute('aria-selected')]),
          shown: [...document.querySelectorAll('[data-part=catalog-shelf]')].filter(s => !s.hidden).map(s => s.dataset.shelf),
          rows: Object.keys(rows).length,
          filled: Object.values(rows).every(right => Math.abs(r.right - pad - right) <= 6),
          wide: Math.abs(r.width - page.width) <= 1 && r.right <= innerWidth}""")


# Returns: where the open pop-up's dialog sits: its size against the window's, centred, and
#   whether it is the dialog (role, label), with what has focus.
def _box(page) -> dict:
    return page.js(f"""const s = {POP}.querySelector('.sheet'), r = s.getBoundingClientRect();
        return {{width: r.width, height: r.height, left: r.left, right: r.right, top: r.top,
          bottom: r.bottom, iw: innerWidth, ih: innerHeight, role: s.getAttribute('role'),
          label: document.getElementById(s.getAttribute('aria-labelledby')).textContent,
          centred: Math.abs(r.left - (innerWidth - r.right)) <= 2,
          dimmed: getComputedStyle({POP}).backgroundColor !== 'rgba(0, 0, 0, 0)',
          scrolls: ['auto', 'scroll'].includes(getComputedStyle(s.querySelector('.body')).overflowY),
          focus: document.activeElement.dataset.part || ''}}""")


# Checks the pop-up is centred over the page, not the whole window (a margin all round), no
# wider than `most` px, its Close focused.
def _centred(box: dict, most: int) -> None:
    assert box["role"] == "dialog" and box["centred"] and box["dimmed"] and box["scrolls"], box
    assert box["width"] <= most + 1 and box["left"] >= 8 and box["right"] <= box["iw"] - 8, box
    assert box["top"] >= 8 and box["bottom"] <= box["ih"] - 8, box
    assert box["focus"] == "catalog-pop-close", box


# A real mouse click at x, y (a person's click on the dimmed page beside a pop-up).
def _click_at(page, x: int, y: int) -> None:
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
                  clickCount=0 if kind == "mouseMoved" else 1)


# The home has no shelf buttons (nor See the catalog or Your plans). The Catalog page
# is headed "Catalog" (no "What do you want to do?", no row of jump buttons); its shelves are
# tabs (the Agents page's .tabs.wf-tabs tab list: a short name with its count, the title on
# hover) that fill the bar to its end and move by the arrow keys, Home and End, one shelf shown
# at a time with its blurb and (on a shelf with groups) its groups' names; plain cards with View
# workflow and View graph (disabled, said why, for an entry whose graph is not drawn yet). View
# workflow opens a pop-up over the Catalog at the entry's address, the mockup's W2: the project's
# line (GitHub mark, owner / repo, ↗, linked at the pinned version), what it does, a thin line
# and the rows Pinned version, Licence, Made by and Risk (a word), never where it runs; none of what it is
# for, where it works, what it takes and makes, how a run goes, the start form, its runs or a graph. Escape
# and a click outside close it, focus back on the button; its address opens it on a fresh page. On a phone the tabs wrap and nothing scrolls
# sideways.
def test_catalog_shelves_as_tabs_and_view_workflow(journey, tmp_path, monkeypatch):
    # An entry whose graph is not drawn: graphviz's, taken away for this test.
    without_graph(monkeypatch, "graphviz")
    page = _page(journey, tmp_path)
    try:
        page.size(1440, 900)
        home = page.js("""await until(() => document.querySelector('[data-part=welcome]'), 15000);
            await new Promise(r => setTimeout(r, 1500));
            return {shelves: !!document.querySelector('[data-part=catalog-home]'),
                    text: document.getElementById('thread').innerText}""")
        assert not home["shelves"], "the home has no shelf buttons, as the mockup has it"
        assert "See the catalog" not in home["text"] and "Your plans" not in home["text"]
        page.click("#nav-catalog")
        page.click("[data-part=catalog-tabs] [role=tab][data-tab=games]")
        at = page.js("""await until(() => document.activeElement && document.activeElement.closest('[data-part=catalog-tabs]'), 15000);
            return {hash: location.hash, tab: document.activeElement.dataset.tab}""")
        assert at == {"hash": "#catalog", "tab": "games"}
        tabs = _tabs(page)
        assert tabs["role"] == "tablist" and "wf-tabs" in tabs["cls"].split()
        assert [t[0] for t in tabs["tabs"]] == ["software", "content", "games", "research", "docs",
                                                 "secure", "quality", "custom"]
        shorts = ["Software", "Content", "Games and 3D", "Research", "Documents", "Security", "Review",
                  "Custom"]
        for (_id, words, _title, _on), short in zip(tabs["tabs"], shorts):
            assert re.fullmatch(re.escape(short) + r" \(\d+\)", words), words
        assert [t[2] for t in tabs["tabs"]] == ["Build software", "Create content", "Games and 3D",
                                                 "Research and science", "Documents and data",
                                                 "Secure it", "Review docs, pages and changes",
                                                 "Custom entries"]
        assert [t[3] for t in tabs["tabs"]].count("true") == 1 and tabs["tabs"][2][3] == "true"
        assert tabs["shown"] == ["games"] and tabs["rows"] == 1 and tabs["filled"] and tabs["wide"], tabs
        # The cards take the page's width, as the mockup has them: four a row at 1440, or the
        # whole first group when it has fewer (Games and 3D opens with its 3 games).
        row, first = page.js("""const shelf = document.querySelector('[data-part=catalog-shelf]:not([hidden])');
            const cards = [...shelf.querySelectorAll('[data-part=catalog-card]')];
            const inFirst = [...cards[0].parentElement.children]
                .filter(c => c.matches('[data-part=catalog-card]')).length;
            const top = Math.round(cards[0].getBoundingClientRect().top);
            return [cards.filter(c => Math.round(c.getBoundingClientRect().top) === top).length, inFirst]""")
        assert row == min(4, first) and first >= 1, (row, first)
        cat = page.js("""const p = document.querySelector('[data-part=catalog]');
            return {current: document.getElementById('nav-catalog').getAttribute('aria-current'),
              h2: p.querySelector('h2').textContent, text: p.innerText,
              jump: !!document.querySelector('[data-part=catalog-jump]'),
              panel: [...p.querySelectorAll('[data-part=catalog-shelf]')].map(s => [s.getAttribute('role'),
                s.getAttribute('aria-labelledby')]),
              blurb: p.querySelector('[data-shelf=games] .cat-blurb').textContent,
              groups: [...p.querySelectorAll('[data-shelf=software] h4.cat-group')].map(h => h.textContent),
              secureGroups: p.querySelectorAll('[data-shelf=secure] h4.cat-group').length,
              cardTags: [...new Set([...p.querySelectorAll('[data-part=catalog-card]')].map(c => c.tagName))],
              zap: p.querySelector('[data-part=catalog-card][data-entry=zaproxy]').closest('[data-part=catalog-shelf]').dataset.shelf,
              godogen: [...p.querySelectorAll('[data-entry=godogen] .cat-card-acts button')].map(b => [b.textContent, b.disabled]),
              godogenInstalled: !!(catalogData.entries.find(x => x.id === 'godogen') || {}).installed,
              graphvizInstalled: !!(catalogData.entries.find(x => x.id === 'graphviz') || {}).installed,
              graphviz: [...p.querySelectorAll('[data-entry=graphviz] .cat-card-acts button')].map(b => [b.textContent, b.disabled]),
              why: (p.querySelector('[data-entry=graphviz] [data-part=catalog-no-graph]') || {}).textContent}""")
        assert cat["current"] == "page" and cat["h2"] == "Catalog" and not cat["jump"]
        assert "What do you want to do?" not in cat["text"]
        assert cat["panel"][0] == ["tabpanel", "cat-tab-software"]
        assert cat["blurb"].startswith("Design and build games")
        assert cat["groups"] == ["Coding agents", "Skills for your coding agent", "Teams of agents", "Testing"]
        assert cat["secureGroups"] == 3 and cat["cardTags"] == ["DIV"] and cat["zap"] == "secure"
        # Godogen has an install of its own (its Python environments and tools) since
        # 2026-11-26: Install follows the two views until it is installed here.
        assert cat["godogen"] == [["View workflow", False], ["View graph", False]] + (
            [] if cat["godogenInstalled"] else [["Install", False]])
        assert cat["graphviz"] == [["View workflow", False], ["View graph", True]] + (
            [] if cat["graphvizInstalled"] else [["Install", False]])
        assert cat["why"] == "Its graph is not drawn yet"
        # The arrow keys, Home and End move between the tabs, each showing its shelf.
        for key, want in (("ArrowRight", "research"), ("ArrowLeft", "games"), ("End", "custom"),
                          ("ArrowRight", "software"), ("ArrowLeft", "custom"), ("Home", "software")):
            page.press(key)
            now = page.js("return [document.activeElement.dataset.tab, document.activeElement.getAttribute('aria-selected')]")
            assert now == [want, "true"], (key, now)
            assert _tabs(page)["shown"] == [want]
        page.click("[data-part=catalog-tabs] [data-tab=docs]")
        assert _tabs(page)["shown"] == ["docs"]
        page.click("[data-part=catalog-tabs] [data-tab=software]")
        # View workflow: the entry's own details in a pop-up over the Catalog.
        page.click("[data-part=catalog-card][data-entry=\"mini-swe-agent\"] [data-view=workflow]")
        page.js(DETAILS + " await new Promise(r => setTimeout(r, 100)); return 1")
        _centred(_box(page), 561)
        # Its Setup follows the rows (page/catalog.js), installed or not; what is read below is
        # the rest of the pop-up.
        entry = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            const repo = s.querySelector('[data-part=entry-repo]');
            const installed = !!(catalogData.entries.find(x => x.id === 'mini-swe-agent') || {}).installed;
            const setup = s.querySelector('[data-part=catalog-setup]'); if (setup) setup.hidden = true;
            const out = {installed, setup: !!setup, hash: location.hash, behind: !!document.querySelector('#thread [data-part=catalog]'),
              title: s.querySelector('h3').textContent,
              repo: repo.href, slug: repo.innerText, mark: !!repo.querySelector('svg.gh-mark'),
              owner: getComputedStyle(repo.querySelector('.cat-repo-owner')).color,
              name: getComputedStyle(repo.querySelector('b')).fontWeight,
              order: [...s.querySelector('[data-part=catalog-entry]').children].map(c => c.dataset.part || c.className)
                .filter(p => p !== 'catalog-setup'),
              facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
              values: [...s.querySelectorAll('[data-part=catalog-credit] dd')].map(d => d.textContent),
              risk: s.querySelector('[data-part=catalog-risk]').textContent,
              about: (s.querySelector('[data-part=catalog-risk-about]') || {}).textContent,
              heads: [...s.querySelectorAll('h4')].filter(h => !h.closest('[data-part=catalog-setup]')).map(h => h.textContent),
              credit: !!s.querySelector('[data-part=entry-credit-line]'),
              text: s.innerText,
              boxes: [...s.querySelectorAll('[data-part=catalog-entry] *')].filter(x => !x.closest('[data-part=catalog-setup], [data-part=request-limit]'))
                .filter(x => parseFloat(getComputedStyle(x).borderTopWidth) > 0).length,
              graph: !!s.querySelector('.g-host'),
              gone: ['catalog-graph', 'catalog-inside', 'compute-picker', 'entry-start', 'entry-runs', 'catalog-exceptions',
                     'catalog-support', 'catalog-does']
                .filter(p => s.querySelector('[data-part=' + p + ']')),
              back: !!s.querySelector('button.back')};
            if (setup) setup.hidden = false;
            return out;""")
        assert entry["hash"] == "#catalog/mini-swe-agent" and entry["behind"]
        # Its Setup is there before it is installed too (an account can be connected whenever).
        assert entry["setup"], entry
        assert entry["title"] == "mini-swe-agent"
        assert entry["repo"] == "https://github.com/SWE-agent/mini-swe-agent/tree/v2.4.6", entry
        assert entry["slug"].startswith("SWE-agent / mini-swe-agent") and entry["slug"].endswith("↗"), entry
        assert entry["mark"] and int(entry["name"]) >= 600, entry
        assert entry["order"] == ["entry-repo", "entry-summary", "cat-sep", "catalog-credit"], entry
        # (Its requests per run are in its Setup's Usage and billing, not a fact.)
        assert entry["facts"] == ["Pinned version", "Licence", "Made by", "Risk", "Accounts"], entry
        assert entry["values"][0] == "v2.4.6" and entry["values"][1] == "MIT", entry
        assert "Runs on" not in entry["text"], entry["text"]
        assert entry["risk"] == "Low" and entry["values"][3] == "Low" + entry["about"], entry
        assert entry["about"].startswith("Works in its sandbox on a copy of your project"), entry
        assert not entry["heads"] and not entry["credit"] and entry["boxes"] == 0, entry
        assert not TIER_CODE.search(entry["text"]), entry["text"]
        for gone in ("What it is for", "Project", "On this computer", "What it does", "Takes:",
                     "Makes:", "Where it works", "How a run of it goes", "Where it runs",
                     "Run for real on", "Haskap’s controls", "Haskap's controls", "Start it",
                     "Its runs", "Inside mini-swe-agent", "Back to the catalog", "Free to use"):
            assert gone not in entry["text"], gone
        assert not entry["graph"] and not entry["gone"] and not entry["back"], entry
        # Escape closes it: the Catalog's address, focus back on its button.
        page.press("Escape")
        after = page.js(f"""await until(() => !{POP} && location.hash === '#catalog', 15000);
            const a = document.activeElement;
            return [a.dataset.view, a.closest('[data-part=catalog-card]').dataset.entry]""")
        assert after == ["workflow", "mini-swe-agent"]
        # A click on the dimmed page beside it closes it too.
        page.click("[data-part=catalog-card][data-entry=\"mini-swe-agent\"] [data-view=workflow]")
        page.js(DETAILS + " return 1")
        _click_at(page, 30, 450)
        after = page.js(f"""await until(() => !{POP} && location.hash === '#catalog', 15000);
            const a = document.activeElement;
            return [a.dataset.view, a.closest('[data-part=catalog-card]').dataset.entry]""")
        assert after == ["workflow", "mini-swe-agent"]
        # Its address opens it over the Catalog on a fresh page, on the entry's shelf; Close
        # leaves the Catalog's address with focus on the card's button.
        page.js("location.hash = '#nowhere-first'; await until(() => document.querySelector('[data-part=not-found]'), 15000);"
                " location.hash = '#catalog/godogen'; return 1")
        page.js(DETAILS + " return 1")
        assert page.js("return document.querySelector('[data-part=entry-workflow-sheet]').dataset.entry") == "godogen"
        assert _tabs(page)["shown"] == ["games"]
        assert not page.js("return !!document.querySelector('[data-part=entry-workflow-sheet] .g-host')")
        page.click("[data-part=catalog-pop-close]")
        after = page.js(f"""await until(() => !{POP} && location.hash === '#catalog', 15000);
            const a = document.activeElement;
            return [a.dataset.view, a.closest('[data-part=catalog-card]').dataset.entry]""")
        assert after == ["workflow", "godogen"]
        # A graph not drawn has no pop-up: its address is the Catalog's.
        page.js("location.hash = '#catalog/graphviz/graph';"
                " await until(() => location.hash === '#catalog' && document.querySelector('[data-part=catalog-card]'), 15000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        assert page.js(f"return !{POP}")
        # A phone: the tabs wrap inside the page, each row filled; the pop-up has room around it.
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        tabs = _tabs(page)
        assert tabs["rows"] > 1 and tabs["filled"] and tabs["wide"], tabs
        assert not _overflows(page)
        page.js("location.hash = '#catalog/mini-swe-agent'; return 1")
        page.js(DETAILS + " await new Promise(r => setTimeout(r, 300)); return 1")
        _centred(_box(page), 561)
        assert not _overflows(page)
        page.press("Escape")
        page.js(f"await until(() => !{POP} && location.hash === '#catalog', 15000); return 1")
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# The conversation box takes voice: Talk beside Attach, once (page/composer_voice.js).
def test_the_conversation_box_takes_voice(journey, tmp_path):
    # The shared composer (page/composer.js): its one round button talks while the box is empty
    # and sends once something is typed; voice mode has one mute and one end voice button and the
    # listening mark, and ending it brings the round button back. One voice control, no other.
    page = _page(journey, tmp_path)
    try:
        got = page.js("""await until(() => document.getElementById('box').haskapComposer, 15000);
            const s = document.getElementById('send'), i = document.getElementById('input');
            const out = {empty: s.dataset.mode, label: s.getAttribute('aria-label'),
              controls: document.querySelectorAll('[data-part=composer-voice]').length,
              talkButtons: [...document.querySelectorAll('#box .vc-btn')].filter(b => b.getClientRects().length).length};
            i.value = 'hello'; i.dispatchEvent(new Event('input', {bubbles: true}));
            out.typed = s.dataset.mode;
            i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));
            s.click();
            await until(() => document.querySelector('[data-part=composer-listening]'), 10000);
            out.mute = document.querySelectorAll('#box .cmp-voice-mute').length;
            out.end = document.querySelectorAll('#box .cmp-voice-end').length;
            out.marks = document.querySelectorAll('[data-part=composer-listening]').length;
            out.voiceControls = document.querySelectorAll('[data-part=composer-voice]').length;
            document.querySelector('#box .cmp-voice-end').click();
            await new Promise(r => setTimeout(r, 50));
            out.after = document.querySelectorAll('[data-part=composer-listening]').length;
            out.back = s.dataset.mode;
            return out""")
        assert got["empty"] == "voice" and got["label"] == "Voice" and got["typed"] == "send"
        assert got["controls"] <= 1 and got["talkButtons"] == 0
        assert got["mute"] == got["end"] == got["marks"] == got["voiceControls"] == 1
        assert got["after"] == 0 and got["back"] == "voice"
        assert not page.errors, page.errors
    finally:
        page.close()


# View graph opens a pop-up over the Catalog at its own address: the entry's name, its credit
# line, a choice of its entry points, and its graph drawn by graph.js filling the pop-up (about
# min(68vh, 720px) tall), fitted, with its side panel. Escape closes it and focus goes back to the
# button; Back closes it too; its address opens it on a fresh page; on a phone it keeps a margin
# and nothing scrolls sideways.
def test_view_graph_opens_the_entrys_graph_over_the_catalog(journey, tmp_path):
    page = _page(journey, tmp_path)
    sheet = "document.querySelector('[data-part=entry-graph-sheet]')"
    try:
        page.size(1440, 900)
        page.js("document.getElementById('nav-catalog').click();"
                " await until(() => document.querySelector('[data-part=catalog-tabs] [data-tab=games]'), 15000); return 1")
        page.click("[data-part=catalog-tabs] [data-tab=games]")
        page.click("[data-entry=godogen] [data-view=graph]")
        page.js(DRAWN + " await new Promise(r => setTimeout(r, 400)); return 1")
        _centred(_box(page), 1240)
        got = page.js(f"""const s = {sheet};
            const host = s.querySelector('.g-host'), svg = host.querySelector('.g-canvas svg').getBoundingClientRect();
            const nodes = [...host.querySelectorAll('[data-node]')];
            const seen = n => {{ const r = n.getBoundingClientRect();
              return r.left >= svg.left - 1 && r.right <= svg.right + 1 && r.top >= svg.top - 1 && r.bottom <= svg.bottom + 1; }};
            const inView = nodes.filter(seen).length;
            const side = host.querySelector('.g-side');
            return {{hash: location.hash, title: s.querySelector('h3').textContent,
              credit: s.querySelector('[data-part=entry-credit-line]').innerText,
              repo: s.querySelector('[data-part=entry-credit-line] a').href,
              about: s.innerText.includes('Haskap around it'),
              box: s.querySelector('[data-part=entry-graph-box]').getBoundingClientRect().height,
              body: (b => ({{top: b.scrollTop, over: b.scrollHeight - b.clientHeight}}))(s.querySelector('.body')),
              side: !!side && !side.hidden && side.getClientRects().length > 0,
              preview: host.classList.contains('g-preview'), nodes: nodes.map(n => n.dataset.node), inView,
              fit: host.dataset.fit, own: nodes.filter(n => n.dataset.node.startsWith('own:')).every(seen),
              more: [...host.querySelectorAll('.g-more')].some(m => !m.hidden),
              tall: svg.height > 300}}""")
        assert got["hash"] == "#catalog/godogen/graph" and got["title"] == "Godogen"
        assert "MIT · run unmodified · https://github.com/htdt/godogen" in got["credit"]
        assert got["repo"] == "https://github.com/htdt/godogen"
        assert not got["about"] and got["preview"] and got["tall"] and got["side"], got
        # The graph takes the rest of the pop-up: the body has nothing to scroll, so nothing above
        # the graph is hidden.
        assert got["box"] >= 300 and got["body"]["top"] == 0 and got["body"]["over"] <= 1, got
        for n in ("haskap:uses", "own:publish", "own:builder", "own:judge", "haskap:checks",
                  "haskap:approve", "haskap:produces"):
            assert n in got["nodes"], n
        # Fitted: every card in view, or (graph.js keeping its cards readable in the pop-up's
        # room) every one of the entry's own steps, with "More" pointing to the rest.
        assert got["fit"] in ("whole", "readable"), got
        assert got["inView"] == len(got["nodes"]) or (got["own"] and got["more"]), got
        # Another of its entry points: its own graph.
        page.js("const s = document.querySelector('[data-part=catalog-graph-point]'); s.value = 'make-game-bevy';"
                " s.dispatchEvent(new Event('change'));"
                " await until(() => [...document.querySelectorAll('[data-part=entry-graph-sheet] .g-node')]"
                "   .some(n => /Cargo build check/.test(n.textContent)), 15000); return 1")
        page.js("document.querySelector('[data-part=catalog-pop-close]').focus(); return 1")
        page.press("Escape")
        after = page.js(f"""await until(() => !{sheet} && location.hash === '#catalog', 15000);
            const a = document.activeElement;
            return [a.dataset.view, a.closest('[data-part=catalog-card]').dataset.entry,
              document.querySelectorAll('.g-host').length]""")
        assert after == ["graph", "godogen", 0]
        # Back closes it, as it was opened from its card.
        page.click("[data-entry=godogen] [data-view=graph]")
        page.js(DRAWN + " history.back(); await until(() => !" + sheet + " && location.hash === '#catalog', 15000); return 1")
        assert page.js("return document.activeElement.dataset.view") == "graph"
        # A click beside it closes it.
        page.click("[data-entry=godogen] [data-view=graph]")
        page.js(DRAWN + " return 1")
        _click_at(page, 40, 880)
        page.js(f"await until(() => !{sheet} && location.hash === '#catalog', 15000); return 1")
        assert page.js("return document.activeElement.dataset.view") == "graph"
        # Its address opens it over the Catalog on a fresh page; Close leaves the Catalog's.
        page.js("location.hash = '#nowhere-first'; await until(() => document.querySelector('[data-part=not-found]'), 15000);"
                " location.hash = '#catalog/godogen/graph'; return 1")
        page.js(DRAWN + " return 1")
        assert page.js("return !!document.querySelector('#thread [data-part=catalog]')")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert not _overflows(page)
        box = _box(page)
        assert box["left"] >= 8 and box["right"] <= box["iw"] - 8 and box["top"] >= 8, box
        page.click("[data-part=catalog-pop-close]")
        page.js(f"await until(() => !{sheet} && location.hash === '#catalog', 15000); return 1")
        assert page.js("return document.activeElement.dataset.view") == "graph"
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# View workflow says what its risk means under the Risk row's word, in the dim secondary text: the
# tier's sentence without its word, then the manifest's reasons as plain sentences (Claude Code:
# Low, with its reasons since every entry's risk carries them, 43221bdd; Gas City: Medium, with
# its reason), no bullets or boxes, nothing else changed.
# At 1440 px and 390 px; with HASKAP_TEST_SHOTS set each is saved as a screenshot.
def test_view_workflow_says_what_its_risk_means(journey, tmp_path):
    page = _page(journey, tmp_path)
    seen = {}
    try:
        for width, height in ((1440, 900), (390, 844)):
            page.size(width, height)
            for eid in ("claude-code", "gascity"):
                page.js(f"location.hash = '#catalog/{eid}'; return 1")
                page.js(DETAILS + " await new Promise(r => setTimeout(r, 300)); return 1")
                seen[(eid, width)] = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
                  const dd = s.querySelector('[data-part=catalog-risk]').closest('dd');
                  const word = s.querySelector('[data-part=catalog-risk]'), about = s.querySelector('[data-part=catalog-risk-about]');
                  const probe = document.createElement('span'); probe.style.color = 'var(--dim)'; document.body.append(probe);
                  const dim = getComputedStyle(probe).color; probe.remove();
                  const e = catalogData.entries.find(x => x.id === s.dataset.entry);
                  return {word: word.textContent, about: about ? about.textContent : '', want: e.risk.about,
                    color: about ? getComputedStyle(about).color : '', dim,
                    below: about ? about.getBoundingClientRect().top >= word.getBoundingClientRect().bottom - 1 : false,
                    inRow: about ? about.parentElement === dd : false,
                    size: about ? parseFloat(getComputedStyle(about).fontSize) : 0,
                    lists: s.querySelectorAll('ul,ol,li').length,
                    boxed: about ? parseFloat(getComputedStyle(about).borderTopWidth) > 0 : true,
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
                    text: s.innerText, wide: document.documentElement.scrollWidth > innerWidth + 1}""")
                box = _box(page)
                assert box["left"] >= 8 and box["right"] <= box["iw"] - 8 and box["bottom"] <= box["ih"] - 8, box
                if SHOTS.name:
                    page.shot(SHOTS / f"risk-{eid}-{width}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for (eid, width), got in seen.items():
        assert got["about"] == got["want"] and got["about"], (eid, width, got)
        assert got["color"] == got["dim"] and got["below"] and got["inRow"], (eid, width, got)
        assert got["size"] < 14.5 and not got["lists"] and not got["boxed"] and not got["wide"], got
        # (One that searches through Haskap also says which plans can, under Optional.)
        from harness.entries import registry

        searches = registry.get(eid).manifest.network.search == "haskap"
        assert got["facts"] == ["Pinned version", "Licence", "Made by", "Risk",
                                *(["Optional"] if searches else [])], got
        assert not TIER_CODE.search(got["text"]), got["text"]
    assert seen[("claude-code", 1440)]["word"] == "Low"
    assert seen[("claude-code", 1440)]["about"].startswith(
        "Works in its sandbox on a copy of your project")
    assert seen[("gascity", 1440)]["word"] == "Medium"
    assert seen[("gascity", 1440)]["about"].startswith(
        "It can change things outside its sandbox that you can undo. Several agents change a copy")


# The Catalog, a View graph pop-up and two View workflow pop-ups at 1440 px and 390 px, in light
# and dark: nothing scrolls sideways and each pop-up stays inside the window. With
# HASKAP_TEST_SHOTS set, each is saved as a screenshot (tests/support/shots.py).
def test_catalog_and_its_pop_ups_in_light_and_dark(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1440, 900), (390, 844)):
                page.size(width, height)
                page.js("location.hash = '#catalog';"
                        " await until(() => location.hash === '#catalog' && !document.querySelector('.modal.cat-pop')"
                        "   && document.querySelector('[data-part=catalog-card]'), 15000);"
                        " await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"catalog-{width}-{scheme}.png")
                page.js("location.hash = '#catalog/godogen/graph'; return 1")
                page.js(DRAWN + " await new Promise(r => setTimeout(r, 900)); return 1")
                assert not _overflows(page), (scheme, width)
                box = _box(page)
                assert box["left"] >= 8 and box["right"] <= box["iw"] - 8, box
                if SHOTS.name:
                    page.shot(SHOTS / f"graph-{width}-{scheme}.png")
                # View workflow of an MIT entry pinned at a commit (Godogen) and of a non-free
                # binary pinned at a version (Claude Code).
                for eid, name in (("godogen", "workflow"), ("claude-code", "workflow-claude-code")):
                    page.js(f"location.hash = '#catalog/{eid}'; return 1")
                    page.js(DETAILS + " await new Promise(r => setTimeout(r, 300)); return 1")
                    assert not _overflows(page), (scheme, width)
                    box = _box(page)
                    assert box["left"] >= 8 and box["right"] <= box["iw"] - 8 and box["bottom"] <= box["ih"] - 8, box
                    if SHOTS.name:
                        page.shot(SHOTS / f"{name}-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# No risk tier's code (R0 to R3) where a person reads it: the Catalog's cards ("Risk: Low"),
# every entry's View workflow (its Risk row a word: Low, Medium, High or Very high), a View
# graph pop-up, and every Help section, as written and as Help draws one.
def test_no_risk_tier_code_on_the_catalog_its_pop_ups_or_help(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(1440, 900)
        got = page.js("""location.hash = '#catalog';
            await until(() => document.querySelector('[data-part=catalog-card]'), 15000);
            const out = {cards: document.querySelector('[data-part=catalog]').textContent, pops: [], risks: [],
              metas: [...document.querySelectorAll('[data-part=catalog-card] .cat-meta')].map(m => m.textContent)};
            for (const e of catalogData.entries) {
              catalogPopOpen(e.id, 'workflow', false);
              const r = await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry="' + e.id + '"] [data-part=catalog-risk]'), 5000);
              out.pops.push(document.querySelector('[data-part=entry-workflow-sheet]').textContent);
              out.risks.push(r.textContent);
              catalogPop.dismiss(false);
            }
            location.hash = '#catalog/godogen/graph';
            await until(() => document.querySelector('[data-part=entry-graph-sheet] .g-host [data-node]'), 15000);
            out.graph = document.querySelector('[data-part=entry-graph-sheet]').textContent;
            out.help = JSON.stringify(HELP);
            location.hash = '#help/approval-mode';
            await until(() => document.getElementById('help-page'), 15000);
            out.helpPage = document.getElementById('help-page').textContent;
            return out""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(got["pops"]) > 10 and got["metas"], got["metas"][:3]
    assert set(got["risks"]) <= {"Low", "Medium", "High", "Very high"}, set(got["risks"])
    assert all("Risk: " in m for m in got["metas"]), got["metas"][:3]
    for where in ("cards", "graph", "help", "helpPage"):
        assert not TIER_CODE.search(got[where]), (where, TIER_CODE.findall(got[where]))
    for text in got["pops"]:
        assert not TIER_CODE.search(text), text
    assert "Very high risk" in got["helpPage"], got["helpPage"][:400]


# A catalog entry under CC BY-NC 4.0 (the premortem pack's manifest with that licence and its
# source in nonfree_upstream/), listed beside premortem on the Research shelf for this test.
def with_non_free(monkeypatch, entry_id: str = "nc-skills") -> None:
    import dataclasses

    from harness.entries import manifest, registry

    real = registry.entries

    def entries(base=None):
        got = real(base)
        base_e = got["premortem"]
        data = base_e.manifest.model_dump(by_alias=True, mode="json")
        data.update(id=entry_id, name="NC skills")
        data["upstream"]["licence"] = "CC-BY-NC-4.0"
        data["source"] = {"path": f"nonfree_upstream/{entry_id}"}
        fake = dataclasses.replace(base_e, manifest=manifest.EntryManifest.model_validate(data))
        out = {}
        for i, e in got.items():
            out[i] = e
            if i == "premortem":
                out[entry_id] = fake
        return out

    monkeypatch.setattr(registry, "entries", entries)


# A non-free entry is on its shelf like any other, its licence's one word beside it in the
# card's muted meta line ("CC BY-NC 4.0 · non-free"); a contrib one says what it needs ("MIT ·
# needs Claude Code"); a main one only its licence. Its View workflow's Licence row is one short
# line: the licence's name and " · non-free", no sentence of what it allows. No shelf, filter or
# setting of its own. At 1440 and on a phone, nothing scrolls sideways.
def test_a_non_free_entry_says_so_on_its_card_and_its_view_workflow(journey, tmp_path, monkeypatch):
    with_non_free(monkeypatch)
    page = _page(journey, tmp_path)
    try:
        for width, height in ((1440, 900), (390, 844)):
            page.size(width, height)
            page.js("location.hash = '#catalog';"
                    " await until(() => document.querySelector('[data-part=catalog-card][data-entry=\"nc-skills\"]'), 15000);"
                    " return 1")
            page.click("[data-part=catalog-tabs] [role=tab][data-tab=research]")
            cards = page.js("""const meta = id => [...document.querySelectorAll('[data-part=catalog-card][data-entry="' + id + '"] .cat-meta span')]
                  .map(s => [s.textContent, getComputedStyle(s).color]);
                const card = document.querySelector('[data-part=catalog-card][data-entry="nc-skills"]');
                card.scrollIntoView({block: 'center'});
                return {nc: meta('nc-skills'), premortem: meta('premortem'),
                  shelf: card.closest('[data-part=catalog-shelf]').dataset.shelf,
                  tabs: [...document.querySelectorAll('[data-part=catalog-tabs] [role=tab]')].map(t => t.dataset.tab),
                  extra: !!document.querySelector('[data-part=catalog] select, [data-part=catalog] input[type=checkbox]')}""")
            assert cards["nc"][0][0].endswith(" · CC BY-NC 4.0 · non-free"), cards["nc"]
            assert cards["premortem"][0][0].endswith(" · MIT"), cards["premortem"]
            # The same muted style as the card's other facts.
            assert cards["nc"][0][1] == cards["nc"][1][1] == cards["premortem"][0][1]
            assert cards["shelf"] == "research" and not cards["extra"]
            assert cards["tabs"] == ["software", "content", "games", "research", "docs", "secure",
                                     "quality", "custom"]
            assert not _overflows(page), width
            page.js("await new Promise(r => setTimeout(r, 200)); return 1")
            if SHOTS.name:
                page.shot(SHOTS / f"non-free-card-{width}.png")
            page.js("location.hash = '#catalog/nc-skills'; return 1")
            page.js(DETAILS + " await new Promise(r => setTimeout(r, 300)); return 1")
            got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
                return {licence: s.querySelector('[data-part=catalog-licence]').innerText, text: s.innerText}""")
            assert got["licence"] == "CC BY-NC 4.0 · non-free", got
            assert "non-commercial use" not in got["text"], got
            box = _box(page)
            assert box["left"] >= 8 and box["right"] <= box["iw"] - 8, box
            assert not _overflows(page), width
            if SHOTS.name:
                page.shot(SHOTS / f"non-free-workflow-{width}.png")
            page.press("Escape")
            page.js(f"await until(() => !{POP} && location.hash === '#catalog', 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# An entry whose skills run on some platforms only (Scientific Skills': 28 need Linux x86-64)
# says so in its View workflow, in one Skills row: where and how many, the names behind a closed
# details (never a run-on list), and on a computer that does not offer them (here as Linux
# arm64), that it does not. At 1440 and on a phone, nothing scrolls sideways.
def test_view_workflow_says_which_skills_need_which_platform(journey, tmp_path, monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "platform_key", lambda: "linux-arm64")
    page = _page(journey, tmp_path)
    try:
        for width, height in ((1440, 900), (390, 844)):
            page.size(width, height)
            page.js("location.hash = '#catalog/scientific-skills'; return 1")
            page.js(DETAILS + " await new Promise(r => setTimeout(r, 300)); return 1")
            rows = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
                return [...s.querySelectorAll('[data-part=catalog-platform-skills]')].map(dd => {
                  const d = dd.querySelector('details');
                  return {label: dd.previousElementSibling.textContent, first: dd.firstChild.textContent,
                    open: d.open, summary: d.querySelector('summary').textContent,
                    names: d.querySelector('span').textContent.split(', '),
                    off: (dd.querySelector('[data-part=catalog-platform-skills-off]') || {}).textContent || '',
                    shown: d.querySelector('span').checkVisibility()}; })""")
            # One row for each group of platforms, each platform by its name.
            by = {r["first"]: r for r in rows}
            assert set(by) == {
                "Only on Linux (x86-64), Windows (x86-64): 17 of its 177 skills",
                "Only on Linux (x86-64), Linux (ARM64): 5 of its 177 skills",
                "Only on Linux (x86-64): 11 of its 177 skills"}, rows
            for got in rows:
                assert got["label"] == "Skills" and got["summary"] == "Which ones", got
                assert not got["open"] and not got["shown"], got
                assert not {"rowan", "deepspot-m", "what-if-oracle"} & set(got["names"]), got
                here = "Linux (ARM64)" in got["first"]
                assert got["off"] == ("" if here else "Not offered on this computer."), got
            linux = by["Only on Linux (x86-64): 11 of its 177 skills"]["names"]
            assert len(linux) == 11 and {"relion", "deeptools", "diffdock"} <= set(linux), linux
            assert not _overflows(page), width
            if SHOTS.name:
                page.shot(SHOTS / f"platform-skills-{width}.png")
            page.press("Escape")
            page.js(f"await until(() => !{POP} && location.hash === '#catalog', 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings keeps no copy of the approval mode (it is the composer's chip,
# tests/ui/test_composer_ui.py): the old Approval address opens Models; no modes, no "When a run
# finishes" card and no "Before and after a run" (Explain this is chosen on a run's card); it
# fits a phone.
def test_settings_approval_has_no_second_copy_of_the_mode(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/approval';"
                " await until(() => document.getElementById('key-cap'), 15000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        got = page.js("""const b = document.querySelector('[data-part=settings-body]');
            return {hash: location.hash, heading: document.getElementById('settings-heading').innerText,
              modes: !!b.querySelector('[data-part=approval-modes], input[name=approval-mode]'),
              nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
              card: !!b.querySelector('[data-part=run-help-settings]'),
              finishes: b.innerText.includes('When a run finishes')}""")
        assert got["hash"] == "#settings/models" and got["heading"] == "Models", got
        assert not got["modes"] and not got["finishes"] and "Approval" not in got["nav"], got
        assert not got["card"], got
        if SHOTS.name:
            page.size(1440, 900)
            page.shot(SHOTS / "settings-approval-1440.png")
        page.size(390, 844)
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# The Results panel (page/results.js, the host run page's) shows each recorded result in its viewer: the report as text, the
# image from a blob, the SARIF findings as a table, a web build only in a sandboxed frame, and a
# file changed since it was recorded refused.
def test_results_tab_shows_each_viewer(journey, tmp_path):
    results_run(journey["state"].runs_root)
    page = _page(journey, tmp_path)
    try:
        page.js("const p = document.createElement('div'); document.getElementById('thread').append(p);"
                " for (const x of (await api('/api/run/run-r1/results')).results) p.append(resultCard('run-r1', x));"
                " await until(() => document.querySelectorAll('[data-part=result]').length === 6, 20000);"
                " await until(() => document.querySelector('[data-viewer=findings] table'), 15000);"
                " await until(() => document.querySelector('[data-viewer=image] img[src^=\"blob:\"]'), 15000);"
                " return 1")
        got = page.js("""const by = v => [...document.querySelectorAll('[data-part=result][data-viewer=' + v + ']')];
            return {report: by('markdown')[0].querySelector('.md h1, .md h2, .md h3, .md') ? by('markdown')[0].innerText : '',
              cells: [...by('findings')[0].querySelectorAll('td')].map(t => t.innerText),
              changed: by('text')[0].innerText}""")
        assert "Findings" in got["report"] and "All good." in got["report"]
        assert got["cells"] == ["R1", "error", "bad", "a.py:3"]
        assert "changed after the run recorded it" in got["changed"]
        frame = page.js("""document.querySelector('[data-part=result-open-frame]').click();
            const f = await until(() => document.querySelector('[data-viewer=web] iframe'), 15000);
            return {sandbox: f.getAttribute('sandbox'), src: f.getAttribute('src')}""")
        assert frame["sandbox"] == "allow-scripts" and frame["src"].startswith("/result-frame/")
        page.size(390, 844)
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# Haskap of the catalog: opened from the home, started with a request (its box
# takes voice), its question answered in the questions' panel by the recommended option, the
# Proposed plan card with each entry's credit and the workflow that runs it (in words, to
# download), the Critic brought in by @mention, its reply under its name and its coming and going
# said as system lines; nothing on the page says Task Planner or offers a Designer.
# The plan's client is the fake host sessions of tests/haskap_agents in place of the session broker.
def test_new_planner_plans_invites_a_guest_and_shows_its_workflow(journey, tmp_path, monkeypatch,
                                                                  acting_on):
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from tests.haskap_agents.test_haskap_agents import CLAUDE, QUESTION, TASK, opener

    op, _made = opener([[("call", "ask_questions", {"questions": [{**QUESTION, "sets": "other"}]}),
                         ("text", "One question.")],
                        [("call", "propose_task", TASK), ("text", "Proposed.")],
                        [("text", "Good point: I will check expiry first.")]],
                       [[("call", "give_verdict", {"verdict": "concerns", "summary": "Check expiry first.",
                                                    "points": ["sessions expire"]}), ("text", "Check expiry first.")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    # The plan's entries count as installed here, whatever this computer has: Haskap asks before
    # planning with one that is not (f5950f42), which is not what this test is about.
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#planner'; await until(() => document.getElementById('np-start'), 15000); return 1")
        assert page.js("return !!document.querySelector('[data-part=new-planner-form] .vc-btn')")
        page.js("""const t = document.querySelector('[data-part=new-planner-form] textarea'); t.value = 'Fix my login bug';
            document.getElementById('np-start').click();
            await until(() => document.querySelector('#np-survey .np-survey-opt[data-n=\"1\"]'), 30000); return 1""")
        assert page.js("return location.hash").startswith("#planner/planner-")
        q = page.js("return document.getElementById('np-survey').innerText")
        assert "Which language?" in q and "recommended" in q, q
        page.js("wfChoose('text'); document.querySelector('#np-survey .np-survey-opt[data-n=\"1\"]').click();"
                " await until(() => document.querySelector('#plan-card[data-flow=host] [data-part=plan-steps] li')"
                "   && !document.querySelector('[data-part=agent-conversation] [data-part=np-working]'), 30000);"
                " return 1")
        # The proposed task and plan: the Proposed plan card, each step's entry with its credit.
        # The card fills from its start form once the turn's last redraw is in.
        task = page.js("return (await until(() => { const c = document.getElementById('plan-card');"
                       " return c && c.innerText.includes('Start run') && c; }, 30000)).innerText")
        assert "Fix the login bug" in task and "Superpowers" in task and "Start run" in task
        # The workflow that runs the plan, made with it: its graph, with Haskap's checks, your
        # decision, the way back and a download. No Designer to ask.
        flow = page.js("wfChoose('graph'); return (await until(() => { const w = document.querySelector('#plan-card [data-part=plan-workflow]');"
                       " return w && w.querySelector('svg [data-node]') && w; }, 20000)).textContent")
        assert "Results checked" in flow and "Your decision" in flow and "Download workflow" in flow, flow
        assert not page.js("return !!document.getElementById('np-design')")
        # No title above a conversation (0faf2914).
        assert page.js("return document.getElementById('title').textContent") == ""
        # The conversation's chat box is the composer; the Critic comes in by @mention.
        page.js("""await until(() => !document.getElementById('send').disabled, 15000);
            const box = document.getElementById('input');
            box.value = '@Critic is this sound?'; box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => [...document.querySelectorAll('.np-msg[data-who=planner]')].some(m => /check expiry first/.test(m.innerText)), 30000);
            return 1""")
        got = page.js("""return {guest: [...document.querySelectorAll('.np-msg[data-who=guest]')].map(m => m.innerText),
            notices: [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText),
            panel: !!document.querySelector('[data-part=np-guests]')}""")
        assert [" ".join(g.split()) for g in got["guest"]] == ["Critic Check expiry first."], got
        # It stays in the chat after it speaks (until the person lets it go).
        # Its one quiet line, with the model it is on (Spread on by default since df902b87).
        assert len(got["notices"]) == 1 and got["notices"][0].startswith("Critic joined · "), got
        assert not got["panel"]
        said = page.js("return document.querySelector('[data-part=agent-conversation]').innerText")
        assert "Task Planner" not in said and "Designer" not in said, said
        assert "Haskap" in said
        page.size(390, 844)
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# The first reading of the catalog begins when the person rests on its link, and the opening uses it: one reading in all.
# Passing over the link reads nothing, what was read for an opening that did not come is let go, and an opening whose early
# reading failed reads it itself.
def test_the_catalog_is_read_as_its_link_is_rested_on(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("""const real = window.fetch; window.asked = 0; window.fail = false;
            window.fetch = (u, ...r) => {
              if (new URL(u.url || u, location.href).pathname !== '/api/catalog') return real(u, ...r);
              window.asked++; return window.fail ? (window.fail = false, Promise.reject(new TypeError('gone'))) : real(u, ...r); };
            window.nav = document.getElementById('nav-catalog'); window.say = t => nav.dispatchEvent(new PointerEvent(t));
            return 1""")
        rest = "await new Promise(r => setTimeout(r, 400)); return window.asked"
        assert page.js(f"say('pointerenter'); say('pointerleave'); {rest}") == 0
        # (Failed at first: the opening reads it.)
        assert page.js(f"window.fail = true; say('pointerenter'); {rest}") == 1
        opened = "await until(() => document.querySelectorAll('[data-part=catalog-shelf] .cat-card').length > 50, 15000);"
        assert page.js(f"nav.click(); {opened} return window.asked") == 2
        # Once it has been read, the link alone reads nothing.
        page.js("location.hash = '#settings'; await until(() => !document.querySelector('[data-part=catalog]'), 15000); return 1")
        assert page.js(f"say('pointerenter'); {rest}") == 2
        # An early reading is the opening's own.
        page.js("catalogData = null; window.asked = 0; return 1")
        assert page.js(f"say('pointerdown'); say('pointerenter'); {rest}") == 1
        assert page.js(f"nav.click(); {opened} return window.asked") == 1
        # One that nobody opened is not kept.
        page.js("location.hash = '#settings'; await until(() => !document.querySelector('[data-part=catalog]'), 15000);"
                " catalogData = null; window.asked = 0; say('pointerdown'); await until(() => catalogSoon, 1000);"
                " await until(() => !catalogSoon, 15000); return 1")
        assert page.js(f"nav.click(); {opened} return window.asked") == 2
    finally:
        page.close()
