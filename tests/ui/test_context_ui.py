# tests/ui/test_context_ui.py
# Purpose: Checks context and long-running progress in real Chrome, on simulated records
#   (tests/support/context_world.py) served by the real UI server to a signed-in
#   browser.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Context section of an agent's details shows what the records say (the goal, the
# milestone, verified and unresolved items, the blocker, the last checkpoint and
# handoff, sessions with their reasons, the context size as reported, estimated or not
# reported, and what Haskap cannot see), with no percentage anywhere and no request
# count or quota in the size.
# Activity says the loop's decisions, findings, outcome and the five context events in
# the log's order.
# The Graph's tabs and loop strip are the counts and states the records give; the
# 300-DPI export draws a context tab readably.
# The statuses paused_by_owner, target_unmet and blocked_external have their words and
# marks, and a running loop has a Pause button that asks for a pause at the next safe
# point.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin). Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from tests.support import audit_fixture as af
from tests.support import context_world as cw
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("context-ui")
LIVE, ENDED = "run-ctx-live", "run-ctx-ended"
SIZES = {"desktop": (1440, 960), "phone": (390, 844)}
NEW_STATUSES = {"paused_by_owner": ("Paused by you", "paused"),
                "target_unmet": ("Target not reached", "warning"),
                "blocked_external": ("Blocked outside the work", "blocked")}


# A signed-in UI server on a scratch port with a live and an ended long-horizon run and
# one finished run per status in NEW_STATUSES; a thread keeps the live run's heartbeat
# fresh.
# Stops the heartbeat thread and the server afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "ctx-ui"
    root = data / "runs"
    cw.long_horizon_run(root, LIVE, running=True, blocker=True)
    cw.long_horizon_run(root, ENDED, running=False)
    for status in NEW_STATUSES:
        af.finished(root / f"run-st-{status.replace('_', '-')}", status)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    stop = threading.Event()

    # Beats the live run's heartbeat every 2 s until the fixture stops, so the run reads
    # as still running.
    def beating():
        while not stop.wait(2.0):
            gw.beat(root / LIVE)
    threading.Thread(target=beating, daemon=True).start()
    try:
        yield {"base": base, "root": root, "session": signin.owner_session(base)}
    finally:
        stop.set()
        srv.shutdown()
        srv.server_close()


# GETs `path` from the served UI with the signed-in session's headers and returns the
# decoded JSON.
def _api(served, path: str) -> dict:
    req = urllib.request.Request(served["base"] + path, headers=signin.headers(served["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Opens a signed-in Chrome page of the given size at `path` and returns it.
def _page(served, tmp_path, path: str, size: str) -> Page:
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    signin.open_signed_in(page, served["base"], path, session=served["session"])
    return page


# Saves a screenshot named `name` after a short settle when HASKAP_TEST_SHOTS is set;
# does nothing otherwise.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


OPEN_CONTEXT = """
  await until(() => document.querySelector('#panel-graph .g-node[data-node="agent:builder-a"]'), 20000);
  await document.fonts.ready;
  const node = document.querySelector('#panel-graph .g-node[data-node="agent:builder-a"]');
  node.focus();
  node.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
  await until(() => document.querySelector('#panel-graph [data-part=graph-context]'), 10000);
  const d = document.querySelector('#panel-graph [data-part=graph-context]');
  d.open = true;
  await until(() => document.querySelector('#panel-graph [data-part=ctx-size]'), 10000);
  d.scrollIntoView({block: 'start'});
  return 1;
"""
READ_CONTEXT = """
  const q = s => document.querySelector('#panel-graph ' + s);
  const t = s => (q(s) || {}).textContent || null;
  const items = s => [...document.querySelectorAll('#panel-graph [data-part=' + s + '] li')].map(x => x.dataset.id);
  const node = document.querySelector('#panel-graph .g-node[data-node="agent:builder-a"]');
  return {goal: t('[data-part=ctx-goal]'), now: t('[data-part=ctx-now]'),
    verified: items('ctx-verified'), unresolved: items('ctx-unresolved'),
    unresolvedText: [...document.querySelectorAll('#panel-graph [data-part=ctx-unresolved] li')].map(x => x.textContent),
    blocker: t('[data-part=ctx-blocker]'), size: t('[data-part=ctx-size]'), unseen: t('[data-part=ctx-unseen]'),
    supplied: (q('[data-part=ctx-supplied]') || {dataset: {}}).dataset.sha || null,
    checkpoints: [...document.querySelectorAll('#panel-graph [data-part=ctx-checkpoints] li')].map(x => x.textContent),
    sessions: [...document.querySelectorAll('#panel-graph [data-part=ctx-sessions] li')].map(x => x.dataset.reason || x.dataset.kind),
    loopFact: t('[data-part=graph-loop-fact]'),
    drawer: t('[data-part=graph-context]'),
    tab: (node.querySelector('[data-part=graph-context-tab] text') || {}).textContent || null,
    strip: [...document.querySelectorAll('#panel-graph [data-part=graph-loop-strip] .g-lstate')].reverse().map(x => [x.dataset.state, +x.dataset.visits, x.classList.contains('g-lcur')]),
    kinds: [...new Set([...document.querySelectorAll('#panel-graph .g-node[data-node]')].map(x => x.dataset.kind))].sort(),
    nodes: document.querySelectorAll('#panel-graph .g-node[data-node]').length};
"""


# The Graph's Context drawer for builder-a matches the context and graph APIs: goal,
# milestone, items, blocker, size, sessions, checkpoints, a redacted brief, tab and loop
# strip, with no percentage or quota.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_context_section_shows_what_the_records_say(served, tmp_path, size):
    ctx = _api(served, f"/api/run/{LIVE}/context")
    graph = _api(served, f"/api/run/{LIVE}/graph")
    page = _page(served, tmp_path, f"/#run/{LIVE}/graph", size)
    try:
        page.js(OPEN_CONTEXT)
        got = page.js(READ_CONTEXT)
        _shot(page, f"context-drawer-{size}-standin.png")
        page.js("document.querySelector('#panel-graph [data-part=ctx-show-brief]').click();"
                " await until(() => document.querySelector('#panel-graph [data-part=ctx-brief-text]'), 10000);"
                " document.querySelector('#panel-graph [data-part=ctx-brief-text]').scrollIntoView({block: 'center'}); return 1")
        brief = page.js("return document.querySelector('#panel-graph [data-part=ctx-brief-text]').textContent")
        _shot(page, f"context-brief-{size}-standin.png")
        if SHOTS.name:
            page.js("document.querySelector('#panel-graph [data-part=graph-loop-strip]').scrollIntoView({block: 'start'}); return 1")
            _shot(page, f"graph-loop-strip-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    run, me = ctx["run"], ctx["agents"]["builder-a"]
    assert got["goal"] == run["goal"]
    assert got["now"] == f"Milestone {run['milestone']} · {run['state_label']} · iteration {run['iteration']}"
    assert got["verified"] == [x["id"] for x in run["verified"]] == ["AC1"]
    assert got["unresolved"] == [x["id"] for x in run["unresolved"]] == ["AC2", "AC3"]
    assert run["unresolved"][0]["finding"] in got["unresolvedText"][0]
    assert got["blocker"] == run["blocker"]["detail"]
    assert got["size"] == me["size"] and "84,120" in got["size"]
    assert got["unseen"] == ctx["unseen"]
    assert got["supplied"] == me["supplied"][-1]["brief_sha256"]
    assert got["sessions"] == [x["reason"] for x in me["sessions"]] + ["condensed"] * len(me["condensed"])
    assert any(f"Checkpoint version {run['last_checkpoint']['version']}" in c for c in got["checkpoints"])
    assert any(c.startswith("Handoff to ") for c in got["checkpoints"])
    assert any("Restored after restart" in c for c in got["checkpoints"])
    # No percentage of progress anywhere in it, and no request count or quota in the size.
    assert "%" not in got["drawer"] and "percent" not in got["drawer"].lower()
    assert "quota" not in got["size"].lower() and "requests" not in got["size"]
    # The brief as sent, redacted.
    assert "CONSTRAINTS" in brief and cw.FAKE_KEY not in brief and "[redacted" in brief
    # The Graph: no node kind added, the tab and the strip from the records.
    node = next(n for n in graph["nodes"] if n["id"] == "agent:builder-a")
    assert got["tab"] == node["context"]["tab"] == "1 new session · condensed 1 · 1 handoff"
    assert got["loopFact"] == node["loop"]
    # The strip: the states the loop entered and the current one, the rest behind "+N more".
    assert got["strip"] == [[s["id"], s["visits"], s["current"]] for s in graph["loop"]["states"]
                            if s["visits"] or s["current"]]
    assert set(got["kinds"]) <= {n["kind"] for n in graph["nodes"]}
    assert got["nodes"] == len(graph["nodes"])


READ_ACTIVITY = """
  await until(() => document.querySelectorAll('[data-part=timeline] .tl-what').length > 10, 20000);
  return [...document.querySelectorAll('[data-part=timeline] li.tl')].map(li => [li.dataset.st || '',
    li.querySelector('.tl-what').textContent]);
"""


# Activity of the ended run shows every loop entry in record order and each context
# event, with the rejected completion and the reached bounds marked as warnings.
@pytest.mark.parametrize("size", ["desktop"])
def test_activity_says_the_loop_and_context_events_in_order(served, tmp_path, size):
    live = _api(served, f"/api/run/{ENDED}/live")
    want = [o["words"].rstrip(".") for o in live["timeline"] if o.get("event") == "loop"]
    page = _page(served, tmp_path, f"/#run/{ENDED}/activity", size)
    try:
        rows = page.js(READ_ACTIVITY)
        if SHOTS.name:
            page.js("const r = [...document.querySelectorAll('[data-part=timeline] li.tl')].find(li => li.textContent.includes('continued in a new session'));"
                    " r.scrollIntoView({block: 'start'}); return 1")
            _shot(page, f"activity-context-{size}-standin.png")
            page.js("const r = [...document.querySelectorAll('[data-part=timeline] li.tl')].find(li => li.textContent.includes('Handoff supplied'));"
                    " r.scrollIntoView({block: 'center'}); return 1")
            _shot(page, f"activity-handoff-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    shown = [text for _st, text in rows]
    # Each loop entry is shown, with its words, in the record's order.
    at = [next(i for i, t in enumerate(shown) if t.endswith(w)) for w in want]
    assert at == sorted(at) and len(set(at)) == len(want), (want, shown)
    for kind in ("Checkpoint saved", "Context condensed by Claude Code", "continued in a new session",
                 "Context restored after restart", "Handoff supplied to", "Iteration 2: Checks and reviews → Repair",
                 "Completion rejected", "Bounds reached"):
        assert any(kind in t for t in shown), kind
    states = {text: st for st, text in rows}
    assert states[next(t for t in shown if "Completion rejected" in t)] == "warning"
    assert states[next(t for t in shown if "Bounds reached:" in t)] == "warning"


# Each status in NEW_STATUSES shows its words and mark in the run headline and the
# matching amber or red state in the run list, never its raw key.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_new_statuses_have_their_words_and_marks(served, tmp_path, size):
    page = _page(served, tmp_path, "/", size)
    got = {}
    try:
        for status in NEW_STATUSES:
            rid = f"run-st-{status.replace('_', '-')}"
            page.js(f"location.hash = '#run/{rid}'; return 1")
            page.js("await until(() => { const h = document.querySelector('[data-part=run-headline]');"
                    " return h && document.querySelector('[data-part=run-summary]') && h.dataset.st; }, 20000);"
                    " await until(() => (document.getElementById('title') || {}).textContent !== '', 5000); return 1")
            got[status] = page.js("const h = document.querySelector('[data-part=run-headline]');"
                                  f" const side = document.querySelector('[data-part=side-row][href=\"#run/{rid}\"]');"
                                  " return [h.textContent, h.dataset.st, side ? side.dataset.state : null]")
            _shot(page, f"status-{status}-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for status, (words, mark) in NEW_STATUSES.items():
        text, st, side = got[status]
        assert words in text, (status, text)
        assert st == mark, (status, st)
        # In the run list too: amber below a target or paused, red when blocked; never green.
        assert side == {"paused": "warn", "warning": "warn", "blocked": "err"}[mark], (status, side)
        assert status not in text                     # never the raw key


# A running loop's Pause button turns into a disabled "Pausing at the next safe point…"
# and writes pause.json for the signed-in person.
def test_a_running_loop_offers_pause_at_the_next_safe_point(served, tmp_path):
    page = _page(served, tmp_path, f"/#run/{LIVE}", "desktop")
    try:
        page.js("await until(() => document.querySelector('[data-part=run-pause]'), 20000); return 1")
        before = page.js("const b = document.querySelector('[data-part=run-pause]'); return [b.textContent, b.disabled,"
                         " !!document.getElementById('stop-run-ctx-live')]")
        page.js("document.querySelector('[data-part=run-pause]').scrollIntoView({block: 'center'}); return 1")
        _shot(page, "pause-button-desktop-standin.png")
        page.js("document.querySelector('[data-part=run-pause]').click();"
                " await until(() => document.querySelector('[data-part=run-pause]').disabled"
                " && /Pausing/.test(document.querySelector('[data-part=run-pause]').textContent), 10000); return 1")
        page.js("await new Promise(r => setTimeout(r, 2500)); return 1")
        after = page.js("const b = document.querySelector('[data-part=run-pause]'); return [b.textContent, b.disabled]")
        page.js("document.querySelector('[data-part=run-pause]').scrollIntoView({block: 'center'}); return 1")
        _shot(page, "pause-requested-desktop-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Pause is offered, enabled, beside the Stop run button.
    assert before == ["Pause at the next safe point", False, True], before
    assert after == ["Pausing at the next safe point…", True]
    assert json.loads((served["root"] / LIVE / "pause.json").read_text()).get("by") == "owner"


STRIP = """
  const bar = document.querySelector('#panel-graph [data-part=graph-loop-strip]');
  // In the order a person reads them (the line is laid out from its end).
  const states = [...bar.querySelectorAll('.g-lstate')].sort((a, b) => {
    const p = a.getBoundingClientRect(), q = b.getBoundingClientRect();
    return Math.abs(p.top - q.top) > 4 ? p.top - q.top : p.left - q.left; });
  const one = states.length ? states[0].getBoundingClientRect().height : 0;
  return {text: bar.innerText, height: bar.getBoundingClientRect().height, row: one,
    ids: states.map(x => x.dataset.state), titles: states.map(x => x.title),
    words: states.map(x => x.firstChild.textContent),
    more: (bar.querySelector('[data-part=graph-loop-more]') || {}).textContent || null,
    more_in_view: (() => { const m = bar.querySelector('[data-part=graph-loop-more]'); if (!m) return false;
      const r = m.getBoundingClientRect(); return r.right <= window.innerWidth && r.width > 0; })(),
    last_in_view: (() => { const l = bar.querySelector('.g-lstates'), x = states[states.length - 1];
      if (!l || !x) return false; const a = l.getBoundingClientRect(), b = x.getBoundingClientRect();
      return b.right <= a.right + 1 && b.left >= a.left - 1; })()};
"""


# A long workflow (computational research, 20 or more states) shows its states in the
# plan's words with ids only as tooltips; on a desktop one line of the states it
# entered, the rest behind "+N more", which shows them all.
# Starts its own UI server for the science run and stops it afterwards.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_loop_strip_says_plain_words_on_one_line(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "strip" / "runs"
    run = cw.science_run(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "strip" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    served = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    served["session"] = signin.owner_session(served["base"])
    try:
        graph = _api(served, f"/api/run/{run.name}/graph")
        page = _page(served, tmp_path, f"/#run/{run.name}/graph", size)
        try:
            page.js("await until(() => document.querySelector('#panel-graph [data-part=graph-loop-strip]'), 20000);"
                    " await document.fonts.ready; return 1")
            closed = page.js(STRIP)
            _shot(page, f"loop-strip-long-{size}-standin.png")
            page.js("document.querySelector('#panel-graph [data-part=graph-loop-more]').click();"
                    " await until(() => document.querySelector('#panel-graph [data-part=graph-loop-strip][data-open=true]'), 5000);"
                    " return 1")
            opened = page.js(STRIP)
            _shot(page, f"loop-strip-long-open-{size}-standin.png")
            assert not page.errors, page.errors
        finally:
            page.close()
    finally:
        srv.shutdown()
        srv.server_close()
    plan = graph["loop"]["states"]
    entered = [s["id"] for s in plan if s["visits"] or s["current"]]
    # Computational research's machine: 19 states, more than the strip shows closed.
    assert len(plan) >= 19 and len(entered) < len(plan)
    for got in (closed, opened):
        # Never a raw id on screen: every id has an underscore-free label; ids are tooltips.
        assert "_" not in got["text"], got["text"]
        assert got["titles"] == got["ids"]
        assert got["words"] == [next(s["label"] for s in plan if s["id"] == i) for i in got["ids"]]
    assert closed["ids"] == entered
    assert closed["more"] == f"+{len(plan) - len(entered)} more"
    assert opened["ids"] == [s["id"] for s in plan] and opened["more"] == "Fewer"
    if size == "desktop":
        # One line: no taller than one state chip (and its padding), with "+N more"
        # and the outcome inside the window, and the current (last) state in view.
        assert closed["height"] <= closed["row"] + 8, closed
        assert closed["more_in_view"] and closed["last_in_view"], closed


EXPORT_TAB = """
  await until(() => document.querySelector('#panel-graph .g-node[data-node="agent:builder-a"] [data-part=graph-context-tab]'), 20000);
  await document.fonts.ready;
  const key = document.querySelector('#panel-graph [data-part=graph]').dataset.run;
  const probe = document.createElement('div'); probe.className = 'light-theme-vars'; document.body.append(probe);
  const light = {}; for (const v of ['--raised', '--ink']) { probe.style.color = 'var(' + v + ')'; light[v] = getComputedStyle(probe).color; }
  probe.remove();
  const r = await HaskapGraph.exportPng(key, {download: false});
  const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return {png: btoa(s), ppu: r.pxPerUnit, origin: r.origin, pos: r.pos['agent:builder-a'],
          size: r.size['agent:builder-a'], texts: r.texts['agent:builder-a'], light};
"""


# The 300-DPI export draws builder-a's context tab readably: its words, on the light
# theme's raised ground (not an unstyled black pill), with ink-coloured text in it.
def test_the_export_draws_the_context_tab_readably(served, tmp_path):
    import base64
    import io

    from PIL import Image

    from tests.ui.test_brand import _rgb

    page = _page(served, tmp_path, f"/#run/{LIVE}/graph", "desktop")
    try:
        got = page.js(EXPORT_TAB, timeout=120)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "1 new session · condensed 1 · 1 handoff" in got["texts"]
    im = Image.open(io.BytesIO(base64.b64decode(got["png"]))).convert("RGB")
    (x, y), (w, h), ppu, (ox, oy) = got["pos"], got["size"], got["ppu"], got["origin"]

    # The PNG pixel at graph point (gx, gy).
    def at(gx, gy):
        return im.getpixel((int((gx - ox) * ppu), int((gy - oy) * ppu)))

    raised, ink = _rgb(got["light"]["--raised"])[:3], _rgb(got["light"]["--ink"])[:3]
    # The tab's right end, beside its words (drawNode: 8 in from the card's right edge, 2
    # below it, 17 high, 7 of padding after the words).
    ground = at(x + w - 8 - 3.5, y + h + 2 + 8.5)
    assert max(abs(ground[i] - raised[i]) for i in range(3)) <= 40, (ground, raised)
    # Along the words' middle line, the darkest pixel is the ink, far from the ground.
    row = [at(x + w - 8 - 7 - k * 0.5, y + h + 2 + 9) for k in range(60)]
    darkest = min(row, key=sum)
    assert max(abs(darkest[i] - ink[i]) for i in range(3)) <= 90, (darkest, ink)
    assert sum(ground) - sum(darkest) > 200, (ground, darkest)
