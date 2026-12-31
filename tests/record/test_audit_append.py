# tests/record/test_audit_append.py
# Purpose: Audit and JSONL appends survive a failed tail cut and short writes.
from __future__ import annotations

import contextlib

import pytest

from harness.record import audit, events, jsonl


def test_a_write_that_takes_nothing_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(jsonl.os, "write", lambda fd, data: 0)
    with pytest.raises(OSError):
        jsonl.append(tmp_path / "x.jsonl", {"a": 1})


# Events recorded together are in the file at once and wait for the disk once, at the end, however it ends; each other one
# waits by itself.
def test_events_recorded_together_wait_for_the_disk_once(tmp_path, monkeypatch):
    waits, real = [], audit.os.fsync
    monkeypatch.setattr(audit.os, "fsync", lambda fd: (waits.append(fd), real(fd)))
    log, other = audit.AuditLog(tmp_path, "r-1"), audit.AuditLog(tmp_path, "r-2")

    def write(to, n):
        for i in range(n):
            to.record(events.AdapterSignal(ticket_id="r", state="solve", entry_id="x", signal="log", text=str(i)))

    with contextlib.suppress(KeyError), audit.together():
        write(log, 300)
        with audit.together():
            write(other, 5)
        assert len(log.entries()) == 300 and waits == []
        raise KeyError
    assert len(waits) == 2
    with audit.together():
        write(log, 3)
        log.close()
        assert len(waits) == 3
    assert len(waits) == 3
    write(log, 2)
    assert len(waits) == 5 and len(log.entries()) == 305
