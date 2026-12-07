# harness/ui/conversation_care.py
# Purpose: Serves conversation deletion, Trash, restore, Pin and automatic cleanup for the UI server, and runs the periodic cleanup.
# Used by: harness.ui.server.
# Routes (every one needs the owner's session, Handler._locked; answered by answer_get and
# answer_post):
#   GET  /api/trash                         the conversations in Trash and the settings.
#   GET  /api/conversation-settings         the conversation settings (and auto_group).
#   GET  /api/conversation-settings/preview?days=N   how many conversations a cleanup of N
#                                           days would move to Trash now.
#   POST /api/conversation-settings         {ask_before_delete, auto_cleanup,
#                                           auto_cleanup_days, auto_group}: saved.
#   POST /api/conversation/<id>/trash       {dont_ask}: moved to Trash (dont_ask true also
#                                           saves ask_before_delete false).
#   POST /api/conversation/<id>/restore     back from Trash (Undo too).
#   POST /api/conversation/<id>/purge       {confirm: true}: deleted permanently, from Trash.
#   POST /api/conversation/<id>/pin         {pinned}: kept from automatic cleanup.
# <id> is a conversation with Haskap ("planner-<id>", harness.haskap_agents), or a run started
# without one (from a terminal): such a run is listed as its own entry and goes to Trash, back
# and away the same way, by the same rules; only its store record and its place in the list
# change, never its run folder.
# Renaming or moving a conversation in Trash is refused with how to restore it. So is every
# write to a run of a conversation in Trash or deleted permanently (run_hold: approve, publish,
# mark ready, merge, Request changes, resume, continuation, Run verification, drafts), except
# Stop. The records and rules are harness.record.conversation_trash; the store is
# harness.record.conversations.
# A permanent deletion also drops the conversation's rows from the project context index and
# the person's knowledge overrides of it (_forget_context). A conversation with Haskap's
# workspace (harness.haskap_agents.workspace) stays with it in Trash (listed with its size; the
# person cannot delete its files there, nor can Haskap write to it), comes back on Restore, and
# is deleted with it permanently.
# Sweeper runs sweep() when the server starts and every SWEEP_SECONDS (or when woken after
# the settings change): it deletes the runs' own entries that have been in Trash for the
# retention, then, when automatic cleanup is on, moves the inactive conversations to Trash
# (eligible). It reads records only and asks no model provider anything.

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

from harness.record import conversation_trash as ct

SWEEP_SECONDS = 3600.0
_CONV_POST = re.compile(r"^/api/conversation/([A-Za-z0-9_-]{1,64})/"
                        r"(trash|restore|purge|pin|rename|move)$")
_RUN_POST = re.compile(r"^/api/run/([A-Za-z0-9_.-]{1,80})/(.+)$")
# The run writes a run of a conversation in Trash still takes: stopping it is never refused.
RUN_FREE = frozenset({"stop"})
# (The refusal of a write to a conversation in Trash is answer_post's: "This conversation is in
# Trash. Restore it from Trash to continue.")


# Returns: One row per run, with what Trash reads of it: {"run_id", "source", "resumed_from",
#   "live" and "running" (still going: run_dirs.is_running), "started" and "ended" ("" while
#   it has not)}. The host runs (harness.host.runs: the runs of conversations with Haskap, whose
#   times count as their conversation's activity) are "host" rows: going while a process drives
#   one, it waits for the person or it is paused; ended when its status says so (the time its
#   status was written). A loop run's folder (the runs folder and its archive: the deleted loop
#   engine's) is never going any more; it ended when its log records a run_end. The old run
#   page's list (its publication, approval and pause states) went with it (M13 S4).
# Errors: Whatever reading the run folders raises; a caller that cannot read the runs refuses.
def run_rows(state) -> list[dict]:
    from harness.host import runs
    from harness.record import run_dirs
    from harness.ui import conversation_list, host_runs

    rows = []
    for source, d in run_dirs.run_dirs(state.roots):
        f = conversation_list.run_facts(d)
        rows.append({"run_id": d.name, "source": source,
                     "resumed_from": f.get("resumed_from") or "", "live": False,
                     "running": False, "started": f.get("started") or "", "ended": _ended(d)})
    for r in runs.list_runs(host_runs.root_of(state)):
        going = r["state"] in run_dirs.GOING
        rows.append({"run_id": r["run_id"], "source": "host", "resumed_from": "",
                     "live": going, "running": going, "started": r.get("started") or "",
                     "ended": _host_ended(Path(r["folder"])) if r["state"] == "ended" else ""})
    return rows


# Returns: The time run_dir's audit log records its run_end, or "".
def _ended(run_dir) -> str:
    from harness.record.jsonl import read_jsonl

    try:
        ends = [r for r in read_jsonl(run_dir / "audit.jsonl") if r.get("event") == "run_end"]
    except (OSError, ValueError):
        return ""
    return str(ends[-1].get("ts") or "") if ends else ""


# Returns: When host run run_dir's status was last written (its end, for one that ended), ISO
#   in UTC; "" when it cannot be read.
def _host_ended(run_dir: Path) -> str:
    from datetime import UTC, datetime

    try:
        t = (Path(run_dir) / "host" / "status.json").stat().st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


# Returns: Each reason run sid's own entry cannot be moved to Trash or deleted now
#   (conversation_trash.blockers), from rows (run_rows()).
def blockers_of(sid: str, rows: list[dict]) -> list[dict]:
    return ct.blockers([r for r in rows if r.get("run_id") == sid], all_rows=rows)


# Returns: Whether sid is a run started without a conversation (from a terminal): a run folder
#   whose start is recorded (harness.ui.conversation_list.run_facts).
def loose_run(state, sid: str) -> bool:
    from harness.record import run_dirs
    from harness.ui import conversation_list

    found = run_dirs.find_run(state.roots, sid) if sid.startswith("run-") else None
    return bool(found) and bool(conversation_list.run_facts(found[1]).get("start"))


# Returns: Whether sid is a conversation with Haskap (harness.haskap_agents: "planner-<id>")
#   whose record is saved. These sit in the sidebar and go to Trash, are restored, pinned and
#   deleted; their record is their one file.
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


# Returns: The conversation's title for Trash and messages: a conversation with Haskap's task,
#   workflow or request; a run's own entry as the sidebar titles it (harness.ui.run_naming.
#   conversation_title: a person's own title, else a concise one from its task).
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


# Returns: Why run_id takes no write now, or None: the conversation it belongs to (as a Trash
#   journal line recorded its runs), or the run itself when it was started without one, is in
#   Trash ("trashed") or was deleted permanently ("deleted"). {"state", "conversation_id",
#   "title" ("" once deleted), "kind" (the run's own entry: "run"; else "planner"), "error"
#   (the refusal's words)}.
def run_hold(state, run_id: str) -> dict | None:
    from harness.record import conversations
    from harness.ui.words import tr

    root = state.tickets_root
    hidden = ct.hidden_ids(root)
    if not hidden:
        return None
    found = [run_id]
    found += [str(x.get("id") or "") for x in ct.journal(root)
              if x.get("event") in ("trashed", "deleted") and run_id in (x.get("runs") or ())]
    cid = next((c for c in found if c in hidden), "")
    if not cid:
        return None
    kind = "run" if cid == run_id else "planner"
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
    from harness.record import conversations

    saved = conversations.settings(state.tickets_root)
    return {**saved, **ct.settings_of(saved)}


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
    from harness.record import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if sid in ct.deleted_ids(root):
        return 404, {"error": tr("This conversation was deleted permanently."),
                     "kind": "missing"}
    kind = "planner" if planner_conv(sid) else "run" if loose_run(state, sid) else ""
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
        every = (_planner_blockers(state, sid) if kind == "planner"
                 else blockers_of(sid, rows))
        found = ct.blocking(every, automatic=by == ct.BY_CLEANUP)
        if found:
            return 409, {"error": tr("This run cannot be deleted now. {why}",
                                     why=ct.blocked_words(found)) if kind == "run" else
                         tr("This conversation cannot be deleted now. {why}",
                            why=ct.blocked_words(found)),
                         "kind": "blocked", "blockers": found}
        rec = conversations.update(root, sid, kind=kind, trashed_at=ct.stamp(now))
        mine = _planner_runs(sid) if kind == "planner" else [sid]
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
            "kind": rec.get("kind") or "planner",
            "trashed_at": rec.get("trashed_at", ""), "purge_at": ct.stamp(due) if due else "",
            "already": already}


# Brings conversation sid back from Trash (Restore, or the toast's Undo): its project and pin
#   are as they were; its last activity is now, so automatic cleanup does not take it again
#   at once.
# Returns: (200, {"restored": True, "id", "already"}) (already: it was not in Trash); 404 when
#   it does not exist or was deleted permanently.
def restore(state, sid: str, *, now=None) -> tuple[int, dict]:
    from harness.record import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if sid in ct.deleted_ids(root):
        return 404, {"error": tr("This conversation was deleted permanently. It cannot be "
                                 "restored."), "kind": "missing"}
    kind = "planner" if planner_conv(sid) else "run" if (
        conversations.get(root, sid).get("kind") == "run" and loose_run(state, sid)) else ""
    if not kind:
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
#   approval decision does not stop it). A conversation with Haskap loses its record file and
#   workspace (_remove_planner); a run's own entry keeps its run folder.
# Returns: (200, {"deleted": True, "id", "removed", "kept_runs", "unapproved"}); 400 without
#   confirm; 404
#   for no such conversation; 409 when it is not in Trash or is blocked; 503 when the runs
#   cannot be read.
def purge(state, sid: str, *, confirm=False, by: str = ct.BY_YOU, now=None,
          rows: list[dict] | None = None) -> tuple[int, dict]:
    from harness.record import conversations
    from harness.ui.words import tr

    now = now or ct.now_utc()
    root = state.tickets_root
    if confirm is not True:
        return 400, {"error": tr("Permanent deletion needs your confirmation."), "kind": "input"}
    if sid in ct.deleted_ids(root):
        return 200, {"deleted": True, "id": sid, "already": True, "removed": {},
                     "kept_runs": []}
    planner = planner_conv(sid)
    run_entry = not planner and conversations.get(root, sid).get("kind") == "run" \
        and loose_run(state, sid)
    if not run_entry and not planner:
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
        every = _planner_blockers(state, sid) if planner else blockers_of(sid, rows)
        found = ct.blocking(every, automatic=False)
        if found:
            return 409, {"error": tr("This conversation cannot be deleted permanently now. {why}",
                                     why=ct.blocked_words(found)),
                         "kind": "blocked", "blockers": found}
        kept = [r for r in (_planner_runs(sid) if planner else [sid]) if r]
        # A run's own entry has no conversation files: its run folder is kept like any run's.
        # A conversation with Haskap is its one record file (its runs are kept).
        removed = _remove_planner(sid) if planner else {}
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
#   derived index (the runs it owned) and the person's knowledge overrides of
#   them (harness.context.project_knowledge). Retrieval also leaves out every deleted
#   conversation and the indexer never indexes one again, so a failure here is only said.
def _forget_context(root, sid: str, runs: list[str]) -> None:
    from harness.context import project_knowledge

    prefixes = [f"r:{r}:" for r in runs]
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
    from harness.record import conversations
    from harness.ui.words import tr

    if not isinstance(pinned, bool):
        return 400, {"error": tr("pinned must be true or false."), "kind": "input"}
    if not planner_conv(sid) or sid in ct.deleted_ids(state.tickets_root):
        return 404, {"error": tr("No conversation {id}.", id=sid), "kind": "missing"}
    conversations.update(state.tickets_root, sid, kind="planner",
                         pinned=pinned, last_activity=ct.stamp(now or ct.now_utc()))
    return 200, {"id": sid, "pinned": pinned}


# Returns: The ids of the conversations with Haskap automatic cleanup of days would move to
#   Trash at now: each saved one, not in Trash and not pinned, whose last activity (its own
#   last change, its record's last activity, and the starts and ends of its plan's runs, from
#   rows: run_rows()) is at least days before now, and that nothing blocks (Haskap answering
#   in it, a run of its plan still going).
def eligible(state, days: int, now, rows: list[dict] | None = None) -> list[str]:
    from datetime import UTC, datetime

    from harness.haskap_agents import conversation
    from harness.record import conversations

    root = state.tickets_root
    recs = conversations.read_all(root).get("conversations") or {}
    try:
        files = sorted(conversation.store().glob("planner-*.json"))
    except OSError:
        return []
    gone = ct.deleted_ids(root)
    rows = run_rows(state) if rows is None and files else rows or []
    times_of = {r.get("run_id"): (r.get("started"), r.get("ended")) for r in rows}
    out = []
    for f in files:
        sid = f.stem
        rec = recs.get(sid) or {}
        if sid in gone or rec.get("trashed_at") or rec.get("pinned"):
            continue
        doc = _planner_doc(sid)
        times = [ct.utc(rec.get("last_activity"))]
        if isinstance(doc.get("updated"), (int, float)):
            times.append(datetime.fromtimestamp(doc["updated"], UTC))
        for run_id in _planner_runs(sid):
            times += [ct.utc(t) for t in times_of.get(run_id, ()) if t]
        times = [t for t in times if t is not None]
        if not times or not ct.inactive_for(max(times), days, now):
            continue
        if ct.blocking(_planner_blockers(state, sid), automatic=True):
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


# Deletes the conversations with Haskap and the runs' own entries that have been in Trash for
#   the retention (unless blocked now), then, when automatic cleanup is on, moves the eligible
#   conversations to Trash.
# Returns: {"deleted": [ids], "trashed": [ids], "kept": [ids in Trash past retention that
#   are blocked]}.
def sweep(state, *, now=None) -> dict:
    from harness.record import conversations

    now = now or ct.now_utc()
    root = state.tickets_root
    out = {"deleted": [], "trashed": [], "kept": []}
    conf = settings(state)
    recs = conversations.read_all(root).get("conversations") or {}
    due = [cid for cid, r in sorted(recs.items()) if isinstance(r, dict)
           and r.get("kind") in ("run", "planner") and r.get("trashed_at")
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
    from harness.record import conversations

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
    from harness.record import conversations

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
    from harness.record import conversations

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
        items.append({"id": sid, "title": _title(state, sid), "kind": rec.get("kind") or "planner",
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


# Answers this module's POST routes and refuses renaming or moving a conversation in Trash, and
#   a write to a run of a conversation in Trash or deleted (run_hold).
# Returns: (status, body), or None when the request goes on to the server's own route.
def answer_post(state, path: str, body: dict):
    from harness.record import conversations
    from harness.ui.words import tr

    if path == "/api/conversation-settings":
        return save_settings(state, body)
    m = _CONV_POST.match(path)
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
        return None
    m = _RUN_POST.match(path)
    if m and m.group(2) not in RUN_FREE:
        hold = run_hold(state, m.group(1))
        if hold:
            return 409, {"error": hold["error"], "kind": hold["state"], "hold": hold}
        return None
    return None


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
