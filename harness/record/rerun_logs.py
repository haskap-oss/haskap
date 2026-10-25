# harness/record/rerun_logs.py
# Purpose: Writes and reads evidence_reruns.jsonl, the fuller output of each evidence re-run.
# Used by: harness.agents.sdk_stages (append), harness.specialists.{engine,runners,test_report}
#   and harness.ui.server (redact), harness.ui.server (read), harness.record.check_provenance
#   (append to check_logs.jsonl).
# The `evidence_rerun` audit event keeps the runner's last lines (`output`, at most 4000
# characters), which is not always enough for a collection error's traceback or a hang.
# Each re-run that launched a runner also appends one row here in the run directory:
# argv, interpreter, exit status, how it ended, and stdout and stderr, each bounded by
# the writer (harness.decide.evidence.LOG_CHARS, head and tail). The event's `log_id`
# names the row. String values are redacted before they are written
# (harness.record.redaction): the candidate's code printed them and may print what it
# found in its environment. A top-level file of the run directory, so the archive copies
# it and its secret scan reads it like the other logs. Writing is best effort: a full
# disk loses the log, never the check's result.

from __future__ import annotations

import contextlib
import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

FILE = "evidence_reruns.jsonl"


# Returns: `text` with known secrets and secret-shaped strings removed
#   (harness.record.redaction); an unreadable secret store adds no known secrets.
def redact(text: str) -> str:
    from harness.record import redaction

    try:
        known = redaction.known_secrets()
    except Exception:  # noqa: BLE001 - a secret store we cannot read hides nothing new
        known = ()
    return redaction.redact(text or "", known=known)


# Appends one row to <run_dir>/evidence_reruns.jsonl, or to the run directory's file named by
#   `file` (check_provenance.LOG_FILE for a check's output), mode 0600, O_NOFOLLOW, with ts,
#   run_id and a new log_id.
# Inputs: row's string values and the strings in its list or tuple values are redacted;
#   other values (numbers, nested dicts) are written as given.
# Returns: The row's log_id ("rr-" plus 12 hex digits), or "" when it could not be written.
def append(run_dir: Path, *, run_id: str, row: dict, file: str = FILE) -> str:
    log_id = "rr-" + secrets.token_hex(6)
    out = {"ts": datetime.now(UTC).isoformat(), "run_id": run_id, "log_id": log_id}
    for key, value in row.items():
        if isinstance(value, str):
            out[key] = redact(value)
        elif isinstance(value, list | tuple):
            out[key] = [redact(v) if isinstance(v, str) else v for v in value]
        else:
            out[key] = value
    line = (json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        fd = os.open(Path(run_dir) / file,
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return ""
    try:
        os.write(fd, line)
    except OSError:
        return ""
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    return log_id


# Returns: The row `log_id` names in the run directory's file (default evidence_reruns.jsonl;
#   read tolerantly), or None when log_id is empty or not found.
def read(run_dir: Path, log_id: str, file: str = FILE) -> dict | None:
    from harness.record import jsonl

    if not log_id:
        return None
    for r in jsonl.read_tolerant(Path(run_dir) / file).records:
        if isinstance(r, dict) and r.get("log_id") == log_id:
            return r
    return None
