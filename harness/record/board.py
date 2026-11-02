# harness/record/board.py
# Purpose: The run-scoped shared board: attributed typed posts with idempotent append and lineage reads.
# Used by: harness.agents.board_tool, harness.ui.server, and activity/run-board views.

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

from harness.record import artifacts, jsonl, lineage

FILE = "board.jsonl"
KINDS = frozenset({"data", "figure", "note", "decision"})
ATTACHMENT_KINDS = {"data": "data", "figure": "figure", "note": "document", "decision": "document"}


@contextlib.contextmanager
def _locked(run_dir: Path):
    run_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(run_dir / ".board.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def post(run_dir: Path, *, author: str, step: str, kind: str, text: str, data=None,
         attachment: dict | None = None, request_id: str = "") -> dict:
    run_dir = Path(run_dir)
    if not author.strip() or not step.strip():
        raise ValueError("a board post needs its author agent and step")
    if kind not in KINDS:
        raise ValueError("a board post must be data, figure, note or decision")
    text = str(text or "").strip()
    if not text and data is None and not attachment:
        raise ValueError("a board post needs text, data or an attachment")
    with _locked(run_dir):
        rows = jsonl.read_jsonl(run_dir / FILE) if (run_dir / FILE).is_file() else []
        if request_id and (old := next((r for r in rows if r.get("request_id") == request_id), None)):
            return old
        artifact = None
        if attachment:
            name = str(attachment.get("name") or "").strip()
            store = str(attachment.get("store") or "").strip()
            if not name or not store:
                raise ValueError("a board attachment needs its recorded name and store")
            artifact = artifacts.record(run_dir, name=name, kind=ATTACHMENT_KINDS[kind], step=step,
                                        store=store, agent=author,
                                        sha256=str(attachment.get("sha256") or ""),
                                        commit=str(attachment.get("commit") or ""),
                                        tree=str(attachment.get("tree") or ""),
                                        source_artifact=str(attachment.get("from") or ""),
                                        source_version=attachment.get("source_version"))
        record = {"event": "board_post", "id": "post-" + secrets.token_hex(8),
                  "request_id": request_id, "at": datetime.now(UTC).isoformat(timespec="seconds"),
                  "author": author.strip(), "step": step.strip(), "kind": kind, "text": text,
                  "data": data, "artifact": artifact["id"] if artifact else "",
                  "run_id": run_dir.name}
        jsonl.append(run_dir / FILE, record)
        return record


def listing(run_dir: Path, *, inherited: bool = True) -> list[dict]:
    rows = []
    directories = lineage.dirs(Path(run_dir)) if inherited else [Path(run_dir)]
    for directory in reversed(directories):
        if (directory / FILE).is_file():
            rows.extend(r for r in jsonl.read_jsonl(directory / FILE)
                        if r.get("event") == "board_post")
    return rows
