# tests/ui/test_loop_outcome_words.py
# Purpose: Checks that a loop's best metric result is said in words and that the loop
#   strip's last state shows whole.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The outcome's best verified result, recorded as JSON ({"seconds": 0.000366...}), is
# said in units with sensible precision against the baseline Haskap measured ("0.367 ms
# (seconds 0.000367), 370x faster than the baseline 0.136 s"), with the same words in
# the header, the Context section, Activity and the run summary.
# The strip's last state ("Target not met x1") shows whole on a desktop, its count
# included, even when the strip was drawn while the Graph tab was hidden.
# The records are simulated, written by the harness's own writer; no agent runs.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import context_view as cv
from harness.ui import reader
from harness.workflow import definition as wf
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("loop-outcome-words")
RAW = '{"seconds": 0.00036668499999999854}'
WORDS = "0.367 ms (seconds 0.000367), 370× faster than the baseline 0.136 s"


# Writes a measured-optimization run that ended below its target, with three baselines,
# one pass through the loop's states and its best verified result kept as raw JSON in
# the outcome detail.
# Returns: the run directory, root/run_id.
def optimization(root: Path, run_id: str = "run-opt") -> Path:
    from harness.workflow import blueprints as bp

    rd = root / run_id
    rd.mkdir(parents=True)
    d = gw.team(helpers={})
    spec = bp.blueprint("measured-optimization").loop.model_dump(mode="json", by_alias=True)
    d["stack"] = {"components": ["measured-optimization"], "plan_sha256": "",
                  "plan": {"phases": [{"blueprint": "measured-optimization", "loop": spec}]}}
    sha = wf.save(rd, d)
    recs = [af.run_start(workflow_sha256=sha),
            events.LoopStarted(ticket_id="T-1", blueprint="measured-optimization", spec_sha256="e" * 64,
                               scope_sha256="a" * 64, state_version=1)]
    for i, secs in enumerate((0.1365, 0.1363, 0.1354)):
        recs.append(events.Measurement(ticket_id="T-1", measurement_id=f"b{i}", purpose="baseline", commit="c" * 40,
                                       command_id="bench", protected_sha256="f" * 64, env_sha256="9" * 64,
                                       metrics={"seconds": secs, "correct": 1.0}, exit_code=0, seconds=1.0,
                                       raw_ref=f"rec:loop/measurements/b{i}/"))
    order = [s for s in spec["states"] if s != "unmet"]
    for a, b in zip(order, [*order[1:], "unmet"], strict=False):
        recs.append(events.LoopDecision(ticket_id="T-1", blueprint="measured-optimization", iteration=1,
                                        from_state=a, to_state=b, guard="else", reason="", state_version=2))
    recs += [events.LoopOutcome(ticket_id="T-1", blueprint="measured-optimization", kind="target_unmet",
                                status="target_unmet",
                                detail=f"Target not reached: The target was not reached; best verified result kept: {RAW}",
                                iterations=4, best={"candidate_id": "candidate-b-b1", "commit": "5" * 40,
                                                    "score": {"seconds": 0.00036668499999999854},
                                                    "verified_by": "haskap:measure"}, state_version=20),
             af.outcome("target_unmet"), af.run_end()]
    return af.write(rd, *recs)


# The header, the Context section, Activity and the run summary all give the best result
# in words, with no raw JSON or unrounded number.
def test_the_best_result_is_said_in_words_everywhere(tmp_path):
    rd = optimization(tmp_path / "runs")
    lv = cv.with_names(reader.live_view(rd), rd)
    said = {
        "header": cv.loop_of(rd)["outcome"]["detail"],
        "context": cv.view(rd)["run"]["outcome"]["detail"],
        "activity": next(o["words"] for o in lv["timeline"] if o.get("loop_event") == "loop_outcome"),
        "summary": lv["summary"]["loop"],
    }
    for where, text in said.items():
        assert WORDS in text, (where, text)
        assert "{" not in text and "0.00036668" not in text, (where, text)


# cv.metric_words gives time metrics in units with the slower/faster ratio to the
# baseline, and other metrics rounded beside their baseline.
def test_metric_words_keep_units_precision_and_direction():
    assert cv.metric_words({"seconds": 2.0}, {"seconds": 1.0}) == \
        "2 s (seconds 2), 2× slower than the baseline 1 s"
    assert cv.metric_words({"seconds": 0.00005}) == "50 µs (seconds 0.00005)"
    assert cv.metric_words({"inertia": 610.69}, {"inertia": 700.0}) == "inertia 611 (baseline 700)"


STRIP = """
  const bar = document.querySelector('#panel-graph [data-part=graph-loop-strip]');
  // The last state as a person reads the line (top to bottom, left to right).
  const chips = [...bar.querySelectorAll('.g-lstate')].sort((a, b) => {
    const p = a.getBoundingClientRect(), q = b.getBoundingClientRect();
    return Math.abs(p.top - q.top) > 4 ? p.top - q.top : p.left - q.left; });
  const last = chips[chips.length - 1];
  const list = bar.querySelector('.g-lstates').getBoundingClientRect(), r = last.getBoundingClientRect();
  return {text: last.innerText, id: last.dataset.state, inside: r.left >= list.left - 1 && r.right <= list.right + 1
    && r.right <= window.innerWidth + 1, width: r.width,
    at: [bar.querySelector('.g-lstates').scrollLeft, list.left, list.right, r.left, r.right, window.innerWidth]};
"""


# In Chrome at 1440x960: a run opened on Activity shows the best result in words in its
# summary, and after the Graph tab opens the strip's last state "unmet" shows whole with
# its count, inside the strip.
# A screenshot when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_strips_last_state_shows_whole_after_the_tab_opens(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "opt" / "runs"
    optimization(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "opt" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        # Opened on Activity: the graph (and its strip) is drawn while its tab is hidden.
        signin.open_signed_in(page, base, "/#run/run-opt/activity", session=signin.owner_session(base))
        page.js("await until(() => document.querySelector('[data-part=run-summary]'), 20000);"
                " await new Promise(r => setTimeout(r, 1500)); return 1")
        head = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        page.js("document.getElementById('tab-graph').click();"
                " await until(() => document.querySelector('#panel-graph [data-part=graph-loop-strip]'), 20000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        got = page.js(STRIP)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('#panel-graph [data-part=graph-loop-strip]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / f"loop-outcome-strip-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert WORDS in head and "{" not in head, head
    assert got["id"] == "unmet" and got["text"].replace("\n", "").endswith("×1"), got
    assert got["inside"], (got["at"], got)
