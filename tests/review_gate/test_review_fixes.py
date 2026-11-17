# tests/review_gate/test_review_fixes.py
# Purpose: Checks fixes on the browser (UI server) path: the synthesizer is told which
#   passes cannot approve, cross-port writes are refused, and prune keeps runs awaiting
#   approval. (A hung spec turn and a new spec session's repository went with the UI's
#   spec turns, M13 S5.)
# Used by: pytest (scripts/run_tests.py collects it).
#
# The matching publish-path checks are in tests/github/test_github_publish.py; the
# changed-test and evidence ones in test_test_changes.py and test_evidence_repair.py.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide.gate import resolve_consensus
from harness.models import ReviewVerdict, Role, TestChangeAnalysis, Verdict
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]


# Returns a UI server state on config/pipeline.yaml (optionally in `mode`) with runs
# and tickets under tmp_path.
def _state(tmp_path, mode=None):
    config = load_config(ROOT / "config/pipeline.yaml", mode=mode).model_copy(
        update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")


# --------------------------------------------------------------------------
# Modes: the $6 trial ceiling must follow the run, not the browser's memory
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# A run that ends before its record exists still says so
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The synthesiser is told which passes cannot approve
# --------------------------------------------------------------------------

# Checks that the synthesis prompt names each reviewer whose pass cannot approve
# because of a lost or missing test change, with the test id.
def test_the_synthesiser_is_told_a_pass_cannot_approve(monkeypatch, config, tmp_path):
    from tests.planning.test_synthesis_prompt import _build, _synthesis_prompt

    lost = TestChangeAnalysis(test_id="tests/test_s.py::test_a", protected_before="b",
                              protected_after="a", protection_equivalent=False)
    outcome = resolve_consensus(branch="b", verdicts=[
        ReviewVerdict(role=Role.SECURITY_REVIEWER, verdict=Verdict.PASS, reasoning="r",
                      model="m", family="f", test_changes=(lost,),
                      test_changes_lost=(lost.test_id,)),
        ReviewVerdict(role=Role.ARCHITECTURE_REVIEWER, verdict=Verdict.PASS, reasoning="r",
                      model="m", family="g", test_changes_missing=("tests/test_s.py::test_b",)),
    ])
    import tests.planning.test_synthesis_prompt as tsp
    monkeypatch.setattr(tsp, "_Outcome", lambda: outcome)
    prompt = _synthesis_prompt(monkeypatch, config, tmp_path,
                               _build("diff --git a/x b/x\n", ("x",)))
    assert "security_reviewer's pass cannot approve" in prompt
    assert "tests/test_s.py::test_a" in prompt
    assert "architecture_reviewer's pass cannot approve" in prompt
    assert "tests/test_s.py::test_b" in prompt


# --------------------------------------------------------------------------
# Small boundary slips
# --------------------------------------------------------------------------

# Checks that the UI server refuses (403) a POST whose Origin is another loopback
# port.
def test_a_write_from_another_loopback_port_is_refused(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    srv = server.serve(config=_state(tmp_path).config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "t", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/target", method="POST",
                                     data=b"{}", headers={"Content-Type": "application/json",
                                                          "Origin": f"http://127.0.0.1:{port + 1}"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 403 and "port" in json.loads(exc.value.read())["error"]
    finally:
        srv.shutdown()
        srv.server_close()


# Checks that retention.plan offers only finished runs for pruning and protects runs
# awaiting approval or ready for a pull request.
def test_prune_keeps_runs_that_await_approval_by_default(tmp_path):
    from harness.decide import retention

    for run_id, status in (("run-wait", "awaiting_approval"), ("run-ready", "ready_for_pr"),
                           ("run-done", "escalated_gate")):
        d = tmp_path / run_id
        d.mkdir()
        (d / "archive.json").write_text(json.dumps({"summary": {"status": status}}))
    plan = retention.plan(archive_root=tmp_path, older_than_days=-1)
    assert {c.run_id for c in plan.candidates} == {"run-done"}
    assert {name for name, _ in plan.protected} == {"run-wait", "run-ready"}


