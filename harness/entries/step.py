# harness/entries/step.py
# Purpose: The loop engine's adapter step: runs a state's catalog entry for the run
#   (harness.entries.run) with what the run already holds (its proxy, its risk checker,
#   the broker its supervisor started, the task as checked, the model chain of the agent
#   slot the state names), records it on the run's audit, and returns the record the
#   engine journals and decides on.
# Used by: harness.loop.engine (Engine._a_adapter).
#
# Kept out of the engine so the engine only journals the step and sets step_done or
# step_failed: the same guards every agent step uses decide where the run goes next.

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from harness.entries import broker, support
from harness.entries import run as entry_run

# Where an entry step keeps its folders, under the run directory.
ENTRIES_DIR = Path("loop") / "entries"


# Returns: (provider route, model) of the first entry of ``slot``'s model chain in the
#   run's saved definition (workflow.json).
# Errors: ValueError when the run has no saved definition or the slot has no chain.
def _route_and_model(run_dir: Path, slot: str) -> tuple[str, str]:
    from harness.workflow import agents as wf_agents
    from harness.workflow import definition

    saved = definition.load_saved(run_dir) or {}
    params = saved.get("parameters") or {}
    chain = wf_agents.chain_of((params.get("agents") or {}).get(slot) or {})
    if not chain:
        raise ValueError(f"the agent slot {slot!r} has no model chain in this run's plan")
    return chain[0]["route"], chain[0]["model"]


# Runs state ``name`` (an ``adapter`` state ``st``) of ``engine``'s run once, in a folder
# of its own under the run directory.
# Returns: The record the engine journals: status, detail, the outputs (paths relative to
#   the run directory), problems, and ``blocker`` (a blocker cause) when the entry could
#   not be started at all.
def run_state(engine: Any, name: str, st: Any, oid: str) -> dict:
    from harness.decide import ticket_doc

    run_dir = Path(engine.run_dir)
    base = run_dir / ENTRIES_DIR / oid[:16]
    workspace = base / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        route, model = _route_and_model(run_dir, st.agent)
    except ValueError as exc:
        return _refused(str(exc), "missing_context")
    return run_in(run_dir=run_dir, folder=base, entry=st.entry, entry_point=st.entry_point,
                  workspace=workspace, task_text=ticket_doc.render(engine.task),
                  route=route, model=model, config=engine.config, ticket_id=engine.tid,
                  state=name, record=engine._record, goal=engine.task.problem)


def _refused(detail: str, cause: str) -> dict:
    return {"status": "failed", "detail": detail, "outputs": [], "problems": [],
            "blocker": cause}


# Runs ``entry_point`` of ``entry`` in ``workspace`` for a run: its outputs, scratch and
# input files in ``folder`` (under ``run_dir``); its model requests on ``route`` and
# ``model`` through the run's proxy; its commands checked by the run's RiskChecker; each
# step recorded with ``record`` as strict adapter_* events for ``ticket_id`` and ``state``.
# Returns: The record described at run_state.
def run_in(*, run_dir: Path, folder: Path, entry: str, entry_point: str, workspace: Path,
           task_text: str, route: str, model: str, config, ticket_id: str, state: str,
           record, goal: str = "", controls: entry_run.Controls | None = None,
           stage: str = "build", builder_id: str | None = None) -> dict:
    from harness.record import events
    from harness.runtime import proxy as proxy_mod

    outputs_dir, scratch, inputs_dir = folder / "outputs", folder / "scratch", folder / "inputs"
    for d in (outputs_dir, scratch, inputs_dir):
        d.mkdir(parents=True, exist_ok=True)
    task = inputs_dir / "task.md"
    task.write_text(task_text, encoding="utf-8")
    proxy = proxy_mod._PROXY.get()
    if proxy is None:
        return _refused("the run has no model proxy for the entry", "tool_defect")
    broker_path = os.environ.get(broker.SOCKET_ENV, "")
    if not broker_path:
        return _refused("the entry broker is not running for this run", "tool_defect")
    checker = _risk_checker(run_dir, config)
    # Its model requests are a call on the run's budget like any agent's: admitted against
    # the stage's allowance before it starts, each request reserved and charged by the proxy
    # on the grant, the call settled at what the proxy recorded when it ends.
    import uuid

    from harness.record.budget import BudgetExceeded

    ledger = getattr(proxy.state, "ledger", None)
    call_id = f"entry-{entry}-{uuid.uuid4().hex[:12]}" if ledger is not None else ""
    if ledger is not None:
        try:
            ledger.admit(call_id=call_id, stage=stage, role="builder", model=model,
                         builder_id=builder_id)
        except BudgetExceeded as exc:
            return _refused(f"{entry} was not started: {exc}", "quota")

    def on_event(e: dict) -> None:
        kind = e.get("event")
        common = {"ticket_id": ticket_id, "state": state}
        if kind == "adapter_started":
            record(events.AdapterStarted(**common, **{
                k: e[k] for k in ("entry_id", "entry_point", "commit", "connection", "model",
                                  "grant_id")}))
        elif kind == "adapter_control":
            record(events.AdapterControl(**common, entry_id=entry, control=e["control"],
                                         reason=str(e.get("reason") or ""),
                                         grant_id=e["grant_id"]))
        elif kind == "adapter_finished":
            record(events.AdapterFinished(
                **common, entry_id=e["entry_id"], entry_point=e["entry_point"],
                status=e["status"], detail=e["detail"][:4000],
                outputs=[{**o, "path": _relative(o["path"], run_dir)} for o in e["outputs"]],
                problems=e["problems"], grant_id=e["grant_id"]))

    try:
        outcome = entry_run.run_entry(
            entry, entry_point, proxy_state=proxy.state,
            proxy_port=int(proxy.base_url.rsplit(":", 1)[1]), provider=route,
            workspace=workspace, outputs_dir=outputs_dir, scratch=scratch,
            inputs={"task": task}, connection=support.connection_of(route), model=model,
            checker=checker, broker_path=broker_path, goal=goal, controls=controls,
            call_id=call_id, on_event=on_event)
    except entry_run.EntryRefused as exc:
        return _refused(str(exc), "environment")
    finally:
        if ledger is not None:
            ledger.settle(call_id, cost=0.0, tokens=0, outcome="entry")
    return {"status": outcome.status, "detail": outcome.detail,
            "outputs": [{"name": o.name, "kind": o.kind, "sha256": o.sha256,
                         "path": _relative(str(o.path), run_dir)} for o in outcome.outputs],
            "problems": list(outcome.problems)}


def _relative(path: str, run_dir: Path) -> str:
    try:
        return Path(path).resolve().relative_to(run_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


# Returns: The run's RiskChecker: the same classifier and model check every agent's
#   commands go through, recording in the run's directory.
def _risk_checker(run_dir: Path, config):
    from harness.paths import harness_root
    from harness.runtime import risk_checker, risk_model

    model = (risk_model.caller(config=config,
                               config_path=harness_root() / "config" / "pipeline.yaml")
             if config is not None else None)
    return risk_checker.RiskChecker(Path(run_dir), model_caller=model)
