# harness/context/planner_context.py
# Purpose: A Task Planner turn's project context: asks for the pack, gives the block and the
#   project_context tool to the model, checks what it cites, and records what was supplied.
# Used by: harness.agents.spec.

# One turn process (spec.metered_run) asks once, at its start, for the PROJECT CONTEXT pack
# of its conversation (harness.context.project_context.pack): inside the turn's sandbox
# through its supervisor (harness.runtime.record_scope.project_context, which takes the
# conversation from the command's scope and decides eligibility on the host), else in this
# process. Every model call of the turn gets the same block, placed by spec._ask after the
# workflow menus and before the conversation, so the person's words come last. When context
# was supplied and the conversation has at least MIN_REQUESTS_LEFT planning requests left,
# the model call is also given the project_context tool
# (harness.context.project_context_tool), at most min(3, left - 2) calls per model call;
# each call is followed by a model step the request ledger counts.
# What a model call was given ("supplied": the block's items, and the items its tool calls
# returned in that call) is the only thing it may cite in context_used (problems), the only
# thing carried into the task (ticket_refs, with Haskap's own copy of each item), and the
# only thing recorded on the turn (record: Turn.context and a ProjectContextSupplied event),
# and only after a model answered. Retrieved items that did not fit the budget are counted,
# never listed. Nothing here sends a request, searches the web, or reads another
# conversation itself; on any failure the turn goes on without project context and the pack
# says so (state "unavailable").

from __future__ import annotations

import contextvars
import threading
from dataclasses import dataclass, field
from pathlib import Path

# The pack of the turn running in this context (design: one per turn process).
PACK: contextvars.ContextVar[dict | None] = contextvars.ContextVar("planner_pack", default=None)
MIN_REQUESTS_LEFT = 3
# The most items one task carries (Ticket.project_context).
MAX_TICKET_REFS = 8
# The longest excerpt a task carries for one item.
MAX_TICKET_TEXT = 300

# The roles an item is shown to when the planner names none, by its kind
# (harness.context.project_sources.KINDS); any other kind is shown to every role.
DEFAULT_ROLES: dict[str, tuple[str, ...]] = {
    **{k: ("all",) for k in ("requirement", "constraint", "acceptance_criterion",
                             "user_decision", "user_feedback", "completed_work", "goal",
                             "user_instruction")},
    **{k: ("builder", "test_engineer", "evaluator") for k in ("measured_result", "test_passed",
                                                              "test_failed")},
    **{k: ("researcher",) for k in ("research_finding", "research_hypothesis")},
    **{k: ("builder", "reviewer") for k in ("known_issue", "failed_attempt")},
}


# One turn's state: the pack, the tool handle and bounds, what the current model call was
# given (prompt items, then tool items in the order they came) and its tool calls.
@dataclass
class _Turn:
    session_id: str
    pack: dict
    handle: str | None = None
    per_call: int = 0
    tool_items: dict = field(default_factory=dict)
    tool_calls: list = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


_TURN: contextvars.ContextVar[_Turn | None] = contextvars.ContextVar("planner_turn", default=None)


# Returns: The pack a turn has when it gets none: state "unavailable" with why.
def _unavailable(why: str) -> dict:
    return {"v": 1, "pack_id": "", "state": "unavailable", "why": why, "project_id": "",
            "project_name": "", "index": {"ready": False, "indexed": 0, "known": 0},
            "budget_chars": 0, "retrieved": 0, "dropped_for_budget": 0, "items": [],
            "conflicts": [], "block": "", "tool": {"offered": False, "calls": 0}}


# Returns: Where runs are kept, as the index names them: [("live", runs root),
#   ("archive", archive root)] (harness.context.project_indexer.roots_of).
def _roots(config) -> list:
    from harness.context import project_indexer

    return project_indexer.roots_of(config)


# Returns: The words the pack is searched by: the opening request and the person's latest
#   message (for a revision turn, that is their feedback). Never anything but the person's.
def _query(session) -> str:
    latest = next((t.text for t in reversed(session.turns) if t.who == "human"), "")
    return "\n".join(x for x in (session.objective, latest if latest != session.objective
                                 else "") if x)


# Asks for the turn's pack and decides whether the project_context tool is offered.
# Inputs: session is the conversation (spec_session.Session); config the turn's
#   configuration (its runs and archive roots).
# Returns: the pack (harness.context.project_context PACK shape), state "unavailable" when it
#   could not be had.
# Side effects: sets PACK and this context's turn state; registers the tool's scope.
def begin(session, tickets_root: Path, config) -> dict:
    from harness.agents import spec as spec_mod
    from harness.runtime import record_scope

    rev = getattr(session, "revision", None) or {}
    # The run being revised is in the revision's own facts (harness.record.revision.facts):
    # its lineage is not given twice.
    exclude = [str(rev["run_id"])] if rev.get("state") == "planning" and rev.get("run_id") \
        else []
    chain = spec_mod.planner_chain(session)
    query = _query(session)
    try:
        chars = len(spec_mod.transcript(session))
    except Exception:  # noqa: BLE001 - only sizes the budget
        chars = sum(len(t.text) for t in session.turns)
    roots: list = []
    try:
        pack = record_scope.project_context({
            "op": "project_context", "mode": "pack", "query": query, "chain": chain,
            "transcript_chars": chars, "exclude_runs": exclude,
            "repo": str(getattr(session, "repo_path", "") or "")})
        if pack is None:
            from harness.context import project_context

            roots = _roots(config)
            pack = project_context.pack(Path(tickets_root), roots, session, chain=chain,
                                        transcript_chars=chars, exclude_runs=exclude,
                                        repo=str(getattr(session, "repo_path", "") or ""),
                                        query=query)
    except Exception as exc:  # noqa: BLE001 - the turn goes on without project context
        pack = _unavailable(f"index_error: {type(exc).__name__}")
    if not isinstance(pack, dict) or pack.get("error"):
        pack = _unavailable("index_error: " + str((pack or {}).get("error") or "no answer")
                            if isinstance(pack, dict) else "index_error: no answer")
    pack = {**_unavailable(""), **pack}
    st = _Turn(session_id=session.session_id, pack=pack)
    # The tool: only with project context supplied (more detail on what was found, or a
    # search in other words), and only while the conversation has requests to spare for
    # the model steps a call adds.
    if pack.get("state") == "supplied" and pack.get("items"):
        try:
            from harness.subscription import planning_requests

            left = int(planning_requests.usage(tickets_root, session.session_id)["left"])
        except Exception:  # noqa: BLE001 - unknown: not offered
            left = 0
        if left >= MIN_REQUESTS_LEFT:
            from harness.context import project_context_tool as tool

            st.per_call = min(tool.MAX_CALLS_PER_MODEL_CALL, left - 2)
            st.handle = tool.register(tool.Scope(
                session_id=session.session_id, tickets_root=Path(tickets_root),
                roots=roots or _safe_roots(config), per_call=st.per_call,
                on_answer=lambda *a: _took(st, *a)))
    pack["tool"] = {"offered": st.handle is not None, "calls": st.per_call}
    try:
        pack["block"] = _block_of(pack)
    except Exception as exc:  # noqa: BLE001 - the turn goes on without project context
        from harness.context import project_context_tool as tool

        tool.forget(st.handle)
        pack = _unavailable(f"index_error: {type(exc).__name__}")
        st = _Turn(session_id=session.session_id, pack=pack)
    _TURN.set(st)
    PACK.set(pack)
    return pack


# Returns: _roots(config), or [] when they cannot be had (the supervisor's own are used
#   inside a sandbox).
def _safe_roots(config) -> list:
    try:
        return _roots(config)
    except Exception:  # noqa: BLE001
        return []


# Returns: The block the model calls are given: the pack's rendered block, with the tool
#   line when the tool is offered; "" when nothing is supplied.
def _block_of(pack: dict) -> str:
    if pack.get("state") != "supplied" or not pack.get("items"):
        return ""
    from harness.context import project_context

    return project_context.render_block(
        pack, tool_calls=pack["tool"]["calls"] if pack["tool"]["offered"] else 0)


# Keeps what one tool call returned as given to the current model call.
def _took(st: _Turn, command: str, query: str, ref: str, items: list, chars: int) -> None:
    with st.lock:
        for it in items:
            r = str(it.get("ref") or "")
            if r and r not in st.tool_items and r not in _prompt_refs(st):
                st.tool_items[r] = {**it, "via": "tool"}
        st.tool_calls.append({"command": command, "query": query if command == "search" else "",
                              "ref": ref if command == "read" else "",
                              "refs": [str(it.get("ref") or "") for it in items],
                              "chars": int(chars)})


# Returns: The refs of the pack's items in the block (supplied with every model call).
def _prompt_refs(st: _Turn) -> list[str]:
    if not st.pack.get("block"):
        return []
    return [str(i.get("ref")) for i in st.pack.get("items") or [] if i.get("ref")]


# Returns: The block for the turn's model calls ("" when none).
def block() -> str:
    st = _TURN.get()
    return str(st.pack.get("block") or "") if st is not None else ""


# Returns: The tool handle for the next model call (None when the tool is not offered).
# Side effects: starts that model call: what earlier calls' tools returned is no longer what
#   this call was given, and its tool calls count from zero.
def tool_handle() -> str | None:
    st = _TURN.get()
    if st is None:
        return None
    from harness.context import project_context_tool as tool

    with st.lock:
        st.tool_items = {}
        st.tool_calls = []
    tool.new_call(st.handle)
    return st.handle


# Returns: Every item the current model call was given, by ref: the block's ("prompt"),
#   then what its tool calls returned ("tool").
def supplied() -> dict[str, dict]:
    st = _TURN.get()
    if st is None:
        return {}
    by_ref = {str(i["ref"]): {**i, "via": "prompt"} for i in st.pack.get("items") or []
              if i.get("ref") and str(i["ref"]) in _prompt_refs(st)}
    with st.lock:
        by_ref.update({r: v for r, v in st.tool_items.items() if r not in by_ref})
    return by_ref


# Returns: The refs out.context_used names that were supplied, in order, each once.
def note_cited(out) -> list[str]:
    given = supplied()
    seen: list[str] = []
    for c in getattr(out, "context_used", None) or []:
        r = str(getattr(c, "ref", "") or "").strip()
        if r in given and r not in seen:
            seen.append(r)
    return seen


# Returns: A problem for each ref out.context_used names that this model call was not given
#   (checked with the task's other problems before a task or revision plan is accepted).
def problems(out) -> list[str]:
    given = supplied()
    bad: list[str] = []
    for c in getattr(out, "context_used", None) or []:
        r = str(getattr(c, "ref", "") or "").strip()
        if r not in given and r not in bad:
            bad.append(r)
    return [f"context_reference: {r or '(empty)'} was not given to you; cite only ids from "
            "PROJECT CONTEXT or the project_context tool" for r in bad]


# Returns: Where an item came from, in words: 'conversation "t" (id), run r, candidate c,
#   date'.
def _source(it: dict) -> str:
    cid = str(it.get("conversation_id") or "")
    out = f'conversation "{" ".join(str(it.get("conversation_title") or it.get("title") or "untitled").split())}"'
    out += f" ({cid})" if cid else ""
    if it.get("run_id") and it.get("run_id") != cid:
        out += f", run {it['run_id']}"
    if it.get("candidate_id"):
        out += f", candidate {it['candidate_id']}"
    if it.get("ts"):
        out += f", {str(it['ts'])[:10]}"
    for a in it.get("also") or []:
        # The same words in another conversation (project_context._merged).
        out += (f'; also conversation "{" ".join(str(a.get("conversation_title") or "untitled").split())}"'
                f' ({a.get("conversation_id") or ""}), {str(a.get("ts") or "")[:10]}')
    return out


# Returns: The items the task carries for the run's agents: each cited item that was
#   supplied, as Haskap supplied it (never the model's words), with the roles the planner
#   named or the default for its kind; at most MAX_TICKET_REFS.
def ticket_refs(out) -> tuple:
    from harness.models import ContextRef

    given = supplied()
    refs = []
    named = {str(getattr(c, "ref", "") or "").strip(): list(getattr(c, "roles", None) or [])
             for c in getattr(out, "context_used", None) or []}
    for r in note_cited(out)[:MAX_TICKET_REFS]:
        it = given[r]
        kind = str(it.get("kind") or "note")
        roles = tuple(dict.fromkeys(named.get(r) or ())) or DEFAULT_ROLES.get(kind, ("all",))
        if "all" in roles:
            roles = ("all",)
        text = " ".join(str(it.get("text") or "").split())
        refs.append(ContextRef(ref=r, key=str(it.get("key") or ""), kind=kind,
                               status=str(it.get("status") or ""),
                               text=text[:MAX_TICKET_TEXT], source=_source(it), roles=roles))
    return tuple(refs)


# Returns: One supplied item as the turn's record keeps it.
def _kept(it: dict) -> dict:
    return {"ref": str(it.get("ref") or ""), "key": str(it.get("key") or ""),
            "conversation_id": str(it.get("conversation_id") or ""),
            "conversation_kind": str(it.get("conversation_kind") or ""),
            "title": str(it.get("conversation_title") or it.get("title") or ""),
            "kind": str(it.get("kind") or ""), "kind_label": str(it.get("kind_label") or ""),
            "status": str(it.get("status") or ""),
            "status_label": str(it.get("status_label") or ""),
            "current": bool(it.get("current", True)), "text": str(it.get("text") or ""),
            "ts": str(it.get("ts") or ""), "run_id": str(it.get("run_id") or ""),
            "candidate_id": str(it.get("candidate_id") or ""),
            "message_id": str(it.get("message_id") or ""),
            "artifact": str(it.get("artifact") or ""),
            "why": it.get("why") if isinstance(it.get("why"), dict) else {},
            "via": str(it.get("via") or "prompt"),
            # The other conversations that said the same words (project_context._merged).
            "also": [{k: str(a.get(k) or "") for k in (
                "key", "conversation_id", "conversation_kind", "conversation_title", "status",
                "status_label", "ts", "run_id", "message_id")}
                for a in it.get("also") or [] if isinstance(a, dict)]}


# Records, after a model answered, what its request was given: one ProjectContextSupplied
# event per way it was given ("prompt", "tool") in the turn's audit log, and returns the
# record the turn this answer adds keeps (Turn.context: spec.advance passes it to append).
# Inputs: answered must be true (nothing is recorded for a call no model answered).
# Returns: the record, or None when nothing was supplied (or not answered).
def record(session, out, *, answered: bool) -> dict | None:
    st = _TURN.get()
    if st is None or not answered:
        return None
    given = supplied()
    if not given:
        return None
    pack = st.pack
    kept = [_kept(v) for v in given.values()]
    with st.lock:
        calls = [dict(c) for c in st.tool_calls]
    context = {
        "pack_id": str(pack.get("pack_id") or ""), "project_id": str(pack.get("project_id") or ""),
        "project_name": str(pack.get("project_name") or ""), "state": str(pack.get("state") or ""),
        "why": str(pack.get("why") or ""), "index": dict(pack.get("index") or {}),
        "budget_chars": int(pack.get("budget_chars") or 0),
        "retrieved": int(pack.get("retrieved") or 0),
        "dropped_for_budget": int(pack.get("dropped_for_budget") or 0),
        "supplied": kept, "cited": note_cited(out), "tool_calls": calls}
    from harness.decide import image_inspection
    from harness.record import events

    audit = image_inspection.AUDIT.get()
    if audit is not None:
        for via in ("prompt", "tool"):
            items = [k for k in kept if k["via"] == via]
            if not items:
                continue
            chars = (len(pack.get("block") or "") if via == "prompt"
                     else sum(c.get("chars", 0) for c in calls))
            audit.record(events.ProjectContextSupplied(
                session_id=session.session_id, project_id=str(pack.get("project_id") or ""),
                pack_id=str(pack.get("pack_id") or ""), via=via,
                refs=[k["ref"] for k in items], keys=[k["key"] for k in items],
                conversations=list(dict.fromkeys(k["conversation_id"] for k in items)),
                chars=int(chars), budget_chars=int(pack.get("budget_chars") or 0),
                retrieved=int(pack.get("retrieved") or 0),
                index_state=dict(pack.get("index") or {}), answered=True))
    return context


# Ends the turn: forgets the tool's scope and this context's pack.
def end() -> None:
    st = _TURN.get()
    if st is not None:
        from harness.context import project_context_tool as tool

        tool.forget(st.handle)
    _TURN.set(None)
    PACK.set(None)
