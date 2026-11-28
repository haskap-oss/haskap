# tests/record/test_audit_append.py
# Purpose: Audit and JSONL appends survive a failed tail cut and short writes.
from __future__ import annotations

import os

import pytest

from harness.record import audit as audit_mod
from harness.record import events, jsonl
from harness.record.audit import AuditLog


def test_the_tail_check_is_retried_after_it_fails(tmp_path):
    log = AuditLog(tmp_path, "r1")
    log.record(events.RunOrphaned(pid=1, reason="x"))
    with open(log.path, "ab") as fh:
        fh.write(b'{"event": "tor')
    log.close()
    log2 = AuditLog(tmp_path, "r1")
    real = log2._discard_incomplete_tail

    def denied():
        raise PermissionError("denied")

    log2._discard_incomplete_tail = denied
    with pytest.raises(PermissionError):
        log2.record(events.RunOrphaned(pid=2, reason="y"))
    log2._discard_incomplete_tail = real
    log2.record(events.RunOrphaned(pid=3, reason="z"))
    records = jsonl.read_jsonl(log2.path)
    assert [r.get("pid") for r in records if r.get("event") == "run_orphaned"] == [1, 3]
    assert any(r.get("event") == "incomplete_record_discarded" for r in records)


def test_a_short_write_is_finished(tmp_path, monkeypatch):
    real = os.write

    def short(fd, data):
        return real(fd, bytes(data)[:7])

    monkeypatch.setattr(jsonl.os, "write", short)
    monkeypatch.setattr(audit_mod.os, "write", short)
    log = AuditLog(tmp_path, "r2")
    log.record(events.RunOrphaned(pid=1, reason="x"))
    log.record(events.RunOrphaned(pid=2, reason="y"))
    jsonl.append(tmp_path / "plain.jsonl", {"a": "b" * 50})
    assert [r["pid"] for r in jsonl.read_jsonl(log.path)] == [1, 2]
    assert jsonl.read_jsonl(tmp_path / "plain.jsonl") == [{"a": "b" * 50}]
    log.close()


def test_a_write_that_takes_nothing_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(jsonl.os, "write", lambda fd, data: 0)
    with pytest.raises(OSError):
        jsonl.append(tmp_path / "x.jsonl", {"a": 1})
