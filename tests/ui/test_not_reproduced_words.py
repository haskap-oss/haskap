# tests/ui/test_not_reproduced_words.py
# Purpose: Checks that Fix a bug's negative end reads "Not reproduced" in
#   every place the run is described.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The graph's end card, the run header, Activity, the outcome line, the run summary and
# Troubleshooting agree; the outcome kind stays negative_result, and another workflow's
# negative end still reads "Valid negative result".
# The records are simulated, written by the harness's own writers with the outcome words
# the engine writes; no agent ran.

from __future__ import annotations

import itertools
import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import context_view as cv
from harness.ui import loop_graph, reader
from harness.workflow import blueprints as bp
from harness.workflow import definition as wf
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("not-reproduced-words")
PATH = ["inspect", "reproduce", "run_reproduction", "check_reproduction", "reproduce",
        "run_reproduction", "check_reproduction", "not_reproduced"]


# Writes a run of blueprint `bid` that ended on its negative end, with the outcome line
# the engine writes for it (Engine._outcome_word).
# Returns: the run folder.
# Side effects: creates root/run_id with its workflow and audit records.
def ended(root: Path, bid: str = "diagnose-repair", run_id: str = "run-dr0") -> Path:
    from harness.loop import engine as le

    rd = root / run_id
    rd.mkdir(parents=True)
    d = gw.team(helpers={})
    spec = bp.blueprint(bid).loop.model_dump(mode="json", by_alias=True)
    d["stack"] = {"components": [bid], "plan_sha256": "",
                  "plan": {"phases": [{"blueprint": bid, "loop": spec}]}}
    sha = wf.save(rd, d)
    e = le.Engine.__new__(le.Engine)
    e.phase = type("P", (), {"blueprint": bid})()
    e.doc = {}          # no loop state yet: the workflow's own outcome word
    head = e._outcome_word("negative_result")
    path = PATH if bid == "diagnose-repair" else [*spec["states"]][:2]
    recs = [af.run_start(workflow_sha256=sha),
            events.LoopStarted(ticket_id="T-1", blueprint=bid, spec_sha256="e" * 64,
                               scope_sha256="a" * 64, state_version=1)]
    for a, b in itertools.pairwise(path):
        recs.append(events.LoopDecision(ticket_id="T-1", blueprint=bid, iteration=1, from_state=a,
                                        to_state=b, guard="else", reason="", state_version=2))
    recs += [events.LoopOutcome(ticket_id="T-1", blueprint=bid, kind="negative_result",
                                status="report_ready",
                                detail=f"{head}: no reproduction failed on the original version in 2 "
                                       "attempt(s); no repair was made.",
                                iterations=0, state_version=9),
             af.outcome("report_ready"), af.run_end()]
    return af.write(rd, *recs)


# Collects the outcome words the header, the context view, Activity, the run summary and
# Troubleshooting show for the run in `rd`.
def _said(rd: Path) -> dict[str, str]:
    from harness.ui import run_troubleshooting as troubleshooting

    lv = cv.with_names(reader.live_view(rd), rd)
    return {
        "header": cv.loop_of(rd)["outcome"]["words"],
        "context": cv.view(rd)["run"]["outcome"]["words"],
        "activity": next(o["words"] for o in lv["timeline"] if o.get("loop_event") == "loop_outcome"),
        "summary": lv["summary"]["loop"],
        "troubleshooting": troubleshooting.build_run(rd)["summary"]["status_label"],
    }


# A Fix a bug run that ended unreproduced reads "Not reproduced" everywhere,
# without a doubled prefix and never "Valid negative result".
def test_the_run_says_not_reproduced_in_every_place(tmp_path):
    rd = ended(tmp_path / "runs")
    said = _said(rd)
    assert said["header"] == said["context"] == "Not reproduced", said
    assert said["activity"].startswith("Not reproduced: no reproduction failed"), said["activity"]
    assert "Not reproduced: Not reproduced" not in said["activity"]
    assert "Not reproduced" in said["summary"] and said["troubleshooting"] == "Not reproduced"
    for where, text in said.items():
        assert "alid negative result" not in text, (where, text)


# The workflow graph's not_reproduced end card and the run's state label both read "Not
# reproduced", and check_reproduction's moves name it.
def test_the_graph_s_end_card_and_the_run_s_state_label_agree(tmp_path):
    g = loop_graph.structure(bp.blueprint("diagnose-repair"))
    assert ("not_reproduced", "end") in {(s[0], s[1]) for s in g["states"]}
    from tests.planning.test_blueprints import CONFIG
    from tests.support import team_world as tw

    frag = loop_graph.fragment("diagnose-repair", tw.config(), CONFIG)
    [card] = [n for n in frag["nodes"] if n["id"] == "state:diagnose-repair:not_reproduced"]
    assert card["label"] == "Not reproduced" and card["outcome"] == "negative_result", card
    moves = next(n for n in frag["nodes"] if n["id"] == "state:diagnose-repair:check_reproduction")
    assert "→ not reproduced" in moves["detail"], moves["detail"]
    rd = ended(tmp_path / "runs")
    spec = cv._plan_spec(rd, "diagnose-repair")
    assert cv.state_labels(spec, "diagnose-repair")["not_reproduced"] == "Not reproduced"


# A Computational research negative end still reads "Valid negative result".
def test_another_workflows_negative_result_keeps_its_words(tmp_path):
    rd = ended(tmp_path / "runs", "computational-research", "run-cr0")
    said = _said(rd)
    assert said["header"] == said["context"] == "Valid negative result", said
    assert said["activity"].startswith("Valid negative result: no reproduction failed"), said
    assert bp.outcome_title("computational-research", "negative_result", "-") == "-"


# In Chrome, the run header and Activity of the ended run read "Not reproduced", never
# "Valid negative result".
# Starts a signed-in UI server on a free port; stops it afterwards; screenshot when
# HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_page_header_says_not_reproduced(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "dr" / "runs"
    ended(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "dr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/#run/run-dr0/activity", session=signin.owner_session(base))
        page.js("await until(() => document.querySelector('[data-part=run-summary]'), 20000);"
                " await new Promise(r => setTimeout(r, 1500)); return 1")
        head = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        activity = page.js("return document.getElementById('panel-activity') ?"
                           " document.getElementById('panel-activity').innerText : document.body.innerText")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"not-reproduced-run-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert "Not reproduced" in head and "alid negative result" not in head, head
    assert "Not reproduced: no reproduction failed" in activity, activity[:2000]
