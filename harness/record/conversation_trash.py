# harness/record/conversation_trash.py
# Purpose: The records and rules of Trash: the settings, the journal of moves to Trash, restores and permanent deletions, the retention, and what blocks a deletion.
# Used by: harness.ui.conversation_care, harness.ui.conversation_list,
#   harness.ui.project_context_view, harness.record.conversations, harness.context
#   (project_context, project_index, project_sources).
# A conversation is in Trash while its record in the conversations store
# (harness.record.conversations) has a trashed_at time. In Trash nothing of it is removed:
# its record, project and pin stay as they were, and Restore (or Undo) clears trashed_at.
# RETENTION_DAYS after trashed_at it is deleted permanently, or earlier when the person
# deletes it from Trash. Permanent deletion removes the conversation itself (what goes is
# harness.ui.conversation_care's) and its record in the conversations store. It keeps every
# run directory, run evidence, revision lineage, publication records and Git journals,
# approvals, other conversations' relations to it, and one journal line per change
# (JOURNAL). The runs of a deleted conversation stay on disk and open from their address
# and from links.
# A conversation that has unfinished work (blockers(), blocking()) is never moved to Trash or
# deleted, by a person or automatically. A change that waits for an approval decision stops
# only automatic cleanup: a person may delete such a conversation, which leaves the change
# unapproved and unpublished in its run: while the conversation is in Trash, and after it is
# deleted, its runs take no approval, publication or continuation (harness.ui.conversation_care
# run_hold). Nothing here approves, publishes, cancels or stops anything,
# and nothing here sends a request to a model provider. Every time is UTC; a day is 86,400
# seconds of elapsed time, so a time zone or a daylight saving change moves no deadline.

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness import paths as _paths
from harness.runtime import file_lock

# How long a conversation stays in Trash before it is deleted permanently.
RETENTION_DAYS = 30
DAY = timedelta(days=1)
# Automatic cleanup: the inactivity choices the page offers, and the range of a custom one.
CLEANUP_CHOICES = (7, 30, 60, 90, 180)
DAYS_MIN, DAYS_MAX = 1, 3650
# The owner's conversation settings, kept in the conversations store's settings: ask
# before a deletion (the dialog's "Don't ask me again" turns it off), and automatic
# cleanup (off by default) with its number of days.
DEFAULTS = {"ask_before_delete": True, "auto_cleanup": False, "auto_cleanup_days": 30}
# Every move to Trash, restore and permanent deletion, one JSON line each:
# {"event": "trashed"|"restored"|"deleted", "id", "at", "by", "runs"}.
JOURNAL = "conversation-trash.jsonl"
# Who made a change, as the journal and the page say it.
BY_YOU, BY_CLEANUP, BY_RETENTION = "you", "automatic cleanup", "retention"
# The revision phases (harness.ui.server revision_view) in which a revision is still under
# way or waits for the person (budget, clarification).
REVISION_ACTIVE = frozenset({"requested", "started", "planning", "planned", "revising",
                             "reviewing", "needs_budget", "clarifying"})


# A refusal the page shows as it is. kind: "input" (a value that cannot be used), "missing"
# (no such conversation), "state" (not possible in its current state) or "blocked" (it has
# unfinished work: blockers lists each {"state", "run_id", "words", "todo"}).
class TrashError(ValueError):
    def __init__(self, message: str, kind: str = "input", blockers: list | None = None):
        super().__init__(message)
        self.kind = kind
        self.blockers = list(blockers or [])


# Returns: Now, in UTC.
def now_utc() -> datetime:
    return datetime.now(UTC)


# Returns: ts (an ISO 8601 string or a datetime) as an aware UTC datetime; a time without an
#   offset is read as UTC. None for anything that is not a time.
def utc(ts) -> datetime | None:
    if isinstance(ts, datetime):
        dt = ts
    else:
        try:
            dt = datetime.fromisoformat(str(ts or "").strip())
        except ValueError:
            return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


# Returns: dt as "YYYY-MM-DDTHH:MM:SSZ".
def stamp(dt: datetime) -> str:
    return utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


# Reads a number of days for automatic cleanup.
# Returns: v as an int from DAYS_MIN to DAYS_MAX (a whole JSON number, or a string of digits).
# Errors: TrashError("input") with words for anything else: no value, a fraction, text, a
#   boolean, zero, a negative number or more than DAYS_MAX.
def days_of(v) -> int:
    if isinstance(v, str) and re.fullmatch(r"\s*-?\d{1,9}\s*", v):
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int):
        raise TrashError(f"Enter a whole number of days from {DAYS_MIN} to {DAYS_MAX}.")
    if v < DAYS_MIN:
        raise TrashError(f"The number of days must be at least {DAYS_MIN}.")
    if v > DAYS_MAX:
        raise TrashError(f"The number of days must be at most {DAYS_MAX} (about 10 years).")
    return v


# Returns: The conversation settings in force from the store's saved settings doc: each of
#   DEFAULTS, a saved value of the wrong type read as its default. A saved number of days
#   that cannot be used also turns automatic cleanup off (a damaged file never deletes).
def settings_of(saved: dict | None) -> dict:
    saved = saved if isinstance(saved, dict) else {}
    out = dict(DEFAULTS)
    if isinstance(saved.get("ask_before_delete"), bool):
        out["ask_before_delete"] = saved["ask_before_delete"]
    days_ok = True
    if "auto_cleanup_days" in saved:
        try:
            out["auto_cleanup_days"] = days_of(saved["auto_cleanup_days"])
        except TrashError:
            days_ok = False
    if isinstance(saved.get("auto_cleanup"), bool):
        out["auto_cleanup"] = saved["auto_cleanup"] and days_ok
    return out


# Checks the changes a page sends to the conversation settings.
# Returns: The changes that are this module's keys, each validated (others are left out).
# Errors: TrashError("input") for a value that is not a boolean, or days_of's refusal.
def validate_changes(body: dict) -> dict:
    out: dict = {}
    for key in ("ask_before_delete", "auto_cleanup"):
        if key in body:
            if not isinstance(body[key], bool):
                raise TrashError(f"{key} must be true or false.")
            out[key] = body[key]
    if "auto_cleanup_days" in body:
        out["auto_cleanup_days"] = days_of(body["auto_cleanup_days"])
    return out


# ---- journal -------------------------------------------------------------

# Returns: The journal file under tickets_root.
def journal_path(tickets_root: Path) -> Path:
    return Path(tickets_root) / JOURNAL


# Appends one change to the journal: {"event", "id", "at", "by", "runs", **extra}, as one
# line, under an exclusive lock, flushed to disk.
# Errors: OSError from the write; harness.paths.RealDataRefused under a test for a path
#   outside the test's own root.
def record(tickets_root: Path, event: str, sid: str, *, at: datetime, by: str,
           runs: list[str] | None = None, **extra) -> dict:
    path = journal_path(tickets_root)
    _paths.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"event": event, "id": sid, "at": stamp(at), "by": by, "runs": list(runs or []),
            **extra}
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        os.write(fd, (json.dumps(line, sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return line


# Returns: The journal's lines in order; a damaged line is skipped.
def journal(tickets_root: Path) -> list[dict]:
    try:
        text = journal_path(tickets_root).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            out.append(rec)
    return out


# Returns: The ids of the conversations deleted permanently (a "deleted" journal line).
def deleted_ids(tickets_root: Path) -> set[str]:
    return {r["id"] for r in journal(tickets_root) if r.get("event") == "deleted"}


# Returns: The ids of the conversations in Trash (records, the store's conversations; read
#   from the store when None) and of those deleted permanently.
def hidden_ids(tickets_root: Path, records: dict | None = None) -> set[str]:
    if records is None:
        from harness.record import conversations

        records = conversations.read_all(tickets_root).get("conversations") or {}
    trashed = {cid for cid, r in records.items()
               if isinstance(r, dict) and r.get("trashed_at")}
    return trashed | deleted_ids(tickets_root)


# ---- retention -----------------------------------------------------------

# Returns: Whether last (a conversation's last activity) is at least days before now.
def inactive_for(last: datetime | None, days: int, now: datetime) -> bool:
    return last is not None and utc(now) - last >= days * DAY


# Returns: The time a conversation trashed at trashed_at is deleted permanently, or None.
def purge_at(trashed_at) -> datetime | None:
    t = utc(trashed_at)
    return None if t is None else t + RETENTION_DAYS * DAY


# Returns: Whether a conversation trashed at trashed_at is past its retention at now.
def retention_over(trashed_at, now: datetime) -> bool:
    due = purge_at(trashed_at)
    return due is not None and utc(now) >= due


# ---- protections ---------------------------------------------------------

# Returns: Each reason a conversation cannot be moved to Trash or deleted now, as
#   {"state", "run_id", "words", "todo"}: its Haskap turn is running (turn_running), or one of
#   its runs (rows: the run list's rows, harness.ui.conversation_care.run_rows) is running,
#   is publishing, waits for an approval decision, is paused and waits to continue, or has a
#   revision under way. all_rows (every run's row) tells a run that was resumed later. Empty
#   when nothing blocks. Which of them block depends on who deletes: see blocking().
def blockers(rows: list[dict], *, turn_running: bool = False,
             all_rows: list[dict] | None = None) -> list[dict]:
    out: list[dict] = []
    if turn_running:
        out.append({"state": "turn_running", "run_id": "",
                    "words": "Haskap is answering in this conversation.",
                    "todo": "Wait for the answer, or stop it."})
    resumed = {str(r.get("resumed_from") or "") for r in (all_rows or rows)}
    for r in rows:
        rid = str(r.get("run_id") or "")
        phase = r.get("phase") if isinstance(r.get("phase"), dict) else {}
        pub = r.get("publication") if isinstance(r.get("publication"), dict) else {}
        apv = pub.get("approval") if isinstance(pub.get("approval"), dict) else {}
        state, rev = apv.get("state", ""), apv.get("revision") or {}
        published = pub.get("state") in ("published", "pushed", "prepared")
        if pub.get("state") == "in_progress" or state in ("approved", "publishing"):
            out.append({"state": "publishing", "run_id": rid,
                        "words": "A change from this conversation is being published.",
                        "todo": "Wait for publishing to finish."})
        elif r.get("live") or r.get("running") or phase.get("phase") == "working":
            out.append({"state": "running", "run_id": rid, "words": "A run of this conversation is running.",
                        "todo": "Stop the run, or wait for it to finish."})
        elif state == "changes_requested" and (rev.get("phase") or "requested") in REVISION_ACTIVE:
            out.append({"state": "revision", "run_id": rid,
                        "words": "A revision of this conversation's work is under way or waits for you.",
                        "todo": "Let the revision finish, or answer what it asks."})
        elif phase.get("paused") and rid not in resumed and not published:
            out.append({"state": "paused", "run_id": rid,
                        "words": "A run of this conversation is paused and waits to continue.",
                        "todo": "Continue the run or end it on its page."})
        elif (state in ("", "awaiting_approval") and not published
              and phase.get("phase") == "awaiting" and phase.get("action") == "approve"):
            out.append({"state": "approval", "run_id": rid,
                        "words": "A change from this conversation waits for your decision.",
                        "todo": "Approve it or request changes on its Approve tab."})
    return out


# The reasons that do not stop a person's own deletion (in Trash, from Trash, or by the
# retention after a person moved it there): a change that waits for an approval decision. Its
# candidate stays in its run, and nothing of it was published without an approval. Automatic
# cleanup never takes such a conversation.
MANUAL_ALLOWED = frozenset({"approval"})


# Returns: The reasons of found (blockers()) that stop this deletion: all of them for
#   automatic cleanup, all but MANUAL_ALLOWED otherwise.
def blocking(found: list[dict], *, automatic: bool) -> list[dict]:
    return list(found) if automatic else [b for b in found if b["state"] not in MANUAL_ALLOWED]


# Returns: One sentence for a refusal: what blocks the conversation and what to do first.
def blocked_words(found: list[dict]) -> str:
    if not found:
        return ""
    first = found[0]
    more = f" ({len(found) - 1} more below.)" if len(found) > 1 else ""
    return f"{first['words']} {first['todo']}{more}"
