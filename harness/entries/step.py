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


# Runs state ``name`` (an ``adapter`` state ``st``) of ``engine``'s run once.
# Returns: The record the engine journals: status, detail, the outputs (paths relative to
#   the run directory), problems, the grant id, and ``blocker`` (a blocker cause) when the
#   entry could not be started at all.
def run_state(engine: Any, name: str, st: Any, oid: str) -> dict:
    from harness.decide import ticket_doc
    from harness.record import events
    from harness.runtime import proxy as proxy_mod

    run_dir = Path(engine.run_dir)
    base = run_dir / ENTRIES_DIR / oid[:16]
    workspace, outputs_dir, scratch, inputs_dir = (base / "workspace", base / "outputs",
                                                   base / "scratch", base / "inputs")
    for d in (workspace, outputs_dir, scratch, inputs_dir):
        d.mkdir(parents=True, exist_ok=True)
    task = inputs_dir / "task.md"
    task.write_text(ticket_doc.render(engine.task), encoding="utf-8")

    def refused(detail: str, cause: str) -> dict:
        return {"status": "failed", "detail": detail, "outputs": [], "problems": [],
                "grant_id": "", "blocker": cause}

    proxy = proxy_mod._PROXY.get()
    if proxy is None:
        return refused("the run has no model proxy for the entry", "tool_defect")
    broker_path = os.environ.get(broker.SOCKET_ENV, "")
    if not broker_path:
        return refused("the entry broker is not running for this run", "tool_defect")
    try:
        route, model = _route_and_model(run_dir, st.agent)
    except ValueError as exc:
        return refused(str(exc), "missing_context")
    checker = _risk_checker(engine)

    def on_event(e: dict) -> None:
        kind = e.get("event")
        common = {"ticket_id": engine.tid, "state": name}
        if kind == "adapter_started":
            engine._record(events.AdapterStarted(**common, **{
                k: e[k] for k in ("entry_id", "entry_point", "commit", "connection", "model",
                                  "grant_id")}))
        elif kind == "adapter_control":
            engine._record(events.AdapterControl(**common, entry_id=st.entry,
                                                 control=e["control"],
                                                 reason=str(e.get("reason") or ""),
                                                 grant_id=e["grant_id"]))
        elif kind == "adapter_finished":
            engine._record(events.AdapterFinished(
                **common, entry_id=e["entry_id"], entry_point=e["entry_point"],
                status=e["status"], detail=e["detail"][:4000],
                outputs=[{**o, "path": _relative(o["path"], run_dir)} for o in e["outputs"]],
                problems=e["problems"], grant_id=e["grant_id"]))

    try:
        outcome = entry_run.run_entry(
            st.entry, st.entry_point, proxy_state=proxy.state,
            proxy_port=int(proxy.base_url.rsplit(":", 1)[1]), provider=route,
            workspace=workspace, outputs_dir=outputs_dir, scratch=scratch,
            inputs={"task": task}, connection=support.connection_of(route), model=model,
            checker=checker, broker_path=broker_path, goal=engine.task.problem,
            on_event=on_event)
    except entry_run.EntryRefused as exc:
        return refused(str(exc), "environment")
    return {"status": outcome.status, "detail": outcome.detail,
            "outputs": [{"name": o.name, "kind": o.kind, "sha256": o.sha256,
                         "path": _relative(str(o.path), run_dir)} for o in outcome.outputs],
            "problems": list(outcome.problems), "grant_id": ""}


def _relative(path: str, run_dir: Path) -> str:
    try:
        return Path(path).resolve().relative_to(run_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


# Returns: The run's RiskChecker: the same classifier and model check every agent's
#   commands go through, recording in the run's directory.
def _risk_checker(engine: Any):
    from harness.paths import harness_root
    from harness.runtime import risk_checker, risk_model

    model = (risk_model.caller(config=engine.config,
                               config_path=harness_root() / "config" / "pipeline.yaml")
             if engine.config is not None else None)
    return risk_checker.RiskChecker(Path(engine.run_dir), model_caller=model)
