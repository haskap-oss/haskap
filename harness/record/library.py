# harness/record/library.py
# Purpose: Indexes Library files from host run outputs and uploads,
#   deduplicated by SHA-256, leaving out an entry replaced by an upload of the same name (replace).
# Used by: harness.ui.library_view, harness.ui.uploads (uploads of a name already in the Library),
#   harness.record.library_inputs, harness.voice.call_tools, storage limits, deletion and
#   tombstone rendering.
#
# A run's files in the Library are the outputs each step of a host run (harness.host) ended
# with, as its audit log records them (adapter_finished: each output's name, kind, path in the
# run folder and sha256): the latest of each step's outputs, a file still in the run's folder,
# of a run still going or one that ended with its result (host_ended "completed"). A run that
# ended without it (its checks did not pass, rejected, a step that failed) keeps nothing: its
# page says so, and none of its files are listed.
# The run roots given are host runs folders (harness.ui.host_runs.root_of). Each use links the
# run's page (#entryrun/<id>, which opens a plan's run in its conversation). Records of the
# deleted loop engine (artifacts.jsonl, downloads.jsonl) are not read.

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from harness.platform import native
from harness.record import jsonl
from harness.runtime import private_json

# The rows of the runs' files and the uploads (harness/platform/shared/native/src/record/library.rs).
_native = native.part("library")

TOMBSTONES = "library-tombstones.jsonl"
# Library entries replaced by an upload of the same name (replace, replaced).
REPLACED = "library-replaced.jsonl"


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


# Returns: The Library rows of host run run_dir's outputs: the latest version of each output of
#   each step (its last adapter_finished naming it), each a regular file inside the run folder;
#   [] for a folder that is not a host run.
def run_outputs(run_dir: Path) -> list[dict]:
    return _native.run_outputs(run_dir)


# Returns: Every Library row: the outputs of the host runs under runs_roots (run_outputs), the
#   uploads under tickets_root, one row per sha256 with every use, newest first; an entry replaced by an upload of the
#   same name is left out, and so is one whose record or file cannot be read, alone.
def index(runs_roots: list[Path], tickets_root: Path) -> list[dict]:
    # An entry replaced by an upload of the same name (replace) is no longer listed; what used its file keeps its
    # own copy.
    return _native.index(runs_roots, tickets_root, replaced())


# Returns: The rows of index that the Library's page shows, and the bytes of all of them: those with the words
#   ``search``, sorted by ``sort`` ("recent" or "biggest"), each with "active_run" (its runs that go on),
#   "deleted" (it is a deleted file's bytes) and, as library_inputs has them, "input_kind" and "input_kind_name".
# Errors: ValueError for another order.
def page(runs_roots: list[Path], tickets_root: Path, search: str, sort: str) -> tuple[list[dict], int]:
    def going(run_id: str) -> list[str]:
        return active_uses(runs_roots, {"uses": [{"run_id": run_id}]})

    def deleted() -> set[str]:
        return {row["sha256"] for row in tombstones()}

    return _native.page(runs_roots, tickets_root, replaced(), search, sort, going, deleted)


# Returns: The sha256 of every Library entry replaced by an upload of the same name, and not
#   brought back since (the same bytes uploaded again bring it back).
def replaced() -> set[str]:
    path = private_json.config_dir() / REPLACED
    out: set[str] = set()
    if not path.is_file():
        return out
    for row in jsonl.read_jsonl(path):
        sha = str(row.get("sha256") or "")
        if row.get("event") == "library_replaced":
            out.add(sha)
        elif row.get("event") == "library_restored":
            out.discard(sha)
    return out


# Records that Library entry ``row`` was replaced by the upload ``by`` (an attachment record)
#   of the same name: it is no longer listed. Nothing is deleted: a run or a conversation that
#   used its file keeps its own copy, so history never changes.
# Used by: harness.ui.uploads (an upload of the same name).
def mark_replaced(row: dict, by: dict) -> dict:
    line = {"event": "library_replaced", "sha256": str(row.get("sha256") or row.get("id")),
            "name": str(row.get("name") or ""), "by": str(by.get("id") or ""),
            "by_sha256": str(by.get("sha256") or ""),
            "at": datetime.now(UTC).isoformat(timespec="seconds")}
    jsonl.append(private_json.config_dir() / REPLACED, line)
    return line


# An accepted upload brings the bytes back without erasing the record of a deletion.
def restore_upload(sha256: str) -> None:
    restored = {"event": "library_restored", "sha256": sha256,
                "at": datetime.now(UTC).isoformat(timespec="seconds")}
    if sha256 in replaced():
        jsonl.append(private_json.config_dir() / REPLACED, restored)
    if any(row["sha256"] == sha256 for row in tombstones()):
        jsonl.append(private_json.config_dir() / TOMBSTONES, restored)


def used_bytes() -> int:
    from harness.record import library_inputs

    roots, tickets = library_inputs.places()
    return used_of(roots, tickets)


# Returns: The bytes of every item of the Library (index).
def used_of(runs_roots: list[Path], tickets_root: Path) -> int:
    return _native.used(runs_roots, tickets_root, replaced())


# Returns: The bytes of the plain files in ``folder`` and below, links not followed; what cannot be looked at counts
#   nothing.
def bytes_below(folder: Path) -> int:
    return _native.bytes_below(folder)


# Returns: Deletions still in effect, in journal order. A re-upload can happen in the
#   same second as a deletion, so the order of the records decides which came last.
def tombstones() -> list[dict]:
    path = private_json.config_dir() / TOMBSTONES
    deleted = {}
    if path.is_file():
        for row in jsonl.read_jsonl(path):
            sha = row.get("sha256")
            if not isinstance(sha, str):
                continue
            if row.get("event") == "library_deleted":
                deleted[sha] = row
            elif row.get("event") == "library_restored":
                deleted.pop(sha, None)
    return list(deleted.values())


def active_uses(runs_roots: list[Path], row: dict) -> list[str]:
    from harness.record import run_dirs

    active = []
    for use in row.get("uses") or []:
        run_id = str(use.get("run_id") or "")
        if not run_id:
            continue
        for root in runs_roots:
            run_dir = root / run_id
            if not run_dir.is_dir():
                continue
            if run_dirs.is_running(run_dir):
                active.append(run_id)
    return sorted(set(active))


def delete(runs_roots: list[Path], ids: list[str]) -> dict:
    wanted = set(ids)
    rows = index(runs_roots, _tickets_root())
    selected = [row for row in rows if row["id"] in wanted]
    if len(selected) != len(wanted):
        raise ValueError("Choose existing Library items.")
    for row in selected:
        active = active_uses(runs_roots, row)
        if active:
            raise ValueError("This file is used by an active run: " + ", ".join(active))
    freed, made = 0, []
    for row in selected:
        for path in {row["path"], *(use.get("path") for use in row["uses"] if use.get("path"))}:
            candidate = Path(path)
            if _regular(candidate):
                candidate.unlink()
        freed += row["size"]
        tomb = {"event": "library_deleted", "name": row["name"], "sha256": row["sha256"],
                "size": row["size"], "deleted_at": datetime.now(UTC).isoformat(timespec="seconds")}
        jsonl.append(private_json.config_dir() / TOMBSTONES, tomb)
        made.append(tomb)
    return {"ok": True, "freed": freed, "tombstones": made}


def _tickets_root() -> Path:
    from harness import paths

    return paths.resolve("tickets")
