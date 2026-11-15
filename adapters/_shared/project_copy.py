# adapters/_shared/project_copy.py
# Purpose: A copy of the working copy in a run's scratch, for a tool that changes or runs the
#   code it works on (mutmut mutates it, Pynguin imports it): the working copy itself stays
#   unchanged, and its environments, caches, links and earlier runs' files are left out.
# Used by: adapters/mutmut_adapter/runner.py, adapters/pynguin_adapter/runner.py.

from __future__ import annotations

import shutil
from pathlib import Path

# Not copied: environments, caches and earlier runs' mutants.
SKIPPED = (".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".tox",
           ".nox", "mutants", ".mypy_cache", ".ruff_cache")
MAX_BYTES = 256 * 1024 * 1024


# Returns: The copy of ``workspace`` (without SKIPPED) made at ``dest``.
# Errors: ValueError past MAX_BYTES.
def copy_project(workspace: Path, dest: Path) -> Path:
    total = 0

    def ignore(folder, names):
        nonlocal total
        skip = {n for n in names if n in SKIPPED or (Path(folder) / n).is_symlink()}
        for n in names:
            p = Path(folder) / n
            if n not in skip and p.is_file():
                total += p.stat().st_size
        if total > MAX_BYTES:
            raise ValueError(f"the working copy is over {MAX_BYTES >> 20} MB")
        return skip

    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(workspace, dest, ignore=ignore)
    return dest
