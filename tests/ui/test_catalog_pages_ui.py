# tests/ui/test_catalog_pages_ui.py
# Purpose: Checks in a real Chrome the pages built around catalog entries: the home's "What do
#   you want to do?", the Catalog page by hand-picked shelf, View graph's sheet over it, an
#   entry's page (credit, its graph, where it works, the compute picker), Settings > Approval
#   saving the mode on the server, the run page's Results tab with each viewer (report, image,
#   findings table, a web build in a sandboxed frame, a changed file refused), and the
#   conversation box taking voice. Nothing scrolls sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_catalog_and_results import results_run, without_graph
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: whether the page scrolls sideways at the current size.
def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


# The home has one button per shelf, opening the Catalog at that shelf; the Catalog page has a
# button per shelf, each shelf with its count, blurb and (on a shelf with groups) its groups'
# names, and plain cards with View workflow and View graph (disabled, said why, for an entry
# whose graph is not drawn yet); an entry's page has its credit, how a run goes, its graph,
# where it works per connection and a compute picker where only This PC can be chosen.
def test_catalog_home_shelves_and_an_entry_page(journey, tmp_path, monkeypatch):
    # An entry whose graph is not drawn: graphviz's, taken away for this test.
    without_graph(monkeypatch, "graphviz")
    page = _page(journey, tmp_path)
    try:
        home = page.js("""await until(() => document.querySelector('[data-part=catalog-home]:not([hidden]) button'), 15000);
            return [...document.querySelectorAll('[data-part=catalog-home] button')].map(b => b.textContent)""")
        assert home[:7] == ["Build software", "Create content", "Games and 3D", "Research and science",
                            "Documents and data", "Secure it", "Check quality"]
        assert "See the catalog" in home
        page.click("[data-part=catalog-home] button[data-shelf=games]")
        at = page.js("""await until(() => document.activeElement && document.activeElement.closest('[data-part=catalog-shelf]'), 15000);
            return {hash: location.hash, shelf: document.activeElement.closest('[data-part=catalog-shelf]').dataset.shelf}""")
        assert at == {"hash": "#catalog", "shelf": "games"}
        cat = page.js("""return {current: document.getElementById('nav-catalog').getAttribute('aria-current'),
            jump: [...document.querySelectorAll('[data-part=catalog-jump] button')].map(b => b.textContent),
            shelves: [...document.querySelectorAll('[data-part=catalog-shelf]')].map(s => s.dataset.shelf),
            heads: [...document.querySelectorAll('[data-part=catalog-shelf] h3')].map(h => h.textContent),
            groups: [...document.querySelectorAll('[data-shelf=software] h4.cat-group')].map(h => h.textContent),
            secureGroups: document.querySelectorAll('[data-shelf=secure] h4.cat-group').length,
            cardTags: [...new Set([...document.querySelectorAll('[data-part=catalog-card]')].map(c => c.tagName))],
            zap: document.querySelector('[data-part=catalog-card][data-entry=zaproxy]').closest('[data-part=catalog-shelf]').dataset.shelf,
            godogen: [...document.querySelectorAll('[data-entry=godogen] .cat-card-acts button')].map(b => [b.textContent, b.disabled]),
            graphviz: [...document.querySelectorAll('[data-entry=graphviz] .cat-card-acts button')].map(b => [b.textContent, b.disabled]),
            why: (document.querySelector('[data-entry=graphviz] [data-part=catalog-no-graph]') || {}).textContent}""")
        assert cat["current"] == "page"
        assert cat["jump"][0] == "Build software" and cat["shelves"][0] == "software"
        assert cat["shelves"] == ["software", "content", "games", "research", "docs", "secure", "quality"]
        assert cat["heads"][0].startswith("Build software ") and cat["heads"][0].split()[-1].isdigit()
        assert cat["groups"] == ["Coding agents", "Skills for your coding agent", "Teams of agents", "Testing"]
        assert cat["secureGroups"] == 0 and cat["cardTags"] == ["DIV"] and cat["zap"] == "secure"
        assert cat["godogen"] == [["View workflow", False], ["View graph", False]]
        assert cat["graphviz"] == [["View workflow", False], ["View graph", True]]
        assert cat["why"] == "Its graph is not drawn yet"
        page.click("[data-part=catalog-jump] button[data-jump=quality]")
        assert page.js("return document.activeElement.closest('[data-part=catalog-shelf]').dataset.shelf") == "quality"
        page.click("[data-part=catalog-card][data-entry=\"mini-swe-agent\"] [data-view=workflow]")
        page.js("await until(() => document.querySelector('[data-part=compute-picker] input')"
                " && document.querySelector('[data-part=catalog-inside] [data-node=\"own:agent\"]'), 15000); return 1")
        entry = page.js("""const e = document.querySelector('[data-part=catalog-entry]');
            return {hash: location.hash,
              repo: e.querySelector('[data-part=catalog-credit] a').href,
              text: e.innerText,
              rows: [...e.querySelectorAll('[data-part=catalog-support] tr[data-connection]')].map(r => r.dataset.connection),
              steps: [...e.querySelectorAll('[data-part=catalog-graph] li')].map(l => l.dataset.step),
              inside: e.querySelector('[data-part=catalog-inside]').innerText,
              compute: [...e.querySelectorAll('[data-part=compute-picker] input')].map(i => [i.value, i.disabled, i.checked])}""")
        assert entry["hash"] == "#catalog/mini-swe-agent"
        assert entry["repo"] == "https://github.com/SWE-agent/mini-swe-agent"
        assert "v2.4.6" in entry["text"] and "MIT" in entry["text"] and "R0" in entry["text"]
        assert entry["rows"][0] == "api_key" and len(entry["rows"]) == 7
        assert entry["steps"][0] == "task" and entry["steps"][-1] == "credit"
        # Inside it, its own graph (drawn in its manifest): its agent and its one tool, bash.
        assert "Inside mini-swe-agent" in entry["inside"] and "Its graph is not drawn yet." not in entry["inside"]
        assert "Bash command" in entry["inside"]
        assert entry["compute"][0] == ["local", False, True]
        assert all(disabled for _v, disabled, _c in entry["compute"][1:])
        assert "not built yet" in entry["text"]  # the GPU host
        # The conversation box takes voice: Talk beside Attach, once (page/composer_voice.js).
        assert page.js("return !!document.querySelector('#box [data-part=composer-voice] .vc-btn')"
                       " && document.querySelectorAll('[data-part=composer-voice]').length === 1")
        page.size(390, 844)
        assert not _overflows(page)
        page.js("location.hash = '#catalog'; await until(() => document.querySelector('[data-part=catalog-card]'), 15000); return 1")
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# View graph opens a sheet over the Catalog at its own address: the entry's name, its credit,
# what it does and Haskap around it, and its graph drawn by graph.js filling the sheet, fitted.
# Escape closes it and focus goes back to the button; Back closes it too; its address opens it
# on a fresh page; on a phone nothing scrolls sideways. The entry's page draws the same graph.
def test_view_graph_opens_the_entrys_graph_over_the_catalog(journey, tmp_path):
    page = _page(journey, tmp_path)
    sheet = "document.querySelector('[data-part=entry-graph-sheet]')"
    drawn = ("await until(() => document.querySelector('[data-part=entry-graph-sheet] .g-host.g-fill"
             " [data-node=\"own:builder\"]'), 15000);")
    try:
        page.js("document.getElementById('nav-catalog').click();"
                " await until(() => document.querySelector('[data-entry=godogen] [data-view=graph]'), 15000); return 1")
        page.click("[data-entry=godogen] [data-view=graph]")
        page.js(drawn + " await new Promise(r => setTimeout(r, 400)); return 1")
        got = page.js(f"""const s = {sheet};
            const host = s.querySelector('.g-host'), svg = host.querySelector('svg').getBoundingClientRect();
            const nodes = [...host.querySelectorAll('[data-node]')];
            const inView = nodes.filter(n => {{ const r = n.getBoundingClientRect();
              return r.left >= svg.left - 1 && r.right <= svg.right + 1 && r.top >= svg.top - 1 && r.bottom <= svg.bottom + 1; }}).length;
            return {{hash: location.hash, title: s.querySelector('h3').textContent, role: s.getAttribute('role'),
              credit: s.querySelector('[data-part=entry-graph-credit]').innerText,
              repo: s.querySelector('[data-part=entry-graph-credit] a').href,
              about: s.querySelector('[data-part=entry-graph-about] summary').textContent,
              preview: host.classList.contains('g-preview'), nodes: nodes.map(n => n.dataset.node), inView,
              tall: svg.height > 300, focus: document.activeElement.dataset.part}}""")
        assert got["hash"] == "#catalog/godogen/graph" and got["title"] == "Godogen" and got["role"] == "dialog"
        assert "MIT · run unmodified · https://github.com/htdt/godogen" in got["credit"]
        assert got["repo"] == "https://github.com/htdt/godogen"
        assert got["about"] == "What it does · Haskap around it" and got["preview"] and got["tall"]
        for n in ("haskap:uses", "own:publish", "own:builder", "own:judge", "haskap:check-each",
                  "haskap:approve", "haskap:produces"):
            assert n in got["nodes"], n
        # Fitted: every card is in view.
        assert got["inView"] == len(got["nodes"]), got
        assert got["focus"] == "entry-graph-close"
        # Another of its entry points: its own graph.
        page.js("const s = document.querySelector('[data-part=catalog-graph-point]'); s.value = 'make-game-bevy';"
                " s.dispatchEvent(new Event('change'));"
                " await until(() => [...document.querySelectorAll('[data-part=entry-graph-sheet] .g-node')]"
                "   .some(n => /Cargo build check/.test(n.textContent)), 15000); return 1")
        page.press("Escape")
        after = page.js(f"""await until(() => !{sheet} && location.hash === '#catalog', 15000);
            const a = document.activeElement;
            return [a.dataset.view, a.closest('[data-part=catalog-card]').dataset.entry]""")
        assert after == ["graph", "godogen"]
        # Back closes it, as it was opened from its card.
        page.click("[data-entry=godogen] [data-view=graph]")
        page.js(drawn + " history.back(); await until(() => !" + sheet + " && location.hash === '#catalog', 15000); return 1")
        assert page.js("return document.activeElement.dataset.view") == "graph"
        # Its address opens it over the Catalog on a fresh page; Close leaves the Catalog's.
        page.js("location.hash = '#nowhere-first'; await until(() => document.querySelector('[data-part=not-found]'), 15000);"
                " location.hash = '#catalog/godogen/graph'; return 1")
        page.js(drawn + " return 1")
        assert page.js("return !!document.querySelector('#thread [data-part=catalog]')")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert not _overflows(page)
        assert page.js(f"const r = {sheet}.getBoundingClientRect(); return r.right <= innerWidth + 1 && r.left >= -1")
        page.click("[data-part=entry-graph-close]")
        page.js(f"await until(() => !{sheet} && location.hash === '#catalog', 15000); return 1")
        assert not _overflows(page)
        page.size(1280, 900)
        # The entry's page: how a run goes, and Inside Godogen with the same graph.
        page.click("[data-entry=godogen] [data-view=workflow]")
        inside = page.js("""await until(() => document.querySelector('[data-part=catalog-inside] [data-node="own:builder"]'), 15000);
            const s = document.querySelector('[data-part=catalog-inside]');
            return {hash: location.hash, head: s.querySelector('h3').textContent,
              flow: document.querySelectorAll('[data-part=catalog-graph] li').length}""")
        assert inside == {"hash": "#catalog/godogen", "head": "Inside Godogen", "flow": 7}
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings > Approval: Ask every time is chosen by default; choosing another mode saves it on the
# server and says so.
def test_settings_approval_saves_the_mode_on_the_server(journey, tmp_path):
    from harness.runtime import approval_settings

    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/approval';"
                " await until(() => document.getElementById('approval-mode-ask'), 15000); return 1")
        first = page.js("""return {checked: document.querySelector('[data-part=approval-modes] input:checked').value,
            text: document.querySelector('[data-part=approval-modes]').innerText,
            heading: document.getElementById('settings-heading').innerText}""")
        assert first["checked"] == "ask" and first["heading"] == "Approval"
        assert "R3" in first["text"] and "always ask" in first["text"]
        page.js("document.getElementById('approval-mode-auto_checks').click();"
                " await until(() => /Saved/.test(document.querySelector('[data-part=approval-status]').innerText), 15000); return 1")
        assert approval_settings.current()["mode"] == "auto_checks"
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
                " resultsPanel({run_id: 'run-r1'}, p);"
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
# takes voice), a question answered by its recommended option, the Proposed plan card with each
# entry's credit and the workflow that runs it (in words, to download), the Critic invited and
# @mentioned giving its verdict card; nothing on the page says Task Planner or offers a Designer.
# The plan's client is the fake host sessions of tests/haskap_agents in place of the session broker.
def test_new_planner_plans_invites_a_guest_and_shows_its_workflow(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from tests.haskap_agents.test_haskap_agents import CLAUDE, QUESTION, TASK, opener

    op, _made = opener([[("call", "ask_question", QUESTION), ("text", "One question.")],
                        [("call", "propose_task", TASK), ("text", "Proposed.")]],
                       [[("call", "give_verdict", {"verdict": "concerns", "summary": "Check expiry first.",
                                                    "points": ["sessions expire"]}), ("text", "ok")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    page = _page(journey, tmp_path)
    try:
        page.js("(await until(() => document.querySelector('[data-part=open-new-planner]'), 15000)).click();"
                " await until(() => document.getElementById('np-start'), 15000); return 1")
        assert page.js("return !!document.querySelector('[data-part=new-planner-form] .vc-btn')")
        page.js("""const t = document.querySelector('[data-part=new-planner-form] textarea'); t.value = 'Fix my login bug';
            document.getElementById('np-start').click();
            await until(() => document.querySelector('[data-part=np-question] [data-choice=\"0\"]'), 30000); return 1""")
        assert page.js("return location.hash").startswith("#planner/planner-")
        q = page.js("return document.querySelector('[data-part=np-question]').innerText")
        assert "Which language?" in q and "(recommended)" in q
        page.js("document.querySelector('[data-part=np-question] [data-choice=\"0\"]').click();"
                " await until(() => document.querySelector('#plan-card[data-flow=host] [data-part=plan-steps] li')"
                "   && !document.querySelector('[data-part=agent-conversation]').innerText.includes('Working…'), 30000);"
                " await until(() => document.querySelector('#plan-card[data-flow=host] [data-part=plan-steps] li'), 30000);"
                " (await until(() => document.querySelector('[data-guest=critic] [data-part=np-invite]'), 15000)).click();"
                " await until(() => document.querySelector('[data-guest=critic] [data-part=np-dismiss]'), 15000); return 1")
        # The proposed task and plan: the Proposed plan card, each step's entry with its credit.
        # The card fills from its start form once the turn's last redraw is in.
        task = page.js("return (await until(() => { const c = document.getElementById('plan-card');"
                       " return c && c.innerText.includes('Start run') && c; }, 30000)).innerText")
        assert "Fix the login bug" in task and "Superpowers" in task and "Start run" in task
        # The workflow that runs the plan, made with it: its steps in words, Haskap's checks, your
        # decision, and a download. No Designer to ask.
        flow = page.js("return document.querySelector('#plan-card [data-part=plan-workflow]').innerText")
        assert "Haskap's checks" in flow and "Your decision" in flow and "Download workflow" in flow, flow
        assert "you ask for changes: back to 1" in flow, flow
        assert not page.js("return !!document.getElementById('np-design')")
        assert page.js("return document.getElementById('title').textContent") == "Haskap"
        # The conversation's chat box is the composer.
        page.js("""await until(() => !document.getElementById('send').disabled, 15000);
            const box = document.getElementById('input');
            box.value = '@Critic is this sound?'; box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-verdict]'), 30000); return 1""")
        card = page.js("const c = document.querySelector('[data-part=np-verdict]'); return [c.dataset.verdict, c.innerText]")
        assert card[0] == "concerns" and "Check expiry first." in card[1]
        said = page.js("return document.querySelector('[data-part=agent-conversation]').innerText")
        assert "Task Planner" not in said and "Designer" not in said, said
        assert "Haskap" in said
        page.size(390, 844)
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()
