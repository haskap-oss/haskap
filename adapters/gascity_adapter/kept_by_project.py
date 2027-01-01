# adapters/gascity_adapter/kept_by_project.py
# Purpose: The beads and mail of a project's city (STORES: its rig's and the city's own), kept under the project's name for
#   the next city opened on it (adapters/_shared/project_home.py). A city is given copies of its own (``given``), and what
#   it exported as it closed is put with what is there by then (``brought``): a bead that only another city of the project
#   changed meanwhile stays as that one left it. The files are written by programs of a run, and Gas City acts by itself on
#   some of a bead's fields (a step's check script, its folder, its formula), so a bead is taken in, both ways, only as a
#   person's task or message, made anew from the fields a person fills in (``plain``). Where the project's own beads
#   cannot be read no city is opened on them, and what cannot be read of a city's, or is not there, replaces nothing.
# Used by: harness.entries.pack_kept, adapters/gascity_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from adapters.gascity_adapter.shim.haskap_gascity_collaborate import KEPT_KINDS, STORES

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
# The longest file of them that is read, and the longest bead, in bytes.
MOST, LONGEST = 64 << 20, 4 << 20
LOCK = "city.lock"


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


# Returns: {what it is called: its line} of the beads in ``data`` (a line of JSON each) that are a person's, as they may be
#   given to a city. (A "memory" is what `bd remember` was told, theirs too.)
# Errors: ValueError for a line longer than any bead is.
def plain(data: bytes) -> dict[str, str]:
    out = {}
    for line in data.split(b"\n"):
        if len(line) > LONGEST:
            raise ValueError("a bead is too long")
        try:
            row = _row(json.loads(line.decode("utf-8", "replace")))
        except (ValueError, RecursionError):
            continue
        if row is not None:
            name = f"memory:{row['key']}" if row["_type"] == "memory" else f"bead:{row['id']}"
            out[name] = json.dumps(row)
    return out


# Returns: The beads of store ``store`` in folder ``at``, as ``plain``; None where there is no file of them.
# Errors: OSError or ValueError when they cannot be read, or are more than is read of them.
def _beads(at: Path, store: str) -> dict[str, str] | None:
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
    for store in STORES:
        try:
            beads = _beads(kept, store) or {}
        except (OSError, ValueError) as exc:
            raise ValueError(f"what Gas City keeps for this project cannot be read ({exc}). It is in {kept}. To begin "
                             "without it, forget it in Gas City's Setup") from exc
        anchored.put_bytes(to, file_of(store), _bytes(beads), mode=0o600)
        out[store] = {k: _mark(line) for k, line in beads.items()}
    return out


# Puts what the city that was given ``had`` left in ``at`` in ``kept``: each bead as it left it, but for one it did not
#   change, which stays as another city of the project has it by now. A store it left none of, or that cannot be read on
#   either side, stays as it is: a city whose export failed has not thrown its beads away.
# Errors: OSError when it cannot be written.
def brought(at: Path, kept: Path, had: dict[str, dict[str, bytes]]) -> None:
    from harness.runtime import anchored, file_lock

    def read(where: Path, store: str) -> dict[str, str] | None:
        try:
            return _beads(where, store)
        except (OSError, ValueError):
            return None

    for store in STORES:
        left, was = read(at, store), had.get(store)
        if not left or was is None or {k: _mark(line) for k, line in left.items()} == was:
            continue
        fd = anchored.lock_file(kept, LOCK)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            try:
                now = _beads(kept, store) or {}
            except (OSError, ValueError):
                continue
            out = {}
            for k in {**now, **left}:
                mine = left.get(k)
                line = mine if (_mark(mine) if mine is not None else None) != was.get(k) else now.get(k)
                if line is not None:
                    out[k] = line
            if len(data := _bytes(out)) <= MOST:
                anchored.put_bytes(kept, file_of(store), data, mode=0o600)
        finally:
            os.close(fd)
