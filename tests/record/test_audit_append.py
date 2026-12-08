# tests/record/test_audit_append.py
# Purpose: Audit and JSONL appends survive a failed tail cut and short writes.
from __future__ import annotations

import pytest

from harness.record import jsonl


def test_a_write_that_takes_nothing_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(jsonl.os, "write", lambda fd, data: 0)
    with pytest.raises(OSError):
        jsonl.append(tmp_path / "x.jsonl", {"a": 1})
