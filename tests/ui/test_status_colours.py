# tests/ui/test_status_colours.py
# Purpose: Checks that operational states are shown apart from the brand, by colour,
#   glyph and word, in Chrome in light and dark schemes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The code under test is harness/ui/page/status.js, the --st-* tokens in
# harness/ui/index.html and page/graph.js.
# Every state has its own token, word and glyph; each token is text-grade (WCAG 4.5:1)
# on every ground of the page; running and retry/repetition are not the brand blue nor
# each other, and success, warning and failure keep their own hues. No two states look
# alike: colour, glyph and word together are unique, and no state is told by colour
# alone.
# The graph: a card in every state (a later attempt reads "Retrying", a later round
# "Repeating") draws its state's glyph, word and colour; connectors (active, retry,
# revision, failure) take their state's colour; the key lists every state with its
# glyph; the 300-DPI export carries the same colours (light) and its own key.
# Activity: every row has its state's glyph (named for a screen reader), its word where
# the sentence does not say it, and a retry or repetition is told apart from first-time
# work. A run (simulated records): header, sidebar dots, the graph's status chip and the
# state words of the Review, Files and Approve tabs are shapes as well as colours.
# Run graphs here are SIMULATED records (tests/support/graph_world.py) or a synthetic
# graph of the API's shape. HASKAP_TEST_SHOTS names a directory for screenshots. Run
# with HASKAP_BROWSER_TESTS=required.

from __future__ import annotations

import colorsys
import json
import re
from pathlib import Path

import pytest

from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_brand import _rgb

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("status-colours")
STATES = ["planned", "queued", "running", "retrying", "repeating", "waiting", "paused", "stopped",
          "completed", "warning", "blocked", "failed", "interrupted", "not_reached", "skipped"]
# The states that each have a token of their own.
NAMED = {"running": "--st-running", "retrying": "--st-retrying", "waiting": "--st-waiting",
         "paused": "--st-paused", "completed": "--st-completed", "warning": "--st-warning",
         "blocked": "--st-blocked", "failed": "--st-failed", "interrupted": "--st-interrupted",
         "not_reached": "--st-not-reached", "skipped": "--st-skipped", "planned": "--st-planned"}
GROUNDS = ("--bg", "--panel", "--raised", "--side")
SCHEMES = ["light", "dark"]


# Takes a screenshot named name after a short pause when HASKAP_TEST_SHOTS is set; does
# nothing otherwise.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


# Returns the hue of colour c in degrees.
def _hue(c) -> float:
    return colorsys.rgb_to_hls(*(x / 255 for x in c[:3]))[0] * 360


# Returns the smaller angle between the hues of colours a and b, in degrees.
def _hue_gap(a, b) -> float:
    d = abs(_hue(a) - _hue(b)) % 360
    return min(d, 360 - d)


COLOURS = """
const probe = document.createElement('span'); (document.querySelector(WITHIN) || document.body).append(probe);
const col = v => { probe.style.color = 'var(' + v + ')'; return getComputedStyle(probe).color; };
const out = {};
for (const v of ARGS) out[v] = col(v);
probe.remove(); return out;
"""


# Resolves each CSS custom property in names in the page, or inside the first element
# matching `within` (the graph redefines the state tokens from the workspace palette).
# Returns: a dict of property name to RGBA tuple.
def _colours(page, names, within: str = "") -> dict:
    got = page.js(COLOURS.replace("ARGS", json.dumps(list(names))).replace("WITHIN", json.dumps(within or "#none")))
    return {k: _rgb(v) for k, v in got.items()}


# Every var(--x) used in index.html and page/*.js is declared there, so no colour falls
# back to an unchecked value.
def test_every_colour_the_page_names_is_one_it_defines():
    ui = Path(__file__).resolve().parents[2] / "harness" / "ui"
    files = [ui / "index.html", *sorted((ui / "page").glob("*.js"))]
    text = {f.name: f.read_text(encoding="utf-8") for f in files}
    defined = {m for s in text.values() for m in re.findall(r"(--[\w-]+)\s*:", s)}
    defined |= {m for s in text.values() for m in re.findall(r"setProperty\(\s*'(--[\w-]+)'", s)}
    # Names a module sets through setProperty from a list ('--ab-a', '--ab-b', ...).
    defined |= {m for s in text.values() if "setProperty(" in s for m in re.findall(r"'(--[\w-]+)'", s)}
    # A name built by joining strings ('var(--ab-' + 'abc'[c] + ')', page/ambient_background.js
    # since 7bda23f8) is read as its stem ("--ab-"): it counts when defined names start with it.
    undefined = {(name, v) for name, s in text.items() for v in re.findall(r"var\((--[\w-]+)", s)
                 if v not in defined
                 and not (v.endswith("-") and any(d.startswith(v) for d in defined))}
    assert not undefined, sorted(undefined)


# Returns a synthetic graph node of the API's shape with id nid, label and state;
# keyword arguments override fields.
def _n(nid, label, state, *, kind="agent", row="row:0", order=10, **kw):
    return {"id": nid, "kind": kind, "label": label, "row": row, "order": order, "state": state,
            "planned": state == "planned", "parent": kw.pop("parent", ""), "attached_to": kw.pop("attached_to", ""),
            "model": {"name": "Stand-in model", "ref": "standin/model"}, "connection": {"name": "Stand-in", "kind": "subscription"},
            "role": "builder", "agent": nid, "assignment": "", "history": [], "links": [], "progress": {},
            "rounds": kw.pop("rounds", 1), "round": kw.pop("round", 1), **kw}


# A graph of the API's shape with a card in every state (stand-in).
EVERY = {"run": {"id": "run-status-every", "phase": "working", "running": True, "label": "Running"},
         "rows": [{"id": "row:0", "label": "Work", "within": ""}, {"id": "row:1", "label": "Checks", "within": ""},
                  {"id": "row:2", "label": "Not yet", "within": ""}],
         "loops": [],
         "nodes": [
             _n("agent:running", "Builder (first try)", "working", progress={"tool_calls": 7}),
             _n("attempt:1", "Researcher", "failed", kind="attempt", order=11, attached_to="agent:retrying"),
             _n("agent:retrying", "Researcher", "working", order=12),
             _n("agent:repeating", "Lead builder", "working", order=13, round=2, rounds=2),
             _n("agent:waiting", "Reviewer A", "waiting", order=14),
             _n("agent:paused", "Reviewer B", "paused", row="row:1", order=10),
             _n("agent:completed", "Coordinator", "completed", row="row:1", order=11),
             _n("agent:blocked", "Security reviewer", "blocked", row="row:1", order=12),
             _n("agent:failed", "Architecture reviewer", "failed", row="row:1", order=13),
             _n("agent:interrupted", "Acceptance", "interrupted", row="row:1", order=14),
             _n("agent:stopped", "Planner", "stopped", row="row:2", order=10),
             _n("agent:skipped", "Dependency check", "skipped", row="row:2", order=11),
             _n("agent:not_reached", "Escalation", "not_reached", row="row:2", order=12),
             _n("agent:planned", "Final review", "planned", row="row:2", order=13),
             _n("agent:queued", "Browser agent", "queued", row="row:2", order=14),
             _n("check:tests", "Tests", "working", kind="check", row="row:1", order=20),
         ],
         "edges": [
             {"id": "e1", "from": "agent:running", "to": "agent:waiting", "kind": "handoff", "state": "active", "label": ""},
             {"id": "e2", "from": "attempt:1", "to": "agent:retrying", "kind": "retry", "state": "failed", "label": "limit reached"},
             {"id": "e3", "from": "agent:failed", "to": "agent:repeating", "kind": "revision", "state": "done", "label": "Round 2: revise"},
             {"id": "e4", "from": "agent:interrupted", "to": "agent:stopped", "kind": "failure", "state": "failed", "label": "stopped here"},
             {"id": "e5", "from": "agent:completed", "to": "agent:planned", "kind": "handoff", "state": "planned", "label": ""},
         ],
         "version": "status-every"}
SHOWN = {"agent:running": "working", "agent:retrying": "retrying", "agent:repeating": "repeating",
         "agent:waiting": "waiting", "agent:paused": "paused", "agent:completed": "completed",
         "agent:blocked": "blocked", "agent:failed": "failed", "agent:interrupted": "interrupted",
         "agent:stopped": "stopped", "agent:skipped": "skipped", "agent:not_reached": "not_reached",
         "agent:planned": "planned", "agent:queued": "queued", "check:tests": "working", "attempt:1": "failed"}
WORD = {"agent:running": "Working · 7 tools", "agent:retrying": "Retrying", "agent:repeating": "Repeating · R2",
        "agent:waiting": "Waiting", "agent:failed": "Failed", "agent:blocked": "Blocked",
        "agent:interrupted": "Interrupted", "agent:skipped": "Skipped", "agent:not_reached": "Not reached",
        "agent:planned": "Planned", "agent:paused": "Paused", "agent:completed": "Completed"}
TOKEN_OF = {"working": "--st-running", "retrying": "--st-retrying", "repeating": "--st-retrying",
            "waiting": "--st-waiting", "paused": "--st-paused", "stopped": "--st-paused",
            "completed": "--st-completed", "blocked": "--st-blocked", "failed": "--st-failed",
            "interrupted": "--st-interrupted", "skipped": "--st-skipped", "not_reached": "--st-not-reached",
            "planned": "--st-planned", "queued": "--st-planned"}
HOLLOW = {"planned", "skipped", "not_reached"}

DRAWN = """
const host = document.getElementById('gbox'), out = {nodes: {}, edges: {}, key: {}};
for (const g of host.querySelectorAll('.g-canvas .g-node[data-node]')) {
  const c = g.querySelector('.g-glyph circle:not(.g-ring)'), p = g.querySelector('.g-glyph path'), w = g.querySelector('.g-word, .g-meta');
  const cs = getComputedStyle(c);
  out.nodes[g.dataset.node] = {state: g.dataset.state, shown: g.dataset.shown, path: p ? p.getAttribute('d') : '',
    fill: cs.fill, stroke: cs.stroke, word: w ? w.textContent : '', wordFill: w ? getComputedStyle(w).fill : '',
    card: getComputedStyle(g.querySelector('.g-card')).fill, opacity: getComputedStyle(g).opacity,
    label: g.getAttribute('aria-label')};
}
for (const p of host.querySelectorAll('.g-canvas path.g-edge[data-edge]')) out.edges[p.dataset.edge] = getComputedStyle(p).stroke;
for (const s of host.querySelectorAll('.g-legend span[data-k]')) {
  const c = s.querySelector('circle'), p = s.querySelector('path');
  out.key[s.dataset.k] = {word: s.textContent, path: p ? p.getAttribute('d') : '', fill: getComputedStyle(c).fill, stroke: getComputedStyle(c).stroke};
}
return out;
"""


# Mounts the EVERY synthetic graph in a fixed box on the page and fits it.
def _mount_every(page) -> None:
    page.js("const box = document.createElement('div'); box.id = 'gbox';"
            " box.style.cssText = 'position:fixed;left:0;top:0;width:1400px;padding:10px;background:var(--bg);z-index:9999';"
            " document.body.append(box);"
            f" window.__g = HaskapGraph.mountGraph(box, {json.dumps(EVERY)}, {{key: 'every', poll: false}});"
            " await new Promise(r => setTimeout(r, 300)); document.querySelector('#gbox [id$=graph-fit]').click();"
            " await new Promise(r => setTimeout(r, 300)); return 1")


# ------------------------------------------------------------------ activity
T0 = "2026-10-12T09:00:"


# Returns a synthetic Activity timeline entry numbered i, with keyword arguments
# overriding its fields.
def _op(i, **kw):
    base = {"id": f"op:{i}", "kind": "agent", "role": "", "builder_id": "", "candidate_id": "", "round": 1,
            "start": f"{T0}{i:02d}+00:00", "end": f"{T0}{i:02d}+00:00", "state": "done", "result": {},
            "tool_uses": 0, "tools": [], "said": [], "output": "", "model": "standin/model", "error": "",
            "error_plain": "", "failure": {}, "alongside": []}
    base.update(kw)
    return base


# A run's Activity with an entry in every state that can happen (stand-in).
TIMELINE = [
    _op(0, id="event:start", kind="event", event="run_start", role=""),
    _op(1, id="event:round1", kind="event", event="round", round=1),
    _op(2, role="builder", builder_id="builder-a", state="failed", error="the provider stopped the stream",
        error_plain="The provider stopped the stream."),
    _op(3, role="builder", builder_id="builder-a", state="running", end=""),
    _op(4, role="security_reviewer", candidate_id="cand-1", result={"verdict": "block"}),
    _op(5, kind="check", check="tests", state="interrupted", candidate_id="cand-1", end=""),
    _op(6, role="rnd_compare", paused=True),
    _op(7, id="event:skip", kind="event", event="skipped", state="skipped", role="dependency_check",
        stage="dependency_check", reason="no new dependencies"),
    _op(8, role="synthesizer"),
    _op(9, id="event:round2", kind="event", event="round", round=2),
    _op(10, role="builder", builder_id="builder-a", round=2, state="running", end=""),
    _op(11, role="architecture_reviewer", candidate_id="cand-2", round=2, state="running", end=""),
    _op(12, id="event:gate", kind="event", event="gate", awaiting=True, round=2),
    _op(13, id="event:not_reached", kind="event", event="not_reached", state="skipped", round=0,
        steps=[{"round": 2, "label": "Browser acceptance", "state": "not_reached", "step": "acceptance"}]),
]
ACT = {"op:2": "failed", "op:3": "retrying", "op:4": "blocked", "op:5": "interrupted", "op:6": "paused",
       "event:skip": "skipped", "op:8": "completed", "op:10": "repeating", "op:11": "running",
       "event:gate": "waiting", "event:not_reached": "not_reached", "event:start": "completed"}


