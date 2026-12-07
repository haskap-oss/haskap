# tests/support/trouble_world.py
# Purpose: Planted secrets and small run-record writers for the troubleshooting tests.
# Used by: tests/troubleshooting/test_troubleshooting_report.py, tests/support/demo_records.py.
# Events the audit schema declares go through AuditLog.record (so a fixture that does not fit the
# schema fails where it is built); anything else is appended as a plain line.
# Nothing here talks to a provider: every row is what the harness would have written, with
# stand-in names and keys that are obviously planted.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.record.audit import AuditLog
from tests.support import audit_fixture as af

T0 = datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC)

# Planted secrets: shaped like the real thing, recognisable in a test failure.
ZAI_KEY = "0123456789abcdef0123456789abcdef.PlantedZaiSecret01"
OPENAI_KEY = "sk-proj-PlantedOpenAiKey0123456789abcdefghij"
ANTHROPIC_KEY = "sk-ant-api03-PlantedAnthropicKey0123456789abcdefghijkl"
SESSION_ID = "PlantedOwnerSessionIdAbCdEfGhIjKlMnOpQrStUv"
SETUP_LINK = "http://127.0.0.1:8765/#setup=PlantedSetupTokenAbCdEfGhIjKlMnOpQrStUvWxYz"
# An owner session as the sign-in makes one, and as a stray copy of it looks.
SESSION_HEX = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4"
MAIL_TEXT = "Your Haskap verification code is 482913. It expires in 10 minutes."


# The ISO time `seconds` after T0, in UTC with a Z.
def at(seconds: float = 0) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


# Appends one record as a plain line: an event this version's schema does not declare (or a
# hand-damaged one).
def raw(run_dir: Path, name: str, seconds: float = 0, **fields) -> None:
    with open(Path(run_dir) / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": at(seconds), "run_id": Path(run_dir).name, "event": name, **fields}) + "\n")


# Appends rows as JSON lines to the run file `name`.
def jsonl_append(run_dir: Path, name: str, *rows: dict) -> None:
    with open(Path(run_dir) / name, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


# Starts a run's audit log with its run_start (objective "fix totals" unless given).
# Returns: (audit log, run directory).
def start(root: Path, run_id: str, **kw) -> tuple[AuditLog, Path]:
    run_dir = Path(root) / run_id
    log = AuditLog(Path(root), run_id)
    log.record(af.run_start(objective=kw.pop("objective", "fix totals"), **kw))
    return log, run_dir


# Appends one proxy.jsonl row built by audit_fixture.proxy_row.
# Returns: the row.
def proxy(run_dir: Path, **kw) -> dict:
    row = af.proxy_row(run_id=Path(run_dir).name, **kw)
    jsonl_append(run_dir, "proxy.jsonl", row)
    return row




# The review team of tests/delegation/test_nested_lead_reviewer.py, with explicit dotted ids as the
# journeys give them: what a helper is named on the page comes from these.
REVIEW_ASKS = {"security-reviewer": ["security-reviewer.lead", "security-reviewer.read"],
               "security-reviewer.lead": ["security-reviewer.lead.deep", "security-reviewer.lead.oai",
                                          "security-reviewer.lead.writer"]}


