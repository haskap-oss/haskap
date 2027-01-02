# adapters/gascity_adapter/kept_by_project.py
# Purpose: The beads and mail of a project's city (STORES: its rig's and the city's own), kept under the project's name for
#   the next city opened on it (adapters/_shared/project_home.py). A city is given copies of its own (``given``), and what
#   it exported as it closed is put with what is there by then (``brought``): a bead that only another city of the project
#   changed meanwhile stays as that one left it. The files are written by programs of a run, and Gas City acts by itself on
#   some of a bead's fields (a step's check script, its folder, its formula), so a bead is taken in, both ways, only as a
#   person's task or message, made anew from the fields a person fills in (``plain``).
#   No bead is lost for another: one that bd would not take, or that is too long, is left out and put beside the others
#   (ASIDE), for the person to look at; where bd took none of them, or what the city left cannot be read or is not there,
#   nothing that is kept is replaced, and what the city did is put beside it. The person is told of each (``brought``).
#   Where the project's own beads cannot be read no city is opened on them.
# Used by: harness.entries.pack_kept, adapters/gascity_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from adapters.gascity_adapter.shim.haskap_gascity_collaborate import (
    KEPT_KINDS,
    STORES,
    TAKEN,
    bead_name,
)

ENTRY, CITY = "gascity", "city"
BY_PROJECT = (CITY,)
# What a bead may say to Gas City itself: whose work it is. Its other fields of this kind (internal/beadmeta/keys.go) make
# it run a check, work in a folder, or take the bead for a part of a workflow of the old city.
ROUTED = "gc.routed_to"
OWN_FIELDS = {"artifact_dir", "command", "current_claim_bead_id", "merge_strategy", "molecule_failed", "molecule_id",
              "resume_command", "work_dir", "worker_dir"}
# What `bd export` (1.3.2) writes of a bead that a person, or an agent at work on it, says of it, by kind. (Left out: what
# makes it a part of a workflow, a template or an event, and its counts, which bd works out itself.)
TEXTS = ("id", "title", "description", "design", "acceptance_criteria", "notes", "spec_id", "status", "issue_type", "assignee",
         "owner", "sender", "created_at", "created_by", "updated_at", "started_at", "closed_at", "close_reason", "due_at",
         "defer_until", "external_ref")
WHOLE, YES = ("priority", "estimated_minutes"), ("ephemeral", "pinned", "no_history")
LISTS = {"dependencies": ("issue_id", "depends_on_id", "type", "created_at", "created_by", "metadata"),
         "comments": ("id", "issue_id", "author", "text", "created_at")}
MEMORY = ("_type", "key", "value")
FIELDS = {"_type", *TEXTS, *WHOLE, *YES, *LISTS, "labels", "metadata"}
# What bd takes of those: a time, how a bead stands (its own, of bd 1.3.2), and numbers from 0 up to.
TIMES = {"created_at", "updated_at", "started_at", "closed_at", "due_at", "defer_until"}
_TIME = re.compile(r"\d{4}-\d\d-\d\dT([01]\d|2[0-3]):\d\d:\d\d([.,]\d+)?(Z|[+-]\d\d:\d\d)", re.ASCII)
STATUSES = {"", "open", "in_progress", "blocked", "deferred", "closed", "pinned", "hooked"}
UP_TO = {"priority": 4, "estimated_minutes": 2**31 - 1}
# The longest texts bd 1.3.2 takes, in characters: of a bead, and of each of its dependencies and comments (internal/types/
# types.go, the columns of internal/storage/schema/migrations); a title's (1 to) and a memory's in bytes, its key with what bd
# writes before it.
LONG = {**dict.fromkeys(("id", "assignee", "owner", "sender", "created_by", "external_ref"), 255), "spec_id": 1024}
LONG_IN = {"dependencies": {"issue_id": 255, "depends_on_id": 255, "type": 32, "created_by": 255},
           "comments": {"id": 36, "issue_id": 255, "author": 255}}
LABEL, TITLE, MEMORY_KEY, MEMORY_VALUE = 255, 500, 255 - len("kv.memory."), 65535
# The longest file of them that is read, and the longest bead, in bytes.
MOST, LONGEST = 64 << 20, 4 << 20
LOCK = "city.lock"
# What is put aside of a store, beside its beads: no city is given it.
ASIDE = "{store}-left-out.jsonl"


# The beads of one store: each line by what it is called; those left out of them, as they are, and what they are called; and
#   whether there are more of which that is not known.
@dataclass
class Beads:
    lines: dict[str, str] = field(default_factory=dict)
    out: list[str] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    unknown: bool = False


def file_of(store: str) -> str:
    return f"{store}-beads.jsonl"


# Returns: Whether bd could read a name of ``row`` as another than it is: bd takes a field's name in any case, and the last of
#   several. No row of its own has one.
def _ambiguous(row: dict, known) -> bool:
    folded = [k.casefold() for k in row]
    return len(set(folded)) < len(folded) or any(f in known and f not in row for f in folded)


# Returns: The fields ``names`` of ``of`` that are text.
def _texts(of: dict, names) -> dict:
    return {k: of[k] for k in names if isinstance(of.get(k), str)}


# Returns: What a person may have said of a bead in its metadata ``said``.
def _said(said) -> dict:
    if isinstance(said, str):
        try:
            said = json.loads(said)
        except (ValueError, RecursionError):
            said = {}
    return {k: v for k, v in said.items() if k == ROUTED and isinstance(v, str) or not (
        k.casefold().startswith(("gc.", "opt_")) or k.casefold() in OWN_FIELDS)} if isinstance(said, dict) else {}


# Returns: The bead or memory ``row``, a line of `bd export` or anything else, as it may be given to a city: made of its known
#   fields alone; None when it is none of a person's.
def _row(row) -> dict | None:
    if not isinstance(row, dict):
        return None
    if row.get("_type") == "memory":
        out = _texts(row, MEMORY)
        return out if len(out) == len(MEMORY) and not _ambiguous(row, set(MEMORY)) else None
    labels = row.get("labels") or []
    if row.get("_type", "issue") != "issue" or row.get("issue_type") not in KEPT_KINDS or _ambiguous(row, FIELDS) \
            or not isinstance(row.get("id"), str) or not row["id"] or not isinstance(labels, list) \
            or any(not isinstance(x, str) or x.casefold().startswith("gc:") for x in labels):
        return None
    out = {"_type": "issue", **_texts(row, TEXTS),
           **{k: row[k] for k in WHOLE if isinstance(row.get(k), int) and not isinstance(row[k], bool)},
           **{k: row[k] for k in YES if isinstance(row.get(k), bool)}}
    for name, of in LISTS.items():
        if isinstance(row.get(name), list):
            out[name] = [_texts(x, of) for x in row[name] if isinstance(x, dict)]
    if labels:
        out["labels"] = labels
    if "metadata" in row:
        out["metadata"] = _said(row["metadata"])
    return out


# Returns: Whether bd takes what ``row``, made by _row, says: its times, numbers, how it stands and how long its texts are.
#   (One bead it does not take keeps all others of a file out.)
def _sound(row: dict) -> bool:
    def time(x: dict, name: str) -> bool:
        if name not in x:
            return True
        try:
            return _TIME.fullmatch(x[name]) is not None and bool(datetime.fromisoformat(x[name]).astimezone(UTC))
        except (ValueError, OverflowError):
            return False

    def fits(x: dict, most: dict) -> bool:
        return all(len(x.get(k, "")) <= n for k, n in most.items())

    def size(name: str) -> int:
        return len(row.get(name, "").encode("utf-8", "replace"))

    if row["_type"] == "memory":
        return len(row["key"]) <= MEMORY_KEY and size("value") <= MEMORY_VALUE
    return all(time(row, k) for k in TIMES) and row.get("status", "") in STATUSES \
        and all(0 <= row.get(k, 0) <= most for k, most in UP_TO.items()) \
        and all(time(x, "created_at") for name in LISTS for x in row.get(name, ())) \
        and 0 < size("title") <= TITLE and fits(row, LONG) and all(len(x) <= LABEL for x in row.get("labels", ())) \
        and all(fits(x, most) for name, most in LONG_IN.items() for x in row.get(name, ())) \
        and ("closed_at" not in row or row.get("status") == "closed") \
        and not (row.get("ephemeral") and row.get("no_history"))


# Returns: The beads in ``data`` (a line of JSON each) that are a person's, as they may be given to a city. (A "memory" is what
#   `bd remember` was told, theirs too.)
def plain(data: bytes) -> Beads:
    out = Beads()
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            if len(raw) > LONGEST:
                raise ValueError("a bead is too long")
            row = _row(json.loads(raw.decode("utf-8", "replace")))
            line = json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")
        except (ValueError, RecursionError):
            out.out.append(raw.decode("utf-8", "replace"))
            out.unknown = True
            continue
        if row is None:
            continue
        # (Its length as it is written: that is what the next city's is read by.)
        if len(line) > LONGEST or not _sound(row):
            out.out.append(raw.decode("utf-8", "replace"))
            out.names.add(bead_name(row))
        else:
            out.lines[bead_name(row)] = line.decode()
    return out


# Returns: The beads of store ``store`` in folder ``at``, as ``plain``; None where there is no file of them.
# Errors: OSError or ValueError when they cannot be read, or are more than is read of them.
def _beads(at: Path, store: str) -> Beads | None:
    from harness.runtime import anchored

    data = anchored.read_bytes(at, file_of(store), MOST + 1)
    if data is not None and len(data) > MOST:
        raise ValueError(f"{file_of(store)} is larger than {MOST >> 20} MB")
    return None if data is None else plain(data)


def _bytes(beads: dict[str, str]) -> bytes:
    return "".join(f"{line}\n" for line in beads.values()).encode()


def _mark(line: str) -> bytes:
    return hashlib.sha256(line.encode()).digest()


# Puts copies of what ``kept``, the project's folder, holds in ``to``, the folder of one city.
# Returns: {store: {what each bead it was given is called: a mark of it}}.
# Errors: ValueError when it cannot be read: a city would begin without it, and what that one did could not be kept.
def given(kept: Path, to: Path) -> dict[str, dict[str, bytes]]:
    from harness.runtime import anchored

    out = {}
    anchored.remove(to, TAKEN)
    for store in STORES:
        try:
            beads = (_beads(kept, store) or Beads()).lines
        except (OSError, ValueError) as exc:
            raise ValueError(f"what Gas City keeps for this project cannot be read ({exc}). It is in {kept}. To begin "
                             "without it, forget it in Gas City's Setup") from exc
        anchored.put_bytes(to, file_of(store), _bytes(beads), mode=0o600)
        out[store] = {k: _mark(line) for k, line in beads.items()}
    return out


# Returns: {store: what those of its beads are called that bd did not take}, for each store whose others are in the city, as
#   it says in ``at`` (shim bring_beads).
def _taken(at: Path) -> dict[str, set[str]]:
    from harness.runtime import anchored

    try:
        said = json.loads(anchored.read_bytes(at, TAKEN, MOST) or b"{}")
    except (OSError, ValueError, RecursionError):
        return {}
    return {k: {x for x in v if isinstance(x, str)} for k, v in said.items() if isinstance(v, list)} \
        if isinstance(said, dict) else {}


# Puts ``lines`` beside the beads of store ``store`` in ``kept``, after those that are there: where they are more than
#   MOST together, the oldest go.
# Returns: What the person is to know of those that went, in a whole sentence; "" when none did.
def _aside(kept: Path, store: str, lines: list[str]) -> str:
    from harness.runtime import anchored

    name = ASIDE.format(store=store)
    had = (anchored.read_bytes(kept, name, MOST) or b"").decode("utf-8", "replace").split("\n")
    left, out, gone = MOST, [], []
    for line in reversed(list(dict.fromkeys(x for x in (*had, *lines) if x))):
        size = len(line.encode("utf-8", "replace")) + 1
        if size > left:
            gone.append(line)
            continue
        left -= size
        out.append(line)
    anchored.put_bytes(kept, name, "".join(f"{x}\n" for x in reversed(out)).encode("utf-8", "replace"), mode=0o600)
    if not gone:
        return ""
    return (f"{name} there holds no more than {MOST >> 20} MB, so {len(gone)} of the beads that were left out went from it for "
            f"good: {', '.join(map(_called, gone[:8]))}{' and more' if len(gone) > 8 else ''}.")


# Returns: What to call the bead in ``line`` to the person.
def _called(line: str) -> str:
    try:
        row = json.loads(line) if len(line) <= LONGEST else {}
    except (ValueError, RecursionError):
        row = {}
    row = row if isinstance(row, dict) else {}
    return " ".join(str(row.get("title") or row.get("id") or row.get("key") or line[:40]).split())[:60]


# Puts what the city that was given ``had`` left in ``at`` in ``kept``: each bead as it left it, but for one it did not
#   change, which stays as another city of the project has it by now.
# Returns: What the person is to know of it, in whole sentences.
# Errors: OSError when it cannot be written.
def brought(at: Path, kept: Path, had: dict[str, dict[str, bytes]]) -> str:
    from harness.runtime import anchored, file_lock

    said, went, taken, beside = [], [], _taken(at), 0
    for store in STORES:
        was, refused = had.get(store), taken.get(store)
        if was is None:
            continue
        try:
            left = _beads(at, store)
        except (OSError, ValueError) as exc:
            said.append(f"What this city did in its beads could not be kept: {exc}.")
            continue
        if left is None or not refused and not left.out and {k: _mark(line) for k, line in left.lines.items()} == was:
            continue
        fd = anchored.lock_file(kept, LOCK)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            new = [line for k, line in left.lines.items() if _mark(line) != was.get(k)]
            if was and refused is None:
                said.append(f"The {len(was)} beads and messages of your last city could not be given to this one: they stay "
                            f"as they were, and what this city did in its own is beside them, in {kept}.")
                went.append(_aside(kept, store, [*new, *left.out]))
                continue
            try:
                now = _beads(kept, store) or Beads()
            except (OSError, ValueError) as exc:
                said.append(f"What this city did in its beads is beside those of before, which could not be read ({exc}), "
                            f"in {kept}.")
                went.append(_aside(kept, store, [*new, *left.out]))
                continue
            out, aside = {}, [*now.out, *left.out]
            for k in {**now.lines, **left.lines}:
                mine, there = left.lines.get(k), now.lines.get(k)
                mark = was.get(k) if k not in (refused or ()) else None
                if mine is None and (left.unknown or k in left.names):
                    line = there
                else:
                    line = mine if (_mark(mine) if mine is not None else None) != mark else there
                if k in (refused or ()) and there is not None and _mark(there) == was.get(k):
                    # (bd takes it in no city.)
                    aside.append(there)
                    line = mine
                if line is not None:
                    out[k] = line
            data = _bytes(out)
            if len(data) > MOST:
                said.append(f"What this city did in its beads is beside those of before, in {kept}: together they are more "
                            f"than the {MOST >> 20} MB that are kept.")
                went.append(_aside(kept, store, [*new, *left.out]))
                continue
            if aside:
                went.append(_aside(kept, store, aside))
                beside += len(aside)
            if out != now.lines or now.out:
                anchored.put_bytes(kept, file_of(store), data, mode=0o600)
        finally:
            os.close(fd)
    if beside:
        said.append(f"{beside} of its beads and messages are of no use to another city (bd would not take them, or they are "
                    f"too long): they are beside the others, in {kept}.")
    return " ".join((*said, *filter(None, went)))
