# tests/entries/test_opencode_first.py
# Purpose: OpenCode's database is made by one OpenCode at a time (adapters/_shared/injail/opencode_first.py): two that
#   start at the same moment on a new data folder both come to their work.
# Used by: pytest (scripts/run_tests.py collects it). The last one is skipped where bubblewrap cannot start a sandbox
#   here or OpenCode is not installed.

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from adapters._shared.injail import opencode_first
from tests.entries.test_opencode_own_runs import RUN, _home, _repo, jailed  # noqa: F401
from tests.support import agent_runs

posix = pytest.mark.skipif(sys.platform == "win32", reason="a program in sh")


# A program in OpenCode's place: says what it was started with, and makes its database slowly.
@pytest.fixture
def one(tmp_path):
    def write(makes: str = 'sleep 0.5; : > "$XDG_DATA_HOME/opencode/opencode.db"') -> None:
        (tmp_path / "program").write_text(f'#!/bin/sh\necho "$* [$OPENCODE_CONFIG_DIR$BUN_X] $(ls -A "$HOME")" >> {tmp_path}/said\n{makes}\n')
        (tmp_path / "program").chmod(0o755)

    def start() -> subprocess.Popen:
        env = {"PATH": os.environ["PATH"], "XDG_DATA_HOME": str(tmp_path / "data"), "HOME": str(tmp_path),
               "OPENCODE_CONFIG_DIR": "of the run", "BUN_X": "of the run", "TMPDIR": str(tmp_path)}
        return subprocess.Popen([sys.executable, "-I", opencode_first.__file__, str(tmp_path / "program")], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def said() -> list[str]:
        return (tmp_path / "said").read_text().splitlines()

    write()
    one.write, one.start, one.said, one.db = write, start, said, tmp_path / "data/opencode/opencode.db"
    return one


def _over(*started: subprocess.Popen) -> None:
    for p in started:
        assert (p.communicate(timeout=30)[0], p.returncode) == (b"", 0)


@posix
def test_it_is_made_once_of_several_at_once(one):
    _over(*(one.start() for _ in range(4)))
    assert one.said() == ["session list --standalone [] "]
    # (Another OpenCode may change its tables, and another database may not have them.)
    one.write()
    _over(one.start(), one.start())
    assert len(one.said()) == 2
    one.db.rename(one.db.with_suffix(".old"))
    _over(one.start(), one.start())
    assert len(one.said()) == 3


@posix
def test_what_goes_wrong_is_left_to_opencode(one, monkeypatch):
    one.write("echo no; exit 3")
    _over(one.start())
    _over(one.start())
    assert len(one.said()) == 2
    Path(one.db.parent, opencode_first.NOTE).unlink()
    os.mkfifo(one.db.parent / opencode_first.NOTE)
    _over(one.start())


@jailed
def test_two_first_runs_of_a_project_at_once(tmp_path):
    for name in ("one", "two"):
        _repo(tmp_path / name / "ws")
    stand = agent_runs.Stand([], done="DONE")
    with ThreadPoolExecutor(2) as both:
        ends = [both.submit(agent_runs.run, "opencode", "change", tmp_path / name, "WORDS\n", stand, **RUN)
                for name in ("one", "two")]
    assert [end.result()[0].status for end in ends] == ["completed"] * 2, [end.result()[0] for end in ends]
