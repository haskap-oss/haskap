# tests/ui/test_resumed_loop.py
# Purpose: Checks how the run page shows a loop that was paused and then resumed as a
#   later run.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_phone_layout.py (pair).
#
# The resumed run (which records no loop_started of its own) still shows its loop strip,
# counting the entries of the run it continues too, shown apart, and its header says the
# loop's round over both runs. The paused run reads
# "Continued in a later run" (these runs have no conversation, so no number), leaves Needs
# your attention and offers no
# Resume. A loop that stopped at one of its bounds says "Bounds reached" with its
# outcome line, not a build workflow's "Changes needed".
# SIMULATED records, written by the harness's own writer; no agent ran.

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

SHOTS = shots_folder("resumed-loop")
ORIGIN, LATER = "run-lh-origin", "run-lh-later"
FIRST = [("plan", "check_plan"), ("check_plan", "increment"), ("increment", "verify"),
         ("verify", "checkpoint"), ("checkpoint", "increment")]
SECOND = [("increment", "verify"), ("verify", "checkpoint"), ("checkpoint", "increment"),
          ("increment", "verify"), ("verify", "exhausted")]


# Returns LoopDecision events for the (from, to) state pairs, with iterations counted
# from start.
def _decisions(pairs, start: int = 0):
    return [events.LoopDecision(ticket_id="T-1", blueprint="long-horizon", iteration=start + i, from_state=a,
                                to_state=b, guard="else", reason="", state_version=2 + i)
            for i, (a, b) in enumerate(pairs)]


# Writes the two runs under root: ORIGIN, a long-horizon loop paused (paused_by_owner)
# at a checkpoint, and LATER, its resume, which ends at a bound (escalated_round_cap).
def pair(root: Path) -> None:
    from harness.workflow import blueprints as bp

    spec = bp.blueprint("long-horizon").loop.model_dump(mode="json", by_alias=True)
    for rid in (ORIGIN, LATER):
        d = gw.team(helpers={})
        d["stack"] = {"components": ["long-horizon"], "plan_sha256": "",
                      "plan": {"phases": [{"blueprint": "long-horizon", "loop": spec}]}}
        (root / rid).mkdir(parents=True)
        sha = wf.save(root / rid, d)
        if rid == ORIGIN:
            af.write(root / rid, af.run_start(workflow_sha256=sha),
                     events.LoopStarted(ticket_id="T-1", blueprint="long-horizon", spec_sha256="e" * 64,
                                        scope_sha256="a" * 64, state_version=1),
                     *_decisions(FIRST),
                     events.StateCheckpoint(ticket_id="T-1", version=10, sha256="0" * 64,
                                            path="state/v000010.json", reason="pause"),
                     af.outcome("paused_by_owner"), af.run_end())
        else:
            (root / rid / "conversations").mkdir()
            af.write(root / rid, af.run_start(workflow_sha256=sha, resumed_from=ORIGIN),
                     events.ContextRestored(ticket_id="T-1", origin_run_id=ORIGIN, state_version=10,
                                            validated=True),
                     *_decisions(SECOND, start=2),
                     events.LoopOutcome(ticket_id="T-1", blueprint="long-horizon", kind="resources_exhausted",
                                        status="escalated_round_cap",
                                        detail="Out of bounds: Stopped by a bound with AC5 not verified",
                                        iterations=6, state_version=25),
                     af.outcome("escalated_round_cap"), af.run_end())


# The resumed run's loop strip counts both runs' state entries (earlier ones apart) and
# its outcome, header and Activity say "Bounds reached".
def test_the_resumed_run_has_its_strip_with_both_runs_entries(tmp_path):
    root = tmp_path / "runs"
    pair(root)
    strip = cv.loop_strip(root / LATER)
    assert strip is not None and strip["blueprint"] == "long-horizon" and strip["continues"] == [ORIGIN]
    by = {s["id"]: s for s in strip["states"]}
    # The origin's entries (its start state once, then each decision's), and this run's.
    assert by["increment"]["visits"] == 2 + 1 and by["increment"]["earlier"] == 2
    assert by["verify"]["visits"] == 1 + 2 and by["verify"]["earlier"] == 1
    assert by["plan"]["visits"] == 1 and by["plan"]["earlier"] == 1
    assert by["exhausted"]["visits"] == 1 and by["exhausted"]["earlier"] == 0
    assert strip["outcome"]["words"] == "Bounds reached"
    # The Context section and the header know the loop too.
    assert cv.view(root / LATER)["run"]["workflow_name"] == cv.loop_of(root / LATER)["workflow_name"] != ""
    assert cv.loop_of(root / LATER)["outcome"]["words"] == "Bounds reached"
    # The header's round is the loop's round over both runs, as the strip's: the origin was in
    # its second round of increment, and the resume entered it once more.
    assert cv.loop_of(root / LATER)["round"] == strip["round"] == [3, 8]
    lv = cv.with_names(reader.live_view(root / LATER), root / LATER)
    assert any(o.get("words", "").startswith("Bounds reached:") for o in lv["timeline"])


ROW = """
  const sel = '[data-part=side-row][href="#run/' + ID + '"]';
  return {waiting: !!document.querySelector('#jobs [data-part=waiting] a.conv[data-id="' + ID + '"]'), row: (document.querySelector(sel) || {}).innerText || '',
    head: (document.querySelector('[data-part=run-headline]') || {}).innerText || '',
    resume: !!document.querySelector('[data-part=resume-run]'),
    summary: (document.querySelector('[data-part=run-summary]') || {}).innerText || ''};
"""


# In Chrome: the paused run says "Continued in a later run" and offers no
# Resume; the later run, its graph chip and its run-list row say "Bounds reached" with
# the earlier entries counted.
# Serves its own UI server on a free port; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_paused_then_resumed_and_bounds_reached(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "pr" / "runs"
    pair(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "pr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        for rid in (ORIGIN, LATER):
            page.js(f"location.hash = '#run/{rid}'; await until(() => document.querySelector('[data-part=run-headline]')"
                    f" && document.querySelector('[data-part=side-row][href=\"#run/{rid}\"]'), 20000);"
                    " await new Promise(r => setTimeout(r, 500)); return 1")
            got[rid] = page.js(f"const ID = '{rid}';" + ROW)
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.shot(SHOTS / f"resumed-loop-{rid}-{size}-standin.png")
        page.js(f"location.hash = '#run/{LATER}/graph';"
                " await until(() => document.querySelector('#panel-graph [data-part=graph-loop-strip]'), 20000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        strip = page.js("const b = document.querySelector('#panel-graph [data-part=graph-loop-strip]');"
                        " return {chip: document.querySelector('#panel-graph .g-chip').innerText,"
                        " side: [document.querySelector('[data-part=side-row][href=\"#run/" + LATER + "\"]').innerText,"
                        " document.querySelector('[data-part=side-row][href=\"#run/" + LATER + "\"]').dataset.state],"
                        " title: b.querySelector('.g-ltitle').innerText,"
                        " earlier: [...b.querySelectorAll('.g-learlier')].map(x => [x.closest('.g-lstate').dataset.state, x.innerText])}")
        if SHOTS.name:
            page.js("document.querySelector('#panel-graph [data-part=graph-loop-strip]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / f"resumed-loop-strip-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    origin, later = got[ORIGIN], got[LATER]
    assert origin["head"] == "Continued in a later run", origin
    assert not origin["waiting"] and "Continued in a later run" in origin["row"], origin
    assert not origin["resume"], origin
    assert later["head"].endswith("Bounds reached") and "Changes needed" not in later["summary"], later
    assert "Bounds reached: Stopped by a bound with AC5 not verified" in later["summary"], later
    assert "with run lh-ori before it" in strip["title"], strip
    # The graph's status chip and the run list say it in the loop's words too.
    assert strip["chip"].strip() == "Bounds reached" and "Changes needed" not in strip["side"][0], strip
    assert "Bounds reached" in strip["side"][0] and strip["side"][1] == "warn", strip
    assert dict(strip["earlier"]) == {"plan": "(1 before)", "check_plan": "(1 before)",
                                      "increment": "(2 before)", "verify": "(1 before)",
                                      "checkpoint": "(1 before)"}, strip


# A paused loop's summary lists no candidates: a failed increment build is not the
# loop's verdict.
def test_a_paused_loop_is_not_summed_up_by_its_builds(tmp_path):
    root = tmp_path / "runs"
    pair(root)
    af.write(root / "run-x", af.run_start(), events.LoopStarted(
        ticket_id="T-1", blueprint="long-horizon", spec_sha256="e" * 64, scope_sha256="a" * 64, state_version=1),
        af.round_start(1), af.build(tests_passed=False, failing_tests=["t.py::test_a"]),
        af.outcome("paused_by_owner"), af.run_end())
    assert reader.live_view(root / "run-x")["summary"]["candidates"] == []
