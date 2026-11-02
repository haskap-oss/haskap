# tests/journeys/test_research_report_journey.py
# Purpose: Runs a [prepare] investigation as real runs on local stand-ins and checks
#   that a placeholder research answer never becomes a report while a repaired answer
#   does.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The [prepare] stack is started from the page and runs in the real sandboxed
# `harness run`, with research on Claude Haiku through the pinned Claude Code
# signed in to a stand-in Claude account (tests/support/research_report_journey.py).
# Only research's answers are scripted. First case: research answers with no
# approaches and a note calling itself a placeholder, and again after Haskap
# sends it back once; the run ends "An agent could not finish" with the reason
# on the page, never report_ready, and post-run integrity does not call it a
# report. Second case: sent back once, research reads notes/cli.py with Haskap's
# file viewer and answers with approaches; the run ends report_ready, the report
# holds them, and post-run integrity passes.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, sandbox
from tests.support import research_report_journey as rj
from tests.support.claude_standin import needs_claude_code

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude_code(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir, name: str) -> list[dict]:
    return [e for e in (json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()
                        if x.strip()) if e.get("event") == name]


# Returns: The research (rnd_compare) requests the Claude Code stand-in received.
def _research_seen(w) -> list[dict]:
    return [r for r in w.seen(route="claude-code") if r["role"] == "rnd_compare"]


# A placeholder answer given twice is sent back once, then the run fails as agent_failed
# at compare with two placeholder findings, the page says why, and no report exists.
def test_the_rehearsal_s_placeholder_twice_ends_as_an_agent_that_could_not_finish(tmp_path):
    from harness.ui import reader

    out = rj.rehearsal(tmp_path / "j", repairs=False)
    w, run_dir = out["world"], out["run_dir"]
    try:
        seen = _research_seen(w)
        assert len(seen) == 2, "sent back once, not again"
        assert rj.CHECKED in seen[1]["text"] and rj.CHECKED not in seen[0]["text"]
        assert all({"file_editor", "inspect_archive"} <= set(r["tools"]) for r in seen)
        [call] = _events(run_dir, "plan_call")
        assert call["role"] == "rnd_compare" and call["provider"] == "claude-code"
        assert call["model"] == "anthropic/claude-haiku-5-5"
        assert _events(run_dir, "ticket_outcome") == [] and not (run_dir / "report.md").exists()
        [failed] = _events(run_dir, "run_failed")
        assert failed["outcome"] == "agent_failed" and failed["stage"] == "compare"
        assert [f["detector"] for f in _events(run_dir, "ledger_finding")] == ["placeholder"] * 2
        assert len(_events(run_dir, "repair_requested")) == 1
        assert [s["cause"] for s in _events(run_dir, "stall_diagnosed")] == ["model_output"]
        live = reader.live_view(run_dir)
        d = live["outcome"]
        assert d["status"] == "agent_failed" and live["state"] == "failed", d
        assert "returned no approaches" in d["detail"] and "sent it back once" in d["detail"]
        # Post-run integrity: the wiring is sound; nothing is called a report.
        [result] = _events(run_dir, "postrun_result")
        assert result["state"] == "passed", result
    finally:
        w.close()


# After being sent back once, research reads notes/cli.py with the file viewer and
# answers two approaches, and the run ends report_ready with them in report.md.
def test_the_repaired_answer_reads_the_repository_and_ends_report_ready(tmp_path):
    out = rj.rehearsal(tmp_path / "j", repairs=True)
    w, run_dir = out["world"], out["run_dir"]
    try:
        seen = _research_seen(w)
        assert len(seen) == 3
        # The file viewer's result in the conversation is notes/cli.py's text.
        assert any("def store() -> Path" in o for o in seen[-1]["outputs"]), seen[-1]["outputs"]
        [outcome] = _events(run_dir, "ticket_outcome")
        assert outcome["status"] == "awaiting_review"
        [found] = _events(run_dir, "approaches")
        assert [a["id"] for a in found["approaches"]] == ["A1", "A2"]
        report = (run_dir / "report.md").read_text()
        assert "### A1" in report and "notes/cli.py" in report
        assert len(_events(run_dir, "repair_requested")) == 1
        assert _events(run_dir, "stall_diagnosed") == [] and _events(run_dir, "run_failed") == []
        [result] = _events(run_dir, "postrun_result")
        assert result["state"] == "passed", result
    finally:
        w.close()
