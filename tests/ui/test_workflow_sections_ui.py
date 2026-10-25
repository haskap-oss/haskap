# tests/ui/test_workflow_sections_ui.py
# Purpose: Checks the Workflows page as one flat list of cards, in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each card's words are the catalogue's (harness/catalog/library.yaml, through /api/library); the
# page explains once, at the top, that a task's plan puts workflows in order, and no card repeats
# it. The built-in workflows are one flat list in /api/library order (its workflows, then the ones
# made agent by agent such as CAD design) — there is no category dropdown and no grouping. Each card
# is its name, one sentence, a Best for line, its Limits and Different from lines where the catalogue
# gives them, and its two actions, with the actions on one line at the card's foot. The search box
# filters the cards and is kept on the way back from a workflow. By keyboard, Tab reaches the
# Built-in workflows tab, the search, Create workflow, Import and then each card's actions in order,
# Enter opens its workflow (roles, inputs, outputs, completion) and the way back returns to the card.
# A stack across categories is added from the page and previewed as one plan. Nothing runs off the
# side at desktop or phone size. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import time

import pytest

from harness.ui import team
from harness.workflow import blueprints as bp
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_stack_ui import (  # noqa: F401 - the shared world and its counters
    SIZES,
    ZERO,
    _model_requests,
    _page,
    _task,
    _wait_rows,
    world,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("workflow-sections-ui")
# Every card in page order, with its words and actions.
CARDS = """await until(() => document.getElementById('workflow-cards'), 30000);
  return [...document.querySelectorAll('[data-part=workflow-card]')].map(c => ({
    id: c.id, text: c.innerText,
    summary: (c.querySelector('[data-part=workflow-summary]') || {}).innerText || '',
    best: (c.querySelector('[data-part=best-for]') || {}).innerText || '',
    limits: (c.querySelector('[data-part=workflow-limits]') || {}).innerText || '',
    differs: (c.querySelector('[data-part=workflow-differs]') || {}).innerText || '',
    controls: [...c.querySelectorAll('a,button')].map(x => x.textContent)}))"""
# The cards shown now (not hidden), the search box's value and the filter's status line.
VISIBLE = """return {cards: [...document.querySelectorAll('[data-part=workflow-card]')]
    .filter(c => c.getClientRects().length).map(c => c.id.slice('wcard-'.length)),
  status: document.getElementById('workflow-filter-status').innerText,
  q: document.getElementById('workflow-search').value,
  sw: document.documentElement.scrollWidth, w: innerWidth}"""
# Each card's box against its content: the empty room between the last line
# of text and the actions, the actions' places, the card's padding.
GEOMETRY = """const out = [];
  for (const c of document.querySelectorAll('[data-part=workflow-card]')) {
    const r = c.getBoundingClientRect(), best = c.querySelector('.tcard-acts').previousElementSibling.getBoundingClientRect();
    const acts = [...c.querySelectorAll('.tcard-acts > *')].map(b => b.getBoundingClientRect());
    const cs = getComputedStyle(c);
    out.push({id: c.id, top: Math.round(r.top), height: r.height, gap: acts[0].top - best.bottom,
      below: r.bottom - acts[0].bottom, actTop: acts.map(a => Math.round(a.top)), actH: acts.map(a => Math.round(a.height)),
      pad: [cs.paddingTop, cs.paddingRight, cs.paddingBottom, cs.paddingLeft].join(' '),
      right: r.right, sw: document.documentElement.scrollWidth});
  }
  return {cards: out, width: innerWidth};"""


# Returns: The entries of category c: its blueprints, then Haskap's workflows made agent by agent
#   (CAD design). Used to look a card's catalogue words up by id, not for page order.
def _entries(c: dict) -> list[dict]:
    return c["workflows"] + c["steps_workflows"]


# Returns: Every workflow id in the exact order the flat page shows them — /api/library's workflows
#   (the blueprints) first, then the ones made agent by agent (steps_workflows: CAD design,
#   Security testing). The page renders [...d.workflows, ...d.steps_workflows].
def _flat_ids() -> list[str]:
    cats = bp.library_categories()
    return [t["id"] for t in team.components_library(cats)] + \
           [t["id"] for t in team.steps_library(cats)]


# Returns: The full description of workflow wid (a blueprint's purpose, else the record's).
def _purpose(wid: str) -> str:
    from harness.workflow import builtin_workflows

    w = builtin_workflows.get(wid)
    return w["description"] if w is not None else bp.blueprint(wid).purpose


# Takes a screenshot named name (a whole-page one at the width of size whole when given)
# when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name, whole=""):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.5)
    if whole:
        page.screenshot(SHOTS / name, width=SIZES[whole][0])
    else:
        page.shot(SHOTS / name)


# At desktop and phone sizes, the cards are one flat list in /api/library order, each with its
# words and two actions; composition is explained once above them, and every card has one padding,
# little empty room and its actions on one line.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_cards_are_a_flat_list_each_short_and_aligned(world, tmp_path, size):  # noqa: F811
    page = _page(world, tmp_path, size, "/#workflows")
    try:
        shown = page.js(CARDS)
        lead = page.js("return document.querySelector('#workflows-page > p.lead').innerText")
        geo = page.js(GEOMETRY)
        _shot(page, f"tplpage-flat-{size}-preview.png", whole=size)
        assert not page.errors, page.errors
    finally:
        page.quit()
    cats = bp.library_categories()
    meta = {t["id"]: t for c in cats for t in _entries(c)}
    ids = _flat_ids()
    # One flat list, in /api/library order, no category sections.
    assert [c["id"] for c in shown] == [f"wcard-{i}" for i in ids]
    for c, wid in zip(shown, ids, strict=True):
        t = meta[wid]
        assert c["summary"] == t["summary"], c
        assert c["best"].startswith("Best for") and t["best_for"] in c["best"], c
        assert c["limits"] == (f"Limits: {t['limits']}" if t["limits"] else ""), c
        assert c["differs"] == (f"Different from {bp.blueprint(t['differs']['from']).name}: "
                                f"{t['differs']['text']}" if t["differs"] else ""), c
        assert c["controls"] == ["View workflow", "View graph"], c
        # Composition is explained once, above the cards, never on one.
        assert not any(x in c["text"] for x in team.COMPONENT_OUTCOME.values()), c["text"]
        assert lead not in c["text"] and "Team: " not in c["text"]
        # The full description is View workflow's.
        assert _purpose(wid) not in c["text"]
    assert "one or more of them in the order" in lead, lead
    assert "cad-design" in ids
    cards = geo["cards"]
    assert len(cards) == len(ids)
    assert len({c["pad"] for c in cards}) == 1, "one padding for every card"
    assert all(c["sw"] <= geo["width"] and c["right"] <= geo["width"] for c in cards), "nothing runs off the side"
    for c in cards:
        # The two actions side by side, one height, on one line.
        assert len(set(c["actTop"])) == 1 and len(set(c["actH"])) == 1, c
        # No oversized empty card: little room between its words and its
        # actions (a card a row's taller neighbour stretches gets a little; Implementation's
        # options and limits lines are within it), and the actions at its foot.
        assert 0 <= c["gap"] <= (130 if size == "desktop" else 14), c
        assert c["below"] <= 18, c
    # Cards side by side share their actions' line.
    rows: dict[int, set] = {}
    for c in cards:
        rows.setdefault(c["top"], set()).add(c["actTop"][0])
    assert all(len(v) == 1 for v in rows.values()), rows
    if size == "desktop":
        assert max(len(v) for v in rows.values()) >= 1 and len(rows) < len(cards), "more than one column"


# Tab reaches the Built-in workflows tab, the search box, Create workflow and Import, and then every
# card's two actions in order;
# Enter opens the workflow in place with
# its roles, inputs, outputs and completion; browser back and the page's back button
# return focus to the card's action.
def test_by_keyboard_tab_reaches_each_cards_actions_and_enter_opens_its_workflow(world, tmp_path):  # noqa: F811
    page = _page(world, tmp_path, "desktop", "/#workflows")
    try:
        left = page.js("await until(() => document.getElementById('workflow-cards'), 30000);"
                       " document.getElementById('workflows-heading').focus();"
                       " return Math.round(document.getElementById('workflows-page').getBoundingClientRect().left)")
        order = []
        for _ in range(4 + 2 * len(_flat_ids())):
            page.press("Tab")
            order.append(page.js("return document.activeElement.id"))
        page.js("document.getElementById('view-prepare').focus(); return 1")
        page.press("Enter")
        detail = page.js("""const d = await until(() => document.getElementById('workflow-prepare'), 15000);
            return {hash: location.hash, left: Math.round(document.getElementById('workflows-page').getBoundingClientRect().left), focus: document.activeElement.id,
              team: d.querySelectorAll('[data-part=workflow-team] li').length,
              inputs: d.querySelectorAll('[data-part=blueprint-inputs] li').length,
              outputs: d.querySelectorAll('[data-part=blueprint-outputs] li').length,
              completion: d.querySelectorAll('[data-part=blueprint-completion] li').length,
              intro: document.querySelectorAll('#workflows-page > p.lead').length, text: d.innerText}""")
        _shot(page, "tplpage-workflow-desktop-preview.png")
        # Back, as the browser goes back: the list, with the card's action focused.
        page.js("history.back(); await until(() => document.getElementById('workflow-cards')"
                " && document.activeElement && document.activeElement.id === 'view-prepare', 15000); return 1")
        # And by the page's own way back, by keyboard.
        page.js("document.getElementById('view-long-horizon').focus(); return 1")
        page.press("Enter")
        page.js("await until(() => document.activeElement && document.activeElement.id === 'workflow-name'"
                " && document.getElementById('workflow-long-horizon'), 15000);"
                " document.getElementById('workflows-back').focus(); return 1")
        page.press("Enter")
        back = page.js("await until(() => document.getElementById('workflow-cards')"
                       " && document.activeElement && document.activeElement.id === 'view-long-horizon', 15000);"
                       " return location.hash")
        assert not page.errors, page.errors
    finally:
        page.quit()
    ids = _flat_ids()
    # The tab of Built-in workflows (My workflows is reached with the arrow keys), the
    # search, Create workflow and Import, then each card's two actions.
    assert order == ["wf-tab-builtin", "workflow-search", "workflow-create",
                     "workflow-import"] + [
        x for i in ids for x in (f"view-{i}", f"graph-{i}")], order
    assert detail["hash"] == "#workflows/prepare" and detail["focus"] == "workflow-name"
    # Its roles, what it uses and produces, and when it is complete.
    assert detail["team"] >= 1 and detail["inputs"] >= 1 and detail["outputs"] >= 1 and detail["completion"] >= 1, detail
    assert bp.blueprint("prepare").purpose in detail["text"]
    # Its option, said on its page.
    assert "Options" in detail["text"] and "Use helpers" in detail["text"], detail["text"]
    assert detail["left"] == left, "the workflow opens where the list was, not moved across"
    assert detail["intro"] == 0, "the page's introduction is the list's, said once"
    assert back == "#workflows"


# On a phone, a workflow's page shows its four parts without scrolling sideways.
def test_the_workflow_page_on_a_phone(world, tmp_path):  # noqa: F811
    page = _page(world, tmp_path, "phone", "/#workflows")
    try:
        page.js("await until(() => document.getElementById('workflow-cards'), 30000); return 1")
        page.click("#view-implement")
        wide = page.js("""const d = await until(() => document.querySelector('#workflow-implement ol.flow'), 15000);
            return {sw: document.documentElement.scrollWidth, w: innerWidth,
              parts: ['workflow-team', 'blueprint-inputs', 'blueprint-outputs', 'blueprint-completion']
                .filter(p => document.querySelector('#workflow-implement [data-part=' + p + ']'))}""")
        _shot(page, "tplpage-workflow-phone-preview.png")
        assert not page.errors, page.errors
    finally:
        page.quit()
    assert wide["sw"] <= wide["w"], wide
    assert len(wide["parts"]) == 4, wide


# "View graph" opens that one workflow's planned preview, closing returns focus to the
# button, and no model request is made.
def test_view_graph_opens_the_one_workflow_preview(world, tmp_path):  # noqa: F811
    page = _page(world, tmp_path, "desktop", "/#workflows")
    try:
        page.js("await until(() => document.getElementById('workflow-cards'), 30000); return 1")
        page.click("#graph-implement")
        g = page.js("""await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);
            const host = document.getElementById('plan-graph-host');
            return {title: document.getElementById('plan-graph-title').textContent,
              open: !document.getElementById('plan-graph-dialog').hidden,
              agents: [...host.querySelectorAll('.g-node[data-node^="agent:"]')].map(n => n.dataset.node),
              states: [...new Set([...host.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.state))]}""",
                    timeout=60)
        page.js("document.getElementById('plan-graph-close').click(); return 1")
        focus = page.js("return document.activeElement.id")
        assert _model_requests(world) == ZERO
    finally:
        page.quit()
    assert g["open"] and g["title"] == "Implementation" and g["states"] == ["planned"], g
    # Its options' agents are in its graph (dashed: tests/ui/test_blueprint_previews.py).
    assert {"agent:test-engineer", "agent:builder-a"} <= set(g["agents"]), g
    assert focus == "graph-implement"


# A workflow from another category added from the Workflows page is placed where it runs
# and applied, every other workflow stays offered whatever its category, and the
# three-category stack previews as one planned graph with no model request.
def test_a_stack_across_categories_is_added_from_the_page_and_previewed_as_one_plan(world, tmp_path):  # noqa: F811
    first = ["evidence-research", "long-horizon", "independent-review"]
    sid = _task(world, {"stack": first, "explanation": "Sources, then milestones, reviewed."})
    page = _page(world, tmp_path, "desktop", f"/#setup/{sid}")
    try:
        # (The independent reviews have no row: Haskap's, in every change.)
        _wait_rows(page, first[:2])
        page.click("#browse-workflows")
        page.js(f"await until(() => location.hash === '#workflows?task={sid}'"
                " && document.querySelectorAll('[data-part=workflow-card]').length, 15000); return 1")
        current = page.js("return [...document.querySelectorAll('[data-part=workflow-card][data-current=true]')].map(c => c.id)")
        page.click("#view-browser-validation")
        page.js("await until(() => document.getElementById('use-workflow'), 30000); return 1")
        page.click("#use-workflow")
        stack = ["evidence-research", "long-horizon", "browser-validation", "independent-review"]
        _wait_rows(page, stack[:3])
        offered = page.js("return [...document.querySelectorAll('#stack-add-select option')].map(o => o.value).filter(Boolean)")
        page.js("document.getElementById('view-plan-graph').click(); return 1")
        g = page.js("""await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);
            await new Promise(r => setTimeout(r, 400));
            const host = document.getElementById('plan-graph-host');
            return {stack: [...document.querySelectorAll('#plan-graph-stack li')].map(l => l.textContent),
              agents: [...host.querySelectorAll('.g-node[data-node^="agent:"]')].map(n => n.dataset.node),
              states: [...new Set([...host.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.state))]}""",
                    timeout=60)
        assert _model_requests(world) == ZERO
        assert not page.errors, page.errors
    finally:
        page.quit()
    where = {t["id"]: c["id"] for c in bp.library_categories() for t in c["workflows"]}
    assert len({where[x] for x in stack if x in where}) == 3, "three categories in one stack"
    assert sorted(current) == sorted(f"wcard-{x}" for x in first[:2])
    # Every workflow not in the stack can still be added (never a part of one).
    assert sorted(offered) == sorted(set(bp.selectable()) - set(stack)), offered
    names = {b.id: b.short or b.name for b in bp.blueprints().values()}
    assert g["stack"] == [names[x] for x in stack[:3]] and g["states"] == ["planned"], g
    assert {"agent:browser-acceptance", "agent:security-reviewer"} <= set(g["agents"]), json.dumps(g)


# Empties the search box, types words into it as the keyboard enters them, and returns VISIBLE.
def _search(page, words):
    page.js("const q = document.getElementById('workflow-search'); q.focus(); q.value = '';"
            " q.dispatchEvent(new Event('input')); return 1")
    if words:
        page.type(words)
    return page.js(VISIBLE)


# At desktop and phone sizes the search finds workflows by their card words and full description
# and says how many match; a search that matches nothing says so; the search is kept on the way
# back from a workflow; clearing it shows every card again; nothing runs off the side, and no model
# request is made.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_search_finds_workflows_by_their_words(world, tmp_path, size):  # noqa: F811
    cats = bp.library_categories()
    lib = {t["id"]: t for t in team.components_library() + team.steps_library(cats)}
    flat = _flat_ids()
    # The workflows whose served words hold every one of the search words, in page order. The
    # category title is not among a card's search words (workflowWords), so it is left out here too.
    def want(words):
        out = []
        for wid in flat:
            x = lib[wid]
            text = " ".join(filter(None, [x["name"], x["id"], x.get("short"), x["summary"],
                                          x["best_for"], x["limits"],
                                          x["differs"] and x["differs"]["from_name"] + " " + x["differs"]["text"],
                                          x["purpose"], x.get("useful_when")])).lower()
            if all(w in text for w in words.lower().split()):
                out.append(wid)
        return out
    page = _page(world, tmp_path, size, "/#workflows")
    try:
        page.js("await until(() => document.getElementById('workflow-cards'), 30000); return 1")
        everything = page.js(VISIBLE)
        evaluator = _search(page, "evaluator")
        _shot(page, f"tplpage-search-{size}-preview.png", whole=size)
        nothing = _search(page, "zebra quantum teapot")
        candidate = _search(page, "candidate")
        # Into one workflow and back: the search is as it was.
        page.js("document.getElementById('view-browser-validation').click();"
                " await until(() => document.getElementById('workflow-browser-validation'), 15000);"
                " document.getElementById('workflows-back').click();"
                " await until(() => document.getElementById('workflow-cards'), 15000); return 1")
        kept = page.js(VISIBLE)
        cleared = _search(page, "")
        assert _model_requests(world) == ZERO
        assert not page.errors, page.errors
    finally:
        page.quit()
    assert everything["cards"] == flat and everything["status"] == "", everything
    # Found by the word, and only those workflows (more than one).
    assert evaluator["cards"] == want("evaluator"), evaluator
    assert len(evaluator["cards"]) >= 2, evaluator
    assert evaluator["status"] == f"{len(evaluator['cards'])} of {len(flat)} workflows", evaluator
    assert nothing["cards"] == [] and nothing["status"].startswith("No workflow matches"), nothing
    assert candidate["cards"] == want("candidate") and "browser-validation" in candidate["cards"], candidate
    assert (kept["q"], kept["cards"]) == ("candidate", candidate["cards"]), kept
    assert cleared["cards"] == flat and cleared["status"] == "", cleared
    for v in (everything, evaluator, nothing, candidate, cleared):
        assert v["sw"] <= v["w"], ("nothing runs off the side", v)


# CAD design is a built-in workflow of the catalogue like the others: a card in Build & Develop
# with its words and the two actions (and, when a component of the installation is missing, the
# repair to run), found by the search; its page names its steps, Haskap's CAD check and its
# agents, offers no Add (it runs as the whole plan) and its graph draws its steps with the CAD
# check. No model request is made.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_cad_design_is_a_card_of_the_catalogue_with_its_page_and_graph(world, tmp_path, size):  # noqa: F811
    from harness.workflow import builtin_workflows

    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#workflows?task={sid}")
    try:
        card = page.js("""await until(() => document.getElementById('wcard-cad-design'), 30000);
            const c = document.getElementById('wcard-cad-design');
            return {text: c.innerText,
              missing: (c.querySelector('[data-part=workflow-missing]') || {}).innerText || '',
              controls: [...c.querySelectorAll('a,button')].map(x => x.textContent),
              sw: document.documentElement.scrollWidth, w: innerWidth}""")
        found = _search(page, "parametric")
        _shot(page, f"cad-design-card-{size}.png", whole=size)
        page.js("document.getElementById('view-cad-design').click(); return 1")
        detail = page.js("""const d = await until(() => document.getElementById('workflow-cad-design'), 15000);
            return {text: d.innerText, steps: [...d.querySelectorAll('ol.flow > li')].map(l => l.innerText),
              team: [...d.querySelectorAll('[data-part=workflow-team] li')].map(l => l.dataset.key),
              missing: (d.querySelector('[data-part=workflow-missing]') || {}).innerText || '',
              use: !!document.getElementById('use-workflow-box'),
              sw: document.documentElement.scrollWidth, w: innerWidth}""")
        _shot(page, f"cad-design-page-{size}.png", whole=size)
        page.js("document.getElementById('graph-cad-design').click(); return 1")
        g = page.js("""await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);
            const host = document.getElementById('plan-graph-host');
            return {nodes: [...host.querySelectorAll('.g-node[data-node]')].map(n => n.textContent.replace(/\\s+/g, ' ')),
              states: [...new Set([...host.querySelectorAll('.g-node[data-node]')].map(n => n.dataset.state))]}""",
                    timeout=60)
        _shot(page, f"cad-design-graph-{size}.png")
        assert _model_requests(world) == ZERO
        assert not page.errors, page.errors
    finally:
        page.quit()
    av = builtin_workflows.availability("cad-design")
    said = {t["id"]: t for c in bp.library_categories() for t in c["steps_workflows"]}["cad-design"]
    assert said["summary"] in card["text"] and said["best_for"] in card["text"], card["text"]
    assert card["controls"] == ["View workflow", "View graph"], card
    assert card["missing"] == ("" if av["ok"] else av["why"]), card
    assert "--with-cad" not in card["text"] + detail["text"]
    assert found["cards"] == ["cad-design"], found
    assert detail["steps"][0].startswith("CAD Builder: ") and detail["steps"][1].startswith(
        "CAD Reviewer reviews step 1 (CAD Builder): "), detail["steps"]
    assert "the CAD check of each candidate" in detail["text"]
    assert detail["team"][:2] == ["cad-builder", "cad-reviewer"], detail["team"]
    assert detail["missing"] == ("" if av["ok"] else av["why"]), detail
    assert not detail["use"], "it runs as the whole plan: no Add to this task's workflow"
    assert "Task Planner proposes it" in detail["text"]
    # Its steps and Haskap's CAD check between them, as a saved workflow's graph draws them:
    # each step's card named by its agent (the step's own label is in its details).
    for label in ("CAD Builder", "CAD checked", "CAD Reviewer"):
        assert any(n.startswith(label) for n in g["nodes"]), (label, g)
    assert g["states"] == ["planned"], g
    assert card["sw"] <= card["w"] and detail["sw"] <= detail["w"], "nothing runs off the side"
