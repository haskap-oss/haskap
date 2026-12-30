# tests/ui/test_flow_graph_ui.py
# Purpose: Checks in a real Chrome how a graph is drawn (page/graph.js, of harness.ui.plan_graph's workflows),
#   planned and in a run: the way text runs, in rows; work at the same time, inside a step that leads it (a team in
#   a team too) or in rounds in a region each, whose words stand beside the drawing; a step opened to its own steps in place;
#   Haskap's tag only where a record says it did something, and the small plus of a line only where something can be
#   done, with only that in its menu; what each state says on its card (minutes planned, what it does now, waiting for you, failed,
#   could not run, a second round, another machine) in the app's own colour; every built-in theme readable; what was sent
#   back, only once it was and only on the card in question; the keyboard and the panel, which the drawing makes
#   room for; right to left; a run that goes on in the same drawing, with the view where the work is; and in a narrow
#   place from top to bottom, nothing cut at the sides, under a toolbar of one row.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots.
#   What overlaps, in every width and in German: tests/ui/test_graph_overlaps_ui.py.

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.haskap_agents import planner
from harness.ui import plan_graph
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui import test_routes_ui as routes
from tests.ui import test_teams_ui as teams

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("flow-graph")
CHECK = (Path(__file__).resolve().parents[1] / "support" / "graph_overlaps.js").read_text(encoding="utf-8")
API, SCAN, FORM, DOCS = "s2-superpowers", "s3-gitleaks", "s4-superpowers", "s5-superpowers"


@pytest.fixture
def page(journey, tmp_path):
    from tests.support.browser import Page

    p = Page(tmp_path / "chrome", width=1400, height=1000)
    try:
        signin.open_signed_in(p, journey)
        p.js("await until(() => window.HaskapGraph && window.HaskapGraph.mountGraph, 30000);"
             " const b = document.createElement('div'); b.id = 'flow-box'; document.body.append(b);" + CHECK + " return 1")
        yield p
        assert not p.errors, p.errors
    finally:
        p.close()


# Draws graph ``g`` in a box w wide and at most h high (the same key: in the drawing already there), as the
# plan card and the run do. Returns what is wrong with where it stands.
def draw(page, g: dict, w: int = 900, h: int = 1400, key: str = "one", way: str = "ltr") -> list[str]:
    return page.js(f"""const b = document.getElementById('flow-box'), g = {json.dumps(g)};
        b.style.cssText = 'position:fixed;left:0;top:0;z-index:9999;background:var(--bg);display:flex;flex-direction:column;width:{w}px;max-height:{h}px';
        b.dir = '{way}'; if (b.dataset.key !== '{key}') {{ b.textContent = ''; b.dataset.key = '{key}'; }}
        window.HaskapGraph.mountGraph(b, g, {{key: '{key}', fill: true, poll: false, preview: !g.run.running, ...(window.WAYS || {{}})}});
        await new Promise(r => setTimeout(r, 200));
        const host = b.querySelector('.g-host');
        return [...window.graphOverlaps(host), ...window.graphOrder(host, g)];""")


# Returns: {card's node id (without "wf:"): {words, state, box on screen}} of the drawing.
def cards(page) -> dict:
    return page.js("""const out = {};
        for (const n of document.querySelectorAll('#flow-box [data-node]')) {
          const r = n.querySelector('.g-card').getBoundingClientRect();
          out[n.dataset.node.slice(3)] = {words: [...n.querySelectorAll('text')].map(t => [...t.childNodes].filter(x => x.nodeName !== 'title').map(x => x.textContent).join('')).join(' | '),
            state: n.dataset.state, said: n.getAttribute('aria-label'), x: r.x, y: r.y, w: r.width, h: r.height}; }
        return out;""")


# Returns: the middle of a card of cards(): cards of one row stand on one line, whatever their heights.
def middle(card: dict) -> float:
    return card["y"] + card["h"] / 2


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.shot(SHOTS / f"{name}.png")


# A run of the routes' workflow: the API's scan and the page at work, the docs done.
def live(**more) -> dict:
    states = {"s1-superpowers": "completed", API: "completed", SCAN: "working", FORM: "working", DOCS: "completed", **more}
    return plan_graph.of_workflow(routes.wf(), states)


# Returns: the regions of the drawing, [kind, its words, the quieter ones], in the order they are drawn.
def regions(page, key: str) -> list[list[str]]:
    return page.js(f"return window.HaskapGraph.state('{key}').regions.map(r => [r.kind, r.title, r.small])")


# Returns: {how the steps a line joins connect (its class), '' for one after another: the colours of those lines}.
def line_colours(page) -> dict:
    return page.js("""const out = {};
        for (const e of document.querySelectorAll('#flow-box .g-canvas .g-vp .g-fline')) { const k = [...e.classList].find(c => c.startsWith('t-')) || '', c = getComputedStyle(e).stroke; (out[k] = out[k] || []).includes(c) || out[k].push(c); }
        return out;""")


# Returns (as JavaScript): the colour each named token of the drawing has.
TOKENS = """const p = document.createElement('i'); document.querySelector('#flow-box .g-host').append(p);
    const got = %s.map(v => { p.style.color = 'var(' + v + ')'; return getComputedStyle(p).color; }); p.remove(); return got;"""


def test_the_drawing_says_what_belongs_together(page):
    assert draw(page, plan_graph.of_workflow(routes.wf()), w=1060, key="routes") == []
    at = cards(page)
    # At the same time: one over another, all after the step before them and before the one after them.
    assert at[API]["y"] < at[FORM]["y"] < at[DOCS]["y"] and abs(middle(at[SCAN]) - middle(at[API])) < 1 and at[SCAN]["x"] > at[API]["x"]
    assert max(at[k]["x"] + at[k]["w"] for k in ("s1-superpowers",)) < at[API]["x"]
    assert regions(page, "routes") == [["together", "3 at the same time", "Sign-in API, Sign-in page, Docs"]]
    # What the colour holds is said beside the drawing, and to a screen reader on its card, not on the drawing.
    assert "at the same time" not in page.js("return [...document.querySelectorAll('#flow-box .g-canvas svg text')].map(x => x.textContent).join(' ')")
    assert page.js("return document.querySelector('#flow-box [data-part=graph-words]').innerText").split("\n") == [
        "3 at the same time"]
    # The areas are not shaded: the lines and the boxes say it, in the theme's colour for it, and all of it in one colour.
    split = line_colours(page)["t-together"]
    of = "return [...new Set([...document.querySelectorAll('#flow-box .g-canvas .g-node%s .g-card')].map(e => getComputedStyle(e).%s))]"
    assert page.js("return document.querySelectorAll('#flow-box .g-node.t-together').length") == 4
    assert len(page.js(of % (".t-together", "fill"))) == 1 and page.js(of % (".t-together", "fill")) != page.js(of % (":not(.t-together)", "fill"))
    assert page.js("return [...document.querySelectorAll('#flow-box :is(.g-together, .g-inside, .g-loop)')].every(e => getComputedStyle(e).fill === 'none' && getComputedStyle(e).stroke === 'none')")
    # Inside another route: one in the other.
    assert draw(page, plan_graph.of_workflow(routes.nested()), w=1060, key="nested") == []
    assert [k for k, *_ in regions(page, "nested")] == ["together", "together"]
    # What an agent leads: beside it. Only its own box has the colour of who leads; the work itself is work at the same time,
    # in the one colour that has, whoever leads it.
    assert draw(page, plan_graph.of_workflow(teams.wf()), w=1060, key="team") == []
    got = regions(page, "team")
    assert [k for k, *_ in got] == ["inside", "together"] and got[0][1].endswith("leads 2") and got[1][1] == "2 at the same time", got
    assert line_colours(page)["t-together"] == split and "t-inside" not in line_colours(page)
    team = page.js(TOKENS % ["--g-team"])
    assert page.js("return document.querySelectorAll('#flow-box .g-node.t-inside').length") == 1
    assert split == page.js(TOKENS % ["--g-split"]) != team
    assert len({*page.js(of % (".t-inside", "fill")), *page.js(of % (".t-together", "fill"))}) == 2
    # The same for any step with work of its own inside it.
    g = plan_graph.of_workflow(routes.wf(routes.PLAN[:1]))
    g["nodes"] += [{"id": f"wf:try-{i}", "kind": "agent", "label": f"Try {i}", "who": "codex", "state": "planned"} for i in (1, 2)]
    g["flow"][1] = {"lead": "wf:s1-superpowers", "parts": [{"id": str(i), "label": "", "machine": "", "state": "planned", "flow": [{"card": f"wf:try-{i}"}]} for i in (1, 2)]}
    assert draw(page, g, key="attempts") == [] and [k for k, *_ in regions(page, "attempts")] == ["inside", "together"]


# An agent's own tools are what it uses, not a team it leads.
def test_an_agents_tools_are_what_it_uses(page):
    from harness.entries import entry_graph, registry

    assert draw(page, entry_graph.graph_object(registry.get("claude-code").manifest), w=1060, key="tools") == []
    assert regions(page, "tools") == [["inside", "Claude Code uses 3", "Bash, Files, Sub-agents"]]


# A team led by a member of a team is one card on a pile, until it is opened: then one in the other, and put away again.
def test_a_team_in_a_team_is_one_card_until_it_is_opened(page):
    g = plan_graph.of_workflow(teams.wf())
    lead = next(it for it in g["flow"] if "lead" in it)
    part = next(p for p in lead["parts"] if "card" in p["flow"][0])
    who = part["flow"][0]["card"]
    g["nodes"] += [{"id": f"wf:deep-{i}", "kind": "agent", "label": f"Deep {i}", "who": "Claude Code", "state": "planned"} for i in (1, 2)]
    part["flow"][0] = {"lead": who, "parts": [{"id": f"d{i}", "label": "", "machine": "", "state": "planned", "flow": [{"card": f"wf:deep-{i}"}]} for i in (1, 2)]}
    for w in (1060, 380):
        assert draw(page, g, w=w, key=f"teamteam-{w}") == [], w
        assert [k for k, *_ in regions(page, f"teamteam-{w}")] == ["inside", "together"] and not any(k.startswith("deep-") for k in cards(page))
        assert page.js("return document.querySelectorAll('#flow-box .g-pile').length") == 2
        control = f"#flow-box .g-open[data-open='{who}']"
        assert page.js(f"return document.querySelector({json.dumps(control)}).getAttribute('aria-expanded')") == "false"
        page.click(control)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert draw(page, g, w=w, key=f"teamteam-{w}") == [], w
        assert {"deep-1", "deep-2"} <= cards(page).keys()
        got = page.js(f"return window.HaskapGraph.state('teamteam-{w}').regions")
        assert [x["kind"] for x in got] == ["inside", "together"] * 2
        a, b = got[0], got[2]
        assert a["x"] < b["x"] and a["y"] < b["y"] and a["x"] + a["w"] > b["x"] + b["w"] and a["y"] + a["h"] > b["y"] + b["h"]
        shot(page, f"team-in-a-team-{w}")
        page.click(control)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert not any(k.startswith("deep-") for k in cards(page))


# A step whose entry has steps of its own is opened to them in its place, by mouse or keyboard, and closed again.
def test_a_step_opens_to_its_own_steps_in_place(page):
    plan = [{"n": 1, **routes.BUILD, "does": "d", "title": "Collect the notes", "minutes": 5},
            {"n": 2, **routes.BUILD, "entry": "academic-research-skills", "entry_point": "write", "does": "d", "title": "The paper", "minutes": 60},
            {"n": 3, **routes.BUILD, "does": "d", "title": "Put it on the site", "minutes": 5}]
    me = "s2-academic-research-skills"
    g = plan_graph.of_workflow(routes.wf(plan), {"s1-superpowers": "completed", me: "working"})
    own = next(n for n in g["nodes"] if n["id"] == "wf:" + me)["own"]
    own[0]["state"], own[1]["state"] = "completed", "working"
    assert draw(page, g, w=1060, key="open") == []
    assert page.js("return document.querySelectorAll('#flow-box .g-open').length") >= 1 and len(cards(page)) < 12
    page.js(f"document.querySelector('#flow-box .g-open[data-open=\"wf:{me}\"]').focus(); return 1")
    page.press("Enter")
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    assert page.js("return window.graphOverlaps(document.querySelector('#flow-box .g-host'))") == []
    shot(page, "opened")
    at = cards(page)
    inner = {k: v for k, v in at.items() if k.startswith(me + "/own:")}
    assert len(inner) == len(own)
    assert [v["state"] for k, v in inner.items() if k.endswith(("own:" + own[0]["id"], "own:" + own[1]["id"]))] == ["completed", "working"]
    assert ["own", "Inside The paper", "Its own steps"] in regions(page, "open")
    # Drawn again as the run goes on, it stays open; pressed again, it closes, and the focus stays on its control.
    own[1]["state"] = "completed"
    draw(page, g, w=1060, key="open")
    assert cards(page)[f"{me}/own:{own[1]['id']}"]["state"] == "completed"
    assert page.js("return [document.activeElement.dataset.open, document.activeElement.getAttribute('aria-expanded')]") == ["wf:" + me, "true"]
    page.click(f"#flow-box .g-open[data-open='wf:{me}']")
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    assert not any("/own:" in k for k in cards(page)) and page.js("return document.activeElement.getAttribute('aria-expanded')") == "false"


# What Haskap did is on the line it did it on, with its words, and in the list beside; with no record nothing is.
def test_haskaps_tag_is_there_only_for_what_it_did(page):
    tags = "return [...document.querySelectorAll('#flow-box .g-said')].map(x => [x.dataset.did, x.querySelector('text').textContent])"
    draw(page, live(), w=1060, key="tags")
    assert page.js(tags) == [] and page.js("return document.querySelector('#flow-box [data-part=graph-did]').hidden")
    g = live()
    g["did"] = [{"kind": "note", "after": "wf:s1-superpowers", "text": "Keep the sessions table"}, {"kind": "yours", "before": f"wf:{SCAN}", "text": "Scan the tests too"},
                {"kind": "hold", "before": "wf:s6-superpowers", "text": ""}, {"kind": "made-up", "after": f"wf:{API}", "text": ""}]
    assert draw(page, g, w=1060, key="tags") == []
    shot(page, "tags")
    assert sorted(page.js(tags)) == [["hold", "Stops here"], ["note", "Passed a note on"], ["yours", "Your note"]]
    assert page.js("return [...document.querySelectorAll('#flow-box [data-part=graph-did] li')].map(x => x.innerText.split('\\n').join(' | '))") == [
        "Passed a note on | After Shape of the sign-in", "Your note | Before gitleaks", "Stops here | Before Everything joined up"]
    for w, way in ((1060, "rtl"), (380, "ltr")):
        assert draw(page, g, w=w, key=f"tags-{w}-{way}", way=way) == [], (w, way)
        assert len(page.js(tags)) == 3


# The small plus is on a line only where something can be done there, and its menu offers only that.
def test_a_line_offers_only_what_can_be_done(page):
    menu = "return [...document.querySelectorAll('#flow-box [role=menuitem]')].map(b => b.dataset.do)"
    ways = lambda key: page.js(f"return window.HaskapGraph.state('{key}').ways.map(w => [w.id, w.can])")
    draw(page, live(), w=1060, key="none")
    assert ways("none") == [] and page.js("return document.querySelectorAll('#flow-box .g-way').length") == 0
    page.js("""window.DONE = []; const say = n => (...a) => { window.DONE.push([n, ...a]); return Promise.resolve({ok: true, words: 'Noted.'}); };
        window.WAYS = {steer: say('steer'), hold: say('hold'), goBack: say('back'), addStep: say('add')}; return 1""")
    try:
        # The page could, and nothing of this run can take it: still nothing.
        draw(page, live(), w=1060, key="none-2")
        assert ways("none-2") == []
        g = live()
        by = {n["id"]: n for n in g["nodes"]}
        by["wf:s6-superpowers"]["can"] = ["hold"]
        by[f"wf:{API}"].update(can=["add"], back=API)
        by[f"wf:{SCAN}"].update(state="planned", can=["note", "hold", "add"])
        draw(page, g, w=1060, key="some")
        got = {k.split(">")[0].split(" ")[-1]: v for k, v in ways("some")}
        assert got[f"wf:{API}"] == ["add", "note", "hold", "back"], got
        assert [v for k, v in got.items() if k != f"wf:{API}"] == [["hold"]], got
        # Not seen until the line is pointed at or has the focus.
        plus = f"#flow-box .g-way[data-way^='wf:{API}>'] .g-plus"
        assert page.js(f"return getComputedStyle(document.querySelector({json.dumps(plus)})).opacity") == "0"
        page.js(f"document.querySelector({json.dumps(plus)}).focus(); return 1")
        assert page.js(f"return getComputedStyle(document.querySelector({json.dumps(plus)})).opacity") == "1"
        page.press("Enter")
        assert page.js(menu) == ["add", "note", "hold", "back"]
        shot(page, "menu")
        page.press("ArrowDown")
        assert page.js("return document.activeElement.dataset.do") == "note"
        page.press("Escape")
        assert page.js(menu) == [] and page.js("return document.activeElement.classList.contains('g-plus')")
        # A note: written in the menu, sent for the step the line leads to; the poll meanwhile leaves it there.
        page.press("Enter")
        page.js("document.querySelector('#flow-box [data-do=note]').click(); document.querySelector('#flow-box .g-menu textarea').value = 'Scan the tests too'; return 1")
        by["wf:" + FORM]["now"] = "Writing"
        draw(page, g, w=1060, key="some")
        page.js("document.querySelector('#flow-box .g-menu form').requestSubmit(); await new Promise(r => setTimeout(r, 50)); return 1")
        assert page.js("return window.DONE.splice(0)") == [["steer", SCAN, "Scan the tests too"]]
        assert page.js("return document.querySelector('#flow-box .g-menu').textContent") == "Noted."
        page.press("Escape")
        # Stop here and ask me; held, the same line lets it go on.
        for held, do in ((False, "hold"), (True, "go")):
            by[f"wf:{SCAN}"]["held"] = held
            draw(page, g, w=1060, key="some")
            page.js(f"document.querySelector({json.dumps(plus)}).focus(); return 1")
            page.press("Enter")
            page.js(f"document.querySelector('#flow-box [data-do={do}]').click(); await new Promise(r => setTimeout(r, 50)); return 1")
            assert page.js("return window.DONE.splice(0)") == [["hold", SCAN, not held]]
    finally:
        page.js("delete window.WAYS; return 1")


# Steps in order are plain cards in rows: no region, name or tag.
def test_a_plain_plan_stays_plain(page):
    wf = routes.wf([{k: v for k, v in s.items() if k != "route"} for s in routes.PLAN[:5]])
    assert draw(page, plan_graph.of_workflow(wf), w=1060, key="plain") == []
    at = cards(page)
    # In rows, each the way text runs, as text wraps.
    rows = sorted({round(c["y"] + c["h"] / 2) for c in at.values()})
    assert len(at) == 9 and 1 < len(rows) < 4, rows
    assert at["s4-superpowers"]["words"] == "Sign-in form"
    # Who does each and how long it should take are beside the drawing, in the order they run; one pressed shows its details there.
    steps = page.js("return [...document.querySelectorAll('#flow-box [data-part=graph-steps] button')].map(b => b.innerText.split('\\n').filter(Boolean).join(' | '))")
    assert len(steps) == 7 and steps[3] == "Sign-in form | Superpowers | 45 min", steps
    page.js("document.querySelector('#flow-box [data-part=graph-steps] [data-step=\"wf:s4-superpowers\"]').click(); return 1")
    assert page.js("const p = document.querySelector('#flow-box [data-part=graph-details]'); return [p.hidden, p.querySelector('h3').textContent, document.querySelector('#flow-box [data-part=graph-steps]').hidden]") == [
        False, "Sign-in form", True]
    assert page.js("return document.querySelectorAll('#flow-box :is(.g-together, .g-inside, .g-loop, .g-pname, .g-back, .g-said)').length") == 0


def test_each_state_says_itself_on_its_card(page, monkeypatch):
    from harness.machines import registry

    monkeypatch.setattr(registry, "get", lambda m: {"label": "Lab box"})
    plan = [{**s, "machine": "lab"} if s["n"] in (5, 6) else s for s in routes.PLAN]
    states = {"s1-superpowers": "completed", API: "failed", FORM: "waiting", DOCS: "working"}
    g = plan_graph.of_workflow(routes.wf(plan), states, modifiers=planner.modifiers_of({"plan": plan}))
    by = {n["id"][3:]: n for n in g["nodes"]}
    by["s1-superpowers"]["elapsed_s"] = 372
    by[DOCS].update(start=(datetime.now(UTC) - timedelta(minutes=5)).isoformat(), now="Writing the page about signing in, with a picture of each of its forms, on a wide screen and on a phone", round=2)
    by[SCAN].update(state="blocked")
    assert draw(page, g, key="states") == []
    at = cards(page)
    shot(page, "states")
    assert at["s1-superpowers"]["words"] == "Shape of the sign-in", at["s1-superpowers"]
    assert at[API]["words"].endswith("| Failed") and at[FORM]["words"].endswith("| Waiting for you")
    assert at[SCAN]["words"].endswith("| Blocked")
    # Its clock; then what it does now, on two lines at most (whole on hover); and its round.
    assert re.search(r"^[^|]+ \| 5 min( \d+ s)? \| Writing the .* \| .*… \| Round 2$", at[DOCS]["words"]), at[DOCS]
    assert page.js(f"return document.querySelector('#flow-box [data-node=\"wf:{DOCS}\"] title').textContent").endswith("on a phone")
    assert "Lab box" not in at[DOCS]["words"], "its route says it"
    assert at["s6-superpowers"]["words"] == "Everything joined up"
    steps = page.js("return Object.fromEntries([...document.querySelectorAll('#flow-box [data-part=graph-steps] button')].map(b => [b.dataset.step.slice(3), b.innerText.split('\\n').filter(Boolean).join(' | ')]))")
    assert steps["s1-superpowers"] == "Shape of the sign-in | Superpowers | took 6 min"
    assert steps["s6-superpowers"] == "Everything joined up | Superpowers · Lab box | 10 min", steps
    # Each colour in use is said beside the drawing.
    assert {"Completed", "Working", "Waiting", "Failed", "Planned"} <= set(page.js("return document.querySelector('#flow-box [data-part=graph-words]').innerText").split("\n"))
    assert page.js("return [...document.querySelectorAll('#flow-box .g-pname')].map(x => x.textContent)") == [
        "Sign-in API", "Sign-in page", "Docs · Lab box"]
    # What needs a look or is at work has its state's colour, the one the rest of the app gives it.
    tint = page.js("""const box = document.getElementById('flow-box'), probe = document.createElement('i'); box.append(probe);
        const of = t => { probe.style.color = 'var(--st-' + t + ')'; return getComputedStyle(probe).color; };
        const line = id => getComputedStyle(box.querySelector('[data-node="wf:' + id + '"] .g-card')).stroke;
        const got = Object.fromEntries(Object.entries({'s2-superpowers': 'failed', 's3-gitleaks': 'blocked', 's4-superpowers': 'waiting', 's5-superpowers': 'running'}).map(([id, t]) => [t, [line(id), of(t)]]));
        got.completed = [getComputedStyle(box.querySelector('[data-node="wf:s1-superpowers"] .g-glyph circle:last-of-type')).fill, of('completed')];
        probe.remove(); return got;""")
    assert all(a == b for a, b in tint.values()) and len({a for a, _b in tint.values()}) == 4, tint     # (failed and blocked share one)
    # Read aloud: its name, its state and its route.
    assert at[FORM]["said"].startswith("Sign-in form, Waiting, Sign-in page"), at[FORM]


# In every built-in theme, light and dark, each word on the drawing is read on what is behind it (4.5 to 1), and the lines
# are told from the ground (3 to 1).
def test_every_theme_is_readable(page):
    g = live()
    g["did"] = [{"kind": "note", "after": "wf:s1-superpowers", "text": "Keep it"}]
    next(n for n in g["nodes"] if n["id"] == "wf:s6-superpowers")["state"] = "not_seen"
    next(n for n in g["nodes"] if n["id"] == "wf:" + FORM).update(state="waiting", round=2)
    lead = plan_graph.of_workflow(teams.wf())
    bad = []
    for name, x in (("live", g), ("team", lead)):
        draw(page, x, w=1060, key="theme-" + name)
        got = page.js("""const A = window.HaskapAppearance, was = A.getPreferences(), out = [], seen = new Set();
            const c = document.createElement('canvas').getContext('2d', {willReadFrequently: true}); c.canvas.width = c.canvas.height = 1;
            // The colour of `paints` ([fill, opacity]) one over another, and its luminance.
            const mix = paints => { c.clearRect(0, 0, 1, 1); for (const [f, o] of paints) { if (!f || f === 'none') continue; c.globalAlpha = o; c.fillStyle = f; c.fillRect(0, 0, 1, 1); } return [...c.getImageData(0, 0, 1, 1).data].slice(0, 3); };
            const lum = v => { const [r, g, b] = v.map(x => x / 255).map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
            const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
            const host = document.querySelector('#flow-box .g-host'), svg = host.querySelector('.g-canvas svg');
            for (const id of A.builtinIds()) for (const mode of ['light', 'dark']) {
              // (choose() puts on the theme's own colours, corners and fonts, as its tile in Settings does.)
              document.documentElement.setAttribute('data-theme', mode); A.choose(id, true, 'base');
              await new Promise(r => setTimeout(r, 120)); await document.fonts.ready; await new Promise(r => setTimeout(r, 1100));
              const ground = getComputedStyle(host.querySelector('.g-canvas')).backgroundColor; seen.add(ground + getComputedStyle(host).getPropertyValue('--accent') + getComputedStyle(svg.querySelector('text')).fontFamily);
              const rects = [...svg.querySelectorAll('rect:not(.g-focus, .g-prog)')].filter(e => !e.closest('.g-open, .g-way'));
              for (const t of svg.querySelectorAll('text')) {
                const r = t.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
                const under = rects.filter(e => { const b = e.getBoundingClientRect(); return b.left <= x && b.right >= x && b.top <= y && b.bottom >= y; }).map(e => { const s = getComputedStyle(e); return [s.fill, +s.opacity * +s.fillOpacity]; });
                const back = mix([[ground, 1], ...under]), ink = mix([[ground, 1], ...under, [getComputedStyle(t).fill, 1]]), k = ratio(back, ink);
                if (k < 4.5) out.push([id, mode, t.getAttribute('class') || t.parentNode.getAttribute('class'), t.textContent.slice(0, 24), +k.toFixed(2)]);
              }
              for (const e of svg.querySelectorAll('.g-fline:is(.t-together, .t-inside, .t-again), .g-again-line, .g-node:is(.t-together, .t-inside, .t-again) .g-card')) { const s = getComputedStyle(e), k = ratio(mix([[ground, 1]]), mix([[ground, 1], [s.stroke, 1]])); if (k < 3) out.push([id, mode, e.getAttribute('class'), 'a line or the edge of a box', +k.toFixed(2)]); }
              const wide = [...svg.querySelectorAll('.g-node')].filter(n => { const b = n.querySelector('.g-card').getBoundingClientRect(); return [...n.querySelectorAll('text')].some(t => { const q = t.getBoundingClientRect(); return q.left < b.left || q.right > b.right; }); }).length;
              if (wide) out.push([id, mode, 'cards whose words pass their edge', '', wide]);
            }
            A.setPreferences(was); document.documentElement.removeAttribute('data-theme'); A.apply();
            if (seen.size < 2 * A.builtinIds().length) out.push(['the themes', '', 'were not each put on', '', seen.size]); return out;""", timeout=120)
        bad += [[name, *x] for x in got]
    assert not bad, "\n".join(map(str, bad))


# A step that is queued says so in a word, with no mark (it has not begun); one tried again also has a mark that can be seen.
def test_a_queued_step_says_so(page):
    g = plan_graph.of_workflow(routes.wf(), {"s1-superpowers": "completed", API: "queued", FORM: "retrying", DOCS: "working"})
    assert draw(page, g, key="queued") == []
    at = cards(page)
    shot(page, "queued")
    assert at[API]["words"] == "Accounts and sessions | Queued", at[API]
    assert at[FORM]["words"] == "Sign-in form | Retrying", at[FORM]
    fills = page.js("""const of = id => getComputedStyle(document.querySelector('#flow-box [data-node="wf:' + id + '"] .g-glyph circle:last-of-type')).fill;
        const probe = document.createElement('i'); document.getElementById('flow-box').append(probe); probe.style.color = 'var(--st-retrying)';
        const got = [of('s4-superpowers'), getComputedStyle(probe).color, of('s1-superpowers'), !!document.querySelector('#flow-box [data-node="wf:s2-superpowers"] .g-glyph')]; probe.remove(); return got;""")
    assert fills[0] == fills[1] != fills[2] and not fills[3], fills


# In full screen a live graph goes on: its clocks count.
def test_full_screen_goes_on_live(page):
    g = live()
    next(n for n in g["nodes"] if n["id"] == "wf:" + FORM)["start"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    draw(page, g, w=1060, key="full")
    clock = f"document.querySelector('#flow-box [data-node=\"wf:{FORM}\"] [data-since-words]').textContent"
    got = page.js(f"""document.querySelector('#flow-box [id$=graph-full]').click(); await new Promise(r => setTimeout(r, 300));
        const fixed = getComputedStyle(document.querySelector('#flow-box .g-host')).position, was = {clock};
        await new Promise(r => setTimeout(r, 2300)); return [fixed, was, {clock}]""")
    assert got[0] == "fixed" and got[1] != got[2], got


# A font that arrives after the graph was drawn: the cards are measured again, and hold their words. (Until it is here
# the words are measured in another one, here half as wide; nothing else on the page changes when it comes.)
def test_a_font_that_comes_later_is_measured(page):
    page.js("""const P = CanvasRenderingContext2D.prototype, real = P.measureText; window.COME = false;
        P.measureText = function (t) { const m = real.call(this, t); return window.COME ? m : {width: m.width / 2}; }; return 1""")
    draw(page, live(), w=1060, key="late")
    past = """return [...document.querySelectorAll('#flow-box .g-node')].filter(n => { const r = n.querySelector('.g-card').getBoundingClientRect();
        return [...n.querySelectorAll('text')].some(t => { const q = t.getBoundingClientRect(); return q.left < r.left || q.right > r.right; }); }).length"""
    assert page.js(past) > 0
    page.js("window.COME = true; document.fonts.dispatchEvent(new Event('loadingdone')); await new Promise(r => setTimeout(r, 1500)); return 1")
    assert page.js(past) == 0


# "Ask for changes" is on no card and no line of a plan; once a step was sent back the line shows with the
# mouse, the keyboard's focus or a press on either end, and only then.
def test_what_was_sent_back_shows_on_its_card_only(page):
    g = live()
    backs = "return [...document.querySelectorAll('#flow-box .g-back')].map(p => [p.dataset.from, p.dataset.to])"
    over = "document.querySelector('#flow-box [data-node=\"wf:%s\"]').dispatchEvent(new PointerEvent('pointerover', {bubbles: true}));"
    draw(page, g, key="back")
    assert page.js(over % SCAN + backs) == [] and "changes" not in page.js("return document.querySelector('#flow-box .g-vp').textContent")
    g["sent_back"] = [{"from": f"wf:{SCAN}", "to": f"wf:{API}"}] * 2
    draw(page, g, key="back")
    assert page.js(backs) == []
    assert page.js(over % SCAN + backs) == [[f"wf:{SCAN}", f"wf:{API}"]] == page.js(over % API + backs)
    shot(page, "sent-back")
    assert page.js(over % FORM + backs) == []
    # In words, in the panel of the step that can send back.
    g = plan_graph.of_workflow(routes.wf())
    draw(page, g, key="back-words")
    page.click("#flow-box [data-node='wf:approve']")
    said = page.js("return document.querySelector('#flow-box [data-part=graph-details]').innerText")
    assert "Goes back to" in said and "If you ask for changes, at most 3 times" in said, said


def test_the_keyboard_moves_between_cards_and_opens_one(page):
    draw(page, plan_graph.of_workflow(routes.wf()), w=1060, key="keys")
    on = "return document.activeElement.dataset ? (document.activeElement.dataset.node || '').slice(3) : ''"
    page.js(f"document.querySelector('#flow-box [data-node=\"wf:{API}\"]').focus(); return 1")
    for key, to in (("ArrowDown", FORM), ("ArrowDown", DOCS), ("ArrowUp", FORM), ("ArrowUp", API), ("ArrowRight", SCAN)):
        page.press(key)
        assert page.js(on) == to, key
    page.press("Enter")
    got = page.js("""const p = document.querySelector('#flow-box [data-part=graph-details]');
        return [p.hidden, p.querySelector('h3').textContent, p.contains(document.activeElement), p.textContent]""")
    assert got[0] is False and "gitleaks" in got[1] + got[3] and got[2], got
    page.press("Escape")
    assert page.js("return document.querySelector('#flow-box [data-part=graph-details]').hidden") and page.js(on) == SCAN


# How the drawing stands with a card's details open: their place, the cards they cover, whether card `id` is
# whole in view and clear of them, and the view.
def beside(page, node: str) -> dict:
    page.js("await new Promise(r => setTimeout(r, 350)); return 1")
    return page.js(f"""const h = document.querySelector('#flow-box .g-host'), p = h.querySelector('.g-panel'), c = h.querySelector('.g-canvas').getBoundingClientRect();
        const r = p.getBoundingClientRect(), v = h.querySelector('.g-vp').ownerSVGElement.getBoundingClientRect(),
          over = b => !p.hidden && b.right > r.left && b.left < r.right && Math.min(b.bottom, v.bottom) > r.top && Math.max(b.top, v.top) < r.bottom && b.top < v.bottom;
        const all = [...h.querySelectorAll('[data-node] .g-card')].map(e => e.getBoundingClientRect()), b = h.querySelector('[data-node="wf:{node}"] .g-card').getBoundingClientRect();
        return {{open: !p.hidden, under: h.querySelector('.g-canvas').classList.contains('g-stack'), covered: all.filter(over).length, out: all.filter(x => x.left < c.left || x.right > c.right).length,
          shown: !over(b) && b.top >= c.top && b.bottom <= c.bottom, view: h.querySelector('.g-vp').getAttribute('transform')}};""")


# A card's details stand in the column beside the drawing (under it, where it is slim): no card is covered and the view stays as
# it was, while a run goes on too. With the column put away they bring it back for as long as they are open.
@pytest.mark.parametrize("way", ["ltr", "rtl"])
@pytest.mark.parametrize("w", [1130, 720, 400])
def test_a_cards_details_stand_beside_the_drawing(page, way, w):
    at = lambda node: f"#flow-box [data-node='wf:{node}']"
    shown = "return !document.querySelector('#flow-box .g-side').hidden"
    key = f"beside-{w}-{way}"
    draw(page, live(), w=w, h=900, key=key, way=way)
    for node in (DOCS, API):
        page.click(at(node))
        got = beside(page, node)
        assert got["open"] and got["covered"] == got["out"] == 0 and got["shown"] and got["under"] == (w < 520), got
        assert page.js("const s = document.querySelector('#flow-box .g-side').getBoundingClientRect(), h = document.querySelector('#flow-box .g-panel h3').getBoundingClientRect(); return h.top >= s.top - 1 && h.bottom <= s.bottom + 1")
    shot(page, "details-" + key)
    was = got["view"]
    draw(page, live(**{SCAN: "completed"}), w=w, h=900, key=key, way=way)
    assert beside(page, API)["view"] == was
    page.press("Escape")
    got = beside(page, API)
    assert not got["open"] and got["view"] == was and page.js("return document.activeElement.dataset.node") == "wf:" + API, got
    page.js("document.querySelector('#flow-box [id$=graph-overview]').click(); return 1")
    try:
        assert not page.js(shown)
        page.click(at(DOCS))
        assert beside(page, DOCS)["open"] and page.js(shown)
        page.press("Escape")
        assert not beside(page, DOCS)["open"] and not page.js(shown)
    finally:
        page.js("document.querySelector('#flow-box [id$=graph-overview]').click(); return 1")
    assert page.js(shown)


# What a step does now changes all the time: its card grows once at most, and does not shrink again.
def test_a_card_keeps_its_height_while_what_it_does_changes(page):
    seen = []
    for now in ("Reading", "Writing the page about signing in, with a picture of each of its forms", "Checking"):
        g = live()
        next(n for n in g["nodes"] if n["id"] == "wf:" + FORM)["now"] = now
        assert draw(page, g, key="steady") == [], now
        seen.append(cards(page)[FORM]["h"])
    assert seen[0] < seen[1] == seen[2], seen


# Right to left the work runs from the right, a card's words start at its right, and what is at the same time is as it was.
def test_right_to_left_is_mirrored(page):
    g = plan_graph.of_workflow(routes.nested())
    assert draw(page, g, w=1060, key="ltr") == []
    was = cards(page)
    assert draw(page, g, w=1060, key="rtl", way="rtl") == []
    at, edges = cards(page), page.js("const r = document.querySelector('#flow-box .g-host').getBoundingClientRect(); return r.left + r.right")
    shot(page, "right-to-left")
    assert at[API]["x"] > at[SCAN]["x"] and at[API]["y"] < at[FORM]["y"] < at[DOCS]["y"]
    for k, v in was.items():
        assert abs(edges - at[k]["x"] - at[k]["w"] - v["x"]) < 2 and abs(at[k]["y"] - v["y"]) < 2, (k, v, at[k])
    assert page.js(f"""const n = document.querySelector('#flow-box [data-node="wf:{API}"]'), c = n.querySelector('.g-card').getBoundingClientRect(), t = n.querySelector('.g-title').getBoundingClientRect();
        return c.right - t.right < 20 && t.left - c.left > 20""")


# A run that goes on: the same drawing, the same cards in place, the view on the work; one the person moved stays.
def test_a_run_goes_on_in_place_and_the_view_follows_it(page):
    draw(page, live(), key="live")
    page.js("const b = document.getElementById('flow-box'); b.host1 = b.querySelector('.g-host'); return 1")
    before = cards(page)
    draw(page, live(**{SCAN: "completed"}), key="live")
    after = cards(page)
    assert page.js("const b = document.getElementById('flow-box'); return b.host1 === b.querySelector('.g-host')")
    assert after[SCAN]["state"] == "completed" and before.keys() == after.keys()
    assert all(abs(v["x"] - after[k]["x"]) < 1 and abs(middle(v) - middle(after[k])) < 1 for k, v in before.items()), (before, after)
    # Too high to show whole: opened where the work is, and moved on with it.
    inside = """const c = document.querySelector('#flow-box .g-canvas').getBoundingClientRect(), r = document.querySelector('#flow-box [data-node="wf:%s"] .g-card').getBoundingClientRect();
        return r.top >= c.top && r.bottom <= c.bottom"""
    draw(page, live(), h=320, key="low")
    assert page.js(inside % FORM)
    done = {SCAN: "completed", FORM: "completed", "routes-2": "completed", "s6-superpowers": "completed", "check": "completed"}
    draw(page, live(**done, approve="waiting"), h=320, key="low")
    assert page.js(inside % "approve")
    page.js("""const s = document.querySelector('#flow-box .g-vp').ownerSVGElement, r = s.getBoundingClientRect(), at = (t, y, b) => s.dispatchEvent(new PointerEvent(t, {bubbles: true, pointerId: 7, clientX: r.x + 20, clientY: r.y + y, buttons: b}));
        at('pointerdown', 20, 1); at('pointermove', 100, 1); at('pointerup', 100, 0); return 1""")
    was = cards(page)["approve"]["y"]
    draw(page, live(**{**done, "s6-superpowers": "working"}, approve="waiting"), h=320, key="low")
    assert abs(cards(page)["approve"]["y"] - was) < 1


# Shown whole, the wheel is the page's (it scrolls past the graph); with more below, or with Ctrl, the graph's.
def test_the_wheel_scrolls_the_page_past_a_graph_shown_whole(page):
    turn = """const e = new WheelEvent('wheel', {bubbles: true, cancelable: true, deltaY: -120, ctrlKey: %s});
        document.querySelector('#flow-box .g-vp').ownerSVGElement.dispatchEvent(e); return e.defaultPrevented"""
    draw(page, plan_graph.of_workflow(routes.wf()), key="wheel")
    assert page.js(turn % "false") is False and page.js(turn % "true") is True and page.js(turn % "false") is True
    draw(page, plan_graph.of_workflow(routes.wf()), h=300, key="wheel-low")
    assert page.js(turn % "false") is True


# A run shown again in a narrower place is in the middle of it, wherever its view had followed the work to.
def test_a_view_kept_for_its_work_is_centred_in_a_new_width(page):
    draw(page, live(), w=480, h=400, key="width")
    draw(page, live(), w=370, h=400, key="width")
    assert page.js("const h = document.querySelector('#flow-box .g-host'); return h.dataset.more.split(' ').filter(x => x === 'left' || x === 'right')") == []


# In a side panel, or on a phone: in rows as anywhere else, no wider than it, with the map and the steps beside it or, where that
# leaves too little, under it, and the toolbar one row with every function still named. Slimmer than any phone, it runs down.
@pytest.mark.parametrize("w", [300, 336, 482])
def test_a_narrow_place_has_all_of_it_with_nothing_cut(page, w):
    six = [{"n": i, **routes.BUILD, "does": "d", "title": f"Part {i}", "route": f"Part {i}", "minutes": 5} for i in range(1, 7)]
    for name, wf in (("routes", routes.wf()), ("nested", routes.nested()), ("team", teams.wf()), ("six", routes.wf(six))):
        g = plan_graph.of_workflow(wf)
        assert draw(page, g, w=w, h=700, key=f"slim-{name}-{w}") == [], name
        got = page.js("""const h = document.querySelector('#flow-box .g-host'), c = h.querySelector('.g-canvas').getBoundingClientRect();
            return {more: h.dataset.more, zoom: h.dataset.zoom, bar: h.querySelector('.g-bar').offsetHeight, row: h.querySelector('.g-bar').scrollWidth <= h.clientWidth,
              out: [...h.querySelectorAll('[data-node] .g-card, .g-inside, .g-together, .g-fline, .g-pname')].map(e => e.getBoundingClientRect()).filter(r => r.left < c.left || r.right > c.right).length,
              slim: Math.min(...[...h.querySelectorAll('[data-node]:not(.k-io) .g-card')].map(e => e.getBoundingClientRect().width)),
              down: window.HaskapGraph.state(h.dataset.run).down, side: !h.querySelector('.g-side').hidden, under: h.querySelector('.g-canvas').classList.contains('g-stack'),
              tools: [...h.querySelectorAll('.g-tools button')].filter(b => !b.hidden).map(b => !!b.getAttribute('aria-label') && b.offsetWidth > 0)}""")
        shot(page, f"narrow-{name}-{w}")
        assert got["more"] in ("", "down") and got["out"] == 0 and 0.86 <= float(got["zoom"]) <= 1, (name, got)
        assert got["bar"] <= 40 and got["row"] and all(got["tools"]) and len(got["tools"]) == 6, (name, got)
        assert got["down"] == (w == 300) and got["side"] and got["under"], (name, got)
        assert got["slim"] >= 95, (name, got)


# In the list beside the drawing who does a step and how long it took never lie over each other, however narrow the list is.
def test_the_list_beside_never_runs_together(page):
    g = live()
    next(n for n in g["nodes"] if n["id"] == "wf:s1-superpowers")["elapsed_s"] = 372
    for w in (560, 700, 1060):
        draw(page, g, w=w, key=f"list-{w}")
        assert page.js("""const box = e => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect(); };
            return [...document.querySelectorAll('#flow-box [data-part=graph-steps] button')].filter(b => { const [p, q] = [...b.querySelectorAll('small')].map(box), all = b.getBoundingClientRect();
              return p && q && p.left < q.right && q.left < p.right && p.top < q.bottom - 1 && q.top < p.bottom - 1 || [p, q].some(x => x && x.right > all.right + 1); }).map(b => b.innerText)""") == [], w
