# harness/ui/library_view.py
# Purpose: Builds Library items, storage summaries (with Haskap's workspaces as their own line),
#   deletion and storage-limit retry responses.
# Used by: harness.ui.server, harness.ui.uploads, harness.voice.call_tools (roots).

from __future__ import annotations

import os
from pathlib import Path

from harness.record import library, storage


# Returns: The run folders the Library reads for UI state ``state``: its host runs folder
#   (harness.ui.host_runs.root_of), whose runs' outputs are Library files.
def roots(state) -> list[Path]:
    from harness.ui import host_runs

    return [Path(host_runs.root_of(state))]


def _other_bytes(used: int) -> int:
    from harness.paths import data_dir

    total = 0
    for directory, dirnames, filenames in os.walk(data_dir(), followlinks=False):
        dirnames[:] = [name for name in dirnames if not (Path(directory) / name).is_symlink()]
        for name in filenames:
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            try:
                total += path.stat().st_size
            except OSError:
                continue
    return max(0, total - used)


# Returns: The Storage figures: the Library's use and limit, Haskap's own workspaces (one per
#   conversation, harness.haskap_agents.workspace: counted toward the limit when Haskap writes
#   there), and the rest of Haskap's data.
def summary(state) -> dict:
    from harness.haskap_agents import workspace

    used = sum(row["size"] for row in library.index(roots(state), state.tickets_root))
    try:
        spaces = workspace.total_bytes()
    except Exception:  # noqa: BLE001 - a figure, never a reason the page fails
        spaces = 0
    return {"used": used, "limit_gb": storage.limit_gb(), "haskap_workspaces": spaces,
            "other_haskap_data": max(0, _other_bytes(used) - spaces),
            "note": storage.biggest_note()}


def answer(state, *, search: str = "", sort: str = "recent") -> dict:
    rows = library.index(roots(state), state.tickets_root)
    needle = " ".join(search.lower().split())
    if needle:
        rows = [row for row in rows if needle in " ".join([
            row["name"], row["kind"],
            *(use.get("title", "") for use in row["uses"]),
            *(use.get("run_id", "") for use in row["uses"]),
            *(use.get("conversation_id", "") for use in row["uses"]),
            *(use.get("project", "") for use in row["uses"]),
        ]).lower()]
    if sort == "biggest":
        rows.sort(key=lambda row: (row["size"], row["date"], row["id"]), reverse=True)
    elif sort != "recent":
        raise ValueError("Sort must be Recent or Biggest")
    from harness.record import library_inputs

    for row in rows:
        row["active_run"] = library.active_uses(roots(state), row)
        row["deleted"] = bool(library.tombstone(row["sha256"]))
        # What its file is for a run (the Library picker's kind filter, and the matching of a
        # plan's steps): its kind id ("" for none) and its short name.
        row["input_kind"] = library_inputs.kind_of(row)
        row["input_kind_name"] = library_inputs.kind_name(row)
    return {"items": rows, "storage": summary(state)}


def delete(state, body: dict) -> dict:
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
        raise ValueError("Choose Library items to delete")
    return library.delete(roots(state), ids)


def save_limit(body: dict) -> dict:
    value = body.get("limit_gb", 0) if isinstance(body, dict) else 0
    return storage.set_limit(value)


