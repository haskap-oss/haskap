# tests/ui/test_finished_paused_run_pages.py
# Purpose: Checks how finished and paused runs are described on the run pages and in
#   Troubleshooting.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each point is held on the structured fields the page and the report are built from,
# not on exact wording:
# 1. A pause at a usage limit is not a spending stop. The harness records a
# budget_exceeded for it as for a refused allowance; which it was is in the checkpoint
# the pause wrote, and the report says so.
# 2. The pause panel says what each route of the agent's chain did, in order, from the
# run's own chain records: a route the chain tried is never called unused, and the one
# it stopped on is named. No pause panel shows an "API keys" line or offers to continue
# on API keys.
# 3. The Activity page shows a failure as a short sentence from the failure kind the
# chain recorded, never as an exception's class chain.
# 4. A run with a damaged line is called damaged; only a different schema is called
# another version's.
# 5. One agent has one id in a report: the one its saved definition gives it, whichever
# id a record names it by.
# 6. The sentence about where a run stands says what the records show of its tests and
# reviews, and never says reviews passed when none ran.
# 7. The demo's end of preparation (scripts/demo_walkthrough.py) clears the
# account-level usage limits the lanes recorded, through the product's own functions,
# leaving the runs' own pause records.
# Run folders are written by the harness's own writers; no provider is contacted.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.record import checkpoints, events
from harness.ui import reader, story
from harness.ui import run_troubleshooting as ts
from tests.support import audit_fixture as af
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.chain_world import agent, definition, entry

ROOT = Path(__file__).resolve().parents[2]

PLAN = ("glm-coding", "glm-coding/glm-5.3")
API = ("glm", "glm/glm-5.3")
RESET = time.time() + 3 * 3600
LIMIT_CAUSE = {"class": "limit", "kind": "allowance_exhausted", "code": "zai_usage_limit",
               "label": "GLM Coding Plan usage limit reached", "reset_at": RESET, "confirmed": True,
               "detail": "Usage limit reached for 5 hour."}
BALANCE_CAUSE = {"class": "limit", "kind": "allowance_exhausted", "code": "zai_no_balance_api",
                 "label": "GLM API balance used up", "reset_at": None, "confirmed": True,
                 "detail": "Insufficient balance or no resource package. Please recharge."}
RAW_ERROR = ("ConversationRunError: Conversation run failed for id=bd5ef828-da0b-4eba-9063-d7627f2ab8b7: "
             "litellm.RateLimitError: RateLimitError: OpenAIException - Insufficient balance or no "
             "resource package. Please recharge.")


# Returns Builder A's two chain entries: the GLM Coding Plan failed at its usage limit,
# then the GLM API either failed on its balance (backup="failed") or was skipped by the
# spending check.
def _exhausted_entries(*, backup: str = "failed") -> list[dict]:
    first = {"index": 0, "route": PLAN[0], "model": PLAN[1], "outcome": "failed",
             "reason": LIMIT_CAUSE["label"], "cause": LIMIT_CAUSE}
    if backup == "failed":
        second = {"index": 1, "route": API[0], "model": API[1], "outcome": "failed",
                  "reason": BALANCE_CAUSE["label"], "cause": BALANCE_CAUSE}
    else:
        second = {"index": 1, "route": API[0], "model": API[1], "outcome": "skipped",
                  "reason": "The approved allowance cannot take this call.", "failed_checks": ["spending"]}
    return [first, second]


# Returns the run's definition: Builder A on the GLM Coding Plan with the GLM API as its
# saved backup (its calls are recorded under builder-glm-coding), plus a research agent.
# Inputs: agents=False removes the per-agent "agents" parameters.
def _team(*, agents: bool = True) -> dict:
    d = definition({"builder-a": agent("builder", entry(PLAN[0], PLAN[1]), entry(API[0], API[1])),
                    "research": agent("research", entry("openai", "openai/gpt-5.6-terra"))})
    d["parameters"]["builders"] = 1
    # A saved run's definition names its workflows (harness.record.run_build).
    d["parameters"]["stack"] = ["implement"]
    if not agents:
        d["parameters"].pop("agents")
    return d


# Writes a run that stopped on its agent's chain, as the pipeline records it, ending
# with a budget_exceeded event.
# Inputs: kind "chain" (both routes used up; a plan_limit checkpoint carrying the
# chain), "plan" (a limit on a single route, no chain recorded) or "spending" (the
# allowance refused a call; a spending checkpoint); backup as in _exhausted_entries;
# workflow replaces the saved definition; with_error_span adds the API call's raw error
# span (chain kind with a failed backup only).
# Returns: the run folder.
def paused_run(root: Path, run_id: str = "run-paused", *, builder_id: str = "builder-glm-coding",
               kind: str = "chain", backup: str = "failed", workflow: dict | None = None,
               with_error_span: bool = True) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id=builder_id, candidate_id=None))
    entries = _exhausted_entries(backup=backup)
    body: dict
    if kind == "chain":
        log.record(events.PlanCall(
            call_id="plan-1", stage="build", role="builder", model=PLAN[1], provider="glm-coding",
            outcome="paused", requests=0, builder_id=builder_id, round=1, ticket_id="T-1",
            failure="allowance_exhausted", route=PLAN[0], agent_id="builder-a", entry_index=0))
        log.record(af.role_ended(builder_id=builder_id, candidate_id=None, outcome="paused",
                                 detail="GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3)"))
        log.record(events.ChainTransition(
            agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
            from_route=PLAN[0], from_model=PLAN[1], to_index=1, to_route=API[0], to_model=API[1],
            outcome="switched", cause=LIMIT_CAUSE, allowance_admitted=True, builder_id=builder_id,
            round=1, ticket_id="T-1"))
        if backup == "failed":
            log.record(af.role_started(builder_id=builder_id, candidate_id=None))
            log.record(events.CallDispatched(
                call_id="call-api", stage="build", role="builder", model=API[1], builder_id=builder_id,
                round=1, ticket_id="T-1", ceiling_usd=0.5, overshoot_usd=0.05, hold_usd=0.55,
                basis="estimated", route=API[0], agent_id="builder-a", entry_index=1))
            log.record(events.CallCharged(call_id="call-api", stage="build", role="builder",
                                          calculated_usd=0.0, tokens=0, requests=0, outcome="error"))
            log.record(af.role_ended(builder_id=builder_id, candidate_id=None, outcome="error"))
        log.record(events.ChainExhausted(
            agent_id="builder-a", profile="builder", role="builder", stage="build", entries=entries,
            action="paused", reset_at=RESET, builder_id=builder_id, round=1, ticket_id="T-1"))
        view = {"agent": "builder-a", "profile": "builder", "role": "builder", "entries": entries,
                "limit": True, "reset_at": RESET}
        body = {"kind": "plan_limit", "failure": {"kind": "allowance_exhausted", "label": LIMIT_CAUSE["label"],
                                                   "code": "zai_usage_limit", "reset_at": RESET},
                "provider": PLAN[0], "model": "glm-5.3", "role": "builder", "chain": view,
                "reset_at": RESET, "on_limit": "ask_me", "policy": "subscription_first", "fallback_usd": 0.5,
                "note": "no backup is left in builder-a's chain"}
        detail = "GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3); no backup is left"
        status = "paused_limit"
    elif kind == "plan":
        body = {"kind": "plan_limit", "failure": {"kind": "allowance_exhausted", "label": LIMIT_CAUSE["label"],
                                                   "code": "zai_usage_limit", "reset_at": RESET},
                "provider": PLAN[0], "model": "glm-5.3", "role": "builder", "reset_at": RESET,
                "on_limit": "ask_me", "policy": "subscription_first", "fallback_usd": 0.5}
        detail, status = "GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3)", "paused_limit"
    else:
        body = {"kind": "spending", "ticket_id": "T-1"}
        detail, status = "run exceeded its USD ceiling ($0.50)", "paused_budget"
    cp = checkpoints.write(run_dir, {"ticket_id": "T-1", "round": 1, "stage": "build", "detail": detail,
                                     "envelope_usd": 0.5, "working_usd": 0.5, **body})
    log.record(events.BudgetCheckpoint(
        ticket_id="T-1", round=1, stage="build", checkpoint_id=cp["checkpoint_id"], sha256=cp["sha256"],
        path=cp["path"], detail=detail, recorded_usd=0.0, envelope_usd=0.5, working_usd=0.5))
    log.record(events.BudgetExceeded(ticket_id="T-1", round=1, stage="build", detail=detail))
    log.record(af.outcome(status))
    log.record(af.run_end())
    if with_error_span and kind == "chain" and backup == "failed":
        tw.spans(run_dir, {"span_id": "s-api", "model": API[1], "provider": "glm", "builder_id": builder_id,
                           "round": 1, "ticket_id": "T-1", "outcome": "error", "error": RAW_ERROR})
    (run_dir / "workflow.json").write_text(json.dumps(workflow if workflow is not None else _team()))
    return run_dir


# Returns the kinds of the report's what_failed items.
def _kinds(report: dict) -> list[str]:
    return [p["kind"] for p in report["summary"]["what_failed"]]


# ------------------------------------------------------- 1. a limit is not a spending stop

# A run paused when its chain was used up is reported as chain_exhausted for builder-a
# with status paused_limit, never as a spending stop.
def test_a_pause_at_a_usage_limit_is_not_reported_as_a_spending_stop(tmp_path):
    run = paused_run(tmp_path)
    s = ts.build_run(run, source="live")["summary"]
    kinds = [p["kind"] for p in s["what_failed"]]
    assert "spending" not in kinds, "the allowance did not refuse anything: a limit paused it"
    [stop] = [p for p in s["what_failed"] if p["kind"] == "chain_exhausted"]
    assert stop["agent"] == "builder-a" and stop["source"] == "chain_exhausted"
    assert s["status"] == "paused_limit" and "spending" not in s["headline"].lower()
    assert [e["cause_class"] for e in s["chain_exhausted"][0]["entries"]] == ["limit", "limit"]


# A single-route limit is one plan_limit item naming the GLM Coding Plan, model and
# role, read from the pause's checkpoint.
def test_a_limit_on_a_single_route_is_a_usage_limit_naming_its_connection(tmp_path):
    run = paused_run(tmp_path, kind="plan")
    s = ts.build_run(run, source="live")["summary"]
    assert [p["kind"] for p in s["what_failed"]] == ["plan_limit"]
    [p] = s["what_failed"]
    assert (p["connection"], p["model"], p["role"]) == ("GLM Coding Plan", "glm-5.3", "builder")
    assert p["source"] == "budget_exceeded", "said from the pause's own checkpoint"


# A spending checkpoint, or a budget_exceeded with no checkpoint at all, is reported as
# a spending stop.
def test_only_a_refused_allowance_is_a_spending_stop(tmp_path):
    run = paused_run(tmp_path, kind="spending")
    s = ts.build_run(run, source="live")["summary"]
    assert [p["kind"] for p in s["what_failed"]] == ["spending"]
    # With no checkpoint at all (a run that ended on the ceiling) it is the same.
    log, bare = tw.start(tmp_path, "run-ceiling")
    log.record(af.round_start(1))
    log.record(events.BudgetExceeded(ticket_id="T-1", round=1, stage="build", detail="run exceeded its USD ceiling"))
    log.record(af.outcome("budget_exceeded"))
    log.record(af.run_end())
    assert _kinds(ts.build_run(bare, source="live")) == ["spending"]


# Activity's budget_exceeded row mentions spending only for a real spending stop.
def test_the_activity_feed_does_not_call_a_pause_at_a_limit_a_spending_limit(tmp_path):
    run = paused_run(tmp_path)
    feed = reader.live_view(run)["activity"]
    [row] = [r for r in feed if r["event"] == "budget_exceeded"]
    assert "spend" not in row["what"]
    spend = paused_run(tmp_path, "run-paused-spend", kind="spending")
    [row] = [r for r in reader.live_view(spend)["activity"] if r["event"] == "budget_exceeded"]
    assert "spend" in row["what"]


# ------------------------------------------------- 2. the pause panel reads the chain records

# The continuation view lists both chain routes in order as failed (limit, then balance)
# with their resets, and names the GLM API as where the chain stopped; the live view
# carries the same chain.
def test_the_pause_panel_says_what_each_route_did_in_order_and_where_it_stopped(tmp_path):
    from harness.subscription import continuation

    run = paused_run(tmp_path)
    c = continuation.view(run, account_state="connected")
    chain = c["chain"]
    assert chain["agent"] == "builder-a" and chain["role"] == "builder"
    assert [(e["route"], e["connection"], e["outcome"], e["kind"]) for e in chain["entries"]] == [
        ("glm-coding", "GLM Coding Plan", "failed", "limit"), ("glm", "GLM API", "failed", "balance")]
    assert chain["entries"][0]["reset_at"] == RESET and chain["entries"][1]["reset_at"] is None
    # Every route the chain tried says it was tried; none is "not used".
    assert all(e["outcome"] == "failed" and e["kind"] != "not_used" for e in chain["entries"])
    # The connection that actually stopped the run is the last one the chain used up.
    assert chain["all_used"] is True and chain["stopped_on"]["route"] == "glm"
    assert chain["stopped_on"]["kind"] == "balance"
    # The panel the page draws is the same record.
    assert reader.live_view(run)["continuation"]["chain"] == chain


# A backup the spending check ruled out is "not_used" with the failed check and a
# reason, and the chain is said to stop on the GLM Coding Plan.
def test_a_backup_the_allowance_did_not_admit_is_said_to_be_unused_and_why(tmp_path):
    from harness.subscription import continuation

    run = paused_run(tmp_path, backup="blocked")
    chain = continuation.view(run, account_state="connected")["chain"]
    plan, api = chain["entries"]
    assert (plan["outcome"], plan["kind"]) == ("failed", "limit")
    assert (api["outcome"], api["kind"], api["failed_checks"]) == ("skipped", "not_used", ["spending"])
    assert api["why"], "the check that ruled it out is given"
    assert chain["all_used"] is False and chain["stopped_on"]["route"] == "glm-coding"


# The continuation view says whether the run's definition has per-agent chains.
def test_a_run_says_whether_it_carries_per_agent_chains(tmp_path):
    from harness.subscription import continuation

    new = continuation.view(paused_run(tmp_path), account_state="connected")
    old = continuation.view(paused_run(tmp_path, "run-old-def", workflow=_team(agents=False)),
                            account_state="connected")
    assert new["agents"] is True and old["agents"] is False
    # The page draws an "API keys" line for neither
    # (test_no_pause_panel_offers_to_continue_on_api_keys).


# A single-route limit has no chain in the continuation view.
def test_a_single_route_limit_has_no_chain_to_describe(tmp_path):
    from harness.subscription import continuation

    run = paused_run(tmp_path, kind="plan")
    assert continuation.view(run, account_state="connected")["chain"] is None


# --------------------------------------------- 3. a failure is a sentence, not an exception

# Activity shows the API call's failure as "balance used up" on the GLM API, without
# exception class names; the raw text stays in spans.jsonl.
def test_the_activity_page_shows_a_failure_as_a_sentence_from_the_recorded_cause(tmp_path):
    run = paused_run(tmp_path)
    timeline = reader.live_view(run)["timeline"]
    [failed] = [o for o in timeline if o["kind"] == "agent" and o["state"] == "failed"]
    assert not story.is_raw_failure(failed["error"])
    for fragment in ("ConversationRunError", "litellm", "OpenAIException", "RateLimitError"):
        assert fragment not in failed["error"]
    assert failed["failure"] == {"kind": "balance", "words": "balance used up", "connection": "GLM API"}
    # The technical text is kept where it was recorded: in the span, which Troubleshooting reads.
    assert "litellm.RateLimitError" in (run / "spans.jsonl").read_text()


# story.plain_failure reads a raw exception text as its failure kind and the GLM API
# connection, in words that are not raw.
@pytest.mark.parametrize("text, kind", [
    (RAW_ERROR, "balance"),
    ("litellm.AuthenticationError: AuthenticationError: invalid x-api-key", "auth"),
    ("litellm.RateLimitError: RateLimitError: Too many requests", "rate"),
    ("litellm.ContextWindowExceededError: prompt is too long", "context"),
    ("litellm.ServiceUnavailableError: the service is overloaded", "outage"),
    ("litellm.NotFoundError: model_not_found", "unavailable"),
    ("SomeUnheardOfError: boom", "failed"),
])
def test_an_exception_text_is_read_for_what_it_says_without_showing_it(text, kind):
    got = story.plain_failure(text, model="glm/glm-5.3")
    assert story.is_raw_failure(text) and not story.is_raw_failure(got["text"])
    assert got["kind"] == kind and got["connection"] == "GLM API"


# The recorded cause decides the kind: the same text is a usage limit on the GLM Coding
# Plan and a balance on the GLM API.
def test_the_recorded_cause_decides_over_the_exception_text():
    # The same words on the subscription route are a usage limit, on the API a balance.
    on_plan = story.plain_failure(RAW_ERROR, cause={**LIMIT_CAUSE, "route": "glm-coding"})
    on_api = story.plain_failure(RAW_ERROR, cause={**BALANCE_CAUSE, "route": "glm"})
    assert (on_plan["kind"], on_plan["connection"]) == ("limit", "GLM Coding Plan")
    assert (on_api["kind"], on_api["connection"]) == ("balance", "GLM API")


# A Z.ai business code in the error body (1113 on the API, 1308 on the plan) is read as
# balance used up or usage limit.
@pytest.mark.parametrize("model, code, kind, words", [
    ("glm/glm-5.3", "1113", "balance", "balance used up"),
    ("glm-coding/glm-5.3", "1308", "limit", "usage limit"),
])
def test_a_z_ai_business_code_in_the_text_is_read_as_z_ai_documents_it(model, code, kind, words):
    body = json.dumps({"error": {"code": code, "message": "Usage limit reached for 5 hour."}})
    text = f"litellm.RateLimitError: RateLimitError: OpenAIException - {body}"
    got = story.plain_failure(text, model=model)
    assert (got["kind"], got["words"]) == (kind, words)
    assert got["connection"] == ("GLM API" if model.startswith("glm/") else "GLM Coding Plan")


# A plain sentence is not treated as raw and is left unchanged by story.calm; a calmed
# exception is no longer raw.
def test_a_plain_sentence_is_left_as_it_is():
    assert not story.is_raw_failure("the builder stopped before finishing")
    assert story.calm("the builder stopped before finishing") == "the builder stopped before finishing"
    assert not story.is_raw_failure(story.calm("RuntimeError: " + "x" * 50))


# ------------------------------------------------- 4. damaged is not "another version"

# A run with a non-JSON line 6 is unreadable as "damaged" naming line 6, never "another
# version", and its phase says the same.
def test_a_run_with_a_damaged_line_is_called_damaged_with_the_line(tmp_path):
    run = tw.damaged(tmp_path)
    with pytest.raises(reader.UnreadableRun) as err:
        reader.build_view(run)
    note = reader.unreadable_note(run, err.value.__cause__ or err.value)
    assert note["kind"] == "damaged" and note["lines"] == [6]
    assert "6" in note["sentence"] and "another version" not in note["sentence"]
    phase = reader.phase_of("unreadable", running=False, unreadable=note)
    assert phase["next"] == note["sentence"] and phase["label"] == note["label"]


# A schema 3 log is unreadable as "unsupported": said only in the unsupported sentence,
# read-only, with no damaged lines, and its file kept.
def test_only_a_different_schema_is_another_versions(tmp_path):
    from harness.record import run_build

    run = tw.old_schema(tmp_path)
    before = (run / "audit.jsonl").read_bytes()
    with pytest.raises(reader.UnreadableRun) as err:
        reader.build_view(run)
    note = reader.unreadable_note(run, err.value.__cause__ or err.value)
    assert note["kind"] == "unsupported" and note["lines"] == []
    assert reader.phase_of("unreadable", running=False, unreadable=note)["next"] == note["sentence"]
    assert note["sentence"] == run_build.SENTENCE and note["read_only"] is True
    assert "schema 3" in note["detail"]
    assert (run / "audit.jsonl").read_bytes() == before


# A cut first record is "damaged" at line 1, not another version's.
def test_a_damaged_first_record_is_not_called_another_version(tmp_path):
    run = tw.mixed_team_completed(tmp_path, "run-head-cut")
    lines = (run / "audit.jsonl").read_text().splitlines(keepends=True)
    (run / "audit.jsonl").write_text("{cut\n" + "".join(lines[1:]))
    with pytest.raises(reader.UnreadableRun):
        reader.build_view(run)
    note = reader.unreadable_note(run)
    assert note["kind"] == "damaged" and note["lines"] == [1]


# The run list and the live endpoint (HTTP 422) call the damaged run damaged and the
# schema 3 run an older version's, with the phase repeating the sentence.
def test_the_runs_list_and_the_run_page_say_the_same_true_thing(ui):
    import urllib.error
    import urllib.request

    from tests.support import signin
    from tests.support.github_world import get

    root = Path(ui["state"].runs_root)
    tw.damaged(root, "run-damaged-line")
    tw.old_schema(root, "run-other-version")
    rows = {r["run_id"]: r for r in get(ui, "/api/runs")["runs"]}
    damaged, other = rows["run-damaged-line"], rows["run-other-version"]
    assert damaged["status"] == "unreadable" and damaged["unreadable"]["kind"] == "damaged"
    assert damaged["phase"]["next"] == damaged["unreadable"]["sentence"]
    assert damaged["phase"]["label"] != other["phase"]["label"]
    assert other["unreadable"]["kind"] == "unsupported"
    assert other["phase"]["next"] == other["unreadable"]["sentence"]
    assert "unsupported development version" in other["phase"]["next"]

    # GETs the run's live view.
    # Returns: (HTTP status, JSON body), for a success as for an HTTP error.
    def live(run_id):
        req = urllib.request.Request(ui["base"] + f"/api/run/{run_id}/live", headers=signin.headers(ui["session"]))
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    status, body = live("run-damaged-line")
    assert status == 422 and body["unreadable"]["kind"] == "damaged" and body["unreadable"]["lines"] == [6]
    status, body = live("run-other-version")
    assert status == 422 and body["unreadable"]["kind"] == "unsupported"
    assert body["summary"] is None and body["error"] == body["unreadable"]["sentence"]


# ------------------------------------------------------ 5. one id per agent

# Collects the builder agent ids each part of a report summary names.
def _ids(report: dict) -> dict[str, set]:
    s = report["summary"]
    return {
        "agents": {a["agent"] for a in s["agents"] if a["role"] == "builder"},
        "what_failed": {p["agent"] for p in s["what_failed"] if p.get("agent")},
        "chain_exhausted": {x["agent"] for x in s["chain_exhausted"]},
        "transitions": {t["agent"] for t in s["transitions"] if t.get("agent")},
        "limits": {x["agent"] for x in s["limits"] if x.get("agent")},
    }


# Every part of the report names Builder A as builder-a, keeping its recorded builder id
# and the models it ran on beside it.
def test_one_agent_has_one_id_in_a_report(tmp_path):
    run = paused_run(tmp_path)
    report = ts.build_run(run, source="live")
    for where, names in _ids(report).items():
        assert names <= {"builder-a"}, (where, names)
    [row] = [a for a in report["summary"]["agents"] if a["role"] == "builder"]
    # The model is a field of its own, and the id it was recorded under is kept beside it.
    assert row["agent"] == "builder-a" and row["builder_id"] == "builder-glm-coding"
    assert [x["model"] for x in row["ran_on"]] == [PLAN[1], API[1]]


# A builder id that only the saved definition maps (builder-glm-coding) is reported as
# its slot, builder-a.
def test_the_id_comes_from_the_saved_definition_when_no_event_carries_both(tmp_path):
    run = tw.mixed_team_completed(tmp_path, "run-defn-only")
    # Its builders are recorded as builder-a and builder-b; a definition naming other models
    # for the slots maps the ids the run compiled for them.
    d = definition({"builder-a": agent("builder", entry("glm-coding", "glm-coding/glm-5.3")),
                    "builder-b": agent("builder", entry("anthropic", "anthropic/claude-sonnet-5"))})
    d["parameters"]["builders"] = 2
    (run / "workflow.json").write_text(json.dumps(d))
    log = tw.AuditLog(tmp_path, "run-defn-only")
    log.record(af.role_started(builder_id="builder-glm-coding", candidate_id="candidate-z"))
    log.record(af.role_ended(builder_id="builder-glm-coding", candidate_id="candidate-z"))
    ids = {a["builder_id"]: a["agent"] for a in ts.build_run(run, source="live")["summary"]["agents"]
           if a["builder_id"]}
    assert ids["builder-glm-coding"] == "builder-a"


# With no saved definition, an unexplained builder id is shown as recorded, while chain
# events still join builder-glm-coding to builder-a.
def test_an_id_no_record_or_definition_explains_is_shown_as_recorded(tmp_path):
    run = paused_run(tmp_path, "run-no-defn", workflow={})
    (run / "workflow.json").unlink()
    log = tw.AuditLog(tmp_path, "run-no-defn")
    log.record(af.role_started(builder_id="builder-mystery", candidate_id="candidate-q"))
    names = {a["builder_id"]: a["agent"] for a in ts.build_run(run, source="live")["summary"]["agents"]}
    assert names["builder-mystery"] == "builder-mystery", "nothing is invented"
    # The chain events still join the builder id they carry to the agent they name.
    assert names["builder-glm-coding"] == "builder-a"


# workflow.agents.builder_ids_of maps builder-glm-coding to slot builder-a, letter A.
def test_the_builder_table_and_the_report_agree_on_the_ids(tmp_path):
    from harness.workflow import agents as wa

    d = _team()
    table = wa.builder_ids_of(d["parameters"])
    assert table == {"builder-glm-coding": {"slot": "builder-a", "letter": "A", "model": PLAN[1], "count": 1}}


# ----------------------------------------------- 6. what the records say of tests and reviews

# Writes a run with one build, the given review verdicts, and optionally a gate with a
# tests finding, waiting for approval.
# Inputs: tests True or False is the tests result, None records no tests finding;
# gate=False records no gate.
# Returns: the run folder.
def _gated(root: Path, run_id: str, *, verdicts=("pass", "pass"), tests: bool | None = True, gate: bool = True) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a", branch="b1",
                        tests_passed=bool(tests)))
    for i, v in enumerate(verdicts):
        log.record(af.verdict(verdict=v, role=("security_reviewer", "architecture_reviewer")[i % 2]))
    if gate:
        findings = [{"check": "required_check:tests", "passed": tests, "detail": "tests"}] if tests is not None else []
        log.record(events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                               failures=["human_approval"], findings=findings))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return run_dir


# reader.code_checks reports tests and reviews (approved, missing or blocked) and the
# reviewer count from the records.
@pytest.mark.parametrize("verdicts, tests, expect", [
    (("pass", "pass"), True, ("passed", "approved")),
    ((), True, ("passed", "missing")),
    (("pass", "block"), True, ("passed", "blocked")),
    (("pass", "pass"), False, ("failed", "approved")),
])
def test_code_checks_are_what_the_records_show(tmp_path, verdicts, tests, expect):
    code = reader.code_checks(_gated(tmp_path, "run-x", verdicts=verdicts, tests=tests))
    assert (code["tests"], code["reviews"]) == expect and code["reviewers"] == len(verdicts)


# With no review verdicts, eligibility reports reviews missing and its next step never
# says the code passed its tests and reviews.
def test_a_run_whose_reviews_never_ran_is_not_said_to_have_passed_them(tmp_path):
    ready = _gated(tmp_path, "run-ready")
    norev = _gated(tmp_path, "run-no-reviews", verdicts=())
    indeterminate = {"state": "indeterminate", "reasons": ["x"], "warnings": [], "candidate": {}}
    good = reader.eligibility("awaiting_approval", integrity=indeterminate, destination="o/r",
                              code=reader.code_checks(ready))
    bad = reader.eligibility("awaiting_approval", integrity=indeterminate, destination="o/r",
                             code=reader.code_checks(norev))
    assert good["facts"]["code"] == "passed" and good["code"] == {"tests": "passed", "reviews": "approved", "reviewers": 2,
                                                                    "approval": "required", "gate_failures": [],
                                                                    "reassessed": "", "candidate": ""}
    assert bad["facts"]["code"] != "passed" and bad["code"]["reviews"] == "missing"
    assert bad["next"] != good["next"]
    assert "reviews" not in bad["next"].split(".")[0] or "no review" in bad["next"].split(".")[0]
    # Never the sentence that says they passed.
    assert not bad["next"].startswith("The code passed its tests and reviews")
    assert good["next"].startswith("The code passed its tests and reviews")


# The live view's eligibility carries reader.code_checks, and without reviews the phase
# gives the same next step and does not say the code passed.
def test_the_run_page_and_the_phase_say_the_same_about_the_code(tmp_path):
    for verdicts in (("pass", "pass"), ()):
        run = _gated(tmp_path, f"run-live-{len(verdicts)}", verdicts=verdicts)
        lv = reader.live_view(run)
        assert lv["eligibility"]["code"] == reader.code_checks(run)
        if verdicts:
            assert lv["eligibility"]["facts"]["code"] == "passed" or lv["eligibility"]["state"] != "eligible"
        else:
            assert lv["eligibility"]["facts"]["code"] != "passed"
            assert lv["phase"]["next"] == lv["eligibility"]["next"]


# A run with builds and no verdicts (trouble_world.mixed_team_completed) has reviews
# missing and is never said to have passed them.
def test_the_demo_runs_with_no_reviews_are_not_said_to_have_passed_them(tmp_path):
    run = tw.mixed_team_completed(tmp_path)
    code = reader.code_checks(run)
    assert code["reviews"] == "missing"
    el = reader.eligibility("awaiting_approval", integrity={"state": "indeterminate", "reasons": []},
                            destination="o/r", code=code)
    assert not el["next"].startswith("The code passed its tests and reviews")


# ----------------------------------------------------- 7. the demo clears account-level limits

# Provides the scripts/demo_walkthrough module, with scripts/ on sys.path for the test only.
@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import demo_walkthrough

    return demo_walkthrough


# Isolated Haskap state with a saved GLM Coding Plan key and a ChatGPT sign-in, with the
# Codex and Claude Code runtimes declared present.
@pytest.fixture
def accounts_world(monkeypatch, tmp_path):
    from harness.runtime import provider_keys, toolchains
    from harness.subscription import claude_code, store

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "t", "home": tmp_path, "binary": tmp_path / "codex"})
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": tmp_path, "binary": tmp_path / "claude"})
    provider_keys.save("glm-coding", "0123456789abcdef0123456789abcdef.DemoStandinKey01")
    store.save("openai", {"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600,
                          "email": "demo@example.test", "plan": "plus", "connected_at": time.time()})


# The demo clears the GLM Coding Plan and ChatGPT account limits, notes it in its
# manifest, and returns nothing when there is nothing to clear.
def test_the_demo_clears_the_account_limits_its_lanes_recorded_and_says_so(demo, accounts_world, tmp_path):
    from harness.providers import accounts
    from harness.subscription import glm_coding, store

    reset = time.time() + 3 * 3600
    glm_coding.update_account(limit={"kind": "allowance_exhausted", "reset_at": reset, "at": time.time()})
    store.update("openai", limit={"kind": "allowance_exhausted", "reset_at": reset, "at": time.time()})
    before = accounts.routes()
    assert before["glm-coding"].state == "limited" and before["chatgpt"].state == "limited"

    manifest = demo.Manifest(tmp_path / "demo-lanes.json")
    cleared = demo._clear_account_limits(manifest)
    assert set(cleared) == {"GLM Coding Plan", "ChatGPT plan"}
    after = accounts.routes()
    assert after["glm-coding"].state == "ready" and after["chatgpt"].state == "ready"
    manifest.save()
    saved = json.loads((tmp_path / "demo-lanes.json").read_text())
    assert saved["notes"] and "GLM Coding Plan" in saved["notes"][-1]
    # Run again with nothing to clear: nothing is invented, and it says none was recorded.
    assert demo._clear_account_limits(demo.Manifest(tmp_path / "x.json")) == []


# Clearing the account limits leaves a paused run's reset time, chain, next step and
# checkpoint unchanged.
def test_clearing_the_account_limits_leaves_a_paused_runs_own_pause_record(demo, accounts_world, tmp_path):
    from harness.subscription import continuation, glm_coding

    run = paused_run(tmp_path / "runs")
    glm_coding.update_account(limit={"kind": "allowance_exhausted", "reset_at": RESET, "at": time.time()})
    before = continuation.view(run, account_state="connected")
    demo._clear_account_limits(demo.Manifest(tmp_path / "m.json"))
    after = continuation.view(run, account_state="connected")
    assert after["reset_at"] == before["reset_at"] == RESET
    assert after["chain"] == before["chain"] and after["next"] == before["next"]
    assert reader.live_view(run)["continuation"]["checkpoint_id"] == before["checkpoint_id"]


# In the demo's main(), the limits are cleared after the teams step and before
# "prepared:" is printed (read from the source).
def test_the_demos_main_clears_the_limits_after_every_lane_and_before_it_says_prepared():
    src = (ROOT / "dev/tools/demo_walkthrough.py").read_text()
    main = src[src.index("def main()"):]
    assert main.index("_clear_account_limits(manifest)") < main.index('print("prepared: "')
    assert main.index("_clear_account_limits(manifest)") > main.index('("teams", lambda: _saved_teams')


# ------------------------------------------------------- the pause panel, in the real page

BROWSER = pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
PANEL = """
  const c = await until(() => document.getElementById('continuation'));
  return {title: c.querySelector('h3').innerText,
          keys: [...c.querySelectorAll('dt')].map(d => d.innerText),
          routes: [...c.querySelectorAll('ol.pause-routes li')].map(l => l.innerText),
          listed: c.querySelectorAll('dl dd > ol > li').length,
          buttons: [...c.querySelectorAll('button')].map(b => b.id),
          sideways: c.scrollWidth - c.clientWidth};"""


# Opens the run's page signed in at `size` and reads its pause panel (title, facts,
# routes, buttons, sideways overflow).
# Returns: the dict built by PANEL.
def _panel(ui, tmp_path, run_id: str, size: str = "desktop") -> dict:
    from tests.support import signin
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{run_id}-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run_id}")
        got = page.js(PANEL)
        assert not page.errors, page.errors
    finally:
        page.close()
    return got


# In Chrome, the pause panel lists the GLM Coding Plan then the GLM API under "What
# stopped", has no "API keys" fact, offers retry and does not scroll sideways.
@pytest.mark.browser
@BROWSER
@pytest.mark.parametrize("size", ["desktop"])
def test_the_pause_panel_lists_each_route_in_order_and_makes_no_legacy_claim(ui, tmp_path, size):
    paused_run(Path(ui["state"].runs_root), "run-panel-chain")
    got = _panel(ui, tmp_path, "run-panel-chain", size)
    assert len(got["routes"]) == 2
    assert got["routes"][0].startswith("GLM Coding Plan") and got["routes"][1].startswith("GLM API")
    assert got["listed"] == 2 and "What stopped" in got["keys"], "the routes are one of the panel's facts"
    assert "API keys" not in got["keys"], "a route the chain tried is not called unused"
    assert "cont-retry" in got["buttons"] and got["sideways"] <= 0


# In Chrome, a run with per-agent chains shows no "API keys" line or continue-on-API-keys
# button, and shows what stopped.
@pytest.mark.browser
@BROWSER
def test_no_pause_panel_offers_to_continue_on_api_keys(ui, tmp_path):
    root = Path(ui["state"].runs_root)
    paused_run(root, "run-panel-agents", kind="plan")
    for run_id in ("run-panel-agents",):
        got = _panel(ui, tmp_path, run_id)
        assert "What stopped" in got["keys"], (run_id, got)
        assert "API keys" not in got["keys"] and "cont-api" not in got["buttons"], (run_id, got)
