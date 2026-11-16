# harness/ui/library_view.py
# Purpose: Builds Library items, storage summaries, deletion and storage-limit retry responses.
# Used by: harness.ui.server.

from __future__ import annotations

import os
from pathlib import Path

from harness.record import library, storage


def _roots(state) -> list[Path]:
    return [Path(directory) for _kind, directory in state.roots]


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


def summary(state) -> dict:
    used = sum(row["size"] for row in library.index(_roots(state), state.tickets_root))
    return {"used": used, "limit_gb": storage.limit_gb(),
            "other_haskap_data": _other_bytes(used), "note": storage.biggest_note()}


def answer(state, *, search: str = "", sort: str = "recent") -> dict:
    rows = library.index(_roots(state), state.tickets_root)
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
    for row in rows:
        row["active_run"] = library.active_uses(_roots(state), row)
        row["deleted"] = bool(library.tombstone(row["sha256"]))
    return {"items": rows, "storage": summary(state)}


def delete(state, body: dict) -> dict:
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
        raise ValueError("Choose Library items to delete")
    return library.delete(_roots(state), ids)


def save_limit(body: dict) -> dict:
    value = body.get("limit_gb", 0) if isinstance(body, dict) else 0
    return storage.set_limit(value)


def retry(state, run_id: str, body: dict) -> dict:
    from harness.record import interruptions

    found = state.find_run(run_id) if hasattr(state, "find_run") else None
    if found is None:
        from harness.record import run_dirs

        found = run_dirs.find_run([("live", state.runs_root)], run_id)
    if found is None:
        return {"ok": False, "error": "Only a live run can retry after freeing storage."}
    run_dir = found[1]
    request = interruptions.request_for(run_dir, str(body.get("request_id") or ""))
    if request is None or request.get("approval_kind") != storage.KIND:
        return {"ok": False, "error": "This storage request is no longer pending; reload the run."}
    decision = interruptions.decide(run_dir, request_id=request["id"],
                                    request_sha256=request["request_sha256"],
                                    action="approved", key=str(body.get("key") or "storage-retry",
                                                               ), by="person")
    resumed = state.resume_run(run_id, request_id=f"storage-retry-{request['id']}")
    return {"ok": True, "decision": decision, "resume": resumed}
