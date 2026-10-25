# tests/support/demo_records.py
# Purpose: Simulated run records for the demo walkthrough, written by the harness's own writers.
# Used by: scripts/demo_walkthrough.py, tests/journeys/test_demo_walkthrough_lanes.py,
#   tests/review_gate/test_truthful.py, tests/troubleshooting/test_troubleshooting_explain.py,
#   tests/ui/test_phone_layout.py.
# Written through harness.record, never typed as JSON (except the schema 3 log, which no writer of
# this version can write). The walkthrough prepares real runs wherever a stand-in can make one.
# These are the states it cannot, or cannot keep, and every one of them is a simulated record:
# nothing ran. They exist so that Troubleshooting can be opened on each state a run can be in:
# * `interrupted` and `restarted`: a run cut short, and the run that took over from it (the
#   resume's own record);
# * `running`: a run still working, kept alive by the caller's heartbeat writer for as long as the
#   demo runs;
# * `historical`: a run from before agents were configured (a definition with the legacy fields
#   only), whose log is written under schema 6, which this version still opens; `historical_old`:
#   one from an earlier version still (schema 3), which it cannot open as a run;
# * `damaged`: a finished run with one line of its log cut in half.
# Each takes the runs root and returns the run id. Timestamps are those the writers give (now),
# except the historical runs, which are dated as they were.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.subscription.policy import CHAINS
from tests.support import audit_fixture as af
from tests.support import trouble_world as tw

CONFIG = Path(__file__).resolve().parents[2] / "config/pipeline.yaml"
IDS = {"interrupted": "run-demo-interrupted", "restarted": "run-demo-restarted",
       "running": "run-demo-running", "historical": "run-demo-historical",
       "historical_old": "run-demo-historical-old", "damaged": "run-demo-damaged"}


# A run whose process was cut off in its first round (the machine went to sleep and was shut
# down): recorded as the interruption it was.
def interrupted(root: Path, run_id: str = IDS["interrupted"]) -> str:
    log, _ = tw.start(root, run_id, objective="Count a partial last page; the computer was shut "
                                              "down while the builder worked")
    log.record(events.BillingRoutes(policy=CHAINS, chain_routes=[
        {"agent": "builder-a", "model": "anthropic/claude-sonnet-5", "route": "anthropic", "kind": "api"}]))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.outcome("interrupted", rounds_used=1))
    log.record(events.RunInterrupted())
    log.record(af.run_end())
    return run_id


# The run that took over from `origin`: it says where it came from and what it carried over, and
# then finished on its own.
def restarted(root: Path, origin: str = IDS["interrupted"], run_id: str = IDS["restarted"]) -> str:
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective="Count a partial last page; the computer was shut down while "
                                      "the builder worked", resumed_from=origin))
    log.record(events.RunResumed(resumed_from=origin, conversations="copied",
                                 detail="took over from the interrupted run; nothing finished "
                                        "there was repeated"))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a",
                        model="anthropic/claude-sonnet-5", family="anthropic", branch="b-builder-a"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return run_id


# A run still working: a builder started, nothing ended. It writes a first heartbeat.json; keeping
# it fresh is the caller's (harness.record.heartbeat.Heartbeat), for as long as the demo lives.
def running(root: Path, run_id: str = IDS["running"]) -> str:
    log, run_dir = tw.start(root, run_id, objective="Count a partial last page; a builder is "
                                                    "still working on it")
    log.record(events.ResolvedRoutes(routes=[
        {"slot": "builder-a", "role": "builder", "model": "anthropic/claude-sonnet-5",
         "route": "claude-code"}]))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    (run_dir / "heartbeat.json").write_text(json.dumps({"run_id": run_id, "pid": 0, "ended": False,
                                                        "started": tw.at(0), "ts": tw.at(0)}))
    return run_id


# A finished run with a line in the middle of its log cut in half.
def damaged(root: Path, run_id: str = IDS["damaged"]) -> str:
    tw.damaged(root, run_id)
    return run_id


# Saves a definition from before agents were configured (a model per slot and a usage policy, no
# `agents`) with the real writer, as that build made it: this build refuses to resolve one.
# Returns: its digest.
# Errors: AssertionError when the built definition has agents.
def _legacy_definition(run_dir: Path) -> str:
    from harness.config import load_config
    from harness.workflow import definition as workflow_def
    from harness.workflow import v4
    from tests.support.team_world import one_each

    cfg = load_config(CONFIG, mode="trial")
    definition = v4.canonical(one_each(), cfg, CONFIG)
    assert "agents" not in definition["parameters"], "a definition from before agents"
    return workflow_def.save(run_dir, definition)


# A run from before agents were configured, as the version before this one wrote it: a definition
# with the legacy fields only (and a usage policy, no chains), and a log under schema 6, which this
# version still opens and upgrades (its newer fields are filled with their one honest value).
# Written through the real writers with the old schema number and no tool confinement recorded; it
# reads as a historical record and cannot be approved.
def historical(root: Path, run_id: str = IDS["historical"]) -> str:
    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True)
    sha = _legacy_definition(run_dir)
    log = AuditLog(Path(root), run_id)
    from datetime import UTC, datetime, timedelta

    t0 = datetime(2026, 3, 14, 10, 0, 0, tzinfo=UTC)
    n = [0]

    # Records `event` dated 40 s after the previous one, from the historical start time.
    def put(event) -> None:
        # The record is dated as it was: the writer is the real one, the time is its own.
        n[0] += 1
        log.record(event.model_copy(update={"ts": t0 + timedelta(seconds=40 * n[0])}))

    put(af.run_start(
        objective="Count a partial last page (a run from before agents were configured)",
        schema_version=6, tool_confinement=0, workflow_sha256=sha))
    put(events.BillingRoutes(policy="subscription_first", provider="claude-code",
                             fallback_usd=2.0, fallback_on=["usage_limit"],
                             plan_roles=[["builder", "openai/gpt-5.6-terra"]]))
    put(af.round_start(1))
    put(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    put(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    put(af.build(builder_id="builder-a", candidate_id="candidate-a", branch="b-builder-a",
                 model="openai/gpt-5.6-terra", family="openai"))
    put(af.verdict(candidate_id="candidate-a", role="security_reviewer",
                   model="anthropic/claude-sonnet-5", family="anthropic",
                   reasoning="The change only reorders an arithmetic expression."))
    put(af.verdict(candidate_id="candidate-a", role="architecture_reviewer",
                   model="anthropic/claude-opus-5", family="anthropic",
                   reasoning="It fits the module's existing shape."))
    put(af.outcome("awaiting_approval"))
    put(af.run_end())
    return run_id


# A run from an earlier version still: a definition with the legacy fields only and a log written
# under schema 3, whose events carry names and fields this version does not know. It cannot be
# opened as a run (the list says why); its Troubleshooting still reads what it can. The old events
# are plain lines, because no writer of this version can write them.
def historical_old(root: Path, run_id: str = IDS["historical_old"]) -> str:
    from datetime import UTC, datetime, timedelta

    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True)
    sha = _legacy_definition(run_dir)
    old = [
        {"event": "run_start", "schema_version": 3, "objective": "Count a partial last page "
         "(a run from an earlier version)", "ticket_path": "", "config": "pipeline.yaml",
         "resumed_from": "", "workflow_sha256": sha},
        {"event": "agent_started", "agent": "builder", "model": "openai/gpt-5.6-terra"},
        {"event": "build", "candidate": "candidate-a", "model": "openai/gpt-5.6-terra",
         "files": ["src/paginate.py"]},
        {"event": "review", "reviewer": "security", "model": "anthropic/claude-sonnet-5",
         "verdict": "pass"},
        {"event": "ticket_outcome", "ticket_id": "T-1", "status": "escalated_gate",
         "rounds_used": 1},
    ]
    t0 = datetime(2026, 3, 14, 10, 0, 0, tzinfo=UTC)
    with open(run_dir / "audit.jsonl", "w", encoding="utf-8") as fh:
        for i, row in enumerate(old):
            ts = (t0 + timedelta(seconds=40 * i)).isoformat().replace("+00:00", "Z")
            fh.write(json.dumps({"ts": ts, "run_id": run_id, **row}) + "\n")
    return run_id
