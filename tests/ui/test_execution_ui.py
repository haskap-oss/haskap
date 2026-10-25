# tests/ui/test_execution_ui.py
# Purpose: Checks the Graph, Activity and Review in real Chrome, all reading one
#   execution model (harness/ui/execution.py), on simulated run records
#   (tests/support/exec_world.py) served by the real UI server to a signed-in browser.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Round 1 blocked, round 2 interrupted by a Haskap fault: the round selector shows each
# round's own states; the fault is a tab on the operation it interrupted (no failure
# card), its exception behind "Technical details"; Activity says where, and its entry
# opens that node; Review says "Interrupted", never "Being checked", and offers Resume
# without sending it.
# A lead with parallel and nested helpers (and a lead reviewer's helper): drawn joined
# to who asked, the result's return on the relationship, listed under their lead in
# Activity, and an Activity helper row opens its node.
# Conditional work taken and not taken, with the plan's rule on the branch and the
# recorded reason on the node; no generic "if needed".
# HASKAP_TEST_SHOTS names a directory for screenshots (stand-in records). Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tests.support import exec_world as xw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("execution-ui")
FAULT, DELEG, COND = "run-exec-fault", "run-exec-delegation", "run-exec-conditional"


# A signed-in UI server on a scratch port with the fault, delegation and conditional
# stand-in runs; stops the server afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "exec-ui"
    root = data / "runs"
    xw.fault_run(root, FAULT, where="inferred")
    xw.delegation_run(root, DELEG)
    xw.conditional_run(root, COND)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Every request the page sends, so a test can say none of them resumed anything.
WATCH = """window.__sent = []; const f0 = window.fetch;
  window.fetch = (u, o) => { window.__sent.push([(o && o.method) || 'GET', String(u)]); return f0(u, o); }; return 1"""


# Opens a signed-in Chrome page at the run's `tab`, records every fetch the page sends
# in window.__sent, waits for the graph or the run summary, and returns the page.
def _open(served, tmp_path, run_id: str, tab: str, size=(1440, 1000)) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    signin.open_signed_in(page, served["base"], f"/#run/{run_id}/{tab}", session=served["session"])
    page.js(WATCH)
    want = "#panel-graph .g-node[data-node]" if tab == "graph" else "[data-part=run-summary]"
    page.js(f"await until(() => document.querySelector({want!r}), 20000);"
            " await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1")
    return page


# Saves a screenshot named `name` after a short settle when HASKAP_TEST_SHOTS is set;
# does nothing otherwise.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


STATES = """return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
    .map(e => [e.dataset.node, e.dataset.state]))"""


# Each round's graph shows its own states, the round-2 fault is one tab on the
# interrupted acceptance tests with its exception folded in its details, the PNG export
# keeps the round and the red tab, and the page sends only GETs.
def test_rounds_fault_and_their_details_in_the_graph(served, tmp_path):
    page = _open(served, tmp_path, FAULT, "graph")
    try:
        page.js("document.getElementById('graph-fit').click(); return 1")
        r2 = page.js(STATES)
        seen = page.js("""const q = s => document.querySelector(s);
            return {pressed: [...document.querySelectorAll('[data-part=graph-rounds] button')].map(b => [b.dataset.round, b.getAttribute('aria-pressed')]),
                    tab: !!q('#gnode-step_acceptance_tests [data-part=graph-fault-tab]'),
                    tabs: document.querySelectorAll('[data-part=graph-fault-tab]').length,
                    line: (q('[data-part=graph-fault]') || {}).textContent || '',
                    note: (q('[data-part=graph-round-note]') || {}).textContent || '',
                    outcome: !!q('#gnode-outcome'),
                    generic: /if needed|not needed/i.test(q('#panel-graph').textContent),
                    available: (q('[data-part=graph-available]') || {}).textContent || ''}""")
        _shot(page, "exec-fault-graph-round2-standin.png")
        # Round 1: its own states (the reviewers finished and blocked).
        page.js("document.querySelector('[data-part=graph-rounds] button[data-round=\"1\"]').click(); return 1")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        r1 = page.js(STATES)
        r1_tab = page.js("return document.querySelectorAll('[data-part=graph-fault-tab]').length")
        _shot(page, "exec-fault-graph-round1-standin.png")
        # The export keeps the round shown, its states and the fault tab (round 2).
        page.js("document.querySelector('[data-part=graph-rounds] button[data-round=\"2\"]').click(); return 1")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        exported = page.js("""const r = await HaskapGraph.exportPng('run-exec-fault', {download: false});
            const buf = new Uint8Array(await r.blob.arrayBuffer()); let bin = '';
            for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
            const {blob, ...meta} = r; return {meta, png: btoa(bin)}""")
        page.js("document.querySelector('[data-part=graph-rounds] button[data-round=\"1\"]').click(); return 1")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        # The fault's details: the place, how it is known, the exception folded.
        page.js("document.querySelector('[data-part=graph-fault-details]').click(); return 1")
        page.js("await until(() => !document.querySelector('#panel-graph .g-panel').hidden); return 1")
        panel = page.js("""const p = document.querySelector('#panel-graph .g-panel'), t = p.querySelector('[data-part=graph-fault-tech]');
            return {node: p.dataset.node, note: (p.querySelector('[data-part=graph-fault-note]') || {}).textContent || '',
                    techOpen: t ? t.open : null, tech: t ? t.textContent : '',
                    round: HaskapGraph.state('run-exec-fault').round}""")
        _shot(page, "exec-fault-graph-details-standin.png")
        assert page.errors == [], page.errors
        sent = page.js("return window.__sent")
    finally:
        page.close()
    assert seen["pressed"] == [["1", "false"], ["2", "true"]]
    assert r2["agent:security-reviewer"] == r2["agent:design-reviewer"] == "not_reached"
    assert r2["agent:coordinator"] == "not_reached" and r2["agent:builder-a"] == "completed"
    assert r2["step:acceptance_tests"] == "interrupted" and r2["agent:browser-acceptance"] == "not_reached"
    assert r1["agent:security-reviewer"] == r1["agent:design-reviewer"] == "blocked"
    assert r1["agent:coordinator"] == "completed" and r1["step:acceptance_tests"] == "skipped"
    assert seen["tab"] and seen["tabs"] == 1 and r1_tab == 0 and not seen["outcome"]
    assert "Haskap fault" in seen["line"] and "inferred" in seen["line"] and "round 2" in seen["line"]
    assert "revises candidate A of round 1" in seen["note"] and "interrupted" in seen["note"]
    assert not seen["generic"] and "Builder helper" in seen["available"]
    assert panel["node"] == "step:acceptance_tests" and panel["round"] == 2
    assert "inferred" in panel["note"] and panel["techOpen"] is False and "Errno 16" in panel["tech"]
    assert all(m == "GET" for m, _u in sent)
    meta = exported["meta"]
    assert meta["round"] == 2 and meta["faults"] == ["step:acceptance_tests"]
    assert meta["states"]["step:acceptance_tests"] == "interrupted"
    assert meta["states"]["agent:security-reviewer"] == "not_reached"
    assert "Haskap fault here (inferred)" in meta["texts"]["step:acceptance_tests"]
    _assert_red_tab(exported["png"], meta, "step:acceptance_tests")


# Asserts that the fault tab is drawn in the exported PNG, in the error colour, under
# node `nid`'s card.
# Inputs: png_b64 is the exported PNG in base64; meta is the export's layout (positions,
# sizes, scale, origin).
# Errors: AssertionError when under 30 % of the tab's pixels are red.
def _assert_red_tab(png_b64: str, meta: dict, nid: str) -> None:
    import base64
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(base64.b64decode(png_b64))).convert("RGB")
    (x, y), (_w, h) = meta["pos"][nid], meta["size"][nid]
    k, (ox, oy) = meta["pxPerUnit"], meta["origin"]
    box = (int((x + 10 - ox) * k), int((y + h + 4 - oy) * k), int((x + 60 - ox) * k), int((y + h + 17 - oy) * k))
    px = list(im.crop(box).getdata())
    red = sum(1 for r, g, b in px if r > 140 and g < 110 and b < 110)
    assert red > 0.3 * len(px), (red, len(px))


# Activity says where Haskap failed in round 2 and what was not reached; the interrupted
# entry opens its graph node in round 2, and round 1 folds away.
def test_activity_says_where_it_stopped_and_opens_the_node(served, tmp_path):
    page = _open(served, tmp_path, FAULT, "activity")
    try:
        text = page.js("return document.querySelector('[data-part=timeline]').innerText")
        page.js("document.querySelector('[data-part=timeline]').lastElementChild.scrollIntoView({block: 'end'}); return 1")
        _shot(page, "exec-fault-activity-standin.png")
        # The interrupted operation's entry -> its node in the graph, in round 2.
        page.js("[...document.querySelectorAll('[data-part=activity-step]')].find(b => /interrupted by a Haskap fault/.test(b.textContent)).click();"
                " await until(() => document.querySelector('[data-part=show-in-graph]')); "
                " document.querySelector('[data-part=show-in-graph]').click();"
                " await until(() => document.querySelector('#panel-graph .g-panel') && !document.querySelector('#panel-graph .g-panel').hidden, 10000); return 1")
        opened = page.js("return [document.querySelector('#panel-graph .g-panel').dataset.node, HaskapGraph.state('run-exec-fault').round]")
        # Round 1 folds away under its heading.
        page.js("document.querySelector('#tab-activity').click(); await until(() => document.querySelector('[data-part=round-fold]'));"
                " document.querySelector('[data-part=round-fold]').click(); return 1")
        hidden = page.js("return [...document.querySelectorAll('li[data-round=\"1\"]')].every(li => li.hidden)")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Haskap failed during the acceptance tests on a copy of candidate A in round 2" in text
    assert "inferred" in text and "Not reached because the run stopped" in text
    assert "Browser acceptance skipped in round 1" in text and "alongside" in text
    assert opened == ["step:acceptance_tests", 2]
    assert hidden


# The Review view says Interrupted, never "Being checked" or "Being reviewed", and
# offers Resume without sending any resume or non-GET request.
def test_review_and_header_say_interrupted_and_offer_resume_without_sending_it(served, tmp_path):
    page = _open(served, tmp_path, FAULT, "review")
    try:
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        text = page.js("return document.querySelector('main').innerText")
        resume = page.js("return !!document.querySelector('[data-part=resume-run]')")
        _shot(page, "exec-fault-review-standin.png")
        sent = page.js("return window.__sent")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Being checked" not in text and "Being reviewed" not in text and "Interrupted" in text
    assert resume
    assert not [u for m, u in sent if m != "GET" or "/resume" in u]


# Helpers are drawn from who asked them with their return on the edge, their details say
# who asked, Activity lists every helper under its lead, and a helper row opens its
# node.
def test_delegation_is_drawn_from_who_asked_and_listed_under_them(served, tmp_path):
    page = _open(served, tmp_path, DELEG, "graph")
    try:
        page.js("document.getElementById('graph-fit').click(); return 1")
        g = page.js("""return {edges: Object.fromEntries([...document.querySelectorAll('#panel-graph path.k-delegation[data-edge]')]
                        .map(p => [p.dataset.from + '>' + p.dataset.to, p.dataset.state])),
                    labels: [...document.querySelectorAll('#panel-graph .g-elabel.k-delegation')].map(t => t.textContent),
                    heads: [...document.querySelectorAll('#panel-graph .g-chead')].map(t => t.textContent)}""")
        _shot(page, "exec-delegation-graph-standin.png")
        page.click("#gnode-helper_d3")
        page.js("await until(() => !document.querySelector('#panel-graph .g-panel').hidden); return 1")
        det = page.js("return document.querySelector('#panel-graph .g-panel').innerText")
        _shot(page, "exec-delegation-helper-details-standin.png")
        page.js("document.querySelector('#tab-activity').click();"
                " await until(() => document.querySelector('[data-part=helper-group]'));"
                " for (const d of document.querySelectorAll('[data-part=helper-group]')) d.open = true; return 1")
        act = page.js("return [...document.querySelectorAll('[data-part=helper]')].map(li => li.id)")
        facts = page.js("return [...document.querySelectorAll('[data-part=helper-facts]')].map(x => x.textContent)")
        moves = page.js("return [...document.querySelectorAll('[data-part=helper-moves]')].map(x => x.textContent)")
        _shot(page, "exec-delegation-activity-standin.png")
        page.js("document.querySelector('#helper-d2 [data-part=helper-show-in-graph]').click();"
                " await until(() => document.querySelector('#panel-graph .g-panel') && !document.querySelector('#panel-graph .g-panel').hidden"
                " && document.querySelector('#panel-graph .g-panel').dataset.node === 'helper:d2', 10000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert set(g["edges"]) == {"agent:builder-a>helper:d1", "agent:builder-a>helper:d2", "helper:d1>helper:d3",
                               "agent:security-reviewer>helper:r1", "agent:research>helper:q1"}
    assert "Returned · merged" in g["labels"] and "Returned its result" in g["labels"]
    assert any("asked 2 helpers" in h or "asked 3 helpers" in h for h in g["heads"]), g["heads"]
    assert "Asked by" in det and "returned" in det
    assert set(act) == {"helper-d1", "helper-d2", "helper-d3", "helper-r1", "helper-q1"}
    assert any("returned its result" in f and "tool use" in f for f in facts)
    assert moves and "→" in moves[0]


# Conditional work shows the plan's rule on the branch, each round's taken or skipped
# state, and the recorded reason per round on the node; nothing says "if needed".
def test_conditional_work_taken_and_not_taken_says_its_rule_and_reason(served, tmp_path):
    page = _open(served, tmp_path, COND, "graph")
    try:
        page.js("document.getElementById('graph-fit').click(); return 1")
        labels = page.js("return [...document.querySelectorAll('#panel-graph .g-elabel')].map(t => t.textContent)")
        r2 = page.js(STATES)
        _shot(page, "exec-conditional-graph-round2-standin.png")
        page.js("document.querySelector('[data-part=graph-rounds] button[data-round=\"1\"]').click(); return 1")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        r1 = page.js(STATES)
        page.click("#gnode-agent_browser-acceptance")
        page.js("await until(() => !document.querySelector('#panel-graph .g-panel').hidden); return 1")
        cond = page.js("return document.querySelector('#panel-graph [data-part=graph-condition]').textContent")
        _shot(page, "exec-conditional-graph-round1-details-standin.png")
        legend = page.js("return document.querySelector('#panel-graph [data-part=graph-legend]').textContent")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "If its tests passed" in labels and not any("if needed" in x.lower() for x in labels)
    assert r1["agent:browser-acceptance"] == "skipped" and r2["agent:browser-acceptance"] == "completed"
    assert r1["agent:coordinator"] == "completed" and r2["agent:coordinator"] == "skipped"
    assert r2["agent:dependency-check"] == "skipped"
    assert "When the candidate's tests passed" in cond and "Round 1: did not apply" in cond
    assert "Round 2: it ran" in cond and "required" in cond
    assert "Only if needed" not in legend and "Runs on a condition" in legend
