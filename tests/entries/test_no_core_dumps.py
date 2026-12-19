# tests/entries/test_no_core_dumps.py
# Purpose: No process Haskap starts for a catalog entry can write a core dump (one would
#   hold the process's memory, tokens included): the jail the broker starts here, the jail
#   and the agent on a machine, the in-jail forwarders, the X server's jail, each with
#   its core size limit 0, soft and hard. And the machine's agent ends a run cleanly:
#   it used to abort at the interpreter's shutdown (its control thread still reading
#   standard input), and every such abort wrote a core dump.
# Used by: pytest (scripts/run_tests.py collects it). The jailed cases are skipped where
#   bubblewrap cannot start a sandbox here.

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import remote, remote_agent
from harness.runtime import display, no_core
from tests.entries.test_remote_entry import _run, _world
from tests.entries.test_run_entry import ECHO, _bwrap_works

ROOT = Path(__file__).resolve().parents[2]
NOTHING = "0 0"

# The core size limit and the processes it is set for (the Linux jail, its forwarders, the
# machine's agent) are Linux's: read from /proc/self/limits, set with RLIMIT_CORE.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a core dump's size limit (RLIMIT_CORE, read from "
                                       "/proc/self/limits) is Linux's, as are the jail, "
                                       "forwarders and machine agent it is set for")

# The entry writes its own core size limit, soft and hard (the forwarder it was started by
# became it, so this is the forwarder's too).
LIMITS = ECHO + r'''
line = [x for x in open("/proc/self/limits") if x.startswith("Max core file size")][0]
open(os.path.join(os.environ["OUT"], "core.txt"), "w").write(" ".join(line.split()[4:6]))
'''


# The soft and hard core size limits in a /proc/PID/limits text, as "SOFT HARD".
def _core(limits: str) -> str:
    line = next(x for x in limits.splitlines() if x.startswith("Max core file size"))
    return " ".join(line.split()[4:6])


def test_a_child_started_with_it_has_no_core_dumps_and_cannot_raise_the_limit():
    code = ("import resource\n"
            "print(open('/proc/self/limits').read())\n"
            "try:\n"
            "    resource.setrlimit(resource.RLIMIT_CORE, (1 << 20, 1 << 20))\n"
            "    print('RAISED')\n"
            "except (ValueError, OSError):\n"
            "    print('KEPT')\n")
    out = subprocess.run([sys.executable, "-I", "-c", code], preexec_fn=no_core.off,
                         capture_output=True, text=True, check=True).stdout
    assert _core(out) == NOTHING
    assert out.strip().endswith("KEPT")


@pytest.mark.parametrize("forwarder", [
    ROOT / "harness" / "subscription" / "claude_forward.py",
    ROOT / "harness" / "runtime" / "netjail_forward.py",
])
def test_each_forwarder_and_the_command_it_becomes_has_no_core_dumps(tmp_path, forwarder):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ports = [str(port)] if forwarder.name == "claude_forward.py" else [str(port)] * 3
    sock = tmp_path / "s.sock"
    out, err = tmp_path / "out.txt", tmp_path / "err.txt"
    try:
        with out.open("w") as o, err.open("w") as e:
            code = subprocess.run(
                ["/usr/bin/python3", "-I", str(forwarder), *ports, str(sock), "--",
                 "/bin/cat", "/proc/self/limits"],
                stdin=subprocess.DEVNULL, stdout=o, stderr=e, timeout=30, check=False).returncode
    finally:
        # The forwarder it forked serves until it is killed.
        subprocess.run(["pkill", "-f", str(sock)], check=False)
    assert code == 0, err.read_text(encoding="utf-8")
    assert _core(out.read_text(encoding="utf-8")) == NOTHING


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_the_brokers_jail_here_has_no_core_dumps(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=LIMITS)
    try:
        outcome = _run(w, machine="")
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert (w["run"] / "out" / "core.txt").read_text(encoding="utf-8") == NOTHING


@pytest.fixture(autouse=True)
def _a_machine_passed(monkeypatch):
    # The support matrix's "machine" cell: one machine passed its test.
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")


# A transport here that keeps each session, to see how the agent there ended.
class _Kept(remote.LocalTransport):

    def __init__(self) -> None:
        super().__init__()
        self.sessions: list[subprocess.Popen] = []

    def session(self, command, forwards):
        proc = super().session(command, forwards)
        self.sessions.append(proc)
        return proc


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_the_jail_and_the_agent_on_a_saved_machine_have_no_core_dumps(tmp_path, monkeypatch):
    t = _Kept()
    w, close = _world(tmp_path, monkeypatch, script=LIMITS, transport=t)
    try:
        outcome = _run(w)
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert (w["run"] / "out" / "core.txt").read_text(encoding="utf-8") == NOTHING
    # The agent there ended its run with exit 0, not an abort at shutdown.
    assert t.sessions
    for s in t.sessions:
        assert s.wait(timeout=30) == 0, s.returncode


def test_the_agent_sets_the_limit_on_itself(tmp_path):
    # Its own commands, as home runs them: here "clean" of a folder that is not there.
    probe = (f"ns = {{'__name__': 'remote_agent'}}\n"
             f"exec(open({remote_agent.__file__!r}).read(), ns)\n"
             f"ns['main'](['clean', {str(tmp_path / 'gone')!r}])\n"
             "print(open('/proc/self/limits').read())\n")
    out = subprocess.run(["/usr/bin/python3", "-I", "-c", probe],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    assert _core(out) == NOTHING


@pytest.mark.skipif(not _bwrap_works() or display.server() is None,
                    reason="no Xvfb or bubblewrap here")
def test_the_x_servers_jail_has_no_core_dumps(tmp_path):
    d = display.Display(display.server(), parent=tmp_path).start()
    try:
        limits = Path(f"/proc/{d.proc.pid}/limits").read_text(encoding="utf-8")
    finally:
        d.close()
    assert _core(limits) == NOTHING
