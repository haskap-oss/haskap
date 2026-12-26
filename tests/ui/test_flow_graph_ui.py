# tests/ui/test_flow_graph_ui.py
# Purpose: Checks in a real Chrome how a workflow is drawn (page/graph.js, of harness.ui.plan_graph's
#   graphs), planned and in a run: down is time, side by side is at the same time, inside is work a step
#   leads; what each state says on its card (minutes planned, what it does now, waiting for you, failed,
#   could not run, a second round, another machine); what was sent back, only once it was and only on the
#   card in question; each state's colour, the app's own; the keyboard and the panel, which the drawing makes
#   room for; right to left; a run that goes on in the same drawing,
#   with the view where the work is; and in a narrow place one column as wide as it, nothing cut at the
#   sides, under a toolbar of one row.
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
        window.HaskapGraph.mountGraph(b, g, {{key: '{key}', fill: true, poll: false, preview: !g.run.running}});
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


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.shot(SHOTS / f"{name}.png")


# A run of the routes' workflow: the API's scan and the page at work, the docs done.
def live(**more) -> dict:
    states = {"s1-superpowers": "completed", API: "completed", SCAN: "working", FORM: "working", DOCS: "completed", **more}
    return plan_graph.of_workflow(routes.wf(), states)


def test_three_rules_say_when_and_where(page):
    assert draw(page, plan_graph.of_workflow(routes.wf()), key="routes") == []
    at = cards(page)
    # At the same time: side by side at one height; what follows is under all of them.
    tops = [at[k]["y"] for k in (API, FORM, DOCS)]
    assert max(tops) - min(tops) < 1 and at[API]["x"] < at[FORM]["x"] < at[DOCS]["x"]
    assert at["s6-superpowers"]["y"] > at[SCAN]["y"] > at[API]["y"] > at["s1-superpowers"]["y"]
    names = "return [...document.querySelectorAll('#flow-box .g-same')].map(g => [g.textContent, g.classList.contains('g-inner')])"
    assert page.js(names) == [["At the same time", False]]
    # Inside another route: the same label, quieter.
    assert draw(page, plan_graph.of_workflow(routes.nested()), w=1000, key="nested") == []
    assert sorted(page.js(names)) == [["At the same time", False], ["At the same time", True]]
    # What an agent leads: in the box under its card.
    assert draw(page, plan_graph.of_workflow(teams.wf()), key="team") == []
    assert page.js("return [document.querySelectorAll('#flow-box .g-inside').length, document.querySelectorAll('#flow-box .g-same').length]") == [1, 0]
    # The same box for any step with work of its own inside it.
    g = plan_graph.of_workflow(routes.wf(routes.PLAN[:1]))
    g["nodes"] += [{"id": f"wf:try-{i}", "kind": "agent", "label": f"Try {i}", "who": "codex", "state": "planned"} for i in (1, 2)]
    g["flow"][1] = {"lead": "wf:s1-superpowers", "parts": [{"id": str(i), "label": "", "machine": "", "state": "planned", "flow": [{"card": f"wf:try-{i}"}]} for i in (1, 2)]}
    assert draw(page, g, key="attempts") == [] and page.js("return document.querySelectorAll('#flow-box .g-inside').length") == 1


# Steps in order are plain cards on one line: no label, box or key.
def test_a_plain_plan_stays_plain(page):
    wf = routes.wf([{k: v for k, v in s.items() if k != "route"} for s in routes.PLAN[:5]])
    assert draw(page, plan_graph.of_workflow(wf), key="plain") == []
    at = cards(page)
    assert len({round(c["x"] + c["w"] / 2) for c in at.values()}) == 1 and len(at) == 9
    assert at["s4-superpowers"]["words"] == "Sign-in form | Superpowers · 45 min"
    assert page.js("""const b = document.getElementById('flow-box');
        return [b.querySelectorAll('.g-same, .g-inside, .g-pname, .g-back').length, b.querySelector('.g-legend').hidden]""") == [0, True]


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
    assert at["s1-superpowers"]["words"] == "Shape of the sign-in | Superpowers · took 6 min"
    assert at[API]["words"].endswith("| Failed") and at[FORM]["words"].endswith("| Waiting for you")
    assert at[SCAN]["words"].endswith("| Blocked")
    # Who does it and its clock; then what it does now, on two lines at most (whole on hover); and its round.
    assert re.search(r"\| Superpowers · 5 min( \d+ s)? \| Writing the .* \| .*… \| Round 2$", at[DOCS]["words"]), at[DOCS]
    assert page.js(f"return document.querySelector('#flow-box [data-node=\"wf:{DOCS}\"] title').textContent").endswith("on a phone")
    assert "Lab box" not in at[DOCS]["words"], "its route says it"
    assert at["s6-superpowers"]["words"] == "Everything joined up | Superpowers · Lab box · 10 min"
    assert page.js("return [...document.querySelectorAll('#flow-box .g-pname')].map(x => x.textContent)") == [
        "Sign-in API", "Sign-in page", "Docs · Lab box"]
    # What needs a look or is at work has its state's colour, the one the rest of the app gives it.
    tint = page.js("""const box = document.getElementById('flow-box'), probe = document.createElement('i'); box.append(probe);
        const of = t => { probe.style.color = 'var(--st-' + t + ')'; return getComputedStyle(probe).color; };
        const line = id => getComputedStyle(box.querySelector('[data-node="wf:' + id + '"] .g-card')).stroke;
        const got = Object.fromEntries(Object.entries({'s2-superpowers': 'failed', 's3-gitleaks': 'blocked', 's4-superpowers': 'waiting', 's5-superpowers': 'running'}).map(([id, t]) => [t, [line(id), of(t)]]));
        got.completed = [getComputedStyle(box.querySelector('[data-node="wf:s1-superpowers"] .g-glyph circle:last-of-type')).fill, of('completed')];
        probe.remove(); return got;""")
    assert all(a == b for a, b in tint.values()) and len({a for a, _b in tint.values()}) == 5, tint
    # Read aloud: its name, its state and its route.
    assert at[FORM]["said"].startswith("Sign-in form, Waiting, Sign-in page"), at[FORM]


# A step that is queued, and one tried again, say so in a word beside a mark that can be seen.
def test_a_queued_step_says_so(page):
    g = plan_graph.of_workflow(routes.wf(), {"s1-superpowers": "completed", API: "queued", FORM: "retrying", DOCS: "working"})
    assert draw(page, g, key="queued") == []
    at = cards(page)
    shot(page, "queued")
    assert at[API]["words"] == "Accounts and sessions | Superpowers · Queued", at[API]
    assert at[FORM]["words"] == "Sign-in form | Superpowers · Retrying", at[FORM]
    fills = page.js("""const of = id => getComputedStyle(document.querySelector('#flow-box [data-node="wf:' + id + '"] .g-glyph circle:last-of-type')).fill;
        const probe = document.createElement('i'); document.getElementById('flow-box').append(probe); probe.style.color = 'var(--st-retrying)';
        const got = [of('s4-superpowers'), getComputedStyle(probe).color, of('s2-superpowers')]; probe.remove(); return got;""")
    assert fills[0] == fills[1] != fills[2], fills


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
    draw(page, plan_graph.of_workflow(routes.wf()), key="keys")
    on = "return document.activeElement.dataset ? (document.activeElement.dataset.node || '').slice(3) : ''"
    page.js(f"document.querySelector('#flow-box [data-node=\"wf:{API}\"]').focus(); return 1")
    for key, to in (("ArrowRight", FORM), ("ArrowRight", DOCS), ("ArrowLeft", FORM), ("ArrowLeft", API), ("ArrowDown", SCAN)):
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
        const r = p.getBoundingClientRect(), over = b => !p.hidden && b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom;
        const all = [...h.querySelectorAll('[data-node] .g-card')].map(e => e.getBoundingClientRect()), b = h.querySelector('[data-node="wf:{node}"] .g-card').getBoundingClientRect();
        return {{open: !p.hidden, foot: p.classList.contains('g-under'), covered: all.filter(over).length, out: all.filter(x => x.left < c.left || x.right > c.right).length,
          shown: !over(b) && b.top >= c.top && b.bottom <= c.bottom, view: h.querySelector('.g-vp').getAttribute('transform')}};""")


# A card's details cover no other card: the drawing moves over for them, and back when they close; where there is
# no room for both they stand along the foot. A view the person moved meanwhile stays.
@pytest.mark.parametrize("way", ["ltr", "rtl"])
def test_the_graph_makes_room_for_an_opened_card(page, way):
    at = lambda node: f"#flow-box [data-node='wf:{node}']"
    draw(page, live(), w=1130, h=800, key="room-" + way, way=way)
    was = beside(page, DOCS)["view"]
    for node in (DOCS, API):        # (another card while they are open: the same room)
        page.click(at(node))
        got = beside(page, node)
        assert got["open"] and not got["foot"] and got["covered"] == got["out"] == 0 and got["shown"], got
        assert got["view"] != was, got
    shot(page, "details-beside-" + way)
    # A run that goes on meanwhile stays clear of them.
    draw(page, live(**{SCAN: "completed"}), w=1130, h=800, key="room-" + way, way=way)
    assert beside(page, API)["covered"] == 0
    page.press("Escape")
    got = beside(page, API)
    assert not got["open"] and got["view"] == was, got
    page.click(at(DOCS))
    beside(page, DOCS)
    page.js("[...document.querySelectorAll('#flow-box .g-tools button')].find(b => b.textContent === '+').click(); return 1")
    moved = beside(page, DOCS)["view"]
    page.click("#flow-box .g-close")
    assert beside(page, DOCS)["view"] != was and moved.split("scale")[1] == beside(page, DOCS)["view"].split("scale")[1]
    # A chat's width: along the foot, the drawing as large as it was.
    draw(page, live(), w=720, h=700, key="foot-" + way, way=way)
    was = beside(page, DOCS)["view"]
    page.click(at(DOCS))
    got = beside(page, DOCS)
    shot(page, "details-foot-" + way)
    assert got["foot"] and got["out"] == 0 and got["shown"], got
    assert got["view"].split("scale")[1] == was.split("scale")[1], (was, got)
    page.press("Escape")
    assert beside(page, DOCS)["view"] == was


# What a step does now changes all the time: its card grows once at most, and does not shrink again.
def test_a_card_keeps_its_height_while_what_it_does_changes(page):
    seen = []
    for now in ("Reading", "Writing the page about signing in, with a picture of each of its forms", "Checking"):
        g = live()
        next(n for n in g["nodes"] if n["id"] == "wf:" + FORM)["now"] = now
        assert draw(page, g, key="steady") == [], now
        seen.append(cards(page)[FORM]["h"])
    assert seen[0] < seen[1] == seen[2], seen


# Right to left the first route is at the right, a card's words start at its right, and the order down is the same.
def test_right_to_left_is_mirrored(page):
    g = plan_graph.of_workflow(routes.nested())
    assert draw(page, g, w=1000, key="rtl", way="rtl") == []
    at = cards(page)
    shot(page, "right-to-left")
    assert at[API]["x"] > at[FORM]["x"] > at[DOCS]["x"] and at["s6-superpowers"]["y"] > at[API]["y"]
    assert page.js(f"""const n = document.querySelector('#flow-box [data-node="wf:{API}"]'), c = n.querySelector('.g-card').getBoundingClientRect(), t = n.querySelector('.g-line').getBoundingClientRect();
        return c.right - t.right < 20 && t.left - c.left > 20""")


# A run that goes on: the same drawing, the same cards in place, the view on the work; one the person moved stays.
def test_a_run_goes_on_in_place_and_the_view_follows_it(page):
    draw(page, live(), key="live")
    page.js("const b = document.getElementById('flow-box'); b.host1 = b.querySelector('.g-host'); return 1")
    before = cards(page)
    draw(page, live(**{SCAN: "completed"}), key="live")
    after = cards(page)
    assert page.js("const b = document.getElementById('flow-box'); return b.host1 === b.querySelector('.g-host')")
    assert after[SCAN]["state"] == "completed" and {k: (v["x"], v["y"]) for k, v in before.items()} == {k: (v["x"], v["y"]) for k, v in after.items()}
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


# In a side panel, or on a phone: one column no wider than it, each part at the same time on its own line out of
# the split and back, and the toolbar one row with every function still named.
@pytest.mark.parametrize("w", [336, 482])
def test_a_narrow_place_is_one_column_with_nothing_cut(page, w):
    six = [{"n": i, **routes.BUILD, "does": "d", "title": f"Part {i}", "route": f"Part {i}", "minutes": 5} for i in range(1, 7)]
    for name, wf in (("routes", routes.wf()), ("nested", routes.nested()), ("team", teams.wf()), ("six", routes.wf(six))):
        g = plan_graph.of_workflow(wf)
        assert draw(page, g, w=w, h=700, key=f"slim-{name}-{w}") == [], name
        got = page.js("""const h = document.querySelector('#flow-box .g-host'), c = h.querySelector('.g-canvas').getBoundingClientRect();
            return {more: h.dataset.more, zoom: h.dataset.zoom, bar: h.querySelector('.g-bar').offsetHeight, row: h.querySelector('.g-bar').scrollWidth <= h.clientWidth,
              out: [...h.querySelectorAll('[data-node] .g-card, .g-inside, .g-fline, .g-pname')].map(e => e.getBoundingClientRect()).filter(r => r.left < c.left || r.right > c.right).length,
              slim: Math.min(...[...h.querySelectorAll('[data-node]:not(.k-io) .g-card')].map(e => e.getBoundingClientRect().width)),
              tools: [...h.querySelectorAll('.g-tools button')].filter(b => !b.hidden).map(b => !!b.getAttribute('aria-label') && b.offsetWidth > 0)}""")
        shot(page, f"narrow-{name}-{w}")
        assert got["more"] in ("", "down") and got["out"] == 0 and 0.86 <= float(got["zoom"]) <= 1, (name, got)
        assert got["bar"] <= 40 and got["row"] and all(got["tools"]) and len(got["tools"]) == 5, (name, got)
        assert got["slim"] >= 130, (name, got)
