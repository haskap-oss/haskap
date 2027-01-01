# tests/host/test_run_files.py
# Purpose: Checks that looking at a run needs no LangGraph: loading it takes most of a second and tens of megabytes on a
#   weak computer, and only running a workflow uses it; that what is held of a run is never older than its files; and that
#   nothing waits for a named pipe that is in a file's place.
# Used by: pytest (scripts/run_tests.py collects it).

import json
import os
import subprocess
import sys
import time

import pytest

from harness.host import run_files, runs


def test_describing_a_run_loads_no_langgraph(tmp_path):
    host = tmp_path / "host-1" / "host"
    host.mkdir(parents=True)
    (host / "run.json").write_text(json.dumps({"goal": "Mend it"}), encoding="utf-8")
    (host / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    code = ("import sys\nfrom pathlib import Path\nfrom harness.host import runs\n"
            "got = runs.describe(Path(sys.argv[1]))\n"
            "print(got['state'], got['goal'], [m for m in ('langgraph', 'langchain_core') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code, str(host.parent)], capture_output=True, text=True, timeout=60,
                         check=False)
    assert out.stdout.strip() == "ended Mend it []", out.stderr


def test_a_run_is_listed_as_its_files_are_now_however_they_were_written(tmp_path):
    host = tmp_path / "host-1" / "host"
    host.mkdir(parents=True)
    status = host / "status.json"
    (host / "run.json").write_text('{"goal": "Mend it", "started": "2026-12-01T10:00:00+00:00"}', encoding="utf-8")
    # Text of one length each time, written over the last and put in its place, at once and a while after.
    for wait in (0, 0.1):
        for said, state in (("ended ", "interrupted"), ("paused", "paused"), ("ended", "ended"), ("waitin", "interrupted")):
            for put in (status, host / "new"):
                put.write_text(json.dumps({"status": said, "reason": ""}).ljust(40), encoding="utf-8")
                put.replace(status)
                time.sleep(wait)
                assert [r["state"] for r in runs.list_runs(tmp_path)] == [state]
                assert runs.describe(host.parent)["status"]["status"] == said
    status.unlink()
    assert runs.describe(host.parent)["status"] == {}
    (host / "run.json").unlink()
    assert runs.describe(host.parent) is None and runs.list_runs(tmp_path) == []


# The project is looked at before and after each step: what was read before is not read again, and no change is missed.
def test_a_change_shows_whatever_the_size_and_times_of_the_file(tmp_path):
    ws, out = tmp_path / "ws", tmp_path / "out"
    (ws / "sub").mkdir(parents=True)
    for name in ("a", "b", "c", "sub/d"):
        (ws / name).write_text(f"{name:>9}")
    run_files.mark(ws)
    time.sleep(2.1)                             # (Written a while ago: from now on by their size and times.)
    then = (ws / "a").stat()

    def same_times(path):
        os.utime(path, ns=(then.st_atime_ns, then.st_mtime_ns))

    def over():
        (ws / "a").write_text("x" * 9)
        same_times(ws / "a")

    def replaced():
        out.write_text("y" * 9)
        same_times(out)
        out.replace(ws / "a")

    def exchanged():
        (ws / "b").replace(out)
        (ws / "c").replace(ws / "b")
        out.replace(ws / "c")

    changes = [(over, True), (replaced, True), (exchanged, True), (lambda: (ws / "a").chmod(0o600), False),
               (lambda: (ws / "a").touch(), False), (lambda: (ws / "sub").rename(ws / "sup"), True),
               (lambda: (ws / "c").unlink(), True), (lambda: (ws / "new").write_text(""), True)]
    for change, shows in changes:
        was, whole = run_files.mark(ws), run_files.snapshot(ws)
        change()
        assert (run_files.mark(ws) != was) == (run_files.snapshot(ws) != whole) == shows
        assert run_files.mark(ws) == run_files.mark(ws)


def _read() -> int:
    with open("/proc/self/io", encoding="ascii") as f:
        return int(next(line for line in f if line.startswith("rchar")).split()[1])


# A run begins on a copy made a moment ago. On this computer's own disk its files are read once all the same.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux says whose clock a disk's times are")
def test_a_copy_made_a_moment_ago_is_read_once(tmp_path):
    (tmp_path / "big").write_bytes(os.urandom(4_000_000))
    time.sleep(0.2)
    run_files.mark(tmp_path)
    before = _read()
    run_files.mark(tmp_path)
    assert _read() - before < 1_000_000


# Written again at once, at the same length and with its old time put back: each time the change shows.
def test_a_change_right_after_a_look_shows(tmp_path):
    f, was = tmp_path / "a", None
    f.write_text("0" * 6)
    then = f.stat().st_mtime_ns
    for i in range(400):
        f.write_text(f"{i:06}")
        os.utime(f, ns=(then, then))
        now = run_files.mark(tmp_path)
        assert now != was, i
        assert i % 20 or run_files.mark(tmp_path) == now
        was = now


# ``code`` run in a program of its own, on folder ``at``, which a named pipe it waits for would hold for ever.
# Returns: What it printed.
def _asked(code: str, at) -> str:
    got = subprocess.run([sys.executable, "-c", "import json, sys\nfrom pathlib import Path\nat = Path(sys.argv[1])\n" + code,
                          str(at)], capture_output=True, text=True, timeout=60, check=False)
    assert got.returncode == 0, got.stderr
    return got.stdout.strip()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes among the files here")
@pytest.mark.parametrize("name", ["run.json", "status.json", "live.json", "workflow.json", "ledger.json", "applied.json"])
def test_a_named_pipe_in_a_runs_folder_holds_no_list_up(tmp_path, name):
    host = tmp_path / "host-1" / "host"
    host.mkdir(parents=True)
    for n, doc in (("run.json", {"goal": "Mend it"}), ("status.json", {"status": "ended"}), ("workflow.json", {"nodes": []})):
        (host / n).write_text(json.dumps(doc), encoding="utf-8")
    (host / name).unlink(missing_ok=True)
    os.mkfifo(host / name)
    said = _asked("from harness.host import needs_you, run_files, runs\n"
                  "needs_you.card(at / 'host-1')\n"
                  f"print(len(runs.list_runs(at)), run_files.read_json(at / 'host-1/host/{name}'))", tmp_path)
    # (A run whose run.json cannot be read is listed by its workflow alone.)
    assert said == "1 None"


# What a step's agent writes in its jail: the record of its own tool calls.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes among the files here")
def test_a_named_pipe_in_place_of_an_agents_record_holds_no_run_up(tmp_path):
    os.mkfifo(tmp_path / "claude-stream.jsonl")
    assert _asked("from harness.host import evidence\n"
                  "print(evidence.tool_calls(at / 'claude-stream.jsonl', ['skill']))", tmp_path) == "(0, False, False)"
