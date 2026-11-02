# tests/loops/test_loop_research.py
# Purpose: Checks evidence-based research in the loop engine.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Questions are decomposed, helpers investigate them in parallel, each claim's
# citation is checked against the text its agent was shown (the research records
# and the tool trace), an evaluator judges support, a contradicted question gets a
# bounded gap round and is then reported unresolved with the sources tried, and
# the report cites only verified claims. A fabricated quote is rejected. A run
# killed during the fan-out takes up the helper call that had finished and asks
# only the one that had not. Uses stand-in agents and a synthetic research record;
# no network.

from __future__ import annotations

import asyncio
import json

import pytest

from harness.loop import state
from tests.support import loop_world as lw

LOOP = """
start: decompose
states:
  decompose: {action: call, agent: lead, schema: QuestionsOut, next: [{else: investigate}]}
  investigate: {action: fanout, agent: helper, schema: ResearchFindingsOut, over: open_questions, iteration: true, next: [{else: cite}]}
  cite: {action: check, check: citations, next: [{else: support}]}
  support: {action: evaluate, agent: judge, schema: SupportOut, next: [{else: gaps}]}
  gaps:
    action: check
    check: support_consistency
    next:
      - {if: "gaps_remain & progress_made & bounds_left", to: regap}
      - {else: synthesize}
  regap: {action: fanout, agent: helper, schema: ResearchFindingsOut, over: gap_questions, iteration: true, next: [{else: cite}]}
  synthesize: {action: call, agent: lead, schema: ReportOut, session: continue, next: [{else: report_check}]}
  report_check:
    action: check
    check: report_claims
    next:
      - {if: verified, to: write}
      - {if: repairs_left, to: synthesize}
      - {else: exhausted}
  write: {action: report, next: [{else: done}]}
  done: {action: end, outcome: completed}
  exhausted: {action: end, outcome: resources_exhausted}
success: [all_required_verified, verified]
"""
ROLES = [{"key": "lead", "profile": "lead-researcher", "role": "rnd_compare"},
         {"key": "helper", "profile": "research-helper", "role": "helper"},
         {"key": "judge", "profile": "evaluator", "role": "evaluator"}]

PAGES = {
    "src-a1": "The 2025 survey found median latency fell to 41 ms after the cache change.",
    "src-b1": "Throughput rose by about 12% in the same release.",
    "src-b2": "Our own benchmark shows throughput fell 3% in that release.",
}


# Writes a synthetic research.jsonl (one source per PAGES entry) and spans.jsonl
# (the fetch_url observations showing each page's text) into `run_dir`.
def _records(run_dir):
    run_dir.mkdir(parents=True, exist_ok=True)
    with open(run_dir / "research.jsonl", "w") as fh:
        fh.writelines(json.dumps({"kind": "source", "id": sid, "agent": "helper",
                                 "final_url": f"http://site.test/{sid}"}) + "\n" for sid in PAGES)
    with open(run_dir / "spans.jsonl", "w") as fh:
        fh.writelines(json.dumps({"tool": "fetch_url", "observation": f"[{sid}] {text}"}) + "\n" for sid, text in PAGES.items())


# Stand-in helper answer: two Q1 claims (one quoting text the page lacks) or two
# conflicting Q2 claims.
def _helper(req):
    q = "Q1" if "Question Q1" in req.message else "Q2"
    if q == "Q1":
        return {"report": "found", "claims": [
            {"question_id": "Q1", "claim": "latency fell to 41 ms", "source_id": "src-a1",
             "quote": "median latency fell to 41 ms"},
            {"question_id": "Q1", "claim": "latency halved", "source_id": "src-a1",
             "quote": "latency was halved"}]}                 # not in the page: fabricated
    return {"report": "mixed", "claims": [
        {"question_id": "Q2", "claim": "throughput rose 12%", "source_id": "src-b1",
         "quote": "Throughput rose by about 12%"},
        {"question_id": "Q2", "claim": "throughput fell 3%", "source_id": "src-b2",
         "quote": "throughput fell 3%"}]}


# Stand-in support judge: reads the claim ids from the request and answers fixed
# verdicts (Q2-2 and Q2-4 contradicted), "not_addressed" for any other id.
def _support(req):
    out = []
    for line in req.message.splitlines():
        line = line.strip().strip(",")
        if line.startswith('"id": "Q'):
            cid = line.split('"')[3]
            out.append(cid)
    verdicts = {"Q1-1": "supports", "Q2-1": "supports", "Q2-2": "contradicts",
                "Q2-3": "supports", "Q2-4": "contradicts"}
    return {"claims": [{"claim_id": c, "verdict": verdicts.get(c, "not_addressed")} for c in out]}


# Returns stand-in agents with scripted decompose, investigate, regap, support and
# synthesize answers; keyword arguments replace answers per state.
def _agents(repo, **over):
    calls = {"decompose": [{"questions": [
                {"id": "Q1", "question": "What happened to latency?", "done_when": "a cited number"},
                {"id": "Q2", "question": "What happened to throughput?", "done_when": "a cited number"}]}],
             "investigate": [_helper], "regap": [_helper], "support": [_support],
             "synthesize": [{"sections": [
                 {"title": "Latency", "text": "Median latency fell to 41 ms.", "claim_ids": ["Q1-1"],
                  "kind": "finding"},
                 {"title": "Throughput", "text": "Sources disagree.", "claim_ids": [],
                  "kind": "uncertainty"}]}]}
    calls.update(over)
    return lw.Standin(repo, calls=calls)


# Checks a full research loop: the fabricated quote is a finding, Q1 is verified
# by the evaluator, Q2 is reported unresolved with its sources after one gap round,
# the report cites only the verified claim, and citations are verified by
# haskap:records.
def test_research_verifies_citations_reports_a_contested_question_and_rejects_a_fabricated_quote(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    _records(tmp_path / "runs" / "run-loop1")
    agents = _agents(repo)
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES, blueprint="evidence-research",
                                                       bounds={"iterations": 2}),
                                       ticket_=lw.ticket(criteria=())))
    findings = lw.lines(log, "ledger_finding")
    assert any("latency was halved" in f["detail"] for f in findings)   # fabricated quote rejected
    doc = state.latest(log.dir)
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    assert items["Q1"]["status"] == "verified"
    assert items["Q1"]["verified"]["by"].startswith("evaluator:judge@")
    assert items["Q2"]["status"] == "unresolved_reported"
    assert set(items["Q2"]["unresolved"]["refs"]) >= {"src-b1", "src-b2"}
    # One bounded gap round for the contested question, then the report.
    regaps = [m for m in agents.made if m == ("call", "regap")]
    assert len(regaps) == 1
    report = json.loads((log.dir / "loop" / "report.json").read_text())
    q1 = next(s for s in report["questions"] if s["question"] == "Q1")
    assert [c["claim"] for c in q1["claims"]] == ["latency fell to 41 ms"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed" and out.status == "awaiting_review"
    # The report says the outcome and each question's status in words, never the engine's names.
    md = (log.dir / "loop" / "report.md").read_text()
    assert "\nOutcome: Completed. " in md and "Status: Verified" in md, md[:600]
    assert "Status: Unresolved: reported as open" in md and "unresolved_reported" not in md, md[:600]
    assert {e["requirement_id"]: e["by"] for e in lw.lines(log, "ledger_verified")
            if e["status"] == "verified"}["P-citations"] == "haskap:records"


# Checks that a report section citing an unverified claim is sent back once with a
# finding naming the section, and the corrected report completes the loop.
def test_a_report_section_without_verified_claims_is_sent_back(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    _records(tmp_path / "runs" / "run-loop1")
    agents = _agents(repo, synthesize=[
        {"sections": [{"title": "Latency", "text": "It halved.", "claim_ids": ["Q1-2"], "kind": "finding"}]},
        {"sections": [{"title": "Latency", "text": "41 ms.", "claim_ids": ["Q1-1"], "kind": "finding"}]}])
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES, blueprint="evidence-research",
                                                       bounds={"iterations": 2}),
                                       ticket_=lw.ticket(criteria=())))
    assert sum(1 for m in agents.made if m == ("call", "synthesize")) == 2
    assert any("Report sections without verified claims: Latency" in f["detail"]
               for f in lw.lines(log, "ledger_finding"))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Raised by a stand-in helper to simulate the process dying; a BaseException, so
# handlers of Exception do not catch it.
class _Killed(BaseException):
    pass


# Checks that after a kill during the fan-out, the resume does not ask Q1's
# finished helper call again, asks Q2's, does not decompose again, and completes.
def test_a_finished_helper_call_is_taken_up_after_a_kill(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    _records(tmp_path / "runs" / "run-k1")
    _records(tmp_path / "runs" / "run-k2")
    asked = []

    # Stand-in helper that raises _Killed on the second request overall, the first one
    # for question index 1.
    def dying(req):
        asked.append(req.index)
        if req.index == 1 and len(asked) == 2:
            raise _Killed()
        return _helper(req)

    agents = _agents(repo, investigate=[dying])
    ph = lw.phase(LOOP, roles=ROLES, blueprint="evidence-research",
                  bounds={"iterations": 2, "concurrency": 1})
    with pytest.raises(_Killed):
        asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                ticket_=lw.ticket(criteria=()), run_id="run-k1"))
    before = agents.requests
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents, phase_=ph,
                                       ticket_=lw.ticket(criteria=()), run_id="run-k2",
                                       resumed_from="run-k1"))
    # Q1's helper call finished before the kill: not asked again. Q2's is.
    assert asked[:3] == [0, 1, 1]
    assert ("call", "decompose") not in agents.made[agents.made.index(("call", "investigate")) + 1:]
    assert agents.requests > before
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
