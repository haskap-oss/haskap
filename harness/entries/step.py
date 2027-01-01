# harness/entries/step.py
# Purpose: A host run's catalog entry step: runs the entry for the run (harness.entries.run)
#   with what the run already holds (its proxy, its risk checker, the broker its supervisor
#   started, the task as checked), records it on the run's audit, and returns the step's
#   record (run_in).
# Used by: harness.host.graph, scripts/live_steering.py.

from __future__ import annotations

import os
from pathlib import Path

from harness.entries import broker, support
from harness.entries import run as entry_run


def _refused(detail: str, cause: str, say: dict | None = None, moved_from: str = "") -> dict:
    return {"status": "failed", "detail": detail, "outputs": [], "problems": [],
            "blocker": cause, **({"detail_say": say} if say else {}),
            **({"moved_from": moved_from} if moved_from else {})}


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
# ``approval`` is the run's own approval mode ("": the one in Settings), which its senders on this
# computer ask by (harness.entries.senders).
# ``capabilities``, when given, are a person's saved agent's (harness.host.saved_agents): the
# host agent's tools narrowed to them (harness.entries.run.run_entry).
# ``team``, when given, answers a host agent that leads one (harness.host.lead.Team.handle), and
# ``tools`` are the custom entries a saved agent was given (harness.host.given_tools.Given); one
# of them, called while its agent works, runs ``within`` the agent's own admitted call (its id):
# what it uses is on that call, which already holds its share of the allowance.
# Returns: The record described at run_state (without its step); refused, naming why,
#   when an input is not one the entry point declares or is missing.
# Returns: The on_event a step gives its entry's run: each adapter_* event recorded with
#   ``record`` as the strict event of ``ticket_id`` and ``state`` (an output's path relative to
#   ``run_dir``); a control with no grant (a run's exposed port, a preview that cannot be
#   served) recorded with none. ``ended()`` is why the model requests of a run that failed ended, when they did
#   (_ended_on).
def recorder(record, *, ticket_id: str, state: str, entry: str, run_dir: Path, ended=None):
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
                             for c in e.get("connections") or ()],
                other_models=[str(x) for x in e.get("other_models") or ()]))
        elif kind == "adapter_control":
            record(events.AdapterControl(**common, entry_id=entry, control=e["control"],
                                         reason=str(e.get("reason") or ""),
                                         grant_id=str(e.get("grant_id") or "")))
        elif kind == "adapter_finished":
            record(events.AdapterFinished(
                **common, entry_id=e["entry_id"], entry_point=e["entry_point"],
                status=e["status"], detail=e["detail"][:4000],
                outputs=[{**o, "path": _relative(o["path"], run_dir)} for o in e["outputs"]],
                problems=e["problems"], grant_id=e["grant_id"], said=str(e.get("said") or ""),
                cause=str(e.get("cause") or "") or (ended() if ended is not None and e["status"] == "failed" else "")))
        elif kind == "adapter_signal":
            record(events.AdapterSignal(**common, entry_id=entry, **{
                k: e[k] for k in ("signal", "path", "change", "size", "lines_added",
                                  "lines_removed", "text", "tool", "step") if k in e}))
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
        elif kind == "adapter_cannot":
            record(events.AdapterCannot(**common, entry_id=entry, **{
                k: str(e.get(k) or "") for k in ("reason", "why", "done", "left")}))
        elif kind == "adapter_grant_revoked":
            record(events.AdapterGrantRevoked(**common, **{
                k: e[k] for k in ("entry_id", "grant_id", "grant_role", "use", "requests",
                                  "reason")}))

    return on_event


# Returns: Why the last model request on call ``call_id`` was not answered, as AdapterFinished.cause says it, by the proxy's
#   own record (ProxyState.ended_failure); "" when it was answered, or ended on nothing that is clear.
def _ended_on(state, call_id: str) -> str:
    from harness.subscription import classify

    ended = getattr(state, "ended_failure", None)
    kind = str(getattr(ended(call_id), "kind", "") or "") if ended is not None and call_id else ""
    return {classify.EXHAUSTED: "limit", classify.LIMITED: "limit", classify.RATE_UNKNOWN: "limit",
            classify.BOUND: "limit", classify.AUTH: "key", classify.OUTAGE: "network", classify.AMBIGUOUS: "network",
            classify.UNSUPPORTED: "not_offered"}.get(kind, "")


def run_in(*, run_dir: Path, folder: Path, entry: str, entry_point: str, workspace: Path,
           task_text: str, route: str, model: str, config, ticket_id: str, state: str,
           record, goal: str = "", controls: entry_run.Controls | None = None,
           stage: str = "build", builder_id: str | None = None,
           documents: Path | None = None, inputs: dict[str, Path] | None = None,
           runner=None, machine: str = "", second_model: str = "",
           workspace_skills: tuple = (), notes: str = "", timeout_s: int | None = None,
           cap: dict | None = None, stops: tuple[str, ...] = (),
           capabilities: frozenset[str] | None = None, as_check: bool = False,
           key_hosts: tuple[str, ...] = (), team=None, tools=None,
           within: str = "", target: str = "", project: str = "", approval: str = "", asked: str = "") -> dict:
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
    # (Whatever it was put together from, no agent is told one of the person's keys in its task.)
    from harness.record import redaction

    hide = redaction.hiding()
    notes_input, task_text = _notes(entry, hide(str(notes or "")), inputs_dir, hide(task_text))
    # (What is no text in it, handed on by a step before, a file's name for one, is told as \udcXX.)
    task.write_text(task_text, encoding="utf-8", errors="backslashreplace")
    named = {**named, **_target(entry, entry_point, target, task_text, inputs_dir)}
    proxy = proxy_mod._PROXY.get()
    if proxy is None:
        return _refused("the run has no model proxy for the entry", "tool_defect")
    broker_path = os.environ.get(broker.SOCKET_ENV, "")
    if not broker_path:
        return _refused("the entry broker is not running for this run", "tool_defect")
    checker = _risk_checker(run_dir, target)
    # Its model requests are a call on the run's budget like any agent's: admitted against
    # the stage's allowance before it starts, each request reserved and charged by the proxy
    # on the grant, the call settled at what the proxy recorded when it ends.
    import uuid

    from harness.record.budget import BudgetExceeded

    ledger = getattr(proxy.state, "ledger", None)
    call_id = within or (f"entry-{entry}-{uuid.uuid4().hex[:12]}" if ledger is not None else "")
    if within:
        ledger = None                   # (Held and settled by the agent's own step.)
    if tools is not None:
        tools.call_id = call_id
    if ledger is not None:
        try:
            ledger.admit(call_id=call_id, stage=stage, role="builder", model=model,
                         builder_id=builder_id)
        except BudgetExceeded as exc:
            return _refused(f"{entry} was not started: {exc}", "quota")
    # (On a call it shares with the agent that called it, or with two connections, it cannot be told whose request it was.)
    on_event = recorder(record, ticket_id=ticket_id, state=state, entry=entry, run_dir=run_dir,
                        ended=None if within or second_model else lambda: _ended_on(proxy.state, call_id))

    # (Which host agent ran a skill pack: its record of events is read for what it did.)
    host: list[str] = []
    words = redaction.hiding(ends=True)

    # Notes the host as it starts, and passes each event of the run on, no key in its words.
    def seen(e: dict) -> None:
        e = redaction.hidden_in(e, words)
        if e.get("event") == "adapter_started":
            host.append(str(e.get("host") or e.get("entry_id") or ""))
        on_event(e)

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
            project=project, person_asked=asked, **({"approval": approval} if approval else {}),
            call_id=call_id, on_event=seen,
            **({"runner": runner} if runner is not None else {}),
            **({"machine": machine} if machine else {}),
            **({"second": (second_model.split("/", 1)[0], second_model)}
               if second_model else {}),
            **({"workspace_skills": tuple(workspace_skills)} if workspace_skills else {}),
            **({"capabilities": frozenset(capabilities)} if capabilities is not None else {}),
            **({"as_check": True} if as_check else {}),
            # The services of the keys for runs given to the run (harness.runtime.run_keys).
            **({"key_hosts": tuple(key_hosts)} if key_hosts else {}),
            **({"team": team} if team is not None else {}),
            **({"tools": tools} if tools is not None else {}),
            steering=mailbox, timeout_s=timeout_s, cap=cap, stops=tuple(stops))
    except entry_run.EntryRefused as exc:
        # Its English for the run's record and models; its saying for the run page.
        return _refused(str(exc), "environment", exc.say, exc.moved_from)
    finally:
        if ledger is not None:
            ledger.settle(call_id, cost=0.0, tokens=0, outcome="entry")
    return {"status": outcome.status, "detail": outcome.detail,
            # The call its requests were made under (the run's proxy and ledger name it).
            "call_id": call_id, "host": host[-1] if host else "",
            "outputs": [{"name": o.name, "kind": o.kind, "sha256": o.sha256,
                         "path": _relative(str(o.path), run_dir)} for o in outcome.outputs],
            "outputs_dir": _relative(str(outputs_dir), run_dir),
            "problems": list(outcome.problems),
            # The agent's final words, and what it said of not doing the work (its tool
            # cannot_do_this): both its own words, read by harness.host.subcycle as data.
            **({"said": outcome.said} if outcome.said else {}),
            **({"cannot": dict(outcome.cannot)} if outcome.cannot else {}),
            # What the person is told beside its detail (sayings): said of a check too.
            **({"told": list(outcome.told)} if outcome.told else {})}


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
        path.write_text(notes + "\n", encoding="utf-8", errors="backslashreplace")
        return {"notes": path}, task_text
    return {}, f"{notes}\n\n---\n\n{task_text}"


# Returns: The "target" input of a run of ``entry_point`` of ``entry``, written in ``folder``: the
#   person's own app at ``given``, as they confirmed it ({} for one that takes none:
#   harness.entries.target.files).
def _target(entry: str, entry_point: str, given: str, text: str, folder: Path) -> dict[str, Path]:
    from harness.entries import registry
    from harness.entries import target as targets

    try:
        found = registry.get(entry)
    except ValueError:
        return {}
    point = next((p for p in found.manifest.entry_points if p.id == entry_point), None) \
        if found is not None else None
    return targets.files(found.manifest, point, given, text, folder) if point is not None else {}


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
    # (Its task and the person's app are given as themselves: run_in's task_text and target.)
    declared = {p.name for p in point.inputs if p.kind != "task" or p.name not in ("task", "target")}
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


# Returns: The run's RiskChecker: the same classifier every agent's commands go through,
#   recording in the run's directory; its safety model is given later, on the run's own
#   connection (_on_run_connection). The address of the person's app they confirmed (``app``) is no
#   new host to it.
def _risk_checker(run_dir: Path, app: str = ""):
    from harness.runtime import risk_checker

    return risk_checker.RiskChecker(Path(run_dir), model_caller=None,
                                    known_hosts=(app,) if app else ())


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
