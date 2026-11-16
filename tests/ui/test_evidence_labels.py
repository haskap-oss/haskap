# tests/ui/test_evidence_labels.py
# Purpose: Checks the labels of review findings: evidence-backed finding, claim without
#   evidence, or failed check.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A reviewer's block whose witness Haskap re-ran and saw fail is an evidence-backed
# finding, never "Claim without evidence"; a block whose witness passed, or that gave
# none, is a claim without evidence; a failed gate check or required test is a failed
# check. The label is read from the recorded witness results and candidate, for records
# an earlier build wrote too; the loop files new findings under their own detector.
# Records are SIMULATED (tests/support/due_world.py); the loop runs use stand-ins
# (tests/support/loop_world.py).

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from harness.loop import blocks
from tests.support import due_world as dw
from tests.support import signin
from tests.support.shots import shots_folder

SHOTS = shots_folder("evidence-labels")
SIZES = {"desktop": (1440, 1000), "phone": (390, 844)}


# blocks.detector_for maps each block wording to its detector, and blocks.parse strips
# the witness notation from the words.
def test_a_block_s_words_give_its_detector():
    assert blocks.detector_for(dw.REPRODUCED_SAID) == "review_finding"
    assert blocks.detector_for(dw.PASSED_SAID) == "unsupported_claim"
    assert blocks.detector_for(dw.NONE_SAID) == "unsupported_claim"
    assert blocks.detector_for(dw.GATE_SAID) == "check_failed"
    assert blocks.detector_for("Required test failed: t.py::test_a") == "check_failed"
    assert blocks.detector_for("Required test has no result: t.py::test_a") == "unsupported_claim"
    assert blocks.detector_for("names exp/x.py, not in commit abc") == "unsupported_claim"
    p = blocks.parse(dw.REPRODUCED_SAID)
    assert p["role"] == "security_reviewer" and p["witness"] == "reproduced"
    assert "[witness:" not in p["said"] and "(its witness" not in p["said"]


# The engine's ledger files a reproduced block as review_finding, a passed witness as
# unsupported_claim and the gate's consensus as check_failed (stand-in judge).
def test_the_loop_files_a_reproduced_block_as_a_review_finding(tmp_path):
    from tests.loops import test_loop_live_faults as lf
    from tests.support import loop_world as lw

    _out, log, _agents, _judged = lf._ops_judged(
        tmp_path,
        [{"gate_passed": False, "gate_failures": ["reviewer_consensus"],
          "blocking": [dw.REPRODUCED_SAID, dw.PASSED_SAID, dw.GATE_SAID]},
         {"gate_passed": True, "gate_failures": []}],
        [{0: lf.FAST, 1: lf.NOOP}, {0: lf.FIXED, 1: lf.FIXED}])
    found = {f["detail"][:40]: f["detector"] for f in lw.lines(log, "ledger_finding")}
    assert found[dw.REPRODUCED_SAID[:40]] == "review_finding", found
    assert found[dw.PASSED_SAID[:40]] == "unsupported_claim", found
    assert found[dw.GATE_SAID[:40]] == "check_failed", found


# ------------------------------------------------------------------ in Chrome

# A UI server on a free port over two simulated review runs (old-style records, and one
# with no witness).
# Returns: yields the base URL and a signed-in owner session; shuts the server down
# afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "rv" / "runs"
    dw.review_run(root, "run-rv-legacy")
    dw.review_run(root, "run-rv-none", no_witness=True)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "rv" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


