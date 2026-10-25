# tests/loops/test_loop_journal_integrity.py
# Purpose: Checks that the loop journal keeps a record written after a torn line, and that a
#   resume records the take-ups it reads even when an earlier journal line is corrupt, so no
#   finished call or build is lost (which would re-run it and spend the request again).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The torn-line case is exercised through harness.record.jsonl.append (the one JSONL writer)
# and harness.loop.journal (its reader); the corrupt-line case through the engine's
# _record_take_ups, which must read the origin journal as tolerantly as the Journal does.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.loop import engine as le
from harness.loop import journal as jn
from harness.record import jsonl


# Writes a journal whose last line was torn off by a crash (no trailing newline), then appends
# a "finished" record and returns the journal path.
def _torn_then_finished(tmp_path: Path) -> Path:
    p = tmp_path / "loop" / "journal.jsonl"
    p.parent.mkdir(parents=True)
    good = json.dumps({"event": "finished", "op_id": "A", "result": {"output": 1}})
    p.write_text(good + '\n{"event":"started","op_id"')        # torn final write
    jn._append(p, {"event": "finished", "op_id": "B", "result": {"output": 2}})
    return p


# A finished record appended after a torn last line is on its own line and survives the read,
# so the Journal takes it up instead of letting the resume redo it.
def test_a_finished_record_after_a_torn_line_is_not_lost(tmp_path):
    p = _torn_then_finished(tmp_path)
    ids = [r.get("op_id") for r in jn._read(p)]
    assert "B" in ids and "A" in ids
    run_dir = p.parent.parent
    j = jn.Journal(run_dir)
    assert j.take_up("B") == {"output": 2}           # taken up, not re-run

    # Mutation: an append that does not guard the torn line (the pre-fix _append) joins the
    # new record onto the torn line, and it is lost.
    p.write_text(json.dumps({"event": "finished", "op_id": "A", "result": {"output": 1}})
                 + '\n{"event":"started","op_id"')
    with open(p, "a") as fh:
        fh.write(json.dumps({"event": "finished", "op_id": "B"}) + "\n")
    assert "B" not in [r.get("op_id") for r in jn._read(p)]


# Builds a minimal resumed Engine whose origin journal is `text`; returns the ResumeTakeUp
# records its _record_take_ups writes.
def _take_ups_for(tmp_path: Path, text: str) -> list:
    origin = tmp_path / "runs" / "run-a"
    jpath = origin / jn.FILE
    jpath.parent.mkdir(parents=True)
    jpath.write_text(text)
    captured: list = []
    eng = object.__new__(le.Engine)
    eng.origin_dir = origin
    eng.phase = SimpleNamespace(roles={}, blueprint="measured-optimization")
    eng.ticket = SimpleNamespace(id="T1")          # self.tid reads ticket.id
    eng._record = captured.append
    eng._record_take_ups()
    return captured


# A corrupt line earlier in the origin journal does not swallow the take-ups of the finished
# calls after it: each still gets a resume_take_up, although the strict reader would have
# raised on the corrupt line and recorded none.
def test_a_corrupt_journal_line_does_not_drop_later_take_ups(tmp_path):
    started = json.dumps({"event": "started", "op_id": "op1", "kind": "call",
                          "agent": "evaluator", "role": "evaluator",
                          "blueprint": "measured-optimization", "state": "score"})
    finished = json.dumps({"event": "finished", "op_id": "op1",
                           "result": {"output": {"x": 1}, "candidate_id": "cand-a",
                                      "conversation_id": "conv1"}})
    text = started + "\n" + '{"event":"started","op_id"' + "\n" + finished + "\n"

    # The strict reader the engine used before raises on the completed corrupt line, so the
    # broad except swallowed every take-up: the switch to the tolerant reader is load-bearing.
    with pytest.raises(jsonl.CorruptRecord):
        jsonl.parse(text)

    got = _take_ups_for(tmp_path, text)
    assert len(got) == 1
    rec = got[0]
    assert rec.kind == "answer" and "conv1" == rec.conversation_id
    assert "loop journal op1" in rec.earlier
