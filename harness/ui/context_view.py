# harness/ui/context_view.py
# Purpose: Reads a loop run's context, standing and loop events for the Context section, Activity and Graph.
# Used by: harness.ui.reader, harness.ui.server, harness.ui.story, harness.ui.execution,
#   harness.ui.composition, and 3 other modules.
#
# What a long run is working from, and how far it has got, read from its records only:
# the Context section of an agent's details, the Activity words for loop and context
# events, the Graph's small annotations and the run's loop strip. Sources: the run state
# (state/index.jsonl and its versions, harness.loop.state: goal, workflow state and
# milestone, the work ledger, blockers); the audit log's loop and context events
# (checkpoints, briefs supplied, sessions continued, context condensed, handoffs,
# restores after a restart, and each call's context size as the runtime reported it, or
# Haskap's estimate, or nothing); the briefs as sent (loop/briefs/<sha256>.txt),
# redacted when shown; and for a composed plan, the loop's place in it
# (harness.ui.composition), with the loop's request count from the run's request ledger
# when asked (harness.subscription.request_ledger). Progress is said as verified items and the current blocker,
# never as a percentage. Request counts and subscription quota are never presented as
# context. Haskap cannot see a runtime's own internal context and says so.
# Nothing here asks a model, starts a tool or writes a record.

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from harness.record import events
from harness.ui import pause_words

# What Haskap cannot see, said once in every Context section.
UNSEEN = ("Haskap sees what it supplied and what the runtime reports. The runtime's own "
          "internal context (its system additions, tool results it keeps, compaction "
          "summaries) is not visible.")

# The events read here. ``context_supplied`` and ``context_usage`` are for the
# Context section only; the rest are Activity lines too.
CONTEXT_EVENTS = ("context_supplied", "context_condensed", "session_continued",
                  "context_restored", "handoff_supplied", "context_usage", "state_checkpoint",
                  "operation_ambiguous")
LOOP_EVENTS = ("loop_started", "loop_decision", "loop_outcome", "ledger_verified",
               "ledger_finding", "repair_requested", "stall_diagnosed", "measurement",
               "loop_handoff")
# The events Activity has a line for (``activity_words``).
ACTIVITY_EVENTS = frozenset({
    "loop_started", "loop_decision", "loop_outcome", "state_checkpoint", "ledger_verified",
    "ledger_finding", "repair_requested", "stall_diagnosed", "measurement",
    "context_condensed", "session_continued", "context_restored", "handoff_supplied",
    "operation_ambiguous", "resume_take_up", "loop_handoff"})
# A checkpoint written on every transition is the decision's own record: the
# decision's line says it. Checkpoints for anything else are their own line.
_QUIET_CHECKPOINTS = frozenset({"transition", "start"})
# The records a "limit" checkpoint's cause is read from (harness.ui.pause_words).
_PAUSE_EVENTS = ("request_limit_paused", "state_checkpoint")

_SHA = re.compile(r"[0-9a-f]{64}")

# The runtime that reported (or did not report) a context, by the name on its card.
RUNTIME = {"claude-code": "Claude Code", "claude": "Claude Code", "glm-coding": "Claude Code",
           "codex": "Codex", "openai": "Codex", "chatgpt": "Codex",
           "kimi-code": "Kimi Code", "kimi": "Kimi Code", "kimi-code-signin": "Kimi Code",
           "api": "the API runtime", "sdk": "the API runtime", "openhands": "the API runtime"}

OUTCOME_WORDS = {
    "completed": "Completed",
    "negative_result": "Valid negative result",
    "target_unmet": "Target not met",
    "resources_exhausted": "Bounds reached",
    "external_blocker": "Blocked by something outside the run",
}


# Returns the blueprint's own title for a loop outcome, or "".
def bp_outcome(blueprint: str, kind: str) -> str:
    from harness.workflow import blueprints as bp

    return bp.outcome_title(blueprint, kind, "") if blueprint else ""


FINAL_CHECKS_FAILED = "Final checks failed"


# Returns a loop outcome in words: the blueprint's own title for it where it has one
# (Diagnose and repair's negative result: "Not reproduced"), else OUTCOME_WORDS. A loop
# whose outcome is resources_exhausted or external_blocker with status escalated_gate
# (it met its bar and Haskap's final checks refused it) reads FINAL_CHECKS_FAILED.
def outcome_words(kind: str, blueprint: str = "", status: str = "", detail: str = "") -> str:
    from harness.loop.steps import UNVERIFIED_WORD
    from harness.workflow import blueprints as bp

    if status == "escalated_gate" and kind in ("resources_exhausted", "external_blocker"):
        return FINAL_CHECKS_FAILED
    if kind == "external_blocker" and str(detail or "").startswith(UNVERIFIED_WORD + ": "):
        # Agent steps whose review could not verify the work (harness.loop.steps).
        return UNVERIFIED_WORD

    return bp.outcome_title(blueprint, kind, OUTCOME_WORDS.get(kind, kind)) if blueprint \
        else OUTCOME_WORDS.get(kind, kind)
CHECKPOINT_WHY = {
    "transition": "after a step", "session_change": "before a new session",
    "before_handoff": "before a handoff to another model", "pause": "when you paused the run",
    "limit": "at a usage limit", "stop": "as the loop stopped",
    "milestone": "after a verified milestone", "start": "when the loop started",
    "resume": "when the run resumed",
}
SESSION_WHY = {
    "milestone": "for the next milestone", "revision": "for a revision",
    "context_threshold": "because its context was getting full",
    "thread_lost": "because its earlier session could not be continued",
    "model_change": "on another model",
}
DETECTOR_WORDS = {
    "premature_completion": "Completion rejected",
    "placeholder": "Placeholder found",
    "scope_change": "Scope changed",
    "unsupported_claim": "Claim without evidence",
    "repeat_no_change": "Repeated attempt refused",
    "rubric_unmet": "Below the agreed criteria",
    "constraint_lost": "Constraint broken",
    # (harness.loop.blocks.) A record that files either as unsupported_claim
    # is told apart by its words (finding_words).
    "review_finding": "Review finding, evidence reproduced",
    "check_failed": "Check failed",
}
# A reviewer's block by what Haskap's re-run of its witness recorded: only a
# reproduced witness makes it evidence; anything else leaves the reviewer's account.
WITNESS_WORDS = {
    "reproduced": "Haskap re-ran its witness on {on} and it failed as the reviewer claimed",
    "witness_passed": ("its witness passed when Haskap re-ran it on {on}, so the block rests "
                       "on the reviewer's account"),
    "inconclusive": ("Haskap's re-run of its witness on {on} was inconclusive, so the block "
                     "rests on the reviewer's account"),
    "": "it gave no witness Haskap could re-run, so the block rests on the reviewer's account",
}
STALL_WORDS = {
    "missing_context": "missing input", "tool_defect": "a Haskap tool defect",
    "environment": "environment problem", "quota": "a usage limit",
    "strategy": "the approach is not working", "model_output": "the model's output",
    "final_checks": "the final checks failed",
}
BY_WORDS = {"haskap:tests": "Haskap's tests", "haskap:measure": "Haskap's measurement",
            "haskap:records": "the run's records", "haskap:citations": "Haskap's citation check"}


# ---------------------------------------------------------------- reading

# Returns the run's raw audit rows (reader._raw_audit).
def _raw(run_dir: Path) -> list[dict]:
    from harness.ui import reader

    return reader._raw_audit(Path(run_dir))


# Returns the audit records of the given event names, parsed, with their index in the
# log; a line this version cannot parse is left out.
def _typed(raw: Iterable[dict], names: Iterable[str]) -> list[tuple[int, events.AuditEvent]]:
    want = set(names)
    out = []
    for i, rec in enumerate(raw):
        if not isinstance(rec, dict) or rec.get("event") not in want:
            continue
        try:
            out.append((i, events.parse(rec)))
        except events.UnreadableEvent:
            continue
    return out


# Returns the newest run-state version the supervisor wrote (harness.loop.state.latest),
# or None for no loop or nothing readable (any error reads as None). A version whose
# recorded sha256 does not match its bytes is not used (that check is loop_state's).
def latest_state(run_dir: Path) -> dict | None:
    try:
        from harness.loop import state as loop_state
    except ImportError:
        loop_state = None
    if loop_state is not None and hasattr(loop_state, "latest"):
        try:
            got = loop_state.latest(Path(run_dir))
        except Exception:  # noqa: BLE001 - a damaged state is shown as absent, never guessed at
            return None
        return got if isinstance(got, dict) else None
    return None


# Returns an event's ts as ISO text ("" when it has none).
def _ts(e: events.AuditEvent) -> str:
    return e.ts.isoformat() if getattr(e, "ts", None) else ""


# Returns an event's role as a string (an enum's value when it is one).
def _role(e: Any) -> str:
    r = getattr(e, "role", "")
    return str(getattr(r, "value", r) or "")


# Returns an agent by the name the run page gives its role ("Builder"), or by its label
# when that says more ("Builder B", "Builder (lead-x)"); "An agent" without either.
def agent_name(agent: str, role: str = "") -> str:
    from harness.ui import reader
    from harness.ui import troubleshooting as ts

    named = reader.ROLE_NAME.get(role) or ""
    if not agent:
        return named or "An agent"
    pretty = ts._pretty(agent)
    if not named or pretty.lower().startswith(named.lower()):
        return pretty if pretty.lower() != " ".join(role.split("_")) else named
    return f"{named} ({agent})"


# Returns a function (agent, role) -> name that names agents as the run's graph and
# report do (run_graph._Names over the saved definition), mapping a loop key of one team
# slot to that slot; agent_name where it names none, or when the names cannot be built.
def names_of(run_dir: Path, raw: list[dict] | None = None) -> Callable[[str, str], str]:
    from harness.ui import reader
    from harness.ui.run_graph import _Names

    raw = _raw(Path(run_dir)) if raw is None else raw
    try:
        names = _Names(raw, reader.reader_workflow(Path(run_dir)))
    except Exception:  # noqa: BLE001 - names are a courtesy; the labels stand in
        return agent_name

    keys = _plan_keys(Path(run_dir))

    # Returns one agent's name (see names_of).
    def name(agent: str, role: str) -> str:
        if not agent:
            return agent_name(agent, role)
        slots = keys.get(agent) or []
        if len(slots) == 1:          # the loop's key for one team slot: that slot's name
            agent = slots[0]
        return names.agent(agent, "") or agent_name(agent, role)
    return name


# Rewrites a live view's loop entries in Activity with the agents' names as the graph
# gives them (the timeline is built without the run's definition), and a loop builder
# call's result (_answer_calls).
# Returns: the same view, changed in place.
def with_names(view: dict, run_dir: Path) -> dict:
    loop = [o for o in view.get("timeline") or [] if o.get("event") == "loop"]
    if not loop:
        return view
    raw = _raw(Path(run_dir))
    typed = dict(_typed(raw, ACTIVITY_EVENTS | {"chain_transition", *_WITNESS_EVENTS,
                                                *_PAUSE_EVENTS}))
    # Earlier records a sentence may name: a connection's change, a finding sent
    # back, the pause a checkpoint was saved at.
    name = names_of(run_dir, raw)
    blueprint = _blueprint_of(sorted(typed.items()))
    # Each loop's own state words (a composed plan runs several).
    by_bp: dict[str, dict[str, str]] = {}

    # Returns (and caches) the state words of blueprint bp's loop.
    def labels_of(bp: str) -> dict[str, str]:
        if bp not in by_bp:
            by_bp[bp] = state_labels(_plan_spec(Path(run_dir), bp), bp) if bp else {}
        return by_bp[bp]
    for o in loop:
        e = typed.get(o.get("record"))
        if e is None or o.get("loop_event") == "measurement":
            continue
        before = [x for i, x in typed.items() if i < o["record"]
                  and x.EVENT in ("chain_transition", "ledger_finding", "measurement",
                                  *_WITNESS_EVENTS, *_PAUSE_EVENTS)]
        labels = labels_of(getattr(e, "blueprint", "") or blueprint)
        said = activity_words(e, name=name, previous=before, run_dir=Path(run_dir),
                              label=lambda s, labels=labels: labels.get(s) or _humane(s))
        if said and e.EVENT == "loop_outcome":
            said = _handed_on_to(e, [x for i, x in sorted(typed.items()) if i > o["record"]], said)
        o["words"] = said or o["words"]
    if blueprint:
        _answer_calls(view, raw, _plan_spec(Path(run_dir), blueprint))
    return view


# A loop agent's structured answer (its state's schema), in words.
SCHEMA_WORDS = {
    "PreregistrationOut": "its design (preregistration)", "MilestonesOut": "its milestones",
    "InterpretationOut": "its interpretation", "CritiqueOut": "its critique",
    "EvaluationOut": "its evaluation", "ReportOut": "its report", "QuestionsOut": "its questions",
    "ResearchFindingsOut": "its findings", "SupportOut": "its verdicts on the claims",
}


# Sets the result of each finished loop builder call that answered its state's question
# (Haskap asks for the structured answer on a read-only snapshot of its commit) to what
# it gave ("its design (preregistration)") and the commit, instead of a build that
# changed nothing.
# Side effects: Changes view's timeline entries in place.
def _answer_calls(view: dict, raw: list[dict], loop_spec: dict | None) -> None:
    states = (loop_spec or {}).get("states") or {}
    typed = [e for _, e in _typed(raw, ("loop_decision", "context_supplied"))]
    for o in view.get("timeline") or []:
        if o.get("kind") != "agent" or o.get("role") != "builder" or o.get("result") or not o.get("end"):
            continue
        end = o["end"]
        nxt = next((e for e in typed if e.EVENT == "loop_decision" and _ts(e) >= end), None)
        st = states.get(getattr(nxt, "from_state", "")) if nxt is not None else None
        schema = (st or {}).get("schema") if isinstance(st, dict) else None
        if not schema:
            continue
        sup = next((e for e in typed if e.EVENT == "context_supplied" and _ts(e) >= end
                    and _role(e) == "builder" and getattr(e, "commit", "")), None)
        o["result"] = {"answer": SCHEMA_WORDS.get(schema, "its answer"),
                       "commit": str(getattr(sup, "commit", "") or "")[:10]}


# Returns a model's display name (resolve.model_name), or the part after "/" when the
# lookup fails ("" for no ref).
def _model(ref: str) -> str:
    if not ref:
        return ""
    from harness.workflow import resolve

    try:
        return resolve.model_name(ref)
    except Exception:  # noqa: BLE001 - a name is a courtesy; the id stands in
        return ref.split("/", 1)[-1]


# Returns a route's connection name (troubleshooting.connection_of), or "".
def _connection(route: str) -> str:
    if not route:
        return ""
    from harness.ui import troubleshooting as ts

    return ts.connection_of(route)


# Returns an integer with thousands separators.
def _n(x: int | None) -> str:
    return f"{int(x):,}"


# Joins ids as "a, b and c", at most cap of them, then "and N more" ("" for none).
def _ids(ids: Iterable[str], cap: int = 6) -> str:
    ids = [str(i) for i in ids if i]
    if not ids:
        return ""
    head = ids[:cap]
    said = head[0] if len(head) == 1 else ", ".join(head[:-1]) + " and " + head[-1]
    return said + (f" and {len(ids) - cap} more" if len(ids) > cap else "")


# Returns a blueprint's display name, or the id when the catalogue does not hold it. The
#   agent steps are named by the saved definition of run_dir when given (composed.name_of:
#   Haskap's own workflow by its name), else composed.NAME.
def _blueprint_name(bid: str, run_dir: Path | None = None) -> str:
    from harness.workflow import blueprints as bp
    from harness.workflow import composed

    if bid == composed.COMPONENT:
        if run_dir is None:
            return composed.NAME
        from harness.ui import reader

        return composed.name_of((reader.reader_workflow(Path(run_dir)) or {}).get("parameters"))
    try:
        return bp.blueprint(bid).name
    except Exception:  # noqa: BLE001 - an id this catalogue does not hold is shown as recorded
        return bid


# Returns seconds in words ("2 h", "1 h 5 min", "3 min", "40 s"), or "" when not a number.
def _duration(seconds: Any) -> str:
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return ""
    if s >= 3600 and s % 3600 == 0:
        return f"{s // 3600} h"
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    if s >= 60:
        return f"{s // 60} min"
    return f"{s} s"


# ------------------------------------------------------------ size words

# Returns a call's context size as it may honestly be said: reported by the runtime
# (with the window when known), an estimate from the characters Haskap supplied, or
# "Not reported by this runtime". Never a request count or a quota.
def size_words(usage: dict | None) -> str:
    u = usage or {}
    runtime = RUNTIME.get(str(u.get("runtime") or ""), str(u.get("runtime") or "") or "the runtime")
    src = u.get("source")
    window, wsrc = u.get("context_window"), u.get("window_source")
    if src == "runtime" and u.get("last_input_tokens") is not None:
        out = f"Reported by {runtime}: {_n(u['last_input_tokens'])} input tokens in the last request"
        if window and wsrc == "runtime":
            out += f", of a {_n(window)}-token window"
        elif window and wsrc == "catalogue":
            out += f", of a {_n(window)}-token window (the window from Haskap's model catalogue)"
        return out
    if src == "estimate" and u.get("supplied_chars"):
        return (f"Estimate: about {_n(round(int(u['supplied_chars']) / 4, -2) or 100)} tokens "
                f"supplied by Haskap (the runtime did not report its context)")
    return "Not reported by this runtime"


# ---------------------------------------------------------------- the view

# Builds the GET /api/run/<id>/context answer.
# Returns: {"run", "agents", "unseen"}: "run" is the loop's standing (_standing) with its
#   "workflow" (workflow_context) and "state_label"; "agents" maps each agent (by its
#   team slot through aliases(), else its role) to its supplied briefs, sessions,
#   condensations, handoffs, restores, ambiguous operations and last context size.
def view(run_dir: Path, *, raw: list[dict] | None = None) -> dict:
    run_dir = Path(run_dir)
    raw = _raw(run_dir) if raw is None else raw
    typed = _typed(raw, (*CONTEXT_EVENTS, *LOOP_EVENTS, "request_limit_paused"))
    st = latest_state(run_dir) or {}
    agents: dict[str, dict] = {}

    named = names_of(run_dir, raw)
    alias = aliases(run_dir, raw)

    # Returns (creating it) the record of an agent in the answer, keyed by its team slot.
    def slot(agent: str, role: str) -> dict:
        agent = alias.get(agent, agent)
        a = agents.setdefault(agent or role or "run", {
            "agent": agent, "role": role, "name": named(agent, role),
            "supplied": [], "sessions": [], "condensed": [], "handoffs": [], "restored": [],
            "ambiguous": [], "usage": None, "unseen": UNSEEN})
        if role and not a["role"]:
            a["role"], a["name"] = role, named(agent, role)
        return a

    checkpoint: dict | None = None
    paused: list = []                  # the pauses and checkpoints so far
    handoff: dict | None = None
    restored: list[dict] = []
    outcome: dict | None = None
    started: dict | None = None
    for i, e in typed:
        n, at = e.EVENT, _ts(e)
        if n == "context_supplied":
            inc = e.included if isinstance(e.included, dict) else {}
            slot(e.agent, _role(e))["supplied"].append({
                "at": at, "record": i, "kind": e.kind, "brief_sha256": e.brief_sha256,
                "state_version": e.state_version, "chars": e.chars,
                "conversation_id": e.conversation_id,
                "requirements": list(inc.get("requirements") or []),
                "constraints": list(inc.get("constraints") or []),
                "refs": [str(r) for r in (inc.get("refs") or [])][:40]})
        elif n == "session_continued":
            slot(e.agent, _role(e))["sessions"].append({
                "at": at, "record": i, "reason": e.reason, "why": SESSION_WHY.get(e.reason, e.reason),
                "from_conversation": e.from_conversation, "to_conversation": e.to_conversation,
                "checkpoint_version": e.checkpoint_version, "validated": e.validated,
                "failed_checks": [c.get("name") for c in e.checks
                                  if isinstance(c, dict) and c.get("ok") is False]})
        elif n == "context_condensed":
            slot(e.agent, _role(e))["condensed"].append({
                "at": at, "record": i, "runtime": RUNTIME.get(e.runtime, e.runtime),
                "trigger": e.trigger, "pre_tokens": e.pre_tokens, "source": e.observed_by})
        elif n == "handoff_supplied":
            h = {"at": at, "record": i, "from_model": _model(e.from_model),
                 "from_connection": _connection(e.from_route), "to_model": _model(e.to_model),
                 "to_connection": _connection(e.to_route), "brief_sha256": e.brief_sha256,
                 "state_version": e.state_version, "validated": e.validated,
                 "failed_checks": [c.get("name") for c in e.checks
                                   if isinstance(c, dict) and c.get("ok") is False]}
            slot(e.agent, _role(e))["handoffs"].append(h)
            handoff = {**h, "agent": e.agent, "name": named(e.agent, _role(e))}
        elif n == "context_usage":
            slot(e.agent, _role(e))["usage"] = {
                "at": at, "record": i, "runtime": e.runtime, "source": e.measured_by,
                "last_input_tokens": e.last_input_tokens, "context_window": e.context_window,
                "window_source": e.window_source, "supplied_chars": e.supplied_chars,
                "compactions": e.compactions}
        elif n == "operation_ambiguous" and e.agent:
            slot(e.agent, "")["ambiguous"].append({"at": at, "record": i, "tool": e.tool,
                                                   "resolution": e.resolution})
        elif n == "context_restored":
            restored.append({"at": at, "record": i, "origin_run_id": e.origin_run_id,
                             "state_version": e.state_version, "validated": e.validated,
                             "failed_checks": [c.get("name") for c in e.checks
                                               if isinstance(c, dict) and c.get("ok") is False]})
        elif n == "state_checkpoint":
            checkpoint = {"version": e.version, "reason": e.reason,
                          "why": pause_words.checkpoint_why(e.reason, paused) or CHECKPOINT_WHY.get(
                              e.reason, e.reason), "at": at, "record": i, "agent": e.agent}
            paused.append(e)
        elif n == "request_limit_paused":
            paused.append(e)
        elif n == "loop_outcome":
            outcome = {"kind": e.kind, "words": outcome_words(e.kind, e.blueprint, e.status, e.detail),
                       "status": e.status, "blueprint": e.blueprint,
                       "detail": outcome_detail(e, [x for _, x in typed if x.EVENT == "measurement"]),
                       "at": at}
        elif n == "loop_started":
            # The latest loop started is the run's loop now (a composed plan
            # starts several in turn).
            started = {"blueprint": e.blueprint, "name": _blueprint_name(e.blueprint, run_dir)}
    if started is None and (bp := _blueprint_of(typed)):
        # A resumed run records no start of its own: its decisions name the loop.
        started = {"blueprint": bp, "name": _blueprint_name(bp, run_dir)}
    ended_bp = outcome.pop("blueprint") if outcome is not None else ""
    if outcome is not None and started is not None and ended_bp not in ("", started["blueprint"]):
        outcome = None          # an earlier loop's ending (it handed on): not this loop's
    for a in agents.values():
        a["size"] = size_words(a["usage"])
        a["restored"] = restored
    run = _standing(st, checkpoint, handoff, restored, outcome, started)
    run["workflow"] = workflow_context(run_dir, st, raw)
    labels = (state_labels(_plan_spec(run_dir, run["blueprint"]), run["blueprint"])
              if run["blueprint"] else {})
    run["state_label"] = labels.get(run["state"]) or (_humane(run["state"]) if run["state"] else "")
    # A request-limit pause as every page says it (pause_words.timeless).
    return pause_words.timeless({"run": run, "agents": agents, "unseen": UNSEEN})


# Builds the loop's standing for view() from its latest run state st and the events
# view() read: goal, workflow phase/state/iteration/milestone, milestones, verified
# items (with who verified them), required items still unresolved (each marked
# "not_yet_due" with the later milestone that builds it), the latest blocker, and the
# last checkpoint, handoff, restore and outcome.
def _standing(st: dict, checkpoint, handoff, restored, outcome, started) -> dict:
    goal = st.get("goal") if isinstance(st.get("goal"), dict) else {}
    wf = st.get("workflow") if isinstance(st.get("workflow"), dict) else {}
    ledger = st.get("ledger") if isinstance(st.get("ledger"), dict) else {}
    items = [x for x in ledger.get("items") or [] if isinstance(x, dict)]
    findings = {str(f.get("id")): f for f in ledger.get("findings") or [] if isinstance(f, dict)}
    verified, unresolved = [], []
    for it in items:
        status = str(it.get("status") or "")
        if status == "verified":
            by = str((it.get("verified") or {}).get("by") or "")
            verified.append({"id": str(it.get("id") or ""), "text": str(it.get("text") or ""),
                             "by": by, "by_words": by_words(by)})
        elif it.get("required", True) and status not in ("waived", "unresolved_reported"):
            f = findings.get(str(it.get("last_finding") or "")) or {}
            unresolved.append({"id": str(it.get("id") or ""), "text": str(it.get("text") or ""),
                               "status": status or "open",
                               "finding": str(f.get("detail") or "") if f.get("open", True) else ""})
    blockers = [b for b in st.get("blockers") or [] if isinstance(b, dict)]
    milestones = [m for m in st.get("milestones") or [] if isinstance(m, dict)]
    # An unresolved item a later milestone builds is not yet due (harness.loop.due):
    # said with that milestone, never as a failure of this one.
    order = [str(m.get("id") or "") for m in milestones]
    now = str(wf.get("milestone") or "")
    for x in unresolved:
        at = next((str(m.get("id") or "") for m in milestones
                   if x["id"] in (m.get("requirement_ids") or ()) and m.get("status") != "verified"), "")
        if now in order and at in order and order.index(at) > order.index(now):
            x["not_yet_due"] = at
    return {
        "has_state": bool(st),
        "state_version": st.get("version"),
        # One line: the task's title, else its summary, cut at a word (the whole
        # summary stays in ``goal_summary``).
        "goal": _one_line(_goal_text(goal)),
        "goal_summary": str(goal.get("summary") or ""),
        "ticket_id": str(goal.get("ticket_id") or ""),
        "blueprint": (started or {}).get("blueprint", ""),
        "workflow_name": (started or {}).get("name", ""),
        "phase": str(wf.get("phase") or ""), "state": str(wf.get("state") or ""),
        "iteration": wf.get("iteration"), "milestone": str(wf.get("milestone") or ""),
        "milestones": [{"id": str(m.get("id") or ""), "status": str(m.get("status") or "")}
                       for m in milestones],
        "verified": verified, "unresolved": unresolved,
        "blocker": ({"id": str(blockers[-1].get("id") or ""),
                     "cause": str(blockers[-1].get("cause") or ""),
                     "detail": str(blockers[-1].get("detail") or "")} if blockers else None),
        "last_checkpoint": checkpoint, "last_handoff": handoff,
        "restored": restored[-1] if restored else None,
        "outcome": outcome,
    }


# Builds the Context section's account of a composed plan's loop from its own run state:
# which workflow of the plan it is ("position" of "of", "chain", "final"), what it was
# handed (artifacts, the candidate and its lineage, each requirement carried with how it
# stands now, the constraints, the hand-off's sha256), and its own bounds and the whole
# run's.
# Returns: that dict, or None for a run of one workflow.
def workflow_context(run_dir: Path, st: dict, raw: list[dict] | None = None) -> dict | None:
    from harness.ui import composition

    comp = composition.read(Path(run_dir), raw)
    if not comp:
        return None
    wf = st.get("workflow") if isinstance(st.get("workflow"), dict) else {}
    bid = str(wf.get("blueprint") or wf.get("phase") or "")
    phases = comp["phases"]
    at = next((k for k, p in enumerate(phases) if p["blueprint"] == bid), None)
    h = st.get("handoff") if isinstance(st.get("handoff"), dict) else {}
    handed = None
    if h:
        c = h.get("candidate") if isinstance(h.get("candidate"), dict) else {}
        handed = {
            "from": str((h.get("from") or {}).get("name") or (h.get("from") or {}).get("blueprint") or ""),
            "label": composition.payload_label(h),
            "artifacts": [{"artifact": str(a.get("artifact") or ""), "type": str(a.get("type") or ""),
                           "how": str(a.get("how") or "")}
                          for a in h.get("artifacts") or () if isinstance(a, dict)],
            "candidate": ({"candidate_id": str(c.get("candidate_id") or ""),
                           "commit": str(c.get("commit") or ""),
                           # Its own ancestors (the lineage ends with itself).
                           "lineage": composition.lineage_words((c.get("lineage") or [])[:-1])}
                          if c else None),
            "requirements": [{"id": str(r.get("id") or ""), "status": str(r.get("status") or ""),
                              "verified_on": str(r.get("verified_on") or ""),
                              "by_words": by_words(str(r.get("by") or "")) if r.get("by") else "",
                              **_carried_now(r, st)}
                             for r in h.get("requirements") or () if isinstance(r, dict)],
            "constraints": [{"id": str(x.get("id") or ""), "text": str(x.get("text") or "")}
                            for x in h.get("constraints") or () if isinstance(x, dict)],
            "sha256": str(h.get("sha256") or "")}
    b = st.get("bounds") if isinstance(st.get("bounds"), dict) else {}
    pick = ("iterations", "requests")
    used = {k: (b.get("used") or {}).get(k) for k in pick}
    # The loop's requests as its ledger lines count them now (the count the loop's own
    # guard reads, harness.loop.engine._ledger_requests), not the state saved last:
    # a call may settle after the last save. Without a ledger, the state's.
    index = wf.get("phase_index")
    if isinstance(index, int) and not isinstance(index, bool):
        from harness.subscription import request_ledger

        with contextlib.suppress(Exception):
            n = request_ledger.lineage_usage(Path(run_dir), loop=index)
            used["requests"] = used["requests"] if n is None else n
    return {"name": _blueprint_name(bid, run_dir) if bid else "",
            "position": (at + 1) if at is not None else None, "of": len(phases),
            "chain": [p["name"] for p in phases],
            "final": bool(phases[at]["final"]) if at is not None else False,
            "handed": handed,
            "bounds": {"limits": {k: (b.get("limits") or {}).get(k) for k in pick},
                       "used": used},
            "run_bounds": ({"limits": dict((b.get("run") or {}).get("limits") or {}),
                            "used_before": dict((b.get("run") or {}).get("used_before") or {})}
                           if isinstance(b.get("run"), dict) else None)}


# Returns, for a requirement handed open to this loop's final verdict ("due",
# harness.loop.carry), why it was carried and what this loop's ledger says of it now
# (status, and the commit and verifier once verified); {} for a requirement not
# carried that way.
def _carried_now(r: dict, st: dict) -> dict:
    due = r.get("due") if isinstance(r.get("due"), dict) else None
    if not due:
        return {}
    items = (st.get("ledger") or {}).get("items") if isinstance(st.get("ledger"), dict) else None
    it = next((i for i in items or () if isinstance(i, dict) and i.get("id") == r.get("id")), {})
    v = it.get("verified") if isinstance(it.get("verified"), dict) else {}
    now = {"status": str(it.get("status") or "")} if it else {}
    if now and it.get("status") == "verified":
        now.update(on=str(v.get("commit") or ""),
                   by_words=by_words(str(v.get("by") or "")) if v.get("by") else "")
    return {"due": str(due.get("reason") or "due at the final verdict"),
            **({"now": now} if now else {})}


# Returns the task's title, unless the title is only the start of its summary: then the
# summary, so the one-line cut falls at a word.
def _goal_text(goal: dict) -> str:
    title, summary = str(goal.get("title") or "").strip(), str(goal.get("summary") or "").strip()
    if title and summary.startswith(title) and len(summary) > len(title):
        return summary
    return title or summary


# Returns text on one line, cut at a word to at most cap characters with an ellipsis.
def _one_line(text: str, cap: int = 160) -> str:
    t = " ".join(text.split())
    if len(t) <= cap:
        return t
    return t[:cap].rsplit(" ", 1)[0].rstrip(",;:") + "…"


# Returns who established an item, in words: Haskap's own check (BY_WORDS, or
# "Haskap (<kind>)"), or the Evaluator with its model ("evaluator:<agent>@<model>");
# anything else as recorded.
def by_words(by: str) -> str:
    if by in BY_WORDS:
        return BY_WORDS[by]
    if by.startswith("evaluator:"):
        _who, _, model = by[len("evaluator:"):].partition("@")
        return "the Evaluator" + (f" ({_model(model)})" if model else "")
    if by.startswith("haskap:"):
        return "Haskap (" + by.split(":", 1)[1] + ")"
    return by


# Answers GET /api/run/<id>/context/brief/<sha256> with a brief as Haskap sent it.
# Inputs: sha must be 64 lowercase hex digits and named by a context_supplied or
#   handoff_supplied record of this run.
# Returns: (200, {"sha256", "text", "chars", "cut"}) with the text redacted
#   (reader.redact) and cut at 200,000 characters; (404, the same error message) for
#   anything else or a read error.
# Only <run>/loop/briefs/<sha>.txt is opened; the file and the briefs folder
# must not be symlinks and the file's resolved parent must be the resolved briefs
# folder. The server calls this only after its owner-session check.
def brief(run_dir: Path, sha: str) -> tuple[int, dict]:
    from harness.ui import reader

    run_dir = Path(run_dir)
    if not _SHA.fullmatch(sha or ""):
        return 404, {"error": "no such brief in this run"}
    named = {str(r.get("brief_sha256") or "") for r in _raw(run_dir)
             if isinstance(r, dict) and r.get("event") in ("context_supplied", "handoff_supplied")}
    root = run_dir / "loop" / "briefs"
    path = root / f"{sha}.txt"
    try:
        ok = (sha in named and not path.is_symlink() and path.is_file()
              and path.resolve().parent == root.resolve() and not root.is_symlink())
    except OSError:
        ok = False
    if not ok:
        return 404, {"error": "no such brief in this run"}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 404, {"error": "no such brief in this run"}
    cap = 200_000
    return 200, {"sha256": sha, "text": reader.redact(text[:cap]), "chars": len(text),
                 "cut": len(text) > cap}


# ------------------------------------------------------------ live view

# Returns: [round, of] for a loop run of loop_spec at state `at` (visits: times each state
#   was entered; seen: the states entered, latest last), as the Graph's rounds box counts it
#   (harness.ui.workflow_view.round_at); None outside every box or when it cannot be read.
def _round(loop_spec: dict | None, blueprint: str, visits: dict, at: str, seen: list[str]) -> list | None:
    if not loop_spec:
        return None
    from harness.ui import workflow_view
    from harness.workflow.composed import COMPONENT

    try:
        got = workflow_view.round_at({k: v for k, v in loop_spec.items() if k != "steps"}, {},
                                     visits, at, seen, blueprint == COMPONENT)
    except Exception:  # noqa: BLE001 - a plan this version cannot read: no round said
        return None
    return list(got) if got else None


# Builds a loop run's line in the run header: its workflow (and a composed plan's
# chain), its state, iteration and round (the Graph's rounds box, counting the runs it
# continues), how it ended in its own words, and whether a Pause
# was asked for (a regular pause.json file, not a symlink, in the run folder).
# Returns: that dict, or None for a run without loop records.
def loop_of(run_dir: Path, *, raw: list[dict] | None = None) -> dict | None:
    run_dir = Path(run_dir)
    raw = _raw(run_dir) if raw is None else raw
    typed = _typed(raw, ("loop_started", "loop_decision", "loop_outcome", "measurement"))
    if not any(e.EVENT != "measurement" for _, e in typed):
        return None
    measured = [e for _, e in typed if e.EVENT == "measurement"]
    blueprint = _blueprint_of(typed)      # a resumed run records no start of its own
    # The current loop's own decisions and ending: an earlier loop of a
    # composed plan that handed on is not this run's ending.
    last = next((e for _, e in reversed(typed) if e.EVENT == "loop_decision"
                 and e.blueprint in ("", blueprint)), None)
    done = next((e for _, e in reversed(typed) if e.EVENT == "loop_outcome"
                 and e.blueprint in ("", blueprint)), None)
    pause = run_dir / "pause.json"
    to = getattr(last, "to_state", "") if last else ""
    spec = _plan_spec(run_dir, blueprint)
    label = (state_labels(spec, blueprint).get(to) or _humane(to)) if to else ""
    mine = [e for _, e in typed if e.EVENT == "loop_decision" and e.blueprint in ("", blueprint)]
    # A resumed run goes on in the round its loop was in: the entries of the runs it
    # continues count too (as in the strip, loop_strip).
    before = [e for _d, rows in lineage(run_dir, raw)[:-1]
              for _, e in _typed(rows, ("loop_decision",)) if e.blueprint == blueprint]
    seen = [str((spec or {}).get("start") or "")] + [e.to_state for e in [*before, *mine]]
    visits: dict[str, int] = {}
    for x in seen:
        visits[x] = visits.get(x, 0) + 1
    at = _round(spec, blueprint, visits, to, seen)
    from harness.ui import composition

    comp = composition.read(run_dir, raw)
    return {"blueprint": blueprint, "state_label": label,
            # A composed plan's workflows in order, as the header names them.
            "chain": [p["name"] for p in comp["phases"]] if comp else [],
            "workflow_name": _blueprint_name(blueprint, run_dir),
            "state": getattr(last, "to_state", "") if last else "",
            "iteration": getattr(last, "iteration", 0) if last else 0,
            # (round, of): the round of its rounds box, when it is in or past one.
            "round": at,
            "ended": done is not None,
            # How it ended, in its own words (a valid negative result is not
            # "completed", and not a failure either).
            "outcome": ({"kind": done.kind, "words": outcome_words(done.kind, done.blueprint,
                                                                   done.status, done.detail)
                         # An earlier loop that handed on, where the run stopped after it.
                         + (", handed on" if done.status == "handed_on" else ""),
                         "detail": outcome_detail(done, measured)} if done is not None else None),
            "pause_requested": pause.is_file() and not pause.is_symlink()}


# ------------------------------------------------------------------ graph

# Returns the loop the run was approved to run, as JSON: the first phase of the saved
# definition with a matching "loop" spec, else the catalogue's specification of that
# blueprint; None when neither is found.
def _plan_spec(run_dir: Path, blueprint: str) -> dict | None:
    from harness.ui import reader

    saved = reader.reader_workflow(run_dir) or {}

    # Yields every phase dict found anywhere in a nested definition (any "phases" list).
    def phases(x: Any) -> Iterable[dict]:
        if isinstance(x, dict):
            if isinstance(x.get("phases"), list):
                yield from (p for p in x["phases"] if isinstance(p, dict))
            for v in x.values():
                if isinstance(v, dict | list):
                    yield from phases(v)
        elif isinstance(x, list):
            for v in x:
                yield from phases(v)

    for p in phases(saved):
        loop_spec = p.get("loop") if isinstance(p.get("loop"), dict) else None
        if (loop_spec and (not blueprint or p.get("blueprint") in ("", None, blueprint))
                and isinstance(loop_spec.get("states"), dict)):
            # A workflow made agent by agent: its step table beside the machine, so its
            # states are named by their steps (state_labels).
            return {**loop_spec, "steps": p["steps"]} if isinstance(p.get("steps"), dict) else loop_spec
    # No specification found: the strip shows what ran.
    with contextlib.suppress(Exception):
        from harness.workflow import blueprints as bp

        loop_spec = getattr(bp.blueprint(blueprint), "loop", None)
        if loop_spec is not None:
            got = loop_spec.model_dump(mode="json", by_alias=True) if hasattr(loop_spec, "model_dump") else loop_spec
            if isinstance(got, dict) and isinstance(got.get("states"), dict):
                return got
    return None


# Returns each state of a loop in plain words, as the workflow's graph titles its cards
# (harness.ui.loop_graph): Haskap's own steps by what they do, an agent's step by its
# name, an ending by its outcome. A workflow made agent by agent (its step table under
# "steps", _plan_spec) names a step by its label or agent's name and steps at once by
# theirs. Two states with the same words get the step's number, else their ids, added.
def state_labels(loop_spec: dict | None, blueprint: str = "") -> dict[str, str]:
    from harness.ui import loop_graph as lg

    states = (loop_spec or {}).get("states") or {}
    table = (loop_spec or {}).get("steps") if isinstance((loop_spec or {}).get("steps"), dict) else {}
    number = {k: f"step {i}" for i, k in enumerate(table, 1)}

    # Returns: step sid's words (its label, else its agent's name), or "".
    def step_words(sid: str) -> str:
        row = table.get(sid) if isinstance(table.get(sid), dict) else {}
        return str(row.get("label") or row.get("agent_name") or "")

    out: dict[str, str] = {}
    for sid, st in states.items():
        st = st if isinstance(st, dict) else {}
        act = st.get("action")
        group = [step_words(str(g)) for g in st.get("group") or ()] if act == "parallel" else []
        word = (lg.CHECK_TITLES.get(str(st.get("check"))) if act == "check" else
                lg.MEASURE_TITLES.get(str(st.get("purpose"))) if act == "measure" else
                (bp_outcome(blueprint, str(st.get("outcome")))
                 or lg.OUTCOME_WORDS.get(str(st.get("outcome")))) if act == "end" else
                # The final verdict is Haskap's review (the workflow view's words); a verdict
                # inside the loop, its checks and reviews.
                ("Haskap's review" if any(((states.get(str(t.get("to") or t.get("else") or "")) or {})
                                           .get("outcome") == "completed") for t in st.get("next") or ()
                                          if isinstance(t, dict)) else "Checks and reviews")
                if act == "judge" else
                lg.OTHER_TITLES.get(str(act)) if act in lg.OTHER_TITLES else
                step_words(str(st.get("step") or sid)) if st.get("step") else
                "At once: " + _and(group) if group and all(group) else "")
        out[str(sid)] = word or _humane(str(sid))
    seen: dict[str, int] = {}
    for w in out.values():
        seen[w] = seen.get(w, 0) + 1

    # Returns: what tells state k apart from another with the same words w (its step's
    #   number, else its id), or "" when nothing does.
    def apart(k: str, w: str) -> str:
        own = number.get(str((states.get(k) or {}).get("step") or "")) if isinstance(states.get(k), dict) else ""
        said = own or _humane(k).lower()
        return said if said != w.lower() else ""

    return {k: (f"{w} ({apart(k, w)})" if seen[w] > 1 and apart(k, w) else w) for k, w in out.items()}


# Returns words joined as a person lists them ("a", "a and b", "a, b and c").
def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


# Returns an id as words ("fan_out" -> "Fan out").
def _humane(name: str) -> str:
    return " ".join(w for w in re.split(r"[-_\s]+", str(name)) if w).capitalize()


# Returns a loop specification's states in the order a person follows them: from its
# start, along each state's transitions in their declared order (a saved definition
# keeps its keys sorted, so the file's order is not the plan's), then states not reached
# that way, its endings last.
def _ordered(loop_spec: dict) -> list[str]:
    states = loop_spec.get("states") or {}
    order: list[str] = []
    queue = [str(loop_spec.get("start") or next(iter(states), ""))]
    while queue:
        s = queue.pop(0)
        if s in order or s not in states:
            continue
        order.append(s)
        body = states[s] if isinstance(states[s], dict) else {}
        for t in body.get("next") or []:
            if isinstance(t, dict):
                to = t.get("to") or t.get("else")
                if to:
                    queue.append(str(to))
    order += [str(s) for s in states if s not in order]
    # Its endings last, in the order they were reached.
    end = [s for s in order if isinstance(states.get(s), dict) and states[s].get("action") == "end"]
    return [s for s in order if s not in end] + end


# Returns this run and the runs it resumes, oldest first, each with its raw records
# (harness.record.lineage, the one resolver); earlier runs without an audit.jsonl are
# left out.
def lineage(run_dir: Path, raw: list[dict] | None = None) -> list[tuple[Path, list[dict]]]:
    from harness.record import lineage as runs

    run_dir = Path(run_dir)
    older = [(d, _raw(d)) for d in reversed(runs.before(run_dir)) if (d / "audit.jsonl").is_file()]
    return [*older, (run_dir, _raw(run_dir) if raw is None else raw)]


# Returns the loop's blueprint: the latest loop_started's, else (a resumed run records
# no start of its own) the latest decision's or outcome's; "" when none names one.
def _blueprint_of(typed: list[tuple[int, events.AuditEvent]]) -> str:
    for name in ("loop_started", "loop_decision", "loop_outcome"):
        got = next((e.blueprint for _, e in reversed(typed)
                    if e.EVENT == name and getattr(e, "blueprint", "")), "")
        if got:
            return got
    return ""


# Builds the run graph's header strip: the approved plan's states, each with how many
# times the loop entered it (loop_decision.to_state; the start state once more for its
# first entry), counting the runs this one resumes too (said apart as "earlier"). For a
# composed plan it adds every workflow of the plan in order with its own states, the
# hand-offs, what did not start and why.
# Returns: the strip, or None for a run without a loop.
def loop_strip(run_dir: Path, raw: list[dict] | None = None) -> dict | None:
    run_dir = Path(run_dir)
    runs = lineage(run_dir, raw)
    names = ("loop_started", "loop_decision", "loop_outcome")
    mine = _typed(runs[-1][1], names)
    blueprint = _blueprint_of(mine)
    if not blueprint:
        return None
    out = _strip_of(run_dir, runs, blueprint, mine)
    # A composed plan: every workflow of the plan in order, each
    # loop that ran with its own states, visits and outcome, what was handed
    # between them, what did not start and why, and the final verdict on the
    # loop whose verdict it is. The top-level strip stays the current loop's.
    from harness.ui import composition

    comp = composition.read(run_dir, runs[-1][1])
    if comp:
        for p in comp["phases"]:
            if p["kind"] == "loop" and p["state"] not in ("planned", "not_started"):
                ran = out if p["blueprint"] == blueprint else _strip_of(run_dir, runs, p["blueprint"], [])
                p.update(states=ran["states"], iteration=ran["iteration"])
        out.update(phases=comp["phases"], handoffs=comp["handoffs"],
                   stopped=comp["stopped"], defect=comp["defect"])
    return out


# Returns one loop's strip (see loop_strip): its states with their entries in this run
# and the runs it continues, its iteration, the runs it continues, and its outcome
# (this run's when mine has one; else, for an earlier loop of a composed plan, as recorded).
def _strip_of(run_dir: Path, runs: list[tuple[Path, list[dict]]], blueprint: str,
              mine: list[tuple[int, events.AuditEvent]]) -> dict:
    names = ("loop_started", "loop_decision", "loop_outcome")
    loop_spec = _plan_spec(run_dir, blueprint)
    states = _ordered(loop_spec) if loop_spec else []
    labels = state_labels(loop_spec, blueprint)
    visits: dict[str, int] = {}
    earlier: dict[str, int] = {}
    decisions: list = []
    for k, (_d, rows) in enumerate(runs):
        ds = [e for _, e in _typed(rows, names) if e.EVENT == "loop_decision" and e.blueprint == blueprint]
        if not ds:
            continue
        counts = earlier if k < len(runs) - 1 else visits
        if not decisions:
            counts[ds[0].from_state] = counts.get(ds[0].from_state, 0) + 1
        for x in ds:
            counts[x.to_state] = counts.get(x.to_state, 0) + 1
        decisions += ds
    if not states:
        states = list(dict.fromkeys([*earlier, *visits]))
    current = decisions[-1].to_state if decisions else (states[0] if states else "")
    done = next((e for _, e in reversed(mine) if e.EVENT == "loop_outcome"
                 and e.blueprint in ("", blueprint)), None)
    if done is None and not mine:
        done = next((e for _d, rows in reversed(runs) for _, e in reversed(_typed(rows, names))
                     if e.EVENT == "loop_outcome" and e.blueprint == blueprint), None)
    return {"blueprint": blueprint, "workflow_name": _blueprint_name(blueprint, run_dir),
            "states": [{"id": s, "label": labels.get(s) or _humane(s),
                        "visits": visits.get(s, 0) + earlier.get(s, 0), "earlier": earlier.get(s, 0),
                        "current": s == current and done is None} for s in states],
            "iteration": decisions[-1].iteration if decisions else 0,
            # (round, of): the round of the Graph's rounds box the work is in or past.
            "round": _round(loop_spec, blueprint, {k: visits.get(k, 0) + earlier.get(k, 0)
                                                   for k in {*visits, *earlier}},
                            current, [x.to_state for x in decisions]),
            # The runs it continues, by id (the strip says it counts their entries too).
            "continues": [d.name for d, _ in runs[:-1]],
            "outcome": ({"kind": done.kind, "words": outcome_words(done.kind, done.blueprint,
                                                                   done.status, done.detail)}
                        if done else None)}


# Returns the loop owner's one line ("Iteration 3 · Verify · M1, M2 verified · blocker: none").
def loop_fact(standing: dict) -> str:
    parts = []
    if standing.get("iteration"):
        parts.append(f"Iteration {standing['iteration']}")
    if standing.get("state"):
        parts.append(str(standing.get("state_label") or _humane(standing["state"])))
    ms = [m["id"] for m in standing.get("milestones") or [] if m.get("status") == "verified"]
    ver = ms or [v["id"] for v in standing.get("verified") or []]
    parts.append((_ids(ver, 4) + " verified") if ver else "nothing verified yet")
    b = standing.get("blocker")
    parts.append("blocker: " + (b["detail"] or b["cause"] if b else "none"))
    return " · ".join(parts)


# Returns each loop agent key ("builder", "builders") and the team slots it covers, from
# the approved plan's phases.
def _plan_keys(run_dir: Path) -> dict[str, list[str]]:
    from harness.ui import reader

    out: dict[str, list[str]] = {}
    stack = (reader.reader_workflow(run_dir) or {}).get("stack") or {}
    for ph in ((stack.get("plan") or {}).get("phases") or []) if isinstance(stack, dict) else []:
        for r in ph.get("roles") or [] if isinstance(ph, dict) else []:
            if isinstance(r, dict) and r.get("key") and isinstance(r.get("slots"), list):
                out.setdefault(str(r["key"]), [])
                out[str(r["key"])] += [str(x) for x in r["slots"] if str(x) not in out[str(r["key"])]]
    return out


# Maps other names the records give an agent to its team slot: the builder id its calls
# ran under (call_dispatched and plan_call carry both) and the loop's key for it when the
# plan makes that key one slot, so one agent's context reads as one.
def aliases(run_dir: Path, raw: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in raw:
        if isinstance(r, dict) and r.get("agent_id") and r.get("builder_id") \
                and r["agent_id"] != r["builder_id"]:
            out.setdefault(str(r["builder_id"]), str(r["agent_id"]))
    for key, slots in _plan_keys(Path(run_dir)).items():
        if len(slots) == 1 and key != slots[0]:
            out.setdefault(key, slots[0])
    return out


# Finds the graph node of an agent by what its events call it: the team slot or label
# the graph shows, a builder id its calls ran under, the loop's key for it (when one
# slot), or with by_role the only agent node of its role.
# Returns: a list of at most one node; [] when it cannot be told apart from another
#   (never guessed).
def _nodes_for(nodes: list[dict], agent: str, role: str, keys: dict[str, list[str]],
               *, by_role: bool = True) -> list[dict]:
    if agent:
        hit = [n for n in nodes if agent in (n.get("agent"), n.get("label"))
               or n.get("id") == "agent:" + agent]
        if len(hit) > 1 and any(n.get("last_at") for n in hit):
            # A run's process draws one agent at each state it serves
            # (harness.ui.process_graph): its marks go on the latest.
            return [max(hit, key=lambda n: (bool(n.get("current")), str(n.get("last_at") or "")))]
        if hit and (hit[0].get("kind") != "helper" or len(hit) == 1):
            return hit[:1]
        if hit:
            return []      # several helper cards of one agent: not told apart, so none
        hit = [n for n in nodes if any(str(r.get("link") or "").split(":")[2:3] == [agent]
                                       for r in n.get("runs") or [] if isinstance(r, dict))]
        if len(hit) == 1:
            return hit
        slots = keys.get(agent) or []
        if len(slots) == 1:
            hit = [n for n in nodes if n.get("agent") == slots[0]]
            if hit:
                return hit[:1]
        if len(slots) > 1:
            return []
    if not by_role:
        return []
    same = [n for n in nodes if role and n.get("role") == role and n.get("kind") == "agent"]
    return same if len(same) == 1 else []


# Adds the Graph's small marks after it is built: each agent's context tab (new
# sessions, condensations, handoffs) and links to their Activity entries, the loop
# owner's one-line "loop" fact, and the header strip graph["loop"] (a loop that reached
# its bounds also sets the run's label). No node is added.
# Returns: the same graph, changed in place (unchanged without context or loop events).
def annotate(graph: dict, run_dir: Path, raw: list[dict] | None = None) -> dict:
    run_dir = Path(run_dir)
    raw = _raw(run_dir) if raw is None else raw
    if not any(isinstance(r, dict) and r.get("event") in (*CONTEXT_EVENTS, *LOOP_EVENTS)
               for r in raw):
        return graph
    v = view(run_dir, raw=raw)
    # An agent's own card before its earlier attempts' (one card carries its marks).
    rank = {"agent": 0, "helper": 1, "attempt": 2}
    nodes = sorted((n for n in graph.get("nodes") or [] if n.get("kind") in rank),
                   key=lambda n: rank[n["kind"]])
    owner_label = ""
    keys = _plan_keys(run_dir)
    # Agents named by their own label first; one known only by its role then
    # takes its role's card only when no other agent's events claimed it.
    found = {label: _nodes_for(nodes, a.get("agent") or label, a.get("role") or "", keys,
                               by_role=False) for label, a in v["agents"].items()}
    claimed = {id(n) for hits in found.values() for n in hits}
    for label, a in v["agents"].items():
        if not found[label]:
            found[label] = [n for n in _nodes_for(nodes, a.get("agent") or label, a.get("role") or "",
                                                  keys) if id(n) not in claimed]
            claimed |= {id(n) for n in found[label]}
    for label, a in v["agents"].items():
        hits = found[label]
        if not hits:
            continue
        counts = {"sessions": len(a["sessions"]), "condensed": len(a["condensed"]),
                  "handoffs": len(a["handoffs"]), "supplied": len(a["supplied"])}
        if not owner_label and a["supplied"]:
            owner_label = label
        words = [w for w in (
            (f"{counts['sessions']} new session" + ("s" if counts["sessions"] != 1 else ""))
            if counts["sessions"] else "",
            f"condensed {counts['condensed']}" if counts["condensed"] else "",
            (f"{counts['handoffs']} handoff" + ("s" if counts["handoffs"] != 1 else ""))
            if counts["handoffs"] else "") if w]
        # Each of its context events is linked to its Activity entry (the timeline's ids).
        links = sorted([(x["record"], f"New session {x['why']}") for x in a["sessions"]]
                       + [(x["record"], "Context condensed") for x in a["condensed"]]
                       + [(x["record"], f"Handoff to {x['to_model']}") for x in a["handoffs"]])
        for n in hits:
            n["context"] = {"agent": a.get("agent") or label, **counts, "tab": " · ".join(words)}
            have = {(x.get("kind"), x.get("id")) for x in n.get("links") or []}
            n["links"] = [*(n.get("links") or []), *({"kind": "op", "id": f"event:{i}", "label": w}
                                                      for i, w in links if ("op", f"event:{i}") not in have)]
    std = v["run"]
    if std.get("has_state") or std.get("outcome"):
        owner = next((n for n in nodes if n.get("context", {}).get("agent") == owner_label
                      and owner_label), None) or next(
            (n for n in nodes if n.get("role") == "builder" and n.get("kind") == "agent"), None)
        if owner is not None:
            owner["loop"] = loop_fact(std)
    strip = loop_strip(run_dir, raw)
    if strip:
        graph["loop"] = strip
        if (strip.get("outcome") or {}).get("kind") == "resources_exhausted" and isinstance(graph.get("run"), dict):
            # Its status chip in the loop's own words, as the run header says it.
            graph["run"]["label"] = strip["outcome"]["words"]
    return graph


# --------------------------------------------------------------- Activity

# Returns a finding's detail after its heading; for a review, its reasoning without the
# witness the judge appended (harness.loop.blocks.parse).
def _finding_said(detail: str) -> str:
    from harness.loop import blocks

    p = blocks.parse(detail)
    return p["said"] if p["kind"] == "review" else detail.split(": ", 1)[-1]


# What a review finding's witness outcome is read from (witness_of).
_WITNESS_EVENTS = ("consensus", "evidence_rerun")


# Returns (outcome, candidate id) of a reviewer's witness for the block a finding
# carries: from the consensus the judge resolved just before (its blocks), else that
# reviewer's latest evidence re-run, else the outcome the finding's own words record
# (with no candidate).
def witness_of(role: str, recorded: str, previous: list[events.AuditEvent]) -> tuple[str, str]:
    for p in reversed(previous):
        if p.EVENT == "consensus":
            b = next((b for b in p.blocks if _role(b) == role), None)
            if b is not None and b.outcome:
                return str(b.outcome), p.candidate_id
            # The consensus lists no witness of this reviewer's: none was re-run.
            return ("" if b is None else recorded), p.candidate_id
        if p.EVENT == "evidence_rerun" and _role(p) == role:
            return str(p.outcome), p.candidate_id
    return recorded, ""


# Words a blocking review, failed check, required test or reproduction finding for
# Activity ("" for any other finding). A review is "evidence reproduced" only when its
# witness reproduced on the candidate by the run's own records; any other block is a
# claim without evidence.
def finding_words(e: events.AuditEvent, previous: list[events.AuditEvent],
                  name: Callable[[str, str], str] | None = None) -> str:
    from harness.loop import blocks
    from harness.ui import reader
    from harness.ui.execution import candidate_word

    if e.detector not in ("unsupported_claim", "review_finding", "check_failed"):
        return ""
    p = blocks.parse(e.detail)
    tail = "" if e.blocking else " (recorded, not blocking)"
    if p["kind"] == "review":
        outcome, cid = witness_of(p["role"], p["witness"], previous)
        head = DETECTOR_WORDS["review_finding" if outcome == blocks.REPRODUCED
                              else "unsupported_claim"]
        on = candidate_word(cid) if cid else "the candidate"
        who = (reader.ROLE_NAME.get(p["role"]) or _humane(p["role"])).lower()
        why = WITNESS_WORDS.get(outcome, WITNESS_WORDS[""]).format(on=on)
        # Whose change it is, by the finding's own record, beside the candidate.
        whose = (f"{(name or agent_name)(e.agent, 'builder')}'s change ({on})" if e.agent and cid
                 else on)
        return (f"{head}: the {who} blocked {whose}: {_clause(p['said'])}{tail}. "
                f"{_sentence(why)}")
    if p["kind"] == "check":
        return f"{DETECTOR_WORDS['check_failed']}: {_humane(p['check'])}: {_clause(p['said'])}{tail}."
    if p["kind"] == "test_failed":
        return f"Required test failed: {p['test']}{tail}."
    if p["kind"] == "test_no_result":
        return f"Required test has no result, so nothing shows it passes: {p['test']}{tail}."
    if p["kind"] == "reproduction":
        # Haskap's check of a reproduction, said as what it recorded: refused
        # as given (never run), or run on the original version without failing.
        return (f"{'Reproduction refused' if p['refused'] else 'Not reproduced'}: "
                f"{_clause(p['said'])}{tail}.")
    return ""


# Words a loop or context event as one Activity sentence from its record.
# Inputs: name names agents (agent_name by default); previous are the earlier records a
#   sentence may name (findings, witnesses, transitions, pauses, measurements); label
#   gives a state's words; run_dir names the workflows as the run's definition does.
# Returns: the sentence, or None for an event Activity does not show (a brief supplied,
#   a context size, a checkpoint the decision says, a build workflow's take-up).
def activity_words(e: events.AuditEvent, *, name: Callable[[str, str], str] | None = None,
                   previous: list[events.AuditEvent] | None = None,
                   label: Callable[[str], str] | None = None,
                   run_dir: Path | None = None) -> str | None:
    name = name or agent_name
    n = e.EVENT
    if n == "resume_take_up":
        # A loop call the run being resumed finished: said once, plainly. A
        # build workflow's take-ups are shown where its stages are.
        if not any(str(x).startswith("loop journal") for x in e.earlier or ()):
            return None
        role = getattr(e.agent_role, "value", e.agent_role) or "agent"
        step = re.search(r"the '([^']+)' step", e.detail or "")
        return (f"Taken up from {e.origin_run_id}: the {name(e.builder_id or '', role)} call"
                + (f" of the {(label or _humane)(step.group(1))} step" if step else "")
                + " finished there; not made again, no request spent.")
    if n == "loop_started":
        b = e.bounds if isinstance(e.bounds, dict) else {}
        said = [f"{b['iterations']} iterations" if b.get("iterations") else "",
                f"{b['requests']} requests" if b.get("requests") else "",
                _duration(b.get("wall_seconds")) if b.get("wall_seconds") else ""]
        said = [s for s in said if s]
        return (f"Loop started: {_blueprint_name(e.blueprint, run_dir)}"
                + (f" (up to {', '.join(said)})" if said else "") + ".")
    if n == "loop_decision":
        who = "You raised its bounds: " if e.by == "owner" else ""
        why = _why(e.reason, e.from_state, e.to_state)
        said = label or _humane
        return (f"{who}Iteration {e.iteration}: {said(e.from_state)} → {said(e.to_state)}."
                + (f" {_sentence(why)}" if why else ""))
    if n == "loop_outcome":
        detail = outcome_detail(e, [p for p in previous or [] if p.EVENT == "measurement"])
        said = f"{outcome_words(e.kind, e.blueprint, e.status, e.detail)}" + (f": {_clause(detail)}" if detail else "")
        if e.status == "handed_on":
            # An earlier loop of a composed plan: it hands its work on; the run
            # goes on with the next workflow, nothing waits for you.
            return (f"{_blueprint_name(e.blueprint, run_dir)} {_clause(said)[:1].lower()}{_clause(said)[1:]}; "
                    "handed on to the next workflow of this run.")
        return said + "."
    if n == "loop_handoff":
        from harness.ui import composition

        return composition.handoff_words(e.model_dump())
    if n == "state_checkpoint":
        if e.reason in _QUIET_CHECKPOINTS:
            return None
        who = f" for {name(e.agent, '')}" if e.agent and e.reason in ("session_change",
                                                                       "before_handoff") else ""
        # At a limit: the one the run recorded pausing at (harness.ui.pause_words).
        why = pause_words.checkpoint_why(e.reason, previous or ()) or CHECKPOINT_WHY.get(
            e.reason, e.reason)
        return f"Checkpoint saved (version {e.version}) {why}{who}."
    if n == "ledger_verified":
        on = f" on commit {e.commit[:10]}" if e.commit else ""
        by = by_words(e.by)
        return {"verified": f"{e.requirement_id} verified by {by}{on}.",
                "failed": f"{e.requirement_id} not met ({by}{on}).",
                "reopened": f"{e.requirement_id} reopened: its evidence was for an earlier version.",
                "unresolved_reported": f"{e.requirement_id} reported unresolved, with the sources tried.",
                "waived": f"{e.requirement_id} accepted as incomplete by you.",
                # Due at a later loop's final verdict (harness.loop.carry).
                "carried": _carried_words(e),
                }.get(e.status)
    if n == "ledger_finding":
        said = finding_words(e, previous or [], name)
        if said:
            return said
        head = DETECTOR_WORDS.get(e.detector, e.detector)
        if e.detector == "placeholder" and e.detail[:1].isupper():
            # The finding already says it as a sentence ("Research's answer is not a
            # finished report: …"): said once, without a heading in front.
            return _sentence(e.detail) if e.blocking else _clause(e.detail) + " (recorded, not blocking)."
        return (f"{head}: " + (_clause(e.detail) if e.detail else _ids(e.requirement_ids))
                + ("" if e.blocking else " (recorded, not blocking)") + ".")
    if n == "repair_requested":
        # What was missing, from the findings it names (their detail after its heading).
        found = [p for p in previous or [] if p.EVENT == "ledger_finding"
                 and getattr(p, "finding_id", "") in e.finding_ids]
        why = "; ".join(dict.fromkeys(_clause(_finding_said(f.detail)) for f in found if f.detail))
        ids = _ids(e.requirement_ids)
        return (f"Sent back to {name(e.agent, '')}: "
                + (f"{why} ({ids})" if why and ids else why or ids or "the open findings")
                + (f" (attempt {e.attempt})" if e.attempt > 1 else "") + ".")
    if n == "stall_diagnosed":
        return (f"No progress: {STALL_WORDS.get(e.cause, e.cause)}"
                + (f" ({_clause(e.signals[0])})" if e.signals else "")
                + (f". {_sentence(e.action)}" if e.action else "."))
    if n == "context_condensed":
        how = {"auto": "automatic", "manual": "asked for", "haskap_masking": "Haskap's trimming"}.get(
            e.trigger, e.trigger)
        by = "Haskap" if e.observed_by == "haskap" else RUNTIME.get(e.runtime, e.runtime or "the runtime")
        pre = f", {_n(e.pre_tokens)} tokens before" if e.pre_tokens else ""
        return f"Context condensed by {by} for {name(e.agent, _role(e))} ({how}{pre})."
    if n == "session_continued":
        out = (f"{name(e.agent, _role(e))} continued in a new session "
               f"{SESSION_WHY.get(e.reason, e.reason)}, from checkpoint {e.checkpoint_version}.")
        if not e.validated:
            bad = [str(c.get("name")) for c in e.checks if isinstance(c, dict) and c.get("ok") is False]
            out += " Haskap could not confirm " + (_ids(bad) or "what the run had established") + "."
        return out
    if n == "context_restored":
        if e.validated:
            return (f"Context restored after restart from checkpoint {e.state_version}: goal, "
                    "constraints, pending work and candidate confirmed.")
        bad = [str(c.get("name")) for c in e.checks if isinstance(c, dict) and c.get("ok") is False]
        return (f"Context not restored after restart: Haskap could not confirm "
                f"{_ids(bad) or 'what the run had established'} from checkpoint {e.state_version}.")
    if n == "handoff_supplied":
        to = _model(e.to_model) + (f" ({_connection(e.to_route)})" if e.to_route else "")
        frm = _model(e.from_model)
        why = ""
        for p in reversed(previous or []):
            if p.EVENT == "chain_transition" and getattr(p, "outcome", "") == "switched" \
                    and getattr(p, "to_model", "") == e.to_model:
                from harness.subscription import continuation

                why = continuation.transition_words(p.model_dump(mode="json")).get("what") or ""
                break
        return (f"Handoff supplied to {to} for {name(e.agent, _role(e))}"
                + (f" after {frm} stopped: {_clause(why)}" if frm and why else
                   f", taking over from {frm}" if frm else "") + "."
                + ("" if e.validated else " Haskap could not confirm everything it carried."))
    if n == "operation_ambiguous":
        who = name(e.agent, "") if e.agent else "Haskap"
        what = f"{e.tool}: {_clause(e.detail)}" if e.detail else e.tool
        tail = {"told_agent": f" {who} was told to check its effect.",
                "effect_found": " Its effect was found, so it was not repeated.",
                "effect_absent": " Its effect was not found, so it was done again.",
                "redone_idempotent": " It was safe to repeat, so it was run again."}.get(e.resolution, "")
        kind = f"An interrupted tool call of {who}" if e.kind == "tool_call" else "An interrupted Haskap operation"
        return f"{kind} ({what}) could not be confirmed.{tail}"
    return None


# Returns a run of measurements as one Activity line: how many, of what, and the first
# common metric as its mean ± half its spread; failures on the original version of a
# reproduction or regression check are said as expected.
def measurement_words(group: list[events.AuditEvent]) -> str:
    first = group[0]
    what = {"baseline": "baseline", "candidate": "candidate", "replication": "replication",
            "analysis": "analysis", "verification": "verification",
            # Diagnose and repair (harness.loop.repair): pytest runs whose
            # failures on the original version are what they must show.
            "reproduction": "reproduction run", "regression": "regression check run",
            "suite": "original tests run"}.get(first.purpose, first.purpose)
    mine = first.purpose in ("reproduction", "regression", "suite")
    of = (f" on {first.candidate_id}" if mine else f" {first.candidate_id}") if first.candidate_id \
        else (" on the original version" if mine else "")
    out = f"{len(group)} measurement{'s' if len(group) != 1 else ''}: {what}{of}"
    keys = [k for k in (first.metrics or {}) if all(k in (g.metrics or {}) for g in group)]
    if keys:
        k = keys[0]
        vals = [float(g.metrics[k]) for g in group]
        mean = sum(vals) / len(vals)
        out += f" {k} {_num(mean)}" + (f" ± {_num((max(vals) - min(vals)) / 2)}" if len(vals) > 1 else "")
    failed = sum(1 for g in group if g.exit_code != 0)
    if failed and first.purpose in ("reproduction", "regression") and not first.candidate_id:
        # On the original version the reproduction and the regression check
        # must fail: that is what shows the defect.
        out += f"; {failed} failed there, as the defect makes it"
    elif failed:
        out += f"; {failed} exited with an error"
    if any(g.exploratory for g in group):
        out += " (exploratory)"
    return out + "."


# Headings an outcome's ``detail`` may begin with: the engine's own words
# (harness.loop.engine.OUTCOME_WORDS and "Final checks failed"), this module's
# OUTCOME_WORDS, and "Stopped at a bound", which nothing in this version writes.
_ENGINE_OUTCOME_HEADS = ("Completed", "Valid negative result", "Target not reached", "Target not met",
                         "Out of bounds", "Stopped at a bound", "Bounds reached", "Blocked",
                         "Final checks failed", "Not verified")


_JSON_DICT = re.compile(r"\{[^{}]*\}")
_TIME_METRIC = re.compile(r"(^|_)(seconds|secs|s|time|duration|latency|elapsed)$")


# Returns a loop outcome's detail in words: the outcome's name not repeated, and any
# metric result recorded as JSON said with units and precision (metric_words, preferring
# the outcome's best score), beside the baseline Haskap measured when there is one.
def outcome_detail(e: events.AuditEvent, measurements: Iterable[events.AuditEvent] = ()) -> str:
    detail = _unprefixed(e.detail)
    best = (getattr(e, "best", None) or {}).get("score") if isinstance(getattr(e, "best", None), dict) else None
    base = _baseline(measurements)

    # Replaces one JSON object match with its metric words when it is a dict of numbers;
    # otherwise returns the text unchanged.
    def said(m: re.Match) -> str:
        try:
            got = json.loads(m.group(0))
        except ValueError:
            return m.group(0)
        if not isinstance(got, dict) or not got or not all(
                isinstance(v, int | float) and not isinstance(v, bool) for v in got.values()):
            return m.group(0)
        return metric_words(best if isinstance(best, dict) and best else got, base)
    return _JSON_DICT.sub(said, detail)


# Returns each metric's mean over the non-exploratory baseline measurements that recorded it.
def _baseline(measurements: Iterable[events.AuditEvent]) -> dict[str, float]:
    seen: dict[str, list[float]] = {}
    for m in measurements:
        if getattr(m, "purpose", "") != "baseline" or getattr(m, "exploratory", False):
            continue
        for k, v in (m.metrics or {}).items():
            seen.setdefault(k, []).append(float(v))
    return {k: sum(v) / len(v) for k, v in seen.items() if v}


# Returns x to n significant figures, never as an exponent.
def _sig(x: float, n: int = 3) -> str:
    if x == 0:
        return "0"
    exp = int(f"{abs(x):e}".split("e")[1])
    if exp >= n - 1:
        return f"{round(x, -(exp - n + 1)):,.0f}"
    digits = n - 1 - exp
    out = f"{x:.{digits}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out


# Returns a time in seconds in its natural unit (µs, ms or s) to 3 significant figures.
def _duration_words(seconds: float) -> str:
    if seconds < 1e-4:
        return f"{_sig(seconds * 1e6)} µs"
    if seconds < 0.1:
        return f"{_sig(seconds * 1e3)} ms"
    return f"{_sig(seconds)} s"


# Returns a metric result in words: a time metric in its natural unit with the recorded
# number beside it and how many times faster or slower than the baseline; any other
# metric by name and value with its baseline.
def metric_words(score: dict, baseline: dict | None = None) -> str:
    out = []
    for name, value in score.items():
        v, b = float(value), (baseline or {}).get(name)
        if _TIME_METRIC.search(str(name)):
            text = f"{_duration_words(v)} ({name} {_sig(v)})"
            if b and v > 0:
                r = b / v
                text += (f", {_sig(r, 2)}× faster than the baseline {_duration_words(b)}" if r >= 1.05
                         else f", {_sig(1 / r, 2)}× slower than the baseline {_duration_words(b)}" if r <= 0.95
                         else f", about the same as the baseline {_duration_words(b)}")
        else:
            text = f"{name} {_sig(v)}" + (f" (baseline {_sig(b)})" if b is not None else "")
        out.append(text)
    return "; ".join(out)


# Returns an outcome's detail without the outcome's name in front (an engine heading or
# a blueprint's own outcome title).
def _unprefixed(detail: str) -> str:
    d = str(detail or "").strip()
    head, sep, rest = d.partition(": ")
    if not sep:
        return d
    if head in _ENGINE_OUTCOME_HEADS:
        return rest
    from harness.workflow import blueprints as bp

    try:
        # A blueprint's own title for an outcome (harness.loop.engine says it first).
        titles = {t for b in bp.blueprints().values() for t in b.outcome_titles.values()}
    except bp.BlueprintError:
        titles = set()
    return rest if head in titles else d


# Returns a decision's recorded reason without the transition it repeats ("a -> b: ")
# and without the fallback's "no earlier condition held".
def _why(reason: str, frm: str, to: str) -> str:
    r = str(reason or "").strip()
    for prefix in (f"{frm} -> {to}: ", f"{frm} → {to}: "):
        r = r.removeprefix(prefix)
    if r.startswith("no earlier condition held"):
        r = r[len("no earlier condition held"):].lstrip(". ").strip()
    return r


# Returns a measured number as a person reads it: whole with separators from 1,000 up,
# else about four significant figures (never an exponent).
def _num(x: float) -> str:
    if abs(x) >= 1000:
        return f"{x:,.0f}"
    if x == 0:
        return "0"
    digits = max(0, 3 - int(f"{abs(x):e}".split("e")[1]))
    out = f"{x:.{digits}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out


# Returns text on one line, cut to 300 characters with an ellipsis, without a final period.
def _clause(text: str) -> str:
    t = " ".join(str(text or "").split())
    t = t[:300].rstrip() + ("…" if len(t) > 300 else "")
    return t.rstrip(".")


# Returns _clause(text) capitalised with a final period ("" for none).
def _sentence(text: str) -> str:
    t = _clause(text)
    return (t[:1].upper() + t[1:] + ".") if t else ""


# Returns the Activity row's state for a loop or context event (done, warning, failed
# or blocked) from its kind, outcome, blocking flag or validation.
def state_word(e: events.AuditEvent) -> str:
    n = e.EVENT
    if n == "loop_outcome":
        return {"completed": "done", "negative_result": "done", "target_unmet": "warning",
                "resources_exhausted": "warning", "external_blocker": "blocked"}.get(e.kind, "done")
    if n == "loop_handoff":
        from harness.ui import composition

        return composition.handoff_state(e.model_dump())
    if n == "ledger_finding":
        if e.blocking and e.detector in ("check_failed", "unsupported_claim"):
            from harness.loop import blocks

            if blocks.parse(e.detail)["kind"] == "reproduction":
                # A reproduction Haskap's check refused or did not see fail: a
                # failed check, not a warning about a claim.
                return "failed"
        return "warning" if e.blocking else "done"
    if n == "ledger_verified":
        return "failed" if e.status == "failed" else "done"
    if n == "stall_diagnosed":
        return "warning"
    if n in ("session_continued", "context_restored", "handoff_supplied"):
        return "done" if e.validated else "failed"
    if n == "operation_ambiguous":
        return "warning"
    return "done"


# Returns a carried ledger_verified record in words (harness.loop.carry.words), or "".
def _carried_words(e: events.AuditEvent) -> str:
    if getattr(e, "status", "") != "carried":
        return ""
    from harness.loop import carry

    return carry.words(e.requirement_id, getattr(e, "due", None) or {}) + "."


# Returns a handed-on loop's Activity line naming the workflow it was handed to, from
# the loop_handoff recorded after it; words unchanged otherwise.
def _handed_on_to(e: events.AuditEvent, after: Iterable[events.AuditEvent], words: str) -> str:
    if e.status != "handed_on":
        return words
    nxt = next((x for x in after if x.EVENT == "loop_handoff" and x.from_blueprint == e.blueprint), None)
    if nxt is None or not nxt.to_blueprint:
        return words
    tail = "the next workflow of this run."
    if not words.endswith(tail):
        return words
    return f"{words[:-len(tail)]}{_blueprint_name(nxt.to_blueprint)}."


# Builds the Activity entries for the loop and context events (story.timeline), one per
# event in log order, with consecutive measurements of the same purpose and candidate as
# one entry; each keeps the index of the record(s) it came from.
def timeline_entries(audit: list[events.AuditEvent]) -> list[dict]:
    out: list[dict] = []
    group: list[tuple[int, events.AuditEvent]] = []
    agents = {(getattr(e, "agent", ""), _role(e)) for e in audit
              if e.EVENT in ACTIVITY_EVENTS and getattr(e, "agent", "")}

    # Returns an agent's name, taking its role from its other events when none is given.
    def name(agent: str, role: str) -> str:
        # The role's name alone when one agent of the run has it.
        if not role:
            role = next((r for a, r in agents if a == agent and r), "")
        return agent_name(agent, role)

    # Returns one loop Activity entry for record i.
    def entry(i: int, e: events.AuditEvent, words: str, state: str, **kw) -> dict:
        return {"id": f"event:{i}", "kind": "event", "event": "loop", "loop_event": e.EVENT,
                "start": _ts(e), "end": "", "round": 0, "candidate_id": getattr(e, "candidate_id", "") or "",
                "builder_id": "", "role": _role(e), "agent": getattr(e, "agent", "") or "",
                "record": i, "words": words, "state": state, **kw}

    # Appends the pending measurement group as one entry and clears it.
    def flush() -> None:
        if group:
            i0, e0 = group[0]
            # On the original version the reproduction and the regression
            # check must fail (measurement_words): expected, not a warning.
            expected = e0.purpose in ("reproduction", "regression") and not e0.candidate_id
            out.append(entry(i0, e0, measurement_words([e for _, e in group]),
                             "warning" if any(e.exit_code for _, e in group) and not expected
                             else "done",
                             records=[i for i, _ in group],
                             measurements=[e.measurement_id for _, e in group]))
            group.clear()

    before: list[events.AuditEvent] = []
    for i, e in enumerate(audit):
        if e.EVENT == "measurement":
            if group and (group[0][1].purpose, group[0][1].candidate_id) != (e.purpose, e.candidate_id):
                flush()
            group.append((i, e))
            before.append(e)              # an outcome's metric is said against the baseline
            continue
        if e.EVENT in ACTIVITY_EVENTS:
            flush()
            words = activity_words(e, name=name, previous=before)
            if words and e.EVENT == "loop_outcome":
                words = _handed_on_to(e, audit[i + 1:], words)
            if words:
                out.append(entry(i, e, words, state_word(e)))
        if e.EVENT in ("chain_transition", "ledger_finding", *_WITNESS_EVENTS, *_PAUSE_EVENTS):
            before.append(e)
    flush()
    return out
