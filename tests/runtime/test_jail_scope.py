# tests/runtime/test_jail_scope.py
# Purpose: In the group of a login, where Haskap stays, each sandbox starts in a control group of its own, whichever part of
#   Haskap starts it; the group is gone with it; and a systemd that does not do it stops no sandbox (harness.runtime.jail_scope).
#   That a sandbox passes for nobody's program then: tests/runtime/test_own_group.py.
# Used by: pytest (scripts/run_tests.py collects it). Only programs of the test's own are moved, by the person's systemd.
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import confine_check, jail, jail_scope, memory_limit, own_group

ROOT = Path(own_group.__file__).parents[2]
GROUPS = Path("/sys/fs/cgroup")
TELLS = ["/bin/sh", "-c", "read -r g </proc/self/cgroup; echo ${g#0::}"]


# This process's group stands in for a login's.
@pytest.fixture
def login(monkeypatch):
    from tests.access.test_peers_linux import _sandboxes

    if memory_limit.problem() or not _sandboxes():
        pytest.skip(memory_limit.problem() or "bubblewrap cannot start a sandbox here")
    monkeypatch.setattr(own_group, "of_login", own_group.current)
    return own_group.current()


def _jail(*inner, **more) -> list[str]:
    return jail.argv(jail.JailSpec(chdir=Path("/"), mounts=(("--unshare-net",),), **more), inner, missing=OSError("no bubblewrap"))


# Returns: What a command printed.
def _said(argv, **more) -> str:
    got = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False, **more)
    assert got.returncode == 0, got.stderr
    return got.stdout.strip()


# Returns: Whether group ``path`` is gone within a few seconds.
def _gone(path: str) -> bool:
    until = time.monotonic() + 10
    while (GROUPS / path.lstrip("/")).exists():
        if time.monotonic() > until:
            return False
        time.sleep(0.02)
    return True


def test_each_sandbox_has_a_group_of_its_own_that_ends_with_it(login):
    a, b = (_said(_jail(*TELLS), env={}) for _ in range(2))
    for path in (a, b):
        assert path != login and path.rpartition("/")[2].startswith("haskap-jail-") and _gone(path)
    assert a != b


# (Haskap in a group of its own, or in one nobody shares: nothing is put before the command, and nothing asked of systemd.)
def test_where_haskap_has_a_group_of_its_own_nothing_is_added(monkeypatch):
    monkeypatch.setattr(own_group, "of_login", lambda: "")
    monkeypatch.setattr(jail_scope, "_more", lambda busctl: pytest.fail("asked"))
    assert jail_scope.prefix() == [] and jail_scope.apart(["a", "b"]) == ["a", "b"]
    # What is in another group by the time it starts stays there, as a sandbox with a memory limit does.
    monkeypatch.setattr(own_group, "of_login", lambda: "/user.slice/user-1000.slice/session-3.scope")
    monkeypatch.setattr(jail_scope, "_more", lambda busctl: "")
    assert _said(jail_scope.apart(TELLS)) == own_group.current()


@pytest.mark.parametrize(("group", "lingers", "is_login"), [
    ("/user.slice/user-1000.slice/session-3.scope", False, True),
    ("/user.slice/user-1000.slice/session-3.scope", True, False),
    ("/user.slice/user-1000.slice/user@1000.service/app.slice/vte-spawn-1.scope", False, False),
    ("/user.slice/user-1000.slice/user@1000.service/app.slice/haskap-1-ab.scope", False, False),
    ("/system.slice/docker-12ab.scope", False, False),
    ("", False, False),
])
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux has control groups")
def test_only_the_group_of_a_login_is_left(monkeypatch, tmp_path, group, lingers, is_login):
    import getpass
    import importlib

    fresh = importlib.util.module_from_spec(own_group.__spec__)
    own_group.__spec__.loader.exec_module(fresh)
    monkeypatch.setattr(fresh, "_GROUPS", tmp_path / "groups")
    monkeypatch.setattr(fresh, "LINGERS", tmp_path)
    monkeypatch.setattr(fresh, "current", lambda: group)
    if lingers:
        (tmp_path / getpass.getuser()).touch()
    assert fresh.of_login() == (group if is_login else "")


# Agents, the sandbox check, builds and a custom entry's own code all go through the one place.
def test_every_sandbox_goes_through_the_one_place(login, monkeypatch, tmp_path):
    from harness.custom_entries import steps

    (tmp_path / "work").mkdir()
    build = steps.confined(TELLS, cwd=tmp_path / "work", writable=[tmp_path / "work"], tmp=tmp_path)
    assert "/haskap-jail-" in _said(build)
    asked, real = [], jail_scope.prefix
    monkeypatch.setattr(jail_scope, "prefix", lambda: asked.append(1) or real())
    found = confine_check.jail_probe()
    assert len(asked) == 1 and not found.problems, found.problems


# It stays the process that was started: its number, its open files, its signals and how it ended.
def test_it_is_started_in_place(login):
    r, w = os.pipe()
    p = subprocess.Popen(jail_scope.apart(["/bin/sh", "-c", f"echo $$; read -r x; echo $x >/proc/self/fd/{w}; exit 7"]), stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, pass_fds=(w,))
    os.close(w)
    out, _ = p.communicate(b"typed\n", timeout=30)
    assert int(out) == p.pid and os.read(r, 99) == b"typed\n" and p.returncode == 7
    os.close(r)


# A systemd that says no, says nothing, or answers and does nothing: the sandbox starts as without this after a few seconds at
#   most, as closed as ever, and the next ones do not wait for it.
@pytest.mark.parametrize("does", ["exit 1", "exec /bin/sleep 30", "exit 0", None])
def test_a_systemd_that_does_not_do_it_stops_no_sandbox(login, monkeypatch, tmp_path, does):
    if does:
        fake = tmp_path / "busctl"
        fake.write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n{does}\n')
        fake.chmod(0o755)
    real = jail_scope.shutil.which
    monkeypatch.setattr(jail_scope.shutil, "which", lambda name: (str(tmp_path / name) if does else None) if name == "busctl" else real(name))
    at = time.monotonic()
    command = _jail(*TELLS)
    assert _said(command) == login
    assert time.monotonic() - at < jail_scope.LATEST + 3
    assert ("--unshare-pid" in command) and jail_scope.prefix() == []
    if does:
        vain, did = jail_scope._noted()
        os.utime(vain, (time.time() - jail_scope.AGAIN - 1,) * 2)
        assert jail_scope.prefix() != []
        # Where systemd did it once since the computer started, no sandbox can have that it is not asked.
        vain.touch()
        assert jail_scope.prefix() == []
        did.touch()
        assert jail_scope.prefix() != []
        os.utime(did, (time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) - 60,) * 2)
        assert jail_scope.prefix() == []


# Where there is no sandbox to be had (no bubblewrap, or the system lets it make none), nothing of an agent, a build or a custom
#   entry starts at all: none of them is confined in another way instead.
@pytest.mark.parametrize("bwrap", [None, "exit 1"])
def test_without_a_sandbox_nothing_starts(monkeypatch, tmp_path, bwrap):
    from harness.custom_entries import steps
    from harness.runtime import sandbox
    from harness.runtime.toolchain_install import InstallError

    made, work, bin_ = tmp_path / "work" / "made", tmp_path / "work", tmp_path / "bin"
    work.mkdir(), bin_.mkdir()
    if bwrap:
        (bin_ / "bwrap").write_text(f"#!/bin/sh\n{bwrap}\n")
        (bin_ / "bwrap").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_))
    touch = ["/bin/sh", "-c", f": >{made}"]
    spec = jail.JailSpec(chdir=work, mounts=(("--unshare-net",), jail.rw(work)))
    for command in (lambda: jail.argv(spec, touch, missing=OSError("none")),
                    lambda: steps.confined(touch, cwd=work, writable=[work], tmp=tmp_path),
                    lambda: sandbox.bwrap_argv(touch, sandbox.Binds(writable=[work]), private_tmp=tmp_path / "t", cwd=work)):
        try:
            code = subprocess.run(command(), capture_output=True, timeout=60, check=False).returncode
        except (OSError, InstallError):
            code = None
        assert code != 0 and not made.exists()


# Two starts at once, and many: each in its own.
def test_many_at_once(login):
    said = []
    all_of = [threading.Thread(target=lambda: said.append(_said(_jail(*TELLS)))) for _ in range(12)]
    for t in all_of:
        t.start()
    for t in all_of:
        t.join()
    assert len(set(said)) == 12 and all("/haskap-jail-" in s for s in said)


# Haskap is killed at any moment of a start, or the sandbox is: no program of it goes on, and no group is left once Haskap starts
#   again. (Until then one may be: this is what jail_scope.tidy is for.)
STARTS = """
import subprocess, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from harness.runtime import jail, jail_scope, own_group
own_group.of_login = own_group.current
argv = jail.argv(jail.JailSpec(chdir=Path("/"), mounts=(("--unshare-net",),)), ["/bin/sleep", sys.argv[2]], missing=OSError())
print(flush=True)
p = subprocess.Popen(argv)
print(p.pid, flush=True)
p.wait()
"""
MADE_IN = GROUPS / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice"


# Returns: The groups of sandboxes of this test's Haskap.
def _groups() -> list[Path]:
    return list(MADE_IN.glob(f"haskap-jail-{jail_scope._whose()}-*.scope"))


# Returns: The programs that go on with ``word`` among their arguments. (Not bubblewrap's inner half that was never told to
#   begin, which has started nothing: harness.runtime.jail_tie. Those are ended here.)
def _going(word: str) -> list[int]:
    from tests.runtime.test_jail_tie import _with

    found = []
    for pid in _with(word):
        try:
            name = Path(f"/proc/{pid}/comm").read_text()
            if name == "bwrap\n" and not Path(f"/proc/{pid}/task/{pid}/children").read_text():
                os.kill(pid, signal.SIGKILL)
            else:
                found.append(pid)
        except OSError:
            continue
    return found


# Returns: Whether ``is_so`` says yes within 15 seconds.
def _soon(is_so) -> bool:
    until = time.monotonic() + 15
    while not is_so():
        if time.monotonic() > until:
            return False
        time.sleep(0.1)
    return True


@pytest.mark.parametrize("ends", ["Haskap", "the sandbox", "the whole group of processes"])
def test_nothing_is_left_of_a_start_that_is_cut(login, monkeypatch, tmp_path, ends):
    # (A Haskap of this test's own.)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    word = f"300.{os.getpid()}{time.time_ns() % 10**6:06}"
    for n in range(50):
        p = subprocess.Popen([sys.executable, "-c", STARTS, str(ROOT), word], stdout=subprocess.PIPE, text=True, start_new_session=True)
        p.stdout.readline()
        pid = int(p.stdout.readline())
        # (From before systemd is asked until well after the sandbox runs.)
        time.sleep(n * 0.0005)
        if ends == "the whole group of processes":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            os.kill(p.pid if ends == "Haskap" else pid, signal.SIGKILL)
        p.wait(30)
        p.stdout.close()
    assert _soon(lambda: not _going(word))
    assert _soon(lambda: jail_scope.tidy() or not _groups())


# Ended are only the groups of this Haskap's that hold nothing and whose sandbox is gone: not another Haskap's of the same person,
#   not one whose sandbox is still to come into it, and never one with a program in it.
def test_only_what_is_left_over_is_ended(login, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "another"))
    another = jail_scope._whose()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    ours = jail_scope._whose()
    assert ours != another

    def began(pid: int) -> str:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]

    def made(name: str, pid: int) -> str:
        subprocess.run(["busctl", "--user", "--quiet", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                        "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))", name, "fail", "2", "PIDs", "au",
                        "1", str(pid), "CollectMode", "s", "inactive-or-failed", "0"], check=True, timeout=30)
        assert _soon((MADE_IN / name).exists)
        return name

    # (systemd takes a process that is dead and not yet noted as such, and is then never told that its group is empty.)
    dead = [subprocess.Popen(["sleep", "60"]) for _ in range(3)]
    began_at = [began(p.pid) for p in dead]
    names, alive = [], subprocess.Popen(["sleep", "60"])
    try:
        for p in dead:
            p.kill()
            os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)
        left = made(f"haskap-jail-{ours}-{dead[0].pid}-{began_at[0]}.scope", dead[0].pid)
        names = [made(f"haskap-jail-{another}-{dead[1].pid}-{began_at[1]}.scope", dead[1].pid),
                 made(f"haskap-jail-{ours}-{alive.pid}-{began(alive.pid)}.scope", dead[2].pid),
                 made(f"haskap-jail-{ours}-{dead[0].pid}-1.scope", alive.pid)]
        # While the process is not noted as gone, its group stays too.
        assert jail_scope._left_over() == []
        for p in dead:
            p.wait()
        assert jail_scope._left_over() == [left]
        # The next sandbox has it ended.
        assert "/haskap-jail-" in _said(_jail(*TELLS))
        assert _soon(lambda: not (MADE_IN / left).exists())
        time.sleep(0.5)
        assert all((MADE_IN / name).exists() for name in names) and alive.poll() is None
    finally:
        alive.kill()
        alive.wait()
        for p in dead:
            p.wait()
        subprocess.run(["systemctl", "--user", "--quiet", "stop", "--", *names], capture_output=True, timeout=30, check=False)
