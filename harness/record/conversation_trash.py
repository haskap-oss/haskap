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

from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness import paths as _paths
from harness.platform import native
from harness.record import jsonl

# The journal as it is read and what it hides, the settings checked, and what stops a deletion
#   (harness/platform/shared/native/src/record/trash.rs).
_native = native.part("conversation_trash")

# How long a conversation stays in Trash before it is deleted permanently.
RETENTION_DAYS = 30
DAY = timedelta(days=1)
# Automatic cleanup: the inactivity choices the page offers, and the range of a custom one.
CLEANUP_CHOICES = (7, 30, 60, 90, 180)
DAYS_MIN, DAYS_MAX = _native.DAYS_MIN, _native.DAYS_MAX
# The owner's conversation settings, kept in the conversations store's settings: ask
# before a deletion (the dialog's "Don't ask me again" turns it off), and automatic
# cleanup (off by default) with its number of days.
DEFAULTS = {"ask_before_delete": True, "auto_cleanup": False, "auto_cleanup_days": 30}
# Every move to Trash, restore and permanent deletion, one JSON line each:
# {"event": "trashed"|"restored"|"deleted", "id", "at", "by", "runs"}.
JOURNAL = "conversation-trash.jsonl"
# Who made a change, as the journal and the page say it.
BY_YOU, BY_CLEANUP, BY_RETENTION = "you", "automatic cleanup", "retention"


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
    return _native.days_of(v)


# Returns: The conversation settings in force from the store's saved settings doc: each of
#   DEFAULTS, a saved value of the wrong type read as its default. A saved number of days
#   that cannot be used also turns automatic cleanup off (a damaged file never deletes).
def settings_of(saved: dict | None) -> dict:
    return _native.settings_of(saved, dict(DEFAULTS))


# Checks the changes a page sends to the conversation settings.
# Returns: The changes that are this module's keys, each validated (others are left out).
# Errors: TrashError("input") for a value that is not a boolean, or days_of's refusal.
def validate_changes(body: dict) -> dict:
    return _native.validate_changes(body)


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
    line = {"event": event, "id": sid, "at": stamp(at), "by": by, "runs": list(runs or []),
            **extra}
    jsonl.append(path, line, lock=True)
    return line


# Returns: The journal's lines in order; a damaged line is skipped.
def journal(tickets_root: Path) -> list[dict]:
    return _native.journal(journal_path(tickets_root))


# Returns: The ids of the conversations deleted permanently (a "deleted" journal line).
def deleted_ids(tickets_root: Path) -> set[str]:
    return _native.deleted_ids(journal_path(tickets_root))


# Returns: The ids of the conversations in Trash (records, the store's conversations; read
#   from the store when None) and of those deleted permanently.
def hidden_ids(tickets_root: Path, records: dict | None = None) -> set[str]:
    if records is None:
        return _native.hidden_ids(tickets_root, journal_path(tickets_root))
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
    return _native.blockers(rows, turn_running, all_rows)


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
