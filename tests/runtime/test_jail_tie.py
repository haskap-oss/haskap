# tests/runtime/test_jail_tie.py
# Purpose: Checks that no jail outlives the process that started it (harness/runtime/jail_tie.py), at whatever moment
#   that process is killed, or the jail alone is, and that a jail's program is started as it was before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import jail, jail_tie

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("bwrap"),
                                reason="a Linux jail is needed")

# Starts a jail in a process of its own and ends that process ``DELAYS`` seconds after, once for each: what stands for
# Haskap, killed. (A fork for each: to import Haskap takes far longer than a jail does.)
KILLED = """
import os, signal, subprocess, sys, time
from pathlib import Path
from harness.runtime import jail, sandbox
mark, folder, *delays = sys.argv[1:]
layout = jail.JailSpec(chdir=Path("/"), mounts=(jail.rw(folder),))
for delay in delays:
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        os.setsid()
        run = ["/usr/bin/sleep", mark]
        argv = jail.argv(layout, run, missing=RuntimeError()) if not folder.endswith("s") else sandbox.bwrap_argv(
            run, sandbox.Binds(), private_tmp=Path(folder), cwd=Path("/"))
        os.write(w, b"go")
        subprocess.Popen(argv, stderr=subprocess.DEVNULL, start_new_session=True).wait()
        os._exit(0)
    os.read(r, 2)
    time.sleep(float(delay))
    os.kill(pid, signal.SIGKILL)
    time.sleep(0.02)    # (As one whose own parent is busy.)
    os.waitpid(pid, 0)
    os.close(r)
    os.close(w)
"""


# Returns: The numbers of the processes started with ``word`` among their arguments.
def _with(word: str) -> list[int]:
    out = []
    for at in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if word.encode() in at.read_bytes().split(b"\0"):
                out.append(int(at.parent.name))
        except OSError:
            continue
    return out


# Killed at any moment of a jail's start, or later, the process that started it leaves nothing of the jail behind.
@pytest.mark.parametrize("kind", ["jail", "sandboxes"])
def test_nothing_of_a_jail_outlives_what_started_it(tmp_path, kind):
    folder = tmp_path / kind
    folder.mkdir()
    # (A length of sleep no other process has.)
    mark = f"300.{os.getpid()}{time.time_ns() % 10**6:06}"
    delays = [n * 0.0005 for n in range(40)] + [0.1]
    try:
        done = subprocess.run([sys.executable, "-c", KILLED, mark, str(folder), *map(str, delays)], cwd=ROOT,
                              env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=120, check=False)
        assert done.returncode == 0
        until = time.monotonic() + 10
        while (left := _with(mark)) and time.monotonic() < until:
            time.sleep(0.05)
        assert not left
    finally:
        for pid in _with(mark):
            os.kill(pid, signal.SIGKILL)


# Stopped at any moment of its start, with Haskap still there, a jail's program does not go on.
@pytest.mark.parametrize("kind", ["jail", "sandboxes"])
def test_no_program_outlives_a_stop_of_its_jail(tmp_path, kind):
    from harness.runtime import sandbox

    mark = f"300.{os.getpid()}{time.time_ns() % 10**6:06}"
    run = ["/usr/bin/sleep", mark]
    argv = (jail.argv(jail.JailSpec(chdir=Path("/"), mounts=(jail.rw(tmp_path),)), run, missing=RuntimeError()) if kind == "jail"
            else sandbox.bwrap_argv(run, sandbox.Binds(), private_tmp=tmp_path, cwd=Path("/")))

    # (Not bubblewrap's inner half that was never told to begin: jail_tie's header. It has started nothing.)
    def going() -> list[int]:
        found = []
        for pid in _with(mark):
            try:
                found += [pid] * (Path(f"/proc/{pid}/comm").read_text() != "bwrap\n")
            except OSError:
                continue
        return found

    try:
        for n in range(300):
            with subprocess.Popen(argv, stderr=subprocess.DEVNULL) as p:
                until = time.perf_counter() + n * 0.00002
                while time.perf_counter() < until:
                    pass
                p.kill()
        until = time.monotonic() + 10
        while (left := going()) and time.monotonic() < until:
            time.sleep(0.05)
        assert not left
    finally:
        for pid in _with(mark):
            # (What was in the same jail may be gone with the one before.)
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


# The program is started with the arguments, input, folder and answer it had without it, and as the same process.
def test_the_program_is_started_as_it_is_given(tmp_path):
    say = ["/usr/bin/python3", "-I", "-c",
           "import os, sys; print(sys.argv[1:], os.getcwd(), os.getppid(), sys.stdin.read(), flush=True); sys.exit(7)"]
    words = ["a b", "", "$HOME", "-x", "it's \"so\"\n", "--"]
    argv = jail.argv(jail.JailSpec(chdir=tmp_path, mounts=(jail.rw(tmp_path),)), [*say, *words], missing=RuntimeError())
    got = subprocess.run(argv, input="given", capture_output=True, text=True, timeout=60, check=False)
    assert (got.returncode, got.stdout, got.stderr) == (7, f"{words} {tmp_path} 1 given\n", "")


# Where the starting process is gone by the time it is looked for, the program is not started at all; also while its own
# parent has not taken note of it yet.
@pytest.mark.parametrize("noted", [True, False])
def test_a_program_is_not_started_once_haskap_is_gone(tmp_path, noted):
    gone = subprocess.Popen(["sleep", "60"])
    argv = jail.argv(jail.JailSpec(chdir=tmp_path, mounts=(jail.rw(tmp_path),)),
                     ["/usr/bin/touch", str(tmp_path / "started")], missing=RuntimeError())
    ours = jail_tie.bind()[1]
    argv = [a.replace(ours, f"/proc/{gone.pid}/statm") for a in argv]
    held = tmp_path / "held"
    os.mkfifo(held)
    # (Held up once everything is mounted, and let go when that process is no more.)
    at = argv.index("--") + 1
    argv[at:at] = ["/bin/sh", "-c", 'read -r _ <"$0"; exec "$@"', str(held)]
    with subprocess.Popen(argv) as going:
        with open(held, "w") as go:
            gone.kill()
            if noted:
                gone.wait()
            else:
                os.waitid(os.P_PID, gone.pid, os.WEXITED | os.WNOWAIT)
            go.write("\n")
        assert going.wait(60) == 125
    gone.wait()
    assert not (tmp_path / "started").exists()
