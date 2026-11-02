# tests/ui/test_graph_browser.py
# Purpose: Checks the run Graph view (harness/ui/page/graph.js) in Chrome, driven with
#   real mouse, wheel, touch and key events.
# Used by: pytest (scripts/run_tests.py collects it); imported by tests/ui/test_brand.py
#   (BUSY, served), tests/ui/test_documentation_graph.py (served),
#   tests/ui/test_documentation_node.py (served), tests/ui/test_graph_modal.py (BUSY,
#   _key, _open, served), tests/ui/test_graph_overview.py (_mouse),
#   tests/ui/test_graph_readable.py (_mouse), tests/ui/test_graph_view.py (BUSY,
#   EMPTY_POINT, FAILED, SHOTS, _key, _mouse, _open, _shot, _state, served),
#   tests/ui/test_status_colours.py (BUSY, DONE, FAILED, served).
#
# SIMULATED run records (tests/support/graph_world.py) are served by the real UI server
# to a signed-in browser. The tab draws the run's agents in the states their records
# give; a click opens the agent's details with the model and connection it actually ran
# on, and a link there opens Activity at that entry; pan, wheel and button zoom and fit
# move the view; an update the page polls for keeps the view, the selection and every
# card where it was; reduced motion stops the animation; the keyboard reaches every
# agent; a phone gets a bottom sheet and pinch zoom; a reload draws the same graph
# again.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled simulated). Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.support import graph_fit, signin
from tests.support import graph_world as gw
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("graph-browser")
BUSY, FAILED, DONE = "run-graph-busy", "run-graph-paused", "run-graph-done"


# A UI server on a free port over a paused run, its origin, a busy run and a completed
# run; a thread keeps the busy run's heartbeat fresh.
# Returns: yields the base URL, the runs root, a signed-in session and the data
# folder; stops the heartbeat and the server afterwards.
@pytest.fixture
def served(tmp_path):
    # Per test: the suite gives each test its own state directory, and the
    # sign-in lives there.
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "graph-ui"
    root = data / "runs"
    gw.failed_run(root, FAILED, paused=True)
    gw.origin_run(root)
    gw.busy_run(root, BUSY)
    gw.completed_run(root, DONE)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    stop = threading.Event()

    # Records a heartbeat for the busy run every 2 seconds until stop is set, so its
    # process reads as alive.
    def beating():
        while not stop.wait(2.0):
            gw.beat(root / BUSY)
    threading.Thread(target=beating, daemon=True).start()
    try:
        yield {"base": base, "root": root, "session": signin.owner_session(base), "data": data}
    finally:
        stop.set()
        srv.shutdown()
        srv.server_close()


# GETs the run's graph from /api/run/<run_id>/graph with the session.
# Returns: the decoded graph JSON.
def _api(served, run_id: str) -> dict:
    import urllib.request

    req = urllib.request.Request(f"{served['base']}/api/run/{run_id}/graph",
                                 headers=signin.headers(served["session"]))
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


# Opens a signed-in Chrome page on the run's Graph tab (with media features emulated
# when given) and waits until a node is drawn and the fonts are loaded.
# Returns: the Page.
def _open(served, tmp_path, run_id: str, size=(1440, 960), *, media=None) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    if media:
        page.call("Emulation.setEmulatedMedia", features=media)
    signin.open_signed_in(page, served["base"], f"/#run/{run_id}/graph", session=served["session"])
    page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 20000);"
            " await document.fonts.ready; await new Promise(r => setTimeout(r, 300)); return 1")
    return page


# Takes a screenshot named name, scrolled to the Graph tab unless scroll_to_graph is
# false, when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name: str, scroll_to_graph: bool = True) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if scroll_to_graph:
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
    page.js("await new Promise(r => setTimeout(r, 250)); return 1")
    page.shot(SHOTS / name)


# Returns HaskapGraph.state for the graph key run_id (view transform, positions,
# selection, fit and limits).
def _state(page, run_id: str) -> dict:
    return page.js(f"return HaskapGraph.state({json.dumps(run_id)})")


# Sends one mouse event through the DevTools protocol as a hand makes it: pressed holds
# the left button, released lets it go.
def _mouse(page, kind: str, x: float, y: float, **kw) -> None:
    buttons = {"mousePressed": 1, "mouseReleased": 0}.get(kind, kw.pop("buttons", 0))
    page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", buttons=buttons,
              clickCount=1 if kind != "mouseMoved" else 0, **kw)


# Sends a key press (down and up) through the DevTools protocol, with text on the
# key-down when given.
def _key(page, key: str, code: str = "", vk: int = 0, text: str = "") -> None:
    for kind in ("keyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=kind, key=key, code=code or key,
                  windowsVirtualKeyCode=vk, **({"text": text} if text and kind == "keyDown" else {}))


EMPTY_POINT = """
  const svg = document.querySelector('#panel-graph svg'), r = svg.getBoundingClientRect();
  for (let y = r.top + 12; y < r.bottom - 12; y += 17) for (let x = r.left + 12; x < r.right - 12; x += 23) {
    const e = document.elementFromPoint(x, y);
    if (e && svg.contains(e) && !e.closest('.g-node, .g-pill, .g-ctoggle, .g-panel')) return [x, y];
  }
  return null;"""


# ------------------------------------------------------------------ drawing

# The run's tabs are Activity, Board, Files, Review and Graph; the Graph tab draws exactly the
# API's nodes in their recorded states and highlights only connectors into work going on.
def test_the_graph_tab_draws_the_runs_agents_in_their_recorded_states(served, tmp_path):
    g = _api(served, BUSY)
    page = _open(served, tmp_path, BUSY)
    try:
        drawn = page.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
            .map(e => [e.dataset.node, [e.dataset.state, e.getAttribute('class')]]))""")
        tabs = page.js("return [...document.querySelectorAll('[role=tab]')].map(b => b.textContent.trim())")
        working_edges = page.js("return [...document.querySelectorAll('#panel-graph .g-canvas path.g-edge.e-active')]"
                                ".map(p => p.dataset.to)")
        page.js("document.getElementById('graph-fit').click(); return 1")
        _shot(page, "graph-desktop-nested-helpers-simulated.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert tabs == ["Activity", "Board", "Files", "Review", "Graph"]
    by_id = {n["id"]: n for n in g["nodes"]}
    assert set(drawn) == set(by_id)                       # everything recorded, nothing else
    for nid, (state, cls) in drawn.items():
        assert state == by_id[nid]["state"] and f"s-{state}" in cls.split(), nid
    working = {nid for nid, (state, _c) in drawn.items() if state == "working"}
    assert {"agent:builder-a", "helper:d1", "helper:d2", "helper:d3"} <= working
    # Only connectors into work that is going on are highlighted.
    assert working_edges and set(working_edges) <= working


# Clicking an agent opens its details with the model, connection, progress and history
# it ran on, focused on Close; a link there opens Activity focused and flashed on that
# entry, even early in a short window.
def test_a_click_opens_the_agents_details_and_its_link_opens_activity_there(served, tmp_path):
    page = _open(served, tmp_path, FAILED, size=(1440, 900))
    try:
        page.js("document.getElementById('graph-fit').click(); return 1")
        page.click("#gnode-agent_test-engineer")
        page.js("await until(() => !document.getElementById('graph-details').hidden); return 1")
        shown = page.js("""const p = document.getElementById('graph-details');
            return {node: p.dataset.node, model: p.querySelector('[data-part=graph-model]').dataset.ref,
                    words: p.querySelector('[data-part=graph-model]').textContent,
                    progress: p.querySelector('[data-part=graph-progress]').textContent,
                    history: p.querySelector('[data-part=graph-history]').textContent,
                    links: [...p.querySelectorAll('button[data-link]')].map(b => b.dataset.link),
                    focus: document.activeElement.id}""")
        # Read at a comfortable size: zoomed in, the agent brought into view beside the panel.
        page.js("document.getElementById('graph-zoom-in').click(); document.getElementById('graph-zoom-in').click();"
                " document.getElementById('gnode-agent_test-engineer').focus(); return 1")
        _shot(page, "graph-failed-run-details-simulated.png")
        # Research's entry, early in Activity, on a short window (Activity opens at its end).
        page.js("document.getElementById('gnode-agent_research').focus(); return 1")
        page.click("#gnode-agent_research")
        page.js("await until(() => document.getElementById('graph-details').dataset.node === 'agent:research'); return 1")
        page.size(1440, 420)
        page.click("#graph-details button[data-link='op:agent:rnd_compare:::0:0']")
        page.js("await until(() => document.getElementById('tab-activity').getAttribute('aria-selected') === 'true'); return 1")
        landed = page.js("""const t = document.getElementById('op-agent_rnd_compare___0_0');
            const r = t.getBoundingClientRect();
            return {focused: document.activeElement === t, flash: t.classList.contains('g-flash'),
                    onscreen: r.top >= 0 && r.bottom <= innerHeight, graphHidden: document.getElementById('panel-graph').hidden}""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown["node"] == "agent:test-engineer" and shown["model"] == "glm-coding/glm-5.3-flash"
    assert "GLM Coding Plan" in shown["words"] and "40 requests" in shown["progress"]
    assert "43 tool calls" in shown["progress"]
    assert "Kimi" in shown["history"] and "GLM" in shown["history"]
    # Each attempt's Activity entry, and the move between them.
    assert shown["links"][:2] == ["op:agent:test_engineer:::0:0", "op:agent:test_engineer:::0:1"]
    assert len(shown["links"]) == 3 and shown["links"][2].startswith("op:event:")
    assert shown["focus"] == "graph-details-close"
    assert landed == {"focused": True, "flash": True, "onscreen": True, "graphHidden": True}


# Completed and paused runs draw their recorded states and phase with nothing working;
# the paused run shows the retry and the stop, the completed run's approval step is
# skipped.
def test_completed_and_paused_runs_draw_from_their_records(served, tmp_path):
    for run_id in (DONE, FAILED):
        g = _api(served, run_id)
        page = _open(served, tmp_path, run_id)
        try:
            drawn = page.js("return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]"
                            ".map(e => [e.dataset.node, e.dataset.state]))")
            phase = page.js("return document.querySelector('#panel-graph .g-host').dataset.phase")
            failure = page.js("return document.querySelectorAll('#panel-graph path[data-edge].k-failure,"
                              " #panel-graph path[data-edge].k-retry').length")
            if run_id == FAILED:
                page.js("document.getElementById('graph-fit').click(); return 1")
                _shot(page, "graph-failed-run-simulated.png")
            assert page.errors == [], page.errors
        finally:
            page.close()
        assert drawn == {n["id"]: n["state"] for n in g["nodes"]}
        assert phase == g["run"]["phase"]
        assert "working" not in drawn.values()
        if run_id == FAILED:
            assert drawn["outcome"] == "paused" and failure == 2       # the retry and the stop
        else:
            # Finished and checked; this server knows no GitHub origin for it, and it still
            # waits for your approval (nothing is published), as the run page says.
            assert drawn["step:approve"] == "waiting" and failure == 0, (drawn["step:approve"], phase)


# ------------------------------------------------------------------ moving

# Dragging pans, the wheel zooms about the pointer, zoom out divides by 1.25, Fit shows
# the whole graph or a readable part, and looking only sends GET requests.
def test_pan_wheel_zoom_buttons_and_fit_move_the_view(served, tmp_path):
    page = _open(served, tmp_path, BUSY)
    try:
        # Every request the page makes from here on, by method: looking changes nothing.
        page.js("window.__sent = []; const real = window.fetch;"
                " window.fetch = (u, o) => { window.__sent.push([(o && o.method) || 'GET', String(u)]); return real(u, o); };"
                " return 1")
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        x, y = page.js(EMPTY_POINT)
        t0 = _state(page, BUSY)["t"]
        _mouse(page, "mousePressed", x, y)
        for i in range(1, 7):
            _mouse(page, "mouseMoved", x + 20 * i, y + 10 * i, buttons=1)
        _mouse(page, "mouseReleased", x + 120, y + 60)
        t1 = _state(page, BUSY)["t"]
        # The wheel zooms about the pointer: the point under it stays under it
        # (a point on the graph: zooming about empty space beyond it may be
        # held back by the pan limits, test_graph_view.py).
        wx, wy = page.js("const b = document.getElementById('gnode-agent_builder-a').getBoundingClientRect();"
                         " return [b.left + b.width / 2, b.top + b.height / 2]")
        under = page.js(f"""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            const t = HaskapGraph.state({json.dumps(BUSY)}).t;
            return [({wx} - r.left - t.x) / t.k, ({wy} - r.top - t.y) / t.k]""")
        page.call("Input.dispatchMouseEvent", type="mouseWheel", x=wx, y=wy, deltaX=0, deltaY=-240)
        page.js("await new Promise(r => setTimeout(r, 100)); return 1")
        t2 = _state(page, BUSY)["t"]
        after = page.js(f"""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            const t = HaskapGraph.state({json.dumps(BUSY)}).t;
            return [({wx} - r.left - t.x) / t.k, ({wy} - r.top - t.y) / t.k]""")
        page.click("#graph-zoom-out")
        t3 = _state(page, BUSY)["t"]
        # Fit: the whole graph, or (too small to read whole) a readable part,
        # the overview's "Whole graph" then showing all of it.
        page.click("#graph-fit")
        fit = _state(page, BUSY)
        page.js(graph_fit.whole("document.querySelector('#panel-graph .g-host')") + " return 1")
        inside = page.js("""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].every(e => { const b = e.getBoundingClientRect();
              return b.left >= r.left - 1 && b.right <= r.right + 1 && b.top >= r.top - 1 && b.bottom <= r.bottom + 1; })""")
        page.click("#gnode-helper_d1")
        page.click("[data-cluster-toggle='agent:builder-a']")
        page.js("await new Promise(r => setTimeout(r, 2500)); return 1")      # a poll happens
        sent = page.js("return window.__sent")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert abs(t1["x"] - t0["x"] - 120) < 2 and abs(t1["y"] - t0["y"] - 60) < 2 and t1["k"] == t0["k"]
    assert t2["k"] > t1["k"] and abs(after[0] - under[0]) < 1 and abs(after[1] - under[1]) < 1
    assert abs(t3["k"] - t2["k"] / 1.25) < 1e-6
    assert fit["fit"] == "whole" or (fit["fit"] == "readable" and fit["t"]["k"] >= fit["read"] - 1e-6), fit
    assert inside
    assert any(u.endswith(f"/api/run/{BUSY}/graph") for _m, u in sent), sent
    assert {m for m, _u in sent} == {"GET"}, sent


# A polled update with a finished and a new helper keeps the view, the selection and
# every existing card's position.
def test_an_update_keeps_the_view_the_selection_and_every_card_in_place(served, tmp_path):
    root = served["root"]
    gw.busy_run(root, "run-graph-update", origin="run-graph-origin")
    page = _open(served, tmp_path, "run-graph-update")
    try:
        page.click("#graph-zoom-in")
        x, y = page.js(EMPTY_POINT)
        _mouse(page, "mousePressed", x, y)
        _mouse(page, "mouseMoved", x - 40, y + 25, buttons=1)
        _mouse(page, "mouseReleased", x - 40, y + 25)
        # Brought into view the way the keyboard does it, then clicked.
        page.js("document.getElementById('gnode-helper_d3').focus(); return 1")
        page.click("#gnode-helper_d3")
        page.js("await until(() => !document.getElementById('graph-details').hidden); return 1")
        before = _state(page, "run-graph-update")
        version = page.js("return document.querySelector('#panel-graph .g-host').dataset.version")
        # A fresh layout would move the stages below the lead's helpers down for this.
        gw.finish_helper(root / "run-graph-update", "d2")
        gw.more_help(root / "run-graph-update", "d5")
        page.js(f"await until(() => document.querySelector('#panel-graph .g-host').dataset.version !== {json.dumps(version)}, 15000); return 1")
        after = _state(page, "run-graph-update")
        d2 = page.js("return document.getElementById('gnode-helper_d2').dataset.state")
        panel = page.js("const p = document.getElementById('graph-details'); return [p.hidden, p.dataset.node]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert d2 == "completed" and "helper:d5" in after["pos"] and "helper:d5" not in before["pos"]
    assert after["t"] == before["t"] and after["sel"] == before["sel"] == "helper:d3"
    assert panel == [False, "helper:d3"]
    assert {k: v for k, v in after["pos"].items() if k in before["pos"]} == before["pos"]


# A run that ends while its Graph tab is hidden: the moment the run page says so, the Graph
# tab never shows it as running or any agent as working, and it soon draws the ended run.
def test_the_graph_follows_the_run_ending_while_its_tab_was_hidden(served, tmp_path):
    root = served["root"]
    gw.busy_run(root, "run-graph-ends")
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=960)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-graph-ends/activity", session=served["session"])
        before = page.js("await until(() => (HaskapGraph.state('run-graph-ends') || {}).version, 20000);"
                         " return HaskapGraph.state('run-graph-ends').version")
        gw.end_run(root / "run-graph-ends")
        page.js("await until(() => { const s = document.querySelector('[data-part=run-summary]');"
                " return s && s.dataset.state !== 'running'; }, 20000); return 1")
        # At once, in the same task as the tab is shown: no later fetch has had a chance.
        first = page.js("""selectTab('graph');
            const host = document.querySelector('#panel-graph .g-host');
            return {chip: host.querySelector('[data-part=graph-status]').innerText,
                    working: [...host.querySelectorAll('.g-node[data-node]')].filter(e => e.dataset.state === 'working'
                      && e.checkVisibility({visibilityProperty: true})).length}""")
        page.js("await until(() => { const d = document.querySelector('#panel-graph .g-host').dataset;"
                f" return d.version && d.version !== {json.dumps(before)} && !d.stale; }}, 15000); return 1")
        later = page.js("""const host = document.querySelector('#panel-graph .g-host');
            return {chip: host.querySelector('[data-part=graph-status]').innerText,
                    working: [...host.querySelectorAll('.g-node[data-node]')].filter(e => e.dataset.state === 'working').length}""")
        _shot(page, "graph-after-the-run-ended-desktop-simulated.png")
        page.size(390, 844)
        _shot(page, "graph-after-the-run-ended-phone-simulated.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Running" not in first["chip"] and "working" not in first["chip"], first
    assert first["working"] == 0, first
    assert "Running" not in later["chip"] and later["working"] == 0, later


# With prefers-reduced-motion the working ring has no animation and no flow lines are
# drawn.
def test_reduced_motion_stops_the_animation(served, tmp_path):
    # Opens the busy run's graph with media emulated and returns the working ring's
    # animation name and the number of flow lines.
    def look(media):
        page = _open(served, tmp_path, BUSY, media=media)
        try:
            return page.js("""const ring = document.querySelector('#gnode-helper_d1 .g-ring');
                return [getComputedStyle(ring).animationName, document.querySelectorAll('#panel-graph .g-flow').length]""")
        finally:
            page.close()

    moving = look(None)
    still = look([{"name": "prefers-reduced-motion", "value": "reduce"}])
    assert moving[0] == "g-pulse" and moving[1] > 0
    assert still == ["none", 0]


# Arrow keys move between agents, Enter opens and Escape closes details with focus kept,
# +, - and 0 zoom and fit, and Tab walks the agents in the order the work flows.
def test_the_keyboard_reaches_every_agent_opens_and_closes_details_and_zooms(served, tmp_path):
    page = _open(served, tmp_path, FAILED)
    try:
        page.js("document.getElementById('gnode-step_ticket').focus(); return 1")
        _key(page, "ArrowRight", vk=39)
        first = page.js("return document.activeElement.dataset.node")
        _key(page, "Enter", vk=13, text="\r")
        opened = page.js("await until(() => !document.getElementById('graph-details').hidden); return [document.getElementById('graph-details').dataset.node, document.activeElement.id]")
        _key(page, "Escape", vk=27)
        closed = page.js("return [document.getElementById('graph-details').hidden, document.activeElement.dataset.node]")
        k0 = _state(page, FAILED)["t"]["k"]
        _key(page, "+", code="Equal", vk=187, text="+")
        k1 = _state(page, FAILED)["t"]["k"]
        _key(page, "-", code="Minus", vk=189, text="-")
        _key(page, "-", code="Minus", vk=189, text="-")
        k2 = _state(page, FAILED)["t"]["k"]
        _key(page, "0", code="Digit0", vk=48, text="0")
        k3 = _state(page, FAILED)
        page.js(graph_fit.whole("document.querySelector('#panel-graph .g-host')") + " return 1")
        fitted = page.js("""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].every(e => { const b = e.getBoundingClientRect();
              return b.left >= r.left - 1 && b.right <= r.right + 1 && b.top >= r.top - 1 && b.bottom <= r.bottom + 1; })""")
        # Tab walks the agents in the order the work flows.
        page.js("document.getElementById('gnode-step_ticket').focus(); return 1")
        walked = []
        for _ in range(4):
            page.press("Tab")
            walked.append(page.js("return document.activeElement.dataset.node || document.activeElement.id"))
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert first == "agent:research"
    assert opened == ["agent:research", "graph-details-close"]
    assert closed == [True, "agent:research"]
    assert k1 > k0 and k2 < k1 and fitted
    assert k3["fit"] == "whole" or (k3["fit"] == "readable" and k3["t"]["k"] >= k3["read"] - 1e-6), k3
    assert walked[:3] == ["agent:research", "attempt:agent:test_engineer:::0:0", "agent:test-engineer"]


# On a phone the graph fits the width, details open as a full-width bottom sheet with
# the selected node above it, and a two-finger pinch zooms in.
def test_on_a_phone_the_details_are_a_bottom_sheet_and_pinch_zooms(served, tmp_path):
    page = _open(served, tmp_path, BUSY, size=(390, 844))
    try:
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth,"
                       " document.querySelector('#panel-graph .g-canvas').getBoundingClientRect().width]")
        _shot(page, "graph-phone-simulated.png", scroll_to_graph=False)
        # Brought into view the way the keyboard does it (once the page has
        # focus, so focus events fire), then tapped.
        page.click("#panel-graph .g-status")
        page.js("document.getElementById('gnode-helper_d2').focus(); return 1")
        page.click("#gnode-helper_d2")
        sheet = page.js("""await until(() => !document.getElementById('graph-details').hidden);
            await new Promise(r => setTimeout(r, 200));
            const p = document.getElementById('graph-details'), r = p.getBoundingClientRect();
            const n = document.getElementById('gnode-helper_d2').getBoundingClientRect();
            const c = document.querySelector('#panel-graph .g-canvas').getBoundingClientRect();
            return [getComputedStyle(p).position, Math.round(r.bottom), Math.round(r.left), Math.round(r.width),
                    innerHeight, innerWidth, n.bottom <= r.top && n.top >= c.top]""")
        _shot(page, "graph-phone-details-simulated.png", scroll_to_graph=False)
        _key(page, "Escape", vk=27)
        # Two fingers about the middle of the canvas, both on it.
        x, y = page.js("const r = document.querySelector('#panel-graph svg').getBoundingClientRect();"
                       " return [r.left + r.width / 2, r.top + r.height / 2]")
        k0 = _state(page, BUSY)["t"]["k"]
        pts = lambda d: [{"x": x - d, "y": y, "id": 1}, {"x": x + d, "y": y, "id": 2}]
        page.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=pts(20))
        for d in (30, 45, 60):
            page.call("Input.dispatchTouchEvent", type="touchMove", touchPoints=pts(d))
        page.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        k1 = _state(page, BUSY)["t"]["k"]
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert wide[0] <= wide[1] and wide[2] <= wide[1]
    assert k1 > k0 * 1.5
    position, bottom, left, width, height, vw, node_above = sheet
    assert position == "fixed" and bottom == height and left == 0 and width == vw
    assert node_above, "the selected node stays in view above the sheet"


# After a reload the same nodes are drawn with the same view and selection.
def test_a_reload_draws_the_same_graph_with_the_view_you_left(served, tmp_path):
    page = _open(served, tmp_path, BUSY)
    try:
        page.click("#graph-zoom-in")
        page.click("#gnode-helper_d2")
        page.js("await until(() => !document.getElementById('graph-details').hidden); return 1")
        before = _state(page, BUSY)
        nodes = page.js("return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].map(e => e.dataset.node).sort()")
        page.js("window.__before_reload = true; return 1")
        page.call("Page.reload")
        deadline = time.monotonic() + 30
        while True:              # the new document, its graph drawn and its selection back
            try:
                if page.js("return !window.__before_reload && !!window.HaskapGraph"
                           " && !!document.querySelector('#panel-graph .g-node[data-node]')"
                           " && !document.getElementById('graph-details').hidden"):
                    break
            except AssertionError:
                pass             # between documents
            assert time.monotonic() < deadline, "the graph was not drawn again after the reload"
            time.sleep(0.1)
        after = _state(page, BUSY)
        again = page.js("return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].map(e => e.dataset.node).sort()")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert again == nodes
    assert after["sel"] == before["sel"] == "helper:d2" and after["t"] == before["t"]


# Collapsing a lead's helper group hides its helpers behind a pill counting direct and
# nested helpers and the working ones, moves nothing else, and expanding restores every
# position.
def test_helper_groups_collapse_and_expand_in_place(served, tmp_path):
    page = _open(served, tmp_path, BUSY)
    try:
        before = _state(page, BUSY)
        page.click("[data-cluster-toggle='agent:builder-a']")
        shut = page.js("""return {nodes: [...document.querySelectorAll('#panel-graph .g-node[data-node]')].map(e => e.dataset.node),
            pill: (document.querySelector("[data-cluster='agent:builder-a'].g-pill") || {}).textContent || ''}""")
        mid = _state(page, BUSY)
        page.click("[data-cluster='agent:builder-a'].g-pill")
        after = _state(page, BUSY)
        page.click("#graph-helpers")
        all_shut = page.js("return [...document.querySelectorAll('#panel-graph .g-pill')].length")
        assert page.errors == [], page.errors
    finally:
        page.close()
    helpers = {k for k in before["pos"] if k.startswith("helper:")}
    assert helpers and not helpers & set(shut["nodes"])
    # The 3 it asked itself, and the 1 one of them asked in turn, said apart;
    # all working counted.
    assert "3 helpers (+1 below)" in shut["pill"] and "3 working" in shut["pill"], shut["pill"]
    assert mid["collapsed"] == ["agent:builder-a"]
    # Nothing else moved while it was shut, and it opens where it was.
    assert {k: v for k, v in mid["pos"].items()} == {k: v for k, v in before["pos"].items() if k not in helpers}
    assert after["pos"] == before["pos"] and after["collapsed"] == []
    assert all_shut >= 1


# A details link to an early entry of a long Activity scrolls up to it and focuses it
# (Activity opens at its end).
def test_a_link_opens_activity_scrolled_to_its_entry(served, tmp_path):
    page = _open(served, tmp_path, BUSY, size=(1280, 900))
    try:
        page.js("document.getElementById('gnode-agent_research').focus(); return 1")
        page.click("#gnode-agent_research")
        page.js("await until(() => document.getElementById('graph-details').dataset.node === 'agent:research'); return 1")
        page.size(1280, 420)
        page.click("#graph-details button[data-link^='op:agent:rnd_compare']")
        landed = page.js("""await until(() => document.getElementById('tab-activity').getAttribute('aria-selected') === 'true');
            const t = document.getElementById('op-agent_rnd_compare___0_0'), r = t.getBoundingClientRect();
            const chat = document.getElementById('chat');
            return {focused: document.activeElement === t, onscreen: r.top >= 0 && r.bottom <= innerHeight,
                    scrolledUp: chat.scrollTop < chat.scrollHeight - chat.clientHeight - 40}""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert landed == {"focused": True, "onscreen": True, "scrolledUp": True}
