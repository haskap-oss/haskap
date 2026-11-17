# tests/support/run_sandbox.py
# Purpose: Builds the sandbox places a run had (its record scope, its own snapshot folder and
#   working-copy place, its Python environment folder), as harness.cli did for the loop
#   engine's `harness run` before that command went (M13 S5), so the sandbox's own protections
#   (harness.runtime.sandbox, protected inputs, record scope) stay tested while it remains.
# Used by: tests/security/test_protected_inputs_fs.py, test_protected_inputs_any_command.py,
#   test_run_python_env.py.

from __future__ import annotations

from pathlib import Path

from harness.runtime import record_scope, repo_copy


# Returns: The record scope of a run with no ticket (record_scope.build("run")).
def scope(cfg, tickets_root, run_id: str):
    return record_scope.build("run", ticket=None, tickets_root=Path(tickets_root),
                              runs_root=Path(cfg.runs_root), run_id=run_id, lineage=[])


# Returns: The run's own places under the shared roots: its snapshot folder and the folder its
#   working copy goes in (repo_copy.place_for, else the repository's key when every one is held).
def own(cfg, run_id: str) -> list[Path]:
    origin = Path(cfg.repo_path).resolve()
    try:
        place = repo_copy.place_for(origin, cfg.resolved_copy_root)
    except repo_copy.CopyError:
        place = Path(cfg.resolved_copy_root).expanduser().resolve() / repo_copy.key_for(origin)
    return [Path(cfg.resolved_snapshot_root).expanduser() / run_id, place]


# Returns: [the run's own Python environment folder] (harness.runtime.run_python), or [].
def python_place(run_id: str) -> list[Path]:
    from harness.runtime import run_python

    place = run_python.make_place(run_id)
    return [place] if place is not None else []

