# tests/ui/test_historical_approval.py
# Purpose: Checks that a historical record never shows "Your approval" as waiting.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A run that ended waiting for approval and whose working copy is gone is a historical
# record: it cannot be approved or published.
# Its graph's approval step, the run's shared execution model (Activity and the header)
# and its milestones say that, from its records (harness.ui.reader.record_restriction),
# never "Waiting" or "Needs your approval"; and the truthful-records check
# (harness.record.truthful.unbacked) finds nothing unbacked.
# The same run with its working copy still there keeps "waiting".
# Synthetic runs only (tests.ui.test_loop_handoff_ui.composed_run). HASKAP_TEST_SHOTS
# names a directory for screenshots (labelled -standin).

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import truthful
from harness.ui import execution, reader, run_graph
from tests.support.shots import shots_folder
from tests.ui.test_final_verdict_header import _with_earlier_pass
from tests.ui.test_loop_handoff_ui import composed_run

SHOTS = shots_folder("historical-approval")


# Writes two composed runs with an earlier final-verdict pass: run-hist-gone, whose
# working copy does not exist, and run-hist-kept, whose working copy is a real folder.
# Returns: (held, live), the two run folders.
def _runs(tmp_path: Path) -> tuple[Path, Path]:
    kept = tmp_path / "copies" / "kept"
    kept.mkdir(parents=True)
    held = _with_earlier_pass(composed_run(tmp_path / "runs", "run-hist-gone"), wc=tmp_path / "gone",
                              origin=tmp_path / "gone-origin")
    live = _with_earlier_pass(composed_run(tmp_path / "runs", "run-hist-kept"), wc=kept,
                              origin=tmp_path / "origin")
    return held, live


# Reads the approval step of a run three ways.
# Returns: (graph node step:approve, the "approval" milestone of the live view, the last
# approve entry of the execution model or {}).
def _approve(run: Path) -> tuple[dict, dict, dict]:
    g = run_graph.build(run)
    [node] = [n for n in g["nodes"] if n["id"] == "step:approve"]
    view = reader.live_view(run)
    [ms] = [m for m in view["milestones"] if m["id"] == "approval"]
    ops = [x for x in (view.get("execution") or {}).get("executions") or () if x.get("step") == "approve"]
    return node, ms, (ops[-1] if ops else {})


# Without its working copy, the run's approval is not applicable in the graph, the
# milestones and the execution model, labelled "Historical record" with every claim
# backed; with its copy it still waits.
def test_a_historical_records_approval_is_not_applicable_and_said_why(tmp_path):
    held, live = _runs(tmp_path)
    node, ms, op = _approve(held)
    assert node["state"] == "not_applicable" and not node["planned"], node
    assert "Historical record" in node["result"] and "no longer on this computer" in node["detail"], node
    assert ms["state"] == "not_applicable" and "historical record" in ms["detail"], ms
    assert op.get("state") == "not_applicable", op
    # The run is labelled a historical record, and every claim is backed.
    assert run_graph.build(held)["run"]["label"] == "Historical record"
    assert truthful.unbacked(held) == []
    # A run whose working copy is still there: waiting for you (its
    # graph step follows its eligibility; this synthetic run has no integrity record).
    node, ms, op = _approve(live)
    assert ms["state"] == "waiting" and op.get("state") == "waiting", (ms, op)
    assert node["state"] in ("waiting", "not_reached"), node


# The shared execution model marks approval not_applicable for the run whose copy is
# gone and waiting for the run whose copy is kept.
def test_the_shared_model_keeps_waiting_for_an_actionable_run(tmp_path):
    held, live = _runs(tmp_path)
    states = {r.name: [x["state"] for x in execution.model(r)["executions"] if x.get("step") == "approve"]
              for r in (held, live)}
    assert states == {"run-hist-gone": ["not_applicable"], "run-hist-kept": ["waiting"]}, states


GRAPH = """
  await until(() => document.querySelector('#panel-graph [data-node="step:approve"]'), 20000);
  await new Promise(r => setTimeout(r, 400));
  const n = document.querySelector('#panel-graph [data-node="step:approve"]');
  n.dispatchEvent(new MouseEvent('click', {bubbles: true}));
  await until(() => document.querySelector('#panel-graph .g-panel:not([hidden])'), 10000).catch(() => null);
  await new Promise(r => setTimeout(r, 400));
  const pn = document.querySelector('#panel-graph .g-panel:not([hidden])');
  return {state: n.dataset.state, panel: pn ? pn.innerText : '', label: n.getAttribute('aria-label'), page: document.getElementById('chat').innerText,
          wide: document.documentElement.scrollWidth - document.documentElement.clientWidth};
"""


# In Chrome: the historical run's graph approval node and its panel say "Not applicable",
# the page says "Historical record", neither the page nor Activity says "Waiting" or
# "Needs your approval", and the page does not scroll sideways.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_the_historical_approval_is_not_applicable(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    held, _ = _runs(tmp_path)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": held.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js(f"location.hash = '#run/{held.name}/graph'; return 1")
        got = page.js(GRAPH)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"historical-graph-approval-{size}-standin.png")
        page.js(f"location.hash = '#run/{held.name}/activity'; return 1")
        act = page.js("await until(() => document.querySelector('#panel-activity'), 20000);"
                      " await new Promise(r => setTimeout(r, 800)); return document.querySelector('#panel-activity').innerText")
        if SHOTS.name:
            page.shot(SHOTS / f"historical-activity-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert got["state"] == "not_applicable", got
    assert "Not applicable" in got["label"] and "Waiting" not in got["label"], got
    assert "Not applicable" in got["panel"] and "no longer on this computer" in got["panel"], got
    assert "Historical record" in got["page"], got
    assert "Waiting" not in got["page"] and "Needs your approval" not in got["page"], got["page"]
    assert "Waiting" not in act and "Needs your approval" not in act, act
    assert got["wide"] <= 0, got
