# harness/record/person_review.py
# Purpose: Records Person review decisions in Preview, with idempotent approve/send-back and revision links.
# Used by: harness.ui.server, harness.loop.person_review, and revised-run approval.

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

from harness.record import annotations, jsonl, lineage

FILE = "person-review.jsonl"


def latest(run_dir: Path, *, inherited: bool = True) -> dict:
    rows = []
    directories = lineage.dirs(Path(run_dir)) if inherited else [Path(run_dir)]
    for directory in reversed(directories):
        if (directory / FILE).is_file():
            rows.extend(r for r in jsonl.read_jsonl(directory / FILE)
                        if r.get("event") == "person_review")
    return rows[-1] if rows else {"state": "pending", "notes": []}


def pending(run_dir: Path, request_id: str) -> dict:
    run_dir = Path(run_dir)
    if latest(run_dir).get("request_id") == request_id:
        return latest(run_dir)
    record = {"event": "person_review", "request_id": request_id, "state": "pending", "notes": []}
    jsonl.append(run_dir / FILE, record)
    return record


@contextlib.contextmanager
def _locked(run_dir: Path):
    run_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(run_dir / ".person-review.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _decide(run_dir: Path, action: str, *, by: str, notes: list[str] = (),
            revision: str = "", request_id: str = "") -> dict:
    run_dir = Path(run_dir)
    if action not in ("approved", "sent_back"):
        raise ValueError("a Person review decision must be approved or sent_back")
    if not str(by or "").strip():
        raise ValueError("a Person review decision needs its decider")
    notes = list(dict.fromkeys(str(n) for n in notes if str(n)))
    if action == "sent_back" and not str(revision or "").strip():
        raise ValueError("Send back needs the revision that answers it")
    if request_id and (old := next((r for r in reversed(
            jsonl.read_jsonl(run_dir / FILE) if (run_dir / FILE).is_file() else [])
            if r.get("request_id") == request_id and r.get("state") != "pending"), None)) is not None:
        return old
    record = {"event": "person_review", "decision_id": "review-" + secrets.token_hex(6),
              "request_id": request_id, "state": action, "by": by.strip(),
              "at": datetime.now(UTC).isoformat(timespec="seconds"), "notes": notes,
              "revision": revision}
    jsonl.append(run_dir / FILE, record)
    annotations.mark(run_dir, notes, "resolved" if action == "approved" else "sent_back",
                     revision=revision)
    return record


def decide(run_dir: Path, action: str, *, by: str, notes: list[str] = (),
           revision: str = "", request_id: str = "") -> dict:
    with _locked(Path(run_dir)):
        return _decide(Path(run_dir), action, by=by, notes=notes, revision=revision,
                       request_id=request_id)


def resolve_parent(parent_run: Path, notes: list[str], revision: str) -> list[dict]:
    return annotations.mark(Path(parent_run), notes, "resolved", revision=revision)


def resolve_revised(run_dir: Path) -> list[dict]:
    parent = lineage.parent(run_dir)
    if parent is None:
        return []
    decision = latest(parent)
    if decision.get("state") != "sent_back":
        return []
    return resolve_parent(parent, list(decision.get("notes") or []), run_dir.name)
