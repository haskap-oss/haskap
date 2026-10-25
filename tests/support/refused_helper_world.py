# tests/support/refused_helper_world.py
# Purpose: A synthetic report-only Delegated research run whose Lead Researcher asked three helpers.
# Used by: tests/ui/test_refused_helper.py.
# One helper returned, one failed, and the third was refused by the run's helper limit. The
# records are written by the harness's own writers (AuditLog.record with the declared events,
# workflow.save for the definition).
# SIMULATED: no agent ran; no prompt, ticket, answer or run id of a real run is here. The shapes
# follow what a report-only `prepare-delegated` run writes:
# * `d1` admitted, routed, returned its result (done);
# * `d2` admitted, routed, its call ended in an error (failed);
# * `d3` asked for after them and refused: the run's limit of 2 helpers;
# * the lead proposed three approaches; the report was written;
# * the delegation tree's checkpoint, the failed `d2` listed under `failed`.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.workflow import definition as wf
from tests.support import audit_fixture as af

RUN_ID = "run-refusedhelper1"
LEAD = {"model": "kimi-code/k3-256k", "route": "kimi-code"}
HAIKU = {"model": "anthropic/claude-haiku-5-5", "route": "claude-code"}
HELPER = "research--research-helper"
LIMIT = "the run's limit of 2 helpers is reached; to go beyond it, finish and say so: a person decides on more"
FAILURE = ("PlanRefused: The role could not finish: the agent did not give its answer in the "
           "required form (simulated)")
SKIP = "this run is an investigation: nothing is built, reviewed or selected"
TASKS = {"d1": "Read the storage module and report how records are kept (simulated)",
         "d2": "Read the page scripts and report how the list is drawn (simulated)",
         "d3": "Read the page scripts again, more narrowly (simulated)"}


# The run's version 4 definition: a report-only Delegated research and preparation with one
# helper, its plan compiled by the harness's own compiler.
def definition() -> dict:
    agents = {
        "research": {"profile": "lead-researcher", "parent": None, "edited": False,
                     "chain": [LEAD, {"model": "anthropic/claude-opus-5-5", "route": "claude-code"}]},
        HELPER: {"profile": "research-helper", "parent": "research", "edited": False,
                 "chain": [HAIKU, {"model": "kimi-code/kimi-for-coding", "route": "kimi-code"}]},
    }
    steps = [{"after": [], "id": "ticket", "kind": "check"},
             {"after": ["ticket"], "id": "research", "kind": "agent", "slot": "research"},
             {"after": ["research"], "id": "report", "kind": "check"},
             {"after": ["report"], "id": "read", "kind": "human"}]
    slots = [{"id": "research", "role": "rnd_compare", "class": "Plan", "part": "required",
              "profile": "lead-researcher@1", "variant_of": "research@2", "authority": "none"}]
    from harness.workflow import stack

    params = {"stack": ["prepare-delegated"], "agents": agents, "run_usd": 40,
              "on_threshold": "checkpoint",
              "delegation": {"enabled": True, "max_children": 2, "max_depth": 1, "concurrency": 2}}
    # Its compiled plan, by the harness's own compiler, as the run records it.
    plan = stack.plan({**params, "stack": ["prepare-delegated"]}, steps, slots)
    return {"id": "coding/pipeline", "version": 4, "mode": "balanced",
            "workflow": {"id": "stack", "version": 1, "kind": "investigate"},
            "stack": {"components": ["prepare-delegated"], "plan": plan},
            "parameters": params,
            "steps": steps, "slots": slots,
            "completion": ["every specialist finished or stopped",
                           "the report was written from the recorded results"],
            "stop": ["run allowance", "run deadline", "a specialist's own limit"]}


# The time `s` seconds after `start`.
def _at(start: datetime, s: float) -> datetime:
    return start + timedelta(seconds=s)


# Writes the run described in the module comment under `root`, with its integrity validation.
# Returns: the run directory.
def run(root: Path, run_id: str = RUN_ID) -> Path:
    t0 = datetime(2026, 10, 14, 9, 0, 0, tzinfo=UTC)

    # The time `s` seconds into the run.
    def c(s: float) -> datetime:
        return _at(t0, s)

    run_dir = Path(root) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    d = definition()
    sha = wf.save(run_dir, d)
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective="Report on adding labels to records (simulated)",
                            workflow_sha256=sha, ts=c(0)))
    log.record(events.TicketValidated(ticket_id="T-1", ts=c(1)))
    log.record(af.role_started(stage="compare", role="rnd_compare", builder_id=None, round=None, ts=c(1.5)))
    for i, nid in enumerate(("d1", "d2")):
        t, bid = 20 + i * 15, f"rnd_compare.{nid}"
        log.record(events.DelegationRequested(node_id=nid, parent="rnd_compare", parent_role="rnd_compare",
                                              depth=1, task=TASKS[nid], agent=HELPER, ticket_id="T-1",
                                              ts=c(t)))
        log.record(events.DelegationAdmitted(node_id=nid, permissions="reader", model=HAIKU["model"],
                                             route=HAIKU["route"], builder_id=bid, parent="rnd_compare",
                                             parent_role="rnd_compare", depth=1, billing="subscription",
                                             account="claude-code", billing_role="helper", agent=HELPER,
                                             profile="research-helper", ticket_id="T-1", ts=c(t + 0.1)))
        log.record(events.DelegationRouted(node_id=nid, agent=HELPER, builder_id=bid, route=HAIKU["route"],
                                           model=HAIKU["model"], family="anthropic", billing="subscription",
                                           account="claude-code", position=0, reason="primary",
                                           ts=c(t + 0.2)))
        log.record(af.role_started(stage="compare", role="helper", builder_id=bid, round=None, ts=c(t + 0.3)))
    for i, (nid, ok) in enumerate((("d1", True), ("d2", False))):
        t, bid = 60 + i * 20, f"rnd_compare.{nid}"
        log.record(events.PlanCall(call_id=f"plan-{nid}", stage="compare", role="helper", model=HAIKU["model"],
                                   provider="claude-code", outcome="ok" if ok else "error", requests=6,
                                   tool_calls=10 if ok else 4, failure="" if ok else "role_failed",
                                   route="claude-code", agent_id=HELPER, entry_index=0, ticket_id="T-1",
                                   builder_id=bid, ts=c(t)))
        log.record(af.role_ended(stage="compare", role="helper", builder_id=bid, round=None,
                                 outcome="ok" if ok else "error",
                                 detail="" if ok else FAILURE.split(": ", 1)[1], ts=c(t + 0.1)))
        log.record(events.DelegationFinished(node_id=nid, outcome="done" if ok else "failed",
                                             summary="The records are kept in a list (simulated)" if ok else "",
                                             error="" if ok else FAILURE, families=["anthropic"],
                                             ts=c(t + 0.2)))
    log.record(events.DelegationRequested(node_id="d3", parent="rnd_compare", parent_role="rnd_compare",
                                          depth=1, task=TASKS["d3"], agent=HELPER, ticket_id="T-1",
                                          ts=c(100)))
    log.record(events.DelegationRefused(node_id="d3", reason=LIMIT, ts=c(100.1)))
    log.record(events.PlanCall(call_id="plan-lead", stage="compare", role="rnd_compare", model=LEAD["model"],
                               provider="kimi-code-signin", outcome="ok", requests=7, tool_calls=15,
                               route="kimi-code", agent_id="research", entry_index=0, ticket_id="T-1",
                               ts=c(260)))
    log.record(af.role_ended(stage="compare", role="rnd_compare", builder_id=None, round=None, ts=c(260.1)))
    log.record(events.BlueprintCondition(
        ticket_id="T-1", blueprint="prepare-delegated", role="rnd_compare", stage="compare", required=1,
        met=True, helpers=[{"node": "d1", "agent": HELPER, "profile": "research-helper",
                            "model": HAIKU["model"], "route": HAIKU["route"], "status": "done",
                            "integrated": False, "task": TASKS["d1"]}],
        detail="1 helper finding (required: 1)", ts=c(260.2)))
    log.record(events.Approaches(ticket_id="T-1", offered=[], ts=c(260.3), approaches=[
        {"id": f"A{i}", "summary": f"Approach {i} (simulated)", "tradeoffs": "", "risks": ""}
        for i in (1, 2, 3)]))
    for stage, role in (("build", "builder"), ("synthesize", "synthesizer"),
                        ("dependency_check", "dependency_check"), ("escalate", "escalation")):
        log.record(events.StageSkipped(stage=stage, role=role, condition=SKIP, ticket_id="T-1", round=0,
                                       ts=c(260.4)))
    (run_dir / "report.md").write_text("# Report (simulated)\n\nThree approaches, compared.\n")
    log.record(events.InvestigationReport(ticket_id="T-1", revision="0" * 40, path="report.md", stages=[],
                                          ts=c(260.5)))
    log.record(af.outcome("report_ready", rounds_used=0).model_copy(update={"ts": c(260.6)}))
    _tree(run_dir, t0)
    cp = json.loads((run_dir / "delegations" / "tree.json").read_text())["checkpoint"]
    log.record(events.DelegationCheckpoint(
        reason="ended", path="delegations/tree.json", sha256="0" * 64,
        finished=[f["id"] for f in cp["finished"]], remaining=[r["id"] for r in cp["remaining"]],
        resumable=cp["resumable"], failed=[f["id"] for f in cp["failed"]], ts=c(260.7)))
    log.record(af.run_end().model_copy(update={"ts": c(260.8)}))
    af.validated(run_dir)
    return run_dir


# Writes delegations/tree.json with each helper's node and the checkpoint.
def _tree(run_dir: Path, t0: datetime) -> None:
    base = t0.timestamp()

    # One helper node of the tree with `status` and extra fields.
    def node(nid: str, status: str, **kw) -> dict:
        return {"id": nid, "agent": HELPER, "profile": "research-helper", "parent": "rnd_compare",
                "parent_role": "rnd_compare", "parent_node": "", "depth": 1, "permissions": "reader",
                "model": HAIKU["model"], "route": HAIKU["route"], "billing": "subscription",
                "account": "claude-code", "status": status, "task": TASKS[nid], "ticket_id": "T-1",
                "families": ["anthropic"], "run_id": run_dir.name, **kw}

    nodes = [node("d1", "done", started=base + 20, ended=base + 60.2,
                  summary="The records are kept in a list (simulated)"),
             node("d2", "failed", started=base + 35, ended=base + 80.2, error=FAILURE),
             node("d3", "refused", started=0.0, ended=0.0, error=LIMIT)]
    failed = {"id": "d2", "task": TASKS["d2"], "status": "failed", "agent": HELPER, "model": HAIKU["model"],
              "route": HAIKU["route"], "why": FAILURE}
    checkpoint = {"reason": "ended", "written": base + 260.7, "halted": None,
                  "finished": [{"id": "d1", "task": TASKS["d1"], "status": "done", "agent": HELPER,
                                "model": HAIKU["model"], "route": HAIKU["route"], "branch": "", "commit": "",
                                "integrated": False, "families": ["anthropic"]}],
                  "outstanding": {"calls": [], "reserved_usd": 0, "held_usd": 0},
                  "remaining": [], "resumable": [], "failed": [failed]}
    tree = {"format": "haskap-delegation-tree/1", "run_id": run_dir.name, "root_run": run_dir.name,
            "resumed_from": "", "updated": base + 260.7, "families": ["anthropic"], "halted": None,
            "limits": {"enabled": True, "max_children": 2, "max_depth": 1, "concurrency": 2},
            "nodes": nodes, "checkpoint": checkpoint}
    (run_dir / "delegations").mkdir(exist_ok=True)
    (run_dir / "delegations" / "tree.json").write_text(json.dumps(tree, indent=1))
