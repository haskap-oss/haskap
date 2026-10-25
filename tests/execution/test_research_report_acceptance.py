# tests/execution/test_research_report_acceptance.py
# Purpose: Checks that research's answer on the investigate path counts as a report only when it
#   is one: placeholder or empty answers are sent back once, then fail the run.
# Used by: pytest (scripts/run_tests.py collects it).
# Covers the check itself (harness.decide.research_acceptance), the investigation's ending on a
# premise found not to hold, and the post-run report-without-findings invariant. The same
# check on the real routes (the pinned Claude Code on the Claude subscription and the GLM
# Coding Plan) is in tests/subscriptions/test_research_reads_repository.py. Synthetic answers
# only.

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import ApproachOut, CompareOut
from harness.decide import integrity, postrun
from harness.decide import research_acceptance as ra
from harness.models import Ticket
from harness.record.audit import AuditLog

PLACEHOLDER = ("Not yet investigated; placeholder call before reading the repository. This "
               "call is superseded by a later call with the real findings.")
REAL = [ApproachOut(id="A1", overview="Scan the JSON Lines store in notes/cli.py line by line.",
                    tradeoffs="No index to keep; O(n) per search."),
        ApproachOut(id="A2", overview="Keep a word index beside the store.",
                    tradeoffs="Fast lookups; a second file to keep in step.")]


# An investigate ticket asking for a report on how `notes search` should work, with one
# acceptance criterion.
def _ticket() -> Ticket:
    return Ticket(id="T-R", problem="notes/cli.py is a skeleton. Read the repository and "
                                    "propose how `notes search <word>` should work.",
                  expected_files=["notes/cli.py"],
                  definition_of_done="A short research report.",
                  acceptance_criteria=("The report names at least two approaches.",))


# A call as the check reads it: the agent Haskap built (its tools) and, when `offered` is
# given, the tools the runtime recorded offering the model.
def _call(tools=(ra.EDITOR_TOOL, "HaskapArchiveTool", "FinishTool"), offered=None):
    agent = SimpleNamespace(tools=[SimpleNamespace(name=t) for t in tools])
    return SimpleNamespace(agent=agent, runtime={"tools_offered": list(offered)}
                           if offered is not None else {})


# The audit entries whose event is `name`.
def _events(audit: AuditLog, name: str) -> list[dict]:
    return [e for e in audit.entries() if e.get("event") == name]


# ------------------------------------------------------------------ the check

# A placeholder answer with no approaches is sent back once, naming what is missing; a
# second unmet answer is not sent back, and a blocking finding and one repair are recorded.
def test_the_rehearsal_answer_is_sent_back_once_with_what_is_missing(tmp_path):
    audit = AuditLog(tmp_path, "run-x")
    check = ra.ReportCheck.for_ticket(_ticket(), audit)
    lazy = CompareOut(approaches=[], note=PLACEHOLDER)
    said = check(lazy, _call())
    assert said and "HASKAP CHECKED YOUR ANSWER" in said
    assert "it returned no approaches" in said
    assert "placeholder" in said and "superseded by a later call" in said
    assert "no later call replaces it" in said
    # Once: a second unmet answer in the same call is not sent back again.
    assert check(lazy, _call()) is None
    [finding] = _events(audit, "ledger_finding")
    assert finding["detector"] == "placeholder" and finding["requirement_ids"] == ["AC1"]
    assert finding["blocking"] and finding["agent"] == "research"
    [repair] = _events(audit, "repair_requested")
    assert repair["finding_ids"] == [finding["finding_id"]] and repair["attempt"] == 1


# An answer still empty after the send-back raises ResearchNotFinished (agent_failed, stage
# compare) with a short message, and a model_output stall is recorded.
def test_still_empty_after_the_send_back_is_an_agent_that_could_not_finish(tmp_path):
    audit = AuditLog(tmp_path, "run-x")
    check = ra.ReportCheck.for_ticket(_ticket(), audit)
    lazy = CompareOut(approaches=[], note=PLACEHOLDER)
    check(lazy, _call())
    with pytest.raises(ra.ResearchNotFinished) as err:
        check.settle(lazy, _call())
    assert err.value.outcome == "agent_failed" and err.value.stage == "compare"
    words = str(err.value)
    assert "even after Haskap sent it back once" in words and "returned no approaches" in words
    assert "No report was written" in words and len(words) <= 500
    [stall] = _events(audit, "stall_diagnosed")
    assert stall["cause"] == "model_output"
    assert all(s.startswith("after the send-back, still: ") for s in stall["signals"])


# A research call with no file tool is a Haskap defect: it is never sent back, settles as an
# error with cause tool_defect, and records a tool_defect stall.
def test_a_role_with_no_file_tool_is_a_haskap_defect_and_is_never_sent_back(tmp_path):
    audit = AuditLog(tmp_path, "run-x")
    check = ra.ReportCheck.for_ticket(_ticket(), audit)
    lazy = CompareOut(approaches=[], note=PLACEHOLDER)
    # Haskap gave it only the answer tool (a tool-less research role).
    assert check(lazy, _call(tools=("FinishTool",))) is None, "a defect is not the model's to repair"
    with pytest.raises(ra.ResearchNotFinished) as err:
        check.settle(lazy, _call(tools=("FinishTool",)))
    assert err.value.outcome == "error" and err.value.cause == "tool_defect"
    assert str(err.value).startswith("Haskap defect:")
    assert _events(audit, "repair_requested") == []
    [stall] = _events(audit, "stall_diagnosed")
    assert stall["cause"] == "tool_defect" and "Haskap defect" in stall["signals"][0]


# A file tool Haskap built but the runtime offered only as StructuredOutput is a defect too;
# offered under its MCP name (mcp__haskap__file_editor) it settles cleanly.
def test_a_file_tool_its_runtime_never_offered_is_a_defect_too(tmp_path):
    check = ra.ReportCheck.for_ticket(_ticket(), AuditLog(tmp_path, "run-x"))
    good = CompareOut(approaches=REAL)
    assert check(good, _call(offered=["StructuredOutput"])) is None
    with pytest.raises(ra.ResearchNotFinished) as err:
        check.settle(good, _call(offered=["StructuredOutput"]))
    assert err.value.cause == "tool_defect" and "StructuredOutput" in str(err.value)
    # Offered under its MCP name: fine.
    fine = ra.ReportCheck.for_ticket(_ticket(), AuditLog(tmp_path, "run-y"))
    fine.settle(good, _call(offered=["mcp__haskap__file_editor", "StructuredOutput"]))


# A finished answer is accepted with nothing recorded, even when its text mentions stubs,
# placeholders and "not yet investigated" about the code.
def test_a_finished_answer_is_accepted_and_code_about_stubs_is_not_a_placeholder(tmp_path):
    audit = AuditLog(tmp_path, "run-x")
    check = ra.ReportCheck.for_ticket(_ticket(), audit)
    stubby = CompareOut(approaches=[*REAL, ApproachOut(
        id="A3", overview="Stub the store in tests and replace the placeholder help text.",
        tradeoffs="Fast tests.", risks="Locking is not yet investigated; a later call to "
                                       "save may race the next call to search.")])
    assert check(stubby, _call()) is None
    check.settle(stubby, _call())
    assert audit.entries() == []


# Approaches with a note calling the answer superseded are sent back for the note alone.
def test_approaches_with_a_note_saying_the_answer_is_superseded_are_sent_back(tmp_path):
    check = ra.ReportCheck.for_ticket(_ticket(), AuditLog(tmp_path, "run-x"))
    said = check(CompareOut(approaches=REAL, note="A stub answer; superseded by the next call."),
                 _call())
    assert said and "it returned no approaches" not in said
    assert "superseded by a later call" in said


# A premise shown not to hold, with a reason, is accepted and settles as PremiseNotHeld; a
# ticket_invalid answer without a reason is still unmet.
def test_a_premise_that_does_not_hold_is_an_answer_not_a_send_back(tmp_path):
    check = ra.ReportCheck.for_ticket(_ticket(), AuditLog(tmp_path, "run-x"))
    found = CompareOut(approaches=[], ticket_invalid=True,
                       invalid_reason="notes/cli.py already implements search (line 12).")
    assert check(found, _call()) is None
    with pytest.raises(ra.PremiseNotHeld) as err:
        check.settle(found, _call())
    assert "line 12" in err.value.reason
    # Without evidence it is not one.
    assert ra.unmet(CompareOut(approaches=[], ticket_invalid=True))


# A git repository with a skeleton notes/cli.py committed on main.
def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "notes").mkdir(parents=True)
    (repo / "notes" / "cli.py").write_text("def main():\n    pass\n")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo


# An investigation whose research raises PremiseNotHeld ends ticket_invalid, records the
# rejection, skips build and review, and writes no investigation report.
def test_an_investigation_whose_research_finds_the_premise_false_ends_ticket_invalid(
        tmp_path, config):
    from harness import pipeline

    repo = _repo(tmp_path)
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})
    audit = AuditLog(tmp_path / "runs", "run-p")

    # Stand-in research that finds the premise false.
    async def research():
        raise ra.PremiseNotHeld("notes/cli.py already implements search.")

    out = asyncio.run(pipeline.run_investigation(ticket=_ticket(), config=cfg, stages=None,
                                                 audit=audit, research=research))
    assert out.status == "ticket_invalid"
    [rej] = _events(audit, "ticket_rejected")
    assert "already implements search" in rej["detail"]
    assert {e["stage"] for e in _events(audit, "stage_skipped")} >= {"build", "review"}
    assert _events(audit, "investigation_report") == []


# ------------------------------------------------------------------ post-run integrity

# Synthetic audit entries of an investigation that ended with a report and skipped build.
# Inputs: `approaches` recorded for T-1; `status` of the ticket outcome.
def _rehearsal_audit(approaches: list, *, status: str = "report_ready") -> list[dict]:
    t = "T-1"
    return [{"event": "ticket_validated", "ticket_id": t},
            {"event": "approaches", "ticket_id": t, "approaches": approaches, "offered": []},
            {"event": "stage_skipped", "ticket_id": t, "stage": "build"},
            {"event": "investigation_report", "ticket_id": t, "path": "report.md", "stages": []},
            {"event": "ticket_outcome", "ticket_id": t, "status": status, "rounds_used": 0}]


# check_investigation_report flags a report_ready run with no approaches as a failed
# report-without-findings; approaches, a specialist result or no outcome clear it.
def test_post_run_integrity_does_not_call_an_empty_report_ready_run_ok():
    [v] = postrun.check_investigation_report(_rehearsal_audit([]))
    assert v.invariant == "report-without-findings" and "T-1" in v.detail
    assert integrity.classify([{"invariant": v.invariant, "detail": v.detail}])["state"] \
        == integrity.FAILED
    found = [{"id": "A1", "summary": "s", "tradeoffs": "t", "risks": ""}]
    assert postrun.check_investigation_report(_rehearsal_audit(found)) == []
    # A specialist's result is a finding of its own.
    with_check = [*_rehearsal_audit([]), {"event": "specialist_checked", "ticket_id": "T-1"}]
    assert postrun.check_investigation_report(with_check) == []
    # Not ended as a report: nothing claimed, nothing to refuse.
    assert postrun.check_investigation_report(
        [e for e in _rehearsal_audit([]) if e["event"] != "ticket_outcome"]) == []


# postrun.verify, as a run's end calls it, flags report-without-findings for an empty report
# and not when approaches were found.
def test_the_whole_post_run_validation_holds_the_invariant():
    from harness.config import load_config

    cfg = load_config(Path(__file__).resolve().parents[2] / "config" / "pipeline.yaml")
    spend = {"usd": 0.0, "tokens": 0, "usd_by_stage": {}, "usd_by_role": {}, "usd_by_builder": {}}
    names = {v.invariant for v in postrun.verify(config=cfg, spend=spend, spans=[],
                                                 audit=_rehearsal_audit([]))}
    assert "report-without-findings" in names
    found = [{"id": "A1", "summary": "s", "tradeoffs": "t", "risks": ""}]
    assert "report-without-findings" not in {
        v.invariant for v in postrun.verify(config=cfg, spend=spend, spans=[],
                                            audit=_rehearsal_audit(found))}
