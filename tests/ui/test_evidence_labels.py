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
import time
from pathlib import Path

import pytest

from harness.loop import blocks
from harness.ui import context_view, reader
from tests.support import due_world as dw
from tests.support import signin
from tests.support.browser import CHROME, Page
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


# Returns the (state, words) pairs of the run's ledger_finding Activity rows, with role
# names applied.
def _findings(run_dir: Path) -> list[tuple[str, str]]:
    lv = context_view.with_names(reader.live_view(run_dir), run_dir)
    return [(o["state"], o["words"]) for o in lv["timeline"] if o.get("loop_event") == "ledger_finding"]


# For old and new records: Activity labels a reproduced witness as evidence, a passed
# one as a claim without evidence and the consensus as a failed check; the repair
# request carries the reasoning, not the witness notation.
@pytest.mark.parametrize("legacy", [True, False])
def test_activity_says_a_reproduced_witness_is_evidence(tmp_path, legacy):
    d = dw.review_run(tmp_path / "runs", "run-rv", legacy=legacy)
    (s1, w1), (s2, w2), (s3, w3) = _findings(d)
    assert w1.startswith("Review finding, evidence reproduced: the security reviewer blocked")
    assert "Claim without evidence" not in w1
    # The candidate the witness reproduced on, and whose change it is.
    assert "(candidate B)" in w1 and "re-ran its witness on candidate B and it failed" in w1
    assert "[witness:" not in w1 and "(its witness" not in w1
    assert w2.startswith("Claim without evidence: the architecture reviewer blocked")
    assert "Its witness passed when Haskap re-ran it on candidate B" in w2
    assert w3.startswith("Check failed: Reviewer consensus: 2/2 blocked")
    assert s1 == s2 == s3 == "warning"
    # Sent back: the reasoning, not the judge's witness notation.
    lv = reader.live_view(d)
    [sent] = [o for o in lv["timeline"] if o.get("loop_event") == "repair_requested"]
    assert "core.py keeps two equal values" in sent["words"] and "(its witness" not in sent["words"]


# When the consensus record says the witness passed, the finding is a claim without
# evidence whatever its words say.
def test_the_recorded_witness_result_wins_over_the_words(tmp_path):
    d = dw.review_run(tmp_path / "runs", "run-rv", contradict=True)
    (_s, w1), *_ = _findings(d)
    assert w1.startswith("Claim without evidence: the security reviewer blocked"), w1


# A block that gave no witness is a claim without evidence that names the candidate.
def test_a_block_without_a_witness_lacks_evidence(tmp_path):
    d = dw.review_run(tmp_path / "runs", "run-rv", no_witness=True)
    (_s, w1), *_ = _findings(d)
    assert w1.startswith("Claim without evidence") and "gave no witness" in w1 and "(candidate B)" in w1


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


# In Chrome, Activity shows the evidence, no-evidence and failed-check labels for both
# runs; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_activity_shows_the_evidence_labels(served, tmp_path, size):
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        for rid in ("run-rv-legacy", "run-rv-none"):
            page.js(f"location.hash = '#run/{rid}/activity'; return 1")
            got[rid] = page.js("""await until(() => [...document.querySelectorAll('[data-part=timeline] li.tl')].some(li => li.textContent.includes('Check failed')), 20000);
              const rows = [...document.querySelectorAll('[data-part=timeline] li.tl')].filter(li => /blocked|Check failed/.test(li.textContent) && li.querySelector('.tl-what'));
              rows[0].scrollIntoView({block: 'start'}); window.scrollBy(0, -80);
              return rows.map(li => [li.dataset.st || '', li.querySelector('.tl-what').textContent]);""")
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                page.shot(SHOTS / f"evidence-labels-{rid[4:]}-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    legacy = [t for _st, t in got["run-rv-legacy"]]
    assert any("Review finding, evidence reproduced: the security reviewer blocked" in t for t in legacy), legacy
    assert not any("Claim without evidence: the security reviewer" in t for t in legacy), legacy
    assert any("Claim without evidence: the architecture reviewer blocked" in t for t in legacy), legacy
    assert any("Check failed: Reviewer consensus" in t for t in legacy), legacy
    none = [t for _st, t in got["run-rv-none"]]
    assert any("Claim without evidence: the security reviewer" in t and "gave no witness" in t
               for t in none), none
