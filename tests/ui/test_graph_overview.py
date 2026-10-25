# tests/ui/test_graph_overview.py
# Purpose: Checks in Chrome that the overview of a graph too large to read whole never
#   covers its drawing (harness/ui/page/graph.js), at desktop 1440x900 and phone
#   390x844.
# Used by: pytest (scripts/run_tests.py collects it).
#
# On a desktop the overview is a column beside the drawing (its map, "Whole graph" and
# the graph's stages in order), and the drawing is narrower by as much: no card, word or
# "More" button is under it, and the layout is the same with it or without it.
# The toolbar's Overview hides or shows it, and the choice is remembered; a stage
# pressed is brought into view, readable; the details beside the drawing cover none of
# the card they are about.
# Its » narrows it to a strip of the stages' marks (the drawing at least 150 px wider,
# at least as many of the graph's cards whole at Fit); « shows it whole again with a working map;
# that choice is remembered too.
# On a phone there is no map over the drawing: a line above it names the workflow in
# view, and its arrows go to the stage before or after, each shown readable (11 px);
# pressed, the line shows the stages as a list of cards in place of the drawing (name,
# state and how it went), and a card pressed shows that stage.
# A graph readable whole has no overview. A graph Fit shows as a part — even one only a little past
# readable (Fit shows it nearly whole, the "More" buttons saying what is past an edge) — has its
# overview beside the drawing on a wide view (the toolbar's Overview hides it), a stage line on a phone.
# Graph: the stand-in composed, resumed chain (simulated records,
# tests/ui/test_process_graph_browser.py); no agent ran and no model is asked.

from __future__ import annotations

import json
import time
import urllib.request

import pytest

from tests.planning.test_blueprints import _definition as _stack_definition
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team
from tests.support import graph_fit
from tests.ui.test_graph_readable import (
    FIT,
    HOST,
    SIZES,
    SWITCH,
    _look,
    _open,
    _serve,
)
from tests.ui.test_process_graph_browser import IDS, standin_chain

pytestmark = pytest.mark.browser

# Where the overview and the drawing are on screen (CSS px), and what the overview says.
WHERE = """
  const host = HOST, r = e => { if (!e || e.closest('[hidden]')) return null; const b = e.getBoundingClientRect(); return b.width ? [b.left, b.top, b.right, b.bottom] : null; };
  await new Promise(r => setTimeout(r, 300));
  const canvas = host.querySelector('.g-canvas'), btn = host.querySelector('[id$=graph-overview]');
  const font = e => parseFloat(getComputedStyle(e).fontSize);
  const stages = [...host.querySelectorAll('[data-part=graph-stages] button')].map(b => ({id: b.dataset.stage, state: b.dataset.state,
    name: b.querySelector('.g-sname').textContent, line: b.querySelector('.g-sline').textContent, current: b.getAttribute('aria-current') === 'true',
    box: r(b), px: Math.min(font(b.querySelector('.g-sname')), font(b.querySelector('.g-sline')))}));
  const list = host.querySelector('[data-part=graph-stage-list]');
  return {svg: r(host.querySelector('.g-canvas > svg')), canvas: r(canvas), inner: canvas.clientWidth, side: r(host.querySelector('[data-part=graph-overview]')),
          nav: r(host.querySelector('[data-part=graph-nav]')), list: r(list), listWide: list.scrollWidth <= list.clientWidth + 1,
          button: btn.hidden ? null : btn.getAttribute('aria-pressed'), more: [...host.querySelectorAll('.g-more:not([hidden])')].map(r),
          where: host.querySelector('[data-part=graph-where]').dataset.stage || '', expanded: host.querySelector('[data-part=graph-where]').getAttribute('aria-expanded'),
          prev: host.querySelector('[data-part=graph-prev]').disabled, next: host.querySelector('[data-part=graph-next]').disabled,
          stages, pos: HaskapGraph.state(host.dataset.run).pos};
""".replace("HOST", HOST)
OVERVIEW = f"{HOST}.querySelector('[id$=graph-overview]').click();"
FOLD = f"{HOST}.querySelector('[data-part=graph-fold]').click();"
WHERE_BTN = f"{HOST}.querySelector('[data-part=graph-where]').click();"
PREV = f"{HOST}.querySelector('[data-part=graph-prev]').click();"
NEXT = f"{HOST}.querySelector('[data-part=graph-next]').click();"


# Runs the script `before`, then reads where the overview, the drawing, the phone line
# and the stage list are on screen and what the overview says.
# Returns: the dict built by WHERE.
def _where(page, before: str = "") -> dict:
    return page.js(before + WHERE)


# Returns a script that presses the overview's stage button for stage id `sid`.
def _stage(sid: str) -> str:
    return f"{HOST}.querySelector('[data-part=graph-stages] [data-stage=\"{sid}\"]').click();"


# Writes the stand-in resumed chain, serves it, and opens the resumed run's Graph tab
# signed in at `size`; skips when there is no headless Chrome.
# Returns: the server, the page, the resumed run's id and its graph as the server's API
# answers it.
def _chain(world, tmp_path, size):  # noqa: F811
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    _a, b = standin_chain(root, _stack_definition(world, IDS))
    srv, base = _serve(root)
    session = signin.owner_session(base)
    req = urllib.request.Request(f"{base}/api/run/{b.name}/graph", headers=signin.headers(session))
    with urllib.request.urlopen(req, timeout=30) as r:
        graph = json.loads(r.read())
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *SIZES[size])
    signin.open_signed_in(page, base, "/", session=session)
    _open(page, b.name)
    return srv, page, b.name, graph


# Closes the page and stops the server.
def _close(srv, page):
    page.close()
    srv.shutdown()
    srv.server_close()


# Tells whether box `a` lies within box `b` (left, top, right, bottom), allowing `slack`
# px.
def _inside(a, b, slack=0.5) -> bool:
    return a[0] >= b[0] - slack and a[1] >= b[1] - slack and a[2] <= b[2] + slack and a[3] <= b[3] + slack


# On a desktop the overview column sits beside the drawing, lists the stages in flow
# order with their states, keeps a pressed card clear of the details panel, and its
# hidden or shown choice survives a reload; hidden, the drawing takes the canvas's
# width with the same layout; a stage pressed in it is brought into view, readable.
def test_on_a_desktop_the_overview_is_beside_the_drawing_and_hiding_it_is_remembered(world, tmp_path):  # noqa: F811
    srv, page, _run, graph = _chain(world, tmp_path, "desktop")
    try:
        on = _where(page, FIT)
        fit = _look(page)
        # The details of a card the details panel would cover: the card is moved clear of them, and no further.
        # (Zoomed in a step when no card at Fit stands where the panel opens.)
        find = f"""const host = {HOST}, svg = host.querySelector('.g-canvas > svg').getBoundingClientRect(), edge = host.querySelector('.g-canvas').getBoundingClientRect().right - 350;
            const e = [...host.querySelectorAll('.g-canvas > svg .g-node[data-node]')].find(e => {{ const a = e.getBoundingClientRect();
              return a.left >= svg.left + 120 && a.right <= svg.right && a.right > edge && a.top >= svg.top && a.bottom <= svg.bottom; }});
            if (!e) {{ host.querySelector('[id$=graph-zoom-in]').click(); await new Promise(r => setTimeout(r, 400)); return null; }}
            e.dispatchEvent(new MouseEvent('click', {{bubbles: true}})); await new Promise(r => setTimeout(r, 300));
            const a = e.getBoundingClientRect(), p = host.querySelector('[data-part=graph-details]').getBoundingClientRect();
            const out = {{id: e.dataset.node, right: a.right, panel: p.left}};
            host.querySelector('.g-panel .g-close').click(); return out"""
        card = None
        for _ in range(4):
            card = card or page.js(find)
        page.js(FIT + " return 1")
        off = _where(page, OVERVIEW)
        off_fit = _look(page, FIT)
        # Remembered: the page opened again has it hidden; shown again, it is beside the drawing again.
        page.js("location.reload(); return 1")
        time.sleep(1)
        page.js("await until(() => document.querySelectorAll('#panel-graph svg .g-node').length > 5, 20000);"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        again = _where(page)
        shown = _where(page, OVERVIEW)
        stored = page.js("return localStorage.getItem('haskap.graph.overview')")
        # A stage pressed in the column: Long-horizon, in view and readable.
        chosen = _where(page, _stage("group:long-horizon"))
        chosen_look = _look(page)
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    read = graph_fit.READ_PX["desktop"]
    # Beside the drawing, never over it: the drawing's room ends where the column begins.
    assert on["button"] == "true" and on["side"] and on["nav"] is None, on
    assert on["svg"][2] <= on["side"][0] + 0.5 and _inside(on["side"], on["canvas"], 1.5), on
    assert on["svg"][2] - on["svg"][0] == pytest.approx(on["inner"] - (on["side"][2] - on["side"][0]), abs=1), on
    assert on["more"] and all(_inside(m, on["svg"]) for m in on["more"]), on
    # The readable view, its words at least 9 px, every card drawn in the drawing's own room.
    assert fit["min"] >= read - 0.01 and fit["overview"] == "side", fit
    # The graph's stages in the order the work flows: its workflows (each
    # with its state and how it went) between the steps outside them.
    workflows = [g["id"] for g in graph["groups"]]
    ids = [x["id"] for x in on["stages"]]
    assert [i for i in ids if i.startswith("group:")] == workflows, (ids, workflows)
    assert ids[0] == "step:ticket" and ids.index("group:prepare") < ids.index("group:long-horizon") < ids.index("group:quality-refinement"), ids
    assert [x["id"] for x in on["stages"] if x["current"]] == ["group:quality-refinement"], on["stages"]
    by = {x["id"]: x for x in on["stages"]}
    assert by["group:long-horizon"]["name"] == "Long-horizon project" and "iterations" in by["group:long-horizon"]["line"], by
    words = {"Completed", "Paused", "Waiting", "Planned", "Failed", "Not reached", "Working", "Warning", "Blocked", "Stopped", "Not applicable"}
    assert all(any(x["line"].startswith(w) for w in words) for x in on["stages"]), on["stages"]
    # The details: the card they are about is clear of them, beside them.
    assert card and card["panel"] - 40 <= card["right"] <= card["panel"], card
    # Hidden: the drawing has the canvas's whole width; the layout is the same either way.
    assert off["button"] == "false" and off["side"] is None, off
    assert off["svg"][2] - off["svg"][0] == pytest.approx(off["inner"], abs=1), off
    assert off["pos"] == on["pos"] and off_fit["fit"] == "readable" and off_fit["overview"] == "", off_fit
    assert again["button"] == "false" and again["side"] is None, again
    assert shown["button"] == "true" and shown["side"] and stored == "on", (shown, stored)
    # Pressed: that stage in view (its name over its region), readable, and marked as in view.
    assert [x["id"] for x in chosen["stages"] if x["current"]] == ["group:long-horizon"], chosen["stages"]
    assert "group:long-horizon" in chosen_look["heads"] and chosen_look["min"] >= read - 0.01, chosen_look
    assert "state:long-horizon:plan" in chosen_look["inside"], chosen_look


# Reads the overview's fold button (text, expanded state, label, box) and whether the
# map, "Whole graph" and stage names are shown.
def _fold(page) -> dict:
    return page.js(f"""const host = {HOST}, b = host.querySelector('[data-part=graph-fold]'), side = host.querySelector('[data-part=graph-overview]');
        const r = e => {{ const a = e.getBoundingClientRect(); return a.width ? [a.left, a.top, a.right, a.bottom] : null; }};
        return {{text: b.textContent, expanded: b.getAttribute('aria-expanded'), label: b.getAttribute('aria-label'), box: r(b),
                 whole: r(host.querySelector('[id$=graph-whole]')), map: r(side.querySelector('.g-mini svg')),
                 names: [...side.querySelectorAll('.g-sname, .g-sline')].filter(e => e.getBoundingClientRect().width > 0).length}}""")


# On a desktop » narrows the overview to a strip of stage marks with a wider drawing and
# more cards in view, the choice survives a reload, and « restores the column with a map
# that still moves the view.
def test_on_a_desktop_the_overview_narrows_to_its_stages_marks_and_back_remembered(world, tmp_path):  # noqa: F811
    from tests.ui.test_graph_browser import _mouse
    from tests.ui.test_graph_readable import _map_point

    srv, page, run, _graph = _chain(world, tmp_path, "desktop")
    try:
        whole = _where(page, FIT)
        whole_fit = _look(page)
        whole_fold = _fold(page)
        # Narrowed: a view made by Fit made again for the wider drawing.
        narrow_look = _look(page, FOLD)
        narrow_fit = _look(page, FIT)
        narrow = _where(page)
        narrow_fold = _fold(page)
        # A mark pressed: its stage in view, readable, marked.
        chosen = _where(page, _stage("group:long-horizon"))
        chosen_look = _look(page)
        # Remembered: the page opened again has it narrowed.
        page.js("location.reload(); return 1")
        time.sleep(1)
        page.js("await until(() => document.querySelectorAll('#panel-graph svg .g-node').length > 5, 20000);"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        again = _where(page)
        stored = page.js("return localStorage.getItem('haskap.graph.stages')")
        # Shown whole again: the column and its map, which still moves the view.
        back = _where(page, FOLD + FIT)
        # (By way of a phone's width and back: the column as it was.)
        page.size(390, 844)
        time.sleep(0.5)
        page.size(1440, 900)
        time.sleep(0.5)
        back_fold = _fold(page)
        st = page.js(f"return HaskapGraph.state({run!r})")
        px, py = st["pos"]["state:long-horizon:plan"]
        w, hh = st["size"]["state:long-horizon:plan"]
        mx, my = _map_point(page, px + w / 2, py + hh / 2)
        _mouse(page, "mousePressed", mx, my)
        _mouse(page, "mouseReleased", mx, my)
        went = _look(page)
        stored_back = page.js("return localStorage.getItem('haskap.graph.stages')")
        # The whole graph, small, then narrowed: made again for the wider drawing, larger.
        small = _look(page, f"{HOST}.querySelector('[id$=graph-whole]').click();")
        small_narrow = _look(page, FOLD)
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    read = graph_fit.READ_PX["desktop"]
    ids = [x["id"] for x in whole["stages"]]
    assert whole_fold["text"] == "»" and whole_fold["expanded"] == "true" and _inside(whole_fold["box"], whole["side"]), whole_fold
    # » beside "Whole graph", under the map: the column no taller for it.
    assert whole_fold["map"] and whole_fold["whole"] and abs(whole_fold["whole"][1] - whole_fold["box"][1]) < 8, whole_fold
    assert whole_fold["names"] == 2 * len(whole["stages"]), whole_fold
    # Narrowed: a strip beside the drawing, never over it; the drawing wider by what the strip gave back.
    width = narrow["side"][2] - narrow["side"][0]
    assert 30 <= width <= 40 and narrow["button"] == "true" and narrow["nav"] is None, narrow
    assert narrow["svg"][2] <= narrow["side"][0] + 0.5 and _inside(narrow["side"], narrow["canvas"], 1.5), narrow
    assert narrow["svg"][2] - narrow["svg"][0] == pytest.approx(narrow["inner"] - width, abs=1), narrow
    assert narrow["svg"][2] - narrow["svg"][0] >= whole["svg"][2] - whole["svg"][0] + 150, (narrow["svg"], whole["svg"])
    assert narrow["more"] and all(_inside(m, narrow["svg"]) for m in narrow["more"]), narrow
    # (A "More" at the drawing's right edge only when the drawing is wider than it: the workflow
    # view of this chain is taller than wide, so its More is below.)
    # Only the marks: no map, no names (each mark's name and state are its label and tooltip).
    assert narrow_fold["map"] is None and narrow_fold["whole"] is None and narrow_fold["names"] == 0, narrow_fold
    # Its expand control at its top, the stages' marks below it in the same order, each inside it.
    assert narrow_fold["text"] == "«" and narrow_fold["expanded"] == "false" and "Show the overview whole" in narrow_fold["label"], narrow_fold
    assert _inside(narrow_fold["box"], narrow["side"]) and all(x["box"] and _inside(x["box"], narrow["side"]) and x["box"][1] >= narrow_fold["box"][3]
                                                              for x in narrow["stages"]), narrow["stages"]
    assert [x["id"] for x in narrow["stages"]] == ids and [x["id"] for x in narrow["stages"] if x["current"]] == ["group:quality-refinement"]
    # The same layout, read at Fit as large, with more of its cards whole in view.
    assert narrow["pos"] == whole["pos"] and narrow_fit["fit"] == "readable" and narrow_fit["min"] >= read - 0.01, narrow_fit
    assert narrow_look["t"] == pytest.approx(narrow_fit["t"]), (narrow_look["t"], narrow_fit["t"])
    assert narrow_fit["overview"] == "marks" and narrow_fit["side"], narrow_fit
    # (As many or more: this chain's workflow view is taller than wide.)
    assert len(narrow_fit["inside"]) >= len(whole_fit["inside"]), (
        len(narrow_fit["inside"]), len(whole_fit["inside"]))
    assert [x["id"] for x in chosen["stages"] if x["current"]] == ["group:long-horizon"], chosen["stages"]
    assert "group:long-horizon" in chosen_look["heads"] and chosen_look["min"] >= read - 0.01, chosen_look
    assert again["side"] and again["side"][2] - again["side"][0] == pytest.approx(width, abs=1) and stored == "marks", (again, stored)
    # Whole again: the column as it was, its map moving the view to the point pressed.
    assert back["side"][2] - back["side"][0] == pytest.approx(whole["side"][2] - whole["side"][0], abs=1) and stored_back == "whole", back
    assert back["svg"][2] - back["svg"][0] == pytest.approx(whole["svg"][2] - whole["svg"][0], abs=1), (back["svg"], whole["svg"])
    assert "state:long-horizon:plan" in went["inside"] and went["side"], went
    assert back_fold == whole_fold | {"box": back_fold["box"], "whole": back_fold["whole"], "map": back_fold["map"]}, back_fold
    assert back_fold["whole"] and abs(back_fold["whole"][1] - back_fold["box"][1]) < 8, back_fold
    assert small["fit"] == small_narrow["fit"] == "whole" and small["out"] == small_narrow["out"] == [], (small, small_narrow)
    for v in (small, small_narrow):
        bd, t = v["bounds"], v["t"]
        assert t["x"] + (bd["minX"] + bd["maxX"]) / 2 * t["k"] == pytest.approx(v["w"] / 2, abs=2), v
    assert small_narrow["w"] >= small["w"] + 150 and small_narrow["t"]["k"] >= small["t"]["k"] - 1e-9, (small, small_narrow)


# On a phone a line above the drawing steps through every stage readable at one scale,
# opens a list of readable stage cards that Escape closes, and a listed card shows that
# workflow.
def test_on_a_phone_a_line_above_the_drawing_steps_between_workflows_and_lists_them(world, tmp_path):  # noqa: F811
    srv, page, _run, _graph = _chain(world, tmp_path, "phone")
    try:
        fit = _where(page, FIT)
        prev = _where(page, PREV)
        prev_look = _look(page)
        back = _where(page, NEXT)
        # To the first stage, then to the last.
        firsts = [_where(page, PREV) for _ in range(8)]
        lasts = [_where(page, NEXT) for _ in range(10)]
        last_look = _look(page)
        listed = _where(page, WHERE_BTN)
        page.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        page.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        escaped = _where(page)
        _where(page, WHERE_BTN)
        chosen = _where(page, f"{HOST}.querySelector('[data-part=graph-stage-list] [data-stage=\"group:long-horizon\"]').click();")
        chosen_look = _look(page)
        _where(page, WHERE_BTN)
        whole = _look(page, f"{HOST}.querySelector('[id$=graph-whole]').click();")
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    read = graph_fit.READ_PX["phone"]
    ids = [x["id"] for x in fit["stages"]]
    # No map over the drawing: the line above it, the Overview button not shown.
    assert fit["side"] is None and fit["button"] is None and fit["nav"] and fit["nav"][3] <= fit["canvas"][1] + 0.5, fit
    assert fit["where"] == "group:quality-refinement" and not fit["prev"] and not fit["next"], fit
    # The stage before: Long-horizon, in view and readable; the one after: back.
    assert prev["where"] == "group:long-horizon" and "group:long-horizon" in prev_look["heads"], (prev["where"], prev_look["heads"])
    assert prev_look["min"] >= read - 0.01 and "state:long-horizon:plan" in prev_look["inside"], prev_look
    assert back["where"] == "group:quality-refinement", back["where"]
    # Every stage is reached in turn, the first and the last with nothing beyond them.
    assert firsts[-1]["where"] == ids[0] and firsts[-1]["prev"] and not firsts[-1]["next"], firsts[-1]
    assert [w["where"] for w in firsts[:2]] == [ids[ids.index("group:quality-refinement") - 1], ids[ids.index("group:quality-refinement") - 2]]
    assert lasts[-1]["where"] == ids[-1] and lasts[-1]["next"] and not lasts[-1]["prev"], lasts[-1]
    assert [w["where"] for w in lasts[:len(ids) - 1]] == ids[1:], [w["where"] for w in lasts]
    assert ids[-1] in last_look["inside"] and last_look["min"] >= read - 0.01, last_look
    # One size from stage to stage: a small one (the last, one card) no larger than its cards' own size.
    assert prev_look["t"]["k"] == pytest.approx(1.0) and last_look["t"]["k"] == pytest.approx(1.0), (prev_look["t"], last_look["t"])
    # The list: in place of the drawing, every stage a card of readable words, none wider than the screen.
    assert listed["list"] and _inside(listed["list"], listed["canvas"], 1.5) and listed["expanded"] == "true", listed
    assert listed["list"][2] - listed["list"][0] >= listed["canvas"][2] - listed["canvas"][0] - 3, listed
    assert listed["listWide"] and all(x["px"] >= read and x["box"] and x["box"][2] <= listed["canvas"][2] for x in listed["stages"]), listed["stages"]
    assert [x["id"] for x in listed["stages"]] == ids and all(x["name"] and x["line"] for x in listed["stages"]), listed["stages"]
    assert escaped["list"] is None and escaped["expanded"] == "false", escaped
    # A card pressed: the list closes and that workflow is shown, readable.
    assert chosen["list"] is None and chosen["where"] == "group:long-horizon", chosen
    assert "group:long-horizon" in chosen_look["heads"] and chosen_look["min"] >= read - 0.01, chosen_look
    # The whole drawing is still there, small, for its shape.
    assert whole["fit"] == "whole" and whole["out"] == [] and whole["list"] == "", whole


# With every workflow folded the graph is readable whole at Fit and shows no overview,
# phone line or Overview button.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_graph_readable_whole_has_no_overview(world, tmp_path, size):  # noqa: F811
    srv, page, _run, _graph = _chain(world, tmp_path, size)
    try:
        # Every workflow folded: readable whole at Fit, on a desktop and a phone.
        folded = _where(page, SWITCH + FIT)
        look = _look(page)
        page.js(SWITCH + " return 1")
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    # (On a phone its edges' words are a little past the readable whole: Fit shows every card, readable.)
    assert look["out"] == [] and look["min"] >= graph_fit.READ_PX[size] - 0.01 and look["overview"] == "", look
    assert folded["side"] is None and folded["nav"] is None and folded["button"] is None, folded


# A full-screen window sized so the whole chain fits at only 0.85 of the readable size: Fit shows
# it as a readable part (nearly whole, the "More" buttons saying what is past an edge), so a graph
# well past readable — short of large, but more than the grace — has its overview beside the drawing.
def test_a_graph_past_readable_gets_the_overview(world, tmp_path):  # noqa: F811
    srv, page, run, _graph = _chain(world, tmp_path, "desktop")
    try:
        page.js(f"{HOST}.querySelector('[id$=graph-full]').click(); await new Promise(r => setTimeout(r, 400)); return 1")
        st = page.js(f"""const s = HaskapGraph.state({run!r}), c = {HOST}.querySelector('.g-canvas');
            return {{bounds: s.bounds, read: s.read, cw: c.clientWidth, ch: c.clientHeight, w: innerWidth, h: innerHeight}}""")
        b = st["bounds"]
        k = st["read"] * 0.85
        cw, ch = (b["maxX"] - b["minX"]) * k + 48, (b["maxY"] - b["minY"]) * k + 48
        # The window that gives the canvas that room (in both directions: Fit takes the smaller).
        page.size(int(st["w"] + cw - st["cw"]) + 1, int(st["h"] + ch - st["ch"]) + 1)
        time.sleep(0.6)
        near = _look(page, FIT)
        where = _where(page)
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    # It is a part (not whole), so the overview is beside the drawing and the button is pressed.
    assert near["fit"] == "readable" and near["min"] >= graph_fit.READ_PX["desktop"] - 0.01, near
    assert near["overview"] == "side" and where["side"] is not None and where["button"] == "true", (near, where)


# After the person zooms, the overview goes when the graph changes to one small enough
# to read whole and comes back when it is large again.
# The graph the page fetches is swapped in the page by a stand-in fetch.
def test_the_overview_follows_the_graph_as_it_changes(world, tmp_path):  # noqa: F811
    srv, page, run, graph = _chain(world, tmp_path, "desktop")
    # (Two cards that stood side by side: a card keeps its place when the graph changes, and the
    # workflow view of this chain puts its final checks far below them.)
    keep = {"step:ticket", "agent:research"}
    small = dict(graph, version="small", groups=[], loops=[], nodes=[n for n in graph["nodes"] if n["id"] in keep],
                 edges=[e for e in graph["edges"] if e["from"] in keep and e["to"] in keep])
    small["rows"] = [r for r in graph["rows"] if any(n["row"] == r["id"] for n in small["nodes"])]
    swap = """window.__graph = GRAPH; const real = window.__realFetch || (window.__realFetch = window.fetch);
        window.fetch = (u, o) => String(u).includes('/api/run/RUN/graph') ? Promise.resolve(new Response(JSON.stringify(window.__graph),
          {status: 200, headers: {'Content-Type': 'application/json'}})) : real(u, o);
        HaskapGraph.refresh('RUN'); await until(() => HOST.dataset.version === 'VERSION', 20000); return 1"""
    try:
        large = _where(page, FIT)
        page.js(f"{HOST}.querySelector('[id$=graph-zoom-in]').click(); return 1")
        page.js(swap.replace("GRAPH", json.dumps(small)).replace("RUN", run).replace("HOST", HOST).replace("VERSION", "small"))
        became_small = _where(page)
        page.js(swap.replace("GRAPH", json.dumps(dict(graph, version="large-again"))).replace("RUN", run).replace("HOST", HOST)
                .replace("VERSION", "large-again"))
        became_large = _where(page)
        assert not page.errors, page.errors
    finally:
        _close(srv, page)
    assert large["side"] and large["button"] == "true", large
    assert became_small["side"] is None and became_small["button"] is None and len(became_small["pos"]) == len(keep), became_small
    assert became_large["side"] and became_large["button"] == "true", became_large
