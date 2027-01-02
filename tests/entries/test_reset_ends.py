# tests/entries/test_reset_ends.py
# Purpose: What runs for the other side of a connection is ended when that side goes without having read all it was sent, as
#   a program that is killed does: the connection is reset then, and a read of it an error, not an end.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.entries import agent_jails, broker
from harness.entries.contract import AgentJail
from harness.runtime import served, winsock_unix
from tests.entries.test_remote_entry import _a_machine_passed, _world  # noqa: F401 - its fixture

linux = pytest.mark.skipif(sys.platform != "linux", reason="the sandbox of these is Linux's")
# Writes a file again and again until it is ended, and says much.
BEATS = '''#!/usr/bin/python3 -I
import os, sys, time
for n in range(1200):
    print("x" * 1000, flush=True) if n < 40 else None
    open(os.path.join(os.getcwd(), "beat"), "w").write(str(n))
    time.sleep(0.05)
'''


# Returns: The files at which a program beats below ``tops``, once there is one.
def _beats(*tops: Path) -> list[Path]:
    until = time.monotonic() + 60
    while time.monotonic() < until:
        if found := [p for top in tops for p in top.rglob("beat")]:
            return found
        time.sleep(0.05)
    raise AssertionError("it did not start")


# Checks that the program that writes ``beats`` ends.
def _ends(beats: list[Path]) -> None:
    def now() -> list[int]:
        out = []
        for p in beats:
            try:
                out.append(p.stat().st_mtime_ns)
            except OSError:
                out.append(0)
        return out

    until = time.monotonic() + 25
    while time.monotonic() < until:
        was = now()
        time.sleep(1)
        if now() == was:
            return
    raise AssertionError("it goes on")


def test_a_reset_is_the_end_of_the_lines():
    here, other = socket.socketpair()
    with here, here.makefile("rb") as f:
        here.sendall(b"never read")
        other.sendall(b"one\ntwo\nthr")
        other.close()
        with pytest.raises(ConnectionResetError):
            f.read()
    here, other = socket.socketpair()
    with here, here.makefile("rb", buffering=0) as f:
        other.sendall(b"one\ntwo\n")
        lines = served.lines(f)
        assert [next(lines), next(lines)] == [b"one\n", b"two\n"]
        here.sendall(b"never read")
        other.close()
        assert list(lines) == []
    assert list(served.lines(io.BytesIO(b"one\ntwo"))) == [b"one\n", b"two"]


# A launch whose asker goes: the one of this computer's jail, and the one of a machine's.
@linux
@pytest.mark.parametrize("machine", ["", "m1"])
def test_a_jail_ends_with_the_connection_that_asked_for_it(tmp_path, monkeypatch, machine):
    w, close = _world(tmp_path, monkeypatch)
    try:
        request = {"op": "launch", "entry": "echo-agent", "stream": not machine, "no_way_out": True, **({"machine": machine} if machine else {}),
                   "working_copy": str(w["run"] / "ws"),
                   "plan": {"argv": ["/usr/bin/python3", "-c", BEATS], "env": {}, "chdir": str(w["run"] / "ws"), "ro": [],
                            "rw": [str(w["run"] / "ws")], "hidden": [], "sealed": []}}
        with winsock_unix.unix_connect(str(w["ptmp"] / broker.SOCKET_NAME)) as s:
            s.sendall(json.dumps(request).encode() + b"\n")
            try:
                beats = _beats(w["root"] if machine else w["run"])
            except AssertionError:
                s.settimeout(5)
                raise AssertionError(s.recv(4000)) from None
        _ends(beats)
    finally:
        close()


# An orchestrator's agent in a jail of its own, whose client in the orchestrator's sandbox is killed.
@linux
def test_an_agents_jail_ends_with_its_client(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch)
    ws = w["run"] / "ws"
    (ws / "agent.py").write_text(BEATS, encoding="utf-8")
    (ws / "agent.py").chmod(0o755)
    spec = AgentJail(host="echo-agent", command="claude", connection="", binary=ws / "agent.py", flags=(), env={}, ro=(), rw=(ws,), workdirs=(ws,))
    try:
        with agent_jails.serve({"claude": spec}, {"claude": {"no_way_out": True}}, str(w["ptmp"] / broker.SOCKET_NAME), parent=w["ptmp"]) as launcher:
            with winsock_unix.unix_connect(str(launcher.path)) as s:
                s.sendall(json.dumps({"command": "claude", "argv": ["--version"], "cwd": str(ws)}).encode() + b"\n")
                try:
                    beats = _beats(w["run"])
                except AssertionError:
                    s.settimeout(5)
                    raise AssertionError(s.recv(4000)) from None
            _ends(beats)
    finally:
        close()


# A command that an agent of a Gas City has run in the city, whose side in the agent's sandbox is killed.
@linux
@pytest.mark.parametrize("last", [b"", b'{"da'])
def test_a_command_in_a_gas_city_ends_with_the_agent_that_asked(tmp_path, monkeypatch, last):
    from adapters.gascity_adapter.shim import haskap_gc_relay

    (tmp_path / "bd").write_text(BEATS, encoding="utf-8")
    (tmp_path / "bd").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    ours, theirs = socket.socketpair()
    at_work = threading.Thread(target=haskap_gc_relay.answer, args=(ours, "/bin/sh"), daemon=True)
    at_work.start()
    with theirs:
        theirs.sendall(json.dumps({"words": ["bd"], "cwd": str(tmp_path), "env": {}}).encode() + b"\n" + last)
        beats = _beats(tmp_path)
        if last:
            theirs.recv(1 << 20)
            theirs.shutdown(socket.SHUT_WR)
            time.sleep(0.2)
    _ends(beats)
    at_work.join(10)
    assert not at_work.is_alive()
