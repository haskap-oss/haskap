# tests/record/test_read_steps.py
# Purpose: harness.record.jsonl.read_steps, which a run's pages ask again and again, says of a run's
#   record what reading all of it says, without its files and log lines (adapter_signal): as the record
#   grows, when it is written anew, with a line that is no JSON, and where there is no record to read. One line
#   nested without end takes no other line, no output and no page away.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import random
import sys
import threading

import pytest

from harness.host import estimate, evidence, needs_you
from harness.record import jsonl, library
from harness.ui import host_runs

SIGNAL = {"event": "adapter_signal", "signal": "file", "path": "outputs/é.txt"}


# Returns: What ``read`` gives of ``path``, or the error it raises, by its kind and words.
def _said(read, path):
    try:
        return read(path)
    except (OSError, ValueError, RecursionError) as exc:
        return type(exc).__name__, str(exc)


def _whole(path):
    return [r for r in jsonl.read_jsonl(path) if r.get("event") != "adapter_signal"]


def _same(path):
    got = _said(jsonl.read_steps, path)
    assert got == _said(_whole, path)
    return got


def test_a_growing_record_and_one_written_anew(tmp_path):
    path, rnd = tmp_path / "audit.jsonl", random.Random(7)
    assert _same(path) == []
    rows = [SIGNAL if rnd.random() < 0.8 else {"event": "host_step", "n": i, "t": "a\u2028b 🙂"}
            for i in range(300)]
    data = "".join(json.dumps(r, ensure_ascii=i % 2 == 0) + "\n" for i, r in enumerate(rows)).encode()
    at = 0
    while at < len(data):
        at += rnd.randrange(1, 900)
        path.write_bytes(data[:at]) if rnd.random() < 0.3 else _add(path, data[:at])
        _same(path)
    assert _same(path) == [r for r in rows if r is not SIGNAL]
    path.write_text('{"event": "run_start"}\n')
    assert _same(path) == [{"event": "run_start"}]
    path.unlink()
    assert _same(path) == []


# Writes to ``path`` what of ``data`` is not there yet, at its end.
def _add(path, data):
    with open(path, "ab") as f:
        f.write(data[f.tell():])


# What was given is the caller's own: changing it changes no later answer.
def test_an_answer_is_the_callers_own(tmp_path):
    path = tmp_path / "audit.jsonl"
    jsonl.append(path, {"event": "host_step", "files": ["a"]})
    jsonl.read_steps(path)[0]["files"].append("b")
    assert jsonl.read_steps(path) == [{"event": "host_step", "files": ["a"]}]


@pytest.mark.parametrize("line", [
    b"no json", b"[1]", b'["adapter_signal"]', b'{"event": "adapter_signal"', b"7", b"", b" \t", b"\xff\xfe",
    b'{"event": "adapter_signal", "event": "host_step"}', b'{"event": "adapter_signal", "n": NaN}',
    b'{"event": "host_step", "n": 1e999}', b'{"event": "host_step", "t": "\\ud83d"}', b'{"n": 12345678901234567890123}',
    b'{"event": "adapter_signal", "t": "\\ud83d"}', b'{"event": null}', b'{"event": ["adapter_signal"]}', b"\xef\xbb\xbf{}",
    b'{"event": "adapter_signal", "t": "a\tb"}', b'{"event": "\\u0061dapter_signal"}', b'{"event": "x"}\r',
    b'{"event": "adapter_signal", "n": ' + b"7" * 5000 + b"}", b'{"event": "host_step", "n": ' + b"7" * 5000 + b"}",
    b'{"event": "adapter_signal", "a": ' + b"[" * 300 + b"]" * 300 + b"}", b'{"t": "\xff"}'],
    ids=lambda line: line[:40].decode("ascii", "replace"))
def test_an_odd_line_is_read_or_refused_as_ever(tmp_path, line):
    path = tmp_path / "audit.jsonl"
    path.write_bytes(b'{"event": "run_start"}\n' + line + b'\n{"event": "adapter_signal"}\n')
    first = _same(path)
    _add(path, path.read_bytes() + b'{"event": "run_end"}\n')
    then = _same(path)
    assert then == (first + [{"event": "run_end"}] if isinstance(first, list) else first)


@pytest.mark.skipif(sys.platform == "win32", reason="links and pipes need rights there")
def test_a_link_or_a_pipe_is_no_record(tmp_path):
    real, link, pipe = tmp_path / "real", tmp_path / "audit.jsonl", tmp_path / "pipe"
    real.write_text('{"event": "run_start"}\n')
    link.symlink_to(real)
    os.mkfifo(pipe)
    assert _same(link)[0] == _same(pipe)[0] == "ValueError"


# A program in a jail cannot write a record, but can change its time over and over: a read ends all the same.
def test_a_record_touched_without_end_is_read_and_done(tmp_path):
    path, stop = tmp_path / "audit.jsonl", threading.Event()
    path.write_text('{"event": "adapter_signal", "text": "' + "x" * 200 + '"}\n' + '{"event": "run_start"}\n')

    def touch():
        n = 0
        while not stop.is_set():
            n += 1
            os.utime(path, ns=(n, n))

    toucher, got = threading.Thread(target=touch, daemon=True), []
    reader = threading.Thread(target=lambda: got.extend(jsonl.read_steps(path) for _ in range(200)), daemon=True)
    toucher.start()
    reader.start()
    reader.join(20)
    stop.set()
    toucher.join()
    assert got == [[{"event": "run_start"}]] * 200


# A line nested deeper than any of Haskap's is read, or is one line that cannot be: the rest of the record is there.
@pytest.mark.parametrize("deep", [600, 901, 1500, 200_000])
def test_a_line_nested_without_end_takes_nothing_else_away(tmp_path, deep):
    run, nested = tmp_path / "runs" / "run-1", '"items": ' + "[" * deep + "]" * deep + "}\n"
    (run / "host").mkdir(parents=True)
    (run / "outputs").mkdir()
    (run / "outputs" / "a.md").write_text("a")
    (run / "host" / "run.json").write_text("{}")
    (run / "host" / "workflow.json").write_text('{"nodes": [], "edges": []}')
    done = {"event": "adapter_finished", "state": "s", "outputs": [{"path": "outputs/a.md", "name": "a", "kind": "log"}]}
    audit = run / "audit.jsonl"
    audit.write_text('{"event": "host_step", ' + nested + '{"event": "adapter_finished", ' + nested + json.dumps(done) + "\n")
    (run / "proxy.jsonl").write_text('{"status": 200, "model": "m", ' + nested + '{"status": 200, "model": "m"}\n')
    (run / "risk-checks.jsonl").write_text('{"command": "x", ' + nested + '{"command": "run SKILL.md"}\n')
    got = jsonl.read_tolerant(audit)
    assert [r["event"] for r in got.records][-1] == "adapter_finished"
    assert got.problems == ([] if deep < 2000 else [{"line": n, "why": "is not JSON"} for n in (1, 2)])
    if deep < 2000:
        assert len(jsonl.read(audit).records) == 3
    else:
        with pytest.raises(jsonl.CorruptRecord, match="line 1 is not JSON"):
            jsonl.read(audit)
    assert [r["name"] for r in library.run_outputs(run)] == ["a.md"]
    assert len(library.index([run.parent], tmp_path / "none")) == 1
    assert estimate.usage_of(run)["requests"] >= 1
    assert evidence._guarded(run, {}, ["SKILL.md"])
    assert isinstance(needs_you.reasons(run), list) and isinstance(host_runs.events_of(run), list)


# A look at a run's record that ends half way leaves nothing of it taken: the next one has each row once.
def test_a_look_that_fails_half_way_takes_no_row_twice(tmp_path, monkeypatch):
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / "workflow.json").write_text('{"nodes": [], "edges": []}')
    path = tmp_path / "audit.jsonl"
    for n in range(3):
        jsonl.append(path, {"event": "host_step", "node": "a", "node_type": "check", "outcome": "failed", "detail": f"d{n}"})
    real = json._default_decoder

    class Fails:
        def decode(self, text):
            if "d2" in text:
                raise MemoryError
            return real.decode(text)

    monkeypatch.setattr(json, "_default_decoder", Fails())
    with pytest.raises(MemoryError):
        host_runs.events_of(tmp_path)
    monkeypatch.setattr(json, "_default_decoder", real)
    assert len(host_runs.events_of(tmp_path)) == 3


# A candidate whose folder no file can be in is none.
def test_a_folder_no_file_can_be_in_holds_no_candidate(tmp_path):
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / "candidate.json").write_text('{"folder": "\\ud800"}')
    assert isinstance(needs_you.reasons(tmp_path), list)
