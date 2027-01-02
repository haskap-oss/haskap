# tests/runtime/test_own_group.py
# Purpose: Haskap leaves the control group it was started in (a terminal's) for one of its own, and then no program in a
#   sandbox passes for one of the person's by what else is in that group (harness.runtime.own_group,
#   harness.access.peers); it stays where leaving would take it out of a limit, a service or a login that it is to end with.
# Used by: pytest (scripts/run_tests.py collects it). Only programs of the test's own are moved, each in a scope of the test's.
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import memory_limit, own_group

ROOT = Path(own_group.__file__).parents[2]
APP = "/user.slice/user-1000.slice/user@1000.service/app.slice/"
# A terminal's group: something that forbids to be looked into (an ssh-agent does), something that takes open files (a display
# does), and Haskap, started as a person starts it, with a stand-in for what it then does: start a sandbox. That one lends its
# connection to what takes it, hides its own copy, and reads the answer; or it leaves the connection behind unread and ends.
TERMINAL = """
import os, socket, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from harness import cli
from harness.access import peers
from harness.host import cli as host_cli
from harness.runtime import jail_scope, own_group
import harness.ui.server
start, how, sandbox = sys.argv[2], sys.argv[3], sys.argv[4:]
moved = own_group._moved
own_group._stays = lambda path: {"stays": "told so", "login": own_group.LOGOUT, "leaves": ""}[how]
own_group._moved = lambda path: moved(path, ("MemoryMax", "t", "268435456"))
py = [sys.executable, "-c"]
def stands(*argv):
    p = subprocess.Popen(["sh", "-c", '"$@" &', "sh", *py, *argv], stdout=subprocess.PIPE); p.stdout.readline(); return p
agent = stands("import ctypes, time; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); print(flush=True); time.sleep(25)")
name = f"haskap-own-group-{os.getpid()}"
display = stands("import socket, sys, time; l = socket.socket(socket.AF_UNIX); l.bind(chr(0) + sys.argv[1]); l.listen(); print(flush=True)\\n"
                 "c, _ = l.accept(); got = socket.recv_fds(c, 9, 9); print(flush=True); time.sleep(25)", name)
before = own_group.current()
lends = ("import socket, sys; s = socket.create_connection(('127.0.0.1', int(sys.argv[1]))); s.sendall(b'x')\\n"
         "u = socket.socket(socket.AF_UNIX); u.connect(chr(0) + sys.argv[2]); a, b = socket.socketpair()\\n"
         "for to in (a, u): socket.send_fds(to, [b'q'], [s.fileno()])\\n"
         "s.close(); print(flush=True); sys.stdin.readline(); s = socket.socket(fileno=socket.recv_fds(b, 9, 1)[1][0]); print(s.recv(9).decode())")
hands = ("import socket, sys; s = socket.create_connection(('127.0.0.1', int(sys.argv[1]))); s.sendall(b'x')\\n"
         "socket.send_fds(socket.socket(fileno=int(sys.argv[2])), [b'q'], [s.fileno()])")
def work(*_, **__):
    from harness.runtime import memory_limit
    print("moved" if own_group.current() != before else "there", memory_limit.problem() or "limits", flush=True)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = str(server.getsockname()[1])
        box = subprocess.Popen(jail_scope.apart([*sandbox, *py, lends, port, name]), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        conn, _ = server.accept(); conn.recv(1); display.stdout.readline(); box.stdout.readline()
        who = peers.of_connection(conn)
        conn.sendall(b"answer"); box.stdin.write(b"\\n"); box.stdin.flush()
        print("boxed" if who.sandboxed else "yours", box.stdout.readline().decode().strip(), flush=True)
        # (The one end of the pair is the message's: no program reads it.)
        a, b = socket.socketpair()
        subprocess.run(jail_scope.apart([*sandbox, *py, hands, port, str(b.fileno())]), pass_fds=(b.fileno(),)); b.close()
        conn, _ = server.accept(); conn.recv(1)
        print("boxed" if peers.of_connection(conn).sandboxed else "yours", "handed on", flush=True)
    raise SystemExit(0)
harness.ui.server.serve = host_cli._run = work
cli.main(["ui"] if start == "ui" else ["host", "run", "x.json", "--model", "a/b"])
"""


@pytest.mark.parametrize(("path", "why"), [
    (APP + "app-org.kde.konsole-1234.scope", ""),
    (APP + "app-org.kde.konsole@cad0.service", ""),
    (APP + "vte-spawn-1f2e.scope", ""),
    (APP + "app-gnome-haskap-77.scope", "own already"),
    (APP + "haskap-entry-codex-0123456789ab.scope", "own already"),
    (APP + "run-r1234.scope", "made for what is in it"),
    (APP + "my-service.service", "made for what is in it"),
    (APP + "apparent.scope", "made for what is in it"),
    (APP + "app-org.kde.konsole-1234.scope/tab(77).scope", ""),
    (APP + "dbus-:1.2-org.gnome.Console@0.service", ""),
    ("/system.slice/docker-12ab.scope", "no group of this person"),
    ("/", "no group of this person"),
    ("", "no group of this person"),
])
def test_it_leaves_a_terminal_s_group_and_no_group_that_is_its_own(monkeypatch, tmp_path, path, why):
    monkeypatch.setattr(own_group, "_GROUPS", tmp_path)
    got = own_group._stays(path)
    assert (why in got) if why else not got


def test_it_stays_under_a_limit_and_in_a_login_it_is_to_end_with(monkeypatch, tmp_path):
    monkeypatch.setattr(own_group, "_GROUPS", tmp_path / "groups")
    monkeypatch.setattr(own_group, "LINGERS", tmp_path / "linger")
    terminal, login = APP + "app-org.kde.konsole-1234.scope", "/user.slice/user-1000.slice/session-3.scope"
    folder = tmp_path / "groups" / terminal.lstrip("/")
    folder.mkdir(parents=True)
    for file, free, held in (("memory.max", "max", "268435456"), ("memory.high", "max", "1"), ("memory.swap.max", "max", "0"),
                             ("memory.swap.high", "max", "0"), ("memory.zswap.max", "max", "0"), ("cpu.max", "max 100000", "50000 100000"),
                             ("cpu.weight", "100", "20"), ("cpu.idle", "0", "1"), ("cpuset.cpus", "", "0-1"), ("cpuset.mems", "", "0"),
                             ("io.max", "", "8:16 rbps=2097152"), ("io.latency", "", "8:16 target=75000"), ("io.weight", "default 100", "default 20")):
        # (Also where the limit is that of a group around the terminal's.)
        for path, where in ((terminal, folder), (terminal + "/tab(7).scope", folder)):
            for said, stays in ((free, False), (held, True)):
                (where / file).write_text(said + "\n")
                assert bool(own_group._stays(path)) is stays, (path, file, said)
        (folder / file).unlink()
    # What holds the slice goes on holding Haskap, as its own group is made there too.
    (folder.parent / "memory.max").write_text("268435456\n")
    assert own_group._stays(terminal) == ""
    # What is in a login's own group goes on after the logout, also of one with a screen (startx, Xfce): with the person's systemd
    # it would end.
    monkeypatch.setenv("DISPLAY", ":0")
    assert "what goes on after a logout" in own_group._stays(login)
    import getpass

    (tmp_path / "linger").mkdir()
    (tmp_path / "linger" / getpass.getuser()).touch()
    assert own_group._stays(login) == ""


# Returns: What the stand-in of a terminal prints, started in a group of its own (TERMINAL).
def _in_a_terminal(monkeypatch, *args, **more) -> str:
    from tests.access.test_peers_linux import SANDBOX, _sandboxes

    if memory_limit.problem() or not _sandboxes():
        pytest.skip(memory_limit.problem() or "bubblewrap cannot start a sandbox here")
    for name, value in memory_limit.bus_env().items():
        monkeypatch.setenv(name, value)
    group = memory_limit.argv(512, memory_limit.unit_name("own-group"))
    got = subprocess.run([*group[:group.index("--")], "--", sys.executable, "-c", TERMINAL, str(ROOT), *args, *SANDBOX],
                         capture_output=True, text=True, timeout=100, check=False)
    return got.stdout or got.stderr


@pytest.mark.parametrize("start", ["ui", "run"])
def test_what_else_runs_in_the_terminal_no_longer_vouches_for_a_sandbox(monkeypatch, start):
    assert _in_a_terminal(monkeypatch, start, "leaves") == "moved limits\nboxed answer\nboxed handed on\n"


# (What it is for: where Haskap stays, both get through.)
def test_where_haskap_stays_what_else_is_there_vouches_for_a_sandbox(monkeypatch):
    assert _in_a_terminal(monkeypatch, "ui", "stays") == "there limits\nyours answer\nyours handed on\n"


# In the group of a login, which Haskap stays in for its runs, each sandbox leaves instead.
def test_in_a_login_s_group_a_sandbox_leaves_it(monkeypatch):
    assert _in_a_terminal(monkeypatch, "ui", "login") == "there limits\nboxed answer\nboxed handed on\n"


# A systemd that says no, says nothing, or answers and does nothing holds Haskap up a few seconds at most, and nothing else changes.
@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for busctl")
@pytest.mark.parametrize(("does", "why"), [("exit 1", "systemd said no"), ("exec /bin/sleep 30", "was not asked"), ("exit 0", "not done it yet"), (None, "no systemd")])
def test_a_systemd_that_does_not_do_it_stops_nothing(monkeypatch, tmp_path, does, why):
    if does:
        (tmp_path / "busctl").write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / "busctl").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    before, at = own_group.current(), time.monotonic()
    assert why in own_group._moved(APP + "app-x.scope")
    monkeypatch.setattr(own_group, "_stays", lambda path: "")
    monkeypatch.setenv(own_group.ASKED, "")
    own_group.own(anew=True)()
    assert own_group.current() == before and time.monotonic() - at < 2 * own_group.LATEST + 1


# As many processes as the group could have, with those around it; without a limit there, without one (systemd would give its own).
def test_it_may_have_as_many_processes_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(own_group, "_GROUPS", tmp_path)
    terminal = APP + "app-org.kde.konsole-1234.scope"
    tab = tmp_path / (terminal + "/tab(7).scope").lstrip("/")
    tab.mkdir(parents=True)
    for around, own, most in (("max", "max", own_group.UNLIMITED), ("900", "max", "900"), ("900", "1000", "900"), ("1000", "900", "900")):
        (tab.parent / "pids.max").write_text(around + "\n")
        (tab / "pids.max").write_text(own + "\n")
        assert own_group.processes(terminal + "/tab(7).scope") == most
    (tab.parent.parent / "pids.max").write_text("5\n")      # (the slice's: it goes on holding the new group)
    assert own_group.processes(terminal) == "1000"


# A run does not wait for a systemd that its window asked in vain; the next window asks it again, and so does one in another group.
def test_systemd_is_asked_in_vain_once(monkeypatch):
    asked, at = [], [APP + "app-x.scope"]
    monkeypatch.setattr(own_group.sys, "platform", "linux")
    monkeypatch.setattr(own_group, "current", lambda: at[0])
    monkeypatch.setattr(own_group, "_stays", lambda path: "")
    monkeypatch.setattr(own_group, "_moved", lambda path: asked.append(path) or "it says nothing")
    monkeypatch.setenv(own_group.ASKED, "")
    own_group.own(anew=True)()
    own_group.own()()
    assert asked == at
    from harness.runtime.run_env import subprocess_env

    assert subprocess_env()[own_group.ASKED] == at[0]
    own_group.own(anew=True)()
    at[0] += "/tab(1).scope"
    own_group.own()()
    assert len(asked) == 3


def test_it_is_settled_before_anything_is_started(monkeypatch):
    from harness import cli
    from harness.host import cli as host_cli

    did = []
    monkeypatch.setattr(own_group, "own", lambda **_: did.append("asked") or (lambda: did.append("settled")))
    for act in ("_run", "_resume", "_back"):
        monkeypatch.setattr(host_cli, act, lambda args: did.append("starts") or 0)
        host_cli.cmd_host(type("Args", (), {"host_action": act[1:]}))
    assert did == ["asked", "settled", "starts"] * 3
    did.clear()
    from harness.entries import registry

    def entries():
        did.append("starts")
        raise ValueError

    with monkeypatch.context() as patch:
        patch.setattr(registry, "entries", entries)
        assert cli.cmd_entries(type("Args", (), {"action": "install", "entry": "x"})) == 1
    assert did == ["asked", "settled", "starts"]
    did.clear()

    def serve(**_):
        did.append("starts")
        raise KeyboardInterrupt

    import harness.ui.server

    monkeypatch.setattr(harness.ui.server, "serve", serve)
    monkeypatch.setattr(cli, "_config_for", lambda args: None)
    with pytest.raises(KeyboardInterrupt):
        cli.cmd_ui(type("Args", (), {"config": "x", "tickets_root": "x", "port": 0, "target": None, "test_command": None}))
    assert did == ["asked", "settled", "starts"]
