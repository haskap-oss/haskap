# adapters/_shared/project_home.py
# Purpose: The folder an entry keeps for one project between its runs (its state to go on from),
#   in the home Haskap keeps for the entry (harness.entries.homes), one per working copy.
# Used by: adapters/bernstein_adapter/runner.py; adapters/ralph_orchestrator_adapter/runner.py;
#   adapters/gascity_adapter/runner.py.

from __future__ import annotations

import hashlib
import os
from pathlib import Path


# Returns: The folder ``ctx``'s entry keeps for its working copy, made.
def folder(ctx) -> Path:
    from harness.entries import homes

    key = hashlib.sha256(os.path.realpath(ctx.workspace).encode()).hexdigest()[:16]
    out = homes.home(ctx.entry.id) / "projects" / key
    out.mkdir(parents=True, exist_ok=True)
    return out
