# adapters/_shared/project_copy.py
# Purpose: A copy of the working copy in a run's scratch, for a tool that changes or runs the
#   code it works on (mutmut mutates it, Pynguin imports it): the working copy itself stays
#   unchanged, and its environments, caches, links and earlier runs' files are left out.
# Used by: adapters/mutmut_adapter/runner.py, adapters/pynguin_adapter/runner.py.

from __future__ import annotations

import shutil
from pathlib import Path

from harness.runtime import plain_copy

# Not copied: environments, caches and earlier runs' mutants.
SKIPPED = (".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".tox",
           ".nox", "mutants", ".mypy_cache", ".ruff_cache")
MAX_BYTES = 256 * 1024 * 1024


# Returns: The copy of ``workspace`` (without SKIPPED) made at ``dest``.
# Errors: ValueError past MAX_BYTES.
def copy_project(workspace: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    if not plain_copy.copy_tree(Path(workspace).resolve(), dest, links=False, leave_out=SKIPPED, most=MAX_BYTES):
        raise ValueError(f"the working copy is over {MAX_BYTES >> 20} MB")
    return dest
