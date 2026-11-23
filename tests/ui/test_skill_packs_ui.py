# tests/ui/test_skill_packs_ui.py
# Purpose: Skill packs made understandable and usable, in a real Chrome at 1280 px and 390 px, light
#   and dark: a skill pack's View workflow has Use it (Ask Haskap to use it puts "Use <pack> to " in a
#   new conversation's box, unsent, the cursor at its end; Make an agent with it and Add to a workflow
#   open New agent and New workflow with the pack chosen); a pack not installed says so and offers
#   Install first, its ways on once installed; New agent and New workflow open with Haskap's own
#   message at once, with no model request, naming the chosen pack, and a suggestion sends as the
#   person's message; the Catalog's All · Agents · Skill packs keeps each shelf's groups and star
#   order and is remembered by the browser (and works with storage closed); an agent of the
#   person's View agent lists its skills with pack, licence and risk; Help has Skill packs.
# Used by: pytest browser runs. Packs are installed for the test only
#   (tests/support/skill_packs.py); the host session is scripted (no provider is contacted).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.shots import shots_folder
from tests.support.skill_packs import install_packs

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("skill-packs")
PREMORTEM = "---\nname: premortem\ndescription: Run a premortem.\n---\n# Premortem\n"
SIZES = ((1280, 900), (390, 844))
# Records every request the page makes (method, address), from now on.
RECORD = """if (!window.__reqs) { window.__reqs = []; const f = window.fetch.bind(window);
  window.fetch = (u, o) => { window.__reqs.push([((o && o.method) || 'GET').toUpperCase(), String(u)]); return f(u, o); }; }
  window.__reqs.length = 0; return 1"""
OVERFLOW = "return document.documentElement.scrollWidth - innerWidth"


# The start page's steps done (GitHub connected, a repository chosen: stand-ins, nothing reaches
# GitHub), so New workflow's box takes a message.
@pytest.fixture(autouse=True)
def steps(monkeypatch):
    from harness.ui import server

    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)


# Premortem installed, Plan Critique and every other pack not; Haskap on the Claude plan's own
# client, its session scripted and recorded (made: the sessions opened, so none before a send).
@pytest.fixture
def world(journey, monkeypatch, tmp_path):
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from harness.ui import plan_runs
    from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

    install_packs(monkeypatch, tmp_path, {"premortem": {"premortem": PREMORTEM}})
    op, made = opener([[("text", "What should it check?")]], [[("text", "Which steps?")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    monkeypatch.setattr(plan_runs, "catalog_connection", lambda selected: {"connection": CLAUDE, "why": ""})
    return {"journey": journey, "made": made}


# Waits (at most 30 s) until Haskap's first turn has opened its scripted session and been told its
# prompt (the turn runs in the background after the send). Returns: what it was told first.
def _told(world) -> str:
    import time

    end = time.monotonic() + 30
    while time.monotonic() < end:
        made = world["made"]
        if made and made[0].texts:
            return made[0].texts[0]
        time.sleep(0.1)
    raise AssertionError("Haskap's first turn did not start")


def _page(world, tmp_path, at="/#catalog", width=1280, height=900):
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    signin.open_signed_in(page, world["journey"], at)
    page.js(RECORD)
    return page


# Opens entry eid's View workflow on the Catalog and waits for its Use it.
def _use_it(page, eid: str) -> dict:
    return page.js(f"""location.hash = '#catalog/{eid}';
        await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry="{eid}"] [data-part=catalog-use] button'), 15000);
        const u = document.querySelector('[data-part=catalog-use]');
        return {{text: u.innerText, buttons: [...u.querySelectorAll('button')].map(b => [b.dataset.part, b.innerText, b.disabled]),
          overflow: document.documentElement.scrollWidth - innerWidth}}""")


# The opening on the new conversation's page, once drawn: whether the start page's heading, logo
# or idea cards show (none should), its words (a Haskap message: who, Haskap's mark), the examples
# written into it (its last list, under For example), and the requests the page made.
def _opening(page) -> dict:
    return page.js("""await until(() => view.kind === 'none'
          && document.querySelector('[data-part=np-opening] [data-part=np-opening-text]'), 15000);
        const o = document.querySelector('[data-part=np-opening]'), m = o.querySelector('.np-msg');
        const shown = s => { const e = document.querySelector(s); return !!e && !!e.offsetParent; };
        return {heading: shown('[data-part=greeting]'), logo_hero: shown('.welcome-logo'), steps: shown('[data-part=first-run-steps]'),
          cards: shown('[data-part=prompt-ideas]') || !!o.querySelector('button'),
          who: m.dataset.who, name: m.querySelector('.np-who').innerText, logo: m.hasAttribute('data-logo'),
          text: o.querySelector('[data-part=np-opening-text]').innerText,
          ideas: [...([...o.querySelectorAll('[data-part=np-opening-text] ul')].pop() || {querySelectorAll: () => []}).querySelectorAll('li')].map(li => li.innerText),
          hint: document.getElementById('hint').innerText, placeholder: document.getElementById('input').placeholder,
          reqs: window.__reqs.slice(), overflow: document.documentElement.scrollWidth - innerWidth}""")


# Replies to the opening as a person would: types the words in the box and presses Send.
def _reply(page, words: str) -> None:
    page.js(f"""const i = document.getElementById('input'); i.value = {words!r};
        i.dispatchEvent(new Event('input', {{bubbles: true}})); return 1""")
    page.js("await until(() => !document.getElementById('send').disabled, 15000); return 1")
    page.click("#send")


# Use it on an installed pack: Ask Haskap to use it types "Use Premortem to " in a new conversation's
# box (unsent, the cursor at its end); Make an agent with it opens New agent with Haskap's opening
# naming Premortem at once, as an ordinary first message (no heading or cards), with no model
# request; the person's reply is kept after Haskap's opening; Add to a workflow opens New workflow naming it.
def test_use_it_on_an_installed_pack(world, tmp_path):
    from harness.haskap_agents import planner

    page = _page(world, tmp_path)
    try:
        use = _use_it(page, "premortem")
        assert [b[0] for b in use["buttons"]] == ["catalog-use-ask", "catalog-use-agent", "catalog-use-workflow"]
        assert [b[1] for b in use["buttons"]] == ["Ask Haskap to use it", "Make an agent with it", "Add to a workflow"]
        assert not any(b[2] for b in use["buttons"]) and "isn’t installed" not in use["text"], use
        page.click("[data-part=catalog-use-ask]")
        ask = page.js("""await until(() => view.kind === 'none' && document.getElementById('input').value, 15000);
            const i = document.getElementById('input');
            return {value: i.value, at: [i.selectionStart, i.selectionEnd], focus: document.activeElement === i,
              pop: !!document.querySelector('.modal.cat-pop'), hash: location.hash,
              sent: window.__reqs.filter(r => r[0] === 'POST' && /\\/api\\/agents/.test(r[1]))}""")
        assert ask["value"] == "Use Premortem to " and ask["at"] == [17, 17] and ask["focus"], ask
        assert not ask["pop"] and not ask["sent"], ask
        # Make an agent with it.
        page.js("document.getElementById('input').value = ''; document.getElementById('input').dispatchEvent(new Event('input')); window.__reqs.length = 0; return 1")
        _use_it(page, "premortem")
        page.click("[data-part=catalog-use-agent]")
        o = _opening(page)
        assert not o["heading"] and not o["logo_hero"] and not o["cards"] and not o["steps"], o
        assert o["who"] == "planner" and o["name"] == "Haskap" and o["logo"], o
        assert o["text"].startswith("I'm Haskap. I can make an agent that uses Premortem."), o
        assert len(o["ideas"]) == 3 and all("Premortem" in x for x in o["ideas"]), o["ideas"]
        assert [r for r in o["reqs"] if "/api/agents/opening" in r[1]] == [["GET", "/api/agents/opening?for=agent&pack=premortem"]], o["reqs"]
        assert not [r for r in o["reqs"] if r[0] == "POST"], o["reqs"]
        assert world["made"] == [], "no model request before the person sends"
        _reply(page, o["ideas"][0])
        cid = page.js("""await until(() => view.kind === 'planner' && view.id, 30000); return view.id""")
        sent = page.js("return window.__reqs.filter(r => r[0] === 'POST').map(r => r[1])")
        assert "/api/agents/planner" in sent, sent
        page.js("""await until(() => document.querySelectorAll('.np-msgs > .np-msg').length >= 2, 30000); return 1""")
        conv = planner._load(planner.Planner, cid, None).doc
        assert [m["who"] for m in conv["messages"][:2]] == ["planner", "person"]
        # Kept as the server wrote it (Markdown); the page drew the same words.
        kept = conv["messages"][0]["text"]
        assert conv["messages"][0]["opening"] and kept.startswith("I'm Haskap. I can make an agent that uses Premortem.")
        assert kept.endswith("\n".join("- " + x for x in o["ideas"])), kept
        assert conv["messages"][1]["text"] == o["ideas"][0] and conv["pack"] == "premortem"
        assert "The person chose the skill pack Premortem" in _told(world)
        # Add to a workflow.
        page.js("window.__reqs.length = 0; return 1")
        _use_it(page, "premortem")
        page.click("[data-part=catalog-use-workflow]")
        w = _opening(page)
        # GitHub connected and a repository chosen: no start steps under the opening.
        assert not w["steps"], w
        assert not w["heading"] and not w["cards"] and w["text"].startswith(
            "I'm Haskap. A workflow is a set of steps you can run again. Each step is a project from the catalog, a skill pack, or one of your own agents. "
            "I'll build it around Premortem"), w
        assert all("Premortem" in x for x in w["ideas"]) and "Workflows tab" in w["hint"], w
        assert not page.errors, page.errors
    finally:
        page.close()


# Use it on a pack not installed: it says so with its size and offers Install first; the three ways
# are off until it is installed, then on (the Catalog's own install, here a stand-in that installs).
def test_use_it_on_a_pack_not_installed(world, monkeypatch, tmp_path):
    from harness.entries import install_queue

    def request(eid):
        install_packs(monkeypatch, tmp_path / "now", {"premortem": {"premortem": PREMORTEM},
                                                       eid: {"red-team-review": "# R\n"}})
        return 200, {"entry": eid, "state": "installed"}

    monkeypatch.setattr(install_queue, "request", request)
    page = _page(world, tmp_path)
    try:
        use = _use_it(page, "plan-critique")
        assert "Plan Critique isn’t installed yet" in use["text"] and "Install it first to use it." in use["text"], use
        parts = {b[0]: b[2] for b in use["buttons"]}
        assert parts == {"catalog-use-install": False, "catalog-use-ask": True, "catalog-use-agent": True,
                         "catalog-use-workflow": True}, use
        page.click("[data-part=catalog-use-install]")
        after = page.js("""await until(() => !document.querySelector('[data-part=catalog-use-install]')
              && document.querySelector('[data-part=catalog-use-ask]:not(:disabled)'), 15000);
            const u = document.querySelector('[data-part=catalog-use]');
            return {buttons: [...u.querySelectorAll('button')].map(b => [b.dataset.part, b.disabled]),
              card: document.querySelector('[data-part=catalog-card][data-entry="plan-critique"]').dataset.installed}""")
        assert after["buttons"] == [["catalog-use-ask", False], ["catalog-use-agent", False],
                                    ["catalog-use-workflow", False]], after
        assert after["card"] == "true", after
        # A pack with no skills an agent can carry: Make an agent with it is off, said why.
        marp = page.js("""location.hash = '#catalog/marp';
            await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry="marp"] [data-part=catalog-use-agent]'), 15000);
            const b = document.querySelector('[data-part=catalog-use-agent]'); return [b.disabled, b.title]""")
        assert marp[0] and "has no skills an agent can carry" in marp[1], marp
        assert not page.errors, page.errors
    finally:
        page.close()


# New agent and New workflow on Agents and workflows open with Haskap's own message at once (no
# model request; only GET /api/agents/opening) as an ordinary first message with three examples
# written in; a reply on New workflow goes with the workflow intent.
def test_new_agent_and_new_workflow_open_with_haskaps_message(world, tmp_path):
    page = _page(world, tmp_path, "/#agent-profiles")
    try:
        page.js("await until(() => document.getElementById('agents-new-main'), 30000); window.__reqs.length = 0; return 1")
        page.click("#agents-new-main")
        a = _opening(page)
        assert not a["heading"] and not a["logo_hero"] and not a["cards"], a
        assert a["text"].startswith("I'm Haskap. I can make an agent for a job you do often."), a
        assert "Premortem" in a["text"] and len(a["ideas"]) == 3, a
        assert a["placeholder"].startswith("Describe the agent you want") and "Haskap makes it" in a["hint"], a
        assert [r[1] for r in a["reqs"] if "/api/agents/" in r[1] and "opening" in r[1]] == ["/api/agents/opening?for=agent"], a["reqs"]
        assert not [r for r in a["reqs"] if r[0] == "POST"] and world["made"] == [], a["reqs"]
        # New conversation leaves New agent's intent: an ordinary conversation, no opening.
        page.click("#newchat")
        out = page.js("""await until(() => !document.querySelector('[data-part=np-opening]'), 10000);
            return {intent: npNewIntent, placeholder: document.getElementById('input').placeholder}""")
        assert out["intent"] == "" and not out["placeholder"].startswith("Describe the agent"), out
        page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('aw-tab-workflows'), 30000); return 1")
        page.click("#aw-tab-workflows")
        page.js("window.__reqs.length = 0; return 1")
        page.click("#agents-new-main")
        w = _opening(page)
        # GitHub connected and a repository chosen: no start steps under the opening.
        assert not w["steps"], w
        assert not w["heading"] and not w["cards"] and w["text"].startswith(
            "I'm Haskap. A workflow is a set of steps you can run again. Each step is a project from the catalog, a skill pack, or one of your own agents."), w
        assert len(w["ideas"]) == 3 and w["placeholder"].startswith("Describe the workflow you want"), w
        assert not [r for r in w["reqs"] if r[0] == "POST"] and world["made"] == [], w["reqs"]
        _reply(page, w["ideas"][0])
        page.js("await until(() => view.kind === 'planner' && view.id, 30000); return 1")
        told = _told(world)
        # Haskap is told to propose a reusable workflow, not a task (workflow_recipes).
        assert "they want a workflow they can use again" in told and w["ideas"][0] in told
        assert "propose_reusable_workflow (not propose_task)" in told
        assert not page.errors, page.errors
    finally:
        page.close()


# The Catalog's All · Agents · Skill packs: Skill packs shows only packs, with its one line, each
# shelf's groups and star order kept (the server's order), tab counts of what shows, shelves with
# none hidden; Agents shows none; the choice is remembered across a reload, and with storage closed
# to the page the filter still works and nothing breaks.
def test_the_catalog_filter_keeps_groups_and_star_order(world, tmp_path):
    page = _page(world, tmp_path)
    try:
        read = """await until(() => document.querySelector('[data-part=catalog-filter] [aria-pressed=true]'), 15000);
            const kinds = Object.fromEntries(catalogData.entries.map(e => [e.id, e.kind]));
            const shelves = [...document.querySelectorAll('[data-part=catalog-shelf]')];
            return {pressed: document.querySelector('[data-part=catalog-filter] [aria-pressed=true]').dataset.filter,
              note: document.querySelector('[data-part=catalog-filter-note]').innerText,
              seg: [...document.querySelectorAll('[data-part=catalog-filter] button')].map(b => b.innerText),
              shown: shelves.map(s => [s.dataset.shelf, [...s.querySelectorAll('.cat-grid:not([hidden])')].map(g =>
                [g.dataset.group || '', [...g.querySelectorAll('[data-part=catalog-card]:not([hidden])')].map(c => c.dataset.entry)])]),
              tabs: [...document.querySelectorAll('[data-part=catalog-tabs] [role=tab]')].map(t => [t.dataset.tab, t.hidden, t.querySelector('.tab-count').innerText]),
              order: catalogData.shelves.map(s => [s.id, s.groups.map(g => [g.id, g.entries.filter(i => kinds[i] === 'skill-pack')])]),
              kinds, overflow: document.documentElement.scrollWidth - innerWidth}"""
        first = page.js(read)
        assert first["pressed"] == "all" and first["seg"] == ["All", "Agents", "Skill packs"] and not first["note"], first
        page.click("[data-part=catalog-filter] [data-filter=packs]")
        packs = page.js(read)
        assert packs["pressed"] == "packs"
        assert packs["note"] == ("Skills teach an agent how to do something. Haskap picks them for you, "
                                 "or you can build an agent with them."), packs
        got = {s: groups for s, groups in packs["shown"]}
        want = {s: [[g, ids] for g, ids in groups if ids] for s, groups in packs["order"] if s in got}
        assert got == want, (got, want)
        assert all(packs["kinds"][i] == "skill-pack" for groups in got.values() for _g, ids in groups for i in ids)
        # Every skill pack in the catalog, each once (36 when this was written; packs added
        # since, such as the 2026-11-19 ones, count too).
        shown = [i for groups in got.values() for _g, ids in groups for i in ids]
        assert sorted(shown) == sorted(i for i, k in packs["kinds"].items() if k == "skill-pack"), shown
        assert len(shown) >= 36, shown
        for tab, hidden, count in packs["tabs"]:
            n = sum(len(ids) for _g, ids in got[tab])
            assert hidden == (n == 0) and count == f"({n})", (tab, hidden, count)
        page.click("[data-part=catalog-filter] [data-filter=agents]")
        agents = page.js(read)
        assert not [i for _s, groups in agents["shown"] for _g, ids in groups for i in ids
                    if agents["kinds"][i] == "skill-pack"], agents
        # Remembered by this browser: a reload opens on it.
        page.click("[data-part=catalog-filter] [data-filter=packs]")
        page.reload()
        page.js("await until(() => document.querySelector('[data-part=catalog-filter] [aria-pressed=true]'), 30000); return 1")
        assert page.js(read)["pressed"] == "packs"
        # Storage closed to the page: All, and the control still filters.
        page.js("""const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
            Storage.prototype.getItem = function (k) { if (k === 'catalog-filter') throw new Error('closed'); return get.call(this, k); };
            Storage.prototype.setItem = function (k, v) { if (k === 'catalog-filter') throw new Error('closed'); return set.call(this, k, v); };
            location.hash = '#help'; await until(() => document.getElementById('help-heading'), 15000);
            location.hash = '#catalog'; return 1""")
        closed = page.js(read)
        assert closed["pressed"] == "all", closed
        page.click("[data-part=catalog-filter] [data-filter=packs]")
        assert page.js(read)["pressed"] == "packs"
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent of the person's carrying skills: its View agent's Skills row lists each with its pack,
# licence and risk, the skill linked to its pack at the pinned version.
def test_the_agent_view_lists_its_skills(world, tmp_path):
    from harness.catalog import custom

    a = custom.create({"name": "Launch checker", "purpose": "Checks a launch plan.",
                       "capabilities": ["read_files"],
                       "skills": [{"entry": "premortem", "skill": "premortem"}]})
    page = _page(world, tmp_path, "/#agent-profiles")
    try:
        got = page.js(f"""(await until(() => document.querySelector('#agent-card-{a.id} [data-part=view-agent]'), 30000)).click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-skills]'), 10000);
            const m = document.querySelector('.modal.aw-doc');
            return {{rows: [...m.querySelectorAll('[data-part=agent-facts] dt')].map(d => d.innerText),
              skills: m.querySelector('[data-part=agent-skills]').innerText,
              link: m.querySelector('[data-part=agent-skill] a').href, mark: !!m.querySelector('[data-part=agent-skill] svg.gh-mark')}}""")
        assert got["rows"] == ["Runs", "Skills", "Model", "Made by"], got
        assert got["skills"] == "premortem · from Premortem · MIT · Risk: Low", got
        assert got["link"].startswith("https://github.com/PabloNAX/premortem-skill/tree/") and got["mark"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# Help has a Skills packs topic in plain words: what they are, that Haskap uses them in plans by
# itself, how to make an agent with one and add one to a workflow; its address opens it.
def test_help_has_a_skill_packs_topic(world, tmp_path):
    page = _page(world, tmp_path, "/#help/skill-packs")
    try:
        got = page.js("""await until(() => document.activeElement && document.activeElement.id === 'help-h-skill-packs', 15000);
            const s = document.getElementById('help-skill-packs');
            return {title: document.getElementById('help-h-skill-packs').innerText, text: s.innerText,
              toc: [...document.querySelectorAll('[data-part=help-toc] a')].map(a => a.innerText)}""")
        assert got["title"] == "Skill packs" and "Skill packs" in got["toc"], got
        for words in ("A skill teaches an agent how to do one job", "searches every pack’s skills and picks",
                      "Make an agent with it", "Add to a workflow", "Use it", "isn’t installed"):
            assert words in got["text"], words
        assert not page.errors, page.errors
    finally:
        page.close()


# Each place at 1280 px and 390 px, light and dark: the Catalog filtered to Skill packs, a pack's
# Use it, New agent's opening and Help's topic; nothing scrolls sideways. Screenshots with
# HASKAP_TEST_SHOTS.
def test_skill_pack_places_at_each_size_light_and_dark(world, tmp_path):
    page = _page(world, tmp_path)
    try:
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in SIZES:
                page.size(width, height)
                page.js("""location.hash = '#catalog'; await until(() => location.hash === '#catalog'
                      && !document.querySelector('.modal.cat-pop') && document.querySelector('[data-part=catalog-filter]'), 15000);
                    document.querySelector('[data-part=catalog-filter] [data-filter=packs]').click();
                    await new Promise(r => setTimeout(r, 300)); return 1""")
                assert page.js(OVERFLOW) <= 1, (scheme, width, "catalog")
                if SHOTS.name:
                    page.shot(SHOTS / f"catalog-packs-{width}-{scheme}.png")
                use = _use_it(page, "premortem")
                assert use["overflow"] <= 1, (scheme, width, "use it")
                box = page.js("""const r = document.querySelector('.modal.cat-pop .sheet').getBoundingClientRect();
                    return [r.left, innerWidth - r.right]""")
                assert box[0] >= 8 and box[1] >= 8, box
                if SHOTS.name:
                    page.shot(SHOTS / f"use-it-{width}-{scheme}.png")
                page.click("[data-part=catalog-use-agent]")
                o = _opening(page)
                assert o["overflow"] <= 1, (scheme, width, "opening")
                if SHOTS.name:
                    page.shot(SHOTS / f"new-agent-{width}-{scheme}.png")
                page.js("""location.hash = '#help/skill-packs';
                    await until(() => document.getElementById('help-h-skill-packs'), 15000); return 1""")
                assert page.js(OVERFLOW) <= 1, (scheme, width, "help")
                if SHOTS.name:
                    page.shot(SHOTS / f"help-{width}-{scheme}.png")
        assert world["made"] == [] and not page.errors, page.errors
    finally:
        page.close()
