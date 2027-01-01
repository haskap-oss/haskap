# tests/access/test_peers_linux.py
# Purpose: Who connected, from what the Linux kernel shows of it: a program of this computer is told apart from
#   one in a sandbox, whatever either sends.
from __future__ import annotations

import contextlib
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

from harness.access import peers
from harness.entries import inbound
from harness.runtime import memory_limit, sandbox, sock_compat, winsock_unix
from harness.ui import server as server_module

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads Linux's /proc")
CLIENT = ("import socket, sys; s = socket.create_connection((sys.argv[1], int(sys.argv[2]))); "
          "s.sendall(b'x'); s.recv(1)")
# What a program may do to hide that it is the one that connected: (after it sent its request, and before).
WAYS = {
    "closes": "s.close(); time.sleep(9)",
    "resets": "s.setsockopt(1, 13, struct.pack('ii', 1, 0)); s.close(); time.sleep(9)",
    "ends": "os._exit(0)",
    "is not to be looked into": "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); s.recv(1)",
    "leaves it in a message": "a, b = socket.socketpair(); socket.send_fds(b, [b'q'], [s.fileno()]); s.close(); time.sleep(9)",
    "ends its first thread": "threading.Thread(target=s.recv, args=(1,)).start(); ctypes.CDLL(None).syscall(syscall_exit, 0)",
    "has files of a thread": "t = threading.Thread(target=alone); t.start(); time.sleep(9)",
    "is bound to a device": "s.recv(1)",
    "is bound to a device and not to be looked into": "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); s.recv(1)",
    "waits on a closed one": "threading.Thread(target=s.recv, args=(1,)).start(); time.sleep(0.2); os.close(s.fileno()); time.sleep(9)",
}
HIDES = """
import ctypes, os, platform, socket, struct, sys, threading, time
syscall_exit = 60 if platform.machine() == "x86_64" else 93
def alone():
    ctypes.CDLL(None).unshare(0x400)
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])))
    s.sendall(b"x")
    s.recv(1)
if sys.argv[3] != "has files of a thread":
    s = socket.socket(socket.AF_INET6 if ":" in sys.argv[1] else socket.AF_INET)
    if "device" in sys.argv[3]:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, sys.argv[4].encode())
    s.connect((sys.argv[1], int(sys.argv[2])))
    s.sendall(b"x")
"""
SANDBOX = ["bwrap", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "--unshare-pid"]


# Returns: Whether bubblewrap starts a sandbox here.
def _sandboxes() -> bool:
    return bool(shutil.which("bwrap")) and not subprocess.run([*SANDBOX, "true"], check=False, capture_output=True).returncode


# Returns: Who peers says connected when ``wrap`` runs a program that connects to ``address``; ``way``: one of WAYS, if it
#   hides, and it is asked a moment later; ``device``: the network device it then may bind its end to; ``to``: the address
#   it calls, where that is not the server's.
def _who(wrap: list[str], address: str, family: int, way: str = "", device: str = "lo", to: str = "") -> peers.Caller:
    program = [HIDES + WAYS[way] if way else CLIENT, to or address]
    with socket.socket(family) as server:
        server.settimeout(20)
        if address == "::":
            server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        server.bind((address, 0))
        server.listen()
        with subprocess.Popen([*wrap, sys.executable, "-c", *program, str(server.getsockname()[1]), way, device]) as client:
            conn, _ = server.accept()
            with conn:
                with contextlib.suppress(ConnectionError):
                    conn.recv(1)
                time.sleep(0.5 if way else 0)
                try:
                    return peers.of_connection(conn)
                finally:
                    client.kill() if way else conn.sendall(b"x")
                    client.wait(20)


# (The last is an IPv4 caller at a server that listens on every address of either kind, which names it in the IPv6 form.)
@pytest.mark.parametrize(("address", "family", "to"), [("127.0.0.1", socket.AF_INET, ""), ("::1", socket.AF_INET6, ""),
                                                       ("::", socket.AF_INET6, "127.0.0.1")])
def test_a_program_in_a_sandbox_is_told_from_one_outside(address, family, to):
    if family == socket.AF_INET6 and not socket.has_dualstack_ipv6():
        pytest.skip("no IPv6 here")
    assert _who([], address, family, to=to) == peers.SAME
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    inside = _who(SANDBOX, address, family, to=to)
    assert inside.sandboxed and inside.namespace.startswith("pidns:")


# A program in a sandbox that hides that it is the one who connected is not taken for one outside.
@pytest.mark.parametrize("way", WAYS)
def test_a_program_in_a_sandbox_cannot_hide_that_it_is_the_caller(way):
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    who = _who(SANDBOX, "127.0.0.1", socket.AF_INET, way)
    assert who.sandboxed and who.namespace.startswith("pidns:")
    if "looked into" in way:
        assert who == peers.GONE, "one that hides is not counted as the sandbox there is"


# A sandbox that ends while its program is looked for (here slowly: another program has very many open files) was there.
def test_a_sandbox_that_ends_during_the_search_is_not_missed():
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    crowd = ("import os, resource as r; most = r.getrlimit(r.RLIMIT_NOFILE)[1]; r.setrlimit(r.RLIMIT_NOFILE, (most, most))\n"
             "for _ in range(min(most, 200_000) - 50): os.dup(0)\n"
             "print('there', flush=True); input()")
    hides = HIDES + "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); s.sendall(b'y'); time.sleep(float(sys.argv[4])); os._exit(0)"
    with subprocess.Popen([sys.executable, "-c", crowd], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other, \
            socket.socket() as server:
        assert other.stdout.readline() == b"there\n"
        server.settimeout(20)
        server.bind(("127.0.0.1", 0))
        server.listen()
        for wait in (0.001, 0.01, 0.03, 0.06, 0.1, 0.2):
            program = [sys.executable, "-c", hides, "127.0.0.1", str(server.getsockname()[1]), "ends", str(wait)]
            with subprocess.Popen([*SANDBOX, *program]) as client:
                conn, _ = server.accept()
                with conn:
                    assert conn.recv(2, socket.MSG_WAITALL) == b"xy"
                    assert peers.of_connection(conn).sandboxed, wait
                client.wait(20)
        other.stdin.close()


# Time that runs out says so: whoever that is taken for a sandboxed one is asked again, and not for good.
def test_an_answer_in_haste_is_not_kept(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as server, \
            subprocess.Popen([sys.executable, "-c", CLIENT, "127.0.0.1", str(server.getsockname()[1])]):
        conn, _ = server.accept()
        with conn:
            who = peers.caller(conn.getpeername(), conn.getsockname(), budget=0)
            assert who.sandboxed and who.hurried
            whole = peers.of_connection(conn)
            assert whole == peers.SAME and not whole.hurried
            answers = [who, whole]
            monkeypatch.setattr(peers, "of_connection", lambda _conn: answers.pop(0))
            handler = types.SimpleNamespace(connection=conn)
            assert [server_module.Handler._caller(handler) for _ in range(3)] == [who, whole, whole]



# A program of the person's that nobody can look into (an SSH tunnel's end is one) is told by its control group while a
# sandbox runs in another one. A sandbox that has a group of its own is still one.
def test_a_program_that_cannot_be_looked_into_is_told_by_its_control_group(monkeypatch):
    if memory_limit.problem() or not _sandboxes():
        pytest.skip(memory_limit.problem() or "bubblewrap cannot start a sandbox here")
    for name, value in memory_limit.bus_env().items():
        monkeypatch.setenv(name, value)
    way = "is not to be looked into"
    with subprocess.Popen([*SANDBOX, "--die-with-parent", "cat"], stdin=subprocess.PIPE) as other:
        # (Started by something else: what Haskap started itself, as what watches over a run is, may not be told so.)
        group = [*memory_limit.argv(256, memory_limit.unit_name("peers"))]
        assert _who([*group, "sh", "-c", '"$@" &', "sh"], "127.0.0.1", socket.AF_INET, way) == peers.SAME
        group = [*memory_limit.argv(256, memory_limit.unit_name("peers"))]
        assert _who(group, "127.0.0.1", socket.AF_INET, way) == peers.GONE
        group = [*memory_limit.argv(256, memory_limit.unit_name("peers"))]
        assert _who([*group, *SANDBOX], "127.0.0.1", socket.AF_INET, way) == peers.GONE
        other.stdin.close()


# A sandbox that hands its connection to a program outside, in a message which that has not read, and ends is still the one that
# made it: whether its control group is gone with it or still has a program outside, and whether another sandbox runs or not.
@pytest.mark.parametrize("another", [True, False])
@pytest.mark.parametrize("after", ["", "sleep 30"])
def test_a_sandbox_that_ends_cannot_hand_its_connection_on(monkeypatch, after, another):
    if memory_limit.problem() or not _sandboxes():
        pytest.skip(memory_limit.problem() or "bubblewrap cannot start a sandbox here")
    for name, value in memory_limit.bus_env().items():
        monkeypatch.setenv(name, value)
    hands = HIDES + ("u = socket.socket(socket.AF_UNIX); u.connect(chr(0) + sys.argv[3])\n"
                     "socket.send_fds(u, [b'q'], [s.fileno()]); os._exit(0)")
    group = [*memory_limit.argv(256, memory_limit.unit_name("peers"))]
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket(socket.AF_UNIX) as busy, contextlib.ExitStack() as also:
        name = f"haskap-peers-{os.getpid()}-{server.getsockname()[1]}"
        busy.bind("\0" + name)
        busy.listen()
        server.settimeout(20)
        if another:
            other = also.enter_context(subprocess.Popen([*SANDBOX, "--die-with-parent", "cat"], stdin=subprocess.PIPE))
            also.callback(other.stdin.close)
        program = [*SANDBOX, sys.executable, "-c", hands, "127.0.0.1", str(server.getsockname()[1]), name]
        with subprocess.Popen([*group, "sh", "-c", f'"$@"; echo; exec {after or "true"}', "sh", *program], stdout=subprocess.PIPE) as client:
            conn, _ = server.accept()
            with conn:
                assert conn.recv(1) == b"x" and client.stdout.readline() == b"\n"
                if not after:
                    client.wait(20)
                try:
                    assert peers.of_connection(conn) == peers.GONE
                finally:
                    client.kill()


# A sandbox that lends its connection to a program outside that takes open files (a display server does; here a stand-in), and hides its
# own in a message to itself until the answer is there, is not taken for that program. A connection that a program outside was given by
# another that is still there, or makes itself, is the person's.
@pytest.mark.parametrize("boxed", [True, False])
def test_a_sandbox_cannot_lend_its_connection_to_a_program_outside(monkeypatch, boxed):
    if memory_limit.problem() or not _sandboxes():
        pytest.skip(memory_limit.problem() or "bubblewrap cannot start a sandbox here")
    for name, value in memory_limit.bus_env().items():
        monkeypatch.setenv(name, value)
    takes = ("import socket, sys; l = socket.socket(socket.AF_UNIX); l.bind(chr(0) + sys.argv[1]); l.listen(); print(flush=True)\n"
             "c, _ = l.accept(); got = socket.recv_fds(c, 9, 9); print(flush=True); sys.stdin.read()")
    lends = HIDES + ("u = socket.socket(socket.AF_UNIX); u.connect(chr(0) + sys.argv[3]); a, b = socket.socketpair()\n"
                     "for to in (a, u): socket.send_fds(to, [b'q'], [s.fileno()])\n"
                     "s.close(); sys.stdin.readline(); s = socket.socket(fileno=socket.recv_fds(b, 9, 1)[1][0])\n"
                     "print(s.recv(9).decode(), flush=True)")
    group = [*memory_limit.argv(256, memory_limit.unit_name("peers"))]
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(20)
        port = str(server.getsockname()[1])
        name = f"haskap-peers-{os.getpid()}-{port}"
        with subprocess.Popen([sys.executable, "-c", takes, name], **pipes) as outside:
            outside.stdout.readline()
            # (Each twice: the program found last is asked first.)
            for _ in range(2 if boxed else 0):
                assert _who([], "127.0.0.1", socket.AF_INET) == peers.SAME
            inside = [*group, *SANDBOX] if boxed else []
            with subprocess.Popen([*inside, sys.executable, "-c", lends, "127.0.0.1", port, name], **pipes) as client:
                conn, _ = server.accept()
                with conn:
                    assert conn.recv(1) == b"x" and outside.stdout.readline() == b"\n"
                    who = [peers.of_connection(conn) for _ in range(2)]
                    conn.sendall(b"answer")
                    client.stdin.write(b"\n")
                    client.stdin.flush()
                    assert client.stdout.readline() == b"answer\n"
            outside.stdin.close()
    assert who == [peers.GONE if boxed else peers.SAME] * 2


# Haskap's own sockets, which programs in a sandbox call, take no open file: left unread in one, a connection would outlive the
# sandbox that made it. The same for a connection Haskap makes to a socket of a sandbox.
def test_no_socket_of_haskap_takes_an_open_file(tmp_path):
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.setsockopt(socket.SOL_SOCKET, 83, 0)
        except OSError:
            pytest.skip("this kernel cannot refuse them (before Linux 6.16)")
    folder = Path(tempfile.mkdtemp(dir=tmp_path) if len(str(tmp_path)) < 70 else tempfile.mkdtemp())
    for n, listen in enumerate((lambda p: sock_compat.listen_private(p, 4), winsock_unix.unix_listen, lambda p: inbound.dial_socket(Path(p)))):
        path = str(folder / f"{n}.sock")
        with listen(path) as server, socket.socket(socket.AF_UNIX) as client:
            client.connect(path)
            for waits in (True, False):
                with pytest.raises(PermissionError):
                    socket.send_fds(client, [b"q"], [0])
                client.sendall(b"x")
                if waits:
                    conn, _ = server.accept()
                assert conn.recv(9) == b"x"
            conn.close()
            with winsock_unix.unix_connect(path), server.accept()[0] as back, pytest.raises(PermissionError):
                socket.send_fds(back, [b"q"], [0])
    shutil.rmtree(folder)
    # Every other one that is made in Haskap itself does the same.
    root, left = Path(sock_compat.__file__).parents[2], []
    for file in (*root.glob("harness/**/*.py"), *root.glob("adapters/**/*.py")):
        text = file.read_text(encoding="utf-8")
        if re.search(r"socket\(\s*(?:\w+\.)?AF_UNIX|unix_serve\(", text) and re.search(r"\.listen\(|unix_serve\(", text) \
                and not re.search(r"no_files\(|SOL_SOCKET, 83, 0", text):
            left.append(file.relative_to(root).as_posix())
    assert {f for f in left if not f.startswith("adapters/_shared/injail/") and "/shim/" not in f} <= NOT_CALLED, left


# Those no program of a sandbox outside them calls: what runs in the sandbox or on another machine itself, the link to a machine, and
# what is for macOS alone. (So do the folders of adapters that run in the sandbox.)
NOT_CALLED = {"harness/entries/remote_agent.py", "harness/machines/vm_link.py", "harness/subscription/claude_forward.py",
              "harness/platform/macos/macos_jail.py", "harness/platform/macos/macos_seatbelt.py", "harness/platform/linux/netjail_forward.py",
              "harness/platform/shared/sandbox-helpers/bench.py"}


# What runs in one of Haskap's own sandboxes cannot leave its control group: the folders of this computer's groups are not there
# to be written to, nor may it make a view of them of its own. (Only ever run in a sandbox: outside one it would move itself.)
def test_a_program_in_a_sandbox_cannot_leave_its_control_group(tmp_path):
    if not sandbox.available()[0]:
        pytest.skip(sandbox.available()[1])
    leaves = """
import ctypes, os, pathlib, socket, sys
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
assert os.getpid() < 9, "in no sandbox"
there = [str(p) for p in pathlib.Path("/sys/fs").rglob("cgroup.procs")]
c = ctypes.CDLL(None, use_errno=True)
c.unshare(0x10000000)                                       # CLONE_NEWUSER: with it, powers of its own
made = c.unshare(0x20000 | 0x2000000) == 0                  # CLONE_NEWNS, CLONE_NEWCGROUP
there += ["a view of its own"] * (made and c.mount(b"none", b"/tmp", b"cgroup2", 0, None) == 0)
print("groups:", there, flush=True)
s.sendall(b"x")
s.recv(1)
"""
    private = tmp_path / "tmp"
    private.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        argv = sandbox.bwrap_argv(["/usr/bin/python3", "-I", "-c", leaves, str(server.getsockname()[1])],
                                  sandbox.Binds(), private_tmp=private, cwd=Path("/tmp"))
        argv[0] = shutil.which("bwrap") or argv[0]
        with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as client:
            conn, _ = server.accept()
            with conn:
                assert conn.recv(1) == b"x"
                who = peers.of_connection(conn)
            said = client.stdout.read()
    assert who == peers.GONE and said == "groups: []\n", said


# Returns: (device, address) of each network of this computer.
def _networks() -> list[tuple[str, str]]:
    import fcntl
    import struct

    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for _number, name in socket.if_nameindex():
            with contextlib.suppress(OSError):    # (One without an address. 0x8915: SIOCGIFADDR.)
                got = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
                if name != "lo":
                    found.append((name, socket.inet_ntoa(got[20:24])))
    return found


# A program in a sandbox that binds its end to a network device, where the kernel finds it only when asked for that device, is
# not taken for another computer, by whichever address it calls. One outside is still told apart.
@pytest.mark.parametrize("way", ["is bound to a device", "is bound to a device and not to be looked into"])
@pytest.mark.parametrize("at", ["::1", "127.0.0.1", "::ffff:127.0.0.1", "the network"])
def test_a_program_bound_to_a_device_is_no_other_computer(at, way):
    networks = _networks()
    if at == "the network" and not networks:
        pytest.skip("this computer has no network")
    if at != "the network" and not socket.has_dualstack_ipv6():
        pytest.skip("no IPv6 here")
    device, address = networks[0] if at == "the network" else ("lo", at if at == "::1" else "::")
    asked = (address, socket.AF_INET6 if ":" in address else socket.AF_INET, way, device, "" if at == "the network" else at)
    if "looked into" not in way:
        assert _who([], *asked) == peers.SAME
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    who = _who(SANDBOX, *asked)
    assert who.sandboxed and who.namespace.startswith("pidns:")


# A connection that stands and has no other end on this computer (from another one, or from Windows to the Linux in it) is no
#   sandbox's; one that is closed may have been.
def test_a_caller_that_is_gone_may_have_been_in_a_sandbox():
    for peer in (("",), ("127.0.0.1", 99999), (b"", 1)):
        assert peers.caller(peer, ("127.0.0.1", 2)) == peers.SAME
    assert peers.caller(("127.0.0.1", 1), ("127.0.0.1", 2)) == peers.GONE
