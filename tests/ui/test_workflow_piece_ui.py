# tests/ui/test_workflow_piece_ui.py
# Purpose: Checks reusable workflows on the real page, in Chrome at a desktop's width and a
#   phone's (390 px), light and dark: the workflow Haskap proposes is its own piece of its reply
#   (page/new_planner.js npWorkflowPiece): a Workflow tag, its name and description, Haskap's own
#   workflow graph with the very same DOM as the Proposed plan card's (page/plan.js
#   hostWorkflowGraphInto: the same toolbar, with Download workflow, and Key), "Each time, it asks
#   for" with its inputs, Save workflow and Change it, and no goal, kill criteria or Start run;
#   saved, it says "✓ Saved · Open in Workflows" and the conversation says it was saved and where.
#   The plan card's Save as workflow saves its workflow the same way. The Workflows tab lists only
#   saved and imported workflows (never a conversation's plan that was not saved), with what each
#   asks for, and a card opens its graph. A plan made from a saved workflow says "From your
#   workflow <name>" under its title, linked to it on the Workflows tab. Nothing scrolls sideways.
# Used by: pytest browser runs. Haskap's turns are the fake host sessions of tests/haskap_agents
#   calling its real tools; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "workflow-piece" folder).

from __future__ import annotations

import pytest

from harness.haskap_agents import planner
from harness.record import saved_workflows as sw
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.haskap_agents.test_workflow_recipes import RECIPE, STEPS, USE
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_plan_graph import OWN
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("workflow-piece")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}

# The graph's DOM in a box: its host's parts, its toolbar's buttons (id, words, shown), its Key
# and its status chip; and its Download workflow.
SIG = """const sig = box => { const g = box.querySelector('[data-part=plan-workflow-graph]');
  if (!g) return null;
  const host = g.querySelector('.g-host');
  return {box: g.className, host: host ? [...host.children].map(k => k.className) : [],
          tools: [...g.querySelectorAll('.g-tools > button')].map(b => b.id.replace(/^.*?graph-/, 'graph-') + ':' + b.textContent.trim() + ':' + b.hidden),
          key: [...g.querySelectorAll('summary')].map(s => s.textContent.trim()),
          svg: !!g.querySelector('.g-canvas svg'),
          download: !!g.querySelector('.g-tools [data-part=plan-workflow-download]')}; };"""
PIECE = SIG + """
const p = document.querySelector('[data-part=np-workflow]'), c = document.getElementById('plan-card');
p.scrollIntoView({block: 'start'});
return {piece: sig(p), card: sig(c), text: p.innerText,
        tag: p.querySelector('[data-part=np-workflow-kind]').innerText,
        title: p.querySelector('h3').innerText,
        sub: (p.querySelector('[data-part=np-workflow-description]') || {}).innerText || '',
        chips: [...p.querySelectorAll('[data-part=np-workflow-input]')].map(x => x.innerText.trim()),
        buttons: [...p.querySelectorAll('[data-part=np-workflow-actions] button')].map(b => b.innerText.trim()),
        start: !!p.querySelector('#plan-start, [data-part=plan-start]'),
        inReply: p.previousElementSibling && p.previousElementSibling.dataset.who,
        cardSave: (c.querySelector('[data-part=plan-save-workflow-button]') || {}).innerText || '',
        wide: document.documentElement.scrollWidth, win: innerWidth,
        bg: getComputedStyle(p).backgroundColor}"""


def _media(page, scheme: str) -> None:
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": scheme}])


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Every entry counts as installed here: what is installed is this computer's, not the test's.
@pytest.fixture
def here(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    return world


def _light(rgb: str) -> int:
    import re

    return sum(int(x) for x in re.findall(r"\d+", rgb)[:3])


# The piece draws the plan card's own graph (the same DOM), its inputs as chips, Save workflow and
# Change it, and no Start run, goal or kill criteria; Save workflow saves it ("✓ Saved · Open in
# Workflows", and Haskap's line says where); the plan card's Save as workflow saves the plan's;
# Open in Workflows opens the Workflows tab with its graph. Light and dark; nothing too wide.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_workflow_piece_draws_the_plans_graph_and_saves(here, tmp_path, size):
    from tests.support.browser import Page

    op, _made = opener([[("call", "propose_task", TASK),
                         ("call", "propose_reusable_workflow", RECIPE),
                         ("text", "Here's the workflow. Each time it's used, it asks what to fix.")]])
    v = planner.start("A workflow that builds a fix and scans it for secrets", CLAUDE, opener=op)
    assert v["recipe"]["version"] == 1 and v["task"]["version"] == 1, v.get("error")
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, here, f"/#planner/{v['id']}")
        page.js("""await until(() => document.querySelector('[data-part=np-workflow] [data-part=plan-workflow-graph] svg')
              && document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 60000);
            await new Promise(r => setTimeout(r, 800)); return 1""", timeout=90)
        light = page.js(PIECE)
        _shot(page, f"piece-light-{size}.png")
        _media(page, "dark")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        dark = page.js(PIECE)
        _shot(page, f"piece-dark-{size}.png")
        _media(page, "light")
        # Change it: the chat box, ready for the change; nothing is sent.
        change = page.js("""document.querySelector('[data-part=np-workflow-change]').click();
            await new Promise(r => setTimeout(r, 200));
            return {box: document.getElementById('input').value, focused: document.activeElement.id}""")
        page.js("const i = document.getElementById('input'); i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); return 1")
        page.js("""document.querySelector('[data-part=np-workflow-save]').click();
            await until(() => document.querySelector('[data-part=np-workflow] [data-part=workflow-saved]'), 20000); return 1""")
        saved = page.js("""const p = document.querySelector('[data-part=np-workflow]');
            return {line: p.querySelector('[data-part=workflow-saved]').innerText.trim(),
                    save: !!p.querySelector('[data-part=np-workflow-save]'),
                    said: [...document.querySelectorAll('.np-msg[data-who=haskap]')].map(m => m.innerText)}""")
        _shot(page, f"piece-saved-{size}.png")
        # Saving the piece refreshes the conversation, and the plan card fills again: wait for it.
        page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-save-workflow-button]'), 20000);
            document.querySelector('#plan-card [data-part=plan-save-workflow-button]').click();
            await until(() => document.querySelector('#plan-card [data-part=workflow-saved]'), 20000); return 1""")
        card_saved = page.js("""const s = document.querySelector('#plan-card [data-part=plan-save-workflow]');
            s.scrollIntoView({block: 'center'}); return s.innerText.trim()""")
        _shot(page, f"plan-saved-{size}.png")
        page.js("""document.querySelector('[data-part=np-workflow] [data-part=workflow-saved-open]').click();
            await until(() => document.querySelector('.modal.aw-graph [data-part=workflow-graph] svg')
              && document.getElementById('aw-tab-workflows'), 30000); return 1""")
        opened = page.js("""return {tab: document.getElementById('aw-tab-workflows').getAttribute('aria-selected'),
            title: document.querySelector('.modal.aw-graph').innerText.split('\\n')[0],
            cards: [...document.querySelectorAll('#aw-workflows [data-part=workflow-card] h3')].map(h => h.innerText),
            facts: [...document.querySelectorAll('#aw-workflows [data-part=workflow-card-facts]')].map(p => p.innerText)}""")
        _shot(page, f"workflows-graph-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for got in (light, dark):
        # The same graph as the plan card's: the same parts, toolbar and Key.
        assert got["piece"] and got["piece"] == got["card"], (got["piece"], got["card"])
        assert got["piece"]["svg"] and got["piece"]["download"]
        assert any(t.startswith("graph-fit:Fit") for t in got["piece"]["tools"]), got["piece"]
        assert any(t.startswith(("graph-export:Export PNG", "graph-export:PNG"))
                   for t in got["piece"]["tools"]), got["piece"]
        assert got["wide"] <= got["win"] + 1, (got["wide"], got["win"])
    assert light["tag"].strip().lower() == "workflow" and light["title"] == RECIPE["name"]
    assert light["sub"] == RECIPE["description"]
    assert light["chips"] == ["What to fix", "Repository · The chosen project"], light["chips"]
    assert light["buttons"] == ["Save workflow", "Change it"], light["buttons"]
    assert not light["start"] and "Start run" not in light["text"], light["text"]
    for word in ("Goal", "Kill", "kill criteria", "Stop if"):
        assert word not in light["text"], (word, light["text"])
    assert light["inReply"] == "planner", "the piece is part of Haskap's reply"
    assert light["cardSave"] == "Save as workflow"
    assert _light(dark["bg"]) < _light(light["bg"]), (light["bg"], dark["bg"])
    assert change["box"] == "Change the workflow: " and change["focused"] == "input", change
    assert saved["line"] == "✓ Saved · Open in Workflows" and not saved["save"], saved
    assert not any("as your workflow" in s for s in saved["said"]), saved["said"]
    assert card_saved == "✓ Saved · Open in Workflows", card_saved
    rows = sw.listing()
    assert sorted(r["source"]["from"] for r in rows) == ["plan", "proposal"], rows
    assert opened["tab"] == "true" and opened["title"].startswith(RECIPE["name"]), opened
    assert sorted(opened["cards"]) == sorted(["Build and scan until clean", "Fix the login bug"])
    assert "Asks for: What to fix, Repository · Not used yet" in opened["facts"], opened["facts"]


# A key in a step's words is not in what Download workflow saves, which the page says; an agent's export says where its own
# words hold one, above the file as it is, which can still be downloaded.
def test_what_looks_like_a_secret_is_left_out_of_a_workflow_and_named_in_an_agent(here, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    key = "ghp_" + "aB3d" * 9
    keyed = {**RECIPE, "steps": [{**STEPS[0], "does": f"builds the fix with {key}"}, STEPS[1]]}
    op, _made = opener([[("call", "propose_reusable_workflow", keyed), ("text", "Here's the workflow.")]])
    v = planner.start("A workflow that builds a fix", CLAUDE, opener=op)
    assert v["recipe"]["version"] == 1 and key in str(v["recipe"]["workflow"]), v.get("error")
    agent = custom.create({"name": "Planner", "template": "research", "purpose": f"Signs in with {key}."})
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        signin.open_signed_in(page, here, f"/#planner/{v['id']}")
        got = page.js("""const d = await until(() => document.querySelector('[data-part=np-workflow] [data-part=plan-workflow-download]'), 60000);
            const made = []; const was = URL.createObjectURL; URL.createObjectURL = b => { made.push(b); return was.call(URL, b); };
            d.click(); const line = await until(() => document.querySelector('[data-part=custom-note]'), 20000);
            const said = line.innerText, file = await made[0].text();
            customExport({agent: '""" + agent.id + """'}, 'Planner');
            const pre = await until(() => document.getElementById('custom-export-file'), 20000), sheet = pre.parentElement;
            const warned = [...sheet.querySelectorAll('[data-part=export-secret]')].map(p => p.innerText), above = pre.previousElementSibling.dataset.part;
            document.getElementById('custom-export-download').click(); const agent = await made[1].text();
            awExportAll(); const all = await until(() => document.querySelector('li [data-part=export-secret]'), 20000);
            return {said, file, warned, above, shown: pre.innerText, agent, all: all.innerText}""", timeout=150)
        _shot(page, "export-secret.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Left out: what looked like a secret." in got["said"], got["said"]
    assert key not in got["file"] and "[redacted" in got["file"] and '"superpowers"' in got["file"]
    line = next(n for n, x in enumerate(got["shown"].split("\n"), 1) if key in x)
    assert got["warned"] == [got["all"]] and f"has what looks like a secret on line {line}. Take it out." in got["all"]
    assert got["above"] == "export-secret" and key not in got["all"] and key in got["agent"]


# The Workflows tab lists only saved and imported workflows: a conversation's plan that was not
# saved is not on it; a card opens its graph; a plan made from a saved workflow says so under its
# title, and its link opens that workflow on the Workflows tab.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_workflows_tab_lists_saved_ones_and_a_plan_says_where_it_came_from(here, tmp_path,
                                                                               size):
    from harness.haskap_agents import workflow_recipes
    from tests.support.browser import Page

    plain, _ = opener([[("call", "propose_task", TASK), ("text", "A plan, not saved.")]])
    planner.start("Fix my login bug", CLAUDE, opener=plain)
    steps = planner.catalog_view.check_plan(STEPS, None)[0]
    rec = sw.save(workflow_recipes.workflow_of_steps(RECIPE["name"], RECIPE["description"], steps),
                  name=RECIPE["name"], description=RECIPE["description"],
                  steps=workflow_recipes.plan_steps(steps), inputs=RECIPE["inputs"])
    sw.add_imported(planner.checked({**OWN, "name": "Imported scan"})[0])
    op, _made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        "id": rec["id"], "inputs": {"What to fix": "The login form rejects valid passwords"}}}),
        ("text", "Here's the plan, from your workflow.")]])
    v = planner.start("Use Build and scan until clean to fix my login bug", CLAUDE, opener=op)
    assert v["from_workflow"]["id"] == rec["id"], v.get("error")
    page =Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, here, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-workflows'), 30000); return 1")
        page.click("#aw-tab-workflows")
        listed = page.js("""await until(() => document.querySelector('#aw-workflows [data-part=workflow-card]'), 15000);
            await new Promise(r => setTimeout(r, 800));
            return {tab: document.getElementById('aw-tab-workflows').innerText,
                    cards: [...document.querySelectorAll('#aw-workflows [data-part=workflow-card]')].map(c => [c.querySelector('h3').innerText, c.dataset.kind]),
                    facts: [...document.querySelectorAll('#aw-workflows [data-part=workflow-card-facts]')].map(p => p.innerText),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"workflows-tab-{size}.png")
        page.js("""document.querySelector('#workflow-card-""" + rec["id"] + """ .aw-does').click();
            await until(() => document.querySelector('.modal.aw-graph [data-part=workflow-graph] svg')
              && document.getElementById('aw-tab-workflows'), 30000); return 1""")
        graph = page.js("""const m = document.querySelector('.modal.aw-graph'), t = m.innerText.split('\\n')[0];
            [...m.querySelectorAll('button')].find(b => b.innerText.trim() === 'Close').click();
            await until(() => !document.querySelector('.modal.aw-graph'), 10000); return t""")
        page.js(f"location.hash = '#planner/{v['id']}'; return 1")
        page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-from-workflow]')
              && document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 60000); return 1""", timeout=90)
        card = page.js("""const c = document.getElementById('plan-card');
            const kids = [...c.children].map(k => k.dataset.part || k.className);
            return {from: c.querySelector('[data-part=plan-from-workflow]').innerText.trim(), kids,
                    start: !!document.getElementById('plan-start'),
                    choice: [...c.querySelectorAll('.plan-choice label')].map(l => l.innerText.trim()),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        page.js("document.getElementById('plan-card').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"plan-from-workflow-{size}.png")
        page.js("""document.querySelector('#plan-card [data-part=plan-from-workflow-open]').click();
            await until(() => document.querySelector('.modal.aw-graph [data-part=workflow-graph] svg'), 30000);
            return 1""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert listed["tab"] == "Workflows (2)", listed
    assert listed["cards"] == [[RECIPE["name"], "saved"], ["Imported scan", "imported"]], listed
    assert "Fix the login bug" not in [c[0] for c in listed["cards"]]
    assert listed["facts"][0] == "Asks for: What to fix, Repository · Used 1 time", listed["facts"]
    assert listed["wide"] <= listed["win"] + 1
    assert graph.startswith(RECIPE["name"]), graph
    assert card["from"] == "From your workflow Build and scan until clean", card
    # The card is today's, with that line under its title.
    assert card["kids"][:2] == ["plan-hd", "plan-from-workflow"], card["kids"]
    assert card["start"] and card["wide"] <= card["win"] + 1, card
