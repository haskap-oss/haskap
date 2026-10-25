# tests/context/test_project_sources.py
# Purpose: Checks the project context extractors (harness.context.project_sources): each kind of record a conversation or a run gives, its verification status, supersession, redaction, the files never read, unsupported records and run ownership.
# Used by: pytest (scripts/run_tests.py collects it).
# Worlds are synthetic and isolated (tests/support/project_index_world.py): session files, ticket
# files and audit logs under the test's temporary folders. No model, provider, network or git.

from __future__ import annotations

import builtins
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.context import project_sources as ps
from harness.decide import conversation_trash, spec_session
from harness.models import EvaluatorSpec
from harness.record import events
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


# A conversation gives its opening request, the person's messages (a decision by its cue,
# feedback after a change request), the Task Planner's replies as its unchecked account (the
# last one an open question while the person is to answer), and no Haskap note.
def test_session_messages_kinds_and_statuses(roots):
    t, _ = roots
    s = pw.session(t, "Build a CSV export for the reports page.", [
        ("spec", "All tests pass and the export is done."),
        ("human", "We decided to use semicolons rather than commas."),
        ("system", spec_session.CHANGES_REQUESTED + " facts follow"),
        ("human", "Please make the header row bold."),
        ("human", "Also add a footer."),
        ("spec", "Which footer text do you want?"),
    ])
    items, state = ps.extract_session(t, s.session_id)
    assert state == "ok"
    k = _by_key(items)
    sid = s.session_id
    goal = k[f"s:{sid}:goal"]
    assert (goal.kind, goal.status) == ("goal", "user_said")
    assert goal.message_id == spec_session.message_id(s.turns[0], 0)
    humans = [it for it in items if it.key.startswith(f"s:{sid}:m:")]
    kinds = {it.text: it.kind for it in humans}
    assert kinds["We decided to use semicolons rather than commas."] == "user_decision"
    assert kinds["Please make the header row bold."] == "user_feedback"
    assert kinds["Also add a footer."] == "user_instruction"
    assert all(it.status == "user_said" for it in humans)
    # The opening request is the goal, not a second message item.
    assert "Build a CSV export for the reports page." not in kinds
    done = k[f"s:{sid}:t1"]
    assert (done.kind, done.status) == ("model_suggestion", "model_claim")
    assert ps.LABELS[done.status] == "an agent's account, not checked"
    last = k[f"s:{sid}:t6"]
    assert (last.kind, last.status) == ("open_question", "model_claim")
    assert not any("facts follow" in it.text for it in items)
    assert all(it.conversation_id == sid and it.source == f"session:{sid}" for it in items)


# Task Planner chatter is not project knowledge: an acknowledgement or a stated intention
# ("I will use ...", "Measured.", "Noted.") gives no item, even as the last reply. An open
# question is a real question still waiting for its answer: the Task Planner's last question
# to the person, or the person's own question nobody answered yet.
def test_planner_chatter_dropped_and_open_questions_are_questions(roots):
    t, _ = roots
    for reply in ("I will use the export interface you confirmed.", "Measured.", "Noted.",
                  "Okay, I will start on the exporter now."):
        s = pw.session(t, "Write a client for the CSV export.", [("spec", reply)])
        items, _ = ps.extract_session(t, s.session_id)
        assert [it.key for it in items] == [f"s:{s.session_id}:goal"], reply
    asked = pw.session(t, "Write a client.", [
        ("spec", "Which delimiter?"), ("human", "Semicolons please."),
        ("spec", ("The client will read RFC 4180 CSV with semicolon delimiters and a header "
                  "row, as the export endpoint writes it.")),
        ("spec", "Should the client retry when the export endpoint times out?")])
    k = _by_key(ps.extract_session(t, asked.session_id)[0])
    sid = asked.session_id
    q = k[f"s:{sid}:t4"]
    assert (q.kind, q.status) == ("open_question", "model_claim") and "retry" in q.text
    # The answered question is no open question; the substantive reply stays the planner's account.
    assert f"s:{sid}:t1" not in k
    assert (k[f"s:{sid}:t3"].kind, k[f"s:{sid}:t3"].status) == ("model_suggestion", "model_claim")
    assert [it.kind for it in k.values()].count("open_question") == 1
    mine = pw.session(t, "Plan the import.", [("spec", ("The importer reads the files in "
                                                        "order and validates every header row.")),
                                              ("human", "Should we also support TSV files?")])
    k = _by_key(ps.extract_session(t, mine.session_id)[0])
    own = [it for it in k.values() if it.kind == "open_question"]
    assert len(own) == 1 and own[0].status == "user_said" and "TSV" in own[0].text


# Every item carries its substance: an agent's account or concern of a word or two ("Done.",
# "Hmm.") and a measurement without metrics give no item; no item text is a lone word.
def test_items_carry_substance(roots):
    t, r = roots
    d = pw.run(r, "run-gggg00000001", evs=[
        af.build(), pw.gate(),
        events.CoordinatorConcern(ticket_id="T-1", round=1, branch="b1",
                                  candidate_id="candidate-a", concern="Hmm."),
        events.Measurement(ticket_id="T-1", measurement_id="m0", purpose="verification",
                           commit="abc", command_id="bench", protected_sha256="p",
                           env_sha256="e", metrics={}, exit_code=0, seconds=1.0, raw_ref="r"),
        pw.outcome(), af.run_end()])
    (d / "spans.jsonl").write_text(json.dumps(af.span_row(
        run_id="run-gggg00000001", response=json.dumps({"what_changed": "Done."}))) + "\n")
    k = _by_key(ps.extract_run(d, "x")[0])
    p = "r:run-gggg00000001:"
    assert p + "concern:1" not in k and p + "account:1" not in k and p + "meas:m0" not in k
    s = pw.session(t, "Tidy the exporter module.", [("human", "Yes."), ("spec", "Done.")])
    items = ps.extract_session(t, s.session_id)[0]
    for it in [*items, *k.values()]:
        assert len(it.text.split()) >= 2, it


# An edited message: only its current revision is read; the replaced text and the replies
# to it are not items.
def test_edited_message_only_current_revision(roots):
    t, _ = roots
    s = pw.session(t, "Add a parser.", [("human", "Use regex for the parser."),
                                        ("spec", "Regex it is.")])
    spec_session.record_edit(s, text="Use a hand-written parser.", request_id="r-edit")
    spec_session.save(s, t)
    items, _ = ps.extract_session(t, s.session_id)
    texts = " ".join(it.text for it in items)
    assert "hand-written parser" in texts
    assert "regex" not in texts.lower()


# Ticket versions: the version a run started from is confirmed by the person, the others are
# proposals; the newer version supersedes the older one (same locator, and the problem covers
# the rest); each criterion, constraint, protected file, limitation and the evaluator is an item.
def test_ticket_versions_confirmation_and_supersession(roots):
    t, _ = roots
    v1 = pw.ticket(t, problem="Export reports as CSV.", acs=["GET /export returns CSV.",
                                                              "Header row is present."],
                   constraints=["No new dependencies."])
    v2 = pw.ticket(t, problem="Export reports as RFC 4180 CSV.",
                   acs=["GET /export returns RFC 4180 CSV with a header row."],
                   constraints=["No new dependencies."], protected=["data/golden.csv"],
                   limitations=["Excel quirks are out of scope."],
                   evaluator=EvaluatorSpec(command="python bench.py", metric="parse_time_s",
                                           direction="min", files=("bench.py",)))
    s = pw.session(t, "CSV export", ticket_path=v2, status="ready",
                   versions=[{"path": str(v1), "sha256": "x", "version": 1, "replaced": "",
                              "request_id": ""}])
    sid = s.session_id
    items, _ = ps.extract_session(t, sid)
    k = _by_key(items)
    assert all(k[x].status == "proposed" for x in k if ":tk" in x)
    items, _ = ps.extract_session(t, sid, run_tickets={ps.resolved(str(v2))})
    k = _by_key(items)
    ac1 = k[f"s:{sid}:tk2:ac1"]
    assert (ac1.kind, ac1.status) == ("acceptance_criterion", "user_confirmed")
    assert ac1.ticket.startswith(Path(v2).name + "@") and "AC1 of task T-1 v2" == ac1.title
    assert k[f"s:{sid}:tk1:ac1"].status == "proposed"
    assert ac1.supersedes == (f"s:{sid}:tk1:ac1",)
    assert k[f"s:{sid}:tk2:c1"].supersedes == (f"s:{sid}:tk1:c1",)
    assert f"s:{sid}:tk1:ac2" in k[f"s:{sid}:tk2:problem"].supersedes
    assert k[f"s:{sid}:tk2:problem"].kind == "goal"
    assert k[f"s:{sid}:tk2:dod"].kind == "requirement"
    assert k[f"s:{sid}:tk2:protected"].kind == "constraint"
    assert "data/golden.csv" in k[f"s:{sid}:tk2:protected"].text
    assert k[f"s:{sid}:tk2:lim1"].kind == "constraint"
    ev = k[f"s:{sid}:tk2:evaluator"]
    assert ev.kind == "plan" and "lower is better" in ev.conditions


# The setup the Task Planner proposed is a proposal, a cited web page an untrusted reference,
# an attachment bound to the conversation is named (never its page text), and a clarification
# answer is the person's feedback.
def test_setup_web_attachment_and_clarification(roots):
    t, _ = roots
    att = "att-" + "0" * 16
    (t / "attachments" / att).mkdir(parents=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Use the spec",
                             recommendation={"workflow": "coding", "builders": 2},
                             web_sources=[{"url": "https://bob:pw@example.org/rfc4180",
                                           "title": "RFC 4180", "query": "csv rfc"}],
                             clarification={"exchanges": [{"question": "What to change?",
                                                           "answer": "The delimiter."}]})
    spec_session.append(s, "human", "Use the spec", request_id="r1", attachments=(att,))
    spec_session.append(s, "human", "The delimiter.", request_id="r2")
    spec_session.save(s, t)
    (t / "attachments" / att / "record.json").write_text(json.dumps(
        {"id": att, "name": "spec.pdf", "kind": "pdf", "page_count": 3,
         "session_id": s.session_id}))
    (t / "attachments" / att / "text.json").write_text(json.dumps(
        {"pages": [{"text": "PAGE TEXT NEVER INDEXED"}]}))
    k = _by_key(ps.extract_session(t, s.session_id)[0])
    sid = s.session_id
    assert (k[f"s:{sid}:setup"].kind, k[f"s:{sid}:setup"].status) == ("plan", "proposed")
    web = k[f"s:{sid}:web1"]
    assert (web.kind, web.status) == ("artifact_ref", "unverified")
    assert web.artifact == "url:https://example.org/rfc4180" and "bob" not in web.text
    a = k[f"s:{sid}:att:{att}"]
    assert a.kind == "artifact_ref" and "spec.pdf" in a.text and "3 page" in a.text
    assert not any("NEVER INDEXED" in it.text for it in k.values())
    clar = k[f"s:{sid}:clar1"]
    assert (clar.kind, clar.status) == ("user_feedback", "user_said")
    # The answer is not a second, duplicate message item.
    assert not any(it.text == "The delimiter." for it in k.values())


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
    d = pw.run(r, rid, sid="spec-owner", ticket_path=str(tk), evs=[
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
    items, state = ps.extract_run(d, "spec-owner")
    assert state == "ok"
    k = _by_key(items)
    p = f"r:{rid}:"
    assert all(it.conversation_id == "spec-owner" and it.run_id == rid for it in items)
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


# Records another version made, and files that do not read, give no items, only a state.
def test_unsupported_and_damaged_records(roots):
    t, r = roots
    sess = spec_session.sessions_root(t)
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "spec-old000000001.jsonl").write_text(json.dumps({"v": 3, "objective": "x"}) + "\n")
    (sess / "spec-bad000000001.jsonl").write_text("not json\n")
    assert ps.extract_session(t, "spec-old000000001") == ([], "unsupported")
    assert ps.extract_session(t, "spec-bad000000001") == ([], "damaged")
    assert ps.extract_session(t, "spec-none00000001") == ([], "missing")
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


# Secrets in a person's message (an API key, a GitHub token, a setup link, a password, a URL
# with a user part, a value the installation holds) never reach an item.
def test_secrets_redacted(roots, monkeypatch):
    from harness.record import redaction

    t, _ = roots
    held = "held-secret-value-0123456789abcdef"
    monkeypatch.setattr(redaction, "known_secrets", lambda extra=(): (held,))
    ps.reset_redactor()
    key = "sk-ant-api03-" + "Q" * 40
    gh = "ghp_" + "A" * 36
    s = pw.session(t, f"Connect with {key} please", [
        ("human", f"token {gh} and open http://localhost:8766/#setup=abcdef0123456789abcd"),
        ("human", "the password=hunter2secret and https://alice:pw@example.com/repo"),
        ("human", f"also {held} here")])
    try:
        items, _ = ps.extract_session(t, s.session_id)
    finally:
        ps.reset_redactor()
    blob = json.dumps([it.as_dict() for it in items])
    for secret in (key, gh, "abcdef0123456789abcd", "hunter2secret", "alice", held):
        assert secret not in blob, secret
    assert "[redacted" in blob


# The decision and replace cues (English, case-insensitive).
def test_cues():
    for text in ("We decided to keep SQLite.", "From now on use pnpm.", "Never use eval.",
                 "Switch to httpx rather than requests.", "Don't use globals.",
                 "The API must be versioned."):
        assert ps.DECISION_CUE.search(text), text
    for text in ("Add a button.", "I use it often."):
        assert not ps.DECISION_CUE.search(text), text
    m = ps.REPLACE_CUE.search("Please switch from method A to method B.")
    assert m and m.group("old").lower().startswith("method a")
    assert ps.REPLACE_CUE.search("Use B instead of A").group("old") == "A"


# A conversation holds at most SESSION_CAP items, the newest messages kept.
def test_session_cap(roots):
    t, _ = roots
    s = pw.session(t, "Long one", [("human", f"message number {i}") for i in range(200)])
    items, _ = ps.extract_session(t, s.session_id)
    assert len(items) == ps.SESSION_CAP
    assert any(it.text == "message number 199" for it in items)
    assert not any(it.text == "message number 0" for it in items)


# Run ownership is the sidebar's: a linked session owns its run, a run without one is its own
# conversation, a revision follows the run it revises, a conversation turn's record and a run
# of a conversation deleted permanently belong to nothing.
def test_owners_rules(roots):
    t, r = roots
    s = pw.session(t, "Owner conversation")
    gone = pw.session(t, "Deleted conversation")
    pw.run(r, "run-ffff00000001", sid=s.session_id)
    pw.run(r, "run-ffff00000002")
    pw.run(r, "run-ffff00000003", evs=[events.RevisionStarted(
        parent_run_id="run-ffff00000001", revision=2, request_id="q", feedback="f", baseline={})])
    pw.run(r, "run-ffff00000004", sid=gone.session_id)
    spec = r / "run-ffff00000005"
    spec.mkdir()
    (spec / "audit.jsonl").write_text(json.dumps(events.SpecStart(
        session_id=s.session_id, **_spec_fields()).to_record("run-ffff00000005")) + "\n")
    conversation_trash.record(t, "deleted", gone.session_id, at=datetime.now(UTC), by="you")
    own = ps.owners(t, [("live", r)])
    assert own["run-ffff00000001"]["owner"] == s.session_id
    assert own["run-ffff00000002"]["owner"] == "run-ffff00000002"
    assert own["run-ffff00000003"]["owner"] == s.session_id
    assert "run-ffff00000004" not in own and "run-ffff00000005" not in own


# The fields a SpecStart needs besides its session id.
def _spec_fields() -> dict:
    fields = events.SpecStart.model_fields
    out = {}
    for name, f in fields.items():
        if name in ("ts", "session_id") or not f.is_required():
            continue
        out[name] = "x" if f.annotation is str else 0 if f.annotation is int else "x"
    return out
