# harness/compute/journal.py
# Purpose: Keeps resource routing and execution events in each run's own records.
# Used by: harness.compute.{execution,routing}, UI compute integrations.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.record import jsonl

FILE = Path("compute") / "resource-requests.jsonl"


def append(run_dir: Path, event: str, *, run_id: str, request_id: str,
           detail: dict[str, Any]) -> dict[str, Any]:
    record = {"event": event, "at": datetime.now(UTC).isoformat(timespec="seconds"),
              "run_id": run_id, "request_id": request_id, **detail}
    jsonl.append(Path(run_dir) / FILE, record)
    return record


def listing(run_dir: Path) -> list[dict[str, Any]]:
    return jsonl.read_tolerant(Path(run_dir) / FILE).records
