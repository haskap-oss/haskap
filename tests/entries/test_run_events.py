# tests/entries/test_run_events.py
# Purpose: Proves adapters/_shared/run_events.py: of what an agent wrote of its run, the few events its adapter needs are
#   found as by reading all of it, whatever lines are between them, in little memory, and nothing that a run could leave in
#   the file's place keeps Haskap waiting.
# Used by: pytest.

from __future__ import annotations

import json
import os
import random
import time
import tracemalloc

import pytest

from adapters._shared import own_sessions, run_events


def _all(path) -> list[dict]:
    out = []
    for line in path.read_bytes().decode("utf-8", "replace").split("\n"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        out += [e] if isinstance(e, dict) else []
    return out


@pytest.mark.parametrize("seed", range(40))
def test_the_same_as_by_reading_all_of_it(tmp_path, seed):
    r, path = random.Random(seed), tmp_path / "events.jsonl"
    kinds = ("result", "error", "text", "tool_use")
    lines = [r.choice([
        lambda n=n: json.dumps({"type": r.choice((*kinds, "other", 7, None, ["result"])), "n": n, "text": r.choice(["a\u2028b", "", "\u00e9 ", "5"])},
                           ensure_ascii=r.random() < 0.5, separators=r.choice([(",", ":"), (", ", ": ")])),
        lambda: json.dumps({"no": "result"}), lambda: '"result"', lambda: '{"type": "result"', lambda: "", lambda: "Error: result"])()
        for n in range(r.randrange(60))]
    path.write_bytes(r.choice((b"\n", b"\r\n")).join(x.encode() for x in lines) + r.choice((b"", b"\n", b"\n\xff\xfe\n")))
    every, broken = _all(path), []
    assert list(run_events.each(path)) == every
    seen = run_events.Tally(path, *kinds, breaks="tool_use", piece=lambda e: e.get("text") if e["type"] == "text" else "", broken=broken.append)
    for k in kinds:
        mine = [e for e in every if e.get("type") == k]
        assert (seen.count[k], seen.first(k), seen.last(k)) == (len(mine), *((mine[0], mine[-1]) if mine else ({}, {})))
    words = []
    for e in every:
        if e.get("type") == "tool_use":
            words = []
        elif e.get("type") == "text" and e.get("text"):
            words.append(str(e["text"]))
    assert seen.said == "".join(words).strip()
    assert [x for x in broken if x != "\ufffd\ufffd"] == [x for x in lines if x in ('{"type": "result"', "Error: result")]


# A long run's: 60 MB, of which a few lines are needed.
def test_a_long_run_takes_little_memory(tmp_path):
    path = tmp_path / "events.jsonl"
    row = json.dumps({"type": "stream_event", "text": "word " * 200}) + "\n"
    with open(path, "w") as f:
        for _n in range(60):
            f.write(row * 1000)
            f.write(json.dumps({"type": "tool_use"}) + "\n")
        f.write(json.dumps({"type": "result", "num_turns": 3}) + "\n")
    tracemalloc.start()
    seen = run_events.Tally(path, "result", "tool_use")
    _now, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert seen.last("result")["num_turns"] == 3 and seen.count["tool_use"] == 60 and most < 1 << 20


@pytest.mark.parametrize("odd", ["nothing", "link", "pipe", "folder", "hole", "hole after", "long line", "countless", "deep"])
def test_what_a_run_can_leave_there(tmp_path, monkeypatch, odd):
    path, row = tmp_path / "events.jsonl", b'{"type": "result", "n": 1}\n'
    if odd == "link":
        (tmp_path / "other").write_bytes(row)
        path.symlink_to(tmp_path / "other")
    elif odd == "pipe":
        os.mkfifo(path)
    elif odd == "folder":
        path.mkdir()
    elif odd != "nothing":
        monkeypatch.setattr(own_sessions, "REMEMBERED", 100_000)
        monkeypatch.setattr(own_sessions, "PIECES", 1000)
        with open(path, "wb") as f:
            f.write(row)
            f.write({"long line": b'{"type": "result", "x": "' + b"x" * 350_000 + b'"}\n', "countless": b'{"type": "result", "x": [' + b"1," * 2000 + b"1]}\n",
                     "deep": b'{"type": "result", "x": ' + b"[" * 900_0 + b"]" * 900_0 + b"}\n"}.get(odd, b""))
            if odd == "hole after":
                f.seek(1 << 42)
                f.write(b"\n" + row.replace(b"1", b"2"))
            elif odd == "hole":
                f.truncate(1 << 42)
            else:
                f.write(row.replace(b"1", b"2"))
    seen = run_events.Tally(path, "result")
    assert seen.count["result"] == {"hole": 1, "hole after": 2, "long line": 2, "countless": 2, "deep": 2}.get(odd, 0)
    assert seen.last("result").get("n") == {"hole": 1, "hole after": 2, "long line": 2, "countless": 2, "deep": 2}.get(odd)


# Each event is read once, whatever long lines and holes are between them.
@pytest.mark.parametrize("seed", range(60))
def test_lines_of_any_length(tmp_path, monkeypatch, seed):
    r, path, want = random.Random(seed), tmp_path / "events.jsonl", []
    monkeypatch.setattr(own_sessions, "REMEMBERED", 100_000)
    with open(path, "wb") as f:
        for n in range(r.randrange(1, 30)):
            what = r.choice(("short", "short", "edge", "long", "hole"))
            size = {"short": r.choice((0, 5, 3000, 9000)), "edge": r.randrange(99_930, 100_010), "long": r.randrange(99_990, 420_000), "hole": 0}[what]
            line = json.dumps({"type": "result", "n": n, "x": "y" * size}).encode()
            if what == "hole":
                f.write(b"a" * r.randrange(120_000))
                f.seek(r.randrange(1, 2_000_000), 1)
                line = b"q" * r.randrange(1, 9000)
            elif len(line) <= 100_000:
                want.append(n)
            f.write(line + (b"\n" if n % 7 else b"\r\n" if len(line) < 99_999 else b"\n"))
        if r.random() < 0.3:
            f.write(b'{"type": "result", "n": -1}')
            want.append(-1)
            if r.random() < 0.5:
                f.truncate(f.tell() + 5_000_000)
                want.pop()
    assert [e["n"] for e in run_events.each(path, "result")] == want


# A file of holes alone, with a byte after each: 2 TB, of which 64 MB are on the disk.
def test_many_holes_keep_nobody_waiting(tmp_path):
    path = tmp_path / "events.jsonl"
    with open(path, "wb") as f:
        for n in range(16_000):
            f.seek(n << 27)
            f.write(b"x")
        f.write(b'\n{"type": "result", "n": 1}\n')
    began = time.monotonic()
    assert [e["n"] for e in run_events.each(path, "result")] == [1]
    assert time.monotonic() - began < 20
