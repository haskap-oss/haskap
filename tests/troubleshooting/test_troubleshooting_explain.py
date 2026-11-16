# tests/troubleshooting/test_troubleshooting_explain.py
# Purpose: Checks that Troubleshooting says what is true of a run in words a person reads:
#   damaged and older records are read-only everywhere, the post-run validation state comes
#   from recorded evidence only, the readable summary holds names and no identifiers, and
#   provider cards judge models for the connection alone.
# Used by: pytest (scripts/run_tests.py collects it).
# The assertions are on state and on what the server and the page said, never on one fixed
#   wording alone. A run whose record is damaged or written by an older version is never
#   "waiting for approval": the run list, the run page, Troubleshooting and the publish
#   endpoint all say it can be read and cannot be approved, published or resumed, from the
#   same diagnosis (reader.record_restriction). A damaged line cannot be vouched for even
#   when the surviving validation matches the evidence on disk (integrity.state). The
#   validation is passed, failed, incomplete, not recorded, unknown or pending; an older
#   schema is never read as unfinished, and a current run that ended without a result is
#   incomplete. Agent ids, route ids, event names and failure kinds are in the technical
#   details and the downloaded report only. A role that needs tool calls or images is named
#   where a role is chosen. Run directories are written by tests.support.trouble_world and
#   tests.support.demo_records; no provider is contacted. HASKAP_TEST_SHOTS names a
#   directory for screenshots.

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.decide import integrity
from harness.record import events
from harness.ui import reader
from harness.ui import run_troubleshooting as ts
from tests.support import audit_fixture as af
from tests.support import demo_records, signin
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.github_world import FULL, get, post
from tests.support.shots import shots_folder

SHOTS = shots_folder("troubleshooting-explain")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
TIP = "a" * 40


# Asks the server to authorize publishing run_id's candidate at TIP as a draft pull request (the
# Approve tab's default operation), with spawn recorded.
# Returns: (the answer, the argv of every child spawned).
def _approve(ui, run_id):
    spawned = []
    state = ui["state"]
    before = state.spawn
    state.spawn = lambda argv, **kw: spawned.append(argv)
    try:
        _status, answer = state.git_authorize(run_id, {
            "operation": "open_pr", "confirm": True, "repo": FULL, "base": "main",
            "head_branch": f"haskap/{run_id}", "candidate_commit": TIP, "candidate_tree": "",
            "commit_message": "fix", "pr_title": "fix", "pr_body": ""})
    finally:
        state.spawn = before
    return answer, spawned


# Returns: the UI's runs root.
def _runs(ui) -> Path:
    return Path(ui["state"].runs_root)


# Returns: the run's downloaded troubleshooting report (GET /api/run/<id>/report, signed
#   in).
def _report(ui, run_id: str) -> dict:
    req = urllib.request.Request(ui["base"] + f"/api/run/{run_id}/report", headers=signin.headers(ui["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Returns: the summary of the run's troubleshooting endpoint.
def _summary(ui, run_id: str) -> dict:
    return get(ui, f"/api/run/{run_id}/troubleshooting")["summary"]


# Returns: the run's row in the runs list.
def _row(ui, run_id: str) -> dict:
    return next(r for r in get(ui, "/api/runs")["runs"] if r["run_id"] == run_id)


# Returns: (HTTP status, JSON body) of the run's live view, for error statuses too.
def _live(ui, run_id: str):
    req = urllib.request.Request(ui["base"] + f"/api/run/{run_id}/live", headers=signin.headers(ui["session"]))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# Writes a run whose log has a line cut in half before its validation ran, so the recorded
#   validation still matches the evidence on disk.
# Returns: the run directory.
def _cut_before_validation(root: Path, run_id: str = "run-cut-first") -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a", model="anthropic/claude-sonnet-5",
                        branch="b-builder-a", family="anthropic"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    with open(run_dir / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write("{this line was cut in half\n")
    af.validated(run_dir)
    return run_dir


# Writes a run in which the Builder's GLM Coding Plan and GLM API keys were both refused:
#   the chain ran out for credentials and the run failed.
# Returns: the run directory.
def _credentials_refused(root: Path, run_id: str = "run-refused") -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    cause = {"class": "unavailable", "kind": "auth_expired", "code": "zai_auth_failed",
             "label": "Z.ai rejected the API key", "reset_at": None, "confirmed": True,
             "detail": "Authentication Failed"}
    log.record(events.ChainTransition(
        agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
        from_route="glm-coding", from_model="glm-coding/glm-5.3", to_index=1, to_route="glm",
        to_model="glm/glm-5.3", outcome="switched", allowance_admitted=True, builder_id="builder-a",
        candidate_id="candidate-a", round=1, ticket_id="T-1", cause=cause,
        constraints={"capability": {"ok": True, "applies": True, "reason": ""},
                     "availability": {"ok": True, "applies": True, "reason": ""}}))
    log.record(events.ChainExhausted(
        agent_id="builder-a", profile="builder", role="builder", stage="build", action="failed",
        reason="credentials", builder_id="builder-a", candidate_id="candidate-a", round=1,
        entries=[{"index": 0, "route": "glm-coding", "model": "glm-coding/glm-5.3", "outcome": "failed",
                  "reason": "Z.ai rejected the API key", "cause": cause},
                 {"index": 1, "route": "glm", "model": "glm/glm-5.3", "outcome": "failed",
                  "reason": "Z.ai rejected the API key", "cause": {**cause, "detail": "Authentication failed"}}]))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="error"))
    log.record(events.RunFailed(stage="build", outcome="error", detail=(
        "no model in builder-a's chain could run it: 1. glm-coding/glm-5.3 on glm-coding: Authentication Failed; "
        "2. glm/glm-5.3 on glm: Authentication failed, please check your API key")))
    log.record(af.run_end())
    return run_dir


# ------------------------------------------------- 4a. what is true of a record

# Checks that a damaged record is unreadable in the list with its line and no action,
#   answers 422 on the live page, has a matching read-only Troubleshooting headline that
#   does not wait for approval, and is refused by publish (UI and endpoint) and by resume
#   without spawning.
def test_a_damaged_record_is_read_only_in_the_list_the_page_troubleshooting_and_publishing(ui):
    tw.damaged(_runs(ui), "run-damaged-line")
    row = _row(ui, "run-damaged-line")
    # The list: unreadable, with the line named, and nothing offered.
    assert row["status"] == "unreadable" and row["unreadable"]["kind"] == "damaged" and row["unreadable"]["lines"] == [6]
    assert row["phase"]["phase"] == "blocked" and row["phase"]["action"] == ""
    assert not row.get("eligibility"), "no approval is offered for a record that cannot be approved"
    # The page: the record cannot be opened as a run, and says why.
    status, body = _live(ui, "run-damaged-line")
    assert status == 422 and body["unreadable"]["kind"] == "damaged" and body["unreadable"]["lines"] == [6]
    # Troubleshooting says the same true thing, and does not say it waits for anyone.
    s = _summary(ui, "run-damaged-line")
    assert s["record"]["kind"] == "damaged" and s["record"]["read_only"] is True and s["record"]["lines"] == [6]
    assert s["headline"] == row["unreadable"]["sentence"] == row["phase"]["next"], "list, page and dialog agree"
    assert "waiting for your approval" not in s["headline"].lower() and "line 6" in s["headline"]
    assert s["recovery"]["action"] == "" and s["status"] == "unreadable"
    assert s["recovery"]["recorded_ending"]["status"] == "awaiting_approval", "what the readable lines say, kept apart"
    assert s["integrity"]["validation"]["state"] != "passed"
    # Publishing it is refused by the server, whatever a page offers.
    refused, spawned = _approve(ui, "run-damaged-line")
    assert refused["started"] is False and spawned == [], refused
    assert refused["kind"] == "record_only" or refused["kind"].startswith("integrity_"), refused
    status, out = post(ui, "/api/run/run-damaged-line/git/authorize",
                       {"operation": "open_pr", "confirm": True, "repo": FULL})
    assert status == 200 and out["started"] is False
    # And it is not resumed: nothing is spawned for a record that cannot take it.
    spawned = []
    ui["state"].spawn = lambda argv, **kw: spawned.append(argv)
    refused = ui["state"].resume_run("run-damaged-line")
    assert refused["started"] is False and refused["kind"] == "record" and "damaged" in refused["error"]
    assert spawned == []


# Checks that an archived run with a damaged log is listed as unreadable with no action,
#   whatever status its archive summary claims.
@pytest.mark.parametrize("status", ["awaiting_approval", "paused_limit", "escalated_gate"])
def test_an_archived_run_with_a_damaged_log_is_not_listed_as_waiting_whatever_its_summary_says(ui, status):
    archive = Path(ui["state"].archive_root)
    run = tw.damaged(archive, "run-archived-damaged")
    (run / "archive.json").write_text(json.dumps({"schema_version": events.SCHEMA, "files": ["audit.jsonl"], "summary": {
        "run_id": run.name, "objective": "fix totals", "status": status, "reason": "", "cost_usd": 0.12,
        "started": tw.at(0), "ended": tw.at(60), "rounds": 1, "alerts": 0, "has_spec": False}}))
    row = _row(ui, run.name)
    assert row["source"] == "archive" and row["status"] == "unreadable", row
    assert row["unreadable"]["kind"] == "damaged" and row["unreadable"]["lines"] == [6]
    assert row["phase"]["action"] == "" and row["phase"]["phase"] == "blocked" and not row.get("eligibility")


# Checks that an archived run an unsupported development version made is listed with the
#   unsupported sentence only, never from its stored summary, and offers nothing.
def test_an_archived_unsupported_run_is_listed_without_its_summary(ui):
    from harness.record import run_build

    archive = Path(ui["state"].archive_root)
    run = tw.old_schema(archive, "run-archived-old")
    (run / "archive.json").write_text(json.dumps({"schema_version": 3, "files": ["audit.jsonl"], "summary": {
        "run_id": run.name, "objective": "fix totals", "status": "awaiting_approval", "reason": "",
        "cost_usd": 0.12, "started": tw.at(0), "ended": tw.at(60), "rounds": 1, "alerts": 0,
        "has_spec": False}}))
    row = _row(ui, run.name)
    assert row["source"] == "archive" and row["status"] == "unreadable", row
    assert row["unreadable"]["kind"] == "unsupported" and row["reason"] == run_build.SENTENCE
    assert row["objective"] == "" and row["cost_usd"] == 0.0
    assert row["phase"]["action"] == "" and not row.get("eligibility")
    assert (run / "archive.json").is_file() and (run / "audit.jsonl").is_file()


# Checks that a line damaged before validation makes integrity indeterminate, refuses
#   approval and publishing, and shows the validation as unknown.
def test_a_damaged_line_cannot_be_vouched_for_even_when_the_validation_matches_the_evidence(ui):
    run = _cut_before_validation(_runs(ui))
    state = integrity.state(run)
    assert state["state"] == "indeterminate" and "damaged" in state["reasons"][0], state
    assert integrity.refusal(state) is not None, "a damaged decision trail never permits approval"
    refused, spawned = _approve(ui, "run-cut-first")
    assert refused["started"] is False and spawned == [], refused
    v = _summary(ui, "run-cut-first")["integrity"]["validation"]
    assert v["state"] == "unknown" and "damaged" in v["reason"], v


# Checks that records an unsupported development version made (schema 6 or 3, an earlier
#   definition) are not shown: the troubleshooting summary and report, the run list and the
#   run page say only the unsupported sentence, nothing can be approved, and the files stay.
@pytest.mark.parametrize("lane", ["historical", "historical_old", "old_schema"])
def test_an_unsupported_record_is_not_shown_and_never_waiting_for_approval(ui, lane):
    from harness.record import run_build

    if lane == "old_schema":
        tw.old_schema(_runs(ui), "run-old-lane")
        run_id = "run-old-lane"
    else:
        run_id = getattr(demo_records, lane)(_runs(ui))
    run = _runs(ui) / run_id
    before = {p.name: p.read_bytes() for p in run.iterdir() if p.is_file()}
    entries = sorted(p.name for p in run.iterdir())
    got = get(ui, f"/api/run/{run_id}/troubleshooting")
    assert got["summary"] is None and got["unsupported"] is True, got
    assert got["error"] == run_build.SENTENCE
    rep = _report(ui, run_id)
    assert rep["summary"] is None and rep["error"] == run_build.SENTENCE
    row = _row(ui, run_id)
    assert row["status"] == "unreadable" and row["unreadable"]["kind"] == "unsupported", row
    assert row["objective"] == "" and row["phase"]["action"] == "" and not row.get("eligibility")
    status, body = _live(ui, run_id)
    assert status == 422 and body["summary"] is None and body["error"] == run_build.SENTENCE
    refused, spawned = _approve(ui, run_id)
    assert refused["started"] is False and spawned == [], refused
    st, started = ui["state"], []
    spawn, st.spawn = st.spawn, (lambda argv, **kw: started.append(argv))
    try:
        resumed = st.resume_run(run_id, request_id="req-unsupported01")
        revised = st.start_revision(run_id, {"request_id": "req-unsupported02",
                                             "feedback": "Make the total include tax."})
    finally:
        st.spawn = spawn
    assert resumed["started"] is False and resumed["kind"] == "record", resumed
    assert revised["started"] is False and revised["kind"] == "record", revised
    assert started == []
    assert {p.name: p.read_bytes() for p in run.iterdir() if p.is_file()} == before
    assert sorted(p.name for p in run.iterdir()) == entries, "nothing is written into it"


# Checks that a stopped current run and a paused run whose copy is gone are not restricted,
#   while a finished run whose working copy is gone is read-only and cannot be approved or
#   published.
def test_a_run_that_can_be_resumed_is_not_called_read_only(ui):
    root = _runs(ui)
    stopped = demo_records.interrupted(root)
    assert reader.record_restriction(root / stopped) is None
    assert _summary(ui, stopped)["record"] is None and _row(ui, stopped)["phase"]["action"] == "resume"
    gone = tw.plan_limit_pause(root, "run-copy-gone")
    log = events.WorkingCopy(path=str(root / "no-such-copy"), base_sha="b" * 40, origin="", reused=False)
    af.write(gone, log)
    assert reader.record_restriction(gone) is None, "paused, not approvable: nothing to restrict"
    ready = tw.mixed_team_completed(root, "run-ready-copy-gone")
    af.write(ready, events.WorkingCopy(path=str(root / "no-such-copy"), base_sha="b" * 40, origin="", reused=False))
    held = reader.record_restriction(ready)
    assert held and held["kind"] == "historical" and "working copy" in held["sentence"]
    assert "cannot be approved or published" in _summary(ui, ready.name)["headline"]


# Checks that a whole current record has no restriction and a passed validation.
def test_a_whole_current_record_is_not_called_read_only(ui):
    tw.mixed_team_completed(_runs(ui), "run-whole")
    s = _summary(ui, "run-whole")
    assert s["record"] is None and s["integrity"]["validation"]["state"] == "passed"
    assert "approval" not in s["headline"].lower() or "cannot" not in s["headline"].lower()


# Checks that a finished run whose integrity evidence is incomplete has a headline starting
#   with the run header's eligibility label, not "waiting for your approval".
def test_a_run_that_cannot_be_approved_says_why_in_the_runs_own_header_words(ui):
    tw.chain_fallback(_runs(ui), "run-fallback-head")
    s = _summary(ui, "run-fallback-head")
    row = _row(ui, "run-fallback-head")
    assert row["eligibility"]["state"] != "eligible"
    assert s["headline"].startswith(row["eligibility"]["label"].rstrip(".")), (s["headline"], row["eligibility"])
    assert "waiting for your approval" not in s["headline"].lower()


# ------------------------------------------------------ 4b. the validation states

# Returns: the validation entry of the run's troubleshooting summary.
def _validation(ui, run_id: str) -> dict:
    return _summary(ui, run_id)["integrity"]["validation"]


# Checks that a recorded passing validation reads as Passed with its time, reason and what
#   to do.
def test_a_recorded_pass_is_passed(ui):
    tw.mixed_team_completed(_runs(ui), "run-pass")
    v = _validation(ui, "run-pass")
    assert v["state"] == "passed" and v["label"] == "Passed" and v["recorded_at"]
    assert v["reason"] and v["what_to_do"]


# Checks that a recorded failing validation reads as failed with its readable reasons and
#   keeps the gate's word for the failure.
def test_a_recorded_failure_is_failed_with_its_reasons(ui):
    log, run = tw.start(_runs(ui), "run-fail")
    log.record(af.round_start(1))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    af.validated(run, [{"invariant": "unmetered-spend", "detail": "a call spent with no charge recorded"}])
    s = _summary(ui, "run-fail")
    v = s["integrity"]["validation"]
    assert v["state"] == "failed" and any("unmetered spend" in x and "no charge" in x for x in v["failed"]), v
    assert integrity.state(run)["state"] == "failed"
    assert s["integrity"]["state"] == "failed", "the gate's own word is unchanged for a failure"
    assert "waiting for your approval" not in s["headline"].lower()


# Checks that current runs that ended or paused without a validation result read as
#   Incomplete, naming why, and not as failed or unfinished.
def test_a_current_run_that_ended_without_a_result_is_incomplete_not_failed_and_not_unfinished(ui):
    tw.chain_fallback(_runs(ui), "run-no-result")
    tw.chain_exhausted(_runs(ui), "run-paused-no-result")
    for run_id, because in (("run-no-result", "ended"), ("run-paused-no-result", "paused")):
        v = _validation(ui, run_id)
        assert v["state"] == "incomplete" and v["label"] == "Incomplete", (run_id, v)
        assert because in v["reason"], v
        assert "has not finished" not in v["reason"] and "failed" not in v["state"]
    # The audit shows the end, and shows no result: that is the evidence.
    audit = ts.Audit(ts.Files(_runs(ui) / "run-no-result").lines("audit.jsonl"))
    assert audit.of("run_end") and not audit.of("postrun_result") and audit.head["schema_version"] == events.SCHEMA


# Checks that a validation whose evidence changed afterwards reads as unknown.
def test_a_validation_whose_evidence_changed_afterwards_is_unknown(ui):
    run = tw.mixed_team_completed(_runs(ui), "run-changed")
    (run / "hooks.jsonl").write_text('{"tool_name": "terminal"}\n')
    v = _validation(ui, "run-changed")
    assert v["state"] == "unknown" and "can no longer be relied on" in v["reason"], v


# Checks that a running run's validation is pending and a log without a run start is
#   unknown.
def test_a_run_still_working_is_pending_and_a_log_that_is_not_a_run_is_unknown(ui):
    tw.running(_runs(ui), "run-working")
    assert _validation(ui, "run-working")["state"] == "pending"
    d = _runs(ui) / "run-trial"
    d.mkdir()
    (d / "audit.jsonl").write_text(json.dumps({"ts": tw.at(0), "run_id": "run-trial", "event": "round_start",
                                               "ticket_id": "T-1", "round": 1}) + "\n")
    assert _validation(ui, "run-trial")["state"] == "unknown"


# Checks that the span log and pause checkpoints carry a state and reason, and that an
#   edited checkpoint reads as broken.
def test_the_other_integrity_facts_carry_a_state_and_a_reason_too(ui):
    tw.mixed_team_completed(_runs(ui), "run-facts")
    i = _summary(ui, "run-facts")["integrity"]
    assert i["span_log"]["state"] in ("intact", "not_recorded") and i["span_log"]["reason"]
    tw.plan_limit_pause(_runs(ui), "run-cp")
    j = _summary(ui, "run-cp")["integrity"]
    assert j["checkpoints_state"]["state"] == "intact" and "match" in j["checkpoints_state"]["reason"]
    run = _runs(ui) / "run-cp"
    (run / "checkpoints" / "1.json").write_text('{"n": 1, "kind": "plan_limit", "provider": "someone-else"}\n')
    assert _summary(ui, "run-cp")["integrity"]["checkpoints_state"]["state"] == "broken"


# ------------------------------------------------- 4c. names, not identifiers

WORKFLOW = {"parameters": {"builders": 2, "agents": {
    "builder-a": {"profile": "lead-builder", "parent": None, "chain": []},
    "builder-a.code": {"profile": "builder-helper", "parent": "builder-a", "chain": []},
    "builder-a.tests": {"profile": "builder-helper", "parent": "builder-a", "chain": []},
    "builder-b": {"profile": "builder", "parent": None, "chain": []},
    "security-reviewer": {"profile": "lead-reviewer", "parent": None, "chain": []},
    "design-reviewer": {"profile": "reviewer-architecture", "parent": None, "chain": []},
    "research": {"profile": "research", "parent": None, "chain": []}}}}


# Checks that agent ids get the names from the run's saved definition (lead builder,
#   helpers, lead reviewer with its review), and that unknown ids are made readable without
#   invented names.
def test_agents_are_named_from_the_runs_saved_definition(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_text("")
    audit = ts.Audit(ts.Files(tmp_path).lines("audit.jsonl"))
    ids = ts.AgentIds(audit, WORKFLOW)
    assert ids.label("builder-a") == "Lead Builder" and ids.label("builder-b") == "Builder"
    assert ids.label("builder-a.code") == "Builder helper 1" and ids.label("builder-a.tests") == "Builder helper 2"
    # A Lead Reviewer says which review it leads, as Activity names it.
    assert ids.label("security-reviewer") == "Lead Reviewer (security)" and ids.label("design-reviewer") == "Architecture reviewer"
    assert ids.label("research") == "Research"
    # An id the definition does not know is made readable, never invented.
    assert ids.label("visual-inspector") == "Visual inspector" and ids.label("odd-id-x") == "Odd id X"


# Checks that two agents of the same builder profile are named Builder A and Builder B.
def test_two_builders_and_a_reused_helper_template_are_told_apart(tmp_path):
    (tmp_path / "audit.jsonl").write_text("")
    workflow = {"parameters": {"agents": {
        "builder-a": {"profile": "builder", "parent": None}, "builder-b": {"profile": "builder", "parent": None}}}}
    ids = ts.AgentIds(ts.Audit(ts.Files(tmp_path).lines("audit.jsonl")), workflow)
    assert (ids.label("builder-a"), ids.label("builder-b")) == ("Builder A", "Builder B")


# Checks that agent, connection, model and failure identifiers in free text are replaced by
#   names, and that other text is left as written.
def test_free_text_is_cleaned_of_identifiers(tmp_path):
    (tmp_path / "audit.jsonl").write_text("")
    ids = ts.AgentIds(ts.Audit(ts.Files(tmp_path).lines("audit.jsonl")), WORKFLOW)
    got = ids.text("no model in builder-a's chain could run it: 1. glm-coding/glm-5.3 on glm-coding: Authentication "
                   "Failed; 2. glm/glm-5.3 on glm: refused (allowance_exhausted, api_fallback)")
    for gone in ("builder-a", "glm-coding", "glm/glm-5.3", "allowance_exhausted", "api_fallback"):
        assert gone not in got, (gone, got)
    assert "Lead Builder" in got and "GLM Coding Plan" in got and "GLM API" in got
    # What is not an identifier is left as written.
    assert ids.text("tests/test_paginate.py passed in 3.2s") == "tests/test_paginate.py passed in 3.2s"


# Returns: the open dialog's text without its collapsible details.
def _readable(page) -> str:
    return page.js("""const c = document.querySelector('.modal').cloneNode(true);
        c.querySelectorAll('details').forEach(d => d.remove()); return c.textContent""")


# Returns: the identifiers the run's own records use (agent ids, connection ids, model
#   references, event names, failure kinds), found independently of the report; only values
#   that are not plain words, and without run_start.
def _tokens_of(run_dir: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"agent": set(), "route": set(), "model": set(), "event": set(), "kind": set()}
    keys = {"agent_id": "agent", "builder_id": "agent", "node_id": "agent", "route": "route", "from_route": "route",
            "to_route": "route", "provider": "route", "model": "model", "from_model": "model", "to_model": "model",
            "event": "event", "failure": "kind"}

    # Adds every string in v under a known key to its identifier kind; a route value only
    #   when it is a known connection id.
    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif (isinstance(v, str) and key in keys and re.search(r"[-_/.]", v) and 2 < len(v) < 60
              and (keys[key] != "route" or v in ts.CONNECTION)):       # a connection id, not a request path
            out[keys[key]].add(v)

    for line in (run_dir / "audit.jsonl").read_text().splitlines():
        walk(json.loads(line))
    for name in ("billing.jsonl", "proxy.jsonl"):
        if (run_dir / name).exists():
            for line in (run_dir / name).read_text().splitlines():
                walk(json.loads(line))
    out["event"] -= {"run_start"}      # the run's own start is not a word anyone reads
    return out


# Returns: True when token occurs in text as a whole identifier.
def _found(text: str, token: str) -> bool:
    return re.search(r"(?<![\w/.-])" + re.escape(token) + r"(?![\w/-])", text) is not None


SCENARIOS = {
    "chain_exhausted": lambda root: tw.chain_exhausted(root, "run-s-exhausted"),
    "chain_fallback": lambda root: tw.chain_fallback(root, "run-s-fallback"),
    "plan_limit": lambda root: tw.plan_limit_pause(root, "run-s-limit"),
    "delegation": lambda root: tw.nested_delegation(root, "run-s-nested"),
    "review_helpers": lambda root: tw.review_helpers(root, "run-s-review-helpers"),
    "credentials": lambda root: _credentials_refused(root, "run-s-refused"),
}


# Checks for each scenario that failure rows carry names, and that every agent, connection
#   and model identifier and every event name the records use is in the technical details
#   and in the full report.
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_the_readable_summary_holds_no_identifier_and_the_technical_details_hold_them_all(ui, scenario):
    run = SCENARIOS[scenario](_runs(ui))
    rep = _report(ui, run.name)
    s = rep["summary"]
    # Every row the page draws carries the words; the identifiers stay beside them.
    for p in s["what_failed"]:
        assert p["agent_name"] != p["agent"] or not p["agent"] or "-" not in p["agent"], p
    tech = s["technical"]
    tokens = _tokens_of(run)
    listed = json.dumps(tech)
    for kind in ("agent", "route", "model"):
        for tok in tokens[kind]:
            assert tok in listed, (scenario, kind, tok)
    assert set(tokens["event"]) <= set(tech["events"]), "every event name read is listed"
    # And the full report keeps what the records say, as written.
    blob = json.dumps(rep)
    for kind in ("agent", "route", "model", "event"):
        for tok in tokens[kind]:
            assert tok in blob


# Checks in headless Chrome, for every scenario, that the readable dialog text holds none of
#   the run's identifiers, that the collapsed technical details hold them all, and that the
#   layout does not overflow (the phone layout is in tests/ui/test_phone_layout.py).
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_dialog_shows_names_and_keeps_identifiers_in_technical_details(ui, tmp_path):
    runs = {scenario: make(_runs(ui)) for scenario, make in SCENARIOS.items()}
    page = _page(tmp_path)
    got = {}
    try:
        for scenario, run in runs.items():
            _open_dialog(page, ui, run.name)
            readable = _readable(page)
            technical = page.js("return (document.getElementById('dx-technical') || {}).textContent || ''")
            closed = page.js("return document.getElementById('dx-technical') && !document.getElementById('dx-technical').open")
            layout = page.js(LAYOUT)
            _shot(page, f"troubleshooting-{scenario}-desktop.png")
            page.js("document.getElementById('dx-technical').open = true; return 1")
            _shot(page, f"troubleshooting-{scenario}-technical-desktop.png")
            got[scenario] = (readable, technical, closed, layout)
            page.js("document.querySelector('.modal [data-part=dialog-actions] button').click(); return 1")
            page.size(*SIZES["desktop"])
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(got) == len(SCENARIOS)
    for scenario, (readable, technical, closed, layout) in got.items():
        tokens = _tokens_of(runs[scenario])
        assert closed is True, (scenario, "the technical details are collapsed until asked for")
        for kind in ("agent", "route", "model", "event", "kind"):
            for tok in sorted(tokens[kind]):
                assert not _found(readable, tok), (scenario, kind, tok, "is in the readable summary")
        for kind in ("agent", "route", "model", "event"):
            for tok in sorted(tokens[kind]):
                assert tok in technical, (scenario, kind, tok, "is not in the technical details")
        assert layout["own"] == [] and layout["sideways"] <= 0 and layout["off"] == 0, (scenario, layout)


# Checks that a conversation's run brief names the exhausted agent, failures, models and
#   fallbacks by name.
def test_the_conversations_run_list_names_agents_and_models_too(ui):
    run = _credentials_refused(_runs(ui), "run-conv")
    brief = ts.run_brief(run)
    assert brief["chain_exhausted_names"] == ["Builder"] and brief["chain_exhausted"] == ["builder-a"]
    assert all("agent_name" in f for f in brief["what_failed"] if f.get("agent"))
    assert any(f.get("agent_name") == "Builder" for f in brief["what_failed"])
    assert brief["ending"]
    moved = ts.run_brief(tw.chain_fallback(_runs(ui), "run-conv-moved"))
    assert moved["ran_on"][0]["model_name"].startswith("GLM-5.3")
    assert moved["fallbacks"][0]["agent_name"] == "Builder" and moved["fallbacks"][0]["to_plain"].endswith("GLM API")


# Checks that refused credentials lead the summary as the refusal itself, the run failure is
#   covered by it, and what to do points to Model providers without ids.
def test_credentials_refused_is_said_as_that_and_not_as_a_harness_fault(ui):
    _credentials_refused(_runs(ui), "run-refused-api")
    s = _summary(ui, "run-refused-api")
    top = s["what_failed"][0]
    assert top["kind"] == "chain_exhausted" and top["pause_reason"] == "credentials"
    # The headline is the refusal's own problem, not a fault of the harness.
    assert top.get("refused") is True and top["label"] in s["headline"] and "refused" in s["headline"], s["headline"]
    assert not [p for p in s["what_failed"] if p["kind"] == "run_failed" and not p.get("covered_by")]
    assert "Model providers" in s["recovery"]["what_to_do"] and "builder-a" not in s["recovery"]["what_to_do"]
    covered = [p for p in s["what_failed"] if p["kind"] == "run_failed"]
    assert covered and covered[0]["covered_by"] == "chain_exhausted" and "connections" in covered[0]["label"]


# --------------------------------------------------- 4d. cards and role pickers

# Checks that a provider card's model states give no role-related reason, while availability
#   for a chosen role refuses a model without tool calls, naming the role and the
#   capability, as the role's options do.
def test_a_connections_models_are_judged_for_the_connection_alone_and_a_role_for_the_role(
        journey, monkeypatch):
    from harness.providers import accounts, availability, connections
    from harness.runtime import agent_profiles as ap
    from tests.support.catalogue import without_caps

    # Every catalogued model records tool calls: here one has them taken away.
    without_caps(monkeypatch, "openai/gpt-6-astra")

    rts = accounts.routes()
    openai = connections.route_entry(rts["openai"], rts)
    # No role is chosen on a card: a model that offers no tool calls is as available
    # as the connection says, with no role's needs in its reason.
    model = next(m for m in openai["models"] if m["ref"] == "openai/gpt-6-astra") if openai["models"] else None
    if model is not None:
        assert model["state"] == ("Available" if openai["usable"] else "Unavailable")
        assert not re.search(r"tool calls|image input|requires|needs", model["reason"], re.IGNORECASE), model
    for route in rts.values():
        for m in connections.route_entry(route, rts)["models"]:
            assert not re.search(r"tool calls|image input|This role", m["reason"], re.IGNORECASE), m
    # Where a role is chosen, the same model is judged for that role by name.
    sel = {"route": "openai", "model": "openai/gpt-6-astra"}
    a = availability.of(sel, ap.BY_ID["reviewer-security"].needs, profile="reviewer-security", rts=rts)
    assert a["available"] is False and a["kind"] == "capability"
    # The role by its name, and the capability it lacks.
    assert ap.BY_ID["reviewer-security"].name in a["reason"] and availability.WORDS["tool_calls"] in a["reason"], a
    assert availability.of(sel, (), rts=rts)["kind"] != "capability", "the card's question names no role"
    options = {(o["route"], o["model"]): o for o in availability.options("reviewer-security", rts)}
    assert options[("openai", "openai/gpt-6-astra")]["reason"] == a["reason"]


# Checks through the server that profile options mark a model without a needed capability as
#   incompatible, naming the role and capability, while the same model's provider card says
#   nothing of a role.
def test_the_profile_pickers_keep_the_role_reasons_and_name_the_role(journey, monkeypatch):
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")

    # Returns: the JSON answer of a signed-in GET of path on the journey server.
    def call(path):
        req = urllib.request.Request(journey["base"] + path, headers=signin.headers(journey["session"]))
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    from harness.providers import availability
    from harness.runtime import agent_profiles as ap

    for profile, needs in (("reviewer-security", "tool_calls"), ("builder", "tool_calls")):
        options = {(o["route"], o["model"]): o for o in call(f"/api/agent-profiles/{profile}/options")["options"]}
        astra = options[("openai", "openai/gpt-6-astra")]
        assert astra["available"] is False and astra["incompatible"] is True and astra["kind"] == "capability"
        assert ap.BY_ID[profile].name in astra["reason"] and availability.WORDS[needs] in astra["reason"], astra
    inspector = {(o["route"], o["model"]): o for o in call("/api/agent-profiles/visual-inspector/options")["options"]}
    glm = inspector[("glm-coding", "glm-coding/glm-5.3")]
    assert glm["kind"] == "capability", glm
    assert ap.BY_ID["visual-inspector"].name in glm["reason"] and availability.WORDS["vision"] in glm["reason"], glm
    # The same model on its card says nothing of any role.
    listing = call("/api/providers")
    cards = [m for r in listing["providers"] for m in r["models"] if m["ref"] == "openai/gpt-6-astra"]
    assert cards and all(not re.search(r"needs|requires|tool calls", m["reason"]) for m in cards), cards


# Checks that after saving an OpenAI key the providers listing has no role wording and the
#   card's model is available with no reason.
def test_the_card_route_of_an_api_connection_lists_models_without_role_wording(journey):
    from harness.providers import accounts, connections
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    status, listing = _call(journey, "GET", "/api/providers")
    assert status == 200
    blob = json.dumps(listing)
    assert not re.search(r"This role (requires|needs)|needs tool calls|requires tool calls", blob)
    rts = accounts.routes()
    models = connections.route_entry(rts["openai"], rts)["models"]
    astra = next(m for m in models if m["ref"] == "openai/gpt-6-astra")
    assert astra["reason"] == "" and astra["available"] is True, astra


# ------------------------------------------------------------ the browser flows

LAYOUT = """
  const m = document.querySelector('.modal'); const body = m.querySelector('[role=dialog] > .body');
  const own = [...m.querySelectorAll('*')].filter(e => e !== body && e !== m.querySelector('[role=dialog]') && (() => {
    const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY + s.overflowX)
      && (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1); })());
  const right = innerWidth + 1;
  return {own: own.map(e => e.tagName + '.' + e.className),
          sideways: body.scrollWidth - body.clientWidth,
          off: [...body.querySelectorAll('li, p, dd > span, pre')].filter(e => e.getBoundingClientRect().right > right).length};"""


# Returns: a headless Chrome page at the named size with its profile under tmp_path/name.
def _page(tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    return Page(tmp_path / name, width=w, height=h)


# Saves a screenshot of the whole open dialog body (the viewport grown to fit, at most 5000
#   pixels) when a shots folder is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    w = page.js("return innerWidth")
    h = page.js("""const b = document.querySelector('.modal [role=dialog] > .body'); return b ? b.scrollHeight + 200 : 900""")
    page.size(w, min(int(h), 5000))
    time.sleep(0.5)
    page.shot(SHOTS / name)


# Opens the run page signed in and its Troubleshooting dialog, and waits until it has been
#   read.
# Returns: the dialog's text.
def _open_dialog(page, ui, run_id: str) -> str:
    signin.open_signed_in(page, ui, f"/#run/{run_id}")
    page.js("(await until(() => document.getElementById('run-diagnostics'))); return 1")
    page.click("#run-diagnostics")
    page.click("#menu-troubleshooting")
    return page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
        await until(() => !m.innerText.includes('Reading what was recorded')); return m.innerText""")


# Checks in headless Chrome that a damaged record's dialog says it is read-only, offers no
#   approve, publish or resume button, does not overflow and names the damaged line, and that
#   the run page of a record an unsupported development version made shows only the
#   unsupported sentence, with no Troubleshooting entry and no action.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_damaged_and_unsupported_records_say_what_is_true(ui, tmp_path, size):
    from harness.record import run_build

    tw.damaged(_runs(ui), "run-damaged-dlg")
    old = demo_records.historical_old(_runs(ui))
    hist = demo_records.historical(_runs(ui))
    page = _page(tmp_path, size)
    try:
        text = _open_dialog(page, ui, "run-damaged-dlg")
        head = page.js("return document.querySelector('.modal [data-part=report-headline]').innerText")
        offered = page.js("""return [...document.querySelectorAll('.modal button')].filter(b => b.id !== 'download-report')
            .map(b => b.innerText.trim())""")
        layout = page.js(LAYOUT)
        _shot(page, f"troubleshooting-damaged-{size}.png")
        page.js("document.querySelector('.modal [data-part=dialog-actions] button').click(); return 1")
        shown = {}
        for run_id in (old, hist):
            signin.open_signed_in(page, ui, f"/#run/{run_id}")
            shown[run_id] = page.js("""const b = await until(() => document.querySelector('[data-part=run-summary][data-state=unsupported]'));
                return [b.innerText, !!document.getElementById('run-diagnostics'),
                        [...document.querySelectorAll('#thread button')].map(x => x.innerText.trim())]""")
            _shot(page, f"run-unsupported-{run_id}-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "waiting for your approval" not in head.lower(), head
    assert "read-only" in head or "cannot be approved, published or resumed" in head \
        or "not approved, published or resumed" in head, head
    assert not any(re.search(r"approve|publish|resume", b, re.IGNORECASE) for b in offered), offered
    assert layout["own"] == [] and layout["sideways"] <= 0 and layout["off"] == 0, layout
    assert "line 6" in head and text
    for run_id, (said, diagnostics, buttons) in shown.items():
        assert run_build.SENTENCE in said and "Unsupported version" in said, (run_id, said)
        assert not diagnostics and not buttons, (run_id, diagnostics, buttons)


# Checks in headless Chrome that passed, incomplete and failed validations show their own
#   state, the incomplete one's advice and the failed one's check.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_validation_states_are_told_apart_in_the_dialog(ui, tmp_path):
    tw.mixed_team_completed(_runs(ui), "run-v-pass")
    tw.chain_fallback(_runs(ui), "run-v-incomplete")
    log, run = tw.start(_runs(ui), "run-v-fail")
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    af.validated(run, [{"invariant": "unmetered-spend", "detail": "a call spent with no charge recorded"}])
    page = _page(tmp_path)
    got = {}
    try:
        for run_id, want in (("run-v-pass", "passed"), ("run-v-incomplete", "incomplete"), ("run-v-fail", "failed")):
            text = _open_dialog(page, ui, run_id)
            got[run_id] = (want, page.js("""const v = document.querySelector('.modal [data-part=validation-state]');
                return v ? v.dataset.state : ''"""), text)
            page.js("document.querySelector('.modal [data-part=dialog-actions] button').click(); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    for run_id, (want, state, text) in got.items():
        assert state == want == _validation(ui, run_id)["state"], (run_id, state)
    # What to do about an incomplete one is shown as the record says it; a failed one names its check.
    assert _validation(ui, "run-v-incomplete")["what_to_do"] in got["run-v-incomplete"][2]
    assert "unmetered spend" in got["run-v-fail"][2]


# Checks in headless Chrome that the OpenAI provider card lists its models and the cards
#   have no role or tool call wording.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_a_provider_card_lists_its_models_without_a_role(journey, tmp_path, size):
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    page = _page(tmp_path, size)
    try:
        signin.open_signed_in(page, journey, "/#settings/providers")
        page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 30000); return 1")
        card = page.js("return document.getElementById('route-openai').innerText")
        wording = page.js("return document.getElementById('provider-cards').innerText")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('route-openai').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"provider-card-no-role-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "GPT-6 Astra" in card or "gpt-6-astra" in card.lower() or "Astra" in card
    assert not re.search(r"This role|requires tool calls|needs tool calls|tool calls", wording, re.IGNORECASE), wording


# Writes a run whose Builder ran on API keys only (or made no call at all) and paused as the
# chain loop records it: the run's billing state starts at "plan", so the billing move is
# recorded from "plan" whatever the agent ran on.
# Returns: the run directory.
def _api_agent_paused(root: Path, run_id: str, *, called: bool) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    if called:
        log.record(events.CallDispatched(call_id="call-1", stage="build", role="builder", model="openai/gpt-5.6-terra",
                                         builder_id="builder-a", candidate_id="candidate-a", round=1, ticket_id="T-1",
                                         ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
        tw.proxy(run_dir, call_id="call-1", builder_id="builder-a", model="openai/gpt-5.6-terra", provider="openai",
                 billing="api", calculated_usd=0.01)
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="paused",
                             detail="no connection in the chain could take the work"))
    log.record(events.BillingTransition(billed_from="plan", billed_to="paused", reason="credentials_refused",
                                        role="builder", model="openai/gpt-5.6-terra", policy="chains"))
    log.record(af.outcome("paused_limit"))
    log.record(af.run_end())
    return run_dir


# Checks that a billing move says where the agent's work really was billed: an agent that ran
#   on API keys moved from API keys, one that made no call is said to have paused before any
#   call, and an agent that ran on its plan still moved from the plan.
def test_a_billing_move_says_what_the_agents_calls_ran_on(tmp_path):
    # Returns: the billing move rows of the run's summary.
    def moves(run_dir):
        return [t for t in ts.build_run(run_dir)["summary"]["transitions"] if t["kind"] == "billing"]

    [api] = moves(_api_agent_paused(tmp_path, "run-api-paused", called=True))
    assert api["move_plain"] == "Moved from API keys to paused" and api["from_plain"] == "API keys", api
    [none] = moves(_api_agent_paused(tmp_path, "run-none-paused", called=False))
    assert "the plan" not in none["move_plain"] and none["from_plain"] == "", none
    assert none["move_plain"] == "Paused before any call of this agent", none
    [plan] = moves(tw.plan_limit_pause(tmp_path))
    assert plan["move_plain"] == "Moved from the plan to paused", plan
