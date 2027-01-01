# tests/host/test_read_ahead.py
# Purpose: Checks that the files a run needs are asked of the disk before they are loaded (harness.host.read_ahead): the
#   process runs are forked from keeps which it loaded, only files of Haskap's own and its Python's are ever asked for,
#   and a list that is missing, damaged, old or another's asks for nothing and stops nothing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from harness import paths
from harness.host import forker, read_ahead
from harness.runtime.run_env import subprocess_env

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="runs are forked on Linux alone")


# A folder that stands for Haskap's own code. Returns: it, and the list's place.
@pytest.fixture
def own(tmp_path, monkeypatch):
    code = tmp_path / "code"
    code.mkdir()
    monkeypatch.setattr(read_ahead, "_roots", lambda: [str(code)])
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    (tmp_path / "state").mkdir()
    return code, tmp_path / "state" / read_ahead.LIST


def _keep(place: Path, *rows) -> None:
    place.unlink(missing_ok=True)
    place.write_text(json.dumps([[str(path), size, parts] for path, size, parts in rows]))
    place.chmod(0o600)


def test_what_was_loaded_is_kept_once_and_asked_for():
    place = paths.state_dir() / read_ahead.LIST
    place.unlink(missing_ok=True)
    assert read_ahead.ask() == 0
    assert read_ahead.keep() and not read_ahead.keep()
    rows = {path: (size, parts) for path, size, parts in json.loads(place.read_text())}
    assert place.stat().st_mode & 0o777 == 0o600
    roots = tuple(f"{root}/" for root in read_ahead._roots())
    assert rows and all(path.startswith(roots) for path in rows)
    # (The compiled files whole, a library only where it was used.)
    assert rows[read_ahead.__spec__.cached] == (0, [])
    [library] = [path for path in rows if "haskap_native" in path]
    size, parts = rows[library]
    assert size == os.path.getsize(library) and 0 < sum(long for _, long in parts) < size
    there = sum(os.path.isfile(path) for path in rows)
    assert read_ahead.ask() == there > 100
    assert len(os.listdir("/proc/self/task")) == len(sys._current_frames())


def test_only_haskap_s_own_files_are_asked_for(own, tmp_path):
    code, place = own
    for path in (code / "a.pyc", tmp_path / "other"):
        path.write_bytes(b"x" * 9000)
    (code / "link").symlink_to(tmp_path / "other")
    (code / "folder").mkdir()
    os.mkfifo(code / "pipe")
    good = (code / "a.pyc", 0, [])
    _keep(place, good)
    assert read_ahead.ask() == 1
    _keep(place, (tmp_path / "other", 0, []), (f"{code}/../other", 0, []), (f"{code}-more/a", 0, []), ("a.pyc", 0, []),
          (code / "link", 0, []), (code / "folder", 0, []), (code / "pipe", 0, []), (code / "gone", 0, []))
    assert read_ahead.ask() == 0


def test_a_list_that_cannot_be_used_asks_for_nothing(own, tmp_path):
    code, place = own
    (code / "lib.so").write_bytes(b"x" * 9000)
    for text in ("", "{", "{}", "[1]", '[["a"]]', '[[1, 2, []]]', '[["/a", -1, []]]', "\0", "[" * 100000):
        place.write_text(text)
        assert read_ahead.ask() == 0, text[:20]
    # A library that is another one now: its parts are not where they were.
    _keep(place, (code / "lib.so", 9000, [[0, 4096], [2**63, 2**63]]))
    assert read_ahead.ask() == 1
    _keep(place, (code / "lib.so", 8000, [[0, 4096]]))
    assert read_ahead.ask() == 0
    # One that others may write, and a link.
    _keep(place, (code / "lib.so", 9000, []))
    place.chmod(0o666)
    assert read_ahead.ask() == 0
    place.chmod(0o600)
    place.rename(tmp_path / "elsewhere")
    place.symlink_to(tmp_path / "elsewhere")
    assert read_ahead.ask() == 0


def test_a_list_that_cannot_be_kept_stops_nothing(monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "file" / "state")
    assert read_ahead.keep() is False and read_ahead.ask() == 0


# The process runs are forked from keeps the list, and runs start with and without one.
def test_the_process_runs_are_forked_from_keeps_it(tmp_path):
    kept = paths.state_dir() / read_ahead.LIST
    kept.unlink(missing_ok=True)
    try:
        for _ in range(2):           # (without a list, then with it)
            forker._drop()
            with open(tmp_path / "out", "w") as out:
                run = forker.spawn([*forker.command("harness.cli", Path.cwd()), "host", "status", "nope"],
                                   cwd=str(Path.cwd()), env=subprocess_env(), out=out.fileno())
            assert run is not None and run.wait(30) == 2
            assert (tmp_path / "out").read_text() == "no host run nope\n"
            assert any("langgraph" in row[0] for row in json.loads(kept.read_text()))
    finally:
        forker._drop()
