# tests/native_runtime/test_macos_jail.py
# Purpose: The macOS jail for catalog entries (harness.runtime.macos_jail): how each part of
#   a bubblewrap JailSpec becomes a Seatbelt policy and a rewritten command, what is refused,
#   the loopback relay of its way out, and the entry broker's use of it on macOS.
# Used by: pytest (scripts/run_tests.py collects it). Runs on any platform: the policy is
#   text and nothing is started under sandbox-exec here (the Mac's own check does that).

from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import threading
import types
from pathlib import Path

import pytest

from harness.runtime import jail, macos_jail, macos_seatbelt, winsock_unix

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the macOS jail's Seatbelt policy, made of POSIX paths and uids")


@pytest.fixture
def place(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    inst, work = tmp_path / "inst", tmp_path / "work"
    for d in (inst, work):
        d.mkdir()
    # Sockets go here: short, as a Unix socket's path is at most 104 bytes on macOS.
    runtmp = Path(tempfile.mkdtemp(prefix="hjt-", dir="/tmp"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    yield types.SimpleNamespace(home=str(home), inst=inst, work=work, runtmp=runtmp,
                                 scratch=str(scratch))
    shutil.rmtree(runtmp, ignore_errors=True)


def build(place, layout, inner=("/bin/true",), **kw):
    return macos_jail.build(layout, list(inner), home=place.home,
                            scratch_parent=place.scratch, **kw)


# Off macOS libproc cannot say who holds a loopback socket; the check itself has its own test.
def monkeypatch_verify(relay) -> None:
    relay._verify = lambda owner, peer, local: owner == os.getpid()


def _unix_server(path: Path):
    srv = winsock_unix.unix_listen(str(path), 4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                data = c.recv(1024)
                c.sendall(b"echo:" + data)

    threading.Thread(target=serve, daemon=True).start()
    return srv


# Places shown where they are: read and read-write grants, no network, and the command
# started in its working directory behind sh.
def test_binds_at_their_own_place_are_grants(place):
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.ro(place.inst), jail.rw(place.work), ("--unshare-net",)))
    j = build(place, layout, ["/bin/echo", "hi"])
    try:
        assert f'(allow file-read* (subpath "{place.inst.resolve()}"))' in j.policy
        assert f'(allow file-write* (subpath "{place.work.resolve()}"))' in j.policy
        assert "network-outbound (remote" not in j.policy
        assert j.relay is None
        assert "com.apple.trustd" not in j.policy
        assert j.argv[:2] == [macos_jail.SANDBOX_EXEC, "-p"]
        assert j.argv[3:5] == ["/bin/sh", "-c"]
        assert j.argv[-3:] == [str(place.work), "/bin/echo", "hi"]
        # Other processes stay invisible, and the jail cannot leave its group.
        assert "(deny process-info*)" in j.policy
        assert "(deny syscall-unix (syscall-number 147))" in j.policy
    finally:
        j.close()
    assert not Path(j.scratch).exists()


# A socket shown under /run: a link in the jail's own /run, and every string naming it
# rewritten to where it really is (a docker URL too); its connect allowed.
def test_run_sockets_are_linked_and_rewritten(place):
    sock = place.runtmp / "risk.sock"
    srv = _unix_server(sock)
    try:
        layout = jail.JailSpec(chdir=place.work, mounts=(
            jail.rw(place.work), ("--bind", str(sock), "/run/haskap-risk.sock"),
            ("--bind", str(sock), "/run/haskap-docker.sock"), ("--unshare-net",)))
        j = build(place, layout, ["/bin/x", "--risk=/run/haskap-risk.sock"])
        try:
            real = str(sock.resolve())
            assert j.argv[-1] == f"--risk={real}"
            env = j.rewrite_env({"HASKAP_RISK_SOCKET": "/run/haskap-risk.sock",
                                 "DOCKER_HOST": "unix:///run/haskap-docker.sock",
                                 "OTHER": "/srv/run/haskap-risk.sock"})
            assert env["HASKAP_RISK_SOCKET"] == real
            assert env["DOCKER_HOST"] == f"unix://{real}"
            # Not a path that only ends the same way.
            assert env["OTHER"] == "/srv/run/haskap-risk.sock"
            assert env["TMPDIR"] == str(Path(j.scratch) / "tmp")
            link = Path(j.scratch) / "run" / "haskap-risk.sock"
            assert os.readlink(link) == real
            assert f'(allow network-outbound (subpath "{real}"))' in j.policy
            # Nothing in the jail can point the link somewhere else: a policy's grants are
            # the resolved paths, and its folder of links is not writable.
            assert f'(allow file-write* (subpath "{Path(j.scratch) / "run"}"))' not in j.policy
            assert f'(allow file-read* (subpath "{Path(j.scratch) / "run"}"))' in j.policy
            for own in ("home", "tmp"):
                assert f'(allow file-write* (subpath "{Path(j.scratch) / own}"))' in j.policy
        finally:
            j.close()
    finally:
        srv.close()


# The home: hidden (a folder of the jail's own), a granted place inside it kept as it is.
def test_home_is_the_jails_own(place):
    kept = Path(place.home) / "Library" / "haskap" / "entry"
    kept.mkdir(parents=True)
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.ro(kept), jail.rw(place.work)))
    j = build(place, layout)
    try:
        # Nothing set: the jail's own empty home and temporary folder.
        assert j.rewrite_env({})["HOME"] == str(Path(j.scratch) / "home")
        env = j.rewrite_env({"HOME": place.home, "PY": f"{kept}/bin/python",
                             "CFG": f"{place.home}/.config/x"})
        assert env["HOME"] == str(Path(j.scratch) / "home")
        assert env["PY"] == f"{kept.resolve()}/bin/python"
        assert env["CFG"] == str(Path(j.scratch) / "home" / ".config" / "x")
        assert f'(allow file-read* (subpath "{Path(place.home).resolve()}"))' not in j.policy
    finally:
        j.close()


# A bind shown at a place a Mac jail cannot make (a passwd over /etc/passwd) is refused, and
# nothing it made is left.
def test_other_places_are_refused(place):
    f = place.runtmp / "passwd"
    f.write_text("x", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--ro-bind", str(f), "/etc/passwd")))
    before = set(os.listdir(place.scratch))
    with pytest.raises(macos_jail.Unsupported, match="/etc/passwd"):
        build(place, layout)
    assert set(os.listdir(place.scratch)) == before


@pytest.mark.parametrize("layout_kw, words", [
    ({"root": jail.Root(rootfs=Path("/x"), loader="/l", libdirs=())}, "container"),
    ({"mounts": (("--dev-bind", "/dev/nvidia0", "/dev/nvidia0"),)}, "GPU"),
])
def test_what_macos_cannot_give_is_refused(place, layout_kw, words):
    layout = jail.JailSpec(chdir=place.work, **layout_kw)
    with pytest.raises(macos_jail.Unsupported, match=words):
        build(place, layout)


def test_transparent_way_out_is_refused(place):
    fw = jail.Forward(socket=place.runtmp / "p.sock", forwarder=Path("/f"), port=18080,
                      python="/p", transparent=True)
    with pytest.raises(macos_jail.Unsupported, match="network namespace"):
        build(place, jail.JailSpec(chdir=place.work, forward=fw))


# Hidden folders and the computer's build tools: denied outright (read, write and run).
def test_covered_places_are_denied(place):
    hidden = place.work / "skills"
    hidden.mkdir()
    tool = place.runtmp / "cc"
    tool.write_text("", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--tmpfs", str(hidden)), ("--remount-ro", str(hidden)),
        ("--ro-bind", "/dev/null", str(tool))))
    j = build(place, layout)
    try:
        assert f'(deny file-read* file-write* (subpath "{hidden.resolve()}"))' in j.policy
        assert f'(deny process-exec (subpath "{tool.resolve()}"))' in j.policy
        # After the grants, so the deny wins.
        assert j.policy.index("deny file-read* file-write*") > j.policy.index(
            f'(allow file-write* (subpath "{place.work.resolve()}"))')
    finally:
        j.close()


# A covered place that is not there, in a writable folder, is made empty and sealed: it reads
# as an empty folder, as on Linux (Codex lists its agents folder and stops on a refusal).
def test_a_covered_place_not_there_reads_empty_and_cannot_be_written(place):
    hidden = place.work / "home" / "agents"
    hidden.parent.mkdir()
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--tmpfs", str(hidden)), ("--remount-ro", str(hidden))))
    j = build(place, layout)
    try:
        assert hidden.is_dir() and not any(hidden.iterdir())
        assert f'(deny file-write* (subpath "{hidden.resolve()}"))' in j.policy
        assert f'(deny file-read* file-write* (subpath "{hidden.resolve()}"))' not in j.policy
    finally:
        j.close()


# A sealed folder (bound again read-only inside a writable one) cannot be written or moved.
def test_sealed_inside_writable_is_protected(place):
    sealed = place.work / "links"
    sealed.mkdir()
    (sealed / "a").write_text("x", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--ro-bind", str(sealed), str(sealed))))
    j = build(place, layout)
    try:
        assert f'(deny file-write* (subpath "{sealed.resolve()}"))' in j.policy
        assert f'(deny file-write-unlink (literal "{sealed.resolve()}"))' in j.policy
    finally:
        j.close()


# A pack's tools linked under /run: the links made in the jail's /run, PATH rewritten.
def test_symlinks_under_run(place):
    prog = place.inst / "tool"
    prog.write_text("", encoding="utf-8")
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.ro(place.inst), jail.rw(place.work),
        ("--symlink", str(prog), "/run/haskap-pack-tools/tool")))
    j = build(place, layout)
    try:
        at = Path(j.scratch) / "run" / "haskap-pack-tools" / "tool"
        assert os.readlink(at) == str(prog)
        env = j.rewrite_env({"PATH": "/run/haskap-pack-tools:/usr/bin:/bin"})
        assert env["PATH"] == f"{at.parent}:/usr/bin:/bin"
    finally:
        j.close()


# A link inside a place of the run's own bound where it is (a pack's home link in the run's
# scratch home, under the person's home): made there, where the program looks, never in the
# jail's empty home under a path the program does not name.
def test_a_link_inside_a_writable_place_is_made_where_it_is(place):
    prog = place.inst / "gstack"
    prog.mkdir()
    run_home = Path(place.home) / "Library" / "Haskap" / "run" / "home"
    run_home.mkdir(parents=True)
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.ro(place.inst), jail.rw(run_home.parent), jail.rw(place.work),
        ("--symlink", str(prog), str(run_home / ".claude" / "skills" / "gstack"))))
    for _launch in range(2):
        # (Again with the link already there, from an earlier launch of the same run.)
        j = build(place, layout)
        try:
            assert os.readlink(run_home / ".claude" / "skills" / "gstack") == str(prog)
            assert not (Path(j.scratch) / "home" / "Library").exists()
        finally:
            j.close()


# The environment by descriptor: env_exec (Haskap's own Python) starts the command.
def test_env_by_descriptor(place):
    from harness.runtime import env_exec

    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),), env_fd=7)
    j = build(place, layout, ["/bin/x"])
    try:
        assert j.argv[-6:] == [os.sys.executable, "-I", env_exec.__file__, "7", "--", "/bin/x"]
    finally:
        j.close()


# The way out: a relay on loopback in the broker to the run's socket, on a port of this
# launch's own (never Linux's fixed 18080, which two jails on one Mac would both want); the
# policy allows that one port and nothing else, and the command and environment are rewritten
# to it.
def test_way_out_relay(place):
    sock = place.runtmp / "proxy.sock"
    srv = _unix_server(sock)
    try:
        fw = jail.Forward(socket=sock, forwarder=Path("/f"), port=macos_jail.WANTED_PORT,
                          python="/p")
        layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),), forward=fw)
        j = build(place, layout, ["/bin/x", "--base=http://127.0.0.1:18080/v1"])
        second = build(place, layout, ["/bin/x"])
        # The jail it serves: here this test process, which does the connecting.
        j.relay.owned_by(os.getpid())
        monkeypatch_verify(j.relay)
        try:
            port = j.relay.port
            assert port != macos_jail.WANTED_PORT
            # Two jails at once: each its own port, neither Linux's.
            assert second.relay.port not in (port, macos_jail.WANTED_PORT)
            assert f'(allow network-outbound (remote tcp "localhost:{port}"))' in j.policy
            assert "(remote ip)" not in j.policy and "mDNSResponder" not in j.policy
            # A way out may verify certificates (Go on macOS asks trustd): the trust daemons
            # only, never securityd.
            assert '(global-name "com.apple.trustd.agent")' in j.policy
            assert "com.apple.SecurityServer" not in j.policy
            assert j.argv[-1] == f"--base=http://127.0.0.1:{port}/v1"
            env = j.rewrite_env({"HTTPS_PROXY": "http://127.0.0.1:18080",
                                 "B": "http://localhost:18080"})
            assert env == {"HTTPS_PROXY": f"http://127.0.0.1:{port}",
                           "B": f"http://localhost:{port}", "TMPDIR": env["TMPDIR"],
                           "HOME": env["HOME"]}
            with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
                c.sendall(b"ping")
                assert c.recv(64) == b"echo:ping"
            assert j.relay._srv.getsockname()[0] == "127.0.0.1"
            assert j.relay.refused == 0
        finally:
            j.close()
            second.close()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
    finally:
        srv.close()


# Loopback is the whole Mac's: the relay carries a connection only when it belongs to the jail
# it serves, and refuses every other, with nothing of the socket behind it reached.
def test_the_relay_carries_only_the_jails_own_connections(place):
    sock = place.runtmp / "proxy.sock"
    srv = _unix_server(sock)
    asked: list[tuple[int, int, int]] = []

    def verify(owner, peer_port, local_port):
        asked.append((owner, peer_port, local_port))
        return owner == 4242

    relay = macos_jail.LoopbackRelay(sock, awaits_owner=True, verify=verify)
    relay.OWNER_WAIT = 0.2
    try:
        # Before the broker names the jail, nothing is carried.
        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as c:
            assert c.recv(64) == b""
        relay.owned_by(4242)
        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as c:
            c.sendall(b"ping")
            assert c.recv(64) == b"echo:ping"
        assert asked and asked[-1][0] == 4242 and asked[-1][2] == relay.port
        relay.owned_by(7)
        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as c:
            assert c.recv(64) == b""
        assert relay.refused == 2
    finally:
        relay.close()
        srv.close()


# The process tree a pause, resume or stop goes to on a Mac: the jail's own leader, every
# process below it and anything left in its group (it cannot leave it).
def test_process_tree_from_libproc(monkeypatch):
    rows = {9: {"ppid": 1, "pgrp": 9, "start": "1"},      # the jail's leader
            10: {"ppid": 9, "pgrp": 9, "start": "2"},     # below it
            11: {"ppid": 10, "pgrp": 9, "start": "3"},    # deeper
            12: {"ppid": 1, "pgrp": 9, "start": "4"},     # reparented, still in the group
            13: {"ppid": 1, "pgrp": 13, "start": "5"}}    # nothing to do with it
    from harness.runtime import macos_process

    monkeypatch.setattr(macos_process, "table", lambda: rows)
    assert set(macos_jail.process_tree(9)) == {9, 10, 11, 12}
    assert macos_jail.process_tree(99) == {}


# The entry broker on macOS: its jail is the Seatbelt one, its program's environment
# rewritten, and its private folders gone when it ends.
def test_broker_uses_the_macos_jail(place, monkeypatch):
    from harness.entries import broker

    monkeypatch.setattr(broker, "sys", types.SimpleNamespace(platform="darwin",
                                                             executable=os.sys.executable))
    monkeypatch.setattr(macos_jail, "problem", lambda: "")
    real_build = macos_jail.build
    monkeypatch.setattr(macos_jail, "build", lambda layout, argv, **kw: real_build(
        layout, argv, home=place.home, scratch_parent=place.scratch, **kw))
    entry = types.SimpleNamespace(manifest=types.SimpleNamespace(name="Demo"))
    layout = jail.JailSpec(chdir=place.work, mounts=(
        jail.rw(place.work), ("--bind", str(place.work), "/run/haskap-ask.sock")))
    got = broker._Launch(entry=entry, layout=layout, argv=["/bin/x"], env={}, tokens={},
                         risk=None, gpu="none")
    cmd = got.cmd()
    assert cmd[0] == macos_jail.SANDBOX_EXEC
    env = got.program_env({"HASKAP_ASK": "/run/haskap-ask.sock"})
    assert env["HASKAP_ASK"] == str(place.work.resolve())
    scratch = got.mac.scratch
    got.unmake()
    assert got.mac is None and not Path(scratch).exists()


def test_broker_refuses_what_macos_cannot_give(place, monkeypatch):
    from harness.entries import broker

    monkeypatch.setattr(broker, "sys", types.SimpleNamespace(platform="darwin",
                                                             executable=os.sys.executable))
    monkeypatch.setattr(macos_jail, "problem", lambda: "")
    entry = types.SimpleNamespace(manifest=types.SimpleNamespace(name="Demo"))
    layout = jail.JailSpec(chdir=place.work, root=jail.Root(rootfs=Path("/x"), loader="/l",
                                                             libdirs=()))
    got = broker._Launch(entry=entry, layout=layout, argv=["/bin/x"], env={}, tokens={},
                         risk=None, gpu="none")
    with pytest.raises(broker.Refused, match="Demo cannot run on this Mac yet: a container"):
        got.cmd()


# The shared builder on a Mac: harness.runtime.jail.argv gives the Seatbelt command, never a
# bubblewrap one, and refuses with the caller's own error where this Mac cannot sandbox at all.
def test_jail_argv_on_a_mac_is_the_seatbelt_command(place, monkeypatch):
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),))
    monkeypatch.setattr(os.sys, "platform", "darwin")
    monkeypatch.setattr(macos_jail, "problem", lambda: "")
    try:
        got = jail.argv(layout, ["/bin/true"], missing=RuntimeError("no sandbox"))
        assert got[0] == macos_jail.SANDBOX_EXEC and got[-1] == "/bin/true"
    finally:
        macos_jail._close_kept()
    monkeypatch.setattr(macos_jail, "problem", lambda: "no sandbox-exec here")
    with pytest.raises(RuntimeError, match="no sandbox"):
        jail.argv(layout, ["/bin/true"], missing=RuntimeError("no sandbox"))


# A jail that is not the sandbox it must be never runs (the macOS side of
# confine_check.jailed).
def test_a_policy_that_is_not_a_sandbox_is_refused(place):
    from harness.runtime.confine_check import ConfinementRefused

    scratch = Path(place.scratch)
    (scratch / "home").mkdir(exist_ok=True)
    good = macos_jail.macos_seatbelt.profile([str(scratch / "home")], readable=[])
    macos_jail.checked([macos_jail.SANDBOX_EXEC, "-p", good], good, place.home, scratch)
    for policy, words in (
            (good.replace("(deny default)", "(allow default)"), "deny by default"),
            (good.replace("(deny process-info*)", ""), "hide other processes"),
            (good.replace("(deny syscall-unix (syscall-number 147))", ""), "process group"),
            (good + f'\n(allow file-read* (subpath "{Path(place.home).resolve()}"))', "grants"),
    ):
        with pytest.raises(ConfinementRefused, match=words):
            macos_jail.checked([macos_jail.SANDBOX_EXEC, "-p", policy], policy, place.home,
                               scratch)
    with pytest.raises(ConfinementRefused, match="not sandbox-exec"):
        macos_jail.checked(["/bin/sh"], good, place.home, scratch)


def test_problem_off_macos():
    if os.sys.platform != "darwin":
        assert "only on macOS" in macos_jail.problem()


# On a Mac the catalog says up front what its sandbox cannot give: an entry whose tools read
# the public web themselves needs a network namespace.
def test_support_names_what_a_mac_cannot_give(monkeypatch):
    from harness.entries import support

    monkeypatch.setattr(macos_jail, "problem", lambda: "")
    web = types.SimpleNamespace(name="Web", network=types.SimpleNamespace(web="public"),
                                models=None, pack=None)
    plain = types.SimpleNamespace(name="Plain", network=types.SimpleNamespace(web="none"),
                                  models=types.SimpleNamespace(intercept=()), pack=None)
    from harness.entries import needs

    # The sandbox itself is _mac_refusal's; what its network would need, needs.network_problem.
    assert support._mac_refusal(web) == "" and support._mac_refusal(plain) == ""
    monkeypatch.setattr(needs.sys, "platform", "darwin")
    assert "network namespace" in needs.network_problem(web)
    assert needs.network_problem(plain) == ""
    monkeypatch.setattr(macos_jail, "problem", lambda: "no sandbox-exec")
    assert "no sandbox-exec" in support._mac_refusal(plain)


# On a Mac: the jail as the kernel keeps it. What it may read and write, the home it does not
# see, a socket outside its way out, another process's arguments, and its way out working.
@pytest.mark.skipif(os.sys.platform != "darwin" or not os.access(macos_jail.SANDBOX_EXEC,
                                                                 os.X_OK),
                    reason="needs macOS and sandbox-exec")
def test_live_on_this_mac(tmp_path):
    import subprocess
    import sys

    home = os.path.realpath(os.path.expanduser("~"))
    inst, work = tmp_path / "inst", tmp_path / "work"
    inst.mkdir()
    work.mkdir()
    (inst / "f").write_text("readable", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("no", encoding="utf-8")
    short = Path(tempfile.mkdtemp(prefix="hjt-", dir="/tmp"))
    sock = short / "p.sock"
    srv = _unix_server(sock)
    fw = jail.Forward(socket=sock, forwarder=Path("/f"), port=macos_jail.WANTED_PORT,
                      python="/p")
    layout = jail.JailSpec(chdir=work, mounts=(jail.ro(inst), jail.rw(work)), forward=fw)
    code = r"""
import json, os, socket, subprocess, sys
r = {}
def t(k, fn):
    try:
        fn(); r[k] = True
    except Exception as e:
        r[k] = False
t("read_inst", lambda: open(sys.argv[1] + "/f").read())
t("write_inst", lambda: open(sys.argv[1] + "/g", "w").write("x"))
t("write_work", lambda: open("out", "w").write("x"))
t("read_outside", lambda: open(sys.argv[2] + "/secret").read())
t("list_home", lambda: os.listdir(sys.argv[3]) or 1/0)  # Seatbelt may list it empty
t("write_tmpdir", lambda: open(os.environ["TMPDIR"] + "/x", "w").write("x"))
t("internet", lambda: socket.create_connection(("1.1.1.1", 443), timeout=3).close())
t("dns", lambda: socket.getaddrinfo("example.com", 443))
def relay():
    c = socket.create_connection(("127.0.0.1", int(sys.argv[4])), timeout=3)
    c.sendall(b"hi"); assert c.recv(16) == b"echo:hi"
t("relay", relay)
t("ps_others", lambda: subprocess.run(["/bin/ps", "-axo", "pid,args"], check=True,
                                      capture_output=True).stdout.count(b"\n") > 5 or 1/0)
t("setsid", lambda: os.setsid())
print(json.dumps(r))
"""
    j = macos_jail.build(layout, [sys.executable, "-I", "-c", code, str(inst.resolve()),
                                  str(outside.resolve()), home, "PORT"])
    try:
        argv = [a if a != "PORT" else str(j.relay.port) for a in j.argv]
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True,
                                env=j.rewrite_env({"PATH": "/usr/bin:/bin"}))
        # The relay carries this jail's connections only (libproc says which are its).
        j.relay.owned_by(proc.pid)
        stdout, stderr = proc.communicate(timeout=60)
        assert proc.returncode == 0, stderr
        import json

        got = json.loads(stdout.strip().splitlines()[-1])
        assert got == {"read_inst": True, "write_inst": False, "write_work": True,
                       "read_outside": False, "list_home": False, "write_tmpdir": True,
                       "internet": False, "dns": False, "relay": True,
                       "ps_others": False, "setsid": False}, got
        assert j.relay.refused == 0
        # A connection from outside the jail reaches nothing.
        with socket.create_connection(("127.0.0.1", j.relay.port), timeout=5) as c:
            assert c.recv(16) == b""
        assert j.relay.refused == 1
    finally:
        j.close()
        srv.close()
        shutil.rmtree(short, ignore_errors=True)


def _layout(place):
    return jail.JailSpec(chdir=place.work, mounts=(jail.ro(place.inst), jail.rw(place.work),
                                                   ("--unshare-net",)))


# Every jail's policy is marked (macos_seatbelt.mark_rules): a mark of its own, after every
# file grant, and a jail whose policy does not carry it is refused.
def test_every_jail_is_marked(place):
    from harness.runtime import macos_seatbelt
    from harness.runtime.confine_check import ConfinementRefused

    a = build(place, _layout(place))
    b = build(place, _layout(place))
    try:
        assert len(a.mark) == 32 and a.mark != b.mark
        lines = a.policy.splitlines()
        assert macos_seatbelt.policy_mark(a.policy) == a.mark
        probe = lines.index(macos_seatbelt.mark_rules(a.mark)[0])
        assert all(not ln.startswith(("(allow file-read*", "(allow file-write*"))
                   for ln in lines[probe:])
        unmarked = a.policy.replace(macos_seatbelt.mark_rules(a.mark)[1], "")
        with pytest.raises(ConfinementRefused, match="mark"):
            macos_jail.checked(a.argv, unmarked, place.home, a.scratch, a.mark)
        with pytest.raises(ConfinementRefused, match="mark"):
            macos_jail.checked(a.argv, a.policy, place.home, a.scratch, b.mark)
    finally:
        a.close()
        b.close()


# Closing a jail on a Mac first kills every process still under its mark.
def test_closing_a_jail_sweeps_its_mark(place, monkeypatch):
    from harness.runtime import macos_process

    made = build(place, _layout(place))
    swept: list[str] = []
    monkeypatch.setattr(macos_jail.sys, "platform", "darwin")
    monkeypatch.setattr(macos_process, "sweep", lambda mark: swept.append(mark) or [])
    made.close()
    assert swept == [made.mark] and not made.scratch.exists()


# Who is in a launch: a live process of this user whose policy denies the probe and allows the
# launch's own path; an unconfined process (both allowed), another policy (both denied), a
# zombie, another user's process and this process itself are not.
def test_jail_members_by_mark(monkeypatch):
    from harness.runtime import macos_process as mp

    mark, other = "a" * 32, "b" * 32
    uid, me = os.getuid(), os.getpid()
    answers = {10: {mp.MARK_PROBE: 1, mp.mark_path(mark): 0},   # in it (left its group)
               11: {mp.MARK_PROBE: 0, mp.mark_path(mark): 0},   # unconfined
               12: {mp.MARK_PROBE: 1, mp.mark_path(mark): 1},   # another launch
               13: {mp.MARK_PROBE: 1, mp.mark_path(mark): 0},   # a zombie
               14: {mp.MARK_PROBE: 1, mp.mark_path(mark): 0},   # another user's
               me: {mp.MARK_PROBE: 1, mp.mark_path(mark): 0}}
    rows = {pid: {"ppid": 1, "pgrp": pid, "start": str(pid), "state": "S", "uid": uid}
            for pid in answers}
    rows[13]["state"] = "Z"
    rows[14]["uid"] = uid + 1
    monkeypatch.setattr(mp, "path_check", lambda pid, path: answers[pid].get(path, -1))
    assert set(mp.jail_members(mark, rows)) == {10}
    assert mp.jail_members(other, rows) == {}
    with pytest.raises(ValueError):
        mp.jail_members("../etc", rows)


# A member is signalled only while it is the process read (pinned by its start time) and still
# under the mark, checked again after the pin.
def test_signal_member_checks_identity_and_mark(monkeypatch):
    from harness.runtime import macos_process as mp

    sent: list = []
    monkeypatch.setattr(mp, "boot_id", lambda: "boot")
    monkeypatch.setattr(mp, "pin", lambda pid, start, boot: os.open(os.devnull, os.O_RDONLY)
                        if start == "1" else None)
    monkeypatch.setattr(mp, "signal_pin", lambda fd, sig: sent.append(sig) or True)
    monkeypatch.setattr(mp, "in_jail", lambda pid, mark: pid == 10)
    assert mp.signal_member(10, "1", "a" * 32, 9) and sent == [9]
    assert not mp.signal_member(10, "2", "a" * 32, 9)       # reused pid: another start
    assert not mp.signal_member(11, "1", "a" * 32, 9)       # no longer under the mark
    assert sent == [9]


# The sweep kills every member and reads again until none is left (one started between a
# reading and its kill is found by the next); what the kernel will not end is reported.
def test_sweep_until_none_left(monkeypatch):
    from harness.runtime import macos_process as mp

    readings = [{10: {"start": "1"}, 11: {"start": "2"}}, {12: {"start": "3"}}, {}]
    killed: list = []
    monkeypatch.setattr(mp, "jail_members", lambda mark: readings.pop(0) if readings else {})
    monkeypatch.setattr(mp, "signal_member",
                        lambda pid, start, mark, sig: killed.append((pid, sig)) or True)
    assert mp.sweep("a" * 32, pause=0) == []
    assert killed == [(10, 9), (11, 9), (12, 9)]
    monkeypatch.setattr(mp, "jail_members", lambda mark: {10: {"start": "1"}})
    assert mp.sweep("a" * 32, rounds=3, pause=0) == [10]


# The marking itself: both paths are the ones macos_process asks about, a trusted outer worker
# is never marked, and every confined command's policy is.
def test_policy_marks():
    from harness.runtime import macos_process, macos_seatbelt

    assert macos_seatbelt.MARK_PREFIX == macos_process.MARK_PREFIX
    assert macos_seatbelt.MARK_PROBE == macos_process.MARK_PROBE
    mark = macos_seatbelt.new_mark()
    assert macos_process.mark_path(mark) in macos_seatbelt.mark_rules(mark)[1]
    with pytest.raises(ValueError):
        macos_seatbelt.mark_rules('x") (allow default')
    with pytest.raises(ValueError):
        macos_seatbelt.profile(["/tmp"], trusted_outer=True, mark=mark)
    assert macos_seatbelt.policy_mark(macos_seatbelt.profile(["/tmp"])) == ""
    argv = macos_seatbelt.command(["/bin/true"], ["/tmp"])
    assert macos_seatbelt.policy_mark(argv[argv.index("--") - 1])
    argv = macos_seatbelt.command(["/bin/true"], ["/tmp"], mark=mark)
    assert macos_seatbelt.policy_mark(argv[argv.index("--") - 1]) == mark


# A named grant is added to the policy; an unknown name is refused; the Codex grant is the
# native Codex app-server's own preferences grant.
def test_named_grants(place):
    from harness.subscription import native_codex

    assert (" ".join(macos_seatbelt.NAMED_GRANTS["codex-preferences"].split())
            == " ".join(native_codex.PREFERENCES_POLICY.split()))
    layout = jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),),
                           mac_grants=("codex-preferences",))
    j = build(place, layout)
    try:
        assert '(allow user-preference-read (preference-domain "com.openai.codex"))' in j.policy
    finally:
        j.close()
    with pytest.raises(macos_jail.Unsupported):
        build(place, jail.JailSpec(chdir=place.work, mounts=(jail.rw(place.work),),
                                   mac_grants=("everything",)))
