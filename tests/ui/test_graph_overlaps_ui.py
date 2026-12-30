# tests/ui/test_graph_overlaps_ui.py
# Purpose: Checks in headless Chrome that no graph the page draws (page/graph.js) has anything
#   overlapping: for EVERY listed catalog entry's graph, each entry point; for workflows
#   (harness.ui.plan_graph: steps in order, routes that run at the same time, nested ones too, and
#   an agent's team, also right to left); and for a
#   run page's live graph (harness.ui.host_runs.run_graph), on a wide canvas and on a phone: no card
#   over a card, no line through a card that is not its own end or through words, no words
#   over words, a card or a border (tests/support/graph_overlaps.js: graphOverlaps); no words
#   cut with "…"; and each drawing says what its flow does: later is further on in the row or in a later
#   row (below, in a narrow place), what goes together is in its region, regions nest and never cross,
#   and nothing is wider than the canvas (graphOrder). In English and in German.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

ROOT = Path(__file__).resolve().parents[2]
CHECK = (ROOT / "tests" / "support" / "graph_overlaps.js").read_text(encoding="utf-8")
# The canvases each graph is drawn on: a desktop column and a phone.
SIZES = ((1180, 760), (380, 640))


# Returns: [(name, graph object)] for every listed entry's graph, each of its entry points.
def _entry_graphs() -> list[tuple[str, dict]]:
    from harness.entries import registry
    from harness.ui import entries_routes

    out = []
    for eid, e in sorted(registry.entries().items()):
        if e.manifest.graph is None:
            continue
        for p in e.manifest.entry_points:
            status, g = entries_routes.graph_page(eid, p.id)
            if status == 200:
                out.append((f"{eid}:{p.id}", g))
    return out


# Returns: [(name, graph object)] for workflows of catalog entries: a plan's own (its steps in order), one
#   with a loop back and a host agent's turn, routes, routes in a route, a team, and a step two agents try
#   (once picked too, and with a team for each).
def _workflow_graphs() -> list[tuple[str, dict]]:
    from harness.haskap_agents import planner
    from harness.ui import plan_graph
    from tests.ui import test_race_ui as races
    from tests.ui import test_routes_ui as routes
    from tests.ui import test_teams_ui as teams

    plans = {
        "routes": routes.wf(),
        "routes-first": routes.wf(routes.PLAN[1:5]),
        "routes-nested": routes.nested(),
        "team": teams.wf(),
        "race": races.raced(),
        "race-of-teams": races.led(),
        "plan": planner.plan_to_workflow(
            {"title": "Fix the login bug", "goal": "Users can log in", "kill_criteria": ["k"]},
            [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build", "does": "build"},
             {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "scan", "uses": [1],
              "check": {"fail_at": "error"}},
             {"n": 3, "entry": "strudel", "entry_point": (_first_point("strudel")), "does": "music"}]),
        "own": {"format": "haskap-host/1", "name": "Build and scan until clean", "start": "build",
                "nodes": [{"type": "entry", "id": "build", "entry": "superpowers",
                           "entry_point": "plan-and-build", "task": "build it"},
                          {"type": "entry", "id": "scan", "entry": "gitleaks", "entry_point": "scan",
                           "inputs": ["build"], "check": {"of": ["build"], "fail_at": "error"}},
                          {"type": "agent", "id": "review", "agent": "codex", "task": "review"},
                          {"type": "check", "id": "check", "of": ["build"]},
                          {"type": "person", "id": "approve", "question": "Ship it?", "of": ["build"]}],
                "edges": [{"from": "build", "to": "scan", "when": ["completed"]},
                          {"from": "scan", "to": "review", "when": ["passed"]},
                          {"from": "scan", "to": "build", "when": ["failed"], "max": 2},
                          {"from": "review", "to": "check"},
                          {"from": "check", "to": "approve", "when": ["passed"]},
                          {"from": "approve", "to": "end", "when": ["accept"]},
                          {"from": "approve", "to": "build", "when": ["revise"], "max": 3}]},
    }
    return [*((name, plan_graph.of_workflow(wf)) for name, wf in plans.items()),
            ("race-picked", races.picked())]


# Returns: [(name, graph object)] for a run page's live graph
#   (harness.ui.host_runs.run_graph) of a one-entry run: waiting for the person, and ended with
#   Haskap's checks failed.
def _run_graphs(root: Path) -> list[tuple[str, dict]]:
    import types

    from harness.ui import host_runs
    from tests.ui.test_entry_start import _waiting

    state = types.SimpleNamespace(host_runs_root=root)
    out = []
    for entry in ("gitleaks", "claude-code"):
        for ended in (False, True):
            rid = f"host-ov-{entry}-{int(ended)}"
            d = _waiting(root, rid, entry)
            if ended:
                (d / "host" / "status.json").write_text(json.dumps({
                    "status": "ended", "outcome": "external_blocker", "node": "not-passed",
                    "detail": "Haskap's checks of what it made did not pass.",
                    "trail": ["run", "check", "not-passed"]}), encoding="utf-8")
                rows = (d / "audit.jsonl").read_text(encoding="utf-8").replace('"outcome": "passed"', '"outcome": "failed"')
                (d / "audit.jsonl").write_text(rows, encoding="utf-8")
            status, g = host_runs.run_graph(state, rid)
            assert status == 200, g
            out.append((f"run:{entry}:{'ended' if ended else 'waiting'}", g))
    return out


# Returns: an entry point of `eid` that has a graph of its own, else its first.
def _first_point(eid: str) -> str:
    from harness.entries import registry

    m = registry.get(eid).manifest
    own = [p.id for p in m.entry_points if m.graph is not None and p.id in m.graph.entry_points]
    return own[0] if own else m.entry_points[0].id


# Opens every team in a team of the drawing in `host` (one card on a pile until then). Returns: what is wrong with it then.
PILES = """
window.pilesOpened = async (host, g) => {
  let n = 0;
  for (let p; n < 6 && (p = host.querySelector('.g-node:has(.g-pile)')); n++) {
    host.querySelector('.g-open[data-open="' + p.dataset.node + '"]').dispatchEvent(new MouseEvent('click', {bubbles: true}));
    // (The cards move to their new places.)
    await Promise.all(host.getAnimations({subtree: true}).filter(a => a.effect.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => 0)));
  }
  return n ? [...window.graphOverlaps(host), ...window.graphOrder(host, g)].map(x => 'opened: ' + x) : [];
};
"""


# Draws each graph in the page at `size`, a workflow's also right to left. Returns: {name@size: [what is wrong]}.
def _draw_all(page, items, size) -> dict:
    found = {}
    w, h = size
    for name, g in items:
        for way in ("ltr", "rtl") if g.get("flow") else ("ltr",):
            got = page.js(f"""
                const box = document.getElementById('ov-box'), g = {json.dumps(g)};
                box.style.width = '{w}px'; box.style.height = '{h}px'; box.textContent = ''; box.dir = '{way}';
                const key = 'ov-' + Math.random().toString(36).slice(2);
                window.HaskapGraph.mountGraph(box, g, {{key, preview: true, poll: false}});
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                await new Promise(r => setTimeout(r, 60));
                const host = box.querySelector('.g-host');
                // (Nothing cut: every card's, line's and box's words whole, in any language.)
                const cut = [...host.querySelectorAll('svg text')].map(t => t.textContent).filter(t => t.includes('…')).map(t => 'words cut: ' + t);
                const out = [...window.graphOverlaps(host), ...(g.flow ? window.graphOrder(host, g) : []), ...cut];
                out.push(...await window.pilesOpened(host, g));
                window.HaskapGraph.unmount(key);
                return out;""")
            if got:
                found[f"{name}@{w}:{way}"] = got
    return found


# In English and in German, whose longer words make the widest cards and lines' words. (Each size, and each half of the
# graphs, is a test of its own, so they run side by side.)
@pytest.mark.parametrize("half", [0, 1])
@pytest.mark.parametrize("size", SIZES, ids=["wide", "phone"])
@pytest.mark.parametrize("code", ["en", "de"])
def test_no_graph_has_anything_overlapping(code, size, half, journey, tmp_path, monkeypatch):
    from harness.runtime import language
    from tests.support.browser import Page

    monkeypatch.setattr(language, "current", lambda: code)
    entries = _entry_graphs()
    workflows = _workflow_graphs() + _run_graphs(tmp_path / "runs")
    assert len(entries) > 40 and all(g["flow"] for _n, g in workflows)
    page = Page(tmp_path / "chrome", width=1400, height=900)
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => window.HaskapGraph && window.HaskapGraph.mountGraph, 30000);"
                " const b = document.createElement('div'); b.id = 'ov-box';"
                " b.style.cssText = 'position:fixed;left:0;top:0;z-index:9999;background:var(--bg);display:flex;flex-direction:column';"
                " document.body.append(b);" + CHECK + PILES + " return 1")
        found = _draw_all(page, (entries + workflows)[half::2], size)
        errors = list(page.errors)
    finally:
        page.close()
    assert not errors, errors
    assert not found, json.dumps(found, indent=1)
