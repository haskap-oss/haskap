# tests/ui/test_graph_readable.py
# Purpose: Checks that a large run graph is readable at Fit, with an overview, in Chrome
#   on a desktop (1440x900) and a phone (390x844).
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_graph_edges_and_attempts.py (FIT, HOST, SIZES, _open, _serve),
#   tests/ui/test_graph_overview.py (FIT, HOST, SIZES, SWITCH, _look, _map_point, _open,
#   _serve).
#
# Fit (harness/ui/page/graph.js) never shows a graph's words smaller than 9 px on a
# desktop and 11 px on a phone (tests/support/graph_fit.py READ_PX). A graph that would
# be smaller whole is fitted at its current workflow (or about the work going on) at a
# readable size instead; one that is readable whole is still fitted whole.
# The first view is as readable, with every step of every workflow shown (the default);
# the one switch gives "Show every step" and "Fold workflows", and switching there and
# back returns the same view.
# The overview (beside the drawing on a desktop, never over it) shows the whole graph
# and the part in view; pressing it moves the view there; its "Whole graph" shows all of
# it small, and Fit makes it readable again. On a phone the line above the drawing and
# its list of stages take the map's place (tests/ui/test_graph_overview.py).
# The 300-DPI export is the complete graph whatever part is in view. With reduced motion
# asked for, Fit is applied at once, with no transition.
# Graphs: the stand-in composed, resumed chain (simulated records,
# tests/ui/test_process_graph_browser.py) and a stand-in plan of five loop workflows
# made from its graph. No agent runs and no model is asked.

from __future__ import annotations

import copy
import json
import re
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from tests.planning.test_blueprints import _definition as _stack_definition
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team
from tests.support import graph_fit
from tests.ui.test_graph_browser import _mouse
from tests.ui.test_process_graph_browser import IDS, standin_chain

pytestmark = pytest.mark.browser
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HOST = "document.querySelector('#panel-graph [data-part=graph]')"

# The graph as it is on screen now: the smallest word's size, which cards are
# (partly) outside the drawing's own room (the canvas less the overview
# beside it), and the view, the overview and its outline.
LOOK = """
  const host = HOST, key = host.dataset.run;
  await new Promise(r => setTimeout(r, 350));
  const c = host.querySelector('.g-canvas > svg').getBoundingClientRect(), out = [], inside = [];
  for (const e of host.querySelectorAll('.g-canvas > svg .g-node')) {
    const r = e.getBoundingClientRect();
    (r.left < c.left - 1 || r.right > c.right + 1 || r.top < c.top - 1 || r.bottom > c.bottom + 1 ? out : inside).push(e.dataset.node);
  }
  let min = 99;
  for (const t of host.querySelectorAll('.g-canvas > svg text')) {
    if (!t.textContent.trim() || !t.getBoundingClientRect().width) continue;
    min = Math.min(min, parseFloat(getComputedStyle(t).fontSize) * t.getScreenCTM().a);
  }
  const heads = [...host.querySelectorAll('.g-canvas > svg .g-group')].filter(g => {
    const r = g.querySelector('.g-ghead').getBoundingClientRect();
    return r.top >= c.top && r.bottom <= c.bottom && r.left >= c.left && r.left < c.right; }).map(g => g.dataset.group);
  const st = HaskapGraph.state(key), mini = host.querySelector('[data-part=graph-overview]');
  const map = mini.querySelector('svg'), view = map.querySelector('.m-view');
  return {min, out, inside, heads, t: st.t, fit: st.fit, read: st.read, bounds: st.bounds, w: st.view[0], h: st.view[1],
          overview: host.dataset.overview, side: !mini.hidden && mini.getBoundingClientRect().left >= c.right - 0.5,
          viewBox: map.getAttribute('viewBox'),
          outline: view ? ['x', 'y', 'width', 'height'].map(a => +view.getAttribute(a)) : null,
          nav: host.querySelector('[data-part=graph-where]').dataset.stage || '', list: host.dataset.list || '',
          ids: [...host.querySelectorAll('.g-canvas > svg .g-node')].map(e => e.dataset.node).sort()};
""".replace("HOST", HOST)
FIT = "HOST.querySelector('[id$=graph-fit]').click();".replace("HOST", HOST)
SWITCH = "HOST.querySelector('[id$=graph-groups]').click();".replace("HOST", HOST)


# Builds a plan of `want` loop workflows from a composed run's graph by copying its loop
# workflows in turn after the last one.
# Each copy has its ids, rows and machine renamed and is handed on from the loop before
# it by a "Candidate" hand-off edge.
# Returns: a deep copy of `g` with the extra loops and version "five-loops"; `g` is not
# changed.
def five_loops(g: dict, want: int = 5) -> dict:
    g = copy.deepcopy(g)
    loops = [gr for gr in g["groups"] if gr.get("kind") == "loop"]
    n = 0
    while sum(gr.get("kind") == "loop" for gr in g["groups"]) < want:
        src = loops[n % len(loops)]
        n += 1
        bp = src["id"].split(":", 1)[1]
        new = f"{bp}-{n + 1}"

        # Renames the copied blueprint id inside a string to the new copy's id;
        # non-strings pass through.
        def sub(s, bp=bp, new=new):
            return re.sub(rf"(?<![\w-]){re.escape(bp)}(?![\w-])", new, s) if isinstance(s, str) else s
        ids, rows = set(src["nodes"]), set(src["rows"])
        nodes = [dict(x, id=sub(x["id"]), row=sub(x["row"]), parent=sub(x.get("parent")),
                      attached_to=sub(x.get("attached_to")), owner=sub(x.get("owner")))
                 for x in g["nodes"] if x["id"] in ids or x.get("parent") in ids]
        edges = [dict(e, id=sub(e["id"]), **{"from": sub(e["from"]), "to": sub(e["to"])})
                 for e in g["edges"] if e["from"] in ids and e["to"] in ids]
        rws = [dict(r, id=sub(r["id"]), machine=sub(r.get("machine", "")), side_of=sub(r.get("side_of", "")))
               for r in g["rows"] if r["id"] in rows]
        loop_rows = {x for gr in g["groups"] if gr.get("kind") == "loop" for x in gr["rows"]}
        last = max(i for i, r in enumerate(g["rows"]) if r["id"] in loop_rows)
        g["rows"][last + 1:last + 1] = rws
        prev = [gr for gr in g["groups"] if gr.get("kind") == "loop"][-1]
        gr = dict(src, id=f"group:{new}", blueprint=new, label=f"{src['label']} ({n + 1})", final=False,
                  rows=[r["id"] for r in rws], nodes=[sub(i) for i in src["nodes"]])
        g["groups"].insert(g["groups"].index(prev) + 1, gr)
        g["nodes"] += nodes
        g["edges"] += edges
        done = next((x for x in prev["nodes"] if x.endswith(":done")), prev["nodes"][-1])
        g["edges"].append({"id": f"handoff:{done}->{gr['nodes'][0]}", "from": done, "to": gr["nodes"][0],
                           "kind": "handoff", "state": "done", "label": "Candidate", "conditional": False, "taken": 1})
    g["version"] = "five-loops"
    return g


# Starts a UI server on a free port over the runs folder `root`, in a daemon thread.
# Returns: the server and its base URL; the caller shuts it down.
def _serve(root: Path):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=root.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# Opens the run's Graph tab and waits until its cards and fonts are drawn, scrolled to
# the graph's bar.
# When `graph` is given, the page's fetch of the run's graph is answered with it (from
# window.__graph) instead of the run's own.
def _open(page, run_id: str, graph: dict | None = None) -> None:
    if graph is not None:
        page.js("await until(() => document.body && window.HaskapGraph, 20000);"
                f" window.__graph = {json.dumps(graph)}; const real = window.fetch;"
                f" window.fetch = (u, o) => String(u).includes('/api/run/{run_id}/graph')"
                " ? Promise.resolve(new Response(JSON.stringify(window.__graph), {status: 200,"
                " headers: {'Content-Type': 'application/json'}})) : real(u, o); return 1")
    page.js(f"location.hash = '#run/{run_id}/graph';"
            " await until(() => document.querySelectorAll('#panel-graph svg .g-node').length > 5, 20000);"
            " await document.fonts.ready; await new Promise(r => setTimeout(r, 600));"
            " document.querySelector('#panel-graph .g-bar').scrollIntoView({block: 'start'}); window.scrollBy(0, -70);"
            " return 1")


# Runs the optional JS `before` and then measures the graph on screen (LOOK).
# Returns: the LOOK measurements (smallest word size, cards outside and inside the
# drawing's room, workflow heads in view, view state, overview and its outline).
def _look(page, before: str = "") -> dict:
    return page.js(before + LOOK)


# Returns the screen point where graph point (gx, gy) is drawn in the overview's map.
def _map_point(page, gx: float, gy: float) -> tuple[float, float]:
    return tuple(page.js(f"""const map = {HOST}.querySelector('[data-part=graph-overview] svg'), r = map.getBoundingClientRect();
        const [x0, y0, bw, bh] = map.getAttribute('viewBox').split(' ').map(Number);
        return [r.left + ({gx} - x0) * r.width / bw, r.top + ({gy} - y0) * r.height / bh]"""))


# The resumed composed chain opens and fits readable at Refine against a rubric with the
# overview; going to Long-horizon (map press on a desktop, stage list on a phone), Whole
# graph, the fold switch and Fit keep the same views; the export is complete at 300 DPI;
# reduced motion applies Fit at once.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_large_composed_run_is_readable_at_fit_with_an_overview(world, tmp_path, size):  # noqa: F811
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    _a, b = standin_chain(root, _stack_definition(world, IDS))
    srv, base = _serve(root)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *SIZES[size])
    read = graph_fit.READ_PX[size]
    try:
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        _open(page, b.name)
        first = _look(page)
        fit = _look(page, FIT)
        if size == "desktop":
            # Pressed in the overview's map at Long-horizon's first state: the view goes there, as large.
            st = page.js(f"return HaskapGraph.state({b.name!r})")
            px, py = st["pos"]["state:long-horizon:plan"]
            w, hh = st["size"]["state:long-horizon:plan"]
            mx, my = _map_point(page, px + w / 2, py + hh / 2)
            _mouse(page, "mousePressed", mx, my)
            _mouse(page, "mouseReleased", mx, my)
            went = _look(page)
        else:
            # A phone: Long-horizon chosen in the list of stages (the line above the drawing opens it).
            listed = _look(page, f"{HOST}.querySelector('[data-part=graph-where]').click();")
            went = _look(page, f"{HOST}.querySelector('[data-part=graph-stage-list] [data-stage=\"group:long-horizon\"]').click();")
        # The whole graph, small; Fit makes it readable again, the very same view.
        whole = _look(page, f"{HOST}.querySelector('[id$=graph-whole]').click();")
        # Whole stays whole through the switch, there and back.
        whole_folded = _look(page, SWITCH)
        whole_back = _look(page, SWITCH)
        again = _look(page, FIT)
        # The one switch, there and back: the same drawing and view as before.
        folded = _look(page, SWITCH)
        folded_fit = _look(page, FIT)
        back = _look(page, SWITCH)
        back_fit = _look(page, FIT)
        # The export is the complete graph, whatever part of it is in view.
        exp = page.js(f"const m = await HaskapGraph.exportPng({b.name!r}, {{download: false}});"
                      " return m && {ids: Object.keys(m.states).sort(), nodes: m.nodes, dpi: m.dpi}")
        # Reduced motion: no transition on the view; Fit is there at once.
        motion = page.js(f"""const host = {HOST}, vp = host.querySelector('.g-vp');
            host.querySelector('[id$=graph-zoom-in]').click();
            host.querySelector('[id$=graph-fit]').click();
            const now = vp.getAttribute('transform');
            await new Promise(r => setTimeout(r, 300));
            return {{now, later: vp.getAttribute('transform'), transition: getComputedStyle(vp).transitionDuration,
                     reduce: matchMedia('(prefers-reduced-motion: reduce)').matches}}""")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    # Too small to read whole: Fit is readable, a part of the graph: the
    # latest workflow that ran (Refine against a rubric; nothing is going on),
    # from its name; the overview shown with the whole graph and the part in
    # view outlined. The first view as readable, at the same workflow.
    assert first["min"] >= read - 0.01 and first["out"] and "group:quality-refinement" in first["heads"], first
    assert fit["fit"] == "readable" and fit["min"] >= read - 0.01 and fit["out"], fit
    assert "group:quality-refinement" in fit["heads"], fit
    # From what it uses (the candidate handed to it) and its first step, as wide as the view allows.
    assert {"state:quality-refinement:produce", "io:quality-refinement:in:candidate"} & set(fit["inside"]), fit
    if size == "desktop":
        # With what the workflow uses, in the column left of it (the candidate handed to it).
        assert "io:quality-refinement:in:candidate" in fit["inside"], fit
    # The overview: on a desktop beside the drawing (never over it), its map
    # the whole graph with the part in view outlined; on a phone the line
    # above the drawing, naming the workflow in view.
    if size == "desktop":
        assert fit["overview"] == "side" and fit["side"] and fit["nav"] == "group:quality-refinement", fit
        bd, t = fit["bounds"], fit["t"]
        assert [float(x) for x in fit["viewBox"].split()] == pytest.approx(
            [bd["minX"], bd["minY"], bd["maxX"] - bd["minX"], bd["maxY"] - bd["minY"]], abs=0.01), fit
        ox, oy, ow, oh = fit["outline"]
        assert ox == pytest.approx(max(bd["minX"], -t["x"] / t["k"]), abs=0.5)
        assert oy == pytest.approx(max(bd["minY"], -t["y"] / t["k"]), abs=0.5)
        assert ox + ow == pytest.approx(min(bd["maxX"], (fit["w"] - t["x"]) / t["k"]), abs=0.5)
        assert oy + oh == pytest.approx(min(bd["maxY"], (fit["h"] - t["y"]) / t["k"]), abs=0.5)
    else:
        assert fit["overview"] == "nav" and not fit["side"] and fit["nav"] == "group:quality-refinement", fit
        assert listed["list"] == "open", listed
    # Gone there (the map pressed, a stage chosen): there, at the same size.
    assert "state:long-horizon:plan" in went["inside"] and "state:long-horizon:plan" in fit["out"], (fit, went)
    assert went["t"]["k"] == pytest.approx(fit["t"]["k"]) and went["list"] == "", went
    # The whole graph, small, then readable again: the same view as Fit.
    assert whole["fit"] == "whole" and whole["out"] == [] and whole["overview"] == fit["overview"], whole
    assert whole["min"] < read, whole
    for v in (whole_folded, whole_back):
        assert v["fit"] == "whole" and v["out"] == [], v
    assert again["t"] == pytest.approx(fit["t"]) and again["fit"] == "readable", (again, fit)
    # Folded: every workflow one card, readable at Fit; every step again: the very same.
    assert [i for i in folded["ids"] if i.startswith("group:")] and folded_fit["min"] >= read - 0.01, folded_fit
    if size == "desktop":
        assert folded_fit["fit"] == "whole" and folded_fit["out"] == [], folded_fit
    assert back["ids"] == fit["ids"] and back_fit["t"] == pytest.approx(fit["t"]), (back_fit, fit)
    assert back["t"] == pytest.approx(fit["t"]), (back, fit)
    # The export: every step of every workflow, at 300 DPI.
    assert exp["dpi"] == 300 and exp["ids"] == fit["ids"] and exp["nodes"] == len(fit["ids"]), exp
    assert motion["reduce"] and motion["now"] == motion["later"] and motion["transition"] in ("0s", ""), motion


# A plan of five loop workflows opens and fits readable at the latest loop; Fit after
# Whole and the fold switch returns the same view, a waiting approval is fitted
# readable, and every card focused by keyboard is brought into the drawing's room, clear
# of the overview.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_plan_of_five_loops_opens_and_fits_readable_at_its_latest_workflow(world, tmp_path, size):  # noqa: F811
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
        five = five_loops(json.loads(r.read()))
    # Nothing waiting (a finished record): the readable view is the latest loop that ran.
    for n in five["nodes"]:
        if n["state"] in ("working", "waiting", "failed", "paused"):
            n["state"] = "completed"
    loops = [gr["id"] for gr in five["groups"] if gr.get("kind") == "loop"]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *SIZES[size])
    read = graph_fit.READ_PX[size]
    try:
        # Focus events as in a window a person is using (headless, a window has no focus of its own).
        page.call("Emulation.setFocusEmulationEnabled", enabled=True)
        signin.open_signed_in(page, base, "/", session=session)
        _open(page, b.name, five)
        first = _look(page)
        fit = _look(page, FIT)
        whole = _look(page, graph_fit.whole(HOST))
        refit = _look(page, FIT)
        folded = _look(page, SWITCH + FIT)
        back = _look(page, SWITCH)
        # Your approval waiting (outside every workflow): Fit shows it, readable.
        waiting = copy.deepcopy(five)
        waiting["version"] = "five-loops-waiting"
        for n in waiting["nodes"]:
            if n["id"] == "step:approve":
                n["state"] = "waiting"
        page.js(f"window.__graph = {json.dumps(waiting)}; HaskapGraph.refresh({b.name!r});"
                " await until(() => document.querySelector('#panel-graph [data-part=graph]').dataset.version === 'five-loops-waiting');"
                " return 1")
        wait = _look(page, FIT)
        # Every card reached by the keyboard is brought into the drawing's own room, never under the overview.
        hidden = page.js(f"""const host = {HOST}, mini = host.querySelector('[data-part=graph-overview]'), out = [];
            const room = host.querySelector('.g-canvas > svg');
            for (const e of [...host.querySelectorAll('.g-canvas > svg .g-node[data-node]')]) {{
              e.focus(); await new Promise(r => setTimeout(r, 20));
              const a = e.getBoundingClientRect(), c = room.getBoundingClientRect(), m = mini.getBoundingClientRect();
              if (a.left < c.left - 1 || a.right > c.right + 1 || a.top < c.top - 1 || a.bottom > c.bottom + 1
                  || (!mini.hidden && a.left < m.right && m.left < a.right && a.top < m.bottom && m.top < a.bottom)) out.push(e.dataset.node);
            }}
            return out""")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert len(loops) == 5, loops
    # The first view and Fit: readable, at the latest loop workflow (its name
    # and how it went in view), the overview showing the rest.
    for v in (first, fit):
        assert v["min"] >= read - 0.01 and v["overview"] == ("side" if size == "desktop" else "nav"), v
        assert loops[-1] in v["heads"] and v["nav"] == loops[-1], (loops, v["heads"], v["nav"])
    assert fit["fit"] == "readable"
    # Whole: all of it in the canvas, knowingly small; Fit again the same readable view.
    assert whole["out"] == [] and whole["min"] < read and refit["t"] == pytest.approx(fit["t"]), (whole, refit)
    # Folded: readable at Fit; the switch back draws every step again, in the same view.
    assert folded["min"] >= read - 0.01 and all(i.startswith("group:") or not i.startswith("state:") for i in folded["ids"])
    assert back["ids"] == fit["ids"] and back["t"] == pytest.approx(fit["t"]), (back, fit)
    assert hidden == [], hidden
    assert wait["fit"] == "readable" and wait["min"] >= read - 0.01 and "step:approve" in wait["inside"], wait
