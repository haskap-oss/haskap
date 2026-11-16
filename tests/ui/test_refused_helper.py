# tests/ui/test_refused_helper.py
# Purpose: Checks that a refused helper, a failed helper and the lead that asked them
#   read the same on the Graph, in Activity and in Troubleshooting.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is Delegated research whose Lead Researcher asked three helpers: d1 returned,
# d2 failed, d3 was refused by the run's limit of 2 helpers.
# 1. The Graph draws the refused helper as Refused (Activity's mark, warning tone) with
# its recorded reason, never as a red "Failed" with "No result: failed"; its group
# header and the status line count it as Activity does ("3 helpers: 1 done, 1 failed, 1
# refused").
# 2. A helper that never started shows no model as if it had run: its card says "Not
# started", its details name the planned model as not used, and Activity says "not
# started" and "planned: ... (not used)".
# 3. No edge label is drawn over or under a card.
# 4. Activity names the lead by its profile's display name ("Lead Researcher proposed 3
# approaches", not "lead-researcher"), and the failed helper is not "remaining" or "can
# resume" work in the delegation checkpoint's account (Troubleshooting).
# Synthetic records (tests/support/refused_helper_world.py) served by the real UI
# server, in Chrome at desktop size. HASKAP_TEST_SHOTS names a directory for screenshots
# (labelled -standin).

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.support import refused_helper_world as rw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("refused-helper")
SIZES = {"desktop": (1440, 960), "phone": (390, 844)}


# Returns the run's helper ids by how they ended ("done", "failed", "refused"), the
# first helper of each status.
def _ids(run_dir: Path) -> dict[str, str]:
    from harness.ui import reader

    raw = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]
    out = {}
    for h in reader.delegation_view(raw, run_dir):
        out.setdefault(h["status"], h["id"])
    return out


# Module-scoped: the stand-in delegated research run, under "standin".
@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    root = tmp_path_factory.mktemp("refused-helper") / "runs"
    return {"standin": rw.run(root)}


# A signed-in UI server on a free port over the stand-in run's runs folder; stops the
# server afterwards.
@pytest.fixture
def served(runs):
    # Per test: the suite gives each test its own state directory, and the
    # sign-in session lives there.
    from harness.config import load_config
    from harness.ui import server

    root = runs["standin"].parent
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=root.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Converts a "#rrggbb" colour to the "rgb(r, g, b)" form computed styles use.
def _rgb(hexa: str) -> str:
    h = hexa.lstrip("#")
    return "rgb({}, {}, {})".format(*(int(h[i:i + 2], 16) for i in (0, 2, 4)))


# ------------------------------------------------------------------ records

# The graph model draws the refused helper as refused with the limit as its reason, no
# model, connection, start or elapsed time, and its planned model; each helper's edge
# says how it ended.
def test_the_graph_model_draws_the_refused_helper_as_refused_and_never_run(runs):
    from harness.ui import run_graph

    run_dir = runs["standin"]
    ids = _ids(run_dir)
    g = run_graph.build(run_dir)
    by = {n["id"]: n for n in g["nodes"]}
    refused, failed, done = (by[f"helper:{ids[s]}"] for s in ("refused", "failed", "done"))
    assert refused["state"] == "refused" and failed["state"] == "failed" and done["state"] == "completed"
    assert "limit of 2 helpers" in refused["detail"], refused["detail"]
    # Each says its own record, not the workflow's general words for a required helper.
    assert "required form" in failed["detail"] and "Required by" not in failed["detail"], failed["detail"]
    assert all(n["assignment"] and "Required by" not in n["detail"] for n in (refused, failed))
    # Never ran: no model or connection as if used; the one it was asked on, as planned.
    assert refused["not_started"] and refused["model"] == {} and refused["connection"] == {}
    assert refused["planned_model"]["name"] == "Claude Haiku 5.5" and not refused["model_recorded"]
    # No start and no time at work: only when it was asked.
    assert refused["start"] == "" and refused["elapsed_s"] is None and refused["asked"]
    assert not done["not_started"] and done["model"]["name"] == "Claude Haiku 5.5"
    words = {e["to"]: e["label"] for e in g["edges"] if e["kind"] == "delegation"}
    assert words[refused["id"]] == "Refused: not started", words
    assert words[failed["id"]] == "No result: failed" and words[done["id"]] == "Returned its result"


# Troubleshooting and the delegation checkpoint panel list the failed helper as failed,
# with nothing remaining or resumable, and name the helpers' asker "Lead Researcher".
def test_the_failed_helper_is_not_remaining_or_resumable_in_the_checkpoint_account(runs):
    from harness.ui import reader, run_troubleshooting

    run_dir = runs["standin"]
    ids = _ids(run_dir)
    s = run_troubleshooting.build_run(run_dir)["summary"]
    cp = s["delegation"]["checkpoint"]
    assert [f["id"] for f in cp["failed"]] == [ids["failed"]], cp
    assert cp["remaining"] == [] and cp["resumable"] == [], cp
    assert s["saved_work"]["helpers"] == {"finished": 1, "failed": 1, "remaining": 0, "resumable": 0}
    panel = reader.delegation_checkpoint(run_dir)
    assert [f["id"] for f in panel["failed"]] == [ids["failed"]] and panel["resumable"] == []
    # Its helpers' asker by the lead's name, as the Graph and Activity name it.
    [lead] = s["delegation"]["tree"]
    assert {h["asked_by_name"] for h in lead["children"]} == {"Lead Researcher"}, lead


# ------------------------------------------------------------------ Chrome

# Opens a signed-in Chrome page of `size` on tab `tab` of run `run_id`.
# Returns: the Page; the caller closes it.
def _open(served, tmp_path, run_id: str, size: tuple[int, int], tab: str) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    signin.open_signed_in(page, served["base"], f"/#run/{run_id}/{tab}", session=served["session"])
    return page


# Takes a screenshot named `name` after a short settle, only when HASKAP_TEST_SHOTS is
# set.
def _shot(page: Page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / name)


GRAPH = """
await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);
await document.fonts.ready; await new Promise(r => setTimeout(r, 600));
const host = document.querySelector('#panel-graph');
const card = id => host.querySelector('.g-node[data-node="helper:' + id + '"]');
const r = card(%(refused)r);
const cards = [...host.querySelectorAll('.g-node .g-card')].map(c => c.getBoundingClientRect());
const labels = [...host.querySelectorAll('.g-elabel')].map(t => ({text: t.textContent, r: t.getBoundingClientRect()}));
const over = [];
for (const l of labels) for (const c of cards) {
  const w = Math.min(l.r.right, c.right) - Math.max(l.r.left, c.left), h = Math.min(l.r.bottom, c.bottom) - Math.max(l.r.top, c.top);
  if (w > 0.5 && h > 0.5) over.push(l.text);
}
// A helper's words sit on the line just above its own card (not pushed off below it).
const astray = [...host.querySelectorAll('.g-elabel.k-delegation')].filter(t => {
  const to = host.querySelector('.g-node[data-node="' + t.dataset.to + '"] .g-card'); if (!to) return false;
  const l = t.getBoundingClientRect(), c = to.getBoundingClientRect(), k = c.height / 66;
  return l.bottom > c.top + 0.5 || l.top < c.top - 40 * k; }).map(t => t.textContent);
return {refused: r && r.dataset.state, astray, failed: card(%(failed)r).dataset.state,
        refusedText: r && r.textContent, refusedConn: r && !!r.querySelector('.g-conn'),
        status: [...document.querySelectorAll('#panel-graph .g-sub')].map(x => x.textContent).join(' | '),
        heads: [...host.querySelectorAll('.g-chead')].map(x => x.textContent),
        labels: labels.map(l => l.text), over};
"""


ACTIVITY = """
await until(() => document.querySelector('details.tl-helpers'), 30000);
const d = document.querySelector('details.tl-helpers'); d.open = true;
await new Promise(r => setTimeout(r, 300));
const facts = id => (document.querySelector('#helper-' + id + ' [data-part=helper-facts]') || {}).textContent || '';
return {summary: d.querySelector('summary').textContent,
        lines: [...document.querySelectorAll('ol.timeline li')].map(l => l.innerText.replace(/\\s+/g, ' ')),
        refused: facts(%(refused)r), done: facts(%(done)r)};
"""


# In Chrome: the Graph, the refused helper's details, Activity and Troubleshooting count
# and name the helpers alike (items 1 to 4 of this module).
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_graph_activity_and_troubleshooting_agree_on_the_helpers(served, runs, tmp_path, size):
    run_dir = runs["standin"]
    rid, ids = run_dir.name, _ids(run_dir)
    page = _open(served, tmp_path, rid, SIZES[size], "graph")
    try:
        g = page.js(GRAPH % ids)
        _shot(page, f"c1-graph-{size}-standin.png")
        # Its details: the reason recorded, the model planned and not used.
        page.click(f'#panel-graph .g-node[data-node="helper:{ids["refused"]}"]')
        det = page.js("""await until(() => document.querySelector('[data-part=graph-model]'), 10000);
          const m = document.querySelector('[data-part=graph-model]');
          const dot = document.querySelector('.g-panel h3 .g-dot, h3 .g-dot');
          return {model: m.previousElementSibling.textContent + ': ' + m.textContent,
                  elapsed: !!document.querySelector('[data-part=graph-elapsed]'),
                  asked: (document.querySelector('[data-part=graph-asked]') || {}).textContent || '',
                  dot: dot ? getComputedStyle(dot).backgroundColor : '',
                  warn: dot ? getComputedStyle(dot).getPropertyValue('--st-warning').trim() : '',
                  failed: dot ? getComputedStyle(dot).getPropertyValue('--st-failed').trim() : '',
                  panel: (m.closest('.g-panel, [role=dialog], aside') || document.body).textContent}""")
        _shot(page, f"c1-graph-refused-details-{size}-standin.png")
        page.js(f"location.hash = '#run/{rid}/activity'; return 1")
        act = page.js(ACTIVITY % ids)
        page.js(f"document.querySelector('#helper-{ids['refused']}').scrollIntoView({{block: 'center'}}); return 1")
        _shot(page, f"c1-activity-helpers-{size}-standin.png")
        page.js(f"troubleshooting('run', {rid!r}); return 1")
        dx = page.js("""await until(() => [...document.querySelectorAll('p')].some(p => /When the run ended/.test(p.textContent)), 30000);
          const p = [...document.querySelectorAll('p')].find(p => /When the run ended/.test(p.textContent));
          p.scrollIntoView({block: 'center'});
          return p.textContent""")
        _shot(page, f"c1-troubleshooting-helpers-{size}-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # Item 1: refused as refused, counted as Activity counts.
    assert g["refused"] == "refused" and g["failed"] == "failed", g
    assert "1 failed · 1 refused" in g["status"] and "2 failed" not in g["status"], g["status"]
    assert any(h.endswith("3 helpers: 1 done, 1 failed, 1 refused") for h in g["heads"]), g["heads"]
    assert act["summary"].strip() == "3 helpers: 1 done, 1 failed, 1 refused", act["summary"]
    assert "Refused: not started" in g["labels"] and g["labels"].count("No result: failed") == 1, g["labels"]
    assert "limit of 2 helpers" in det["panel"], det
    assert not det["elapsed"] and det["asked"].endswith("it never started"), det
    # Activity's mark and tone for a refusal: the warning colour where it is drawn (the graph's
    # own, from the workspace palette), never the failure colour.
    assert det["dot"] == _rgb(det["warn"]) != _rgb(det["failed"]), det
    # Item 2: never ran, so no model as if used.
    assert "Not started" in g["refusedText"] and "Claude Haiku" not in g["refusedText"], g["refusedText"]
    assert not g["refusedConn"], "no connection chip on a helper that never started"
    assert det["model"].startswith("Planned model (not used") and "Claude Haiku 5.5" in det["model"], det
    assert "not started" in act["refused"] and "planned: Claude Haiku 5.5" in act["refused"], act["refused"]
    assert "(not used)" in act["refused"] and not act["refused"].startswith("read only · Claude Haiku")
    assert "Claude Haiku 5.5 · on " in act["done"] and "planned" not in act["done"], act["done"]
    # Item 3: no edge label under a card.
    assert g["over"] == [] and g["astray"] == [], g
    # Item 4: the lead by its profile's name; the failed helper not resumable.
    lead = next(x for x in act["lines"] if "proposed 3 approaches" in x)
    assert "Lead Researcher proposed 3 approaches" in lead and "lead-researcher" not in lead, lead
    assert "1 failed" in dx and "0 remaining" in dx and "0 can resume" in dx, dx
