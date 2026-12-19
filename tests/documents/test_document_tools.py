# tests/documents/test_document_tools.py
# Purpose: Checks the Documents driver's confinement (harness.documents.confined): a request runs
#   with the agent's read scope, so a file in a hidden place cannot be opened.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sqlite3

import pytest

from harness.runtime import confine

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")


# Inside the confined driver the agent's read scope holds whatever path it is handed: a
# database in a hidden place (another agent's copy, Haskap's data) cannot be opened.
@needs_landlock
def test_the_driver_cannot_read_a_hidden_place(tmp_path, monkeypatch):
    from harness.documents import confined
    from harness.runtime import confined_driver

    ws = tmp_path / "ws"
    ws.mkdir()
    hidden = tmp_path / "other-agent"
    hidden.mkdir()
    with sqlite3.connect(hidden / "theirs.db") as c:
        c.execute("CREATE TABLE t (secret TEXT)")
        c.execute("INSERT INTO t VALUES ('their words')")
    c.close()
    (hidden / "theirs.csv").write_text("secret\ntheir words\n", encoding="utf-8")
    scope = confined_driver.scope
    monkeypatch.setattr(confined_driver, "scope", lambda: [*scope(), str(hidden)])
    for src in ({"path": str(hidden / "theirs.db"), "type": "sqlite"},
                {"path": str(hidden / "theirs.csv"), "type": "csv"}):
        got = confined.request({"op": "query", "sql": "SELECT * FROM theirs", "sources": [src]},
                               cwd=ws)
        assert not got["ok"] and "their words" not in json.dumps(got), got
