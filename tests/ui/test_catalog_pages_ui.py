# tests/ui/test_catalog_pages_ui.py
# Purpose: Checks in a real Chrome the pages built around catalog entries: the home's "What do
#   you want to do?", the Catalog page by outcome shelf, an entry's page (credit, where it works,
#   the compute picker), Settings > Approval saving the mode on the server, the run page's
#   Results tab with each viewer (report, image, findings table, a web build in a sandboxed
#   frame, a changed file refused), and the conversation box taking voice. Nothing scrolls
#   sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_catalog_and_results import results_run
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: whether the page scrolls sideways at the current size.
def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


# The home names what people can do; the Catalog page shelves every entry by outcome; an
# entry's page has its credit, where it works per connection and a compute picker where only
# This PC can be chosen.
def test_catalog_home_shelves_and_an_entry_page(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        home = page.js("""await until(() => document.querySelector('[data-part=catalog-home]:not([hidden]) button'), 15000);
            return [...document.querySelectorAll('[data-part=catalog-home] button')].map(b => b.textContent)""")
        assert "Change my code" in home and "See the catalog" in home
        page.js("document.getElementById('nav-catalog').click();"
                " await until(() => document.querySelector('[data-part=catalog-card][data-entry=\"mini-swe-agent\"]'), 15000); return 1")
        cat = page.js("""return {hash: location.hash, current: document.getElementById('nav-catalog').getAttribute('aria-current'),
            shelves: [...document.querySelectorAll('[data-part=catalog-shelf]')].map(s => s.dataset.shelf),
            empty: (document.querySelector('[data-part=catalog-empty-shelves]') || {}).innerText || ''}""")
        assert cat["hash"] == "#catalog" and cat["current"] == "page"
        assert cat["shelves"][0] == "code" and cat["empty"].startswith("Nothing in the catalog yet")
        page.js("document.querySelector('[data-part=catalog-card][data-entry=\"mini-swe-agent\"]').click();"
                " await until(() => document.querySelector('[data-part=compute-picker] input'), 15000); return 1")
        entry = page.js("""const e = document.querySelector('[data-part=catalog-entry]');
            return {hash: location.hash,
              repo: e.querySelector('[data-part=catalog-credit] a').href,
              text: e.innerText,
              rows: [...e.querySelectorAll('[data-part=catalog-support] tr[data-connection]')].map(r => r.dataset.connection),
              steps: [...e.querySelectorAll('[data-part=catalog-graph] li')].map(l => l.dataset.step),
              compute: [...e.querySelectorAll('[data-part=compute-picker] input')].map(i => [i.value, i.disabled, i.checked])}""")
        assert entry["hash"] == "#catalog/mini-swe-agent"
        assert entry["repo"] == "https://github.com/SWE-agent/mini-swe-agent"
        assert "v2.4.6" in entry["text"] and "MIT" in entry["text"] and "R0" in entry["text"]
        assert entry["rows"][0] == "api_key" and len(entry["rows"]) == 7
        assert entry["steps"][0] == "task" and entry["steps"][-1] == "credit"
        assert entry["compute"][0] == ["local", False, True]
        assert all(disabled for _v, disabled, _c in entry["compute"][1:])
        assert "not built yet" in entry["text"]  # the GPU host
        # The conversation box takes voice: Talk beside Attach, once (page/composer_voice.js).
        assert page.js("return !!document.querySelector('#box [data-part=composer-voice] .vc-btn')"
                       " && document.querySelectorAll('[data-part=composer-voice]').length === 1")
        page.size(390, 844)
        assert not _overflows(page)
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


# The run page's Results tab shows each recorded result in its viewer: the report as text, the
# image from a blob, the SARIF findings as a table, a web build only in a sandboxed frame, and a
# file changed since it was recorded refused.
def test_results_tab_shows_each_viewer(journey, tmp_path):
    results_run(journey["state"].runs_root)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#run/run-r1/results';"
                " await until(() => document.querySelectorAll('[data-part=result]').length === 6, 20000);"
                " await until(() => document.querySelector('[data-viewer=findings] table'), 15000);"
                " await until(() => document.querySelector('[data-viewer=image] img[src^=\"blob:\"]'), 15000);"
                " return 1")
        got = page.js("""const by = v => [...document.querySelectorAll('[data-part=result][data-viewer=' + v + ']')];
            return {tab: document.getElementById('tab-results').getAttribute('aria-selected'),
              report: by('markdown')[0].querySelector('.md h1, .md h2, .md h3, .md') ? by('markdown')[0].innerText : '',
              cells: [...by('findings')[0].querySelectorAll('td')].map(t => t.innerText),
              changed: by('text')[0].innerText}""")
        assert got["tab"] == "true"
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


# Settings > Models & usage: the media connections are a Media group of their own after the model
# providers, each with its key, its switch and its status and no models to choose; the OpenAI
# card says its images use the same key; each media connection has its Help section.
def test_media_connections_are_a_group_of_their_own(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/models';"
                " await until(() => document.querySelector('#media-cards [data-part=media-route]'), 30000); return 1")
        got = page.js("""const m = document.getElementById('media-cards');
            return {ids: [...m.querySelectorAll('[data-part=media-card]')].map(c => c.id),
              inModels: [...document.querySelectorAll('#provider-cards [data-part=provider-card]')].map(c => c.id),
              switches: m.querySelectorAll('button[role=switch]').length,
              keys: [...m.querySelectorAll('[data-part=media-route]')].map(r => !!r.querySelector('[id^=keyform-], [id^=key-], [id^=replace-], button')),
              models: m.querySelectorAll('[data-part=model-state]').length,
              heading: document.getElementById('media-heading').innerText,
              openai: (document.querySelector('#provider-openai [data-part=openai-images-note]') || {}).innerText || '',
              help: ['provider-fal', 'provider-replicate', 'provider-elevenlabs'].every(id => HELP.some(x => x.id === id))}""")
        assert got["ids"] == ["provider-fal", "provider-replicate", "provider-elevenlabs"], got
        assert not set(got["ids"]) & set(got["inModels"])
        assert got["switches"] == 3 and all(got["keys"]) and got["models"] == 0
        assert got["heading"] == "Media" and "same OpenAI API key" in got["openai"] and got["help"]
        assert not page.errors, page.errors
    finally:
        page.close()


# The Task Planner of the catalog: opened from the home, started with a request (its box
# takes voice), a question answered by its recommended option, the Proposed plan card with each
# entry's credit, the Critic invited and @mentioned giving its verdict card, and a Designer conversation
# from the plan with its workflow to download. The plan's client is the fake host sessions of
# tests/haskap_agents in place of the session broker.
def test_new_planner_plans_invites_a_guest_and_designs(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from tests.haskap_agents.test_haskap_agents import CLAUDE, QUESTION, TASK, opener

    op, _made = opener([[("call", "ask_question", QUESTION), ("text", "One question.")],
                        [("call", "propose_task", TASK), ("text", "Proposed.")]],
                       [[("call", "give_verdict", {"verdict": "concerns", "summary": "Check expiry first.",
                                                    "points": ["sessions expire"]}), ("text", "ok")]],
                       [[("text", "Here is the workflow.")]])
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
        # The conversation's chat box is the composer.
        page.js("""await until(() => !document.getElementById('send').disabled, 15000);
            const box = document.getElementById('input');
            box.value = '@Critic is this sound?'; box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-verdict]'), 30000); return 1""")
        card = page.js("const c = document.querySelector('[data-part=np-verdict]'); return [c.dataset.verdict, c.innerText]")
        assert card[0] == "concerns" and "Check expiry first." in card[1]
        page.js("(await until(() => document.getElementById('np-design'), 15000)).click();"
                " await until(() => location.hash.startsWith('#planner/designer-')"
                " && document.querySelector('[data-part=np-workflow] pre'), 30000); return 1")
        wf = page.js("return document.querySelector('[data-part=np-workflow]').innerText")
        assert "haskap-host/1" in wf and "Download workflow" in wf
        page.size(390, 844)
        assert not _overflows(page)
        assert not page.errors, page.errors
    finally:
        page.close()
