# adapters/gascity_adapter/kept_by_project.py
# Purpose: The beads and mail of a project's city (STORES: its rig's and the city's own), kept under the project's name for
#   the next city opened on it (adapters/_shared/project_home.py). A city is given copies of its own (``given``), and what
#   it exported as it closed is put with what is there by then (``brought``): a bead that only another city of the project
#   changed meanwhile stays as that one left it. The files are written by programs of a run, and Gas City acts by itself on
#   some of a bead's fields (a step's check script, its folder, its formula), so a bead is taken in, both ways, only as a
#   person's task or message, without those fields (``plain``).
# Used by: harness.entries.pack_kept, adapters/gascity_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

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
# The longest file of them that is read, in bytes.
MOST = 64 << 20
LOCK = "city.lock"


def file_of(store: str) -> str:
    return f"{store}-beads.jsonl"


# Returns: {what it is called: it} of the beads in ``data`` (a line of JSON each) that are a person's, as they may be
#   given to a city. (A "memory" is what `bd remember` was told, theirs too.)
def plain(data: bytes) -> dict[str, dict]:
    out = {}
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        if row.get("_type") == "memory":
            out[f"memory:{row.get('key')}"] = row
            continue
        labels = row.get("labels") or []
        if row.get("_type", "issue") != "issue" or row.get("issue_type") not in KEPT_KINDS or not row.get("id") \
                or not isinstance(labels, list) or any(str(x).startswith("gc:") for x in labels):
            continue
        if "metadata" in row:
            said = row["metadata"]
            if isinstance(said, str):
                try:
                    said = json.loads(said)
                except (ValueError, RecursionError):
                    said = {}
            row["metadata"] = {k: v for k, v in said.items() if k == ROUTED or not (
                k.startswith(("gc.", "opt_")) or k in OWN_FIELDS)} if isinstance(said, dict) else {}
        out[f"bead:{row['id']}"] = row
    return out


# Returns: The beads of store ``store`` in folder ``at``, as ``plain``; None when they cannot be read.
def _beads(at: Path, store: str) -> dict[str, dict] | None:
    from harness.runtime import anchored

    try:
        data = anchored.read_bytes(at, file_of(store), MOST + 1)
    except OSError:
        return None
    return None if data is not None and len(data) > MOST else plain(data or b"")


def _written(at: Path, store: str, beads: dict[str, dict]) -> None:
    from harness.runtime import anchored

    anchored.put_bytes(at, file_of(store), "".join(json.dumps(b, ensure_ascii=False) + "\n"
                                                   for b in beads.values()).encode("utf-8", "replace"), mode=0o600)


# Puts copies of what ``kept``, the project's folder, holds in ``to``, the folder of one city.
# Returns: {store: what it was given}.
def given(kept: Path, to: Path) -> dict[str, dict[str, dict]]:
    out = {s: _beads(kept, s) or {} for s in STORES}
    for store, beads in out.items():
        _written(to, store, beads)
    return out


# Puts what the city that was given ``had`` left in ``at`` in ``kept``: each bead as it left it, but for one it did not
#   change, which stays as another city of the project has it by now.
# Errors: OSError when it cannot be written.
def brought(at: Path, kept: Path, had: dict[str, dict[str, dict]]) -> None:
    from harness.runtime import anchored, file_lock

    fd = anchored.lock_file(kept, LOCK)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        for store in STORES:
            left, was = _beads(at, store), had.get(store, {})
            if left is None or left == was:
                continue
            now = _beads(kept, store) or {}
            out = {k: left.get(k) if left.get(k) != was.get(k) else now.get(k) for k in {**now, **left}}
            _written(kept, store, {k: bead for k, bead in out.items() if bead is not None})
    finally:
        os.close(fd)
