# harness/record/storage.py
# Purpose: Enforces the optional Library storage limit at write and hand-off boundaries.
# Used by: artifact recording, downloads, uploads and composed hand-offs.

from __future__ import annotations

import json
from pathlib import Path

from harness.catalog import agent_settings
from harness.record import interruptions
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


def effective_interrupts(agent: str, supplied: str = "") -> str:
    if supplied:
        return supplied
    from harness.runtime import terminal_net

    scope = terminal_net.APPROVAL.get() or {}
    config = scope.get("config")
    if config is None:
        return agent_settings.SILENT
    from harness.runtime import download_scope

    return str(download_scope._row(config, str(scope.get("agent") or agent)).get("interrupts")
               or agent_settings.SILENT)


def check(run_dir: Path, incoming: int, *, agent: str, interrupts: str) -> None:
    interrupts = effective_interrupts(agent, interrupts)
    limit = limit_gb()
    if not limit:
        return
    maximum = int(limit * 1024**3)
    used = used_bytes()
    if used + max(0, int(incoming)) <= maximum:
        return
    if agent_settings.interrupts_allow(interrupts, agent_settings.APPROVAL):
        biggest = []
        from harness.record import library

        if hasattr(library, "biggest"):
            biggest = library.biggest(5)
        made = interruptions.request(
            Path(run_dir), agent=agent, conversation_id="haskap-storage",
            question="Storage limit reached: raise the limit or free space in Library.",
            options=["Raise the limit or free space, then retry"],
            kind="approval", approval_kind=KIND,
            details={"used_bytes": used, "incoming_bytes": incoming, "limit_bytes": maximum,
                     "biggest_items": biggest, "library": "#library"})
        raise interruptions.PersonPaused(made)
    raise StorageLimitReached(used, max(0, int(incoming)), maximum)


def record_outcome(audit, ticket_id: str, exc: StorageLimitReached) -> None:
    from harness.pipeline import TicketOutcome, conclude

    conclude(audit, TicketOutcome(ticket_id=ticket_id, status=OUTCOME,
                                  rounds_used=0, escalation=str(exc)))
    exc.recorded = True


def biggest_note() -> str:
    return "Haskap checks at write and hand-off boundaries; one large command write can briefly overshoot."
