# tests/context/test_project_sources.py
# Purpose: Checks the project context extractors (harness.context.project_sources): each kind of record a run gives, its verification status, supersession, the files never read, unsupported records and run ownership.
# Used by: pytest (scripts/run_tests.py collects it).
# Worlds are synthetic and isolated (tests/support/project_index_world.py): ticket files and
# audit logs under the test's temporary folders. No model, provider, network or git.

from __future__ import annotations

import builtins
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.context import project_sources as ps
from harness.models import EvaluatorSpec
from harness.record import conversation_trash, events
from tests.support import audit_fixture as af
from tests.support import project_index_world as pw


# The items of a list by key.
def _by_key(items) -> dict:
    return {it.key: it for it in items}


# A tickets root and a runs root under tmp_path.
@pytest.fixture
def roots(tmp_path):
    t, r = tmp_path / "tickets", tmp_path / "runs"
    t.mkdir()
    r.mkdir()
    return t, r


# A run gives its outcome, criterion evidence by state, the suite, checks with their
# provenance, measurements with their conditions, the candidate's decision state, reviews,
# gate failures, a coordinator's concern, the builder's account, change requests and research.
def test_run_rows_and_statuses(roots, monkeypatch):
    t, r = roots
    rid = "run-aaaa00000001"
    tk = pw.ticket(t, acs=["a", "b"], evaluator=EvaluatorSpec(
        command="python bench.py", metric="parse_time_s", direction="min", files=("bench.py",)))
    from harness.decide import ticket_doc
    ticket = ticket_doc.parse(Path(tk).read_text())[0]
    prov = {"source": "executed_by_haskap", "check": "tests", "command": "pytest -q",
            "candidate": {"id": "candidate-a", "commit": "c0ffee" * 6, "tree": "beef" * 10},
            "state": "passed", "counts": {"passed": 12}}
    d = pw.run(r, rid, ticket_path=str(tk), evs=[
        events.Plan(tickets=[ticket.model_dump()], ticket_path=str(tk)),
        af.build(), af.verdict(verdict="block", findings=["SQL injection in export"]),
        af.verdict(role="architecture_reviewer", reasoning="Clean."),
        events.CoordinatorConcern(ticket_id="T-1", round=1, branch="b1",
                                  candidate_id="candidate-a", concern="Slow on big files."),
        pw.gate(failures=["review_blocked", "human_approval"]),
        pw.completeness("candidate-a", [
            {"id": "AC1", "text": "a", "status": "covered", "basis": "test",
             "state": "verified_by_check"},
            {"id": "AC2", "text": "b", "status": "failing", "basis": "test"},
            {"id": "AC3", "text": "c", "status": "review_only", "basis": "review"},
            {"id": "AC4", "text": "d", "status": "uncovered", "basis": ""}],
            test_run=prov),
        events.CheckEnded(check="tests", outcome="passed", duration_ms=5, provenance=prov),
        events.CheckEnded(check="acceptance_tests", outcome="passed", duration_ms=5,
                          provenance={**prov, "source": "model_claim"}),
        events.Measurement(ticket_id="T-1", measurement_id="m1", purpose="verification",
                           commit="abc123456789ff", command_id="bench", protected_sha256="p" * 64,
                           seed=7, env_sha256="e" * 64, metrics={"parse_time_s": 0.182},
                           exit_code=0, seconds=1.0, raw_ref="loop/measurements/m1/"),
        events.Measurement(ticket_id="T-1", measurement_id="m2", purpose="candidate",
                           commit="abc", command_id="bench", protected_sha256="p", env_sha256="e",
                           metrics={"parse_time_s": 0.3}, exit_code=0, seconds=1.0, raw_ref="r",
                           exploratory=True),
        pw.outcome("ready_for_pr"), af.run_end()])
    (d / "spans.jsonl").write_text(json.dumps(af.span_row(
        run_id=rid, response=json.dumps({"what_changed": "Rewrote the exporter; all tests pass."})))
        + "\n")
    (d / "revision.jsonl").write_text(json.dumps(
        {"event": "revision_requested", "request_id": "q1", "revision": 2,
         "feedback": "Use tabs instead of commas.", "ts": "2026-10-01T00:00:00+00:00"}) + "\n")
    (d / "research.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"kind": "source", "id": "src-1", "final_url": "https://u:p@docs.example/csv"},
        {"kind": "finding", "question": "Quoting?", "finding": "RFC 4180 quotes with \"\".",
         "source_ids": ["src-1"], "uncertainty": "low", "at": "2026-10-01T00:00:00+00:00"},
        {"kind": "finding", "question": "Speed?", "finding": "Maybe faster with C.",
         "source_ids": [], "uncertainty": "high", "at": "2026-10-01T00:00:00+00:00"},
        {"kind": "finding", "independent": True, "question": "Rev", "finding": "REVIEWER OWN",
         "source_ids": ["src-1"]}]) + "\n")
    items, state = ps.extract_run(d, rid)
    assert state == "ok"
    k = _by_key(items)
    p = f"r:{rid}:"
    assert all(it.conversation_id == rid and it.run_id == rid for it in items)
    assert (k[p + "summary"].kind, k[p + "summary"].status) == ("run_summary", "haskap_verified")
    assert "ready_for_pr" in k[p + "summary"].text
    cmp = {ac: k[f"{p}cmp:candidate-a:{ac}"] for ac in ("AC1", "AC2", "AC3", "AC4")}
    assert (cmp["AC1"].kind, cmp["AC1"].status) == ("test_passed", "haskap_verified")
    assert (cmp["AC2"].kind, cmp["AC2"].status) == ("test_failed", "failed")
    assert (cmp["AC3"].kind, cmp["AC3"].status) == ("known_issue", "reviewer_claim")
    assert (cmp["AC4"].kind, cmp["AC4"].status) == ("known_issue", "unverified")
    assert "command pytest -q" in cmp["AC1"].conditions and "commit c0ffeec0ffee" in cmp["AC1"].conditions
    assert (k[p + "build:1"].kind, k[p + "build:1"].status) == ("test_passed", "haskap_verified")
    assert k[p + "check:1"].status == "haskap_verified"
    assert k[p + "check:2"].status == "model_claim"
    # B: a measured result carries how it was measured.
    m1 = k[p + "meas:m1"]
    assert (m1.kind, m1.status) == ("measured_result", "haskap_measured")
    assert "parse_time_s 0.182" in m1.text
    for words in ("command bench", "commit abc123456789", "seed 7", "parse_time_s: lower is better"):
        assert words in m1.conditions
    assert m1.artifact == f"rec:{rid}/loop/measurements/m1/"
    assert k[p + "meas:m2"].status == "unverified"
    cand = k[p + "cand:candidate-a"]
    assert (cand.kind, cand.status) == ("unapproved_candidate", "not_approved")
    # G: a reviewer's account and an agent's account are never verified results.
    blk = k[p + "verdict:security_reviewer:1"]
    assert (blk.kind, blk.status) == ("known_issue", "reviewer_claim") and "SQL injection" in blk.text
    assert k[p + "verdict:architecture_reviewer:1"].kind == "plan"
    gate = k[p + "gate"]
    assert gate.status == "haskap_verified" and "human_approval" not in gate.text
    assert k[p + "concern:1"].status == "model_claim"
    acc = k[p + "account:1"]
    assert (acc.kind, acc.status) == ("model_suggestion", "model_claim")
    assert "all tests pass" in acc.text
    fb = k[p + "rev2:feedback"]
    assert (fb.kind, fb.status) == ("user_feedback", "user_said")
    f1, f2 = k[p + "find:1"], k[p + "find:2"]
    assert (f1.kind, f1.status) == ("research_finding", "unverified")
    assert f1.artifact == "url:https://docs.example/csv"
    assert f2.kind == "research_hypothesis"
    assert not any("REVIEWER OWN" in it.text for it in items)
    assert all(len(it.text) <= ps.TEXT_MAX and len(it.title) <= ps.TITLE_MAX for it in items)


# The candidate's item follows the person's decision: approved or published is completed
# work, rejected a failed attempt, anything else unapproved.
@pytest.mark.parametrize("state,kind,status", [
    ("approved", "completed_work", "approved"), ("published", "completed_work", "published"),
    ("rejected", "failed_attempt", "not_approved"),
    ("changes_requested", "unapproved_candidate", "not_approved")])
def test_candidate_follows_approval(roots, monkeypatch, state, kind, status):
    from harness.github import record as gh_record

    _, r = roots
    d = pw.run(r, "run-bbbb00000001", evs=[af.build(), pw.gate(), pw.outcome()])
    monkeypatch.setattr(gh_record, "read_publication", lambda rid: [{"event": "x"}])
    monkeypatch.setattr(gh_record, "publication_state",
                        lambda recs: {"approval": {"state": state},
                                      "pr_url": "https://github.com/o/n/pull/3"})
    it = _by_key(ps.extract_run(d, "run-bbbb00000001")[0])["r:run-bbbb00000001:cand:candidate-a"]
    assert (it.kind, it.status) == (kind, status)
    assert it.artifact == "pr:https://github.com/o/n/pull/3"


# Revisions: a later candidate's criterion evidence supersedes the earlier candidate's, in
# the run and in the run it revises.
def test_completeness_supersession_in_run_and_revision(roots):
    _, r = roots
    row = {"id": "AC1", "text": "x", "status": "failing", "basis": "test"}
    parent = pw.run(r, "run-cccc00000001", evs=[pw.completeness("cand-a", [row]),
                                                pw.completeness("cand-b", [row])])
    k = _by_key(ps.extract_run(parent, "c")[0])
    assert k["r:run-cccc00000001:cmp:cand-b:AC1"].supersedes == (
        "r:run-cccc00000001:cmp:cand-a:AC1",)
    child = pw.run(r, "run-cccc00000002", evs=[
        events.RevisionStarted(parent_run_id="run-cccc00000001", revision=2, request_id="q",
                               feedback="fix", baseline={}),
        pw.completeness("cand-c", [{**row, "status": "covered", "state": "verified_by_check"}])])
    k = _by_key(ps.extract_run(child, "c")[0])
    assert k["r:run-cccc00000002:cmp:cand-c:AC1"].supersedes == (
        "r:run-cccc00000001:cmp:cand-b:AC1",)


# A run another version made, and a run with no audit log, give no items, only a state.
def test_unsupported_and_damaged_records(roots):
    _, r = roots
    old = pw.run(r, "run-dddd00000001", start={"schema_version": events.SCHEMA - 1})
    assert ps.extract_run(old, "x") == ([], "unsupported")
    assert ps.extract_run(r / "run-nothere", "x") == ([], "missing")


# The files the extractors must never read are not opened, and their contents never reach an
# item.
def test_never_read_files(roots, monkeypatch):
    _, r = roots
    d = pw.run(r, "run-eeee00000001", evs=[af.build(), pw.gate(), pw.outcome(), af.run_end()])
    never = ["billing.json", "proxy.jsonl", "requests.jsonl", "authorisations.jsonl",
             "continuation.json", "heartbeat.json", "hooks.jsonl", "request_ledger.json"]
    for name in never:
        (d / name).write_text("FORBIDDEN-CONTENT\n")
    (d / "conversations" / "k").mkdir(parents=True)
    (d / "conversations" / "k" / "plan.json").write_text("FORBIDDEN-CONTENT")
    (d / "loop" / "protected").mkdir(parents=True)
    (d / "loop" / "protected" / "x").write_text("FORBIDDEN-CONTENT")
    opened: list[str] = []
    real_open, real_os_open = builtins.open, os.open

    # Records each file opened, then opens it.
    def spy(path, *a, **kw):
        opened.append(str(path))
        return real_open(path, *a, **kw)

    # Records each file opened by descriptor, then opens it.
    def spy_os(path, *a, **kw):
        opened.append(str(path))
        return real_os_open(path, *a, **kw)
    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(os, "open", spy_os)
    items, state = ps.extract_run(d, "x")
    monkeypatch.undo()
    assert state == "ok" and items
    assert not any("FORBIDDEN" in it.text for it in items)
    touched = [p for p in opened if p.startswith(str(d))]
    assert touched, "the audit log was not read"
    for p in touched:
        rel = Path(p).relative_to(d)
        assert rel.parts[0] not in never + ["conversations", "worktrees"], rel
        assert "billing" not in str(rel) and rel.parts[:2] != ("loop", "protected"), rel


# The replace cue (English, case-insensitive).
def test_cues():
    m = ps.REPLACE_CUE.search("Please switch from method A to method B.")
    assert m and m.group("old").lower().startswith("method a")
    assert ps.REPLACE_CUE.search("Use B instead of A").group("old") == "A"


# Run ownership is the sidebar's: every run is its own conversation entry (a revision too); a run
# deleted permanently, and a turn record of the earlier planner (no run_start), belong to nothing.
def test_owners_rules(roots):
    t, r = roots
    pw.run(r, "run-ffff00000001")
    pw.run(r, "run-ffff00000003", evs=[events.RevisionStarted(
        parent_run_id="run-ffff00000001", revision=2, request_id="q", feedback="f", baseline={})])
    pw.run(r, "run-ffff00000004")
    turn = r / "run-ffff00000005"
    turn.mkdir()
    (turn / "audit.jsonl").write_text(json.dumps({"event": "spec_start", "session_id": "spec-x"}) + "\n")
    conversation_trash.record(t, "deleted", "run-ffff00000004", at=datetime.now(UTC), by="you")
    own = ps.owners(t, [("live", r)])
    assert own["run-ffff00000001"]["owner"] == "run-ffff00000001"
    assert own["run-ffff00000003"]["owner"] == "run-ffff00000003"
    assert own["run-ffff00000003"]["parent"] == "run-ffff00000001"
    assert "run-ffff00000004" not in own and "run-ffff00000005" not in own
