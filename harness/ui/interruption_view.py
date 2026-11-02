# harness/ui/interruption_view.py
# Purpose: Lists unresolved risky-action blocks and applies exact person overrides.
# Used by: harness.ui.server.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import jsonl
from harness.runtime import risk_checker


def risk_blocks(run_dir: Path) -> list[dict]:
    latest = {}
    for row in jsonl.read_jsonl(Path(run_dir) / risk_checker.RECORD_FILE):
        if row.get("event") != "risk_check":
            continue
        key = json.dumps(row.get("action") or {}, sort_keys=True)
        if row.get("decision") in ("allow", "block"):
            latest[key] = row
    return [row for row in latest.values() if row.get("decision") == "block"
            and not (risk_checker.download_override(run_dir, row.get("action") or {})
                     or {}).get("allowed")][-10:]


def override(run_dir: Path, body: dict) -> dict:
    return risk_checker.grant_download_override(
        Path(run_dir), body.get("risk_action") or {},
        agent=str(body.get("agent") or "agent"),
        reason=str(body.get("reason") or "Person approved from the run page"))
