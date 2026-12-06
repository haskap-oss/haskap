# harness/ui/conversation_care.py
# Purpose: Serves conversation deletion, Trash, restore, Pin and automatic cleanup for the UI server, and runs the periodic cleanup.
# Used by: harness.ui.server, harness.cli (command_refusal).
# Routes (every one needs the owner's session, Handler._locked; answered by answer_get and
# answer_post):
#   GET  /api/trash                         the conversations in Trash and the settings.
#   GET  /api/conversation-settings         the conversation settings (and auto_group).
#   GET  /api/conversation-settings/preview?days=N   how many conversations a cleanup of N
#                                           days would move to Trash now.
#   POST /api/conversation-settings         {ask_before_delete, auto_cleanup,
#                                           auto_cleanup_days, auto_group}: saved.
#   POST /api/session/<id>/trash            {dont_ask}: moved to Trash (dont_ask true also
#                                           saves ask_before_delete false).
#   POST /api/session/<id>/restore          back from Trash (Undo too).
#   POST /api/session/<id>/purge            {confirm: true}: deleted permanently, from Trash.
#   POST /api/session/<id>/pin              {pinned}: kept from automatic cleanup.
# <id> is a conversation, or a run started without one (from a terminal): such a run is listed
# as its own entry and goes to Trash, back and away the same way, by the same rules; only its
# store record and its place in the list change, never its run folder.
# Any other write to a conversation in Trash (a message, a retry, a run of its task) is refused
# with how to restore it. So is every write to a run of a conversation in Trash or deleted
# permanently (run_hold: approve, publish, mark ready, merge, Request changes, resume,
# continuation, Run verification, drafts), except Stop. The conversation's own controls,
# rename, move and pin are its explicit activity (touch). The records and rules are
# harness.decide.conversation_trash; the store is harness.decide.conversations.
# A permanent deletion also drops the conversation's rows from the project context index and
# the person's knowledge overrides of it (_forget_context). A conversation with Haskap's
# workspace (harness.haskap_agents.workspace) stays with it in Trash (listed with its size; the
# person cannot delete its files there, nor can Haskap write to it), comes back on Restore, and
# is deleted with it permanently.
# Sweeper runs sweep() when the server starts and every SWEEP_SECONDS (or when woken after
# the settings change): it deletes what has been in Trash for the retention, then, when
# automatic cleanup is on, moves the inactive conversations to Trash. It reads records only
# and asks no model provider anything.

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

from harness.decide import conversation_trash as ct

SWEEP_SECONDS = 3600.0
# The conversation routes after which a conversation counts as used (its last activity).
TOUCH_ACTIONS = ("turn", "edit", "change-task", "planning-requests", "retry", "paid-backups", "stop",
                 "test-command", "exclude-reference", "recheck", "clarification")
_SESSION_POST = re.compile(r"^/api/session/([A-Za-z0-9_-]{1,64})/([a-z-]+)$")
_CONV_POST = re.compile(r"^/api/conversation/([A-Za-z0-9_-]{1,64})/(rename|move)$")
_RUN_POST = re.compile(r"^/api/run/([A-Za-z0-9_.-]{1,80})/(.+)$")
# The run writes a run of a conversation in Trash still takes: stopping it is never refused.
RUN_FREE = frozenset({"stop"})
# (The refusal of a write to a conversation in Trash is answer_post's: "This conversation is in
# Trash. Restore it from Trash to continue.")


# Returns: One row per run folder (harness.record.run_dirs), with what Trash reads of it:
#   {"run_id", "source", "session_id", "spec_turn_of", "conversation_id" (as the sidebar names
#   it, harness.ui.run_naming), "resumed_from", "live" and "running" (a live run whose records
#   do not say it ended, run_dirs.is_running), "started" and "ended" (its run_end's time, "")}. The old run page's list (its publication,
#   approval and pause states) went with it (M13 S4): no loop run is published, approved or
#   resumed from this page any more, and a run still going still holds its conversation.
# Errors: Whatever reading the run folders raises; a caller that cannot read the runs refuses.
def run_rows(state) -> list[dict]:
    from harness.record import run_dirs
    from harness.ui import conversation_list, run_naming

    rows = []
    for source, d in run_dirs.run_dirs(state.roots):
        f = conversation_list.run_facts(d)
        going = source == "live" and run_dirs.is_running(d)
        turn = f.get("spec_turn_of") or ""
        rows.append({"run_id": d.name, "source": source, "session_id": f.get("session_id") or "",
                     "spec_turn_of": "" if turn == "-" else turn,
                     "resumed_from": f.get("resumed_from") or "", "live": going,
                     "running": going, "started": f.get("started") or "", "ended": _ended(d)})
    names = run_naming.name_runs(run_naming.facts_of(state),
                                 conversation_list.session_heads(state.tickets_root))
    for row in rows:
        row["conversation_id"] = (names.get(row["run_id"]) or {}).get("conversation_id") or ""
    return rows


# Returns: The time run_dir's audit log records its run_end, or "".
def _ended(run_dir) -> str:
    from harness.record.jsonl import read_jsonl

    try:
        ends = [r for r in read_jsonl(run_dir / "audit.jsonl") if r.get("event") == "run_end"]
    except (OSError, ValueError):
        return ""
    return str(ends[-1].get("ts") or "") if ends else ""


# Returns: The rows of conversation sid's runs: those linked to it, those it owns as the run
#   list names them (conversation_id: a revision or a continuation of its runs, harness.ui.
#   run_naming), its recorded runs and its own turn records; for a run started without a
#   conversation, its own row.
def rows_of(sid: str, rows: list[dict], run_ids=()) -> list[dict]:
    own = {*run_ids, sid}
    return [r for r in rows if r.get("session_id") == sid or r.get("spec_turn_of") == sid
            or r.get("conversation_id") == sid or r.get("run_id") in own]


# Returns: Whether session is a clarification conversation that is not finished
#   (Session.clarification, harness.record.revision: state "open" or "answered" until it is
#   "closed"; a record without a readable state counts as not finished).
def clarification_open(session) -> bool:
    c = getattr(session, "clarification", None)
    if not isinstance(c, dict) or not c:
        return False
    return str(c.get("state") or "") != "closed"


# Returns: Whether a turn of Haskap of the session runs now (UIState.effective_turn).
def turn_running(state, session) -> bool:
    from harness.ui.server import _answered

    op = state.effective_turn(session.session_id, session.operation, session.run_ids,
                              answered=_answered(session.status, session.awaiting_human,
                                                 session.turns[-1].ts if session.turns else "",
                                                 session.operation))
    return bool(op and op.get("state") == "running")


# Returns: Each reason conversation sid (session, or None when unreadable) cannot be moved
#   to Trash or deleted now (conversation_trash.blockers), from rows (run_rows()).
def blockers_of(state, sid: str, session, rows: list[dict]) -> list[dict]:
    mine = rows_of(sid, rows, getattr(session, "run_ids", ()) or ())
    return ct.blockers(mine, turn_running=session is not None and turn_running(state, session),
                       clarification_open=clarification_open(session), all_rows=rows)


# Returns: Whether sid is a run started without a conversation (from a terminal): a run folder
#   whose run names no conversation (harness.ui.run_naming.for_run) and is no turn record.
def loose_run(state, sid: str) -> bool:
    from harness.record import run_dirs
    from harness.ui import run_naming

    if not sid.startswith("run-") or run_dirs.find_run(state.roots, sid) is None:
        return False
    try:
        named = run_naming.for_run(state, sid)
    except Exception:  # noqa: BLE001 - a run that cannot be named is not offered
        return False
    return bool(named) and not named.get("conversation_id") and named.get("run_number") is None \
        and named.get("display_label") != run_naming.TURN_LABEL


# Returns: The session (None when its file cannot be read), and whether its file exists.
def _session(state, sid: str):
    from harness.decide import spec_session

    try:
        path = spec_session.path_for(state.tickets_root, sid)
    except spec_session.SessionError:
        return None, False
    try:
        return spec_session.load(state.tickets_root, sid), True
    except spec_session.SessionError:
        return None, path.exists()


# Returns: Whether sid is a conversation with Haskap (harness.haskap_agents: "planner-<id>")
#   whose record is saved. These sit in the sidebar beside sessions and go to Trash, are
#   restored, pinned and deleted the same way; their record is their one file.
def planner_conv(sid: str) -> bool:
    if not isinstance(sid, str) or not sid.startswith("planner-"):
        return False
    from harness.haskap_agents import conversation

    try:
        return (conversation.store() / f"{sid}.json").is_file()
    except Exception:  # noqa: BLE001 - an unreadable store holds no such conversation
        return False


# Returns: The saved record of conversation with Haskap sid ({} when unreadable).
def _planner_doc(sid: str) -> dict:
    import json

    from harness.haskap_agents import conversation

    try:
        doc = json.loads((conversation.store() / f"{sid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The runs started from conversation with Haskap sid's plan (their ids).
def _planner_runs(sid: str) -> list[str]:
    return [str(r.get("run_id") or "") for r in _planner_doc(sid).get("runs") or []
            if isinstance(r, dict) and r.get("run_id")]


# Returns: Each reason conversation with Haskap sid cannot go to Trash or be deleted now
#   (conversation_trash.blockers' shape): Haskap answering in it, or a run of its plan still
#   going (starting, running, waiting for you, paused).
def _planner_blockers(state, sid: str) -> list[dict]:
    from harness.haskap_agents import conversation
    from harness.ui.words import tr

    out = ct.blockers([], turn_running=conversation._lock(sid).locked())
    mine = set(_planner_runs(sid))
    if not mine:
        return out
    try:
        from harness.ui import host_runs

        listed = host_runs.listing(state).get("runs") or []
    except Exception:  # noqa: BLE001 - its runs are then taken as finished
        listed = []
    for r in listed:
        if r.get("run_id") in mine and r.get("state") in ("starting", "running", "waiting",
                                                            "paused"):
            out.append({"state": "running", "run_id": r["run_id"],
                        "words": tr("A run started from this conversation is still going."),
                        "todo": tr("Stop it, or let it finish.")})
    return out


# Returns: The conversation's title for Trash and messages, as the sidebar titles it
#   (harness.ui.run_naming.conversation_title: a person's own title, "Changes to ..." for a
#   clarification, else a concise one from its request or its run's task).
def _title(state, sid: str) -> str:
    from harness.ui import run_naming
    from harness.ui.words import tr

    if planner_conv(sid):
        doc = _planner_doc(sid)
        return ((doc.get("task") or {}).get("title") or (doc.get("workflow") or {}).get("name")
                or str(doc.get("request") or "")[:80] or tr("Conversation with Haskap"))
    try:
        return run_naming.conversation_title(state, sid)
    except Exception:  # noqa: BLE001 - a title, never a reason an action fails
        return run_naming.UNTITLED


# Returns: Why run_id takes no write now, or None: the conversation it belongs to (as the run
#   list names it, harness.ui.run_naming.owner_of; or as a Trash journal line recorded its runs),
#   or the run itself when it was started without one, is in Trash ("trashed") or was deleted
#   permanently ("deleted"). {"state", "conversation_id", "title" ("" once deleted), "kind"
#   (the run's own entry: "run"; else "session"), "error" (the refusal's words)}.
def run_hold(state, run_id: str) -> dict | None:
    from harness.decide import conversations
    from harness.ui import run_naming
    from harness.ui.words import tr

    root = state.tickets_root
    hidden = ct.hidden_sessions(root)
    if not hidden:
        return None
    try:
        owner = run_naming.owner_of(state, run_id)
    except Exception:  # noqa: BLE001 - the journal below still names its conversation
        owner = ""
    found = [c for c in (owner, run_id) if c]
    found += [str(x.get("id") or "") for x in ct.journal(root)
              if x.get("event") in ("trashed", "deleted") and run_id in (x.get("runs") or ())]
    cid = next((c for c in found if c in hidden), "")
    if not cid:
        return None
    kind = "run" if cid == run_id else "session"
    if cid in ct.deleted_ids(root) and not conversations.get(root, cid).get("trashed_at"):
        return {"state": "deleted", "conversation_id": cid, "title": "", "kind": kind,
                "error": tr("This run was deleted permanently, so nothing more can be done with "
                            "this run: it cannot be approved, published or continued. Its "
                            "record stays readable.") if kind == "run" else
                tr("This run's conversation was deleted permanently, so nothing more can be "
                   "done with this run: it cannot be approved, published or continued. Its "
                   "record stays readable.")}
    return {"state": "trashed", "conversation_id": cid, "title": _title(state, cid),
            "kind": kind,
            "error": tr("This run is in Trash. Restore it to approve, publish or continue this "
                        "run.") if kind == "run" else
            tr("This run's conversation is in Trash. Restore it to approve, publish or "
               "continue this run.")}


# Returns: The store's settings with this module's in force (conversation_trash.settings_of).
def settings(state) -> dict:
    from harness.decide import conversations

    saved = conversations.settings(state.tickets_root)
    return {**saved, **ct.settings_of(saved)}


# Records an explicit action on conversation sid as its last activity (now), unless it does
#   not exist, is in Trash, or was deleted.
def touch(state, sid: str, now=None) -> None:
    from harness.decide import conversations, spec_session

    try:
        if not spec_session.path_for(state.tickets_root, sid).is_file():
            return
    except spec_session.SessionError:
        return
    rec = conversations.get(state.tickets_root, sid)
    if rec.get("trashed_at"):
        return
    conversations.update(state.tickets_root, sid,
                         last_activity=ct.stamp(now or ct.now_utc()))


# Returns: The answer of GET /api/session/<sid> for a conversation whose file cannot be read:
#   {"error", "kind": "deleted" (deleted permanently: its kept runs, "runs": [{"run_id",
#   "label"}], as the Trash journal recorded them and the run list names them) or "missing"
#   (error: the store's words), "session_id"}.
def gone_view(state, sid: str, error: str) -> dict:
    from harness.ui.words import tr

    root = state.tickets_root
    if sid not in ct.deleted_ids(root):
        return {"error": error, "kind": "missing", "session_id": sid}
    ids: list[str] = []
    for x in ct.journal(root):
        if x.get("id") == sid:
            ids += [str(r) for r in x.get("runs") or () if str(r) not in ids]
    try:
        from harness.ui import conversation_list, run_naming

        names = run_naming.name_runs(run_naming.facts_of(state),
                                     conversation_list.session_heads(root))
    except Exception:  # noqa: BLE001 - the runs are named by their ids then
        names = {}
    # A conversation turn's record (writing the task) is no run of it: name_runs leaves it out.
    runs = [{"run_id": r, "label": (names.get(r) or {}).get("display_label") or ""} for r in ids
            if not names or r in names]
    return {"error": tr("This conversation was deleted permanently. Its messages and attached "
                        "files are gone; its runs and their records are kept."),
            "kind": "deleted", "session_id": sid, "runs": runs}


# Moves conversation sid (or a run started without one: its own entry) to Trash (by: who),
#   unless something of it is unfinished
#   (conversation_trash.blocking: automatic cleanup also leaves a change that waits for an
#   approval decision).
# Returns: (200, {"trashed": True, "id", "title", "kind", "trashed_at", "purge_at", "already",
#   "unapproved" (its runs whose change waited for a decision: left unapproved)});
#   404 for no such conversation; 409 {"kind": "blocked", "error", "blockers"}; 503 when the
#   runs cannot be read (nothing is moved).
# Side effects: Sets trashed_at in the store, writes the journal line; dont_ask True saves
#   ask_before_delete False.
def trash(state, sid: str, *, by: str = ct.BY_YOU, dont_ask=None, now=None,
          rows: list[dict] | None = None) -> tuple[int, dict]:
    from harness.decide import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if sid in ct.deleted_ids(root):
        return 404, {"error": tr("This conversation was deleted permanently."),
                     "kind": "missing"}
    session, exists = _session(state, sid)
    kind = ("session" if exists else "planner" if planner_conv(sid)
            else "run" if loose_run(state, sid) else "")
    if not kind:
        return 404, {"error": tr("No conversation {id}.", id=sid), "kind": "missing"}
    rec = conversations.get(root, sid)
    if rec.get("trashed_at"):
        return 200, _trashed_answer(state, sid, rec, already=True)
    try:
        rows = run_rows(state) if rows is None else rows
    except Exception as exc:  # noqa: BLE001 - nothing is moved while the runs cannot be read
        return 503, {"error": tr("The runs could not be read, so nothing was moved to Trash: "
                                 "{error}.", error=type(exc).__name__), "kind": "state"}
    with state._conv_lock:
        session, _exists = _session(state, sid)
        every = (_planner_blockers(state, sid) if kind == "planner"
                 else blockers_of(state, sid, session, rows))
        found = ct.blocking(every, automatic=by == ct.BY_CLEANUP)
        if found:
            return 409, {"error": tr("This run cannot be deleted now. {why}",
                                     why=ct.blocked_words(found)) if kind == "run" else
                         tr("This conversation cannot be deleted now. {why}",
                            why=ct.blocked_words(found)),
                         "kind": "blocked", "blockers": found}
        rec = conversations.update(root, sid, kind=kind, trashed_at=ct.stamp(now))
        mine = (_planner_runs(sid) if kind == "planner" else
                [r.get("run_id") for r in rows_of(sid, rows, getattr(session, "run_ids", ()))])
        ct.record(root, "trashed", sid, at=now, by=by, runs=[r for r in mine if r])
    if dont_ask is True:
        save_settings(state, {"ask_before_delete": False})
    return 200, {**_trashed_answer(state, sid, rec), "unapproved": _unapproved(every)}


# Returns: The run ids among found whose change waited for an approval decision.
def _unapproved(found: list[dict]) -> list[str]:
    return [b["run_id"] for b in found if b["state"] in ct.MANUAL_ALLOWED and b["run_id"]]


# Returns: The answer for a conversation (or a run's own entry) in Trash.
def _trashed_answer(state, sid: str, rec: dict, already: bool = False) -> dict:
    due = ct.purge_at(rec.get("trashed_at"))
    return {"trashed": True, "id": sid, "title": _title(state, sid),
            "kind": rec.get("kind") or "session",
            "trashed_at": rec.get("trashed_at", ""), "purge_at": ct.stamp(due) if due else "",
            "already": already}


# Brings conversation sid back from Trash (Restore, or the toast's Undo): its project and pin
#   are as they were; its last activity is now, so automatic cleanup does not take it again
#   at once.
# Returns: (200, {"restored": True, "id", "already"}) (already: it was not in Trash); 404 when
#   it does not exist or was deleted permanently.
def restore(state, sid: str, *, now=None) -> tuple[int, dict]:
    from harness.decide import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if sid in ct.deleted_ids(root):
        return 404, {"error": tr("This conversation was deleted permanently. It cannot be "
                                 "restored."), "kind": "missing"}
    _session_obj, exists = _session(state, sid)
    kind = conversations.get(root, sid).get("kind") or "session"
    if not exists and not (kind == "run" and loose_run(state, sid)) and not planner_conv(sid):
        return 404, {"error": tr("No conversation {id}.", id=sid), "kind": "missing"}
    with state._conv_lock:
        rec = conversations.get(root, sid)
        if not rec.get("trashed_at"):
            return 200, {"restored": True, "id": sid, "already": True}
        conversations.update(root, sid, kind=kind, trashed_at="", last_activity=ct.stamp(now))
        ct.record(root, "restored", sid, at=now, by=ct.BY_YOU)
    return 200, {"restored": True, "id": sid, "already": False}


# Deletes conversation sid permanently: only from Trash, only with confirm True, and only
#   when nothing of it is unfinished (conversation_trash.blocking; a change that waits for an
#   approval decision does not stop it); conversation_trash.remove_files says what goes.
# Returns: (200, {"deleted": True, "id", "removed", "kept_runs", "unapproved"}); 400 without
#   confirm; 404
#   for no such conversation; 409 when it is not in Trash or is blocked; 503 when the runs
#   cannot be read.
def purge(state, sid: str, *, confirm=False, by: str = ct.BY_YOU, now=None,
          rows: list[dict] | None = None) -> tuple[int, dict]:
    from harness.decide import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if confirm is not True:
        return 400, {"error": tr("Permanent deletion needs your confirmation."), "kind": "input"}
    if sid in ct.deleted_ids(root):
        return 200, {"deleted": True, "id": sid, "already": True, "removed": {},
                     "kept_runs": []}
    session, exists = _session(state, sid)
    run_entry = not exists and conversations.get(root, sid).get("kind") == "run" \
        and loose_run(state, sid)
    planner = not exists and planner_conv(sid)
    if not exists and not run_entry and not planner:
        return 404, {"error": tr("No conversation {id}.", id=sid), "kind": "missing"}
    not_in_trash = (409, {"error": tr("Only a conversation in Trash can be deleted permanently. "
                                      "Move it to Trash first."), "kind": "state"})
    if not conversations.get(root, sid).get("trashed_at"):
        return not_in_trash
    try:
        rows = run_rows(state) if rows is None else rows
    except Exception as exc:  # noqa: BLE001 - nothing is deleted while the runs cannot be read
        return 503, {"error": tr("The runs could not be read, so nothing was deleted: {error}.",
                                 error=type(exc).__name__), "kind": "state"}
    with state._conv_lock:
        if not conversations.get(root, sid).get("trashed_at"):
            return not_in_trash
        session, _exists = _session(state, sid)
        every = (_planner_blockers(state, sid) if planner
                 else blockers_of(state, sid, session, rows))
        found = ct.blocking(every, automatic=False)
        if found:
            return 409, {"error": tr("This conversation cannot be deleted permanently now. {why}",
                                     why=ct.blocked_words(found)),
                         "kind": "blocked", "blockers": found}
        kept = (_planner_runs(sid) if planner else
                [r.get("run_id") for r in rows_of(sid, rows, getattr(session, "run_ids", ()))])
        kept = [r for r in kept if r]
        # A run's own entry has no conversation files: its run folder is kept like any run's.
        # A conversation with Haskap is its one record file (its runs are kept).
        removed = ({} if run_entry else _remove_planner(sid) if planner
                   else ct.remove_files(root, sid))
        conversations.forget(root, sid)
        ct.record(root, "deleted", sid, at=now, by=by, runs=kept)
    _forget_context(root, sid, kept)
    return 200, {"deleted": True, "id": sid, "already": False, "removed": removed,
                 "kept_runs": kept, "unapproved": _unapproved(every)}


# Deletes conversation with Haskap sid's record file and its workspace (Haskap's own folder
#   of files, harness.haskap_agents.workspace, with what is kept of it) (permanent deletion,
#   from Trash), through harness.haskap_agents.conversation.delete: the UI writes nothing itself.
# Returns: {"conversation": whether its file was removed, "workspace": whether it had one}.
def _remove_planner(sid: str) -> dict:
    from harness.haskap_agents import conversation

    return conversation.delete(sid)


# Returns: The bytes of conversation with Haskap sid's workspace (0 for none, or another kind
#   of conversation): it stays with the conversation in Trash and comes back on Restore.
def _workspace_bytes(sid: str) -> int:
    if not str(sid).startswith("planner-"):
        return 0
    try:
        from harness.haskap_agents import workspace

        return workspace.Workspace(sid).size()
    except (OSError, ValueError):
        return 0


# Drops what project context holds of conversation sid, deleted permanently: its rows in the
#   derived index (its session and the runs it owned) and the person's knowledge overrides of
#   them (harness.decide.project_knowledge). Retrieval also leaves out every deleted
#   conversation and the indexer never indexes one again, so a failure here is only said.
def _forget_context(root, sid: str, runs: list[str]) -> None:
    from harness.decide import project_knowledge

    prefixes = [f"s:{sid}:", *(f"r:{r}:" for r in runs)]
    try:
        from harness.context import project_index

        ix = project_index.Index.open(root)
        try:
            prefixes += [f"r:{r}:" for r in ix.runs_of(sid) or []]
            ix.forget_conversation(sid)
        finally:
            ix.close()
    except Exception as exc:  # noqa: BLE001 - the index is derived; retrieval checks deletions
        print(f"the project context index kept rows of {sid}: {type(exc).__name__}",
              file=sys.stderr)
    try:
        project_knowledge.forget_conversation(root, prefixes)
    except Exception as exc:  # noqa: BLE001 - an override of a deleted item is never supplied
        print(f"the project knowledge kept overrides of {sid}: {type(exc).__name__}",
              file=sys.stderr)


# Pins or unpins conversation sid: a pinned conversation is never moved to Trash by
#   automatic cleanup. Pinning is an explicit action (its last activity).
# Returns: (200, {"id", "pinned"}); 400 for a value that is not true or false; 404 for none.
def pin(state, sid: str, pinned, *, now=None) -> tuple[int, dict]:
    from harness.decide import conversations
    from harness.ui.words import tr

    if not isinstance(pinned, bool):
        return 400, {"error": tr("pinned must be true or false."), "kind": "input"}
    _s, exists = _session(state, sid)
    planner = not exists and planner_conv(sid)
    if not (exists or planner) or sid in ct.deleted_ids(state.tickets_root):
        return 404, {"error": tr("No conversation {id}.", id=sid), "kind": "missing"}
    conversations.update(state.tickets_root, sid, kind="planner" if planner else "session",
                         pinned=pinned, last_activity=ct.stamp(now or ct.now_utc()))
    return 200, {"id": sid, "pinned": pinned}


# Returns: The ids of the conversations automatic cleanup of days days would move to Trash
#   at now: not in Trash, not pinned, readable, inactive for days (conversation_trash
#   last_activity and inactive_for), with nothing unfinished, a change waiting for an
#   approval decision included (conversation_trash.blocking). rows: the run list (read when
#   needed and None).
def eligible(state, days: int, now, rows: list[dict] | None = None) -> list[str]:
    from harness.decide import conversations, spec_session

    root = state.tickets_root
    recs = conversations.read_all(root).get("conversations") or {}
    try:
        files = sorted(spec_session.sessions_root(root).glob("*.jsonl"))
    except OSError:
        return []
    # First the session's own times: a conversation used recently needs no run read.
    maybe = []
    for p in files:
        sid = p.stem
        rec = recs.get(sid) or {}
        if rec.get("trashed_at") or rec.get("pinned"):
            continue
        session, _exists = _session(state, sid)
        if session is None:
            continue
        own = ct.last_activity(session, rec.get("last_activity", ""), [], [])
        if ct.inactive_for(own, days, now):
            maybe.append((sid, session, rec))
    if not maybe:
        return []
    rows = run_rows(state) if rows is None else rows
    out = []
    for sid, session, rec in maybe:
        mine = rows_of(sid, rows, session.run_ids)
        last = ct.last_activity(session, rec.get("last_activity", ""), mine,
                                ct.decision_times(r.get("run_id") for r in mine))
        if not ct.inactive_for(last, days, now):
            continue
        if ct.blocking(blockers_of(state, sid, session, rows), automatic=True):
            continue
        out.append(sid)
    return out


# Returns: (200, {"days", "count", "words"}): what automatic cleanup of days would move to
#   Trash now; 400 for days that cannot be used.
def preview(state, days, *, now=None) -> tuple[int, dict]:
    from harness.ui.words import tr, tr_n

    try:
        d = ct.days_of(days)
    except ct.TrashError as exc:
        return 400, {"error": str(exc), "kind": "input"}
    try:
        n = len(eligible(state, d, now or ct.now_utc()))
    except Exception as exc:  # noqa: BLE001 - a preview that cannot be made says so
        return 503, {"error": tr("The preview could not be made: {error}.",
                                 error=type(exc).__name__), "kind": "state"}
    words = (tr("No conversations would be moved to Trash.") if n == 0 else
             tr_n(n, "{n} conversation would be moved to Trash.",
                  "{n} conversations would be moved to Trash."))
    return 200, {"days": d, "count": n, "words": words}


# Deletes what has been in Trash for the retention (unless it is blocked now), then, when
#   automatic cleanup is on, moves the eligible conversations to Trash.
# Returns: {"deleted": [ids], "trashed": [ids], "kept": [ids in Trash past retention that
#   are blocked]}.
def sweep(state, *, now=None) -> dict:
    from harness.decide import conversations

    now = now or ct.now_utc()
    root = state.tickets_root
    out = {"deleted": [], "trashed": [], "kept": []}
    conf = settings(state)
    recs = conversations.read_all(root).get("conversations") or {}
    due = [cid for cid, r in sorted(recs.items()) if isinstance(r, dict)
           and r.get("kind", "session") in ("session", "run") and r.get("trashed_at")
           and ct.retention_over(r["trashed_at"], now)]
    if not due and not conf["auto_cleanup"]:
        return out
    rows = run_rows(state)
    for sid in due:
        code, _body = purge(state, sid, confirm=True, by=ct.BY_RETENTION, now=now, rows=rows)
        (out["deleted"] if code == 200 else out["kept"]).append(sid)
    if conf["auto_cleanup"]:
        for sid in eligible(state, conf["auto_cleanup_days"], now, rows):
            code, _body = trash(state, sid, by=ct.BY_CLEANUP, now=now, rows=rows)
            if code == 200:
                out["trashed"].append(sid)
    return out


# Returns: The conversation settings for the page: the settings in force, the day choices and
#   range, the retention, and how many conversations are in Trash.
def settings_view(state) -> dict:
    from harness.decide import conversations

    recs = conversations.read_all(state.tickets_root).get("conversations") or {}
    return {**settings(state), "choices": list(ct.CLEANUP_CHOICES), "min": ct.DAYS_MIN,
            "max": ct.DAYS_MAX, "retention_days": ct.RETENTION_DAYS,
            "trash_count": sum(1 for r in recs.values()
                               if isinstance(r, dict) and r.get("trashed_at"))}


# Saves the changes of body that are conversation settings (and auto_group, through the
#   store's own check), then wakes the sweeper when cleanup settings changed.
# Returns: (200, settings_view()); 400 {"error", "kind": "input"} for a value that cannot be
#   used (nothing is saved).
def save_settings(state, body: dict) -> tuple[int, dict]:
    from harness.decide import conversations

    try:
        mine = ct.validate_changes(body if isinstance(body, dict) else {})
    except ct.TrashError as exc:
        return 400, {"error": str(exc), "kind": "input"}
    other = {k: body[k] for k in ("auto_group",) if isinstance(body, dict) and k in body}
    try:
        conversations.save_settings(state.tickets_root, **other, **mine)
    except ValueError as exc:
        return 400, {"error": str(exc), "kind": "input"}
    sweeper = getattr(state, "conversation_sweeper", None)
    if sweeper is not None and ("auto_cleanup" in mine or "auto_cleanup_days" in mine):
        sweeper.wake()
    return 200, settings_view(state)


# Returns: (200, {"items": [...], "retention_days", "settings"}): every conversation in Trash,
#   newest first, each {"id", "title", "trashed_at", "purge_at", "days_left", "by",
#   "project_id", "runs"}.
def trash_view(state, *, now=None) -> tuple[int, dict]:
    from harness.decide import conversations

    now = now or ct.now_utc()
    root = state.tickets_root
    data = conversations.read_all(root)
    recs, projects = data.get("conversations") or {}, data.get("projects") or {}
    by, runs, order = {}, {}, {}
    for n, line in enumerate(ct.journal(root)):
        if line.get("event") == "trashed":
            by[line["id"]] = line.get("by", "")
            runs[line["id"]] = len(line.get("runs") or [])
            order[line["id"]] = n
    items = []
    for sid, rec in recs.items():
        if not isinstance(rec, dict) or not rec.get("trashed_at"):
            continue
        due = ct.purge_at(rec["trashed_at"])
        left = max(0, -(-int((due - now).total_seconds()) // 86400)) if due else 0
        project = projects.get(rec.get("project_id") or "") or {}
        items.append({"id": sid, "title": _title(state, sid), "kind": rec.get("kind") or "session",
                      "trashed_at": rec["trashed_at"],
                      "purge_at": ct.stamp(due) if due else "", "days_left": left,
                      "by": by.get(sid, ""), "project_id": rec.get("project_id", ""),
                      "project_name": project.get("name", ""), "runs": runs.get(sid, 0),
                      "workspace_bytes": _workspace_bytes(sid)})
    items.sort(key=lambda x: (x["trashed_at"], order.get(x["id"], -1)), reverse=True)
    return 200, {"items": items, "retention_days": ct.RETENTION_DAYS,
                 "settings": settings_view(state)}


# Answers this module's GET routes.
# Returns: (status, body), or None for a path that is not one of them.
def answer_get(state, path: str, query: dict):
    if path == "/api/trash":
        return trash_view(state)
    if path == "/api/conversation-settings":
        return 200, settings_view(state)
    if path == "/api/conversation-settings/preview":
        return preview(state, (query.get("days") or [""])[0])
    return None


# Answers this module's POST routes, refuses a write to a conversation in Trash, and records
#   the explicit actions on a conversation as its activity (touch) before they are answered.
# Returns: (status, body), or None when the request goes on to the server's own route.
def answer_post(state, path: str, body: dict):
    from harness.decide import conversations
    from harness.ui.words import tr

    if path == "/api/conversation-settings":
        return save_settings(state, body)
    m = _SESSION_POST.match(path)
    if m:
        sid, action = m.groups()
        if action == "trash":
            return trash(state, sid, dont_ask=body.get("dont_ask"))
        if action == "restore":
            return restore(state, sid)
        if action == "purge":
            return purge(state, sid, confirm=body.get("confirm"))
        if action == "pin":
            return pin(state, sid, body.get("pinned"))
        if conversations.get(state.tickets_root, sid).get("trashed_at"):
            return 409, {"error": tr("This conversation is in Trash. Restore it from Trash to "
                                     "continue."), "kind": "trashed"}
        if action in TOUCH_ACTIONS:
            touch(state, sid)
        return None
    m = _CONV_POST.match(path)
    if m:
        cid = m.group(1)
        if conversations.get(state.tickets_root, cid).get("trashed_at"):
            return 409, {"error": tr("This conversation is in Trash. Restore it from Trash to "
                                     "continue."), "kind": "trashed"}
        touch(state, cid)
        return None
    m = _RUN_POST.match(path)
    if m and m.group(2) not in RUN_FREE:
        hold = run_hold(state, m.group(1))
        if hold:
            return 409, {"error": hold["error"], "kind": hold["state"], "hold": hold}
        return None
    if path == "/api/run" and str(body.get("ticket_path") or "").strip():
        why = ticket_refusal(state, str(body["ticket_path"]).strip())
        if why:
            return 409, {"error": why, "kind": "trashed"}
    return None


# Returns: Why the task at ticket_path may not run now (its conversation is in Trash), or "".
def ticket_refusal(state, ticket_path: str) -> str:
    from harness.decide import conversations, spec_session

    try:
        sid = spec_session.session_id_for_ticket(state.tickets_root, ticket_path)
    except (spec_session.SessionError, OSError):
        sid = ""
    if sid and conversations.get(state.tickets_root, sid).get("trashed_at"):
        from harness.ui.words import tr

        return tr("This task's conversation is in Trash. Restore it to run the task.")
    return ""


# The check a terminal command makes before it acts on a run (harness resume, harness publish,
# harness run --rebase-from) or starts a task (harness run --ticket): the same rules and words as
# the UI's refusal (run_hold, ticket_refusal), read from the same records.
# Returns: Why it may not act now, or "" (also when the records cannot be read: the run's own
#   checks still apply).
def command_refusal(tickets_root, roots, *, run_id: str = "", ticket: str = "") -> str:
    state = SimpleNamespace(tickets_root=Path(tickets_root), roots=list(roots))
    try:
        hold = run_hold(state, run_id) if run_id else None
        return hold["error"] if hold else ticket_refusal(state, ticket) if ticket else ""
    except Exception as exc:  # noqa: BLE001 - said, never a reason a command crashes
        print(f"Trash could not be read: {type(exc).__name__}", file=sys.stderr)
        return ""


# The periodic cleanup: sweep() when started and every `every` seconds after, or at once
# when woken; an error is printed to stderr and the next sweep tries again.
class Sweeper:
    # Not started; state is the UIState, every the seconds between sweeps.
    def __init__(self, state, every: float = SWEEP_SECONDS):
        self.state, self.every = state, every
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.last: dict | None = None

    # Starts the thread once (its first sweep runs at once).
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="conversation-cleanup",
                                            daemon=True)
            self._thread.start()

    # Runs a sweep soon (after a settings change).
    def wake(self) -> None:
        self._wake.set()

    # Stops the thread after the sweep in progress; waits up to wait seconds for it to end.
    def stop(self, wait: float = 0.0) -> None:
        self._stop.set()
        self._wake.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    # Sweeps until stopped.
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.last = sweep(self.state)
            except Exception as exc:  # noqa: BLE001 - the next sweep tries again
                print(f"conversation cleanup: {type(exc).__name__}: {exc}", file=sys.stderr)
            self._wake.wait(self.every)
            self._wake.clear()
