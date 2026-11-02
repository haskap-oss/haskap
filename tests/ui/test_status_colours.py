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

import base64
import colorsys
import io
import json
import re
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_brand import _purple, _rgb, contrast
from tests.ui.test_graph_browser import BUSY, DONE, FAILED, served

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

__all__ = ["served"]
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


# Opens a signed-in Chrome page at path in the given colour scheme and waits for
# HaskapStatus, HaskapGraph and the fonts.
# Returns: the Page.
def _page(served, tmp_path, scheme: str, path: str = "/", size=(1440, 1000)) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
    signin.open_signed_in(page, served["base"], path, session=served["session"])
    page.js("await until(() => window.HaskapStatus && window.HaskapGraph && document.body); await document.fonts.ready; return 1")
    return page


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
    undefined = {(name, v) for name, s in text.items() for v in re.findall(r"var\((--[\w-]+)", s)
                 if v not in defined}
    assert not undefined, sorted(undefined)


# In light and dark, every state has its named token, glyph and distinct word; every
# token reaches 4.5:1 on each ground and on --st-on; running and retry differ from the
# brand and each other; the family hues stay apart; only retrying and repeating share a
# mark; each icon names its word.
@pytest.mark.parametrize("scheme", SCHEMES)
def test_every_state_has_its_own_token_glyph_and_word_with_readable_contrast(served, tmp_path, scheme):
    page = _page(served, tmp_path, scheme)
    try:
        table = page.js("""const S = HaskapStatus.STATES, G = HaskapGraph.glyphs;
            return Object.fromEntries(Object.entries(S).map(([k, v]) => [k, {token: v[0], word: v[1], glyph: G[v[2]] || '', hollow: !!v[3]}]))""")
        tokens = sorted({v["token"] for v in table.values()} | set(NAMED.values()))
        t = _colours(page, tokens + list(GROUNDS) + ["--st-on", "--accent", "--accent-fill", "--link"])
        # Every mark the page draws for a state is that state's: an icon names its word.
        icons = page.js("""return Object.keys(HaskapStatus.STATES).map(k => { const e = HaskapStatus.icon(k); document.body.append(e);
            const cs = getComputedStyle(e), r = [k, e.getAttribute('aria-label'), cs.backgroundColor,
              cs.maskImage || cs.webkitMaskImage, e.getBoundingClientRect().width]; e.remove(); return r; })""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert set(STATES) <= set(table), set(STATES) - set(table)
    for state, token in NAMED.items():
        assert table[state]["token"] == token, (state, table[state])
        assert t[token] and t[token][3] == 1, (token, t[token])
    # Text-grade on every ground of the page (WCAG 2.x, 4.5:1); a glyph cut
    # out of a filled disc shows the ground, and is drawn over --st-on in the
    # graph: both 4.5:1 too.
    for token in tokens:
        for ground in GROUNDS:
            assert contrast(t[token], t[ground]) >= 4.5, (scheme, token, ground, t[token], t[ground])
        assert contrast(t[token], t["--st-on"]) >= 4.5, (scheme, token)
        assert not _purple(t[token]), (token, t[token])
    # Running and a retry are apart from each other. (Not from the accent: a person
    # chooses that in Appearance, and states are told by glyph and word as well.)
    run, retry = t["--st-running"], t["--st-retrying"]
    assert _hue_gap(run, retry) >= 90
    # The meanings stay apart: success green, warning amber, failure red, and
    # running, retry and interrupted each their own hue.
    fam = {k: t[NAMED[k]] for k in ("running", "retrying", "completed", "warning", "failed", "interrupted")}
    for a, ca in fam.items():
        for b, cb in fam.items():
            if a < b:
                assert _hue_gap(ca, cb) >= 14, (a, b, ca, cb)
    assert fam["completed"][1] > fam["completed"][0] and fam["failed"][0] > fam["failed"][2] * 2
    assert 30 <= _hue(fam["warning"]) <= 50 and (_hue(fam["failed"]) < 10 or _hue(fam["failed"]) > 350)
    # Never colour alone: colour, glyph and word together tell every state apart,
    # every word is distinct, and a state with no glyph is a ring (hollow).
    looks = {(t[v["token"]][:3], v["glyph"], v["hollow"], v["word"]) for v in table.values()}
    assert len(looks) == len(table)
    # Without its word, only a retry and a repetition look alike (one treatment, two words).
    marks = {}
    for k, v in table.items():
        marks.setdefault((t[v["token"]][:3], v["glyph"], v["hollow"]), []).append(k)
    assert [ks for ks in marks.values() if len(ks) > 1] == [["retrying", "repeating"]], marks
    assert len({v["word"] for v in table.values()}) == len(table)
    assert all(v["glyph"] or v["hollow"] for v in table.values())
    assert len({(v["glyph"], v["hollow"]) for v in table.values()}) == len(table) - 1  # repeating draws retrying's arrow
    for k, word, bg, mask, w in icons:
        assert word == table[k]["word"] and "data:image/svg+xml" in (mask or "") and w >= 12, (k, word, mask, w)
        assert _rgb(bg)[:3] == t[table[k]["token"]][:3], (k, bg)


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


# In light and dark, each card draws its state's glyph, word and colour readably (the
# graph's state colours come from the workspace palette, so they are read inside it),
# connectors and the key take their states' colours, and the 300-DPI export has its own
# key and the light colours on each card's bar.
@pytest.mark.parametrize("scheme", SCHEMES)
def test_the_graph_draws_every_state_with_its_colour_glyph_and_word_and_exports_them(served, tmp_path, scheme):
    from PIL import Image

    page = _page(served, tmp_path, scheme, size=(1440, 1000))
    try:
        _mount_every(page)
        drawn = page.js(DRAWN)
        glyphs = page.js("return HaskapGraph.glyphs")
        t = _colours(page, sorted(set(TOKEN_OF.values())) + ["--raised", "--bg", "--st-on", "--accent"],
                     within=".g-host")
        light = page.js("""const p = document.createElement('div'); p.className = 'light-theme-vars'; document.body.append(p);
            const r = {}; for (const v of ARGS) { p.style.color = 'var(' + v + ')'; r[v] = getComputedStyle(p).color; } p.remove(); return r"""
                        .replace("ARGS", json.dumps(sorted(set(TOKEN_OF.values())) + ["--bg"])))
        _shot(page, f"graph-every-state-{scheme}-STAND-IN.png")
        meta = page.js("""const r = await HaskapGraph.exportPng('every', {download: false});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.png = btoa(s); return r""", timeout=120)
        assert page.errors == [], page.errors
    finally:
        page.close()
    nodes = drawn["nodes"]
    for nid, shown in SHOWN.items():
        n = nodes[nid]
        assert n["shown"] == shown, (nid, n)
        # Its glyph: a shape of its own (a ring alone for planned).
        assert n["path"] == (glyphs.get(shown) or ""), (nid, n["path"])
        assert n["path"] or shown == "planned", nid
        colour = _rgb(n["stroke"] if shown in HOLLOW else n["fill"])
        if nid != "attempt:1":
            assert colour[:3] == t[TOKEN_OF[shown]][:3], (nid, shown, colour, t[TOKEN_OF[shown]])
        if nid in WORD:
            assert n["word"] == WORD[nid], (nid, n["word"])
            # The word is readable on its card.
            assert contrast(_rgb(n["wordFill"]), _rgb(n["card"]) if _rgb(n["card"])[3] else t["--raised"]) >= 4.5, (nid, n)
        assert float(n["opacity"]) == 1, (nid, n["opacity"])
    # A retry and a repetition say so to a screen reader too; the records' state stays 'working'.
    assert nodes["agent:retrying"]["state"] == "working" and "Retrying" in nodes["agent:retrying"]["label"]
    assert "Repeating" in nodes["agent:repeating"]["label"]
    # Connectors: work moving now, a retry, a revision round, a failure.
    e = {k: _rgb(v)[:3] for k, v in drawn["edges"].items()}
    assert e["e1"] == t["--st-running"][:3] and e["e2"] == t["--st-retrying"][:3]
    assert e["e3"] == t["--st-retrying"][:3] and e["e4"] == t["--st-failed"][:3]
    # The key: every state with its glyph and word, in its colour.
    for k in ("working", "retrying", "waiting", "paused", "completed", "blocked", "failed", "interrupted",
              "stopped", "skipped", "not_reached", "planned", "queued"):
        entry = drawn["key"][k]
        assert entry["word"] and entry["path"] == (glyphs.get(k) or ""), (k, entry)
        c = _rgb(entry["stroke"] if k in HOLLOW else entry["fill"])
        assert c[:3] == t[TOKEN_OF[k]][:3], (k, c)
    assert drawn["key"]["retrying"]["word"] == "Retrying or repeating"
    # The export: its own key (glyph and word per state drawn), and the states' colours, as light.
    png = base64.b64decode(meta.pop("png"))
    assert meta["key"]["states"] == ["working", "retrying", "waiting", "queued", "paused", "completed", "blocked",
                                     "failed", "interrupted", "stopped", "skipped", "not_reached", "planned"], meta["key"]
    assert "Retrying or repeating" in meta["key"]["words"] and {"retry", "revision", "failure"} <= set(meta["key"]["edges"])
    assert meta["states"]["agent:retrying"] == "working"
    im = Image.open(io.BytesIO(png)).convert("RGB")
    ppu, (ox, oy) = meta["pxPerUnit"], meta["origin"]
    for nid in ("agent:running", "agent:retrying", "agent:waiting", "agent:completed", "agent:failed",
                "agent:interrupted", "agent:blocked"):
        x, y = meta["pos"][nid]
        _w, h = meta["size"][nid]
        # The card's left bar, in its state's colour.
        px = im.getpixel((int((x + 1.75 - ox) * ppu), int((y + h / 2 - oy) * ppu)))
        want = _rgb(light[TOKEN_OF[SHOWN[nid]]])[:3]
        assert max(abs(px[i] - want[i]) for i in range(3)) <= 40, (nid, px, want)
    assert im.getpixel((2, 2)) == _rgb(light["--bg"])[:3]
    # The key is inside the file, below the graph, and its rows are not at the edge.
    assert meta["bounds"]["maxY"] > max(meta["pos"][k][1] + meta["size"][k][1] for k in meta["pos"]) + 20
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / f"graph-every-state-export-300dpi-from-{scheme}-STAND-IN.png").write_bytes(png)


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


# In light and dark, each Activity row in TIMELINE has its state's glyph, colour and
# word (on its tag or in its sentence), retry, repetition and first-time work are told
# apart, and a refused protected-file attempt shows as a warning.
@pytest.mark.parametrize("scheme", SCHEMES)
def test_activity_rows_say_each_state_by_glyph_and_word(served, tmp_path, scheme):
    lv = {"run_id": "run-status-activity", "running": False, "timeline": TIMELINE, "delegation": [],
          "protected_attempts": [{"ts": f"{T0}05.5+00:00", "by": "builder", "text": "The builder tried to change tests/test_app.py; refused."}]}
    page = _page(served, tmp_path, scheme, size=(1100, 1000))
    try:
        rows = page.js(f"""const box = document.createElement('div'); box.id = 'abox';
            box.style.cssText = 'position:fixed;left:0;top:0;width:1060px;padding:16px;background:var(--bg);z-index:9999;max-height:100vh;overflow:auto';
            document.body.append(box); activityPanel({json.dumps(lv)}, box);
            await new Promise(r => setTimeout(r, 200));
            const bg = getComputedStyle(document.body).backgroundColor;
            return [...box.querySelectorAll('li.tl')].map(li => {{ const b = li.querySelector('.tl-btn, .tl-btn'), ic = li.querySelector('.tl-what > .st-ic'),
              tag = li.querySelector('.tl-tag'), what = li.querySelector('.tl-what'), cs = ic && getComputedStyle(ic);
              return {{id: b && b.id, st: li.dataset.st || '', icon: ic ? ic.dataset.st : '', label: ic ? ic.getAttribute('aria-label') : '',
                mask: cs ? (cs.maskImage || cs.webkitMaskImage) : '', colour: cs ? cs.backgroundColor : '',
                tag: tag ? tag.textContent : '', tagColour: tag ? getComputedStyle(tag).color : '', text: what ? what.textContent : '',
                bar: getComputedStyle(li).boxShadow, bg, protected: li.classList.contains('protected-row')}}; }})""")
        t = _colours(page, sorted(set(TOKEN_OF.values())) + ["--st-warning", "--bg"])
        _shot(page, f"activity-every-state-{scheme}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    by = {r["id"] or "protected": r for r in rows}
    by.update({o["id"]: by.get("op-" + re.sub(r"[^A-Za-z0-9_-]", "_", o["id"])) for o in TIMELINE})
    token = dict(TOKEN_OF, running="--st-running", warning="--st-warning")
    seen = set()
    for oid, st in ACT.items():
        r = by[oid]
        seen.add(st)
        assert r["st"] == st and r["icon"] == st, (oid, r)
        assert r["label"] and "data:image/svg+xml" in r["mask"], (oid, r)
        assert _rgb(r["colour"])[:3] == t[token[st]][:3], (oid, r["colour"])
        if st != "completed":
            # Said in words: on its tag, or by the sentence itself.
            assert r["label"].lower() in (r["tag"] + " " + r["text"]).lower(), (oid, r)
            if r["tag"]:
                assert contrast(_rgb(r["tagColour"]), t["--bg"]) >= 4.5, (oid, r["tagColour"])
    # A retry, a repetition and first-time work are told apart in words.
    assert by["op:3"]["tag"] == "Retrying" and by["op:10"]["tag"] == "Repeating · round 2" and by["op:11"]["tag"] == "Running"
    # Work under way has a bar in its own colour, a retry's not running's.
    assert t["--st-running"][:3] != t["--st-retrying"][:3]
    assert "rgb" in by["op:3"]["bar"] and _rgb(by["op:3"]["bar"])[:3] == t["--st-retrying"][:3]
    assert _rgb(by["op:11"]["bar"])[:3] == t["--st-running"][:3]
    prot = by["protected"]
    assert prot["icon"] == "warning" and prot["label"] == "Refused" and prot["tag"] == "Refused"
    assert {"failed", "retrying", "blocked", "interrupted", "paused", "skipped", "completed", "repeating",
            "running", "waiting", "not_reached"} <= seen


# In light and dark, the busy run's header, sidebar dots and graph chip mark state by
# shape, working and repeating cards use their own colours (not the brand), the paused
# run's header says paused, and the state words of the Review, Files and Approve tabs carry
# their marks.
@pytest.mark.parametrize("scheme", SCHEMES)
def test_a_runs_header_sidebar_graph_and_review_mark_state_by_shape(served, tmp_path, scheme):
    page = _page(served, tmp_path, scheme, path=f"/#run/{BUSY}/graph", size=(1440, 960))
    try:
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 20000);"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        busy = page.js("""const m = e => { const cs = getComputedStyle(e); return {mask: cs.maskImage || cs.webkitMaskImage, w: e.getBoundingClientRect().width, bg: cs.backgroundColor}; };
            const hl = document.querySelector('[data-part=run-headline]');
            const side = [...document.querySelectorAll('#side .dot, .jobs .dot')].map(e => Object.assign(m(e), {cls: e.className}));
            const chip = document.querySelector('#panel-graph .g-status .g-dot');
            const work = [...document.querySelectorAll('#panel-graph .g-node[data-state=working]')].map(g => [g.dataset.shown,
              getComputedStyle(g.querySelector('.g-glyph circle:not(.g-ring)')).fill, g.querySelector('.g-word, .g-meta').textContent]);
            return {head: hl && hl.querySelector('.st-ic') ? Object.assign(m(hl.querySelector('.st-ic')), {st: hl.dataset.st, label: hl.querySelector('.st-ic').getAttribute('aria-label'), text: hl.textContent}) : null,
              side, chip: chip ? m(chip) : null, work}""")
        _shot(page, f"run-graph-busy-{scheme}-STAND-IN.png")
        page.js(f"location.hash = '#run/{FAILED}/review'; await until(() => document.querySelector('[data-part=run-summary]'), 20000);"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        paused = page.js("""const hl = document.querySelector('[data-part=run-headline]');
            return {head: hl.dataset.st, icon: hl.querySelector('.st-ic') ? hl.querySelector('.st-ic').dataset.st : '', text: hl.textContent}""")
        _shot(page, f"run-review-paused-{scheme}-STAND-IN.png")
        page.js(f"location.hash = '#run/{DONE}/review'; await until(() => document.querySelector('#panel-review .cand-title .status'), 20000);"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        review = page.js("""const out = [];
            for (const s of document.querySelectorAll('#panel-review .status, #panel-files .status, #panel-approve .status')) { const cs = getComputedStyle(s, '::before');
              out.push({cls: s.className, text: s.textContent, mask: cs.maskImage || cs.webkitMaskImage, w: parseFloat(cs.width),
                colour: getComputedStyle(s).color, mark: cs.backgroundColor}); }
            const hl = document.querySelector('[data-part=run-headline]');
            return {status: out, head: hl.dataset.st, icon: !!hl.querySelector('.st-ic')}""")
        _shot(page, f"run-review-candidate-{scheme}-STAND-IN.png")
        t = _colours(page, ["--st-running", "--st-retrying", "--accent"])
        in_graph = _colours(page, ["--st-running", "--st-retrying"], within="#panel-graph .g-host")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # The header: the running run's mark and its words; the mark adds no text.
    assert busy["head"] and busy["head"]["st"] == "running" and busy["head"]["label"] == "Running", busy["head"]
    assert "data:image/svg+xml" in busy["head"]["mask"] and busy["head"]["w"] >= 14
    # Sidebar dots are shapes (the running one too), and the running one is teal, not the brand.
    assert busy["side"] and all("data:image/svg+xml" in d["mask"] and d["w"] >= 12 for d in busy["side"]), busy["side"]
    runs = [d for d in busy["side"] if "run" in d["cls"].split()]
    assert runs and all(_rgb(d["bg"])[:3] == t["--st-running"][:3] for d in runs), runs
    assert busy["chip"] and "data:image/svg+xml" in busy["chip"]["mask"]
    # Work under way in the graph: first-time work and work again (a later round of the
    # busy run's builder) each in the graph's own state colour (from the workspace
    # palette), told apart by their words.
    assert {"working", "repeating"} <= {w[0] for w in busy["work"]}, busy["work"]
    for shown, fill, word in busy["work"]:
        want = in_graph["--st-running" if shown == "working" else "--st-retrying"][:3]
        assert _rgb(fill)[:3] == want, (shown, fill)
        assert word.startswith({"working": "Working", "repeating": "Repeating", "retrying": "Retrying"}[shown]), (shown, word)
    # A run paused with its work saved says paused, by its mark as well as its words.
    assert paused["head"] == "paused" and paused["icon"] == "paused" and paused["text"].startswith("Paused"), paused
    # Review: each candidate's state word has its state's mark beside it, in the same colour.
    assert review["icon"] and review["status"], review
    for s in review["status"]:
        assert "data:image/svg+xml" in s["mask"] and s["w"] >= 12, s
        assert any(c.startswith("st-") for c in s["cls"].split()) and s["colour"] == s["mark"], s
