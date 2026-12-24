# tests/ui/test_graph_overlaps_ui.py
# Purpose: Checks in headless Chrome that no graph the page draws (page/graph.js) has anything
#   overlapping: for EVERY listed catalog entry's graph, each entry point, and for nested
#   workflows of entries (harness.ui.plan_graph: folded, every entry open, and open one at a
#   time; routes that run at the same time among them, nested ones too, and an agent's team), and for a
#   run page's live graph (harness.ui.host_runs.run_graph), on a wide canvas and
#   on a phone: no card over a card, no line through a card that is
#   not its own end, no line through words (a row's or a box's name, another line's words, or its
#   own words when it runs up or down across them: a revision's "If you ask for changes" on the
#   short stub out of Your decision, as a live run's graph had it), no
#   line through an open entry's box that neither of its ends is in, no words
#   over words or a card, and no words across a rounds' or a box's border
#   (tests/support/graph_overlaps.js); and no words cut with "…" (a card as wide as its words, a
#   line's words wrapped onto two lines as wide as they need). In English and in German.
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


# Returns: [(name, graph object, how it is drawn)] for nested workflows of catalog entries: a
#   plan's own (its steps in order), and one with a loop back and a host agent's turn, each
#   folded, open whole, and with one entry open at a time.
def _nested_graphs() -> list[tuple[str, dict, dict]]:
    from harness.haskap_agents import planner
    from harness.ui import plan_graph
    from tests.ui import test_routes_ui as routes
    from tests.ui import test_teams_ui as teams

    plans = {
        "routes": routes.wf(),
        "routes-first": routes.wf(routes.PLAN[1:5]),
        "routes-nested": routes.nested(),
        "team": teams.wf(),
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
    out = []
    for name, wf in plans.items():
        g = plan_graph.of_workflow(wf)
        ids = [gr["id"] for gr in g["groups"]]
        out.append((f"{name}:folded", g, {"open": []}))
        out.append((f"{name}:open", g, {"open": ids}))
        for gid in ids:
            out.append((f"{name}:open:{gid}", g, {"open": [gid]}))
    return out


# Returns: [(name, graph object, how it is drawn)] for a run page's live graph
#   (harness.ui.host_runs.run_graph) of a one-entry run: waiting for the person, and ended with
#   Haskap's checks failed; each folded and with its entry open.
def _run_graphs(root: Path) -> list[tuple[str, dict, dict]]:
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
            name = f"run:{entry}:{'ended' if ended else 'waiting'}"
            out.append((name + ":folded", g, {"open": []}))
            out.append((name + ":open", g, {"open": [gr["id"] for gr in g["groups"]]}))
    return out


# Returns: an entry point of `eid` that has a graph of its own, else its first.
def _first_point(eid: str) -> str:
    from harness.entries import registry

    m = registry.get(eid).manifest
    own = [p.id for p in m.entry_points if m.graph is not None and p.id in m.graph.entry_points]
    return own[0] if own else m.entry_points[0].id


# Draws each graph in the page at each size and returns {name@size: [what overlaps]}.
def _draw_all(page, items) -> dict:
    found = {}
    for w, h in SIZES:
        for name, g, how in items:
            got = page.js(f"""
                const box = document.getElementById('ov-box');
                box.style.width = '{w}px'; box.style.height = '{h}px'; box.textContent = '';
                const key = 'ov-' + Math.random().toString(36).slice(2);
                window.HaskapGraph.mountGraph(box, {json.dumps(g)}, {{key, preview: true, poll: false,
                    open: {json.dumps(how.get("open"))}}});
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                await new Promise(r => setTimeout(r, 60));
                const host = box.querySelector('.g-host');
                // (Nothing cut: every card's, line's and box's words whole, in any language.)
                const cut = [...host.querySelectorAll('svg text')].map(t => t.textContent).filter(t => t.includes('…'))
                  .map(t => 'words cut: ' + t);
                const out = [...(window.graphOverlaps(host) || []), ...cut];
                window.HaskapGraph.unmount(key);
                return out;""")
            if got:
                found[f"{name}@{w}"] = got
    return found


# In English and in German, whose longer words make the widest cards and lines' words.
@pytest.mark.parametrize("code", ["en", "de"])
def test_no_graph_has_anything_overlapping(code, journey, tmp_path, monkeypatch):
    from harness.runtime import language
    from tests.support.browser import Page

    monkeypatch.setattr(language, "current", lambda: code)
    entries = [(n, g, {}) for n, g in _entry_graphs()]
    nested = _nested_graphs() + _run_graphs(tmp_path / "runs")
    assert len(entries) > 40 and nested
    page = Page(tmp_path / "chrome", width=1400, height=900)
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => window.HaskapGraph && window.HaskapGraph.mountGraph, 30000);"
                " const b = document.createElement('div'); b.id = 'ov-box';"
                " b.style.cssText = 'position:fixed;left:0;top:0;z-index:9999;background:var(--bg);display:flex;flex-direction:column';"
                " document.body.append(b);" + CHECK + " return 1")
        found = _draw_all(page, entries + nested)
        errors = list(page.errors)
    finally:
        page.close()
    assert not errors, errors
    assert not found, json.dumps(found, indent=1)
