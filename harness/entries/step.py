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
# The inputs its step declares that come from an earlier step a catalog entry did are
# given as named input folders: that entry run's outputs folder (inputs_for).
# Returns: The record the engine journals: status, detail, the outputs (paths relative to
#   the run directory), its outputs folder and step, problems, and ``blocker`` (a blocker
#   cause) when the entry could not be started at all.
def run_state(engine: Any, name: str, st: Any, oid: str) -> dict:
    from harness.decide import ticket_doc
    from harness.entries import registry

    run_dir = Path(engine.run_dir)
    base = run_dir / ENTRIES_DIR / oid[:16]
    found = registry.get(st.entry)
    m = found.manifest if found is not None else None
    from harness.entries.manifest import workspace_of

    if m is not None and workspace_of(m, st.entry_point) == "ro" \
            and getattr(engine, "repo", None):
        # An entry that only reads (a scanner, a research entry reading documents) is given
        # the run's working copy, which its adapter binds read-only.
        workspace = Path(engine.repo)
    else:
        workspace = base / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
    from harness.entries.manifest import calls_model

    if m is not None and not calls_model(m, st.entry_point):
        # It calls no model (its entry, or this entry point of it), so it needs no model chain.
        route, model = "", ""
    else:
        try:
            route, model = _route_and_model(run_dir, st.agent)
        except ValueError as exc:
            return _refused(str(exc), "missing_context")
    point = next((p for p in m.entry_points if p.id == st.entry_point), None) \
        if m is not None else None
    try:
        named = inputs_for(engine, st, point) if point is not None else {}
    except ValueError as exc:
        return {**_refused(str(exc), "missing_context"), "step": st.step}
    rec = run_in(run_dir=run_dir, folder=base, entry=st.entry, entry_point=st.entry_point,
                 workspace=workspace, task_text=ticket_doc.render(engine.task),
                 route=route, model=model, config=engine.config, ticket_id=engine.tid,
                 state=name, record=engine._record, goal=engine.task.problem, inputs=named)
    # Its step, so a later step that takes its outputs finds this run (inputs_for).
    return {**rec, "step": st.step}


# Returns: The named input folders state ``st`` (entry point ``point``) of ``engine``'s run
#   is given: for each input its step declares (the run's step table,
#   harness.loop.steps.info: kind, from, required, and optionally the input's name) that
#   comes from an earlier step a catalog entry did, the outputs folder of that step's
#   latest entry run, under the entry point's input it is for (input_name). An input from
#   the task, or from an agent step (whose files are in the run's working copy, which a
#   read-only entry is given as its workspace), names no folder.
# Errors: ValueError when a required input's entry run has no outputs folder, or no input
#   of the entry point takes it.
def inputs_for(engine: Any, st: Any, point) -> dict[str, Path]:
    from harness.loop import steps as loop_steps

    run_dir = Path(engine.run_dir).resolve()
    runs = [r for r in ((getattr(engine, "facts", None) or {}).get("entry_runs") or {}).values()
            if isinstance(r, dict)]
    out: dict[str, Path] = {}
    table = loop_steps.info(engine, st) if getattr(engine, "phase", None) is not None else {}
    for ref in table.get("inputs") or ():
        if not isinstance(ref, dict):
            continue
        src = str(ref.get("from") or "task")
        if src == "task":
            continue
        rec = next((r for r in reversed(runs) if r.get("step") == src), None)
        if rec is None:
            continue
        folder = (run_dir / str(rec.get("outputs_dir") or "")).resolve() \
            if rec.get("outputs_dir") else None
        if folder is None or run_dir not in folder.parents or not folder.is_dir():
            if ref.get("required", True):
                raise ValueError(f"step {src} left no outputs folder for {st.step or 'it'}")
            continue
        name = input_name(point, str(ref.get("kind") or ""), str(ref.get("name") or ""))
        if name in out and out[name] != folder:
            raise ValueError(f"two earlier steps would both be its {name!r} input")
        out[name] = folder
    return out


# Returns: The name of the input of entry point ``point`` that takes a folder of ``kind``
#   from an earlier step: ``wanted`` when it names one; else the one input (other than the
#   task) of that kind, or a kind it satisfies; else its one input of files (a folder of
#   any files).
# Errors: ValueError when no input, or more than one, could take it.
def input_name(point, kind: str, wanted: str = "") -> str:
    from harness.entries import kinds as artifacts
    from harness.entries.manifest import LIBRARY_INPUT

    # (Never its input of files from the person's Library: only Library items go there.)
    ports = [p for p in point.inputs if p.kind != "task" and p.name != LIBRARY_INPUT]
    if wanted:
        if not any(p.name == wanted for p in ports):
            raise ValueError(f"{point.id} has no input {wanted!r}")
        return wanted
    for pick in ([p for p in ports if artifacts.satisfies(kind, p.kind)],
                 [p for p in ports if p.kind == "files"]):
        if len(pick) == 1:
            return pick[0].name
        if len(pick) > 1:
            raise ValueError(f"{point.id} has inputs {', '.join(p.name for p in pick)}: the "
                             "step must name which one takes its input")
    raise ValueError(f"{point.id} takes no folder of {artifacts.words(kind) if kind else 'files'}")


def _refused(detail: str, cause: str, say: dict | None = None) -> dict:
    return {"status": "failed", "detail": detail, "outputs": [], "problems": [],
            "blocker": cause, **({"detail_say": say} if say else {})}


# Runs ``entry_point`` of ``entry`` in ``workspace`` for a run: its outputs, scratch and
# input files in ``folder`` (under ``run_dir``); ``inputs`` maps names of the entry point's
# declared inputs to folders (or files) it is given (an earlier step's outputs folder,
# bound read-only by its adapter), and ``documents``, when given, is the same as
# inputs["documents"]; its model requests on ``route`` and
# ``model`` through the run's proxy; its commands checked by the run's RiskChecker; each
# step recorded with ``record`` as strict adapter_* events for ``ticket_id`` and ``state``;
# ``runner``, when given, is the Runner run_entry uses instead of the adapter's own (an
# extracted agent's: harness.host.extracted.Runner); ``second_model``, when given, is a
# second connection's "route/model" for an entry that takes two (its requests on a grant
# of its own, on the same admitted call: the same budget).
# ``notes``, when given, are project notes from Haskap's memory, given as _notes says.
# ``timeout_s``, ``cap`` and ``stops`` are its step's modifiers (harness.host.modifiers: a time
# limit, a spending cap, holds after its own steps), given to run_entry; every step has a
# steering mailbox for its notes (harness.entries.steering, step ``state`` of ``run_dir``).
# ``workspace_skills``, when given, are skills an earlier host step wrote into the working
# copy, already copied read-only by Haskap (harness.host.workspace_skills): (name, folder)
# pairs a host agent is offered as a skill pack's are.
# ``capabilities``, when given, are a person's saved agent's (harness.host.saved_agents): the
# host agent's tools narrowed to them (harness.entries.run.run_entry).
# Returns: The record described at run_state (without its step); refused, naming why,
#   when an input is not one the entry point declares or is missing.
# Returns: The on_event a step gives its entry's run: each adapter_* event recorded with
#   ``record`` as the strict event of ``ticket_id`` and ``state`` (an output's path relative to
#   ``run_dir``); a control with no grant (a run's exposed port, a preview that cannot be
#   served) recorded with none.
def recorder(record, *, ticket_id: str, state: str, entry: str, run_dir: Path):
    from harness.record import events

    def on_event(e: dict) -> None:
        kind = e.get("event")
        common = {"ticket_id": ticket_id, "state": state}
        if kind == "adapter_started":
            record(events.AdapterStarted(**common, **{
                k: e[k] for k in ("entry_id", "entry_point", "commit", "connection", "model",
                                  "grant_id")}, host=str(e.get("host") or ""),
                host_commit=str(e.get("host_commit") or ""),
                connections=[{k: str(c.get(k) or "") for k in
                              ("connection", "model", "grant_id", "agent")}
                             for c in e.get("connections") or ()]))
        elif kind == "adapter_control":
            record(events.AdapterControl(**common, entry_id=entry, control=e["control"],
                                         reason=str(e.get("reason") or ""),
                                         grant_id=str(e.get("grant_id") or "")))
        elif kind == "adapter_finished":
            record(events.AdapterFinished(
                **common, entry_id=e["entry_id"], entry_point=e["entry_point"],
                status=e["status"], detail=e["detail"][:4000],
                outputs=[{**o, "path": _relative(o["path"], run_dir)} for o in e["outputs"]],
                problems=e["problems"], grant_id=e["grant_id"]))
        elif kind == "adapter_signal":
            record(events.AdapterSignal(**common, entry_id=entry, **{
                k: e[k] for k in ("signal", "path", "change", "size", "lines_added",
                                  "lines_removed", "text", "tool") if k in e}))
        elif kind == "adapter_steering":
            record(events.AdapterSteering(
                **common, entry_id=entry, note_id=str(e["note_id"]), text=str(e["text"]),
                by=e["by"], posted=str(e.get("posted") or ""), via=e["via"],
                request_id=str(e.get("request_id") or ""),
                grant_id=str(e.get("grant") or ""), point=str(e.get("point") or "")))
        elif kind == "adapter_question":
            record(events.AdapterQuestion(
                **common, entry_id=entry, question_id=str(e["question_id"]),
                status=e["status"], question=str(e.get("question") or ""),
                choices=[str(c) for c in e.get("choices") or ()],
                answer=str(e.get("answer") or ""),
                choice=e.get("choice") if isinstance(e.get("choice"), int) else None,
                by=str(e.get("by") or ""), why=str(e.get("why") or ""),
                grant_id=str(e.get("grant_id") or "")))
        elif kind == "adapter_grant_revoked":
            record(events.AdapterGrantRevoked(**common, **{
                k: e[k] for k in ("entry_id", "grant_id", "grant_role", "use", "requests",
                                  "reason")}))

    return on_event


def run_in(*, run_dir: Path, folder: Path, entry: str, entry_point: str, workspace: Path,
           task_text: str, route: str, model: str, config, ticket_id: str, state: str,
           record, goal: str = "", controls: entry_run.Controls | None = None,
           stage: str = "build", builder_id: str | None = None,
           documents: Path | None = None, inputs: dict[str, Path] | None = None,
           runner=None, machine: str = "", second_model: str = "",
           workspace_skills: tuple = (), notes: str = "", timeout_s: int | None = None,
           cap: dict | None = None, stops: tuple[str, ...] = (),
           capabilities: frozenset[str] | None = None, as_check: bool = False) -> dict:
    from harness.runtime import proxy as proxy_mod

    named = {**{str(k): Path(v) for k, v in (inputs or {}).items()},
             **({"documents": Path(documents)} if documents else {})}
    why = _inputs_problem(entry, entry_point, named)
    if why:
        return _refused(why, "missing_context")

    outputs_dir, scratch, inputs_dir = folder / "outputs", folder / "scratch", folder / "inputs"
    for d in (outputs_dir, scratch, inputs_dir):
        d.mkdir(parents=True, exist_ok=True)
    task = inputs_dir / "task.md"
    notes_input, task_text = _notes(entry, notes, inputs_dir, task_text)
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
    on_event = recorder(record, ticket_id=ticket_id, state=state, entry=entry,
                        run_dir=run_dir)

    # Its safety checks' grants are recorded with the entry's own (adapter_grant_revoked).
    _on_run_connection(checker, proxy, route, model, call_id, entry, on_event)

    from harness.entries import steering

    mailbox = steering.Mailbox(run_dir, step=state, entry_id=entry)
    try:
        outcome = entry_run.run_entry(
            entry, entry_point, proxy_state=proxy.state,
            proxy_port=int(proxy.base_url.rsplit(":", 1)[1]), provider=route,
            workspace=workspace, outputs_dir=outputs_dir, scratch=scratch,
            inputs={"task": task, **named, **notes_input},
            connection=support.connection_of(route), model=model,
            checker=checker, broker_path=broker_path, goal=goal, controls=controls,
            call_id=call_id, on_event=on_event,
            **({"runner": runner} if runner is not None else {}),
            **({"machine": machine} if machine else {}),
            **({"second": (second_model.split("/", 1)[0], second_model)}
               if second_model else {}),
            **({"workspace_skills": tuple(workspace_skills)} if workspace_skills else {}),
            **({"capabilities": frozenset(capabilities)} if capabilities is not None else {}),
            **({"as_check": True} if as_check else {}),
            steering=mailbox, timeout_s=timeout_s, cap=cap, stops=tuple(stops))
    except entry_run.EntryRefused as exc:
        # Its English for the run's record and models; its saying for the run page.
        return _refused(str(exc), "environment", exc.say)
    finally:
        if ledger is not None:
            ledger.settle(call_id, cost=0.0, tokens=0, outcome="entry")
    return {"status": outcome.status, "detail": outcome.detail,
            "outputs": [{"name": o.name, "kind": o.kind, "sha256": o.sha256,
                         "path": _relative(str(o.path), run_dir)} for o in outcome.outputs],
            "outputs_dir": _relative(str(outputs_dir), run_dir),
            "problems": list(outcome.problems)}


# Project notes from Haskap's memory (harness.memory.notes_for) for ``entry``, given in the form
#   it reads: a host agent (or a skill pack, run on one) gets them as the "notes" input, a file
#   in the step's inputs folder, which its adapter gives it as its own notes file outside the
#   working copy (Claude Code's CLAUDE.md as an appended system prompt file, Codex's and
#   OpenCode's AGENTS.md in their own configuration); any other entry gets them before its task.
#   The working copy is never written, so the notes can be in no change, candidate or branch.
# Returns: ({"notes": path} or {}, the task text).
def _notes(entry: str, notes: str, inputs_dir: Path, task_text: str) -> tuple[dict, str]:
    notes = str(notes or "").strip()
    if not notes:
        return {}, task_text
    from harness.entries import registry

    try:
        found = registry.get(entry)
    except ValueError:
        found = None
    kind = getattr(getattr(found, "manifest", None), "kind", "")
    if kind in ("host-agent", "skill-pack"):
        path = inputs_dir / "notes.md"
        path.write_text(notes + "\n", encoding="utf-8")
        return {"notes": path}, task_text
    return {}, f"{notes}\n\n---\n\n{task_text}"


# Returns: Why the named inputs ``named`` cannot be given to ``entry_point`` of ``entry``
#   ("" when they can): each must be an input it declares (never the task, which run_in
#   writes) and must exist. An entry that is not listed is left to run_entry to refuse.
def _inputs_problem(entry: str, entry_point: str, named: dict[str, Path]) -> str:
    if not named:
        return ""
    from harness.entries import registry

    try:
        found = registry.get(entry)
    except ValueError:
        found = None
    point = next((p for p in found.manifest.entry_points if p.id == entry_point), None) \
        if found is not None else None
    if point is None:
        return ""
    declared = {p.name for p in point.inputs if p.kind != "task"}
    for name, path in named.items():
        if name not in declared:
            return (f"{found.manifest.name}'s {entry_point} takes no input {name!r} (it takes "
                    f"{', '.join(sorted(declared)) or 'none but the task'})")
        if not path.exists():
            return f"its {name} input {path} does not exist"
    return ""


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


# Gives ``checker`` (the run's RiskChecker) its safety model when it has none (a run with no
# saved-profile caller: a host run): a small model on the run's own connection ``route``
# (risk_model.small_model, else the run's ``model``), asked through the run's ``proxy`` on
# grants of the step's admitted call ``call_id``, so its requests are on the run's budget and
# in the proxy's records like the entry's own; each grant's revocation is passed to
# ``on_event`` (an adapter_grant_revoked event; None for none). A checker that has one, or
# is not a RiskChecker (a test's stand-in), or a step with no connection, is left as it is.
def _on_run_connection(checker, proxy, route: str, model: str, call_id: str,
                       agent: str, on_event=None) -> None:
    from harness.runtime import risk_checker, risk_model

    if not isinstance(checker, risk_checker.RiskChecker) or checker.model_caller is not None \
            or not route:
        return
    checker.model_caller = risk_model.RunConnectionCaller(
        state=proxy.state, base_url=proxy.base_url, route=route,
        model=risk_model.small_model(route, model), call_id=call_id, agent=agent,
        on_revoked=on_event)
