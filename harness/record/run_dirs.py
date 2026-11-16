# harness/record/run_dirs.py
# Purpose: Finds the run folders under a list of run roots (a live root and its archive), and one
#   run by its id; tells whether a run is still going.
# Used by: harness.ui.conversation_list, harness.ui.conversation_care, harness.ui.run_naming,
#   harness.ui.entries_routes, harness.ui.library_view, harness.context.project_index,
#   harness.context.project_sources, harness.record.library.
#
# Moved out of the old run page (harness.ui.reader) for the code the new system keeps: the
# sidebar, the Library, project context and the catalog's run routes read the run folders, never
# a run's view. Read only, and no model, SDK or network library is imported.

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path


# Lists (source, path) for every directory under roots that holds an audit.jsonl, newest
# audit log first. A root that cannot be listed is skipped, symlinked directories are
# ignored (they could lead anywhere the user can read), and a run present both live and
# archived is returned once, as live.
# Errors: OSError through stat() when an audit log disappears during the sort.
def run_dirs(roots: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    seen: dict[str, tuple[str, Path]] = {}
    for source, root in roots:
        try:
            entries = sorted(Path(root).iterdir())
        except OSError:
            continue
        for d in entries:
            # A symlinked run directory is not one the harness made: it could
            # lead anywhere the user can read.
            if d.is_symlink() or not d.is_dir() or not (d / "audit.jsonl").is_file():
                continue
            # A live directory wins over its archived copy: it is the one still
            # being appended to.
            if d.name not in seen or source == "live":
                seen[d.name] = (source, d)
    return sorted(
        seen.values(),
        key=lambda sp: (sp[1] / "audit.jsonl").stat().st_mtime,
        reverse=True,
    )


# Returns run_dirs' entry for run_id, or None.
def find_run(roots: Sequence[tuple[str, Path]], run_id: str) -> tuple[str, Path] | None:
    for source, d in run_dirs(roots):
        if d.name == run_id:
            return source, d
    return None


# The actions that continue a run (a resume, with more budget or requests).
RESUMES = frozenset({"resume", "approve_budget", "continue_limit"})


# Returns: Whether the run in run_dir may still be going, read from its records alone: False
#   once its audit log records its end (run_end) or a Haskap window recorded its process gone
#   (run_orphaned), or its heartbeat ended or went silent (operations.liveness says LOST); True
#   otherwise, also when its audit log cannot be read: a run that may be using a file is never
#   taken for one that is not. (The run page's view also ended a run at a terminal outcome
#   recorded just before run_end; here it is still going until run_end, the safe side for a
#   delete it holds back.)
def is_running(run_dir: Path) -> bool:
    from harness.record import heartbeat, operations
    from harness.record.jsonl import read_jsonl

    try:
        rows = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return True
    if any(r.get("event") in ("run_end", "run_orphaned") for r in rows):
        return False
    beat = heartbeat.read(Path(run_dir))
    if beat is None:
        return True
    return operations.liveness(heartbeat_age=beat["age"],
                               heartbeat_ended=beat["ended"]) != operations.LOST
