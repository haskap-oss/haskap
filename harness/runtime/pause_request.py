# harness/runtime/pause_request.py
# Purpose: The owner's request that a run pause at its next safe point (pause.json in the run
#   folder): written by Pause, read by whatever drives the run between its steps.
# Used by: harness.host.cli, harness.host.graph, harness.ui.host_runs.
#
# Kept apart from the loop engine so the LangGraph host's commands need nothing of it.

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock

PAUSE_FILE = "pause.json"


# Asks a running run to pause at its next safe point: writes pause.json atomically (temp
# file, then os.replace). The driver reads it only between actions.
# Inputs: by names who asked; it is stored in the file.
# Returns: the path of pause.json.
# Errors: OSError through the file writes.
def request_pause(run_dir: Path, by: str = "owner") -> Path:
    path = Path(run_dir) / PAUSE_FILE
    tmp = path.with_name(f".{PAUSE_FILE}.tmp")
    tmp.write_text(json.dumps({"requested_at": datetime.now(UTC).isoformat(timespec="seconds"),
                               "by": by}), encoding="utf-8")
    file_lock.replace(tmp, path)
    return path


# Reads the pause request in run_dir.
# Returns: the parsed pause.json, or None when there is none or it cannot be read.
def pause_requested(run_dir: Path) -> dict | None:
    try:
        return json.loads((Path(run_dir) / PAUSE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
