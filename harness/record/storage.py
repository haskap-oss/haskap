# harness/record/storage.py
# Purpose: Enforces the optional Library storage limit at write and hand-off boundaries.
# Used by: harness.documents.attachments (uploads), harness.haskap_agents.workspace,
#   harness.ui.library_view.

from __future__ import annotations

import json
from pathlib import Path

from harness.record.budget import BudgetExceeded
from harness.runtime import private_json

FILE = "storage.json"
KIND = "storage"
OUTCOME = "storage_limit_reached"


class StorageLimitReached(BudgetExceeded):
    scope = KIND

    def __init__(self, used: int, incoming: int, limit: int) -> None:
        self.used, self.incoming, self.limit = used, incoming, limit
        super().__init__(KIND, used + incoming, limit, "bytes",
                         detail=f"Storage limit reached: {used + incoming} bytes would exceed "
                                f"{limit} bytes. Raise the limit or free space in Library.")


def limit_gb() -> float:
    try:
        raw = json.loads((private_json.config_dir() / FILE).read_text())
    except (OSError, ValueError):
        return 0.0
    value = raw.get("limit_gb", 0) if isinstance(raw, dict) else 0
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
        and value > 0 else 0.0


def set_limit(value: float) -> dict:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError("Storage limit must be a non-negative number of GB")
    with private_json.locked("storage.lock"):
        private_json.write_json(private_json.config_dir() / FILE,
                                {"version": 1, "limit_gb": value})
    return {"ok": True, "limit_gb": value}


def used_bytes() -> int:
    from harness.record import library

    return int(library.used_bytes())


# Refuses a write of ``incoming`` bytes that would take the Library past its storage limit
# (none when no limit is set). ``run_dir``, ``agent`` and ``interrupts`` say who writes; such a
# write is refused, never asked about.
# Errors: StorageLimitReached.
def check(run_dir: Path, incoming: int, *, agent: str, interrupts: str) -> None:
    limit = limit_gb()
    if not limit:
        return
    maximum = int(limit * 1024**3)
    used = used_bytes()
    if used + max(0, int(incoming)) <= maximum:
        return
    raise StorageLimitReached(used, max(0, int(incoming)), maximum)


def biggest_note() -> str:
    return "Haskap checks at write and hand-off boundaries; one large command write can briefly overshoot."
