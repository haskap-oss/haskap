# tests/ui/test_baseline_activity_graph.py
# Purpose: Checks how a failed browser check's comparison with the original code
#   (harness.specialists.baseline) appears in Activity and the Graph.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is the synthetic resumed run of tests/support/resumed_views_world.py, whose
# round 2 browser acceptance result is rewritten here as a failure with a baseline
# comparison on its record.
# The comparison is one quiet line under the check's Activity entry and one fact in its
# Graph card's details.
# It never appears on the card's face, in the final verdict or as the result: the card
# and the entry still say failed.
# The browser test uses the UI's own server and a real Chrome at desktop size;
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.record import claims
from harness.specialists import baseline
from tests.support import audit_fixture as af
from tests.support import resumed_views_world as vw
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("baseline-activity-graph")
LINE = "On the original code: A2 also fails; A1 only on this change"


# The resumed run with its round 2 browser acceptance failed (A1 introduced by the
# change, A2 also failing on the original code) and the baseline record written beside
# its artifacts.
# Returns: the run directory, with a post-run integrity result appended.
@pytest.fixture
def run(tmp_path):
    run = vw.resumed(tmp_path / "runs" / "run-1")
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    r = next(r for r in rows if r["event"] == "specialist_checked" and r["round"] == 2)
    art = "specialists/acceptance/candidate-a-r2"
    by = {a["id"]: a for a in r["assertions"]}
    by["A1"].update(passed=False, actual="Notez")
    by["A2"].update(passed=False, actual="0 notes")
    rec = {"by": baseline.BY, "model_requests": 0, "candidate_revision": r["revision"],
           "base_revision": "d" * 40, "base_tree": "e" * 40, "artifacts": art + "/baseline",
           "status": "performed", "limit": 3, "not_compared": [], "items": []}
    for aid, cls, base in (("A1", baseline.INTRODUCED, True), ("A2", baseline.AT_BASELINE, False)):
        it = {"id": aid, "criteria": ["AC1"], "classification": cls,
              "candidate": [{"replay": "replay", "passed": False},
                            {"replay": "baseline/candidate-2", "passed": False}],
              "base": [{"replay": f"baseline/base-{k}", "tree_removed": True, "passed": base,
                        "actual": None if base else "0 notes"} for k in (1, 2)]}
        it["words"] = baseline.item_words(it, rec["base_revision"])
        rec["items"].append(it)
    r.update(outcome="failed", blocking=True, classification="application", reproduced=True,
             artifacts=art, baseline=rec,
             summary="2 of 17 assertions failed; replaying the recorded steps without the model "
                     "failed the same way.")
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    (run / art / "baseline").mkdir(parents=True)
    (run / art / "baseline" / "baseline.json").write_text(json.dumps(rec))
    af.validated(run)
    return run


# The UI server on a free port over the run's runs folder, with a signed-in session.
# Yields: {"base": address, "session": session token}; shuts the server down afterwards.
@pytest.fixture
def served(run):
    import threading

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": run.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=run.parent.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Returns the Graph node of the browser acceptance check that has per-round views.
def _node(graph):
    return next(n for n in graph["nodes"] if n.get("role") == "browser_acceptance"
                and n.get("rounds_view"))


# Only round 2's Activity entry and Graph round view carry the comparison line; the
# card's result, the gate and approval nodes, the outcome and the claims check do not
# mention it.
def test_activity_and_the_graph_carry_one_line_and_only_where_it_applies(run):
    from harness.ui import reader, run_graph

    view, graph = reader.live_view(run), run_graph.build(run)
    ops = [o for o in view["timeline"] if ((o.get("result") or {}).get("specialist") or {})
           .get("label") == "Browser acceptance"]
    said = {int(o.get("round") or 0): o["result"]["specialist"]["baseline"] for o in ops}
    assert said == {1: "", 2: LINE}, said
    n = _node(graph)
    assert n["rounds_view"]["2"]["baseline"] == LINE and not n["rounds_view"]["1"]["baseline"]
    # Not on the card's face (its result), nor in the final verdict.
    assert "original code" not in n["rounds_view"]["2"]["result"]
    for x in graph["nodes"]:
        if x.get("id") in ("step:gate", "step:approve", "step:checks") or x.get("kind") == "gate":
            assert "original code" not in json.dumps(x), x.get("id")
    assert "original code" not in json.dumps(view.get("outcome") or {})
    assert not [x for x in claims.structured(run, _rows(run), view, graph)
                if "original code" in x]


# Returns the run's audit rows, parsed from audit.jsonl.
def _rows(run):
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# The claims check reports a Graph comparison line that differs from the comparison
# recorded with the result.
def test_the_claims_check_catches_a_line_that_is_not_the_record_s(run):
    from harness.ui import reader, run_graph

    view, graph = reader.live_view(run), run_graph.build(run)
    _node(graph)["rounds_view"]["2"]["baseline"] = "On the original code: A1, A2 also fail"
    got = claims.structured(run, _rows(run), view, graph)
    assert any("says 'On the original code: A1, A2 also fail'; the comparison kept with its "
               "result says" in x for x in got), got


# The claims check reports approval offered while the browser acceptance check of round
# 2 failed, even with a comparison.
def test_the_claims_check_catches_approval_offered_over_a_compared_failure(run):
    from harness.ui import reader, run_graph

    view, graph = reader.live_view(run), run_graph.build(run)
    rows = _rows(run)
    rows.append({"event": "gate", "ts": rows[-1]["ts"], "ticket_id": "T-1", "round": 2,
                 "branch": "b", "passed": False, "failures": ["human_approval"], "findings": []})
    view = {**view, "eligibility": {"state": "eligible"}}
    got = claims.structured(run, rows, view, graph)
    assert any("approval: offered while its browser_acceptance check of round 2 is 'failed'; a "
               "comparison with the original code is not a pass" in x for x in got), got


GRAPH_JS = """
  const n = await until(() => document.querySelector('#panel-graph .g-node[data-node="%s"]'), 20000);
  n.scrollIntoView({block: 'center'}); n.focus();
  n.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
  const f = await until(() => document.querySelector('#panel-graph [data-part=graph-baseline]'), 10000);
  return {fact: f.innerText, label: f.previousElementSibling.innerText,
          face: n.textContent,
          result: (document.querySelector('#panel-graph [data-part=graph-result]') || {}).innerText || ''};"""


# In Chrome: Activity shows the comparison once, below the entry's button, under a row
# that still says failed; the Graph details show it as the "Original code" fact, never
# on the card's face or in its result.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", [(1440, 900)], ids=["desktop"])
def test_activity_and_graph_details_in_chrome(served, run, tmp_path, size):
    from tests.support import signin

    label = "desktop" if size[0] > 500 else "phone"
    page = Page(tmp_path / f"chrome-{label}", *size)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-1/activity",
                              session=served["session"])
        act = page.js("""
          const n = await until(() => document.querySelector('[data-part=activity-baseline]'), 30000);
          n.closest('li').scrollIntoView({block: 'center'});
          await new Promise(res => setTimeout(res, 300));
          const li = n.closest('li');
          return {line: n.innerText, row: li.querySelector('.tl-what').innerText,
                  count: document.querySelectorAll('[data-part=activity-baseline]').length,
                  inside: li.querySelector('.tl-btn').contains(n)};""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"baseline-activity-{label}-standin.png")
        page.js("location.hash = '#run/run-1/graph'; return 1")
        page.js("""const b = await until(() => document.querySelector(
                     '#panel-graph [data-part=graph-rounds] button[data-round="2"]'), 20000);
                   b.click(); await new Promise(res => setTimeout(res, 400)); return 1;""")
        from harness.ui import run_graph

        gr = page.js(GRAPH_JS % _node(run_graph.build(run))["id"])
        if SHOTS.name:
            page.js("""document.querySelector('#panel-graph [data-part=graph-baseline]').scrollIntoView({block: 'center'});
                       await new Promise(res => setTimeout(res, 300)); return 1;""")
            page.shot(SHOTS / f"baseline-graph-details-{label}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert act["line"] == LINE and act["count"] == 1 and not act["inside"], act
    assert "Browser acceptance failed" in act["row"] and "original code" not in act["row"], act
    assert (gr["label"], gr["fact"]) == ("Original code", "A2 also fails; A1 only on this change"), gr
    assert "original code" not in gr["face"].lower() and "original code" not in gr["result"].lower(), gr
