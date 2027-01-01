# harness/record/run_dirs.py
# Purpose: Finds the run folders under a list of run roots (a live root and its archive), and one
#   run by its id; tells whether a run is still going (a host run, by its own folder).
# Used by: harness.ui.conversation_list, harness.ui.conversation_care, harness.ui.run_naming,
#   harness.ui.entries_routes, harness.record.library (is_running).
#
# The sidebar, Trash and the catalog's run routes read the run folders here; the Library asks
# whether a host run is still going. Read only, and no model, SDK or network library is
# imported (is_running reads a host run's folder through harness.host.runs).

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from harness.platform import native

# The folders as they are listed (harness/platform/shared/native/src/record/run_dirs.rs).
_native = native.part("run_dirs")


# Lists (source, path) for every directory under roots that holds an audit.jsonl, newest
# audit log first. A root that cannot be listed is skipped, symlinked directories are
# ignored (they could lead anywhere the user can read), and a run present both live and
# archived is returned once, as live. A log that disappears while the list is
# sorted is left out, so one folder removed mid-read does not fail the page.
def run_dirs(roots: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    return _native.run_dirs(roots)


# Returns run_dirs' entry for run_id, or None.
def find_run(roots: Sequence[tuple[str, Path]], run_id: str) -> tuple[str, Path] | None:
    return _native.find_run(roots, run_id)


# The states of a host run (harness.host.runs.describe) in which it is still going: a process
# drives it, or it stopped at a safe point and goes on when the person answers or resumes it.
GOING = ("running", "waiting", "paused")


# Returns: Whether the run in run_dir may still be going, read from its own folder: a host run
#   (harness.host.runs.describe) while a live process drives it, or while it waits for the
#   person's decision or is paused (it goes on from there); not once it ended, nor when it was
#   interrupted (no process drives it and it did not stop at a safe point: nothing uses its
#   files until the person resumes it). A host run whose folder cannot be read yet (a start
#   still making it) is taken as going: a run that may be using a file is never taken for one
#   that is not. Any other folder is a record of the deleted loop engine: nothing drives it.
def is_running(run_dir: Path) -> bool:
    run_dir = Path(run_dir)
    if not (run_dir / "host").is_dir():
        return False
    from harness.host import runs

    try:
        found = runs.describe(run_dir)
    except Exception:  # noqa: BLE001 - whatever is wrong with its files, it may be using them
        return True
    return found is None or found["state"] in GOING
