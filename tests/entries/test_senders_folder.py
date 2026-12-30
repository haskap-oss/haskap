# tests/entries/test_senders_folder.py
# Purpose: Checks that a run cannot lead what a sender writes on this computer (harness.entries
#   .senders: its record, its requests) out of the run: the folder senders keep it in is one the
#   run's jail may read and not change, with a link planted where Docling's sender keeps its record.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where Docling, Codex or the sandbox is
#   missing.

from __future__ import annotations

import pytest

from harness.entries import accounts
from tests.support import pack_run


@pytest.mark.skipif(not pack_run.ready("docling"), reason="Docling, Codex or the sandbox is missing")
def test_jailed_a_run_cannot_lead_what_a_sender_writes_elsewhere(tmp_path, monkeypatch):
    own = tmp_path / "persons-own.txt"
    own.write_text("theirs\n", encoding="utf-8")
    folder = tmp_path / "scratch" / "senders"
    # (No server connected: its sender says so, and keeps that it did.)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    said, _ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, "docling", "agent", [
        f"mkdir -p {folder}; ln -s {own} {folder}/docling-serve.jsonl; echo linked $?",
        f"mv {folder} {folder}-away; ln -s {tmp_path}/ws {folder}; ls -ld {folder}",
        "docling convert-remote notes.md --to md --output made; echo exit $?"],
        files={"notes.md": "# Notes\n"}, wait_ms=60_000)
    assert own.read_text(encoding="utf-8") == "theirs\n", (said, outcome)
    assert "linked 1" in said[0] and "exit 1" in said[2], said
    assert not folder.is_symlink() and (folder / "docling-serve.jsonl").is_file(), said
    assert not (tmp_path / "ws" / "docling-serve.jsonl").exists(), said
