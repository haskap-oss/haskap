# tests/ui/test_milestone_due_displays.py
# Purpose: Checks what Review and Activity say about a long-horizon milestone loop:
#   not-yet-due tests, reviews at the final verification, and why a loop build was
#   refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A milestone's not-yet-due tests are never counted as passed; a milestone candidate of
# a loop that reviews at its final verification never reads "reviews missing"; a loop
# build refused at the final checks says why, never an empty "blocking findings:".
# The run records are simulated in the shape of live runs
# (tests/support/milestone_final_world.py); the engine test uses a stand-in judge.

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from harness.loop import state as loop_state
from tests.support import milestone_final_world as fw
from tests.support import signin
from tests.support.shots import shots_folder

SHOTS = shots_folder("milestone-due-displays")
SIZES = {"desktop": (1440, 1000), "phone": (390, 844)}


# ------------------------------------------------------------------ reviews at the final verification


# ------------------------------------------------------------------ why a loop build was not verified


# With a stand-in judge, a final verification blocked only by the gate's consensus
# records the judge's own blocking words as the attempt's reason, and no reason ends in
# a bare colon.
def test_the_loop_records_what_the_judge_blocked_on_never_an_empty_clause(tmp_path):
    from tests.loops import test_loop_live_faults as lf

    _out, log, _agents, judged = lf._ops_judged(
        tmp_path,
        [{"gate_passed": False, "gate_failures": ["reviewer_consensus", "human_approval"],
          "blocking": [fw.GATE_SAID]},
         {"gate_passed": True, "gate_failures": []}],
        [{0: lf.FAST, 1: lf.NOOP}, {0: lf.FIXED, 1: lf.FIXED}])
    doc = loop_state.latest(log.dir)
    whys = {a["candidate_id"]: a.get("why", "") for a in doc["attempts"] if a.get("candidate_id")}
    refused = whys[judged[0]]
    assert refused == fw.GATE_SAID, whys
    assert not any(w.rstrip().endswith(":") for w in whys.values()), whys


# ------------------------------------------------------------------ in Chrome

# A UI server in this process on a scratch port over two simulated milestone runs (one
# finished, one paused before the final verification), with a signed-in session; shuts
# the server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "f20" / "runs"
    fw.milestone_review_run(root, "run-f-legacy")
    fw.milestone_review_run(root, "run-f-paused", final=False)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "f20" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves a screenshot under SHOTS after a short pause when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / name)


PANEL = """const id = %s;
  // Review is the final candidate's checklist; an earlier round's is opened in place.
  await until(() => document.querySelector('#panel-review [data-part=review-checklist]'), 20000);
  // The final candidate's sections are folded: opened to read them.
  for (const d of document.querySelectorAll('#panel-review details.rv-sec')) d.open = true;
  const earlier = document.getElementById(id);
  if (earlier) { document.querySelector('[data-part=earlier-rounds]').open = true; earlier.open = true;
    await until(() => earlier.querySelector('[data-part=review-checklist]'), 20000); }
  const scope = earlier ? earlier.querySelector('[data-part=review-checklist]')
    : document.querySelector('#panel-review > [data-part=review-checklist]');
  const acc = scope.querySelector('[data-part=acceptance-check] details.ck-more'); if (acc) acc.open = true;
  await until(() => scope.querySelector('[data-part=acceptance-groups]'), 20000);
  await new Promise(r => setTimeout(r, 300));
  const t = scope.querySelector('[data-part=acceptance-tally]');
  const others = scope.querySelector('[data-part=acceptance-others]');
  const at = scope.querySelector('[data-part=reviews-at] .ck-line');
  (at || t).scrollIntoView({block: 'center'});
  return {tally: t.textContent, others: others ? [...others.cells].map(c => c.textContent) : null,
          at: at ? at.innerText : '', missing: !!scope.querySelector('[data-key=reviews-missing]'),
          W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}"""


