# tests/ui/test_loop_verdicts.py
# Purpose: Checks that a loop's build shows the loop's own verdict: a proposal the loop
#   measured and did not select reads "Not selected by the loop" with its recorded
#   reason, never "Interrupted".
# Used by: pytest (scripts/run_tests.py collects it).
#
# The reader's live view, the run graph, Activity and Review all say it. Records are
# simulated (tests/support/due_world.parallel_run). HASKAP_TEST_SHOTS names a directory
# for screenshots (labelled -standin).

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.ui import context_view, reader, run_graph
from tests.support import due_world as dw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("loop-verdicts")
NOT_SELECTED = "not selected by the loop: not better than 0.0004 by the margin 0.001"


# The live view's execution rounds, candidates and timeline and the run graph's builder
# card show proposal A as not selected with its reason and B as verified, and the
# completed loop shows no failure.
def test_an_unselected_proposal_reads_not_selected_in_every_view(tmp_path):
    d = dw.parallel_run(tmp_path / "runs", "run-par")
    lv = context_view.with_names(reader.live_view(d), d)
    ex = {c["key"]: c for r in lv["execution"]["rounds"] for c in r["candidates"]}
    assert ex["r1:candidate-a"]["state"] == "loop_not_selected" and ex["r1:candidate-a"]["missing"] == []
    assert ex["r1:candidate-a"]["reasons"][-1] == NOT_SELECTED
    assert ex["r2:candidate-b"]["state"] == "loop_verified"
    cands = {c["key"]: c for c in lv["candidates"]}
    assert cands["r1:candidate-a"]["loop_verdict"] == NOT_SELECTED
    builders = {o["round"]: o["result"] for o in lv["timeline"] if o.get("kind") == "agent" and o["role"] == "builder"}
    assert builders[1]["loop"] == NOT_SELECTED and builders[2]["loop"] == "verified by the loop"
    node = next(n for n in run_graph.build(d)["nodes"] if n["id"] == "agent:builder-a")
    assert node["rounds_view"]["1"]["result"].endswith("; " + NOT_SELECTED)
    assert node["rounds_view"]["1"]["state"] == "completed"
    # The loop completed: a proposal it did not select makes nothing of it a failure.
    assert lv["summary"]["loop"].startswith("Completed"), lv["summary"]
    assert not [o for o in lv["timeline"] if o.get("state") == "failed"]


# In Chrome at 1440x1000, Activity shows the not-selected reason and Review shows "Not
# selected by the loop" and "Verified by the loop", never "Interrupted".
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_not_selected(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "par" / "runs"
    dw.parallel_run(root, "run-par")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "par" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 1000), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js("location.hash = '#run/run-par/activity'; return 1")
        act = page.js("""await until(() => [...document.querySelectorAll('[data-part=timeline] li.tl')].some(li => li.textContent.includes('not selected')), 20000);
          const li = [...document.querySelectorAll('[data-part=timeline] li.tl')].find(li => li.textContent.includes('not selected'));
          li.scrollIntoView({block: 'center'}); return li.innerText;""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"loop-not-selected-activity-{size}-standin.png")
        page.js("location.hash = '#run/run-par/review'; return 1")
        # Earlier rounds are folded at the bottom of Review: opened, each says its state.
        rows = page.js("""await until(() => document.querySelector('#panel-review .cand-title'), 20000); await new Promise(r => setTimeout(r, 500));
          const e = document.querySelector('#panel-review [data-part=earlier-rounds]'); if (e) e.open = true;
          return document.querySelector('#panel-review').innerText""")
        if SHOTS.name:
            page.shot(SHOTS / f"loop-not-selected-review-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert NOT_SELECTED in act, act
    assert "Not selected by the loop" in rows and "Verified by the loop" in rows, rows
    assert "Interrupted" not in rows, rows
